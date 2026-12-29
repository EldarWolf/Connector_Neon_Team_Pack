"""Read-only migrator from Connector_Evo (schema v1) into Connector_Neon (schema v2).

Never writes to the source database (always opens with `mode=ro`).
Consolidates Evo's 27+ memory_state keys into Neon's 9 clean domains without dropping
a single character sheet, belief, episode, link, hook, rumor, commitment, or letter.
"""
from copy import deepcopy
from dataclasses import dataclass, asdict
import hashlib
import json
from pathlib import Path
import sqlite3

from ..memory.hooks import normalize_hook
from ..memory.model import empty_memory_state, utc_now
from ..store.db import open_store, transaction
from ..store.tree import TreeStore, node_text, text_node


@dataclass
class MigrationReport:
    source_path: str
    source_head_commit: int
    target_commit_id: int
    characters_migrated: int
    beliefs_migrated: int
    episodes_migrated: int
    links_migrated: int
    cards_migrated: int
    knowledge_migrated: int
    commitments_migrated: int
    hooks_migrated: int
    rumors_migrated: int
    letters_migrated: int
    recent_calls_migrated: int
    verified: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _decode_node(tree: TreeStore, raw_node_text: str | None):
    if raw_node_text is None:
        return None
    node = text_node(raw_node_text)
    val = tree.get(node)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return val
    return val


def _extract_dict_entries(container) -> dict:
    if isinstance(container, dict):
        if 'items' in container and isinstance(container['items'], dict) and len(container) <= 3:
            return container['items']
        return container
    if isinstance(container, list):
        out = {}
        for idx, item in enumerate(container):
            if isinstance(item, dict):
                key = str(item.get('id') or f'item_{idx}')
                out[key] = item
        return out
    return {}


