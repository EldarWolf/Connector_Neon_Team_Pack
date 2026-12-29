"""Unified LLM Suggesters («✨ Предложить») and NPC Belief Audit/Compression."""
import json
import re
import uuid

from ..memory import active_commit, apply_belief_update, normalize_hook, write_commit
from ..memory.model import utc_now
from ..names import _compile_name_patterns
from ..store import node_text, text_node, transaction
from ..world.clocks import extract_clocks, normalize_clock
from ..world.conflicts import list_conflicts, save_conflict
from ..world.living_world import list_bonds, save_bond, save_reputation
from ..world.rumors import ALL_CIRCLES, CLOSED_CIRCLES, actor_circle_map, list_rumors, save_rumor

SUGGESTER_KINDS = frozenset({
    'rumors', 'hooks', 'secrets', 'letters', 'calendar',
    'world_clocks', 'lives', 'reputation', 'bonds', 'offscreen', 'conflicts',
})

_WORD_RE = re.compile(r'[a-zа-яё0-9]{4,}', re.I)


def _stems(text: str) -> set[str]:
    return {m.group(0).lower()[:5] for m in _WORD_RE.finditer(text or '')}


def audit_npc_beliefs(state: dict, *, max_per_actor: int = 20) -> list[dict]:
    """Local rule-based audit of NPC beliefs (long, duplicate, over-limit > 20, scene recap)."""
    beliefs_root = state.get('beliefs') or {}
    reports = []
    for aid, bmap in sorted(beliefs_root.items()):
        if not isinstance(bmap, dict):
            continue
        active = [(bid, rec) for bid, rec in bmap.items() if isinstance(rec, dict) and rec.get('status') in (None, 'active')]
        flags = []
        if len(active) > max_per_actor:
            flags.append({'kind': 'over_limit', 'detail': f'{len(active)} активных (лимит {max_per_actor})'})
        seen_stems: list[tuple[str, set[str]]] = []
        for bid, rec in active:
            txt = str(rec.get('text') or '')
            if len(txt) > 260:
                flags.append({'kind': 'long', 'belief_id': bid, 'detail': f'Длинная запись ({len(txt)} симв.)'})
            st = _stems(txt)
            if len(st) >= 4:
                for prev_id, prev_st in seen_stems:
                    overlap = len(st & prev_st) / max(1, min(len(st), len(prev_st)))
                    if overlap >= 0.72:
                        flags.append({'kind': 'duplicate', 'belief_id': bid, 'detail': f'Похожа на {prev_id}'})
                        break
                seen_stems.append((bid, st))
        if flags:
            reports.append({'actor_id': aid, 'active_count': len(active), 'flags': flags})
    reports.sort(key=lambda r: (-len(r['flags']), -r['active_count']))
    return reports


def _resolve_actor_id(raw: str, cards: dict, sheets: dict) -> str:
    val = str(raw or '').strip()
    if not val:
        return ''
    low = val.lower()
    if val in cards or val in sheets:
        return val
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


def _build_cast_reference(
    *,
    picked_actors: list[str],
    state: dict,
    cards: dict,
    protagonist_id: str,
    limit: int = 16,
) -> list[dict]:
    """Compact spoiler-free cast reference (id, name, gender/role from first profile paragraph)."""
    sheets = (state.get('characters') or {}).get('sheets') or {}
    beliefs = state.get('beliefs') or {}
    present = list((state.get('scene') or {}).get('present') or [])

    ordered: list[str] = []
    for aid in [*picked_actors, *present]:
        if aid and aid != protagonist_id and aid not in ordered:
            ordered.append(aid)

    # Fill remaining slots with most active NPCs in campaign (by beliefs count)
    ranked = sorted(
        (aid for aid in (set(cards.keys()) | set(sheets.keys())) if aid != protagonist_id and aid not in ordered),
        key=lambda a: (-(len(beliefs.get(a) or {}) if isinstance(beliefs.get(a), dict) else 0), a),
    )
    for aid in ranked:
        if len(ordered) >= limit:
            break
        ordered.append(aid)

    refs = []
    for aid in ordered[:limit]:
        cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        first_para = str(cd.get('profile') or '').strip().split('\n\n')[0].strip()
        refs.append({
            'id': aid,
            'name': str(cd.get('name') or sh.get('name') or aid),
            'group': str(cd.get('group') or ''),
            'brief': first_para[:220] or str(sh.get('summary') or '')[:180],
        })
    return refs


def _pick_offscreen_cast(
    *,
    state: dict,
    cards: dict,
    all_events: list[dict],
    protagonist_id: str,
    target_circles: list[str] | None = None,
    cur_date: str = '',
    leap_years: bool = False,
    limit: int = 5,
) -> list[str]:
    """Select active NPCs who are off-screen / haven't appeared recently so the world feels alive."""
    sheets = (state.get('characters') or {}).get('sheets') or {}
    lives = (state.get('world_state') or {}).get('lives') or {}
    present = set((state.get('scene') or {}).get('present') or [])
    recent_tail = all_events[-12:]
    recent_seen: set[str] = set()
    for ev in recent_tail:
        for kb in (ev.get('known_by') or []):
            if kb:
                recent_seen.add(str(kb))

    bonds = list_bonds(state)
    bond_deg: dict[str, int] = {}
    for b in bonds:
        for k in ('actor_a', 'actor_b'):
            aid = str(b.get(k) or '')
            if aid:
                bond_deg[aid] = bond_deg.get(aid, 0) + 1

    conflicts = list_conflicts(state, current_day=cur_date, leap_years=leap_years)
    conflict_actors: set[str] = set()
    for c in conflicts:
        if c.get('effective_status') != 'resolved':
            conflict_actors.add(str(c.get('actor_a') or ''))
            conflict_actors.add(str(c.get('actor_b') or ''))

    all_npcs = [aid for aid in (set(cards.keys()) | set(sheets.keys())) if aid and aid != protagonist_id]
    circle_map = actor_circle_map(cards, all_npcs, sheets=sheets)
    target_set = set(target_circles or ())

    scored: list[tuple[float, str]] = []
    for aid in all_npcs:
        acircles = circle_map.get(aid, set())
        if target_set and not (acircles & target_set):
            continue
        sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        lv = lives.get(aid) if isinstance(lives.get(aid), dict) else {}
        score = 0.0
        if aid not in present:
            score += 2.5
        if aid not in recent_seen:
            score += 2.0
        if str(lv.get('current_focus') or lv.get('now') or lv.get('text') or '').strip():
            score += 2.5
        if aid in conflict_actors:
            score += 2.0
        if str(sh.get('current_goal') or '').strip():
            score += 1.0
        score += min(1.5, bond_deg.get(aid, 0) * 0.4)
        # Skip completely empty placeholder actors unless target_circles explicitly asked for them
        if score <= 2.5 and not target_set:
            continue
        scored.append((-score, aid))

    scored.sort()
    return [aid for _, aid in scored[:max(1, limit)]]


