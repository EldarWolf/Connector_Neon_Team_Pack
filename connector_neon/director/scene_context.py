"""Read-only, branch-scoped context for the scene planner and the turn corrector."""
import json
from functools import partial

from ..air.baseline_filter import rewrite_native_context
from ..air.request import parse_request
from ..assemble.prompt_v2 import _build_actor_patterns, _mentioned_npcs, find_mentioned_offscene_actors, smart_clip
from ..assemble.retrieval import is_readable, memory_access, tokenize
from ..assemble.selector import episode_excerpt, rank_with_selector, recent_context, run_memory_selector
from ..memory.address import address_block
from ..observe.ledger import extract_story_from_response, story_keys
from ..store import text_node
from ..world.calendar import agenda_lines, clock_summary
from ..world.clocks import render_clocks_lines
from ..world.conflicts import render_scene_conflicts
from ..world.inner_voices import render_inner_voices_for_director, select_inner_voices
from ..world.keepsakes import actor_names, select_keepsakes
from ..world.wardrobe import format_gear_summary, get_actor_visual
from ..world.living_world import render_offscreen_for_scene, render_reputation_lines, render_scene_bonds
from ..world.lore import select_lore
from ..world.pacing import normalize_ego, render_pacing_block
from ..world.quests import render_quests_for_director, select_scene_quests
from ..world.rumors import render_rumors_for_director, select_scene_rumors
from .ensemble import detect_scene_tags
from .npc_state import replay_npc_states


KNOWLEDGE_RULES = (
    '\nДосье, эпизоды, лор и заявка автора — контекст для ведущего. Каждый NPC знает только своё. '
    'Учитывай known_by и visibility, не переноси частную беседу на тех, кто её не слышал. '
    'Состав в roster показывает присутствие, сам по себе не доказывает осведомлённость. '
    'Убеждения и отношения принадлежат конкретному персонажу, они могут быть ошибочны и не взаимны. '
    'Планы, намерения, заметки и условия завершения не являются сыгранными событиями. '
    'Не разглашай скрытые сведения, не назначай игроку слова, решения, переживания и согласие.'
)


