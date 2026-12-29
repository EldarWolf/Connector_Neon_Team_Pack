"""Two-step focused scene review pipeline (v2) for Connector Neon.

Upgrades over v1:
- Auto-chunking on Step 1: splits long batches by location changes and ~15-turn windows
  so multi-scene sessions (e.g. dining hall + lecture) never collapse into 3 generic lines
  and vivid details/jokes/arguments are preserved.
- Step 1 extracts `participant_notes` (what each NPC said/did/learned) as a high-signal bridge
  into Step 2, while keeping full per-participant context scoped ONLY to involved actors.
- Zero truncation of existing relationships (`rtxt[:700]` bug eliminated!): Step 2 receives
  full relationship texts, existing beliefs (so it updates instead of duplicating), existing
  `lives`, `current_goal`, `bonds`, `protagonist_facts`, and open `commitments`.
- Clean separation of concerns:
  - `relationship_updates`: strict threshold (only genuine shifts + `why_changed`), separate checkbox.
  - `life_updates`: first-class `world_state.lives` updates (`now`/`next`/`why`) for scene-born impulses.
  - `goal_updates`: rare long-term `current_goal` changes, separate from relationships & `lives`.
  - `bond_updates`: optional NPC↔NPC dynamics (`save_bond`, never protagonist).
  - `protagonist_facts`: optional surfaced secrets/versions about the protagonist.
  - `new_hooks`: strictly NPC-only (`actor_id != protagonist`), selectable via checkboxes.
"""
from copy import deepcopy
import json
import re
import uuid

from ..connector.transport import extract_assistant_content
from ..memory import (
    active_commit,
    apply_belief_update,
    normalize_hook,
    resolve_hook,
    suppress_hook,
    touch_hook,
    write_commit,
)
from ..memory.model import utc_now
from ..store import node_text, text_node, transaction
from .conflicts import apply_change, proposal, scene_conflicts
from ..world.living_world import list_bonds, save_bond
from ..world.lore import add_articles, get_lore
from ..world.keepsakes import actor_names, get_keepsakes
from ..world.day_tick import remember_day
from ..world.quests import (
    NEW_QUEST_REVIEW_SCHEMA,
    QUEST_REVIEW_SCHEMA,
    apply_review_quest_updates,
    clean_review_quest_updates,
    quests_for_review_context,
)
from ..world.rumors import (
    ALL_CIRCLES,
    apply_rumor_update,
    list_rumors,
    save_rumor,
)
from . import keepsakes, story_nodes
from ..story.session import detach_session
from ..world.day_tick import game_day
from ..world.calendar import clock_summary, render_calendar_months_rule
from .lore_assistant import LORE_RULES, LORE_SCHEMA, clean_drafts

MAX_CHUNK_TURNS = 15
_GAME_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}')


def _clean_game_date(value) -> str:
    s = str(value or '').strip()
    if len(s) >= 10 and _GAME_DATE_RE.match(s):
        return s[:10]
    return ''


def _parse_json_reply(text: str) -> dict:
    raw = (text or '').strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        s, e = raw.find('{'), raw.rfind('}')
        if s != -1 and e > s:
            try:
                parsed = json.loads(raw[s:e + 1])
                return parsed if isinstance(parsed, dict) else {}
            except ValueError:
                return {}
        return {}


def _name_stem(name: str) -> str:
    s = str(name or '').strip().lower().replace('ё', 'е')
    if len(s) < 3:
        return ''
    if len(s) >= 5 and s[-1] in 'аяеоуыиюйь':
        return s[:-1]
    return s


def _mentions_protagonist(text: str, protagonist) -> bool:
    low = (text or '').lower().replace('ё', 'е')
    if not low:
        return False
    stems = {'протагонист', 'игрок'}
    if protagonist is not None:
        for nm in protagonist.all_names():
            st = _name_stem(nm)
            if st:
                stems.add(st)
    return any(st in low for st in stems)


def _is_npc_to_npc_bleed(text: str, actor_id: str, protagonist, cards: dict, sheets: dict) -> bool:
    """Return True if a relationship_update talks about another NPC and NEVER mentions the protagonist."""
    if _mentions_protagonist(text, protagonist):
        return False
    low = (text or '').lower().replace('ё', 'е')
    pid = getattr(protagonist, 'id', '') if protagonist is not None else ''
    for other_id in set(cards.keys()) | set(sheets.keys()):
        if not other_id or other_id == actor_id or other_id == pid:
            continue
        names = []
        cd = cards.get(other_id)
        if isinstance(cd, dict) and cd.get('name'):
            names.append(str(cd['name']))
        sh = sheets.get(other_id)
        if isinstance(sh, dict) and sh.get('name'):
            names.append(str(sh['name']))
        for nm in names:
            st = _name_stem(nm)
            if len(st) >= 4 and st in low:
                return True
    return False


def _merge_relationship_addition(before: str, addition: str, full_rel: str) -> tuple[str, str]:
    """Safely combine existing relationship dossier with LLM addition/update without losing history."""
    bef = (before or '').strip()
    add = (addition or '').strip()
    full = (full_rel or '').strip()

    if add:
        if not bef:
            return add, ''
        prefix = bef[:40].strip()
        if prefix and add.startswith(prefix):
            if len(bef) >= 120 and len(add) < int(len(bef) * 0.78):
                return add, 'Модель урезала прошлую историю досье — проверь перед принятием!'
            return add, ''
        if add in bef:
            return bef, ''
        return f'{bef} {add}'.strip(), ''

    if full:
        if not bef:
            return full, ''
        prefix = bef[:35].strip()
        if len(bef) >= 120 and len(full) < int(len(bef) * 0.78):
            if prefix and full.startswith(prefix):
                return full, 'Модель урезала прошлую историю досье — проверь перед принятием!'
            # Model wrote only the delta in `relationship` instead of copying `before` -> preserve `before`!
            return f'{bef} {full}'.strip(), ''
        return full, ''

    return bef, ''


_SHORT_TERM_GOAL_RE = re.compile(
    r'\b(?:сегодня|вечером|к вечерн\w*|завтра|утром|после обеда|после урока|на уроке|заказ\w*\s+кофе|найти поставщик\w*|сходить в|поговорить с .*? вечером)\b',
    re.I,
)
_REL_EVENT_LOG_RE = re.compile(
    r'(?:\b\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\b'
    r'|\b\d{4}-\d{2}-\d{2}\b'
    r'|\bпопросил\w*\s+(?:его|её)?\s*заказать\b'
    r'|\b(?:сегодня|сегодняшн\w*|завтра|завтрашн\w*|вчера|вчерашн\w*|этой\s+ночью|прошлой\s+ночью)\b)',
    re.I,
)


def _is_short_term_goal(text: str) -> bool:
    return bool(_SHORT_TERM_GOAL_RE.search(text or ''))


def _looks_like_event_log_rel(text: str) -> bool:
    return bool(_REL_EVENT_LOG_RE.search(text or ''))


def _resolve_actor_id(raw: str, cards: dict, sheets: dict) -> str:
    val = str(raw or '').strip()
    if not val:
        return ''
    if val in cards or val in sheets:
        return val
    low = val.lower()
    for cid, cd in (cards or {}).items():
        if not isinstance(cd, dict):
            continue
        if cid.lower() == low or str(cd.get('name') or '').strip().lower() == low:
            return cid
        for al in (cd.get('aliases') or []):
            if str(al or '').strip().lower() == low:
                return cid
    for sid, sh in (sheets or {}).items():
        if sid.lower() == low:
            return sid
        if isinstance(sh, dict) and str(sh.get('name') or '').strip().lower() == low:
            return sid
    return val


def _rumor_circle_keys() -> list[str]:
    if isinstance(ALL_CIRCLES, dict):
        return list(ALL_CIRCLES.keys())
    return list(ALL_CIRCLES)


def _normalize_step2_rumors(raw_rumors, cards: dict, sheets: dict) -> list[dict]:
    valid_circles = set(_rumor_circle_keys())
    valid_truths = {'true', 'partial', 'false', 'unknown'}
    valid_spreads = {'none', 'slow', 'normal', 'fast'}
    valid_statuses = {'active', 'paused', 'closed', 'archived', 'retired'}
    out: list[dict] = []
    for item in (raw_rumors or []):
        if isinstance(item, str):
            item = {'text': item}
        if not isinstance(item, dict):
            continue
        text = str(item.get('text') or '').strip()
        if not text:
            continue
        title = str(item.get('title') or '').strip() or text[:60]
        truth = str(item.get('truth') or 'unknown').strip().lower()
        if truth not in valid_truths:
            truth = 'unknown'
        spread = str(item.get('spread') or 'normal').strip().lower()
        if spread not in valid_spreads:
            spread = 'normal'
        status = str(item.get('status') or 'active').strip().lower()
        if status not in valid_statuses:
            status = 'active'
        try:
            fade_days = max(3, min(60, int(item.get('fade_days') if item.get('fade_days') is not None else 14)))
        except (TypeError, ValueError):
            fade_days = 14
        about = [
            _resolve_actor_id(str(x), cards, sheets)
            for x in (item.get('about') or [])
            if str(x).strip()
        ]
        about = list(dict.fromkeys(a for a in about if a))
        circles = [
            str(c).strip()
            for c in (item.get('circles') or [])
            if str(c).strip() in valid_circles
        ]
        circles = list(dict.fromkeys(circles))
        reactions = []
        for rc in (item.get('reactions') or []):
            if not isinstance(rc, dict):
                continue
            who = _resolve_actor_id(str(rc.get('who') or ''), cards, sheets)
            what = str(rc.get('what') or '').strip()
            if who and what:
                reactions.append({'who': who, 'what': what, 'triggered': bool(rc.get('triggered', False))})
        out.append({
            'id': str(item.get('id') or '').strip(),
            'title': title,
            'text': text,
            'initial_version': str(item.get('initial_version') or '').strip(),
            'truth': truth,
            'note': str(item.get('note') or '').strip(),
            'about': about,
            'circles': circles,
            'spread': spread,
            'fade_days': fade_days,
            'reactions': reactions,
            'status': status,
        })
    return out


def _normalize_step2_rumor_updates(raw_updates, existing_by_id: dict, cards: dict, sheets: dict) -> list[dict]:
    valid_circles = set(_rumor_circle_keys())
    valid_actions = {'heard_by_aiden', 'reaction_triggered', 'close', 'add_version', 'add_circle'}
    out: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    for item in (raw_updates or []):
        if not isinstance(item, dict):
            continue
        rid = str(item.get('rumor_id') or item.get('id') or '').strip()
        if not rid or rid not in existing_by_id:
            continue
        action = str(item.get('action') or '').strip().lower()
        if action not in valid_actions:
            continue
        who = _resolve_actor_id(str(item.get('who') or ''), cards, sheets) if item.get('who') else ''
        circle = str(item.get('circle') or '').strip()
        if circle and circle not in valid_circles:
            circle = ''
        text = str(item.get('text') or '').strip()
        reason = str(item.get('reason') or '').strip()
        if action == 'reaction_triggered' and not who:
            continue
        if action == 'add_version' and not text:
            continue
        if action == 'add_circle' and not circle:
            continue
        sig = (rid, action, who, text)
        if sig in seen:
            continue
        seen.add(sig)
        existing = existing_by_id[rid]
        out.append({
            'rumor_id': rid,
            'rumor_title': str(existing.get('title') or str(existing.get('text') or '')[:60]),
            'action': action,
            'who': who,
            'circle': circle,
            'text': text,
            'reason': reason,
        })
    return out