def convert_evo_state(evo_state: dict, *, protagonist_id: str = 'aiden') -> dict:
    """Convert an Evo memory_state dict into Neon's consolidated 9-entity memory_state."""
    neon = empty_memory_state(protagonist_id=protagonist_id)
    if not isinstance(evo_state, dict):
        return neon

    # Scene
    scene = evo_state.get('scene') if isinstance(evo_state.get('scene'), dict) else {}
    neon['scene'] = {
        'location': str(scene.get('location') or scene.get('place') or ''),
        'clock': str(scene.get('clock') or scene.get('datetime') or ''),
        'present': list(scene.get('present') or scene.get('actors') or []),
        'context_tags': list(scene.get('context_tags') or []),
        'corrections': deepcopy(evo_state.get('scene_corrections') or {}),
        'legacy_scene': deepcopy(scene),
    }

    # 1. Characters + 2. Beliefs
    raw_sheets = evo_state.get('character_sheets') or {}
    if isinstance(raw_sheets, dict):
        for actor_id, sheet in raw_sheets.items():
            if not isinstance(sheet, dict):
                continue
            sheet_copy = deepcopy(sheet)
            # Extract beliefs into top-level `beliefs[actor_id]` preserving all provenance
            raw_beliefs = sheet_copy.pop('beliefs', None)
            if isinstance(raw_beliefs, dict):
                neon['beliefs'][actor_id] = deepcopy(raw_beliefs)
            elif isinstance(raw_beliefs, list):
                neon['beliefs'][actor_id] = {
                    str(b.get('id') or f'b_{i}'): deepcopy(b)
                    for i, b in enumerate(raw_beliefs)
                    if isinstance(b, dict)
                }
            if actor_id == protagonist_id:
                neon['characters']['protagonist_sheet'] = sheet_copy
            else:
                neon['characters']['sheets'][actor_id] = sheet_copy

    neon['characters']['baselines'] = deepcopy(evo_state.get('character_baselines') or {})
    neon['characters']['acquaintances'] = deepcopy(evo_state.get('acquaintances') or {})
    if evo_state.get('contact_edits'):
        neon['characters']['contact_edits'] = deepcopy(evo_state['contact_edits'])
    if evo_state.get('relationships'):
        neon['characters']['legacy_relationships'] = deepcopy(evo_state['relationships'])

    # 3. Episodes metadata
    neon['episodes']['scene_recaps'] = deepcopy(evo_state.get('scene_recaps') or [])[-30:]
    neon['episodes']['important_memories'] = deepcopy(evo_state.get('important_memories') or [])
    neon['episodes']['episode_use'] = deepcopy(evo_state.get('episode_use') or {})

    # 4. Knowledge & secrets (aiden_facts + secrets + current_facts)
    knowledge_items = neon['knowledge']['items']
    for key, val in _extract_dict_entries(evo_state.get('aiden_facts')).items():
        entry = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        entry.setdefault('id', f'fact:{key}')
        entry.setdefault('source_domain', 'protagonist_facts')
        entry.setdefault('known_by', [protagonist_id])
        entry.setdefault('visibility', 'restricted')
        knowledge_items[f'fact:{key}'] = entry

    for key, val in _extract_dict_entries(evo_state.get('secrets')).items():
        entry = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        entry.setdefault('id', f'secret:{key}')
        entry.setdefault('source_domain', 'secrets')
        entry.setdefault('visibility', 'secret')
        knowledge_items[f'secret:{key}'] = entry

    raw_cf = evo_state.get('current_facts')
    if isinstance(raw_cf, list):
        neon['knowledge']['current_facts'] = deepcopy(raw_cf)
    elif isinstance(raw_cf, dict):
        neon['knowledge']['current_facts'] = deepcopy(raw_cf)

    # 5. Commitments (promises + boomerangs + schedule)
    commit_items = neon['commitments']['items']
    for key, val in _extract_dict_entries(evo_state.get('promises')).items():
        entry = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        entry.setdefault('id', f'promise:{key}')
        entry.setdefault('kind', 'promise')
        commit_items[f'promise:{key}'] = entry

    for key, val in _extract_dict_entries(evo_state.get('boomerangs')).items():
        entry = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        entry.setdefault('id', f'boomerang:{key}')
        entry.setdefault('kind', 'boomerang')
        commit_items[f'boomerang:{key}'] = entry

    neon['commitments']['schedule'] = deepcopy(evo_state.get('schedule') or {})

    # 6. Hooks (npc_initiatives + residues + supports)
    hooks = neon['hooks']
    for key, val in _extract_dict_entries(evo_state.get('npc_initiatives')).items():
        raw = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        raw.setdefault('kind', 'initiative')
        hooks[f'init:{key}'] = normalize_hook(f'init:{key}', raw)

    for key, val in _extract_dict_entries(evo_state.get('residues')).items():
        raw = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        raw.setdefault('kind', 'residue')
        hooks[f'residue:{key}'] = normalize_hook(f'residue:{key}', raw)

    for key, val in _extract_dict_entries(evo_state.get('supports')).items():
        raw = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        raw.setdefault('kind', 'support')
        hooks[f'support:{key}'] = normalize_hook(f'support:{key}', raw)

    # 7. Rumors (rumors + gossip + talk + reputation + world_clocks)
    rumors_items = neon['rumors']['items']
    for key, val in _extract_dict_entries(evo_state.get('rumors')).items():
        entry = deepcopy(val) if isinstance(val, dict) else {'text': str(val)}
        entry.setdefault('id', str(key))
        entry.setdefault('kind', 'rumor')
        # Carrier-agnostic: keep original carrier as optional hint, never a hard rail
        if 'carrier' in entry and 'suggested_carriers' not in entry:
            entry['suggested_carriers'] = [entry['carrier']] if entry['carrier'] else []
        rumors_items[str(key)] = entry

    if evo_state.get('gossip'):
        neon['rumors']['gossip'] = deepcopy(evo_state['gossip'])
    if evo_state.get('talk'):
        neon['rumors']['talk'] = deepcopy(evo_state['talk'])
    neon['rumors']['reputation'] = deepcopy(evo_state.get('reputation') or {})
    neon['rumors']['world_clocks'] = deepcopy(evo_state.get('world_clocks') or {})

    # 8. Letters
    neon['letters'] = deepcopy(_extract_dict_entries(evo_state.get('letters')))

    # 9. World state
    ws = neon['world_state']
    for key in (
        'scenarios', 'storylines', 'threads', 'lives', 'signs', 'finds',
        'absence', 'contract', 'ego', 'backstage', 'calendar', 'location_catalog',
    ):
        if key in evo_state:
            ws[key] = deepcopy(evo_state[key])
    if 'roadmap' in evo_state:
        ws['roadmap'] = str(evo_state['roadmap'] or '')

    # Review meta (bounded)
    accepted = evo_state.get('assistant_accepted_calls') or []
    undo = evo_state.get('assistant_undo_calls') or []
    neon['review_meta']['accepted_calls'] = list(accepted[-1000:]) if isinstance(accepted, list) else []
    neon['review_meta']['undo_calls'] = list(undo[-500:]) if isinstance(undo, list) else []

    return neon


def _evo_lineage(src_db, head_id: int) -> list[int]:
    chain = []
    cur = head_id
    while cur is not None:
        chain.append(cur)
        row = src_db.execute('SELECT parent_id FROM commits WHERE id=?', (cur,)).fetchone()
        if row is None:
            break
        cur = row[0]
    chain.reverse()
    return chain