def _gather_deep_episodes(
    all_events: list[dict],
    *,
    focus_actors: list[str],
    cards: dict,
    sheets: dict,
    lives: dict,
    hint: str = '',
    semantic=None,
    mode: str = 'mix',
    limit: int = 12,
    max_per_date: int = 2,
) -> list[dict]:
    """Retrieve relevant historical episodes & arcs for selected NPCs/topics with date diversity."""
    if not all_events:
        return []
    focus_set = set(focus_actors or ())
    tail_cutoff = max(0, len(all_events) - 8)
    recent_ids = {ev.get('id') for ev in all_events[tail_cutoff:]}

    # Compile inflected Russian/Latin name patterns for focus actors
    name_terms: list[str] = []
    for aid in focus_actors:
        cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        for nm in (cd.get('name'), sh.get('name')):
            if str(nm or '').strip():
                name_terms.append(str(nm).strip())
        for al in (cd.get('aliases') or []):
            if str(al or '').strip():
                name_terms.append(str(al).strip())
    actor_pats = _compile_name_patterns(name_terms) if name_terms else []

    # Build semantic/lexical query from hint + focus NPCs' current lives/goals
    query_parts = [hint.strip()] if hint.strip() else []
    for aid in focus_actors[:6]:
        lv = lives.get(aid) if isinstance(lives.get(aid), dict) else {}
        sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        for fld in (lv.get('current_focus'), lv.get('now'), lv.get('text'), sh.get('current_goal')):
            s = str(fld or '').strip()
            if s:
                query_parts.append(s[:140])
                break
    query = ' '.join(query_parts).strip()
    query_stems = _stems(query)

    sem_scores: dict = {}
    if semantic is not None and query:
        try:
            sem_scores = semantic.score_events(query, all_events) or {}
        except Exception:
            sem_scores = {}

    scored: list[tuple[float, int, dict]] = []
    for idx, ev in enumerate(all_events):
        if not isinstance(ev, dict):
            continue
        text = str(ev.get('text') or ev.get('summary') or '').strip()
        if not text:
            continue
        eid = ev.get('id')
        kb = {str(x) for x in (ev.get('known_by') or []) if x}
        actor_kb_hits = len(kb & focus_set) if focus_set else 0
        actor_mention = bool(actor_pats and any(p.search(text) for p in actor_pats))
        lex_hits = len(_stems(text) & query_stems) if query_stems else 0
        sem = float(sem_scores.get(eid, 0.0) or 0.0)
        is_arc = str(ev.get('kind') or '') == 'arc'
        is_imp = bool(ev.get('important'))
        is_recent = eid in recent_ids

        if mode == 'recent':
            score = (6.0 if is_recent else 0.0) + idx * 0.01 + actor_kb_hits * 1.5 + sem * 2.0
        else:
            score = (
                actor_kb_hits * 3.0
                + (2.2 if actor_mention else 0.0)
                + min(3.0, lex_hits * 0.7)
                + sem * 4.5
                + (1.4 if is_imp else 0.0)
                + (1.2 if is_arc else 0.0)
            )
            if mode == 'deep_echo':
                # Strongly favor older scenes & arcs over the immediate last 8 episodes
                score += -3.5 if is_recent else 1.8
            elif mode == 'offscreen_life':
                # Slightly prefer events involving focus NPCs over raw latest tail
                score += -0.8 if is_recent and not actor_kb_hits else 0.4
            elif mode == 'mix':
                score += 0.6 if is_recent else 0.2

            # If user explicitly picked actors, require relevance when pool is large
            if focus_set and actor_kb_hits == 0 and not actor_mention and sem < 0.25 and lex_hits < 2:
                score -= 4.0

        scored.append((-score, -idx, ev))

    scored.sort(key=lambda t: (t[0], t[1]))

    # Enforce per-date diversity so one 15-turn scene does not eat every slot
    picked: list[dict] = []
    date_counts: dict[str, int] = {}
    overflow: list[dict] = []
    for _, _, ev in scored:
        dkey = str(ev.get('date') or ev.get('game_date') or '')[:10]
        if dkey and date_counts.get(dkey, 0) >= max_per_date:
            overflow.append(ev)
            continue
        if dkey:
            date_counts[dkey] = date_counts.get(dkey, 0) + 1
        picked.append(ev)
        if len(picked) >= limit:
            break

    if len(picked) < limit:
        for ev in overflow:
            picked.append(ev)
            if len(picked) >= limit:
                break

    return [
        {
            'id': ev.get('id'),
            'date': str(ev.get('date') or ev.get('game_date') or '')[:10],
            'kind': str(ev.get('kind') or 'episode'),
            'important': bool(ev.get('important')),
            'known_by': list(ev.get('known_by') or [])[:8],
            'text': str(ev.get('text') or ev.get('summary') or '')[:260],
        }
        for ev in picked
    ]


