"""Unified Dynamic Ensemble director for Connector Neon.

Replaces Connector_Evo's 3 competing systems (Scene Director, Evo Scene Harness + 5 shadow
reducers, and Ensemble) with one clean, deterministic-first scene engine:
- Maintains a single open `scene_sessions` record per active scene.
- Gives NPCs genuine agency: surfaces independent NPC goals, interpersonal dynamics
  (NPC-to-NPC micro-interactions beyond the protagonist), and active emotional tensions.
- Strictly enforces hook lifecycle (`memory/hooks.py`): cooldowns, same-day limits, scene
  appropriateness tags (lecture/combat/formal), and conflict suppression.
- Surfaces world rumors as carrier-agnostic knowledge (any present NPC who plausibly knows
  may bring it up naturally, never forced onto one hardcoded courier).
"""
from dataclasses import dataclass, field
import hashlib
import json
import re
import uuid

from ..campaign.schema import CampaignConfig
from ..memory.hooks import is_hook_eligible
from ..memory.model import utc_now
from ..observe.ledger import story_keys
from ..observe.scene import resolve_scene_roster
from ..store import text_node
from ..store.db import transaction
from ..store.tree import TreeStore
from ..story.model import ensure_story_graph
from ..world.conflicts import conflicted_pairs_for_hooks, render_scene_conflicts
from ..world.pacing import normalize_ego
from ..world.rumors import select_scene_rumors
from .initiative import InitiativeDecision, decide_initiative
from .npc_state import render_npc_state_lines, replay_npc_states

SCENE_TAG_PATTERNS: dict[str, re.Pattern] = {
    'combat': re.compile(r'\b(бой|сражени|атак|удар|меч|стрел|засад|враг|ранен)\w*', re.I),
    'stealth': re.compile(r'\b(крад[уё]|прокра|скрытн|стелс|затаи|подкра|незаметн|stealth)\w*', re.I),
    'intimate': re.compile(r'\b(поцелу|интим|объят|ласк|intimate)\w*', re.I),
    'lecture': re.compile(r'\b(лекц|заняти|урок|семинар|класс|аудитор|доклад)\w*', re.I),
    'formal': re.compile(r'\b(совет|аудиенц|присяг|суд|собрани|официальн|донесени)\w*', re.I),
    'crisis': re.compile(r'\b(тревог|пожар|покушени|смерт|срочн|угроз|паник)\w*', re.I),
    'private': re.compile(r'\b(наедине|шёпот|тихо|закрыт\w+ двер|комнат)\w*', re.I),
}

CONFLICT_RE = re.compile(r'\b(ссор|конфликт|обид|злост|холодн|напряжён|пренебреж|ультиматум|отказ)\w*', re.I)


