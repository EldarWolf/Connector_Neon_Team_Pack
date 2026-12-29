"""TurnLedger: tracks played turns, Undo, regenerations, manual confirmations, and local AIR edits."""
from difflib import SequenceMatcher
import hashlib
import json
import re

from ..air.request import parse_request
from ..jsonfmt import compact
from ..store.db import transaction
from ..store.tree import text_node

_WS_RE = re.compile(r'\s+')


def normalized_text(text: str) -> str:
    return _WS_RE.sub(' ', (text or '').strip()).lower()


def story_keys(story: str | None) -> tuple[str | None, str | None]:
    norm = normalized_text(story or '')
    if not norm:
        return None, None
    digest = hashlib.sha256(norm.encode('utf-8')).hexdigest()
    prefix = norm[:160]
    return digest, prefix


def small_story_edit(original: str, edited: str) -> bool:
    left, right = normalized_text(original), normalized_text(edited)
    if min(len(left), len(right)) < 160 or max(len(left), len(right)) > 24000:
        return False
    return SequenceMatcher(None, left.split(), right.split(), autojunk=False).ratio() >= 0.95


def extract_story_from_response(resp_obj) -> str:
    if isinstance(resp_obj, str):
        try:
            resp_obj = json.loads(resp_obj)
        except ValueError:
            return resp_obj
    if not isinstance(resp_obj, dict):
        return ''
    choices = resp_obj.get('choices')
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        msg = choices[0].get('message')
        if isinstance(msg, dict) and isinstance(msg.get('content'), str):
            content = msg['content']
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and isinstance(parsed.get('story'), str):
                    return parsed['story']
            except ValueError:
                pass
            return content
    return ''