class SuggesterEngine:
    """Clean Draft-then-Accept LLM suggester engine for all 10 world/NPC domains."""

    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.tree = pipeline.tree
        self.view = pipeline.view

    def suggest(
        self,
        kind: str,
        *,
        hint: str = '',
        actor_id: str = '',
        actor_ids: list[str] | None = None,
        location: str = '',
        focus_mode: str = 'mix',
        target_circles: list[str] | None = None,
    ) -> dict:
        from ..connector.transport import extract_assistant_content

        clean_kind = kind.strip().lower()
        if clean_kind not in SUGGESTER_KINDS:
            raise ValueError(f'Unknown suggester kind {kind!r}.')

        picked_actors = [str(a).strip() for a in (actor_ids or []) if str(a).strip()]
        if actor_id and actor_id not in picked_actors:
            picked_actors.insert(0, actor_id)
        clean_circles = [
            str(c).strip() for c in (target_circles or [])
            if str(c).strip() in ALL_CIRCLES
        ]
        clean_circles = list(dict.fromkeys(clean_circles))

        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid) if cid is not None else {}
            cards = self.view.cards(cid) if cid is not None else {}
            all_events = self.view.events(cid)
            recent_events = [str(e.get('text') or '')[:260] for e in all_events[-12:]]

        cur_date = str((state.get('scene') or {}).get('clock') or '')[:10] or self.pipeline.campaign.calendar.default_date
        pid = self.pipeline.campaign.protagonist.id
        pname = self.pipeline.campaign.protagonist.name
        premise = list(self.pipeline.campaign.premise)
        cast_ref = _build_cast_reference(
            picked_actors=picked_actors,
            state=state,
            cards=cards,
            protagonist_id=pid,
        )
        sheets = (state.get('characters') or {}).get('sheets') or {}
        baselines = (state.get('characters') or {}).get('baselines') or {}
        lives = (state.get('world_state') or {}).get('lives') or {}

        common_rules = (
            'ОБЩИЕ СТРОГИЕ ПРАВИЛА:\n'
            '1. Пиши на чистом русском, строго соблюдай пол, род и канон из campaign_premise и cast_reference '
            '(проверяй женский/мужской род каждого персонажа по его brief в cast_reference!).\n'
            '2. Используй ТОЛЬКО реальные строковые id персонажей из cast_reference (латиницей, например "byleth", "felix"), а не русские имена в полях actor_id/actor_a/actor_b/actors.\n'
            f'3. НЕ пиши готовых сцен, пьес, диалогов с репликами и действий за протагониста ({pname}, id="{pid}"). '
            'Давай сухие, ёмкие, пригодные для базы памяти записи, а не фанфик.'
        )

        if clean_kind == 'offscreen':
            threads = (state.get('world_state') or {}).get('threads') or {}
            loc_nodes = ((state.get('world_state') or {}).get('location_catalog') or {}).get('nodes') or []
            loc_names = [str(n.get('name')) for n in loc_nodes if isinstance(n, dict) and n.get('name')][:30]
            leap = self.pipeline.campaign.calendar.leap_years
            effective_actors = picked_actors or _pick_offscreen_cast(
                state=state, cards=cards, all_events=all_events,
                protagonist_id=pid, cur_date=cur_date, leap_years=leap, limit=5,
            )

            cast_dossiers = []
            for aid in effective_actors[:10]:
                sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
                cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
                bl = baselines.get(aid) if isinstance(baselines.get(aid), dict) else {}
                lf = lives.get(aid) if isinstance(lives.get(aid), dict) else {}
                rels = sh.get('relationships') if isinstance(sh.get('relationships'), dict) else {}
                peer_rels = {}
                for other in effective_actors:
                    if other != aid and other in rels:
                        v = rels[other]
                        txt = str(v.get('text') or v.get('summary') or '') if isinstance(v, dict) else str(v or '')
                        if txt.strip():
                            peer_rels[other] = txt.strip()[:260]
                cast_dossiers.append({
                    'id': aid,
                    'name': str(cd.get('name') or sh.get('name') or aid),
                    'character': str(bl.get('character') or sh.get('summary') or cd.get('profile') or '')[:320],
                    'goal': str(sh.get('current_goal') or ''),
                    'life_focus': str(lf.get('current_focus') or lf.get('now') or lf.get('text') or lf.get('goal') or '')[:260],
                    'peer_relationships': peer_rels,
                })

            active_threads = [
                {'title': str(t.get('title') or tid), 'text': str(t.get('text') or t.get('summary') or '')[:220]}
                for tid, t in threads.items()
                if isinstance(t, dict) and str(t.get('status') or 'active') == 'active'
            ][:8]
            active_conflicts = [
                f"{c['actor_a']}↔{c['actor_b']} ({c['severity']}): {c['summary'][:140]}"
                for c in list_conflicts(state, current_day=cur_date, leap_years=leap)
                if c.get('effective_status') != 'resolved'
            ][:10]
            active_clocks = [
                f"{c['title']} ({c['filled']}/{c['segments']}): {str(c.get('description') or '')[:140]}"
                for c in extract_clocks(state).values()
                if c.get('status') == 'active'
            ][:6]
            deep_episodes = _gather_deep_episodes(
                all_events,
                focus_actors=effective_actors,
                cards=cards,
                sheets=sheets,
                lives=lives,
                hint=hint,
                semantic=getattr(self.pipeline, 'semantic', None),
                mode='offscreen_life',
                limit=12,
            )

            mode_instr = {
                'happenings': 'Все элементы делай с subtype="happening" — конкретные события, произошедшие между выбранными NPC за кадром.',
                'threads': 'Все элементы делай с subtype="thread" — новые или развивающиеся скрытые сюжетные нити и интриги.',
                'finds': 'Все элементы делай с subtype="find" — физические находки, записки, следы на локациях, на которые игрок сможет наткнуться.',
            }.get(focus_mode, 'Скомбинируй разные subtype: 2 события ("happening"), 1 развитие нити ("thread") и 1 физическую зацепку/находку на локации ("find").')

            payload = {
                'kind': 'offscreen',
                'current_date': cur_date,
                'protagonist': {'id': pid, 'name': pname},
                'campaign_premise': premise,
                'cast_reference': cast_ref,
                'focus_mode': focus_mode,
                'hint': hint,
                'location': location,
                'selected_characters': cast_dossiers,
                'active_threads': active_threads,
                'active_conflicts': active_conflicts,
                'active_clocks': active_clocks,
                'known_locations': loc_names,
                'relevant_past_scenes': deep_episodes,
                'recent_events': recent_events[-6:],
            }
            system = (
                'Ты режиссёр живого мира RPG «за кадром». Придумай 3–4 свежих, логичных и небанальных события, '
                'которые происходят ВНЕ ПОЛЯ ЗРЕНИЯ протагониста с участием персонажей из selected_characters, '
                'опираясь на их старые сцены (relevant_past_scenes), личные фокусы, конфликты, часы мира и активные нити.\n'
                f'{mode_instr}\n'
                'Описывай каждое событие как краткую фактологическую сводку (2–3 предложения, без длинных диалогов).\n'
                'Верни строго JSON:\n'
                '{"summary": "1–2 предложения общей картины за кадром", '
                '"items": [{"subtype": "happening"|"thread"|"find", "title": str, "text": str, '
                '"actors": ["actor_id"], "location": str, "visible_trace": "как игрок может косвенно заметить последствие", "date": "YYYY-MM-DD"}]}.\n'
                f'{common_rules}'
            )
        elif clean_kind == 'bonds':
            existing_bonds = [
                f"{b.get('actor_a')}↔{b.get('actor_b')}: {str(b.get('summary') or '')[:120]}"
                for b in list_bonds(state)
                if not picked_actors or b.get('actor_a') in picked_actors or b.get('actor_b') in picked_actors
            ][:15]
            payload = {
                'kind': 'bonds',
                'current_date': cur_date,
                'protagonist': {'id': pid, 'name': pname},
                'campaign_premise': premise,
                'cast_reference': cast_ref,
                'focus_actor_ids': [a for a in picked_actors if a != pid],
                'existing_bonds': existing_bonds,
                'hint': hint,
                'recent_events': recent_events,
            }
            system = (
                'Ты редактор матрицы отношений NPC↔NPC в живой RPG-кампании.\n'
                f'ЗАДАЧА: Предложи 2–4 новые или обновлённые связи СТРОГО МЕЖДУ ДВУМЯ NPC (actor_a != "{pid}" и actor_b != "{pid}", actor_a != actor_b).\n'
                'ФОРМАТ: Поле "text" — это НЕ сцена, НЕ диалог и НЕ готовый сценарий! Это 1–2 сухих, точных предложения '
                'о текущей динамике отношений между двумя NPC (уважение, трение, соперничество, общий интерес, взаимная настороженность), '
                'которое ляжет в карточку связи.\n'
                'Верни строго JSON:\n'
                '{"summary": "1 предложение", "items": [{"title": "Краткий ярлык связи", "actor_a": "npc_id_1", "actor_b": "npc_id_2", '
                '"tone": "warm"|"neutral"|"tense"|"rival", "text": "1–2 предложения сути отношений без диалогов и без протагониста"}]}.\n'
                f'{common_rules}'
            )
        elif clean_kind == 'lives':
            existing_lives = {
                aid: str(lv.get('current_focus') or lv.get('now') or lv.get('text') or '')[:180]
                for aid, lv in lives.items()
                if isinstance(lv, dict) and aid != pid and (not picked_actors or aid in picked_actors)
            }
            payload = {
                'kind': 'lives',
                'current_date': cur_date,
                'protagonist': {'id': pid, 'name': pname},
                'campaign_premise': premise,
                'cast_reference': cast_ref,
                'focus_actor_ids': [a for a in picked_actors if a != pid],
                'existing_lives': existing_lives,
                'hint': hint,
                'recent_events': recent_events,
            }
            system = (
                'Ты редактор подсистемы «Чем живут NPC» (долговременная жизнь за кадром) в живой RPG-кампании.\n'
                f'ЗАДАЧА: Предложи 2–4 устойчивых самостоятельных дела/линии для NPC на несколько дней или неделю (СТРОГО actor_id != "{pid}"!). '
                'Чем конкретный NPC живёт за кадром в эти дни — учёба, длительная тренировка, ремесло, исследование, переписка, семейные заботы, личный проект.\n'
                'ЗАПРЕТ: НЕ пиши сиюминутные планы на ближайший час/вечер (вроде «в семь пойти в парную», «поужинать сегодня», «отдохнуть после разговора») и НЕ пиши готовую сцену/диалог с протагонистом!\n'
                'ФОРМАТ: Поле "text" — 1–2 конкретных предложения долговременного за-кадрового фокуса NPC на ближайшие дни, а "notes" — 1 короткое предложение о направлении, к которому он(а) идёт без протагониста.\n'
                'Верни строго JSON:\n'
                '{"summary": "1 предложение", "items": [{"actor_id": "npc_id", "title": "Короткая тема", '
                '"text": "1–2 предложения чем NPC занят за кадром в эти дни", "notes": "вектор на ближайшие дни без протагониста"}]}.\n'
                f'{common_rules}'
            )
        elif clean_kind == 'conflicts':
            existing_cfl = [
                f"{c['actor_a']}↔{c['actor_b']} ({c['severity']}): {c['summary'][:120]}"
                for c in list_conflicts(state, current_day=cur_date, leap_years=self.pipeline.campaign.calendar.leap_years)
                if c['effective_status'] != 'resolved'
            ][:15]
            payload = {
                'kind': 'conflicts',
                'current_date': cur_date,
                'protagonist': {'id': pid, 'name': pname},
                'campaign_premise': premise,
                'cast_reference': cast_ref,
                'focus_actor_ids': picked_actors,
                'existing_conflicts': existing_cfl,
                'hint': hint,
                'recent_events': recent_events,
            }
            system = (
                'Ты драматург живой RPG-кампании. Подбери 3–4 органичных, острых межличностных трения или конфликта '
                'МЕЖДУ ПЕРСОНАЖАМИ (в первую очередь NPC↔NPC, опираясь на их характеры, прошлое, дома, убеждения и ревность — '
                'чтобы мир не скатывался в стерильный «розовый уют»!).\n'
                'ФОРМАТ: НЕ готовый сценарий и НЕ диалог! Короткое 1–2-предложное описание сути трения + конкретный `trigger` (от какой искры вспыхнет).\n'
                'Уровни `severity`: "tension" (холодок/затаённая обида/острая тема), "rift" (явная ссора/разрыв), "hot" (взрывоопасное столкновение, готовое вспыхнуть прямо на глазах протагониста).\n'
                'Верни строго JSON:\n'
                '{"summary": "1 предложение", "items": [{"title": str, "actor_a": "id1", "actor_b": "id2", '
                '"severity": "tension"|"rift"|"hot", "text": "1–2 предложения сути конфликта", "trigger": "на какое слово/ситуацию вспыхивает"}]}.\n'
                f'{common_rules}'
            )
        elif clean_kind == 'rumors':
            cal = self.pipeline.campaign.calendar
            rm_mode = focus_mode if focus_mode in ('mix', 'offscreen_life', 'deep_echo', 'recent') else 'mix'
            existing_rumors = [
                {
                    'id': r['id'],
                    'title': r['title'],
                    'text': r['text'][:180],
                    'circles': r['circles'],
                }
                for r in list_rumors(state, current_day=cur_date, calendar=cal, status='active')
            ][:20]
            closed_set = set(CLOSED_CIRCLES)
            circles_guide = [
                {'id': cid, 'label': lbl, 'closed': cid in closed_set}
                for cid, lbl in ALL_CIRCLES.items()
            ]
            # Auto-pick offscreen NPCs when no specific actors chosen (especially for offscreen_life/mix)
            spotlight_actors = [a for a in picked_actors if a != pid]
            if not spotlight_actors and rm_mode in ('offscreen_life', 'mix', 'deep_echo'):
                spotlight_actors = _pick_offscreen_cast(
                    state=state,
                    cards=cards,
                    all_events=all_events,
                    protagonist_id=pid,
                    target_circles=clean_circles,
                    cur_date=cur_date,
                    leap_years=cal.leap_years,
                    limit=5,
                )
            deep_episodes = _gather_deep_episodes(
                all_events,
                focus_actors=picked_actors or spotlight_actors,
                cards=cards,
                sheets=sheets,
                lives=lives,
                hint=hint,
                semantic=getattr(self.pipeline, 'semantic', None),
                mode=rm_mode,
                limit=12,
            )
            spotlight_dossiers = []
            for aid in spotlight_actors[:8]:
                cd = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
                sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
                lv = lives.get(aid) if isinstance(lives.get(aid), dict) else {}
                spotlight_dossiers.append({
                    'id': aid,
                    'name': str(cd.get('name') or sh.get('name') or aid),
                    'group': str(cd.get('group') or sh.get('faction') or 'other'),
                    'goal': str(sh.get('current_goal') or '')[:180],
                    'life_focus': str(lv.get('current_focus') or lv.get('now') or lv.get('text') or '')[:200],
                })
            active_conflicts = [
                f"{c['actor_a']}↔{c['actor_b']} ({c['severity']}): {c['summary'][:140]}"
                for c in list_conflicts(state, current_day=cur_date, leap_years=cal.leap_years)
                if c.get('effective_status') != 'resolved'
            ][:10]
            active_clocks = [
                f"{c['title']} ({c['filled']}/{c['segments']}): {str(c.get('description') or '')[:140]}"
                for c in extract_clocks(state).values()
                if c.get('status') == 'active'
            ][:6]
            ws_off = state.get('world_state') or {}
            offscreen_notes = [
                f"{o.get('title') or ''}: {str(o.get('visible_trace') or o.get('text') or '')[:160]}"
                for o in (ws_off.get('offscreen') or [])[-6:]
                if isinstance(o, dict)
            ]
            threads = ws_off.get('threads') or {}
            for tid, t in list(threads.items())[:4]:
                if isinstance(t, dict) and str(t.get('status') or 'active') == 'active':
                    offscreen_notes.append(f"Нить «{t.get('title') or tid}»: {str(t.get('visible_trace') or t.get('text') or '')[:160]}")

            # Rebuild cast_reference so auto-picked offscreen NPCs are guaranteed to be included
            rumor_cast_ref = _build_cast_reference(
                picked_actors=list(dict.fromkeys([*picked_actors, *spotlight_actors])),
                state=state,
                cards=cards,
                protagonist_id=pid,
                limit=18,
            )

            mode_guides = {
                'recent': (
                    'РЕЖИМ «ПО СВЕЖЕМУ»: опирайся на последние сыгранные сцены и то, как свидетели/слуги '
                    'пересказывают или искажают недавние поступки персонажей.'
                ),
                'offscreen_life': (
                    f'РЕЖИМ «ВНЕ ПОЛЯ ЗРЕНИЯ {pname.upper()}»: ВСЕ 2–4 слуха должны описывать живую жизнь монастыря/Фодлана '
                    f'БЕЗ участия {pname} (не привязывай их к последнему уроку или действиям игрока)! '
                    'Опирайся на spotlight_dossiers (дела и цели NPC), active_conflicts, active_clocks, offscreen_notes и relevant_past_scenes.'
                ),
                'deep_echo': (
                    'РЕЖИМ «ОТГОЛОСКИ СТАРЫХ СЦЕН»: возьми более старые эпизоды и арки из relevant_past_scenes '
                    '(НЕ самые последние ходы!) и придумай 2–4 слуха о том, как старые события внезапно всплыли, обросли домыслами или дали неожиданный отголосок спустя дни.'
                ),
                'mix': (
                    f'РЕЖИМ «ЖИВОЙ МИР (СМЕШАННО)»: предложи 3–4 слуха — максимум 1 отголосок событий с участием {pname}, '
                    f'а остальные 2–3 — полностью про жизнь других NPC, интриги, конфликты и дела мира БЕЗ {pname} '
                    '(опираясь на spotlight_dossiers, active_conflicts, active_clocks, offscreen_notes и relevant_past_scenes).'
                ),
            }
            circle_rule = (
                f'ОБЯЗАТЕЛЬНО: каждый слух должен включать хотя бы один круг из target_circles: {clean_circles}!'
                if clean_circles else
                'Поле "circles": 1–3 строковых ключа СТРОГО из valid_circles (закрытые круги ashen_wolves / wolves_first / antagonists выбирай только для тайных внутренних сплетен!).'
            )

            payload = {
                'kind': 'rumors',
                'rumor_mode': rm_mode,
                'current_date': cur_date,
                'protagonist': {'id': pid, 'name': pname},
                'campaign_premise': premise,
                'cast_reference': rumor_cast_ref,
                'focus_actor_ids': picked_actors,
                'spotlight_dossiers': spotlight_dossiers,
                'target_circles': clean_circles,
                'location': location,
                'hint': hint,
                'valid_circles': circles_guide,
                'existing_rumors': existing_rumors,
                'active_conflicts': active_conflicts,
                'active_clocks': active_clocks,
                'offscreen_notes': offscreen_notes,
                'relevant_past_scenes': deep_episodes,
                'recent_events': recent_events[-6:] if rm_mode in ('recent', 'mix') else [],
            }
            system = (
                'Ты генератор живых слухов и сплетен для RPG-кампании.\n'
                f'{mode_guides[rm_mode]}\n'
                'НЕ дублируй существующие слухи из existing_rumors! Если заданы focus_actor_ids — делай слухи вокруг них.\n'
                'СТРОГИЕ ПРАВИЛА ФОРМАТА:\n'
                '- Поле "text" — сама молва (1–2 предложения, как пересказывают люди), НЕ сцена и НЕ диалог.\n'
                '- Поле "initial_version" (опционально) — более искажённая версия «испорченного телефона».\n'
                '- Поле "truth": "true" | "partial" | "false" | "unknown".\n'
                '- Поле "note": короткая закулисная правда для ГМ (не уходит Писателю).\n'
                f'- {circle_rule}\n'
                '- Поле "about": список actor_id из cast_reference (или id протагониста).\n'
                '- Поле "spread": "none" | "slow" | "normal" | "fast"; "fade_days": целое 5..25 (обычно 10–14).\n'
                '- Поле "reactions": 0–2 адресные реакции конкретных NPC ({"who": "actor_id", "what": "как реагирует"}).\n'
                'Верни строго JSON:\n'
                '{"summary": "1 предложение", "items": [{"title": str, "text": str, "initial_version": str, '
                '"truth": "true"|"partial"|"false"|"unknown", "note": str, "about": ["actor_id"], '
                '"circles": ["circle_id"], "spread": "none"|"slow"|"normal"|"fast", "fade_days": int, '
                '"reactions": [{"who": "actor_id", "what": str}]}]}.\n'
                f'{common_rules}'
            )
        else:
            kind_guides = {
                'hooks': 'Предложи 2–4 коротких повода (1–2 предложения), с которыми NPC может сам обратиться в разговоре. Не пиши готовую сцену и не предрешай согласие протагониста.',
                'secrets': 'Предложи 2–3 тайны мира/персонажей с 2–3 физическими уликами (clues) для расследования. Без готовой развязки.',
                'letters': 'Предложи 2–3 коротких письма (gist на 2–3 предложения) от конкретных NPC.',
                'calendar': 'Предложи 2–3 предстоящих события календаря (дата YYYY-MM-DD, краткое описание без готового исхода).',
                'world_clocks': 'Предложи 2–3 фоновых «часов мира» (segments 4–6) для развивающихся процессов за кадром.',
                'reputation': 'Предложи 2–3 формулировки репутации протагониста в разных кругах/фракциях (1–2 предложения).',
            }
            payload = {
                'kind': clean_kind,
                'current_date': cur_date,
                'protagonist': {'id': pid, 'name': pname},
                'campaign_premise': premise,
                'cast_reference': cast_ref,
                'hint': hint,
                'actor_id': actor_id,
                'actor_ids': picked_actors,
                'location': location,
                'recent_events': recent_events,
            }
            system = (
                f'Ты генератор идей для живой RPG-кампании (категория: {clean_kind}).\n'
                f'{kind_guides.get(clean_kind, "Предложи 2–4 свежие, ёмкие записи.")}\n'
                'Верни строго JSON: '
                '{"summary": str, "items": [{"title": str, "text": str, "actor_id": str, "actor_b": str, '
                '"date": str, "segments": int, "clues": [str], "kind": str}]}.\n'
                f'{common_rules}'
            )
        resp = self.pipeline.dispatch_llm('review', {
            'messages': [
                {'role': 'system', 'content': system},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ],
            'temperature': 0.55,
        }, purpose=f'Предложить идеи ({clean_kind})')
        raw = extract_assistant_content(resp).strip()
        try:
            parsed = json.loads(raw)
        except ValueError:
            s, e = raw.find('{'), raw.rfind('}')
            parsed = json.loads(raw[s:e + 1]) if (s != -1 and e > s) else {'summary': '', 'items': []}

        raw_items = list(parsed.get('items') or [])[:6]
        if clean_kind == 'rumors':
            valid_circles = set(ALL_CIRCLES.keys())
            valid_truths = {'true', 'partial', 'false', 'unknown'}
            valid_spreads = {'none', 'slow', 'normal', 'fast'}
            clean_items = []
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                txt = str(it.get('text') or '').strip()
                if not txt:
                    continue
                title = str(it.get('title') or '').strip() or txt[:60]
                truth = str(it.get('truth') or 'partial').strip().lower()
                if truth not in valid_truths:
                    truth = 'unknown'
                spread = str(it.get('spread') or 'normal').strip().lower()
                if spread not in valid_spreads:
                    spread = 'normal'
                try:
                    fade_days = max(3, min(60, int(it.get('fade_days') if it.get('fade_days') is not None else 12)))
                except (TypeError, ValueError):
                    fade_days = 12
                about = list(dict.fromkeys(
                    _resolve_actor_id(str(a), cards, sheets)
                    for a in (it.get('about') or [])
                    if str(a).strip()
                ))
                circles = list(dict.fromkeys(
                    str(c).strip() for c in (it.get('circles') or []) if str(c).strip() in valid_circles
                ))
                if clean_circles and not (set(circles) & set(clean_circles)):
                    circles = list(dict.fromkeys([*clean_circles[:2], *circles]))
                if not circles:
                    circles = list(clean_circles[:2]) if clean_circles else ['other']
                reactions = []
                for rc in (it.get('reactions') or []):
                    if not isinstance(rc, dict):
                        continue
                    who = _resolve_actor_id(str(rc.get('who') or ''), cards, sheets)
                    what = str(rc.get('what') or '').strip()
                    if who and what and who != pid:
                        reactions.append({'who': who, 'what': what, 'triggered': False})
                clean_items.append({
                    'title': title,
                    'text': txt,
                    'initial_version': str(it.get('initial_version') or '').strip(),
                    'truth': truth,
                    'note': str(it.get('note') or '').strip(),
                    'about': [a for a in about if a],
                    'circles': circles,
                    'spread': spread,
                    'fade_days': fade_days,
                    'reactions': reactions,
                })
            raw_items = clean_items

        job_id = f'sug_{clean_kind}_{uuid.uuid4().hex[:8]}'
        draft = {
            'job_id': job_id,
            'kind': clean_kind,
            'summary': str(parsed.get('summary') or ''),
            'items': raw_items,
        }
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, ?, 'draft', ?, ?, ?)",
                (job_id, cid, f'suggest:{clean_kind}', node_text(self.tree.put(payload)), node_text(self.tree.put(draft)), utc_now()),
            )
        return draft

    def accept_suggestion(self, job_id: str, *, item_indices: list[int] | None = None) -> int:
        with self.pipeline.db_lock:
            row = self.db.execute('SELECT status, output_node FROM assistant_jobs WHERE id=?', (job_id,)).fetchone()
            if row is None or row[0] != 'draft':
                raise RuntimeError(f'Suggestion draft {job_id!r} not ready.')
            draft = self.tree.get(text_node(row[1]))
            cid_now = active_commit(self.db)
            cards = self.view.cards(cid_now) if cid_now is not None else {}

        kind = draft['kind']
        items = draft.get('items') or []
        chosen = [items[i] for i in (item_indices if item_indices is not None else range(len(items))) if 0 <= i < len(items)]
        pid = self.pipeline.campaign.protagonist.id

        def mutate(state: dict):
            sheets = (state.get('characters') or {}).get('sheets') or {}
            for it in chosen:
                if not isinstance(it, dict):
                    continue
                if kind == 'rumors':
                    cur_day = str((state.get('scene') or {}).get('clock') or '')[:10] or self.pipeline.campaign.calendar.default_date
                    save_rumor(
                        state,
                        {
                            'title': str(it.get('title') or '').strip(),
                            'text': str(it.get('text') or it.get('title') or '').strip(),
                            'initial_version': str(it.get('initial_version') or '').strip(),
                            'truth': str(it.get('truth') or 'unknown').strip(),
                            'note': str(it.get('note') or '').strip(),
                            'about': [
                                _resolve_actor_id(str(a), cards, sheets)
                                for a in (it.get('about') or [])
                                if str(a).strip()
                            ],
                            'circles': list(it.get('circles') or []),
                            'spread': str(it.get('spread') or 'normal').strip(),
                            'fade_days': it.get('fade_days', 12),
                            'reactions': [
                                {
                                    'who': _resolve_actor_id(str(rc.get('who') or ''), cards, sheets),
                                    'what': str(rc.get('what') or '').strip(),
                                    'triggered': False,
                                }
                                for rc in (it.get('reactions') or [])
                                if isinstance(rc, dict) and str(rc.get('who') or '').strip() and str(rc.get('what') or '').strip()
                            ],
                            'status': 'active',
                            'origin': 'suggester',
                        },
                        current_day=cur_day,
                        origin='suggester',
                        calendar=self.pipeline.campaign.calendar,
                    )
                elif kind == 'hooks':
                    hid = f'hk_{uuid.uuid4().hex[:8]}'
                    aid = _resolve_actor_id(str(it.get('actor_id') or ''), cards, sheets)
                    state.setdefault('hooks', {})[hid] = normalize_hook(hid, {
                        'id': hid, 'actor_id': aid,
                        'title': str(it.get('title') or hid), 'text': str(it.get('text') or ''),
                        'kind': str(it.get('kind') or 'initiative'),
                    })
                elif kind == 'secrets':
                    sid = f'secret:s_{uuid.uuid4().hex[:8]}'
                    clues = [{'id': f'cl_{i}', 'text': str(c), 'found': False} for i, c in enumerate(it.get('clues') or [])]
                    owner = _resolve_actor_id(str(it.get('actor_id') or ''), cards, sheets)
                    state.setdefault('knowledge', {}).setdefault('items', {})[sid] = {
                        'id': sid, 'source_domain': 'secrets', 'visibility': 'secret',
                        'owner': owner, 'title': str(it.get('title') or sid),
                        'truth': str(it.get('text') or ''), 'clues': clues, 'known_by': [], 'updated_at': utc_now(),
                    }
                elif kind == 'letters':
                    lid = f'lt_{uuid.uuid4().hex[:8]}'
                    sender = _resolve_actor_id(str(it.get('actor_id') or ''), cards, sheets) or 'Неизвестный'
                    state.setdefault('letters', {})[lid] = {
                        'id': lid, 'sender': sender,
                        'to': self.pipeline.campaign.protagonist.name, 'gist': str(it.get('text') or ''),
                        'date': str(it.get('date') or ''), 'status': 'pending', 'updated_at': utc_now(),
                    }
                elif kind == 'calendar':
                    eid = f'cal_{uuid.uuid4().hex[:8]}'
                    state.setdefault('commitments', {}).setdefault('schedule', {}).setdefault('entries', {})[eid] = {
                        'id': eid, 'title': str(it.get('title') or eid), 'text': str(it.get('text') or ''),
                        'date': str(it.get('date') or ''), 'repeat': 'once', 'kind': str(it.get('kind') or 'other'),
                        'status': 'active', 'notice': 3, 'updated_at': utc_now(),
                    }
                elif kind == 'world_clocks':
                    cid_k = f'clk_{uuid.uuid4().hex[:8]}'
                    wc = state.setdefault('rumors', {}).setdefault('world_clocks', {})
                    target = wc.setdefault('items', {}) if 'items' in wc and isinstance(wc['items'], dict) else wc
                    target[cid_k] = normalize_clock(cid_k, {
                        'id': cid_k, 'title': str(it.get('title') or cid_k),
                        'description': str(it.get('text') or ''), 'segments': int(it.get('segments') or 4),
                        'last_tick_day': str(state.get('scene', {}).get('clock') or '')[:10],
                    })
                elif kind == 'lives':
                    aid = _resolve_actor_id(str(it.get('actor_id') or ''), cards, sheets)
                    if not aid or aid == pid:
                        continue
                    state.setdefault('world_state', {}).setdefault('lives', {})[aid] = {
                        'actor_id': aid, 'current_focus': str(it.get('text') or it.get('title') or ''),
                        'notes': str(it.get('notes') or ''),
                        'status': 'active', 'updated_at': utc_now(),
                    }
                elif kind == 'reputation':
                    save_reputation(state, {'title': it.get('title') or 'Круг', 'text': it.get('text') or ''})
                elif kind == 'bonds':
                    a = _resolve_actor_id(str(it.get('actor_a') or it.get('actor_id') or ''), cards, sheets)
                    b = _resolve_actor_id(str(it.get('actor_b') or ''), cards, sheets)
                    if not a or not b or a == b or a == pid or b == pid:
                        continue
                    save_bond(state, {
                        'actor_a': a, 'actor_b': b,
                        'tone': str(it.get('tone') or 'neutral'),
                        'summary': str(it.get('text') or ''),
                    })
                elif kind == 'conflicts':
                    a = _resolve_actor_id(str(it.get('actor_a') or it.get('actor_id') or ''), cards, sheets)
                    b = _resolve_actor_id(str(it.get('actor_b') or ''), cards, sheets)
                    if not a or not b or a == b:
                        continue
                    cur_day = str((state.get('scene') or {}).get('clock') or '')[:10]
                    save_conflict(state, {
                        'actor_a': a,
                        'actor_b': b,
                        'severity': str(it.get('severity') or 'tension'),
                        'status': 'active',
                        'summary': str(it.get('text') or it.get('title') or ''),
                        'trigger': str(it.get('trigger') or ''),
                    }, current_day=cur_day)
                elif kind == 'offscreen':
                    ws = state.setdefault('world_state', {})
                    sub = str(it.get('subtype') or 'happening').strip().lower()
                    actors = [
                        _resolve_actor_id(str(x), cards, sheets)
                        for x in (it.get('actors') or [])
                        if str(x).strip()
                    ]
                    if not actors and it.get('actor_id'):
                        actors = [_resolve_actor_id(str(it['actor_id']), cards, sheets)]
                    actors = [a for a in actors if a and a != pid]
                    loc = str(it.get('location') or '').strip()
                    dt = str(it.get('date') or (state.get('scene') or {}).get('clock') or '')[:10]
                    vtrace = str(it.get('visible_trace') or '').strip()
                    if sub == 'thread':
                        tid = f'thr_{uuid.uuid4().hex[:8]}'
                        ws.setdefault('threads', {})[tid] = {
                            'id': tid,
                            'title': str(it.get('title') or 'Сюжетная нить'),
                            'text': str(it.get('text') or ''),
                            'actors': actors,
                            'location': loc,
                            'visible_trace': vtrace,
                            'status': 'active',
                            'date': dt,
                            'updated_at': utc_now(),
                        }
                    elif sub == 'find':
                        fid = f'find_{uuid.uuid4().hex[:8]}'
                        ws.setdefault('finds', {})[fid] = {
                            'id': fid,
                            'title': str(it.get('title') or 'След за кадром'),
                            'text': str(it.get('text') or ''),
                            'actors': actors,
                            'location': loc,
                            'visible_trace': vtrace,
                            'found': False,
                            'status': 'active',
                            'date': dt,
                            'updated_at': utc_now(),
                        }
                    else:
                        ws.setdefault('offscreen', []).append({
                            'id': f'off_{uuid.uuid4().hex[:8]}',
                            'title': str(it.get('title') or 'Событие за кадром'),
                            'text': str(it.get('text') or ''),
                            'actors': actors,
                            'location': loc,
                            'visible_trace': vtrace,
                            'date': dt,
                            'status': 'active',
                            'created_at': utc_now(),
                        })

        def after(new_cid: int):
            self.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=? WHERE id=?",
                (new_cid, job_id),
            )

        return write_commit(self.db, self.tree, mutate, origin=f'suggest:{job_id}', after=after, lock=self.pipeline.db_lock)

    def discard_suggestion(self, job_id: str) -> dict:
        """Mark a pending suggestion draft as discarded without mutating campaign state."""
        clean_id = str(job_id or '').strip()
        if not clean_id:
            raise ValueError('Укажи job_id черновика.')
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            row = self.db.execute(
                'SELECT status, kind FROM assistant_jobs WHERE id=?',
                (clean_id,),
            ).fetchone()
            if row is None:
                raise KeyError(clean_id)
            if row[0] != 'draft':
                raise ValueError(f'Черновик {clean_id!r} уже обработан ({row[0]}).')
            self.db.execute(
                "UPDATE assistant_jobs SET status='discarded' WHERE id=?",
                (clean_id,),
            )
        return {'status': 'discarded', 'job_id': clean_id, 'kind': str(row[1] or '')}

    def compress_actor_beliefs_draft(self, actor_id: str, *, target_max: int = 12) -> dict:
        from ..connector.transport import extract_assistant_content

        with self.pipeline.db_lock:
            cid = active_commit(self.db)
            state = self.view.state(cid)
            bmap = (state.get('beliefs') or {}).get(actor_id) or {}
            active = {k: v for k, v in bmap.items() if isinstance(v, dict) and v.get('status') in (None, 'active')}
        if not active:
            raise ValueError(f'No active beliefs for {actor_id!r}.')

        resp = self.pipeline.dispatch_llm('review', {
            'messages': [
                {
                    'role': 'system',
                    'content': (
                        f'Объедини и сожми убеждения персонажа до максимум {int(target_max)} ёмких записей без потери важных фактов. '
                        'Верни строго JSON: {"beliefs": [{"id": str, "text": str, "belief_kind": str}]}.'
                    ),
                },
                {'role': 'user', 'content': json.dumps({'actor_id': actor_id, 'beliefs': active}, ensure_ascii=False)},
            ],
            'temperature': 0.2,
        }, purpose=f'Сжатие убеждений ({actor_id})')
        raw = extract_assistant_content(resp).strip()
        try:
            parsed = json.loads(raw)
        except ValueError:
            s, e = raw.find('{'), raw.rfind('}')
            parsed = json.loads(raw[s:e + 1]) if (s != -1 and e > s) else {'beliefs': []}

        job_id = f'bcmp_{uuid.uuid4().hex[:8]}'
        draft = {
            'job_id': job_id,
            'actor_id': actor_id,
            'before_count': len(active),
            'beliefs': list(parsed.get('beliefs') or [])[:target_max],
        }
        with transaction(self.db, self.tree, lock=self.pipeline.db_lock):
            self.db.execute(
                "INSERT INTO assistant_jobs(id, commit_id, kind, status, input_node, output_node, created_at) "
                "VALUES(?, ?, 'belief_compress', 'draft', ?, ?, ?)",
                (job_id, cid, node_text(self.tree.put({'actor_id': actor_id})), node_text(self.tree.put(draft)), utc_now()),
            )
        return draft

    def accept_belief_compression(self, job_id: str) -> int:
        with self.pipeline.db_lock:
            row = self.db.execute('SELECT status, output_node FROM assistant_jobs WHERE id=?', (job_id,)).fetchone()
            if row is None or row[0] != 'draft':
                raise RuntimeError(f'Belief compression draft {job_id!r} not ready.')
            draft = self.tree.get(text_node(row[1]))

        actor_id = draft['actor_id']

        def mutate(state: dict):
            state.setdefault('beliefs', {})[actor_id] = {}
            for idx, b in enumerate(draft.get('beliefs') or []):
                if isinstance(b, dict) and b.get('text'):
                    bid = str(b.get('id') or f'cmp_{idx + 1}')
                    apply_belief_update(
                        state,
                        actor_id,
                        bid,
                        {'text': str(b['text']), 'belief_kind': str(b.get('belief_kind') or 'fact')},
                        provenance={'origin': 'belief_compression', 'job_id': job_id},
                    )

        def after(new_cid: int):
            self.db.execute(
                "UPDATE assistant_jobs SET status='accepted', accepted_commit_id=? WHERE id=?",
                (new_cid, job_id),
            )

        return write_commit(self.db, self.tree, mutate, origin=f'belief_compress:{job_id}', after=after, lock=self.pipeline.db_lock)