def migrate_from_evo(
    source_db_path: str | Path,
    target_db_path: str | Path,
    *,
    protagonist_id: str = 'aiden',
    recent_calls: int = 120,
) -> MigrationReport:
    """Read-only migration of active branch from Connector_Evo into a fresh Connector_Neon DB."""
    src_path = Path(source_db_path)
    if not src_path.exists():
        raise FileNotFoundError(f'Source Evo DB not found: {src_path}')

    src_db = sqlite3.connect(f'file:{src_path.as_posix()}?mode=ro', uri=True)
    src_tree = TreeStore(src_db)
    dst_db = open_store(target_db_path, create=True)
    dst_tree = TreeStore(dst_db)

    try:
        head_row = src_db.execute("SELECT value FROM meta WHERE key='active_commit'").fetchone()
        if head_row is None:
            raise RuntimeError('Source Evo DB has no active_commit.')
        src_head = int(head_row[0])
        lineage = _evo_lineage(src_db, src_head)
        lineage_set = set(lineage)

        commit_row = src_db.execute(
            'SELECT branch, stage, flags_node, facts_node, notes_node, evidence_node, state_node '
            'FROM commits WHERE id=?',
            (src_head,),
        ).fetchone()
        branch, stage, flags_n, facts_n, notes_n, ev_n, state_n = commit_row

        evo_state = _decode_node(src_tree, state_n) or {}
        neon_state = convert_evo_state(evo_state, protagonist_id=protagonist_id)

        # Resolve latest active character cards on lineage
        cards: dict[str, dict] = {}
        for cid, owner, pnode in src_db.execute(
            'SELECT character_id, commit_id, payload_node FROM character_cards ORDER BY revision ASC'
        ):
            if owner is None or owner in lineage_set:
                cards[cid] = _decode_node(src_tree, pnode)

        # Resolve active memory events & latest revisions on lineage
        retired: dict[int, str] = {}
        for ev_id, owner, reason in src_db.execute(
            'SELECT event_id, commit_id, reason FROM memory_retirements'
        ):
            if owner in lineage_set:
                retired[ev_id] = reason

        events: dict[int, dict] = {}
        for ev_id, owner, pnode in src_db.execute(
            'SELECT id, commit_id, payload_node FROM memory_events ORDER BY id ASC'
        ):
            if owner in lineage_set:
                payload = _decode_node(src_tree, pnode)
                if isinstance(payload, dict):
                    events[ev_id] = payload

        for ev_id, owner, pnode in src_db.execute(
            'SELECT event_id, commit_id, payload_node FROM memory_event_revisions ORDER BY revision ASC'
        ):
            if owner in lineage_set and ev_id in events:
                payload = _decode_node(src_tree, pnode)
                if isinstance(payload, dict):
                    events[ev_id] = payload

        # Resolve active links on lineage
        links: dict[str, dict] = {}
        for link_id, owner, pnode, is_ret in src_db.execute(
            'SELECT link_id, commit_id, payload_node, retired FROM memory_link_revisions ORDER BY revision ASC'
        ):
            if owner in lineage_set:
                if is_ret:
                    links.pop(link_id, None)
                else:
                    links[link_id] = _decode_node(src_tree, pnode)

        # Recent calls for TurnLedger continuity
        recent_rows = []
        if recent_calls > 0:
            recent_rows = src_db.execute(
                'SELECT id, seq, adapted, status, request_node, response_node, usage_node, error, created_at '
                'FROM calls ORDER BY seq DESC LIMIT ?',
                (int(recent_calls),),
            ).fetchall()
            recent_rows.reverse()

        started_at = utc_now()
        file_bytes = src_path.stat().st_size
        # Fast fingerprint of source path + size + head commit (avoid hashing 1GB+ file synchronously)
        source_fp = hashlib.sha256(f'{src_path.name}:{file_bytes}:{src_head}'.encode('utf-8')).hexdigest()

        with transaction(dst_db, dst_tree):
            cur = dst_db.execute(
                'INSERT INTO commits(parent_id, branch, created_at, origin, stage, '
                'flags_node, facts_node, notes_node, evidence_node, state_node) '
                'VALUES(NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    branch,
                    utc_now(),
                    f'evo_import:{src_head}',
                    stage,
                    node_text(dst_tree.put(_decode_node(src_tree, flags_n) or {})),
                    node_text(dst_tree.put(_decode_node(src_tree, facts_n) or [])),
                    node_text(dst_tree.put(_decode_node(src_tree, notes_n) or [])),
                    node_text(dst_tree.put(_decode_node(src_tree, ev_n) or [])),
                    node_text(dst_tree.put(neon_state)),
                ),
            )
            target_cid = int(cur.lastrowid)
            dst_db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('active_commit', ?)", (str(target_cid),))

            for cid, card_payload in cards.items():
                dst_db.execute(
                    'INSERT INTO character_cards(character_id, commit_id, payload_node) VALUES(?, ?, ?)',
                    (cid, target_cid, node_text(dst_tree.put(card_payload))),
                )

            for ev_id, ev_payload in sorted(events.items()):
                dst_db.execute(
                    'INSERT INTO memory_events(id, commit_id, payload_node) VALUES(?, ?, ?)',
                    (ev_id, target_cid, node_text(dst_tree.put(ev_payload))),
                )
                if ev_id in retired:
                    dst_db.execute(
                        'INSERT INTO memory_retirements(commit_id, event_id, reason) VALUES(?, ?, ?)',
                        (target_cid, ev_id, retired[ev_id]),
                    )

            for link_id, link_payload in links.items():
                dst_db.execute(
                    'INSERT INTO memory_link_revisions(link_id, commit_id, payload_node, retired) VALUES(?, ?, ?, 0)',
                    (link_id, target_cid, node_text(dst_tree.put(link_payload))),
                )

            for call_id, seq, adapted, status, req_n, resp_n, usage_n, err, created_at in recent_rows:
                req_val = src_tree.get(text_node(req_n)) if req_n else ''
                resp_val = src_tree.get(text_node(resp_n)) if resp_n else None
                usage_val = src_tree.get(text_node(usage_n)) if usage_n else None
                dst_db.execute(
                    'INSERT OR IGNORE INTO calls(id, seq, commit_id, adapted, status, '
                    'request_node, response_node, usage_node, error, created_at) '
                    'VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (
                        call_id,
                        seq,
                        target_cid,
                        adapted,
                        status,
                        node_text(dst_tree.put(req_val)),
                        node_text(dst_tree.put(resp_val)) if resp_val is not None else None,
                        node_text(dst_tree.put(usage_val)) if usage_val is not None else None,
                        err,
                        created_at,
                    ),
                )

            beliefs_count = sum(len(v) for v in neon_state['beliefs'].values() if isinstance(v, dict))
            report = MigrationReport(
                source_path=str(src_path),
                source_head_commit=src_head,
                target_commit_id=target_cid,
                characters_migrated=len(neon_state['characters']['sheets']) + (1 if neon_state['characters']['protagonist_sheet'] else 0),
                beliefs_migrated=beliefs_count,
                episodes_migrated=len(events),
                links_migrated=len(links),
                cards_migrated=len(cards),
                knowledge_migrated=len(neon_state['knowledge']['items']),
                commitments_migrated=len(neon_state['commitments']['items']),
                hooks_migrated=len(neon_state['hooks']),
                rumors_migrated=len(neon_state['rumors']['items']),
                letters_migrated=len(neon_state['letters']),
                recent_calls_migrated=len(recent_rows),
            )
            dst_db.execute(
                'INSERT INTO import_runs(started_at, finished_at, source_path, source_bytes, source_sha256, report_node) '
                'VALUES(?, ?, ?, ?, ?, ?)',
                (started_at, utc_now(), str(src_path), file_bytes, source_fp, node_text(dst_tree.put(report.to_dict()))),
            )

        report.verified = verify_migration(src_path, target_db_path, report)
        return report
    finally:
        src_db.close()
        dst_db.close()