def _rumor_update_payload(ru: dict) -> dict | None:
    if not isinstance(ru, dict):
        return None
    rid = str(ru.get('rumor_id') or ru.get('id') or '').strip()
    if not rid:
        return None
    action = str(ru.get('action') or '').strip().lower()
    if action == 'heard_by_aiden':
        who = str(ru.get('who') or '').strip()
        return {'rumor_id': rid, 'add_with_aiden': [who]} if who else {'rumor_id': rid, 'with_aiden': True}
    if action == 'reaction_triggered':
        who = str(ru.get('who') or '').strip()
        return {'rumor_id': rid, 'triggered_reactions': [who]} if who else None
    if action == 'close':
        return {'rumor_id': rid, 'status': 'closed'}
    if action == 'add_circle':
        circle = str(ru.get('circle') or '').strip()
        return {'rumor_id': rid, 'add_circles': [circle]} if circle else None
    if action == 'add_version':
        text = str(ru.get('text') or '').strip()
        if not text:
            return None
        return {'rumor_id': rid, 'add_version': {'text': text, 'circle': str(ru.get('circle') or '').strip()}}
    return None


def split_turns_into_chunks(turns: list[dict], *, max_chunk_turns: int = MAX_CHUNK_TURNS) -> list[dict]:
    """Split a chronological list of turns by location boundaries and max_chunk_turns."""
    if not turns:
        return []
    groups: list[tuple[str, list[dict]]] = []
    for t in turns:
        pk = str(t.get('place_key') or '').strip()
        if not groups:
            groups.append((pk, [t]))
        else:
            prev_pk, prev_list = groups[-1]
            if pk and prev_pk and pk != prev_pk:
                groups.append((pk, [t]))
            else:
                if not prev_pk and pk:
                    groups[-1] = (pk, prev_list)
                prev_list.append(t)

    chunks: list[dict] = []
    for pk, g_turns in groups:
        for i in range(0, len(g_turns), max(1, max_chunk_turns)):
            sub = g_turns[i:i + max(1, max_chunk_turns)]
            chunk_date = ''
            for t in sub:
                td = _clean_game_date(t.get('game_date'))
                if td:
                    chunk_date = td
            chunks.append({
                'chunk_index': len(chunks) + 1,
                'place_key': pk,
                'game_date': chunk_date,
                'seq_start': sub[0].get('seq'),
                'seq_end': sub[-1].get('seq'),
                'turns': sub,
            })
    return chunks


def _extract_full_rel(sheet: dict, protagonist_id: str) -> str:
    rmap = sheet.get('relationships') if isinstance(sheet.get('relationships'), dict) else {}
    rp = rmap.get(protagonist_id) if protagonist_id else None
    if isinstance(rp, dict):
        rtxt = str(rp.get('text') or rp.get('summary') or '').strip()
        if rtxt:
            return rtxt
    elif isinstance(rp, str) and rp.strip():
        return rp.strip()
    return str(sheet.get('relationship') or '').strip()