@dataclass
class ScenePacket:
    scene_id: str
    place_key: str
    present_actors: list[str]
    scene_tags: list[str]
    brief: str
    npc_agency: list[dict] = field(default_factory=list)
    npc_state_lines: list[str] = field(default_factory=list)
    active_node: dict | None = None
    current_beat: dict | None = None
    next_beat: dict | None = None
    narrator_note: str = ''
    scene_tension: str = ''
    auto_director_plan: bool = False
    initiative: InitiativeDecision | None = None
    scene_conflicts: list[str] = field(default_factory=list)
    npc_to_npc_beats: list[str] = field(default_factory=list)
    eligible_hooks: list[dict] = field(default_factory=list)
    blocked_hooks: list[dict] = field(default_factory=list)
    world_rumors: list[dict] = field(default_factory=list)
    rumors_diagnostics: dict | None = None

    def render_prompt_block(self, protagonist_name: str) -> str:
        lines = ['[NEON-SCENE-ENSEMBLE:1]']
        if self.initiative is None or self.initiative.background_ensemble_allowed:
            lines.append(
                f'Сцена живая: NPC действуют из собственных целей и могут общаться, спорить или '
                f'перекидываться репликами друг с другом, а не только ждать реплик {protagonist_name}. '
                f'Агентность NPC включает право слышать героя, пересматривать решения и отступать: '
                f'не воспроизводи исчерпанный спор под новым предлогом и не выдумывай бытовые проблемы вопреки фактам.'
            )
        if self.brief:
            lines.append(f'Завязка сцены: {self.brief}')
        if self.narrator_note:
            lines.append(f'Заметка автора ведущему: {self.narrator_note}')
        if self.scene_tension:
            lines.append(f'Текущий нерв и напряжение сцены: {self.scene_tension}')
        if self.active_node:
            lines.append(f'Активный сюжетный узел: {self.active_node.get("title", "")}')
            if self.active_node.get('premise'):
                lines.append(f'  Замысел: {self.active_node["premise"][:1000]}')
            if self.active_node.get('boundaries'):
                lines.append(f'  Границы: {self.active_node["boundaries"][:600]}')
            if self.active_node.get('progress'):
                lines.append(f'  Уже отыграно: {self.active_node["progress"][:600]}')
        if self.current_beat:
            if self.auto_director_plan:
                lines.append(
                    f'Текущий ориентир авто-режиссёра (факультативно — если {protagonist_name} уводит сцену '
                    f'в другой тон вроде флирта или отдыха, уже ответил или исправил факт, НЕ продавливай шаг): '
                    f'{self.current_beat.get("text", "")}'
                )
            else:
                lines.append(f'Текущий шаг сцены (now — веди сцену к этому, но естественно и без рельс): {self.current_beat.get("text", "")}')
            if self.current_beat.get('completion'):
                lines.append(f'  Ориентир завершения шага: {self.current_beat["completion"]}')
        if self.next_beat:
            lines.append(f'Следующий ориентир сцены (не перескакивай, готовь почву): {self.next_beat.get("text", "")}')
        if self.scene_tags:
            lines.append(f'Обстановка: {", ".join(self.scene_tags)}')
        if self.npc_state_lines:
            lines.append('Текущее состояние присутствующих NPC:')
            lines.extend(self.npc_state_lines)
        if self.npc_agency:
            lines.append('Долговременный фокус и дела присутствующих NPC за кадром (ориентир на дни, НЕ план на ближайший час):')
            for item in self.npc_agency:
                mood = f' [{item["tension"]}]' if item.get('tension') else ''
                lines.append(f'- {item["name"]}{mood}: {item["goal"]}')
        if self.scene_conflicts:
            lines.append('Активные конфликты и трения в сцене (НЕ сглаживать — это живой источник драмы и диалогов NPC↔NPC):')
            lines.extend(self.scene_conflicts)
        if self.npc_to_npc_beats:
            lines.append('Возможные взаимодействия между NPC (если естественно по ходу):')
            for beat in self.npc_to_npc_beats[:2]:
                lines.append(f'- {beat}')
        if self.initiative and self.initiative.slot_active and self.initiative.hook:
            h = self.initiative.hook
            if self.initiative.target_mode == 'npc_to_npc' and self.initiative.partner_name:
                lines.append(
                    f'Точечная инициатива (диалог NPC↔NPC): {self.initiative.actor_name} может обратиться '
                    f'к {self.initiative.partner_name} по поводу «{h["title"]}» ({h["text"]}); '
                    f'{protagonist_name} слышит это и сам решает, вмешаться ли.'
                )
            else:
                lines.append(
                    f'Точечная инициатива (использовать только если к месту): '
                    f'[{self.initiative.actor_name}] {h["title"]}: {h["text"]}'
                )
        elif self.eligible_hooks and self.initiative is None:
            lines.append('Доступный повод (использовать только если к месту, не навязывать):')
            for h in self.eligible_hooks[:1]:
                lines.append(f'- [{h["actor_name"]}] {h["title"]}: {h["text"]}')
        return '\n'.join(lines)


def detect_scene_tags(place_key: str, player_action: str, recent_history: list[dict]) -> list[str]:
    corpus_parts = [place_key or '', player_action or '']
    for item in recent_history[-2:]:
        if isinstance(item, dict):
            corpus_parts.append(str(item.get('story') or '')[-400:])
    corpus = '\n'.join(corpus_parts)
    tags = [tag for tag, pat in SCENE_TAG_PATTERNS.items() if pat.search(corpus)]
    return sorted(set(tags))