class TurnLedger:
    def __init__(self, db, lock=None):
        self.db = db
        self.lock = lock

    def _find_parent(self, history: list[dict], before_seq: int) -> tuple[str | None, str, int]:
        stories = [
            str(item.get('story') or '').strip()
            for item in history
            if isinstance(item, dict) and isinstance(item.get('story'), str) and item.get('story', '').strip()
        ]
        if not stories:
            return None, 'root', 0

        for gap, story in enumerate(reversed(stories)):
            digest, prefix = story_keys(story)
            row = self.db.execute(
                'SELECT call_id FROM turn_log WHERE story_hash=? AND seq<? ORDER BY seq DESC LIMIT 1',
                (digest, before_seq),
            ).fetchone()
            if row is None and prefix:
                row = self.db.execute(
                    'SELECT call_id FROM turn_log WHERE story_prefix=? AND seq<? ORDER BY seq DESC LIMIT 1',
                    (prefix, before_seq),
                ).fetchone()
            if row is not None:
                return row[0], ('matched' if gap == 0 else 'gap'), gap
        return None, 'unmatched', len(stories)

    def lookup_history_meta(self, history: list[dict], *, before_seq: int) -> list[dict | None]:
        """Match each `conversation_history` entry to its `turn_log` place_key & present roster."""
        out: list[dict | None] = []
        for item in (history or []):
            if not isinstance(item, dict):
                out.append(None)
                continue
            story = str(item.get('story') or '').strip()
            if not story:
                out.append(None)
                continue
            digest, prefix = story_keys(story)
            row = None
            if digest:
                row = self.db.execute(
                    'SELECT call_id, seq, place_key, scene_node FROM turn_log '
                    'WHERE story_hash=? AND seq<? ORDER BY seq DESC LIMIT 1',
                    (digest, before_seq),
                ).fetchone()
            if row is None and prefix:
                row = self.db.execute(
                    'SELECT call_id, seq, place_key, scene_node FROM turn_log '
                    'WHERE story_prefix=? AND seq<? ORDER BY seq DESC LIMIT 1',
                    (prefix, before_seq),
                ).fetchone()
            if row is None:
                out.append(None)
                continue
            present: list[str] = []
            try:
                meta_obj = json.loads(row[3]) if isinstance(row[3], str) and row[3] else {}
                if isinstance(meta_obj, dict) and isinstance(meta_obj.get('present'), list):
                    present = [str(x) for x in meta_obj['present'] if str(x).strip()]
            except ValueError:
                present = []
            out.append({
                'call_id': row[0],
                'seq': row[1],
                'place_key': str(row[2] or ''),
                'present': present,
            })
        return out

    def record_request(
        self,
        *,
        call_id: str,
        seq: int,
        player_action: str,
        history: list[dict],
        place_key: str | None,
        scene_meta: dict | None = None,
    ) -> dict:
        input_key = hashlib.sha256(normalized_text(player_action).encode('utf-8')).hexdigest()[:16]
        with transaction(self.db, lock=self.lock):
            parent_call_id, parent_state, gap = self._find_parent(history, seq)
            self.db.execute(
                'INSERT OR REPLACE INTO turn_log('
                'call_id, seq, input_key, parent_call_id, parent_state, gap, story_hash, story_prefix, place_key, scene_node'
                ') VALUES(?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)',
                (
                    call_id,
                    seq,
                    input_key,
                    parent_call_id,
                    parent_state,
                    gap,
                    place_key or '',
                    compact(scene_meta or {}),
                ),
            )
            return {
                'call_id': call_id,
                'parent_call_id': parent_call_id,
                'parent_state': parent_state,
                'gap': gap,
            }

    def record_reply(self, *, call_id: str, story: str) -> None:
        digest, prefix = story_keys(story)
        with transaction(self.db, lock=self.lock):
            self.db.execute(
                'UPDATE turn_log SET story_hash=?, story_prefix=? WHERE call_id=?',
                (digest, prefix, call_id),
            )

    def manual_confirm(self, call_id: str, story: str) -> None:
        """Operator explicitly confirms or edits a turn's text for review."""
        with transaction(self.db, lock=self.lock):
            self.db.execute(
                'INSERT OR REPLACE INTO manual_review_turns(call_id, story) VALUES(?, ?)',
                (call_id, story),
            )

    def statuses(self, *, accepted_calls: set[str] | None = None, undo_calls: set[str] | None = None) -> dict[str, str]:
        """Compute accurate branch status per call_id:
        `applied` | `applied_reviewed` | `regenerated` | `undone` | `pending` | `unknown`.
        """
        acc = set(accepted_calls or ())
        undone_override = set(undo_calls or ())

        rows = self.db.execute(
            'SELECT call_id, seq, input_key, parent_call_id, parent_state, story_hash '
            'FROM turn_log ORDER BY seq ASC'
        ).fetchall()
        if not rows:
            return {}

        by_id = {
            r[0]: {'call_id': r[0], 'seq': r[1], 'input_key': r[2], 'parent': r[3], 'pstate': r[4], 'hash': r[5]}
            for r in rows
        }
        manual_ids = {r[0] for r in self.db.execute('SELECT call_id FROM manual_review_turns').fetchall()}

        # Walk active confirmed lineage backwards from the latest request's parent_call_id
        active_chain: set[str] = set()
        latest = rows[-1]
        latest_id = latest[0]
        cur = latest[3]  # parent_call_id of newest request
        seen = set()
        while cur and cur in by_id and cur not in seen:
            seen.add(cur)
            active_chain.add(cur)
            cur = by_id[cur]['parent']

        # Group siblings sharing the same parent_call_id to identify regenerations cleanly
        by_parent: dict[str | None, list[dict]] = {}
        for item in by_id.values():
            by_parent.setdefault(item['parent'], []).append(item)

        out: dict[str, str] = {}
        for r in rows:
            cid, seq, ikey, parent, pstate, shash = r
            if cid in undone_override:
                out[cid] = 'undone'
                continue
            if cid in manual_ids:
                out[cid] = 'applied_reviewed' if cid in acc else 'applied'
                continue
            if cid in active_chain:
                out[cid] = 'applied_reviewed' if cid in acc else 'applied'
                continue
            if cid == latest_id:
                out[cid] = 'pending'
                continue
            if not shash:
                out[cid] = 'undone'
                continue

            # Not on active chain and not the latest turn: regenerated vs undone
            siblings = [s for s in by_parent.get(parent, []) if s['seq'] > seq]
            if any(s['call_id'] in active_chain or s['call_id'] == latest_id or s['input_key'] == ikey for s in siblings):
                out[cid] = 'regenerated'
            elif active_chain:
                out[cid] = 'undone'
            else:
                out[cid] = 'unknown'
        return out

    def list_turns_with_status(
        self,
        tree,
        *,
        accepted_calls: set[str] | None = None,
        undo_calls: set[str] | None = None,
        limit: int = 80,
        before_seq: int | None = None,
    ) -> list[dict]:
        """Return detailed recent turns with accurate Undo/regen statuses for the Review UI."""
        st_map = self.statuses(accepted_calls=accepted_calls, undo_calls=undo_calls)
        manual_map = {
            r[0]: r[1]
            for r in self.db.execute('SELECT call_id, story FROM manual_review_turns').fetchall()
        }
        rows = self.db.execute(
            'SELECT l.call_id, l.seq, l.place_key, c.request_node, c.response_node, c.created_at '
            'FROM turn_log l JOIN calls c ON c.id = l.call_id '
            'WHERE (? IS NULL OR l.seq < ?) '
            'ORDER BY l.seq DESC LIMIT ?',
            (before_seq, before_seq, int(limit)),
        ).fetchall()

        out: list[dict] = []
        for cid, seq, place_key, req_n, resp_n, created_at in rows:
            status = st_map.get(cid, 'unknown')
            req_body = tree.get(text_node(req_n)) if req_n else {}
            if isinstance(req_body, str):
                try:
                    req_body = json.loads(req_body)
                except ValueError:
                    req_body = {}
            player_action = ''
            game_clock = ''
            if isinstance(req_body, dict):
                try:
                    parsed_req = parse_request(req_body)
                    player_action = parsed_req.player_action
                    if parsed_req.clock:
                        game_clock = parsed_req.clock.iso or parsed_req.clock.date
                except Exception:
                    pass
            if cid in manual_map:
                story = manual_map[cid]
                edited = True
            else:
                resp_obj = tree.get(text_node(resp_n)) if resp_n else {}
                story = extract_story_from_response(resp_obj)
                edited = False

            out.append({
                'call_id': cid,
                'seq': seq,
                'status': status,
                'selectable': status == 'applied',
                'place_key': place_key or '',
                'game_clock': game_clock,
                'player_action': player_action,
                'story': story,
                'edited': edited,
                'created_at': created_at or '',
            })
        return out

    def recent_confirmed(self, limit: int = 20) -> list[dict]:
        rows = self.db.execute(
            'SELECT call_id, seq, parent_call_id, parent_state, place_key, scene_node '
            'FROM turn_log WHERE story_hash IS NOT NULL ORDER BY seq DESC LIMIT ?',
            (int(limit),),
        ).fetchall()
        return [
            {
                'call_id': r[0],
                'seq': r[1],
                'parent_call_id': r[2],
                'parent_state': r[3],
                'place_key': r[4],
                'scene_node': r[5],
            }
            for r in reversed(rows)
        ]