def excerpt(value, limit):
    """Keep both the setup and the latest exchange if prose is unusually long."""
    text = str(value or '').strip()
    if len(text) <= limit:
        return text
    head = smart_clip(text, limit // 3)
    tail = text[-(limit - len(head) - 6):]
    return head + '\n[…]\n' + (tail.partition(' ')[2] if ' ' in tail else tail)


def fit_director_context(payload, max_chars):
    """Spend the writer's character budget on the freshest evidence and the cast first."""
    limit = min(250000, max(12000, int(max_chars or 80000)))
    trimmed = []

    def size(value):
        return len(json.dumps(value, ensure_ascii=False))

    excess = size(payload) - limit

    def remove(section, target, key):
        nonlocal excess
        excess -= size(target.pop(key))
        if section not in trimmed:
            trimmed.append(section)

    recent = payload['already_happened_recently']
    episodes = payload['episodes']
    while excess > 0 and len(recent) > 3:
        remove('history', recent, 0)
    while excess > 0 and len(episodes) > 5:
        remove('episodes', episodes, -1)
    for key in ('offscreen', 'rumors', 'mentioned_offstage', 'reputation', 'agenda', 'room_details',
                'commitments', 'clocks', 'world', 'quests', 'inner_voices', 'premise', 'pacing'):
        if excess > 0 and key in payload:
            remove(key, payload, key)
    for key in ('possible_development', 'background', 'beliefs', 'director_notes'):
        if excess <= 0:
            break
        for actor in payload['present']:
            if key in actor:
                remove(key, actor, key)
    while excess > 0 and len(recent) > 1:
        remove('history', recent, 0)
    if excess > 0:
        # Keep at least one exchange and some ranked evidence on small presets.
        for key in ('knowledge', 'episodes'):
            while excess > 0 and len(payload.get(key, [])) > 2:
                remove(key, payload[key], -1)
        for row in [*recent, payload.get('unconfirmed_turn') or {}]:
            if row.get('story') and excess > 0:
                old = row['story']
                row['story'] = excerpt(old, 1800)
                excess -= size(old) - size(row['story'])
                if old != row['story'] and 'history' not in trimmed:
                    trimmed.append('history')
        for actor in payload['present']:
            for key, value in list(actor.items()):
                if excess > 0 and key not in ('id', 'name') and isinstance(value, str) and len(value) > 450:
                    actor[key] = excerpt(value, 450)
                    excess -= size(value) - size(actor[key])
                    if 'present' not in trimmed:
                        trimmed.append('present')
    if excess > 0:
        # A long plan or a large cast can exceed a deliberately tiny preset.
        # Fail before dispatch rather than losing boundaries or part of the cast.
        raise ValueError('Контекст сцены не помещается в лимит. Увеличь объём контекста в настройках моделей.')
    return trimmed


def scene_turns(pipeline, head, state, *, scene_id, place, limit=4):
    """Caller owns db_lock. Keep the unconfirmed AIR reply separate from played history."""
    lineage = set(pipeline.view.lineage(head))
    undo = set((state.get('review_meta') or {}).get('undo_calls') or [])
    statuses = pipeline.ledger.statuses(undo_calls=undo)
    rows = pipeline.db.execute(
        'SELECT c.id,c.commit_id,c.seq,c.request_node,c.response_node,m.story,l.place_key,d.scene_id,d.roster_json '
        'FROM turn_log l JOIN calls c ON c.id=l.call_id '
        'LEFT JOIN manual_review_turns m ON m.call_id=c.id LEFT JOIN director_log d ON d.call_id=c.id '
        "WHERE c.status='ok' AND l.story_hash IS NOT NULL ORDER BY l.seq DESC"
    )
    recent = []
    try:
        for key, cid, seq, req_node, resp_node, edit, room, sid, roster in rows:
            status = statuses.get(key)
            if cid not in lineage or status not in ('applied', 'pending'):
                continue
            same_scene = bool(scene_id and scene_id == sid and room == place)
            if status == 'pending' and not same_scene:
                continue
            story = edit if edit is not None else extract_story_from_response(pipeline.tree.get(text_node(resp_node)))
            if not story:
                continue
            req = pipeline.tree.get(text_node(req_node))
            try:
                request = parse_request(json.loads(req) if isinstance(req, str) else req)
            except (TypeError, ValueError):
                request = None
            recent.append(dict(call_id=key, seq=seq, status=status, place=room, same_scene=same_scene,
                               native=request.native_context if request and same_scene and not recent else '',
                               roster=json.loads(roster or '[]'), clock=request.clock.iso if request and request.clock else '',
                               player_action=request.player_action if request else '', story=story))
            if len(recent) >= limit:
                break
    finally:
        rows.close()
    return recent[::-1]


def _text(record):
    if isinstance(record, dict):
        return record.get('text') or record.get('summary') or ''
    return record or ''


def _available(record, day):
    start = record.get('available_from') or ''
    if isinstance(start, dict):
        start = start.get('date') or ''
    start = str(start)[:10]
    return not start or bool(day and start <= day)


def _cast(state, cards, actors, names, pid, day, query, compact):
    sheets = (state.get('characters') or {}).get('sheets') or {}
    bases = (state.get('characters') or {}).get('baselines') or {}
    lives = (state.get('world_state') or {}).get('lives') or {}
    topics = tokenize(query)
    result = []
    # Share the dossier allowance across the cast. Never drop an actor to fit another.
    scale = min(1.0, 3 / max(1, len(actors))) * (0.28 if compact else 1)
    for aid in actors:
        sheet = sheets.get(aid) or {}
        card = cards.get(aid) or {}
        base = bases.get(aid) or {}
        if base.get('enabled') is False:
            base = {}
        life = lives.get(aid) or {}
        rel = (sheet.get('relationships') or {}).get(pid)
        short = sheet.get('relationship') or sheet.get('attitude') or ''
        if isinstance(rel, dict) and not _available(rel, day):
            rel = short = ''
        beliefs = [b for b in ((state.get('beliefs') or {}).get(aid) or {}).values()
                   if isinstance(b, dict) and b.get('text') and b.get('status') in (None, 'active') and _available(b, day)]
        beliefs.sort(key=lambda b: (len(topics & tokenize(b['text'])), str(b.get('updated_at') or '')), reverse=True)
        fields = {
            'character': (base.get('character') or sheet.get('summary') or card.get('profile')
                          or card.get('summary') or card.get('description'), 2600),
            'speech': (base.get('speech'), 2000),
            'background': (base.get('background') if not compact else '', 2400),
            'goal': (sheet.get('current_goal') or sheet.get('motivation'), 500),
            'relationship': (_text(rel) or short, 2400),
            'recent_relationship': (short if short and short not in str(_text(rel)) and rel else '', 900),
            'current_focus': ((life.get('current_focus') or life.get('now')) if life.get('status') in (None, 'active') else '', 480),
        }
        actor = dict(id=aid, name=names.get(aid, aid))
        vis = get_actor_visual(state, aid)
        if vis['enabled']:
            if vis['appearance']:
                actor['appearance'] = smart_clip(vis['appearance'], 360)
            if vis['active_outfit']:
                ao = vis['active_outfit']
                actor['outfit'] = smart_clip(f"{ao['name']}: {ao['text']}", 360)
        if vis['gear']:
            actor['gear'] = smart_clip(
                format_gear_summary(vis['gear'], include_hidden=True) or 'без оружия и дополнительного снаряжения',
                320,
            )
        if not compact:
            fields.update(director_notes=(card.get('director_notes'), 3600),
                          possible_development=(card.get('development'), 3000))
            for k, rec in (sheet.get('fields') or {}).items():
                if isinstance(rec, dict) and _available(rec, day) and rec.get('status') in (None, 'active'):
                    fields['current_' + k] = (_text(rec), 1800)
            for other, rec in (sheet.get('relationships') or {}).items():
                if other != aid and other in actors and (not isinstance(rec, dict) or _available(rec, day)):
                    actor.setdefault('relationships', {})[other] = excerpt(_text(rec), max(180, int(1600 * scale)))
        for key, (value, size) in fields.items():
            if value:
                actor[key] = excerpt(value, max(90, int(size * scale)))
        if beliefs:
            actor['beliefs'] = [smart_clip(b['text'], max(100, int(600 * scale)))
                                for b in beliefs[:max(1, int(12 * scale))]]
        result.append(actor)
    return result


def _episodes(pipeline, state, events, actors, query, day, compact, context):
    camp = pipeline.campaign
    pid = camp.protagonist.id
    # In a solo scene the protagonist is the focus of retrieval, never a new NPC.
    focus = actors or [pid]
    present = set(focus)
    undo = set((state.get('review_meta') or {}).get('undo_calls') or [])
    readable = [ev for ev in events if is_readable(ev, present_actors=present, protagonist_id=pid,
                                                  current_day=day, undo_calls=undo)]
    scores = pipeline.semantic.score_events(query, readable) if pipeline.semantic and not compact else {}
    important = (state.get('episodes') or {}).get('important_memories') or []
    limit = 5 if compact else 20
    config = {} if compact else pipeline.presets.load()
    mode = str(config.get('selector_mode') or 'off').lower()
    select = partial(run_memory_selector, pipeline, player_action=query, present_actors=focus,
                     current_day=day, context=context, max_chars=max(12000, int(config.get('max_context_chars') or 80000)))
    ranked, _, selector = rank_with_selector(
        readable, mode=mode, selector=select, query=query, present_actors=present, protagonist_id=pid, current_day=day,
        stop_words=camp.stop_words, leap_years=camp.calendar.leap_years, important_ids=set(important),
        semantic_scores=scores, limit=35)
    boosted = frozenset(selector['picked_ids']) if mode == 'live' else frozenset()
    result = []
    topics = tokenize(query, stop_words=camp.stop_words)
    for _, ev in ranked:
        text = _text(ev)
        known = set(ev.get('known_by') or [])
        involved = set(ev.get('participants') or []) | known
        if not text or not (ev.get('pinned') or ev.get('id') in boosted or present & involved
                            or scores.get(ev.get('id'), 0) >= .45
                            or topics.intersection(tokenize(text, stop_words=camp.stop_words))):
            continue
        visibility, scene_knowers = memory_access(ev, present | {pid})
        item = dict(id=ev.get('id'), day=ev.get('game_date') or ev.get('date') or '',
                    known_by=scene_knowers, visibility=visibility,
                    text=smart_clip(text, 400) if compact else episode_excerpt(text, query, 1000))
        if ev.get('witness_notes') and not compact:
            item['witness_notes'] = smart_clip(str(ev['witness_notes']), 450)
        result.append(item)
        if len(result) == limit:
            break
    return result, selector


def _knowledge(state, actors, pid, day):
    """Keep the recipients of the true and reported versions separate."""
    present = set(actors)
    items = []
    for item in ((state.get('knowledge') or {}).get('items') or {}).values():
        if (
            not isinstance(item, dict)
            or item.get('retired')
            or str(item.get('status') or 'active') in ('off', 'archived', 'retired')
            or not _available(item, day)
        ):
            continue
        fact = item.get('source_domain') == 'protagonist_facts'
        listeners = present if fact else present | {pid}
        known = sorted(listeners.intersection(item.get('known_by') or []))
        if not fact and item.get('visibility') == 'restricted' and not known:
            continue
        if not fact and not is_readable(item, present_actors=present, protagonist_id=pid, current_day=day):
            continue
        entry = {'title': item.get('title') or item.get('id')}
        if known or not fact:
            entry.update(text=smart_clip(str(item.get('truth') or _text(item)), 600), known_by=known,
                         visibility='secret' if item.get('secret') else item.get('visibility') or 'unspecified')
        versions = [dict(heard_by=sorted(who), text=smart_clip(str(_text(v)), 450))
                    for v in (item.get('versions') or []) if isinstance(v, dict) and _available(v, day)
                    and (who := present.intersection(v.get('heard_by') or []))]
        if versions:
            entry['versions'] = versions
        if entry.get('text') or versions:
            items.append(entry)
    return items[:18]


def _world(pipeline, state, cards, actors, place, day, topic, history, names):
    camp = pipeline.campaign
    pid = camp.protagonist.id
    chars = state.get('characters') or {}
    _, offstage = find_mentioned_offscene_actors(
        cards=cards, sheets=chars.get('sheets') or {}, baselines=chars.get('baselines') or {},
        present_set=set(actors), protagonist_id=pid, player_action=topic, history=history,
        factions=camp.factions, max_actors=6)
    scene_tags = detect_scene_tags(place, topic, history)
    lore = select_lore(state=state, campaign=camp, cards=cards, present_actors=actors, player_action=topic,
                       history=history, place_key=place, scene_tags=scene_tags,
                       semantic=pipeline.semantic, selector=pipeline.select_lore_ids)
    items = select_keepsakes(state, present_actors=actors, protagonist_id=pid, place_key=place,
                              player_action=topic, history=history, name_map=names)
    ws = state.get('world_state') or {}
    ego = normalize_ego(ws.get('ego'))
    rumors_sel = select_scene_rumors(
        state,
        cards,
        present=actors,
        player_text=topic,
        recent_turns=history,
        context_tags=scene_tags,
        current_day=day,
        place_key=place,
        ego_rumors=ego['rumors'],
        calendar=camp.calendar,
        protagonist_id=pid,
    )
    rumors_lines = render_rumors_for_director(rumors_sel.get('selected') or [], names)
    q_sel = select_scene_quests(
        state,
        cards,
        present=actors,
        place_key=place,
        player_text=topic,
        recent_turns=history,
        protagonist_id=pid,
    )
    quests_director = render_quests_for_director(q_sel.get('selected_gm') or [], names)
    commitments = state.get('commitments') or {}
    actor_set = set(actors)
    actor_pats = _build_actor_patterns(cards, chars.get('sheets') or {}, pid)
    scene_commitments = []
    for it in (commitments.get('items') or {}).values():
        if not isinstance(it, dict) or not _available(it, day) or not _text(it):
            continue
        if str(it.get('status') or 'open').lower() in ('completed', 'played', 'cancelled', 'expired', 'done', 'closed', 'fulfilled', 'resolved'):
            continue
        txt = str(_text(it))
        explicit_who = it.get('promised_to') or it.get('known_by')
        if isinstance(explicit_who, list) and explicit_who:
            cm_npcs = {str(a).strip() for a in explicit_who if str(a).strip() and str(a).strip() != pid}
        else:
            cm_npcs = _mentioned_npcs(txt, actor_pats)
        if not actor_set or not cm_npcs or (cm_npcs & actor_set):
            scene_commitments.append(smart_clip(txt, 500))
    data = dict(
        world=camp.public_world, premise=camp.premise, pacing=render_pacing_block(ws.get('contract'), ws.get('ego')),
        lore=lore.text, keepsakes=items.text, rumors=rumors_lines, quests=quests_director, knowledge=_knowledge(state, actors, pid, day),
        agenda=agenda_lines(commitments.get('schedule'), day, camp.calendar),
        commitments=scene_commitments[:10],
        clocks=render_clocks_lines(state)[:6], reputation=render_reputation_lines(state, camp.protagonist.name),
        mentioned_offstage=offstage, offscreen=render_offscreen_for_scene(state, actors, place),
    )
    return {k: v for k, v in data.items() if v}


def context_for_scene(pipeline, *, state, cards, events, actors, place, day, turns, brief,
                      prompt='', node=None, current_story='', call_id=''):
    """Build bounded, role-specific material after releasing the DB lock."""
    compact = bool(call_id)
    camp = pipeline.campaign
    pid = camp.protagonist.id
    names = actor_names(camp, state, cards)
    actors = list(dict.fromkeys(a for a in actors if a and a != pid))
    recent = []
    pending = None
    hashes = set()
    for t in turns:
        if t['call_id'] == call_id or (t['status'] != 'pending' and day and t['clock'][:10] > day):
            continue
        if t['status'] == 'applied' and t['same_scene']:
            hashes.add(story_keys(t['story'])[0])
        row = {k: t[k] for k in ('seq', 'clock', 'place', 'roster', 'same_scene')}
        row['absent'] = [a for a in actors if a not in t['roster']]
        row['player_action'] = excerpt(t['player_action'], 600 if compact else 3000)
        if t['status'] == 'pending':
            if not compact:
                pending = dict(row, story=excerpt(t['story'], 12000), status='pending')
            continue
        if compact and not t['same_scene']:
            continue
        row['story'] = excerpt(t['story'], 1200 if compact else 9000)
        recent.append(row)
    recent = recent[-(2 if compact else 10):]
    latest = pending or (recent[-1] if recent else {})
    topic = ' '.join(x for x in (prompt, (node or {}).get('title'), (node or {}).get('premise'),
                                 latest.get('player_action') if not compact else '') if x)
    # Keep the place and author request in the first 600 characters for MiniLM.
    passage = current_story or latest.get('story', '')
    query = '\n'.join([excerpt(place.split('->')[-1], 70), excerpt(topic, 240), passage[-180:],
                       excerpt(passage, 1400), excerpt(topic, 1400)])
    pc = (state.get('characters') or {}).get('protagonist_sheet') or {}
    profile = {k: smart_clip(_text(pc[k]), 500) for k in ('appearance', 'outfit', 'wounds') if pc.get(k)}
    if pc.get('abilities') and _text(pc['abilities']):
        profile['abilities'] = smart_clip(_text(pc['abilities']), 900)
    pc_vis = get_actor_visual(state, pid, protagonist_id=pid)
    if pc_vis['gear']:
        profile['gear'] = smart_clip(
            format_gear_summary(pc_vis['gear'], include_hidden=True) or 'без оружия и дополнительного снаряжения',
            320,
        )
    if isinstance(pc.get('wounds'), dict) and pc['wounds'].get('scene_visible') is False:
        profile['wounds_hidden'] = True
    selector_context = dict(place=place, protagonist=camp.protagonist.name,
                            names={a: names.get(a, a) for a in actors}, recent=recent_context(recent),
                            plan=excerpt(topic, 1800), relationships=render_scene_bonds(state, actors)[:6])
    episodes, selector = _episodes(pipeline, state, events, actors, query, day, compact, selector_context)
    latest_clock = next((str(t.get('clock') or '') for t in reversed(turns or []) if t.get('clock')), '') or day
    clk_info = clock_summary(latest_clock, camp.calendar)
    context = dict(
        address_block=address_block((state.get('characters') or {}).get('sheets') or {}, actors, names, pid),
        place=place, current_day=day, protagonist=dict(id=pid, name=camp.protagonist.name, **profile),
        present=_cast(state, cards, actors, names, pid, day, query, compact),
        already_happened_recently=recent,
        episodes=episodes,
        bonds=render_scene_bonds(state, actors)[:(3 if compact else 6)],
        conflicts=render_scene_conflicts(state, present_actors=actors, protagonist_id=pid,
                                         protagonist_name=camp.protagonist.name, name_map=names,
                                         current_day=day, leap_years=camp.calendar.leap_years),
        npc_state=replay_npc_states(brief.get('marks') or [], active_story_hashes=hashes,
                                    manual_overrides=brief.get('manual_npc_state') or {}, present_actors=actors),
    )
    if clk_info.get('time'):
        context['current_time'] = clk_info['time']
    if clk_info.get('time_of_day'):
        context['time_of_day'] = clk_info['time_of_day']
    if pending:
        context['unconfirmed_turn'] = pending
    if not compact:
        history = recent + ([pending] if pending else [])
        context.update(_world(pipeline, state, cards, actors, place, day, topic, history, names))
        context['selector'] = selector
        if turns and turns[-1].get('native'):
            native, _ = rewrite_native_context(turns[-1]['native'], cards=cards,
                                               baselines=(state.get('characters') or {}).get('baselines') or {})
            labels = {label.casefold() for a in actors
                      for label in [names.get(a, a), *((cards.get(a) or {}).get('aliases') or [])] if label}
            context['room_details'] = [
                smart_clip(line, 2400) for line in native.splitlines()
                if line.startswith(('[Current location:', '[Nearby sublocations:', '[Static objects in this location:'))
                or (line.startswith('[') and line[1:].partition(' extra details:')[0].casefold() in labels
                    and ' extra details:' in line)]
    if node:
        context['active_story_node'] = node
    voices = select_inner_voices(state, cards, actors)
    if voices:
        context['inner_voices'] = render_inner_voices_for_director(voices, names)
    context['npc_state'] = {a: v for a, v in context['npc_state'].items() if a in actors}
    return context