def resolve_present_actors(
    native_names: tuple[str, ...] | None,
    state: dict,
    campaign: CampaignConfig,
    cards: dict[str, dict],
) -> list[str]:
    """Map AIR's native character header names to canonical actor IDs."""
    # None means no AIR header. An explicit empty room must not inherit previous witnesses.
    if native_names is None:
        return list((state.get('scene') or {}).get('present') or [])

    name_to_id: dict[str, str] = {}
    for cid, card in cards.items():
        if isinstance(card, dict):
            for key in ('name', 'display_name', 'short_name'):
                val = str(card.get(key) or '').strip().lower()
                if val:
                    name_to_id[val] = cid
            for alias in card.get('aliases') or ():
                val = str(alias).strip().lower()
                if val:
                    name_to_id[val] = cid
        name_to_id[cid.lower()] = cid

    for cid, entry in campaign.cast_catalog.items():
        if isinstance(entry, dict):
            for key in ('name', 'display_name', 'ru_name'):
                val = str(entry.get(key) or '').strip().lower()
                if val:
                    name_to_id[val] = cid
            for alias in entry.get('aliases') or ():
                val = str(alias).strip().lower()
                if val:
                    name_to_id[val] = cid
        name_to_id[cid.lower()] = cid

    for cid, sheet in ((state.get('characters') or {}).get('sheets') or {}).items():
        name_to_id[cid.lower()] = cid
        if isinstance(sheet, dict) and sheet.get('name'):
            name_to_id[str(sheet['name']).strip().lower()] = cid

    protagonist_names = {n.lower() for n in campaign.protagonist.all_names()}
    resolved: list[str] = []
    for raw in native_names:
        clean = raw.strip()
        low = clean.lower()
        if not clean or low in protagonist_names:
            continue
        actor_id = name_to_id.get(low)
        if actor_id is None:
            # Prefix match on first word (e.g. "Monica von Ochs" -> "monica")
            first = low.split()[0]
            actor_id = name_to_id.get(first, re.sub(r'[^a-z0-9_]+', '_', low).strip('_') or low)
        if actor_id not in resolved:
            resolved.append(actor_id)
    return resolved


def _actor_display_name(actor_id: str, state: dict, cards: dict[str, dict], campaign: CampaignConfig) -> str:
    card = cards.get(actor_id)
    if isinstance(card, dict) and card.get('name'):
        return str(card['name'])
    sheet = ((state.get('characters') or {}).get('sheets') or {}).get(actor_id)
    if isinstance(sheet, dict) and sheet.get('name'):
        return str(sheet['name'])
    cat = campaign.cast_catalog.get(actor_id)
    if isinstance(cat, dict) and cat.get('name'):
        return str(cat['name'])
    return actor_id


def _detect_conflicted_actors(present: list[str], state: dict) -> set[str]:
    """Flag an actor as in active interpersonal conflict ONLY from explicit active conflict beliefs."""
    conflicted: set[str] = set()
    beliefs_root = state.get('beliefs') or {}
    for actor_id in present:
        actor_beliefs = beliefs_root.get(actor_id) or {}
        if not isinstance(actor_beliefs, dict):
            continue
        for rec in actor_beliefs.values():
            if not isinstance(rec, dict) or rec.get('status') not in (None, 'active'):
                continue
            if str(rec.get('belief_kind') or '').strip().lower() == 'conflict':
                conflicted.add(actor_id)
                break
    return conflicted