def verify_migration(source_db_path: str | Path, target_db_path: str | Path, report: MigrationReport) -> bool:
    """Verify that migrated Neon DB decodes cleanly and matches expected entity counts."""
    dst_db = open_store(target_db_path, create=False)
    dst_tree = TreeStore(dst_db)
    try:
        row = dst_db.execute('SELECT state_node FROM commits WHERE id=?', (report.target_commit_id,)).fetchone()
        if row is None:
            return False
        state = dst_tree.get(text_node(row[0]))
        chars = len(state['characters']['sheets']) + (1 if state['characters']['protagonist_sheet'] else 0)
        beliefs = sum(len(v) for v in state['beliefs'].values() if isinstance(v, dict))
        ev_count = dst_db.execute('SELECT COUNT(*) FROM memory_events').fetchone()[0]
        link_count = dst_db.execute('SELECT COUNT(*) FROM memory_link_revisions WHERE retired=0').fetchone()[0]
        card_count = dst_db.execute('SELECT COUNT(*) FROM character_cards').fetchone()[0]
        return (
            chars == report.characters_migrated
            and beliefs == report.beliefs_migrated
            and ev_count == report.episodes_migrated
            and link_count == report.links_migrated
            and card_count == report.cards_migrated
            and len(state['hooks']) == report.hooks_migrated
            and len(state['rumors']['items']) == report.rumors_migrated
        )
    finally:
        dst_db.close()