class TwoStepReview:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view
        self.campaign = pipeline.campaign

    def build_source_snapshot(self, *, call_ids: list[str] | None = None, max_turns: int = 20) -> dict:
        """Build a clean snapshot strictly from confirmed `applied` turns (never undone/regenerated)."""
        with self.pipeline.db_lock:
            commit_id = active_commit(self.db)
            state = self.view.state(commit_id)
            rmeta = state.get('review_meta') or {}
            all_turns = self.pipeline.ledger.list_turns_with_status(
                self.tree,
                accepted_calls=set(rmeta.get('accepted_calls') or []),
                undo_calls=set(rmeta.get('undo_calls') or []),
                limit=max(120, max_turns * 4),
            )
            # Chronological order for review reading
            all_turns.reverse()
            wanted = set(call_ids) if call_ids else None
            turns = []
            latest_game_date = ''
            latest_game_clock = ''
            for t in all_turns:
                if wanted is not None:
                    if t['call_id'] not in wanted:
                        continue
                    if t['status'] not in ('applied', 'applied_reviewed'):
                        continue
                else:
                    if t['status'] != 'applied':
                        continue
                turn_date = t['game_clock'][:10]
                if turn_date:
                    latest_game_date = turn_date
                    latest_game_clock = t['game_clock']
                row = self.db.execute('SELECT roster_json,packet_json FROM director_log WHERE call_id=?',
                                      (t['call_id'],)).fetchone()
                try:
                    roster = json.loads(row[0]) if row and row[0] else None
                    packet = json.loads(row[1]) if row and row[1] else {}
                except ValueError:
                    roster = None
                    packet = {}
                turns.append({
                    'call_id': t['call_id'],
                    'seq': t['seq'],
                    'place_key': t['place_key'],
                    'game_date': turn_date,
                    'present_actors': roster if isinstance(roster, list) else None,
                    'active_node_id': packet.get('active_node_id', '') if isinstance(packet, dict) else '',
                    'activation_id': packet.get('activation_id', '') if isinstance(packet, dict) else '',
                    'player_action': t['player_action'][:1000],
                    'story': t['story'][:3500],
                })
                if wanted is None and len(turns) >= max_turns:
                    break

            scene_clock = str((state.get('scene') or {}).get('clock') or '')
            current_date = latest_game_date or scene_clock[:10] or self.campaign.calendar.default_date

            active_hooks = [
                {'id': hid, 'actor_id': h.get('actor_id'), 'title': h.get('title'), 'text': h.get('text'), 'status': h.get('status')}
                for hid, h in (state.get('hooks') or {}).items()
                if isinstance(h, dict) and h.get('status') in ('active', 'touched')
            ]
            return {
                'commit_id': commit_id,
                'ledger_snapshot': True,
                'current_date': current_date,
                'current_clock': latest_game_clock or scene_clock,
                'protagonist': {'id': self.campaign.protagonist.id, 'name': self.campaign.protagonist.name},
                'turns': turns,
                'active_hooks': active_hooks[:35],
            }

    def run_review(self, *, call_ids: list[str] | None = None, source_snapshot: dict | None = None, operator_hint: str = '') -> dict:
        """Execute chunked Step 1 + rich delta Step 2 over selected applied turns."""
        hint = str(operator_hint or '').strip()[:1200]
        with self.pipeline.review_lock:
            snap = source_snapshot if source_snapshot is not None else self.build_source_snapshot(call_ids=call_ids)
            commit_id = int(snap['commit_id'])
            job_id = f'rev_{uuid.uuid4().hex[:12]}'
            now = utc_now()

            with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
                self.db.execute(
                    'INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, created_at) '
                    "VALUES(?, ?, 'scene_review_2step', 'running', ?, ?)",
                    (job_id, commit_id, node_text(self.tree.put(snap)), now),
                )

            try:
                with self.pipeline.db_lock:
                    cur_state = self.view.state(commit_id)
                    cards = self.view.cards(commit_id)

                cur_sheets = (cur_state.get('characters') or {}).get('sheets') or {}
                pid = self.pipeline.campaign.protagonist.id
                pname = self.pipeline.campaign.protagonist.name
                premise = list(self.pipeline.campaign.premise)
                cast_directory = {
                    aid: str((cards.get(aid) or {}).get('name') or (cur_sheets.get(aid) or {}).get('name') or aid)
                    for aid in sorted(set(cards.keys()) | set(cur_sheets.keys()))
                }

                # ---- Step 1: Auto-chunked by location & ~15-turn windows ----
                raw_turns = list(snap.get('turns') or [])
                chunks = split_turns_into_chunks(raw_turns, max_chunk_turns=MAX_CHUNK_TURNS)
                if not chunks:
                    chunks = [{'chunk_index': 1, 'place_key': '', 'seq_start': None, 'seq_end': None, 'turns': []}]

                merged_episodes: list[dict] = []
                changes_by_conflict: dict[str | frozenset[str], dict] = {}
                merged_hook_updates: dict[str, dict] = {}
                merged_recaps: list[str] = []
                chunk_recaps: list[dict] = []
                participant_notes_map: dict[str, list[str]] = {}
                chunks_meta: list[dict] = []

                step1_system = (
                    'Ты внимательный редактор памяти RPG (Шаг 1 из 2 — разбор под-сцены).\n'
                    'Верни строго JSON:\n'
                    '{"episodes": [{"text": str, "known_by": ["actor_id"], "visibility": "public"|"restricted"|"secret", "important": bool, "date": "YYYY-MM-DD"}], '
                    '"participant_notes": [{"actor_id": str, "highlights": "конкретно: что сказал, возразил, узнал, почувствовал или сделал этот NPC"}], '
                    '"conflicts": [{"id": str, "actor_a": str, "actor_b": str, "severity": "tension"|"rift"|"hot", "action": "open"|"escalate"|"cool"|"resolve", "summary": str, "trigger": str, "evidence": str}], '
                    '"hook_updates": [{"hook_id": str, "action": "resolve"|"suppress"|"cooldown", "reason": str}], '
                    '"recap": str}.\n'
                    'СТРОГИЕ ПРАВИЛА:\n'
                    '1. БАЛАНС ДЕТАЛИЗАЦИИ ЭПИЗОДОВ: на один чанк (до 15 ходов) выделяй 3–6 ёмких, содержательных эпизодов — объединяй соседние ходы одной темы в цельный эпизод, но НЕ сваривай всю сцену в 1 сухой абзац и НЕ плоди по отдельному эпизоду на каждую мелкую реплику! Внутри эпизодов обязательно сохраняй яркие бытовые детали, шутки, памятные образы и конкретные аргументы участников.\n'
                    '2. Для каждого эпизода указывай точный список `known_by` (латинские id из cast_directory), кто реально видел/слышал именно этот момент. '
                    'Поле `visibility` по умолчанию СТАВЬ `"restricted"` для любых частных/локальных бесед, тренировок и встреч; `"secret"` для тайн; `"public"` ТОЛЬКО для событий на глазах толпы или всей академии.\n'
                    '3. Поле "date" ОБЯЗАТЕЛЬНО заполни игровой датой из turns[].game_date или current_date (формат YYYY-MM-DD).\n'
                    '4. Поле "important" по умолчанию FALSE! Ставь true ТОЛЬКО для редких переломных вех кампании (клятва, гибель, раскрытие главной тайны, резкий перелом отношений), НЕ для обычных бесед или тренировок.\n'
                    '5. НАПРАВЛЕННЫЕ КОНФЛИКТЫ (`conflicts`, пара `actor_a` ↔ `actor_b` — может быть NPC↔протагонист ИЛИ NPC↔NPC!):\n'
                    '   - НЕ добавляй сюда вежливые учебные дебаты без личного осадка и внутренние сомнения одного человека.\n'
                    '   - `tension` — реальный личный укол, холодок или задетое самолюбие между двумя людьми (например, двое NPC публично задели друг друга).\n'
                    '   - `rift` — настоящая личная ссора/обида/разрыв между `actor_a` и `actor_b` (блокирует бытовые поводы только между этой парой!).\n'
                    '   - `hot` — горячий открытый конфликт, готовый вспыхнуть при следующей встрече.\n'
                    '   - Проверяй `existing_conflicts`: если пара помирилась — верни их `id` с `action="resolve"`; если накал вырос — `action="escalate"`; если остыло — `action="cool"`.\n'
                    '   - Для изменения укажи обоих участников, точный id и дословную цитату evidence из story общего хода. '
                    'Для resolve нужно явное примирение, для cool — конкретный жест сближения. '
                    'Если auto_cooled=true, всё равно предложи cool при таком жесте. '
                    'Давность, молчание и присутствие вдвоём сами по себе ничего не решают. Если изменений нет, пропусти пару.\n'
                    '6. В `participant_notes` перечисли ключевых NPC этой под-сцены с их конкретными репликами/действиями — на это будет опираться Шаг 2.\n'
                    '7. Проверь active_hooks: отыгранный повод — resolve. Временную паузу из-за ссоры движок учитывает сам. '
                    'Предлагай suppress только для повода, окончательно потерявшего смысл.\n'
                    '8. Соблюдай пол и род персонажей из campaign_premise (проверяй род каждого NPC!).\n'
                    '9. Если значимую вещь передали, оставили, потеряли или явно заметили, сохрани '
                    'в эпизоде конкретное действие, держателя и тех, кто действительно его видел. '
                    'Не записывай всех присутствующих свидетелями.\n'
                    '10. КАТЕГОРИЧЕСКИ НЕ оставляй в текстах `episodes` относительные слова времени («сегодня», «завтра», '
                    '«послезавтра», «вчера») — всегда пересчитывай их в конкретную дату относительно `current_date` '
                    '(если передано `calendar_months`, используй местные названия месяцев мира, например «2-го дня Луны Гирлянд (1180-06-02)» вместо «завтра»).\n'
                    '11. Если в запросе передано поле `operator_hint` — это прямое указание ведущего, на что обратить особое внимание и что нельзя упустить.'
                )
                cal_rule_rev = render_calendar_months_rule(self.campaign.calendar)

                total_chunks = len(chunks)
                for ch in chunks:
                    ch_date = _clean_game_date(ch.get('game_date')) or _clean_game_date(snap.get('current_date'))
                    existing_conflicts = scene_conflicts(
                        cur_state, ch['turns'], pid, ch_date,
                        self.campaign.calendar.leap_years,
                    )
                    chunk_payload = {
                        'chunk': f"{ch['chunk_index']}/{total_chunks}",
                        'place_key': ch['place_key'],
                        'current_date': ch_date or (snap.get('current_date') or ''),
                        'protagonist': snap.get('protagonist'),
                        'campaign_premise': premise,
                        'cast_directory': cast_directory,
                        'active_hooks': snap.get('active_hooks') or [],
                        'existing_conflicts': existing_conflicts,
                        'turns': [{k: v for k, v in turn.items() if k not in ('active_node_id', 'activation_id')}
                                  for turn in ch['turns']],
                    }
                    if cal_rule_rev:
                        chunk_payload['calendar_months'] = cal_rule_rev
                    if hint:
                        chunk_payload['operator_hint'] = hint
                    purpose = (
                        f"Разбор сцены · Шаг 1 ({ch['chunk_index']}/{total_chunks})"
                        if total_chunks > 1
                        else 'Разбор сцены · Шаг 1 (эпизоды, поводы)'
                    )
                    s1_resp = self.pipeline.dispatch_llm(
                        'review',
                        {
                            'messages': [
                                {'role': 'system', 'content': step1_system},
                                {'role': 'user', 'content': json.dumps(chunk_payload, ensure_ascii=False)},
                            ],
                            'temperature': 0.15,
                        },
                        purpose=purpose,
                    )
                    part = _parse_json_reply(extract_assistant_content(s1_resp))

                    part_eps = [e for e in (part.get('episodes') or []) if isinstance(e, dict) and e.get('text')]
                    for ep in part_eps:
                        kb = [_resolve_actor_id(str(x), cards, cur_sheets) for x in (ep.get('known_by') or []) if str(x).strip()]
                        ep['known_by'] = list(dict.fromkeys(kb))
                        ep_date = _clean_game_date(ep.get('date') or ep.get('game_date')) or ch_date
                        ep['date'] = ep_date
                        ep['game_date'] = ep_date
                        merged_episodes.append(ep)

                    for pn in (part.get('participant_notes') or []):
                        if not isinstance(pn, dict):
                            continue
                        aid = _resolve_actor_id(str(pn.get('actor_id') or ''), cards, cur_sheets)
                        hl = str(pn.get('highlights') or pn.get('text') or '').strip()
                        if aid and aid != pid and hl:
                            participant_notes_map.setdefault(aid, []).append(hl)

                    for cf in (part.get('conflicts') or []):
                        if isinstance(cf, dict):
                            had_actor_b = bool(cf.get('actor_b'))
                            a = _resolve_actor_id(str(cf.get('actor_a') or cf.get('actor_id') or ''), cards, cur_sheets)
                            b = _resolve_actor_id(str(cf.get('actor_b') or ''), cards, cur_sheets)
                            if a and not b and a != pid and (cf.get('action') or 'open') == 'open':
                                b = pid
                            if a and b and a != b:
                                cf['actor_a'] = a
                                cf['actor_b'] = b
                                cf['actor_id'] = a if a != pid else b
                                cf['severity'] = str(cf.get('severity') or ('rift' if not had_actor_b else 'tension')).strip().lower()
                                cf['action'] = str(cf.get('action') or 'open').strip().lower()
                                change = proposal(cf, existing_conflicts, ch['turns'], pid,
                                                  current_day=ch_date)
                                if change:
                                    # Later chunks can revise an earlier recommendation for the same conflict.
                                    key = change['id'] or frozenset((a, b))
                                    changes_by_conflict[key] = change

                    for hu in (part.get('hook_updates') or []):
                        if isinstance(hu, dict) and hu.get('hook_id'):
                            merged_hook_updates[str(hu['hook_id'])] = hu

                    rec = str(part.get('recap') or '').strip()
                    if rec:
                        merged_recaps.append(rec)
                        ch_npcs = sorted({
                            a for a in (
                                [a for t in ch['turns'] for a in (t.get('present_actors') or [])]
                                + [a for ep in part_eps for a in (ep.get('known_by') or [])]
                            )
                            if a and a != pid
                        })
                        chunk_recaps.append({
                            'summary': rec,
                            'place_key': ch['place_key'],
                            'game_date': ch_date,
                            'present_actors': ch_npcs,
                        })

                    chunks_meta.append({
                        'index': ch['chunk_index'],
                        'place_key': ch['place_key'],
                        'turns': len(ch['turns']),
                        'seq_start': ch['seq_start'],
                        'seq_end': ch['seq_end'],
                        'episodes_found': len(part_eps),
                    })

                participant_notes = [
                    {'actor_id': aid, 'name': cast_directory.get(aid, aid), 'highlights': ' | '.join(notes)}
                    for aid, notes in participant_notes_map.items()
                ]
                merged_conflicts = list(changes_by_conflict.values())
                step1 = {
                    'episodes': merged_episodes,
                    'participant_notes': participant_notes,
                    'conflicts': merged_conflicts,
                    'hook_updates': list(merged_hook_updates.values()),
                    'recap': ' '.join(merged_recaps).strip(),
                    'chunk_recaps': chunk_recaps,
                    'chunks_meta': chunks_meta,
                }

                # ---- Step 2: Scoped to involved participants, FULL relationships (no truncation!), existing beliefs/lives/goals/bonds/facts ----
                involved_set: set[str] = set(participant_notes_map.keys())
                for ep in merged_episodes:
                    for x in (ep.get('known_by') or []):
                        if x and x != pid:
                            involved_set.add(x)
                for cf in merged_conflicts:
                    involved_set.update({cf['actor_a'], cf['actor_b']} - {pid})
                involved_actors = sorted(involved_set)

                existing_rels: dict[str, str] = {}
                existing_goals: dict[str, str] = {}
                existing_lives: dict[str, dict] = {}
                existing_beliefs: dict[str, list[dict]] = {}
                beliefs_root = cur_state.get('beliefs') or {}
                lives_root = (cur_state.get('world_state') or {}).get('lives') or {}

                for aid in involved_actors:
                    sh = cur_sheets.get(aid) if isinstance(cur_sheets.get(aid), dict) else {}
                    rtxt = _extract_full_rel(sh, pid)
                    if rtxt:
                        existing_rels[aid] = rtxt  # FULL text — NEVER truncated!
                    gtxt = str(sh.get('current_goal') or '').strip()
                    if gtxt:
                        existing_goals[aid] = gtxt
                    lv = lives_root.get(aid)
                    if isinstance(lv, dict):
                        cur_f = str(lv.get('current_focus') or lv.get('now') or lv.get('text') or '').strip()
                        nxt_f = str(lv.get('next') or lv.get('notes') or '').strip()
                        if cur_f or nxt_f:
                            existing_lives[aid] = {'now': cur_f[:260], 'next': nxt_f[:200]}
                    bm = beliefs_root.get(aid)
                    if isinstance(bm, dict):
                        act_b = [
                            (bid, b) for bid, b in bm.items()
                            if isinstance(b, dict) and b.get('status') in (None, 'active')
                        ]
                        act_b.sort(key=lambda kv: str(kv[1].get('updated_at') or ''))
                        existing_beliefs[aid] = [
                            {'id': bid, 'kind': str(b.get('belief_kind') or 'fact'), 'text': str(b.get('text') or '')[:220]}
                            for bid, b in act_b[-15:]
                        ]

                existing_bonds = [
                    {
                        'actor_a': b.get('actor_a'), 'actor_b': b.get('actor_b'),
                        'tone': b.get('tone') or '', 'summary': str(b.get('summary') or '')[:200],
                    }
                    for b in list_bonds(cur_state)
                    if b.get('actor_a') in involved_set and b.get('actor_b') in involved_set
                ][:20]

                existing_pc_facts = [
                    {'id': fid, 'title': str(f.get('title') or fid), 'known_by': list(f.get('known_by') or [])}
                    for fid, f in ((cur_state.get('knowledge') or {}).get('items') or {}).items()
                    if isinstance(f, dict)
                    and f.get('source_domain') == 'protagonist_facts'
                    and not f.get('retired')
                    and str(f.get('status') or 'active') not in ('off', 'archived', 'retired')
                ][:25]

                open_commitments = [
                    {
                        'id': cid_k,
                        'text': str(c.get('text') or '')[:200],
                        'date': _clean_game_date(c.get('date') or c.get('game_date') or c.get('created_day')),
                        'due': _clean_game_date(c.get('due') or c.get('deadline') or c.get('comes')),
                    }
                    for cid_k, c in ((cur_state.get('commitments') or {}).get('items') or {}).items()
                    if isinstance(c, dict) and str(c.get('status') or 'open').lower() not in ('completed', 'played', 'cancelled', 'expired')
                ][:20]

                cur_date_s2 = _clean_game_date(snap.get('current_date'))
                schedule_obj = (cur_state.get('commitments') or {}).get('schedule') or {}
                week_anchor = schedule_obj.get('week') if isinstance(schedule_obj, dict) else None
                clk_s2 = clock_summary(cur_date_s2, self.campaign.calendar, anchor=week_anchor) if cur_date_s2 else {}
                cur_weekday_s2 = str(clk_s2.get('weekday') or clk_s2.get('weekday_name') or '')
                all_rumors_list = list_rumors(cur_state, current_day=cur_date_s2, calendar=self.campaign.calendar)
                all_rumors_by_id = {rm['id']: rm for rm in all_rumors_list if isinstance(rm, dict) and rm.get('id')}
                active_rumors_ctx = [
                    {
                        'id': rm['id'],
                        'title': str(rm.get('title') or '')[:100],
                        'text': str(rm.get('text') or '')[:260],
                        'circles': list(rm.get('circles') or []),
                        'with_aiden': bool(rm.get('with_aiden')),
                        'stage': str(rm.get('stage') or 'fresh'),
                        'untriggered_reactions': [
                            {'who': str(rc.get('who') or ''), 'what': str(rc.get('what') or '')[:140]}
                            for rc in (rm.get('reactions') or [])
                            if isinstance(rc, dict) and not rc.get('triggered')
                        ],
                    }
                    for rm in all_rumors_list
                    if isinstance(rm, dict) and rm.get('status') == 'active'
                ][:30]
                rumor_circle_keys_str = '|'.join(_rumor_circle_keys())

                involved_cast_brief = {
                    aid: {
                        'name': cast_directory.get(aid, aid),
                        'brief': str((cards.get(aid) or {}).get('profile') or '').split('\n\n')[0][:180],
                    }
                    for aid in involved_actors
                }

                step2_system = (
                    'Ты редактор долгосрочной памяти RPG (Шаг 2 из 2). На основе итогов Шага 1 и текущего состояния базы верни строго JSON:\n'
                    '{\n'
                    '  "belief_updates": [{"action": "update"|"add", "actor_id": str, "belief_id": str, "text": str, "belief_kind": str, "evidence": str, "change_reason": str, "available_from": str}],\n'
                    '  "relationship_updates": [{"actor_id": str, "why_changed": str, "addition": str}],\n'
                    '  "life_updates": [{"actor_id": str, "now": str, "next": str, "why": str}],\n'
                    '  "goal_updates": [{"actor_id": str, "why_changed": str, "current_goal": str}],\n'
                    '  "bond_updates": [{"actor_a": str, "actor_b": str, "tone": "warm"|"neutral"|"tense"|"rival", "summary": str}],\n'
                    '  "protagonist_facts": [{"id": str, "title": str, "truth": str, "known_by": [str], "version_text": str, "heard_by": [str]}],\n'
                    '  "commitments": [{"id": str, "text": str, "promised_to": ["actor_id"], "status": "open"|"completed", "date": "YYYY-MM-DD", "due": "YYYY-MM-DD"}],\n'
                    f'  "rumors": [{{"title": str, "text": str, "truth": "true"|"partial"|"false"|"unknown", "note": str, "about": ["actor_id"], "circles": ["{rumor_circle_keys_str}"], "spread": "none"|"slow"|"normal"|"fast", "fade_days": int, "reactions": [{{"who": "actor_id", "what": str}}]}}],\n'
                    '  "rumor_updates": [{"rumor_id": str, "action": "heard_by_aiden"|"reaction_triggered"|"close"|"add_version", "who": str, "circle": str, "text": str, "reason": str}],\n'
                    f'  "lore_candidates": [{LORE_SCHEMA}],\n'
                    f'  "keepsake_updates": [{keepsakes.SCHEMA}],\n'
                    f'  "story_node_updates": [{story_nodes.SCHEMA}],\n'
                    f'  "quest_updates": [{QUEST_REVIEW_SCHEMA}],\n'
                    f'  "new_quests": [{NEW_QUEST_REVIEW_SCHEMA}],\n'
                    '  "new_hooks": [{"id": str, "actor_id": str, "target_ids": [str], "title": str, "text": str, "kind": str, "created_day": "YYYY-MM-DD", "expires_day": "YYYY-MM-DD"}]\n'
                    '}\n'
                    'СТРОГИЕ ПРАВИЛА:\n'
                    '1. УБЕЖДЕНИЯ (belief_updates): сначала проверяй `existing_beliefs[actor_id]`. Если тема уже есть — используй `action="update"` и ТОТ ЖЕ `belief_id`, обновляя формулировку вместо создания дубля! Новое `action="add"` создавай только для реально новой темы. Поле `available_from` заполняй игровой датой `current_date` (YYYY-MM-DD).\n'
                    f'2. ОТНОШЕНИЯ К {pname.upper()} (relationship_updates) — ОЧЕНЬ ЛЕНИВЫЙ ПОРОГ, ПРО ЧУВСТВА (НЕ СОБЫТИЯ) И ТОЛЬКО ПРО {pname.upper()}!\n'
                    f'   - В обычной бытовой, учебной или тренировочной сцене этот список ДОЛЖЕН БЫТЬ ПУСТЫМ (`[]`)! Включай максимум 0–2 NPC и ТОЛЬКО при реально весомом личном сдвиге (перелом доверия, откровенность, ссора/примирение, спасение, новая степень близости). Строго не более 1 записи на одного `actor_id`!\n'
                    f'   - КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать сюда хронологию событий, календарные даты (вроде «1 июня...»), относительные слова времени («сегодня», «завтра», «вчера», «этой ночью» — досье живёт неделями и месяцами!) и бытовые поручения (вроде «попросил заказать кофе», «на уроке рассказал про...») — события живут в `episodes`, а поручения и планы — в `life_updates`!\n'
                    f'   - Отношения МЕЖДУ ДВУМЯ NPC (например Хьюберт↔Фердинанд) или отношение NPC к группе/классу сюда КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНЫ — они идут ТОЛЬКО в `bond_updates`!\n'
                    f'   - НЕ пиши односторонние панегирики и лесть — сохраняй естественный скепсис, раздражение, оговорки, личные границы и трение наравне с уважением и теплом, если они проявились в сцене.\n'
                    f'   - В поле `addition` напиши ТОЛЬКО 1–2 новых предложения про устойчивые ЧУВСТВА, доверие, личную дистанцию и восприятие {pname} (с его упоминанием). Старый текст переписывать НЕ нужно — коннектор сам сохранит прошлое досье целиком и приклеит твоё `addition` в конец!\n'
                    '3. ЧЕМ ЖИВУТ NPC (life_updates) — ТОЛЬКО ДОЛГОВРЕМЕННАЯ ЖИЗНЬ «ЗА КАДРОМ» (на дни и неделю, а НЕ план на ближайший час!):\n'
                    '   - Сюда идут устойчивые за-кадровые линии и проекты NPC: исследования, тренировки, ремесло, переписка, семейные дела, тайные хлопоты, подготовка к крупному делу.\n'
                    '   - КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать сюда сиюминутные действия, позы, комнаты и планы на сегодня-вечер (вроде «сейчас лежит в комнате», «в семь пойти в парную», «ужинать вечером», «домыть посуду») — иначе это протухает на следующем же ходу!\n'
                    '   - Если сцена НЕ сдвинула долговременную за-кадровую линию NPC, НЕ включай этого NPC в `life_updates` (оставь список пустым `[]` или обнови максимум 1–2 NPC). Опирайся на `existing_lives`.\n'
                    '4. ДОЛГОСРОЧНЫЕ ЦЕЛИ (goal_updates) — ОЧЕНЬ РЕДКО (0–1 запись): ТОЛЬКО если у NPC реально перестроился крупный жизненный вектор на недели и месяцы! '
                    'КАТЕГОРИЧЕСКИ НЕ записывай сюда разовые поручения и бытовые планы на сегодня/завтра (вроде «заказать кофе», «пройти вечернюю проверку», «поговорить после обеда», «потренироваться сегодня») — для них есть `life_updates` и `commitments`! '
                    'Обязательно сверяйся с `existing_goals` и НИКОГДА не стирай долгосрочную цель ради сиюминутной задачи.\n'
                    '5. СВЯЗИ NPC↔NPC (bond_updates): опционально (0–2 записи), только если двое NPC (оба НЕ протагонист!) реально поспорили, сблизились или проявили новую динамику друг к другу.\n'
                    f'6. ФАКТЫ ОБ {pname.upper()} (protagonist_facts): опционально, только если в сцене всплыл новый факт/секрет о прошлом, способностях или тайне {pname} (или искажённая версия у части слушателей).\n'
                    '7. ОБЯЗАТЕЛЬСТВА (commitments): только реальные договорённости, обещания или общие тайны, а не внутренние намерения одного NPC. '
                    'В `promised_to` указывай ТОЛЬКО id тех NPC, которые реально присутствовали и заключали этот договор (НЕ добавляй тех, кого просто упомянули за глаза!). '
                    'ОБЯЗАТЕЛЬНО заполняй `date` = `current_date` (когда договорились, YYYY-MM-DD). Если в сцене прозвучал срок («завтра», «послезавтра», «утром следующего дня», «в субботу», конкретное число) — вычисли точную игровую дату `YYYY-MM-DD` относительно `current_date` и запиши в `due` (если срока нет — оставь `""`). '
                    'Проверяй `open_commitments` — если обещание выполнено, верни его с `status="completed"`.\n'
                    f'8. НОВЫЕ ПОВОДЫ (new_hooks): СТРОГО `actor_id != "{pid}"` и только из участников сцены (или прямо вовлечённых). Указывай `target_ids` (например `["{pid}"]` или `["другой_npc"]`), `created_day` = `current_date`, а если повод привязан ко дню — `expires_day` (YYYY-MM-DD). Без готовых сценариев. В `title` и `text` НЕ пиши относительные слова («сегодня», «завтра», «послезавтра», «вчера») — пересчитывай их в точную дату относительно `current_date` (с местными названиями месяцев из `calendar_months`, если переданы)!\n'
                    '9. Строго соблюдай пол и род персонажей из campaign_premise и involved_cast.\n'
                    '10. lore_candidates обычно пуст. Предлагай статью только если сцена установила '
                    'новый устойчивый факт об устройстве мира, обычае или истории. Исключи слухи, '
                    'гипотезы, личные события и планы. ' + LORE_RULES + keepsakes.RULES + story_nodes.RULES + '\n'
                    '11. СЛУХИ МИРА (rumors и rumor_updates): сначала проверяй `active_rumors`, чтобы не создавать дубли! '
                    'В `rumors` предлагай новый слух только если в сцене реально родилась молва; указывай `circles` из допустимых ключей, '
                    'в `text` пиши саму молву, опционально в `initial_version` — сразу искажённый пересказ, а в `note` — закулисную заметку для ГМ (не уходит Писателю). '
                    'В `rumor_updates` отмечай изменения для УЖЕ существующих `active_rumors`: '
                    f'`heard_by_aiden` ({pname} и указанный `who` обсудили слух), `reaction_triggered` (сработала незакрытая реакция `who`), '
                    '`add_circle` (слух реально пересказали в круг `circle`), `close` (слух опровергнут/исчерпан), `add_version` (появилась новая искажённая версия `text` в кругу `circle`). Если ничего не менялось — верни `[]`.\n'
                    '12. ЖИВЫЕ КВЕСТЫ (quest_updates и new_quests): сверяйся с `active_quests`! '
                    'В `quest_updates` фиксируй: (а) `add_known` — новые установленные факты, включая конкретные детали, '
                    'которые Писатель сам придумал в сцене (имена, приметы, улики, даты, договоры), с точной `date` и `known_by` '
                    '(кто из участников реально узнал факт); (б) `discover_clues` — id скрытых улик из `hidden_clues`, которые '
                    'были реально обнаружены в сцене; (в) `add_leads` / `close_leads` и `world_pressure`; '
                    '(г) `gm_updates` — только если импровизация сцены реально сдвинула закулисный расклад (иначе пусто). '
                    'В `new_quests` предлагай новый квест ТОЛЬКО если завязалась крупная многоходовая арка или расследование (обычно `[]`).\n'
                    '13. Если в запросе передано поле `operator_hint` — это прямое указание ведущего, на что обратить особое внимание и что нельзя упустить.'
                )

                active_quests_ctx = quests_for_review_context(
                    cur_state,
                    involved_actors=involved_actors,
                    place_key=str((raw_turns[-1].get('place_key') if raw_turns else '') or ''),
                )

                step2_payload = {
                    'current_date': cur_date_s2,
                    'current_weekday': cur_weekday_s2,
                    'active_nodes': story_nodes.active_nodes(cur_state, snap),
                    'existing_keepsakes': keepsakes.existing_keepsakes(cur_state),
                    'existing_titles': [a['title'] for a in get_lore(cur_state)['items'].values()],
                    'factions': self.pipeline.campaign.factions,
                    'step1': step1,
                    'protagonist': snap['protagonist'],
                    'campaign_premise': premise,
                    'involved_cast': involved_cast_brief,
                    'existing_relationships': existing_rels,
                    'existing_goals': existing_goals,
                    'existing_lives': existing_lives,
                    'existing_beliefs': existing_beliefs,
                    'existing_bonds': existing_bonds,
                    'existing_protagonist_facts': existing_pc_facts,
                    'open_commitments': open_commitments,
                    'active_rumors': active_rumors_ctx,
                    'active_quests': active_quests_ctx,
                }
                if cal_rule_rev:
                    step2_payload['calendar_months'] = cal_rule_rev
                if hint:
                    step2_payload['operator_hint'] = hint
                step2_resp = self.pipeline.dispatch_llm(
                    'review',
                    {
                        'messages': [
                            {'role': 'system', 'content': step2_system},
                            {'role': 'user', 'content': json.dumps(step2_payload, ensure_ascii=False)},
                        ],
                        'temperature': 0.1,
                    },
                    purpose='Разбор сцены · Шаг 2 (убеждения, отношения, жизни, связи)',
                )
                step2 = _parse_json_reply(extract_assistant_content(step2_resp))
                step2['story_node_updates'] = story_nodes.clean_updates(
                    step2.get('story_node_updates'), step2_payload['active_nodes'])
                witnesses = {a for t in raw_turns for a in t.get('present_actors') or []} | {pid}
                step2['keepsake_updates'] = keepsakes.clean_updates(
                    step2.get('keepsake_updates'), cur_state,
                    actor_names(self.campaign, cur_state, cards), witnesses,
                )
                step2['lore_candidates'] = clean_drafts(
                    step2.get('lore_candidates'), source='review', actor_ids=involved_actors,
                    factions=self.pipeline.campaign.factions,
                )
                q_updates, q_new = clean_review_quest_updates(
                    step2.get('quest_updates'),
                    step2.get('new_quests'),
                    cur_state,
                    cards,
                    cur_sheets,
                    current_day=cur_date_s2,
                    protagonist_id=pid,
                )
                step2['quest_updates'] = q_updates
                step2['new_quests'] = q_new

                # Normalize actor IDs & attach `before` snapshots for clean UI diffs
                norm_beliefs = []
                for bu in (step2.get('belief_updates') or []):
                    if not isinstance(bu, dict) or not bu.get('text'):
                        continue
                    aid = _resolve_actor_id(str(bu.get('actor_id') or ''), cards, cur_sheets)
                    if not aid or aid == pid:
                        continue
                    bu['actor_id'] = aid
                    bid = str(bu.get('belief_id') or '').strip()
                    prev_b = (beliefs_root.get(aid) or {}).get(bid) if (bid and isinstance(beliefs_root.get(aid), dict)) else None
                    if isinstance(prev_b, dict) and prev_b.get('text'):
                        bu['action'] = 'update'
                        bu['before_text'] = str(prev_b['text'])
                    else:
                        bu['action'] = bu.get('action') or 'add'
                        bu['before_text'] = ''
                    bu['available_from'] = _clean_game_date(bu.get('available_from')) or cur_date_s2
                    bu['game_date'] = _clean_game_date(bu.get('game_date')) or cur_date_s2
                    norm_beliefs.append(bu)
                step2['belief_updates'] = norm_beliefs

                # Support both v2 (`relationship_updates` with incremental `addition` + `goal_updates`) and legacy (`sheet_updates`)
                rel_by_actor: dict[str, dict] = {}
                goal_by_actor: dict[str, dict] = {}
                prot_cfg = self.pipeline.campaign.protagonist
                for ru in (step2.get('relationship_updates') or []):
                    if not isinstance(ru, dict):
                        continue
                    raw_add = str(ru.get('addition') or '').strip()
                    raw_rel = str(ru.get('relationship') or '').strip()
                    if not raw_add and not raw_rel:
                        continue
                    aid = _resolve_actor_id(str(ru.get('actor_id') or ''), cards, cur_sheets)
                    if not aid or aid == pid:
                        continue
                    why = str(ru.get('why_changed') or '').strip()
                    check_blob = f'{why} {raw_add or raw_rel}'
                    if _is_npc_to_npc_bleed(check_blob, aid, prot_cfg, cards, cur_sheets):
                        continue
                    before_rel = existing_rels.get(aid) or _extract_full_rel(cur_sheets.get(aid) or {}, pid)
                    if aid in rel_by_actor:
                        # Deduplicate: merge additional sentence onto existing entry for the same actor
                        prev_entry = rel_by_actor[aid]
                        merged_txt, warn = _merge_relationship_addition(prev_entry['relationship'], raw_add or raw_rel, '')
                        prev_entry['relationship'] = merged_txt
                        if why and why not in prev_entry.get('why_changed', ''):
                            prev_entry['why_changed'] = f"{prev_entry['why_changed']} / {why}".strip(' /')
                        if not warn and not prev_entry.get('warning') and _looks_like_event_log_rel(raw_add or raw_rel):
                            warn = 'Похоже на пересказ события/даты или привязку к «сегодня/завтра/этой ночью» вместо устойчивого сдвига чувств — проверь!'
                        if warn and not prev_entry.get('warning'):
                            prev_entry['warning'] = warn
                    else:
                        merged_txt, warn = _merge_relationship_addition(before_rel, raw_add, raw_rel)
                        if merged_txt == before_rel:
                            continue
                        if not warn and _looks_like_event_log_rel(raw_add or raw_rel):
                            warn = 'Похоже на пересказ события/даты или привязку к «сегодня/завтра/этой ночью» вместо устойчивого сдвига чувств — проверь!'
                        entry = {
                            'actor_id': aid,
                            'why_changed': why,
                            'addition': raw_add,
                            'relationship': merged_txt,
                            'before_relationship': before_rel,
                            'date': cur_date_s2,
                        }
                        if warn:
                            entry['warning'] = warn
                        rel_by_actor[aid] = entry

                for gu in (step2.get('goal_updates') or []):
                    if not isinstance(gu, dict) or not gu.get('current_goal'):
                        continue
                    aid = _resolve_actor_id(str(gu.get('actor_id') or ''), cards, cur_sheets)
                    if not aid or aid == pid:
                        continue
                    gu['actor_id'] = aid
                    gu['before_goal'] = existing_goals.get(aid) or str((cur_sheets.get(aid) or {}).get('current_goal') or '')
                    gu['date'] = _clean_game_date(gu.get('date')) or cur_date_s2
                    if _is_short_term_goal(str(gu.get('current_goal') or '')):
                        gu['warning'] = 'Похоже на краткосрочное дело (лучше в «Чем живёт»)'
                    goal_by_actor[aid] = gu

                for su in (step2.get('sheet_updates') or []):
                    if not isinstance(su, dict) or not su.get('actor_id'):
                        continue
                    aid = _resolve_actor_id(str(su['actor_id']), cards, cur_sheets)
                    if not aid or aid == pid:
                        continue
                    if su.get('relationship') and aid not in rel_by_actor:
                        raw_r = str(su['relationship']).strip()
                        why = str(su.get('why_changed') or '').strip()
                        if not _is_npc_to_npc_bleed(f'{why} {raw_r}', aid, prot_cfg, cards, cur_sheets):
                            before_rel = existing_rels.get(aid) or _extract_full_rel(cur_sheets.get(aid) or {}, pid)
                            merged_txt, warn = _merge_relationship_addition(before_rel, '', raw_r)
                            entry = {
                                'actor_id': aid,
                                'why_changed': why,
                                'relationship': merged_txt,
                                'before_relationship': before_rel,
                            }
                            if warn:
                                entry['warning'] = warn
                            rel_by_actor[aid] = entry
                    if su.get('current_goal') and aid not in goal_by_actor:
                        goal_by_actor[aid] = {
                            'actor_id': aid,
                            'why_changed': str(su.get('why_changed') or ''),
                            'current_goal': str(su['current_goal']),
                            'before_goal': existing_goals.get(aid) or str((cur_sheets.get(aid) or {}).get('current_goal') or ''),
                        }
                step2['relationship_updates'] = list(rel_by_actor.values())
                step2['goal_updates'] = list(goal_by_actor.values())
                step2.pop('sheet_updates', None)

                life_by_actor: dict[str, dict] = {}
                for lu in (step2.get('life_updates') or []):
                    if not isinstance(lu, dict):
                        continue
                    aid = _resolve_actor_id(str(lu.get('actor_id') or ''), cards, cur_sheets)
                    now_txt = str(lu.get('now') or lu.get('current_focus') or lu.get('text') or '').strip()
                    if not aid or aid == pid or not now_txt:
                        continue
                    prev_lv = existing_lives.get(aid) or {}
                    life_by_actor[aid] = {
                        'actor_id': aid,
                        'now': now_txt,
                        'next': str(lu.get('next') or lu.get('notes') or '').strip(),
                        'why': str(lu.get('why') or '').strip(),
                        'before_now': prev_lv.get('now') or '',
                        'updated_on': _clean_game_date(lu.get('updated_on') or lu.get('date')) or cur_date_s2,
                    }
                step2['life_updates'] = list(life_by_actor.values())

                bond_updates = []
                for bd in (step2.get('bond_updates') or []):
                    if not isinstance(bd, dict) or not (bd.get('summary') or bd.get('text')):
                        continue
                    a = _resolve_actor_id(str(bd.get('actor_a') or ''), cards, cur_sheets)
                    b = _resolve_actor_id(str(bd.get('actor_b') or ''), cards, cur_sheets)
                    if not a or not b or a == b or a == pid or b == pid:
                        continue
                    bond_updates.append({
                        'actor_a': a,
                        'actor_b': b,
                        'tone': str(bd.get('tone') or 'neutral').strip(),
                        'summary': str(bd.get('summary') or bd.get('text') or '').strip(),
                        'date': _clean_game_date(bd.get('date') or bd.get('game_date')) or cur_date_s2,
                    })
                step2['bond_updates'] = bond_updates

                pc_facts = []
                for pf in (step2.get('protagonist_facts') or []):
                    if not isinstance(pf, dict) or not (pf.get('title') or pf.get('truth')):
                        continue
                    kb = [_resolve_actor_id(str(x), cards, cur_sheets) for x in (pf.get('known_by') or []) if str(x).strip()]
                    hb = [_resolve_actor_id(str(x), cards, cur_sheets) for x in (pf.get('heard_by') or []) if str(x).strip()]
                    pc_facts.append({
                        'id': str(pf.get('id') or '').strip(),
                        'title': str(pf.get('title') or '').strip(),
                        'truth': str(pf.get('truth') or '').strip(),
                        'known_by': list(dict.fromkeys(x for x in kb if x != pid)),
                        'version_text': str(pf.get('version_text') or '').strip(),
                        'heard_by': list(dict.fromkeys(x for x in hb if x != pid)),
                        'date': _clean_game_date(pf.get('date') or pf.get('game_date')) or cur_date_s2,
                    })
                step2['protagonist_facts'] = pc_facts

                clean_commitments = []
                for cm in (step2.get('commitments') or []):
                    if not isinstance(cm, dict) or not str(cm.get('text') or '').strip():
                        continue
                    pt_raw = cm.get('promised_to')
                    pt_clean = []
                    if isinstance(pt_raw, list):
                        pt_clean = list(dict.fromkeys(
                            _resolve_actor_id(str(a), cards, cur_sheets)
                            for a in pt_raw if str(a).strip()
                        ))
                        pt_clean = [a for a in pt_clean if a and a != pid]
                    cm_date = _clean_game_date(cm.get('date') or cm.get('game_date') or cm.get('created_day')) or cur_date_s2
                    cm_due = _clean_game_date(cm.get('due') or cm.get('deadline') or cm.get('due_date'))
                    cm_copy = {
                        **cm,
                        'text': str(cm.get('text') or '').strip(),
                        'status': str(cm.get('status') or 'open').strip().lower() or 'open',
                        'date': cm_date,
                        'game_date': cm_date,
                        'due': cm_due,
                        'deadline': cm_due,
                    }
                    if pt_clean or isinstance(pt_raw, list):
                        cm_copy['promised_to'] = pt_clean
                    clean_commitments.append(cm_copy)
                step2['commitments'] = clean_commitments

                clean_hooks = []
                for nh in (step2.get('new_hooks') or []):
                    if not isinstance(nh, dict) or not nh.get('text'):
                        continue
                    aid = _resolve_actor_id(str(nh.get('actor_id') or ''), cards, cur_sheets)
                    if not aid or aid == pid:
                        continue
                    tids = [_resolve_actor_id(str(x), cards, cur_sheets) for x in (nh.get('target_ids') or []) if str(x).strip()]
                    nh['actor_id'] = aid
                    if tids:
                        nh['target_ids'] = list(dict.fromkeys(tids))
                    nh['created_day'] = _clean_game_date(nh.get('created_day') or nh.get('game_date') or nh.get('date')) or cur_date_s2
                    nh['expires_day'] = _clean_game_date(nh.get('expires_day'))
                    clean_hooks.append(nh)
                step2['new_hooks'] = clean_hooks
                norm_rumors = _normalize_step2_rumors(step2.get('rumors'), cards, cur_sheets)
                for rm in norm_rumors:
                    rm['date'] = _clean_game_date(rm.get('date')) or cur_date_s2
                step2['rumors'] = norm_rumors
                step2['rumor_updates'] = _normalize_step2_rumor_updates(
                    step2.get('rumor_updates'), all_rumors_by_id, cards, cur_sheets,
                )

                draft = {
                    'job_id': job_id,
                    'commit_id': commit_id,
                    'current_date': str(snap.get('current_date') or ''),
                    'current_clock': str(snap.get('current_clock') or ''),
                    'source_calls': [t['call_id'] for t in raw_turns],
                    'step1': step1,
                    'step2': step2,
                }
                if hint:
                    draft['operator_hint'] = hint
                with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
                    self.db.execute(
                        "UPDATE assistant_jobs SET status='draft', output_node=? WHERE id=?",
                        (node_text(self.tree.put(draft)), job_id),
                    )
                return draft
            except Exception as exc:
                with transaction(self.db, lock=self.pipeline.db_lock):
                    self.db.execute(
                        "UPDATE assistant_jobs SET status='failed', error=? WHERE id=?",
                        (str(exc)[:500], job_id),
                    )
                raise

    def update_draft(self, job_id: str, updated_draft: dict) -> dict:
        """Allow the operator to edit text inside a pending review draft before accepting."""
        with self.pipeline.review_lock:
            with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
                row = self.db.execute("SELECT status FROM assistant_jobs WHERE id=? AND kind='scene_review_2step'",
                                      (job_id,)).fetchone()
                if row is None or row[0] != 'draft':
                    raise RuntimeError(f'Draft {job_id!r} is not editable.')
                self.db.execute(
                    'UPDATE assistant_jobs SET output_node=? WHERE id=?',
                    (node_text(self.tree.put(updated_draft)), job_id),
                )
            return updated_draft

    def accept_job(self, job_id: str, *, expected_commit: int | None = None, selected: dict | None = None,
                   unlocked: list | None = None) -> int:
        """Apply a review draft atomically in a single commit, supporting selective checkboxes."""
        with self.pipeline.review_lock:
            with self.pipeline.db_lock:
                row = self.db.execute(
                    "SELECT status, output_node, input_node, commit_id FROM assistant_jobs WHERE id=? AND kind='scene_review_2step'",
                    (job_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f'Review job {job_id!r} not found.')
                status, out_node, input_node, base_commit = row
                if status != 'draft':
                    raise RuntimeError(f'Review job {job_id!r} is in status {status!r}, expected draft.')
                draft = deepcopy(self.tree.get(text_node(out_node)))
                base_state = self.view.state(base_commit)
                base_cards = self.view.cards(base_commit)
                original = (base_state.get('world_state') or {}).get('conflicts') or {}
                snapshot = self.tree.get(text_node(input_node)) if input_node else {}
                turns = snapshot.get('turns') or []

            step1 = draft.get('step1') or {}
            step2 = draft.get('step2') or {}
            # Lore, keepsakes and story changes always require explicit approval.
            approved = selected.get('lore_candidates') if isinstance(selected, dict) else None
            indices = {i for i in approved if type(i) is int} if isinstance(approved, list) else set()
            articles = [a for i, a in enumerate(step2.get('lore_candidates') or []) if i in indices]
            approved = selected.get('keepsake_updates') if isinstance(selected, dict) else None
            indices = {i for i in approved if type(i) is int} if isinstance(approved, list) else set()
            updates = [a for i, a in enumerate(step2.get('keepsake_updates') or []) if i in indices]
            approved = selected.get('story_node_updates') if isinstance(selected, dict) else None
            indices = {i for i in approved if type(i) is int} if isinstance(approved, list) else set()
            story_updates = [a for i, a in enumerate(step2.get('story_node_updates') or []) if i in indices]
            if len(story_updates) != len(indices):
                raise ValueError('Список предложений графа изменился. Обнови Разбор.')
            picks = selected.get('conflicts') if isinstance(selected, dict) else None
            if isinstance(picks, list):
                chosen = {i for i in picks if type(i) is int}
                step1['conflicts'] = [c for i, c in enumerate(step1.get('conflicts') or []) if i in chosen]
            else:
                step1['conflicts'] = [c for c in step1.get('conflicts') or []
                                      if str(c.get('action') or 'open').strip().lower() not in ('cool', 'resolve')]
            if isinstance(selected, dict):
                def _pick(lst, key):
                    if key not in selected or selected[key] is None:
                        return list(lst or [])
                    keep = set(int(i) for i in selected[key])
                    return [item for idx, item in enumerate(lst or []) if idx in keep]
                step1['episodes'] = _pick(step1.get('episodes'), 'episodes')
                step1['hook_updates'] = _pick(step1.get('hook_updates'), 'hook_updates')
                step2['belief_updates'] = _pick(step2.get('belief_updates'), 'belief_updates')
                step2['relationship_updates'] = _pick(step2.get('relationship_updates'), 'relationship_updates')
                step2['goal_updates'] = _pick(step2.get('goal_updates'), 'goal_updates')
                step2['life_updates'] = _pick(step2.get('life_updates'), 'life_updates')
                step2['bond_updates'] = _pick(step2.get('bond_updates'), 'bond_updates')
                step2['protagonist_facts'] = _pick(step2.get('protagonist_facts'), 'protagonist_facts')
                step2['sheet_updates'] = _pick(step2.get('sheet_updates'), 'sheet_updates')
                step2['commitments'] = _pick(step2.get('commitments'), 'commitments')
                step2['rumors'] = _pick(step2.get('rumors'), 'rumors')
                step2['rumor_updates'] = _pick(step2.get('rumor_updates'), 'rumor_updates')
                raw_q_all = list(step2.get('quest_updates') or [])
                if 'quest_gm_updates' in selected and isinstance(selected['quest_gm_updates'], list):
                    gm_allowed_ids = {
                        str(raw_q_all[idx].get('quest_id') or '')
                        for idx in selected['quest_gm_updates']
                        if type(idx) is int and 0 <= idx < len(raw_q_all) and isinstance(raw_q_all[idx], dict)
                    }
                else:
                    gm_allowed_ids = None
                step2['quest_updates'] = _pick(step2.get('quest_updates'), 'quest_updates')
                step2['new_quests'] = _pick(step2.get('new_quests'), 'new_quests')
                step2['new_hooks'] = _pick(step2.get('new_hooks'), 'new_hooks')
            else:
                gm_allowed_ids = None

            source_calls = list(draft.get('source_calls') or [])
            draft_date = str(draft.get('current_date') or '')[:10]
            draft_clock = str(draft.get('current_clock') or '')
            if not draft_date:
                with self.pipeline.db_lock:
                    lr = self.db.execute('SELECT request_node FROM calls WHERE adapted=1 ORDER BY seq DESC LIMIT 1').fetchone()
                    if lr and lr[0]:
                        try:
                            from ..air.request import parse_request
                            rb = self.tree.get(text_node(lr[0]))
                            if isinstance(rb, str):
                                rb = json.loads(rb)
                            pr = parse_request(rb) if isinstance(rb, dict) else None
                            if pr and pr.clock and pr.clock.date:
                                draft_date = pr.clock.date
                                draft_clock = pr.clock.iso or pr.clock.date
                        except Exception:
                            pass
            episodes_to_add = []
            for ev in (step1.get('episodes') or []):
                if isinstance(ev, dict):
                    ev_copy = {**ev, 'source_calls': list(ev.get('source_calls') or source_calls)}
                    ev_date = str(ev_copy.get('date') or ev_copy.get('game_date') or draft_date or '').strip()[:10]
                    ev_copy['date'] = ev_date
                    ev_copy['game_date'] = ev_date
                    episodes_to_add.append(ev_copy)

            def mutate(state: dict):
                pid = self.pipeline.campaign.protagonist.id
                effective_day = _clean_game_date(draft_date) or _clean_game_date((state.get('scene') or {}).get('clock'))

                # 1. Hook updates (resolve / suppress / cooldown)
                hooks = state.setdefault('hooks', {})
                for upd in step1.get('hook_updates') or []:
                    if not isinstance(upd, dict):
                        continue
                    hid = str(upd.get('hook_id') or '').strip()
                    if not hid or hid not in hooks:
                        continue
                    action = str(upd.get('action') or '').lower()
                    reason = str(upd.get('reason') or 'scene_review')
                    if action == 'resolve':
                        hooks[hid] = resolve_hook(hooks[hid], reason=reason)
                    elif action == 'suppress':
                        hooks[hid] = suppress_hook(hooks[hid], reason=reason)
                    elif action == 'cooldown':
                        hooks[hid] = touch_hook(hooks[hid], turn_seq=0)
                        if effective_day and not hooks[hid].get('last_touched_day'):
                            hooks[hid]['last_touched_day'] = effective_day
                    if effective_day:
                        hooks[hid]['updated_day'] = effective_day

                # The director checks active pairs on every turn. Leave casual hooks reversible.
                if snapshot.get('ledger_snapshot') and (step1.get('conflicts') or updates or story_updates):
                    meta = state.get('review_meta') or {}
                    statuses = self.pipeline.ledger.statuses(undo_calls=set(meta.get('undo_calls') or []))
                    for turn in turns:
                        key = turn['call_id']
                        edit = self.db.execute('SELECT story FROM manual_review_turns WHERE call_id=?', (key,)).fetchone()
                        if statuses.get(key) != 'applied' or (edit and edit[0][:3500] != turn['story']):
                            raise ValueError('Ходы изменились. Сними отметки конфликтов, вещей и узлов или обнови Разбор.')
                if story_updates:
                    head = active_commit(self.db)
                    if base_commit not in self.view.lineage(head):
                        raise ValueError('Разбор относится к другой ветке.')
                    opened = story_nodes.apply_updates(
                        state, base_state, snapshot, story_updates, day=game_day(self.pipeline, head, state),
                        leap_years=self.campaign.calendar.leap_years)
                    if unlocked is not None:
                        unlocked.extend(opened)
                for conflict in step1.get('conflicts') or []:
                    if not isinstance(conflict, dict):
                        continue
                    a = str(conflict.get('actor_a') or conflict.get('actor_id') or '').strip()
                    b = str(conflict.get('actor_b') or '').strip()
                    if a and not b and a != pid:
                        b = pid
                    if not a or not b or a == b:
                        continue
                    saved = apply_change(state, {**conflict, 'actor_a': a, 'actor_b': b}, original, turns, pid, draft_date)
                    # Preserve the legacy record for inspection without duplicating live conflict state
                    # in prompts, hook gates or later belief compression.
                    if saved['status'] == 'active' and saved['severity'] in ('rift', 'hot') and pid in (a, b):
                        npc_side = b if a == pid else a
                        apply_belief_update(
                            state,
                            npc_side,
                            f'conflict_{job_id}',
                            {'text': f"Конфликт: {saved['summary']}", 'belief_kind': 'conflict',
                             'conflict_id': saved['id'], 'status': 'retired'},
                            provenance={
                                'origin': 'scene_review_step1',
                                'job_id': job_id,
                                'evidence': str(conflict.get('evidence') or ''),
                                'source_calls': source_calls,
                                'change_reason': 'Зафиксирован конфликт в разборе сцены',
                            },
                        )

                # 2. Recap & keep scene.clock in sync with latest AIR clock
                if draft_clock:
                    scene_obj = state.setdefault('scene', {})
                    if not scene_obj.get('clock') or str(scene_obj.get('clock')) < draft_clock:
                        remember_day(state, scene_obj.get('clock'), draft_clock, self.campaign.calendar)
                        scene_obj['clock'] = draft_clock
                raw_chunk_recaps = step1.get('chunk_recaps') or []
                if raw_chunk_recaps:
                    recaps = state.setdefault('episodes', {}).setdefault('scene_recaps', [])
                    for cr in raw_chunk_recaps:
                        if isinstance(cr, dict) and str(cr.get('summary') or '').strip():
                            recaps.append({
                                'job_id': job_id,
                                'summary': str(cr['summary']).strip(),
                                'place_key': str(cr.get('place_key') or ''),
                                'game_date': _clean_game_date(cr.get('game_date')) or effective_day,
                                'present_actors': [a for a in (cr.get('present_actors') or []) if a and a != pid],
                                'created_at': utc_now(),
                            })
                    state['episodes']['scene_recaps'] = recaps[-30:]
                elif step1.get('recap'):
                    recaps = state.setdefault('episodes', {}).setdefault('scene_recaps', [])
                    recap_npcs = sorted({
                        a for a in (
                            [a for t in turns for a in (t.get('present_actors') or [])]
                            + [a for e in (step1.get('episodes') or []) if isinstance(e, dict) for a in (e.get('known_by') or [])]
                        )
                        if a and a != pid
                    })
                    recaps.append({
                        'job_id': job_id,
                        'summary': str(step1['recap']),
                        'game_date': effective_day,
                        'present_actors': recap_npcs,
                        'created_at': utc_now(),
                    })
                    state['episodes']['scene_recaps'] = recaps[-30:]

                # 3. Beliefs WITH GUARANTEED PROVENANCE
                for bu in step2.get('belief_updates') or []:
                    if not isinstance(bu, dict):
                        continue
                    actor_id = str(bu.get('actor_id') or '').strip()
                    belief_id = str(bu.get('belief_id') or f'b_{uuid.uuid4().hex[:8]}').strip()
                    if not actor_id or not bu.get('text'):
                        continue
                    bu_day = _clean_game_date(bu.get('available_from') or bu.get('game_date')) or effective_day
                    apply_belief_update(
                        state,
                        actor_id,
                        belief_id,
                        {'text': str(bu['text']), 'belief_kind': str(bu.get('belief_kind') or 'fact')},
                        provenance={
                            'available_from': bu_day,
                            'game_date': _clean_game_date(bu.get('game_date')) or effective_day,
                            'created_day': bu_day,
                            'updated_day': effective_day,
                            'origin': 'scene_review_step2',
                            'job_id': job_id,
                            'evidence': str(bu.get('evidence') or ''),
                            'source_calls': source_calls,
                            'change_reason': str(bu.get('change_reason') or ''),
                        },
                    )

                # 4a. Dedicated relationship_updates (v2)
                sheets = state.setdefault('characters', {}).setdefault('sheets', {})

                def _apply_rel(aid: str, new_rel: str, rel_day: str = ''):
                    sheet = sheets.setdefault(aid, {'name': aid})
                    sheet['relationship'] = new_rel
                    rday = _clean_game_date(rel_day) or effective_day
                    if rday:
                        sheet['relationship_updated_day'] = rday
                    rels = sheet.setdefault('relationships', {})
                    if isinstance(rels, dict):
                        cur_entry = rels.get(pid)
                        if isinstance(cur_entry, dict):
                            cur_entry['text'] = new_rel
                            if rday:
                                cur_entry['updated_day'] = rday
                            cur_entry['updated_at'] = utc_now()
                        else:
                            rec_rel = {'text': new_rel, 'updated_at': utc_now()}
                            if rday:
                                rec_rel['updated_day'] = rday
                            rels[pid] = rec_rel

                for ru in step2.get('relationship_updates') or []:
                    if isinstance(ru, dict) and ru.get('actor_id') and ru.get('relationship'):
                        _apply_rel(str(ru['actor_id']), str(ru['relationship']).strip(), str(ru.get('date') or ''))

                # 4b. Dedicated goal_updates (v2)
                for gu in step2.get('goal_updates') or []:
                    if isinstance(gu, dict) and gu.get('actor_id') and gu.get('current_goal'):
                        aid = str(gu['actor_id'])
                        sheet = sheets.setdefault(aid, {'name': aid})
                        sheet['current_goal'] = str(gu['current_goal']).strip()
                        gday = _clean_game_date(gu.get('date')) or effective_day
                        if gday:
                            sheet['goal_updated_day'] = gday

                # 4c. Legacy sheet_updates compatibility (for pre-v2 drafts)
                for su in step2.get('sheet_updates') or []:
                    if not isinstance(su, dict) or not su.get('actor_id'):
                        continue
                    aid = str(su['actor_id'])
                    sheet = sheets.setdefault(aid, {'name': aid})
                    if su.get('relationship'):
                        _apply_rel(aid, str(su['relationship']).strip(), effective_day)
                    if su.get('current_goal'):
                        sheet['current_goal'] = str(su['current_goal']).strip()
                        if effective_day:
                            sheet['goal_updated_day'] = effective_day

                # 4d. Lives («Чем живут NPC»)
                lives_map = state.setdefault('world_state', {}).setdefault('lives', {})
                for lu in step2.get('life_updates') or []:
                    if not isinstance(lu, dict):
                        continue
                    aid = str(lu.get('actor_id') or '').strip()
                    now_txt = str(lu.get('now') or '').strip()
                    if not aid or aid == pid or not now_txt:
                        continue
                    prev = lives_map.get(aid) if isinstance(lives_map.get(aid), dict) else {}
                    hist = list(prev.get('history') or [])
                    prev_now = str(prev.get('now') or prev.get('current_focus') or '').strip()
                    lu_day = _clean_game_date(lu.get('updated_on')) or effective_day
                    if prev_now and prev_now != now_txt:
                        hist.append({'on': lu_day, 'now': prev_now})
                    next_txt = str(lu.get('next') or '').strip()
                    why_txt = str(lu.get('why') or '').strip()
                    lives_map[aid] = {
                        **prev,
                        'actor_id': aid,
                        'who': aid,
                        'current_focus': now_txt,
                        'now': now_txt,
                        'next': next_txt or str(prev.get('next') or ''),
                        'notes': next_txt or str(prev.get('notes') or ''),
                        'why': why_txt or str(prev.get('why') or ''),
                        'status': 'active',
                        'history': hist[-12:],
                        'updated_on': lu_day,
                        'updated_at': utc_now(),
                    }

                # 4e. NPC↔NPC Bonds
                for bd in step2.get('bond_updates') or []:
                    if not isinstance(bd, dict):
                        continue
                    a = str(bd.get('actor_a') or '').strip()
                    b = str(bd.get('actor_b') or '').strip()
                    if a and b and a != b and a != pid and b != pid and (bd.get('summary') or bd.get('text')):
                        bday = _clean_game_date(bd.get('date') or bd.get('game_date')) or effective_day
                        save_bond(state, {
                            'actor_a': a,
                            'actor_b': b,
                            'tone': str(bd.get('tone') or 'neutral'),
                            'summary': str(bd.get('summary') or bd.get('text') or ''),
                            'game_date': bday,
                        }, current_day=bday)

                # 4f. Protagonist facts & versions
                k_items = state.setdefault('knowledge', {}).setdefault('items', {})
                for pf in step2.get('protagonist_facts') or []:
                    if not isinstance(pf, dict) or not (pf.get('title') or pf.get('truth')):
                        continue
                    fid = str(pf.get('id') or '').strip()
                    if not fid or fid not in k_items:
                        fid = fid or f'pcfact_{uuid.uuid4().hex[:8]}'
                    prev = k_items.get(fid) if isinstance(k_items.get(fid), dict) else {}
                    merged_kb = list(dict.fromkeys([*(prev.get('known_by') or []), *(pf.get('known_by') or [])]))
                    versions = list(prev.get('versions') or [])
                    vtxt = str(pf.get('version_text') or '').strip()
                    hb = [str(x).strip() for x in (pf.get('heard_by') or []) if str(x).strip()]
                    pf_day = _clean_game_date(pf.get('date') or pf.get('game_date')) or effective_day
                    if vtxt:
                        versions.append({'text': vtxt, 'heard_by': hb, 'date': pf_day})
                    k_items[fid] = {
                        **prev,
                        'id': fid,
                        'source_domain': 'protagonist_facts',
                        'visibility': prev.get('visibility') or 'restricted',
                        'status': 'active',
                        'title': str(pf.get('title') or prev.get('title') or fid),
                        'truth': str(pf.get('truth') or prev.get('truth') or ''),
                        'known_by': merged_kb,
                        'versions': versions,
                        'created_day': str(prev.get('created_day') or pf_day),
                        'game_date': str(prev.get('game_date') or pf_day),
                        'updated_day': effective_day or pf_day,
                        'updated_at': utc_now(),
                    }

                # 5. Commitments (preserve and normalize `promised_to` witnesses + systematic game dates)
                commits_map = state.setdefault('commitments', {}).setdefault('items', {})
                for cm in step2.get('commitments') or []:
                    if isinstance(cm, dict) and cm.get('text'):
                        cid_c = str(cm.get('id') or f'cm_{uuid.uuid4().hex[:8]}')
                        clean_cm = dict(cm)
                        raw_pt = clean_cm.get('promised_to')
                        if isinstance(raw_pt, list):
                            pt = list(dict.fromkeys(
                                _resolve_actor_id(str(a), base_cards, sheets)
                                for a in raw_pt
                                if str(a).strip()
                            ))
                            clean_cm['promised_to'] = [a for a in pt if a and a != pid]
                        prev_cm = commits_map.get(cid_c) if isinstance(commits_map.get(cid_c), dict) else {}
                        cm_date = (
                            _clean_game_date(clean_cm.get('date') or clean_cm.get('game_date') or clean_cm.get('created_day'))
                            or _clean_game_date(prev_cm.get('date') or prev_cm.get('created_day'))
                            or effective_day
                        )
                        cm_due = (
                            _clean_game_date(clean_cm.get('due') or clean_cm.get('deadline') or clean_cm.get('due_date'))
                            or _clean_game_date(prev_cm.get('due') or prev_cm.get('deadline'))
                        )
                        cm_status = str(clean_cm.get('status') or prev_cm.get('status') or 'open').strip().lower()
                        rec_cm = {
                            **prev_cm,
                            **clean_cm,
                            'id': cid_c,
                            'status': cm_status,
                            'date': cm_date,
                            'game_date': cm_date,
                            'created_day': str(prev_cm.get('created_day') or cm_date),
                            'updated_day': effective_day or cm_date,
                            'due': cm_due,
                            'deadline': cm_due,
                            'updated_at': utc_now(),
                        }
                        if cm_status in ('completed', 'played', 'cancelled', 'expired') and (effective_day or cm_date):
                            rec_cm['completed_day'] = str(prev_cm.get('completed_day') or effective_day or cm_date)
                        commits_map[cid_c] = rec_cm

                if articles:
                    add_articles(state, articles, source='review', source_calls=source_calls)
                if updates:
                    witnesses = {a for t in turns for a in t.get('present_actors') or []} | {pid}
                    keepsakes.apply_updates(
                        state, get_keepsakes(base_state), updates, day=draft_date,
                        actor_ids=actor_names(self.campaign, state, self.view.cards(active_commit(self.db))),
                        witnesses=witnesses, source_calls=[t['call_id'] for t in turns],
                    )

                # 6. World rumors (structured save + updates)
                for rm in step2.get('rumors') or []:
                    if isinstance(rm, str):
                        rm = {'text': rm}
                    if isinstance(rm, dict) and str(rm.get('text') or '').strip():
                        save_rumor(state, rm, current_day=draft_date, origin='review')
                for ru in step2.get('rumor_updates') or []:
                    upd = _rumor_update_payload(ru)
                    if upd:
                        apply_rumor_update(state, upd, current_day=draft_date)

                # 6b. Living Quests (facts, discovered clues, leads, pressure, optional GM updates & new quests)
                if step2.get('quest_updates') or step2.get('new_quests'):
                    apply_review_quest_updates(
                        state,
                        step2.get('quest_updates'),
                        step2.get('new_quests'),
                        current_day=effective_day or draft_date,
                        protagonist_id=pid,
                        gm_allowed_ids=gm_allowed_ids,
                    )

                # 7. New hooks (strictly NPC-only, normalized with lifecycle defaults + game dates)
                for nh in step2.get('new_hooks') or []:
                    if isinstance(nh, dict) and nh.get('actor_id') and nh.get('text'):
                        if str(nh['actor_id']).strip() == pid:
                            continue
                        hid = str(nh.get('id') or f'hk_{uuid.uuid4().hex[:8]}')
                        nh_day = _clean_game_date(nh.get('created_day') or nh.get('game_date') or nh.get('date')) or effective_day
                        hooks[hid] = normalize_hook(hid, nh, current_day=nh_day)

                # 8. Mark accepted source calls (bounded to last 1000)
                meta = state.setdefault('review_meta', {})
                acc = list(meta.get('accepted_calls') or [])
                for c in source_calls:
                    if c not in acc:
                        acc.append(c)
                meta['accepted_calls'] = acc[-1000:]

            def after_commit(new_cid: int):
                if story_updates:
                    detach_session(self.db, {a['node_id'] for a in story_updates
                                             if a['suggested_status'] != 'active'})
                for ev in episodes_to_add:
                    if isinstance(ev, dict) and ev.get('text'):
                        self.db.execute(
                            'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                            (new_cid, node_text(self.tree.put(ev))),
                        )
                self.db.execute(
                    "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=? WHERE id=?",
                    (new_cid, job_id),
                )

            return write_commit(
                self.db,
                self.tree,
                mutate,
                origin=f'review:{job_id}',
                expected=expected_commit,
                after=after_commit,
                lock=self.pipeline.db_lock,
            )

    def run_loss_audit(self, job_id: str) -> dict:
        from .review_auditor import run_review_loss_audit
        return run_review_loss_audit(self, job_id)

    def apply_loss_audit(self, job_id: str, *, finding_id: str = '', apply_all: bool = False) -> tuple[dict, dict]:
        from .review_auditor import apply_review_loss_audit
        return apply_review_loss_audit(self, job_id, finding_id=finding_id, apply_all=apply_all)

    def discard_job(self, job_id: str) -> bool:
        with transaction(self.db, lock=self.pipeline.db_lock):
            cur = self.db.execute(
                "UPDATE assistant_jobs SET status='discarded' WHERE id=? AND kind='scene_review_2step' "
                "AND status IN ('draft', 'failed')",
                (job_id,),
            )
            return cur.rowcount > 0

    def regenerate_job(self, job_id: str, *, operator_hint: str = '') -> dict:
        """Discard a draft/failed review job and re-run 2-step review over the exact same source turns."""
        with self.pipeline.db_lock:
            row = self.db.execute(
                "SELECT status, input_node, output_node FROM assistant_jobs WHERE id=? AND kind='scene_review_2step'",
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f'Разбор {job_id!r} не найден.')
            status, input_node, output_node = row
            if status not in ('draft', 'failed'):
                raise ValueError('Перегенерировать можно только черновик или упавший разбор.')
            source_calls: list[str] = []
            if output_node:
                out_obj = self.tree.get(text_node(output_node))
                if isinstance(out_obj, dict):
                    source_calls = [str(c) for c in (out_obj.get('source_calls') or []) if c]
            if not source_calls and input_node:
                in_obj = self.tree.get(text_node(input_node))
                if isinstance(in_obj, dict):
                    source_calls = [str(t.get('call_id')) for t in (in_obj.get('turns') or []) if isinstance(t, dict) and t.get('call_id')]
            if not source_calls:
                raise ValueError('Не удалось определить ходы исходного черновика.')
        self.discard_job(job_id)
        return self.run_review(call_ids=source_calls, operator_hint=operator_hint)

    def revert_accepted_job(self, job_id: str, *, expected_commit: int | None = None) -> dict:
        """Safely revert ONLY the head commit if it belongs to this accepted review job."""
        with self.pipeline.review_lock:
            with transaction(self.db, lock=self.pipeline.db_lock):
                row = self.db.execute(
                    "SELECT status, output_node, accepted_commit_id FROM assistant_jobs WHERE id=? AND kind='scene_review_2step'",
                    (job_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f'Разбор {job_id!r} не найден.')
                status, output_node, accepted_commit_id = row
                if status != 'accepted' or accepted_commit_id is None:
                    raise ValueError('Откатить можно только принятый разбор.')
                head = active_commit(self.db)
                if expected_commit is not None and head != int(expected_commit):
                    raise RuntimeError(f'CONFLICT:{head}')
                if head != int(accepted_commit_id):
                    raise ValueError(
                        'Поверх этого разбора уже есть более новые изменения — '
                        'откатить можно только самый последний принятый разбор.'
                    )
                c_row = self.db.execute(
                    'SELECT parent_id, origin FROM commits WHERE id=?',
                    (int(accepted_commit_id),),
                ).fetchone()
                if c_row is None or c_row[0] is None or c_row[1] != f'review:{job_id}':
                    raise ValueError('Коммит не принадлежит этому разбору.')
                parent_id = int(c_row[0])
                self.db.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('active_commit', ?)",
                    (str(parent_id),),
                )
                cur = self.db.execute(
                    "UPDATE assistant_jobs SET status='reverted' WHERE id=? AND status='accepted'",
                    (job_id,),
                )
                if cur.rowcount != 1:
                    raise ValueError('Не удалось обновить статус разбора.')
                source_calls: list[str] = []
                if output_node:
                    out_obj = self.tree.get(text_node(output_node))
                    if isinstance(out_obj, dict):
                        source_calls = [str(c) for c in (out_obj.get('source_calls') or []) if c]
            return {
                'status': 'reverted',
                'job_id': job_id,
                'reverted_commit_id': int(accepted_commit_id),
                'commit_id': parent_id,
                'source_calls': source_calls,
            }

    def list_jobs(self, limit: int = 20) -> list[dict]:
        with self.pipeline.db_lock:
            rows = self.db.execute(
                'SELECT id, commit_id, kind, status, error, created_at, accepted_commit_id '
                "FROM assistant_jobs WHERE kind='scene_review_2step' ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [
                {
                    'id': r[0],
                    'commit_id': r[1],
                    'kind': r[2],
                    'status': r[3],
                    'error': r[4],
                    'created_at': r[5],
                    'accepted_commit_id': r[6],
                }
                for r in rows
            ]