class DynamicEnsemble:
    """Single canonical scene session & NPC agency manager."""

    def __init__(self, db, campaign: CampaignConfig, lock=None):
        self.db = db
        self.campaign = campaign
        self.lock = lock

    def ensure_session(
        self,
        *,
        place_key: str,
        present_actors: list[str],
        call_id: str | None = None,
        opening_brief: str | None = None,
        story_node: dict | None = None,
    ) -> dict:
        from ..story.session import bind_node, bound_to, compatible_brief
        now = utc_now()
        with transaction(self.db, lock=self.lock):
            row = self.db.execute(
                "SELECT id, place_key, roster_json, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1"
            ).fetchone()
            if row is not None and row[1] == place_key:
                sid, _pk, _rj, bjson, rev = row
                brief = json.loads(bjson)
                if story_node and not bound_to(brief, story_node):
                    bind_node(brief, story_node)
                if opening_brief and not brief.get('summary'):
                    brief['summary'] = opening_brief
                self.db.execute(
                    'UPDATE scene_sessions SET roster_json=?, brief_json=?, updated_at=?, revision=? WHERE id=?',
                    (json.dumps(present_actors, ensure_ascii=False), json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
                )
                return {'id': sid, 'place_key': place_key, 'roster': present_actors,
                        'brief': compatible_brief(brief, story_node), 'is_new': False}

            if row is not None:
                self.db.execute(
                    "UPDATE scene_sessions SET status='closed', closed_at=?, close_reason='location_change' WHERE id=?",
                    (now, row[0]),
                )
            sid = f'scene_{uuid.uuid4().hex[:10]}'
            brief = {'summary': opening_brief or f'Сцена в локации: {place_key}.'}
            if story_node:
                bind_node(brief, story_node)
            self.db.execute(
                'INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_call, opened_at, updated_at, revision) '
                "VALUES(?, 'open', ?, ?, ?, ?, ?, ?, 1)",
                (sid, place_key, json.dumps(present_actors, ensure_ascii=False), json.dumps(brief, ensure_ascii=False), call_id, now, now),
            )
            return {'id': sid, 'place_key': place_key, 'roster': present_actors, 'brief': brief, 'is_new': True}

    def _recent_surfaced_rumor_ids(self, state: dict, *, limit: int = 3) -> list[str]:
        """Collect rumor IDs surfaced in the last N completed non-undone turns."""
        undo = set((state.get('review_meta') or {}).get('undo_calls') or [])

        def _load() -> list[str]:
            rows = self.db.execute(
                'SELECT c.id, t.trace_node, d.packet_json FROM calls c '
                'LEFT JOIN call_context_traces t ON t.call_id = c.id '
                'LEFT JOIN director_log d ON d.call_id = c.id '
                "WHERE c.status = 'ok' ORDER BY c.seq DESC LIMIT ?",
                (limit + len(undo) + 2,),
            ).fetchall()
            tree = TreeStore(self.db)
            ids: list[str] = []
            seen: set[str] = set()
            checked = 0
            for cid, tnode, pjson in rows:
                if cid in undo:
                    continue
                checked += 1
                found_here: list[str] = []
                if tnode:
                    try:
                        selected = tree.get_path(text_node(tnode), 'rumors', 'selected', default=None)
                    except Exception:
                        selected = None
                    if isinstance(selected, list):
                        for item in selected:
                            rid = str(item.get('id') if isinstance(item, dict) else item or '').strip()
                            if rid:
                                found_here.append(rid)
                if not found_here and pjson:
                    try:
                        pkt = json.loads(pjson)
                    except (TypeError, ValueError):
                        pkt = None
                    if isinstance(pkt, dict):
                        for raw_item in (pkt.get('rumor_ids') or pkt.get('world_rumors') or []):
                            rid = str(raw_item.get('id') if isinstance(raw_item, dict) else raw_item or '').strip()
                            if rid:
                                found_here.append(rid)
                for rid in found_here:
                    if rid not in seen:
                        seen.add(rid)
                        ids.append(rid)
                if checked >= limit:
                    break
            return ids

        if self.lock is not None:
            with self.lock:
                return _load()
        return _load()

    def build_packet(
        self,
        *,
        state: dict,
        cards: dict[str, dict],
        place_key: str,
        native_names: tuple[str, ...] | None,
        player_action: str,
        history: list[dict],
        turn_seq: int,
        current_day: str,
        call_id: str | None = None,
        opening_brief: str | None = None,
        recently_surfaced_ids: list[str] | set[str] | None = None,
    ) -> ScenePacket:
        observed = resolve_present_actors(native_names, state, self.campaign, cards)
        roster_info = resolve_scene_roster(place_key=place_key, observed_actors=observed, state=state)
        present = roster_info.effective
        from .scene_director import pick_active_story_node
        active_node = pick_active_story_node(state, present)
        tags = detect_scene_tags(place_key, player_action, history)
        session = self.ensure_session(
            place_key=place_key,
            present_actors=present,
            call_id=call_id,
            opening_brief=opening_brief,
            story_node=active_node,
        )
        pid = self.campaign.protagonist.id
        pname = self.campaign.protagonist.name
        leap = self.campaign.calendar.leap_years
        conflicted_pairs = conflicted_pairs_for_hooks(
            state,
            protagonist_id=pid,
            current_day=current_day,
            leap_years=leap,
        )
        in_scene_all = set(present) | ({pid} if pid else set())
        conflicted = {
            a for a in present
            if any(a in pair and any(other in in_scene_all and other != a for other in pair) for pair in conflicted_pairs)
        }
        name_map = {aid: _actor_display_name(aid, state, cards, self.campaign) for aid in present}
        scene_conflicts = render_scene_conflicts(
            state,
            present_actors=present,
            protagonist_id=pid,
            protagonist_name=pname,
            name_map=name_map,
            current_day=current_day,
            leap_years=leap,
        )

        # Build NPC agency list (independent goals + tensions)
        npc_agency: list[dict] = []
        sheets = (state.get('characters') or {}).get('sheets') or {}
        lives = (state.get('world_state') or {}).get('lives') or {}
        for actor_id in present:
            name = _actor_display_name(actor_id, state, cards, self.campaign)
            sheet = sheets.get(actor_id) if isinstance(sheets.get(actor_id), dict) else {}
            life = lives.get(actor_id) if isinstance(lives.get(actor_id), dict) else {}
            life_focus = str(
                life.get('current_focus')
                or life.get('now')
                or life.get('text')
                or life.get('goal')
                or ''
            ).strip()
            life_next = str(life.get('next') or '').strip()
            if life_focus and life_next and life_next not in life_focus:
                life_combined = f'{life_focus[:220]} (дальше: {life_next[:140]})'
            else:
                life_combined = life_focus[:320]
            goal = (
                life_combined
                or str(sheet.get('current_goal') or sheet.get('motivation') or '')
                or str(sheet.get('summary') or '')[:140]
                or 'Занят(а) своими делами и реагирует на обстановку.'
            )
            tension = 'напряжение/конфликт' if actor_id in conflicted else ''
            npc_agency.append({'actor_id': actor_id, 'name': name, 'goal': goal, 'tension': tension})

        # NPC-to-NPC micro-interaction beats when 2+ NPCs are present
        npc_beats: list[str] = []
        if len(npc_agency) >= 2:
            a, b = npc_agency[0], npc_agency[1]
            npc_beats.append(
                f'{a["name"]} и {b["name"]} могут обменяться короткой репликой или взглядом по поводу происходящего, '
                f'не дожидаясь вопроса от {self.campaign.protagonist.name}.'
            )

        # Strict hook filtering
        eligible_hooks: list[dict] = []
        blocked_hooks: list[dict] = []
        for hook_id, raw_hook in (state.get('hooks') or {}).items():
            if not isinstance(raw_hook, dict):
                continue
            ok, reason = is_hook_eligible(
                raw_hook,
                present_actors=present,
                turn_seq=turn_seq,
                current_day=current_day,
                scene_tags=tags,
                conflicted_actors=conflicted,
                conflicted_pairs=conflicted_pairs,
                protagonist_id=pid,
            )
            actor_id = str(raw_hook.get('actor_id') or '')
            if ok:
                eligible_hooks.append({
                    'id': hook_id,
                    'actor_id': actor_id,
                    'actor_name': _actor_display_name(actor_id, state, cards, self.campaign),
                    'title': str(raw_hook.get('title') or hook_id),
                    'text': str(raw_hook.get('text') or ''),
                    'kind': str(raw_hook.get('kind') or 'initiative'),
                    'target_ids': [str(t).strip() for t in (raw_hook.get('target_ids') or []) if str(t).strip()],
                    'invite_private': bool(raw_hook.get('invite_private', False)),
                    'priority': int(raw_hook.get('priority', 1) or 1),
                })
            elif actor_id in present:
                blocked_hooks.append({'id': hook_id, 'actor_id': actor_id, 'reason': reason})

        # Deterministic ranking for eligible hooks (priority desc, then stable SHA-256 tie-break)
        eligible_hooks.sort(
            key=lambda h: (
                -h['priority'],
                hashlib.sha256(f'{current_day}:{turn_seq}:{h["id"]}'.encode('utf-8')).hexdigest(),
            )
        )

        # Replay two-layer npc_state from branch-bound corrector marks + manual overrides
        brief_dict = session.get('brief') if isinstance(session.get('brief'), dict) else {}
        active_hashes = {
            story_keys(str(h.get('story') or ''))[0]
            for h in (history or [])
            if isinstance(h, dict) and h.get('story')
        }
        active_hashes.discard(None)
        npc_states = replay_npc_states(
            brief_dict.get('marks') or [],
            active_story_hashes=active_hashes if active_hashes else None,
            manual_overrides=brief_dict.get('manual_npc_state') or {},
            present_actors=present,
        )
        npc_state_lines = render_npc_state_lines(npc_states, present, name_map)

        # Active story node & current 'now' + next beat (works for BOTH Story Graph nodes and Director live scenes!)
        session_beats = brief_dict.get('beats', (active_node or {}).get('beats')) or []
        current_beat = next((b for b in session_beats if b.get('status') == 'now'), None)
        if current_beat is None and session_beats:
            current_beat = next((b for b in session_beats if b.get('status') in (None, 'next', 'pending')), None)
        next_beat = None
        if current_beat is not None:
            seen_cur = False
            for b in session_beats:
                if b is current_beat:
                    seen_cur = True
                    continue
                if seen_cur and b.get('status') in (None, 'next', 'pending'):
                    next_beat = b
                    break

        # Two-level initiative decision (respects breathing turns & direct address)
        last_offer_row = self.db.execute(
            "SELECT MAX(turn_seq) FROM hook_events WHERE action='offered'"
        ).fetchone()
        last_offer_seq = int(last_offer_row[0]) if (last_offer_row and last_offer_row[0] is not None) else -100
        turns_since_last = max(0, int(turn_seq) - last_offer_seq)
        initiative = decide_initiative(
            present_actors=present,
            name_map=name_map,
            scene_tags=tags,
            player_action=player_action,
            eligible_hooks=eligible_hooks,
            turns_since_last=turns_since_last,
            protagonist_id=self.campaign.protagonist.id,
            protagonist_name=self.campaign.protagonist.name,
        )

        # Epistemically filtered, circle-aware world rumors (strictly no note/truth)
        ego = normalize_ego((state.get('world_state') or {}).get('ego'))
        recent_rumor_ids = (
            list(recently_surfaced_ids)
            if recently_surfaced_ids is not None
            else self._recent_surfaced_rumor_ids(state)
        )
        rumors_selection = select_scene_rumors(
            state,
            cards,
            present=present,
            player_text=player_action,
            recent_turns=history,
            context_tags=tags,
            current_day=current_day,
            place_key=place_key,
            ego_rumors=ego['rumors'],
            recently_surfaced_ids=recent_rumor_ids,
            calendar=self.campaign.calendar,
            protagonist_id=pid,
        )

        is_auto_plan = bool((brief_dict.get('director_meta') or {}).get('auto_mode', False))
        auto_plan_exhausted = is_auto_plan and bool(session_beats) and current_beat is None
        return ScenePacket(
            scene_id=session['id'],
            place_key=place_key,
            present_actors=present,
            scene_tags=tags,
            brief='' if auto_plan_exhausted else str(brief_dict.get('summary') or ''),
            npc_agency=npc_agency,
            npc_state_lines=npc_state_lines,
            active_node=active_node,
            current_beat=current_beat,
            next_beat=next_beat,
            narrator_note=str(brief_dict.get('narrator_note') or '').strip(),
            scene_tension=str(brief_dict.get('scene_tension') or '').strip(),
            auto_director_plan=is_auto_plan,
            initiative=initiative,
            scene_conflicts=scene_conflicts,
            npc_to_npc_beats=npc_beats,
            eligible_hooks=[initiative.hook] if (initiative.slot_active and initiative.hook) else [],
            blocked_hooks=blocked_hooks,
            world_rumors=list(rumors_selection.get('selected') or []),
            rumors_diagnostics=rumors_selection,
        )
