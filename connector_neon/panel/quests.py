"""Panel REST handlers for Living Quests («Доска дела и канон расследований»)."""
from __future__ import annotations

import uuid

from ..memory import active_commit, write_commit
from ..memory.model import utc_now
from ..store import node_text
from ..world.clocks import extract_clocks
from ..world.day_tick import game_day
from ..world.quests import (
    QUEST_KINDS,
    QUEST_KIND_LABELS,
    QUEST_STATUSES,
    advance_quest_via_llm,
    arm_quest_clue,
    build_memory_entry_for_quest,
    build_quest_from_graph,
    compress_quest_facts_via_llm,
    convert_graph_via_llm,
    delete_quest,
    ensure_quests,
    generate_quest_truth_via_llm,
    generate_quest_via_llm,
    get_quest,
    list_quests,
    normalize_quest,
    render_quests_for_director,
    render_quests_for_writer,
    save_quest,
    select_scene_quests,
)


def _str_list(val) -> list[str]:
    if isinstance(val, str):
        return [s.strip() for s in val.replace('\n', ',').split(',') if s.strip()]
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _resolve_day(pipeline, cid, state: dict) -> str:
    try:
        day = game_day(pipeline, cid, state)
    except Exception:
        day = ''
    if not day:
        day = str((state.get('scene') or {}).get('clock') or '')[:10]
    return day or pipeline.campaign.calendar.default_date


def _actors_and_names(pipeline, state: dict, cards: dict) -> tuple[list[dict], dict[str, str]]:
    sheets = (state.get('characters') or {}).get('sheets') or {}
    pid = pipeline.campaign.protagonist.id
    pname = pipeline.campaign.protagonist.name
    all_ids = sorted(set(cards) | set(sheets))
    if pid not in all_ids:
        all_ids.insert(0, pid)
    actors = []
    name_map = {pid: pname}
    for aid in all_ids:
        card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sheet = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        name = pname if aid == pid else str(card.get('name') or sheet.get('name') or aid)
        group = str(card.get('group') or card.get('faction') or sheet.get('faction') or 'other')
        name_map[aid] = name
        actors.append({'id': aid, 'name': name, 'group': group})
    return actors, name_map


def catalog(pipeline) -> dict:
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        cards = pipeline.view.cards(cid) if cid is not None else {}
        cur_day = _resolve_day(pipeline, cid, state)
    quests = list_quests(state)
    actors, _ = _actors_and_names(pipeline, state, cards)
    sg = (state.get('world_state') or {}).get('story_graph') or {}
    clocks = [
        {'id': c['id'], 'title': c['title'], 'status': c['status'], 'filled': c['filled'], 'segments': c['segments']}
        for c in extract_clocks(state).values()
    ]
    nodes = [
        {'id': nid, 'title': str(n.get('title') or nid), 'line_id': str(n.get('line_id') or ''), 'status': str(n.get('status') or '')}
        for nid, n in (sg.get('nodes') or {}).items()
        if isinstance(n, dict)
    ]
    lines = [
        {'id': lid, 'title': str(ln.get('title') or lid), 'status': str(ln.get('status') or '')}
        for lid, ln in (sg.get('lines') or {}).items()
        if isinstance(ln, dict)
    ]
    return {
        'commit_id': cid,
        'current_day': cur_day,
        'quests': quests,
        'kinds': [{'id': k, 'label': QUEST_KIND_LABELS.get(k, k)} for k in QUEST_KINDS],
        'statuses': list(QUEST_STATUSES),
        'actors': actors,
        'clocks': clocks,
        'graph_lines': lines,
        'graph_nodes': nodes,
    }


def _check_expected(pipeline, expected) -> int:
    head = active_commit(pipeline.db)
    if expected is not None and int(expected) != head:
        raise RuntimeError(f'CONFLICT:{head}')
    return head


def _preview(pipeline, body: dict) -> dict:
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        cards = pipeline.view.cards(cid) if cid is not None else {}
    scene = state.get('scene') or {}
    present = _str_list(body.get('present') if 'present' in body else scene.get('present'))
    place_key = str(body.get('place_key') if 'place_key' in body else scene.get('location') or '')
    player_text = str(body.get('player_text') or '')
    armed_node_id = str(body.get('armed_node_id') or '')
    respect_blind = body.get('respect_blind_spoiler', True) is not False
    _, name_map = _actors_and_names(pipeline, state, cards)
    pid = pipeline.campaign.protagonist.id
    res = select_scene_quests(
        state,
        cards,
        present=present,
        place_key=place_key,
        player_text=player_text,
        armed_node_id=armed_node_id,
        protagonist_id=pid,
    )
    writer_text = render_quests_for_writer(
        res['selected'],
        name_map,
        protagonist_name=pipeline.campaign.protagonist.name,
        armed_node_id=armed_node_id,
    )
    director_items = render_quests_for_director(res['selected_gm'], name_map)
    if respect_blind:
        masked = []
        for idx, d_item in enumerate(director_items):
            pub = res['selected'][idx]
            if pub.get('blind_spoiler'):
                masked.append({
                    'id': d_item['id'],
                    'title': d_item['title'],
                    'blind_spoiler': True,
                    'note': '🔒 Скрыто (режим blind_spoiler). Отключите фильтр, если хотите увидеть ГМ-изнанку.',
                    'hidden_clues_count': len(d_item.get('hidden_clues') or []),
                })
            else:
                masked.append(d_item)
        director_items = masked
    return {
        'selected': res['selected'],
        'skipped': res['skipped'],
        'budget': res['budget'],
        'writer_text': writer_text,
        'director_items': director_items,
    }


def handle_quests(pipeline, action: str, body: dict) -> tuple[int, dict]:
    try:
        action = str(action or '').strip().strip('/')
        body = body if isinstance(body, dict) else {}

        if action == 'preview':
            return 200, _preview(pipeline, body)

        if action == 'save':
            expected = body.get('expected_commit')
            raw = body.get('quest') if isinstance(body.get('quest'), dict) else body
            saved = {}
            with pipeline.db_lock:
                head = _check_expected(pipeline, expected)
                state = pipeline.view.state(head)
                cur_day = _resolve_day(pipeline, head, state)

            def mutate(st):
                saved['quest'] = save_quest(st, raw, current_day=cur_day)

            new_cid = write_commit(
                pipeline.db,
                pipeline.tree,
                mutate,
                origin='panel:quests:save',
                expected=int(expected) if expected is not None else None,
                lock=pipeline.db_lock,
            )
            return 200, {'status': 'saved', 'commit_id': new_cid, 'quest': saved['quest']}

        if action == 'delete':
            qid = str(body.get('id') or body.get('quest_id') or '').strip()
            if not qid:
                return 400, {'error': 'Нужен id квеста.'}
            expected = body.get('expected_commit')
            removed = {}

            def mutate(st):
                removed['ok'] = delete_quest(st, qid)

            new_cid = write_commit(
                pipeline.db,
                pipeline.tree,
                mutate,
                origin='panel:quests:delete',
                expected=int(expected) if expected is not None else None,
                lock=pipeline.db_lock,
            )
            if not removed.get('ok'):
                return 404, {'error': 'Квест не найден.'}
            return 200, {'status': 'deleted', 'commit_id': new_cid, 'id': qid}

        if action == 'arm-clue':
            qid = str(body.get('quest_id') or '').strip()
            cid_clue = str(body.get('clue_id') or '').strip()
            armed = bool(body.get('armed', True))
            if not qid or not cid_clue:
                return 400, {'error': 'Нужны quest_id и clue_id.'}
            out = {}

            def mutate(st):
                out['quest'] = arm_quest_clue(st, qid, cid_clue, armed=armed)

            new_cid = write_commit(
                pipeline.db,
                pipeline.tree,
                mutate,
                origin='panel:quests:arm_clue',
                expected=int(body['expected_commit']) if body.get('expected_commit') is not None else None,
                lock=pipeline.db_lock,
            )
            return 200, {'status': 'ok', 'commit_id': new_cid, 'quest': out['quest']}

        if action == 'generate':
            with pipeline.db_lock:
                head = active_commit(pipeline.db)
                state = pipeline.view.state(head)
                cards = pipeline.view.cards(head)
                cur_day = _resolve_day(pipeline, head, state)
            draft = generate_quest_via_llm(
                pipeline,
                state,
                cards,
                idea=str(body.get('idea') or ''),
                kind=str(body.get('kind') or 'investigation'),
                party_actors=_str_list(body.get('party_actors')),
                places=_str_list(body.get('places')),
                blind_spoiler=bool(body.get('blind_spoiler', False)),
                current_day=cur_day,
            )
            if body.get('save_immediately'):
                saved = {}

                def mutate(st):
                    saved['quest'] = save_quest(st, draft, current_day=cur_day)

                new_cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:quests:generate', lock=pipeline.db_lock)
                return 200, {'status': 'saved', 'commit_id': new_cid, 'quest': saved['quest']}
            return 200, {'status': 'draft', 'quest': draft}

        if action == 'generate-truth':
            qid = str(body.get('quest_id') or body.get('id') or '').strip()
            if not qid:
                return 400, {'error': 'Нужен quest_id.'}
            with pipeline.db_lock:
                head = active_commit(pipeline.db)
                state = pipeline.view.state(head)
                cards = pipeline.view.cards(head)
                cur_day = _resolve_day(pipeline, head, state)
                quest = get_quest(state, qid)
            if not quest:
                return 404, {'error': 'Квест не найден.'}
            truth_data = generate_quest_truth_via_llm(pipeline, state, cards, quest, current_day=cur_day)
            set_blind = body.get('blind_spoiler', True) is not False
            saved = {}

            def mutate(st):
                cur_q = get_quest(st, qid) or quest
                cur_q['gm_truth'] = truth_data['gm_truth'] or cur_q['gm_truth']
                cur_q['gm_next_move'] = truth_data['gm_next_move'] or cur_q['gm_next_move']
                cur_q['hidden_clues'] = list(cur_q['hidden_clues']) + list(truth_data['hidden_clues'])
                cur_q['blind_spoiler'] = bool(set_blind)
                saved['quest'] = save_quest(st, cur_q, current_day=cur_day)

            new_cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:quests:generate_truth', lock=pipeline.db_lock)
            return 200, {
                'status': 'saved',
                'commit_id': new_cid,
                'quest': saved['quest'],
                'added_clues_count': len(truth_data['hidden_clues']),
            }

        if action == 'advance':
            qid = str(body.get('quest_id') or body.get('id') or '').strip()
            if not qid:
                return 400, {'error': 'Нужен quest_id.'}
            with pipeline.db_lock:
                head = active_commit(pipeline.db)
                state = pipeline.view.state(head)
                cards = pipeline.view.cards(head)
                cur_day = _resolve_day(pipeline, head, state)
                quest = get_quest(state, qid)
            if not quest:
                return 404, {'error': 'Квест не найден.'}
            if body.get('apply') and isinstance(body.get('proposal'), dict):
                prop = body['proposal']
                apply_letter = body.get('apply_letter', True) is not False
                saved: dict = {}

                def mutate(st):
                    cur_q = get_quest(st, qid)
                    if not cur_q:
                        raise KeyError(qid)
                    if str(prop.get('world_pressure') or '').strip():
                        cur_q['world_pressure'] = str(prop['world_pressure']).strip()
                    if str(prop.get('gm_next_move') or '').strip():
                        cur_q['gm_next_move'] = str(prop['gm_next_move']).strip()
                    findings = [
                        {
                            'text': str(f['text']).strip(),
                            'known_by': list(f.get('known_by') or []),
                            'date': str(f.get('date') or cur_day).strip()[:10],
                            'source': 'world_advance',
                        }
                        for f in (prop.get('ally_findings') or [])
                        if isinstance(f, dict) and str(f.get('text') or '').strip()
                    ]
                    if findings:
                        cur_q['known_facts'] = list(cur_q['known_facts']) + findings
                    close_map = {
                        str(c.get('lead_id') or '').strip(): str(c.get('status') or 'closed').strip().lower()
                        for c in (prop.get('close_leads') or [])
                        if isinstance(c, dict) and str(c.get('lead_id') or '').strip()
                        and str(c.get('status') or 'closed').strip().lower() in ('closed', 'dead_end')
                    }
                    if close_map:
                        cur_q['leads'] = [
                            {**ld, 'status': close_map[ld['id']]} if ld.get('id') in close_map else ld
                            for ld in (cur_q.get('leads') or [])
                        ]
                    cur_q['leads'] = list(cur_q['leads']) + [
                        {**ld, 'date': cur_day} for ld in (prop.get('add_leads') or []) if isinstance(ld, dict)
                    ]
                    cur_q['hidden_clues'] = list(cur_q['hidden_clues']) + [
                        hc for hc in (prop.get('add_hidden_clues') or []) if isinstance(hc, dict)
                    ]
                    saved['quest'] = save_quest(st, cur_q, current_day=cur_day)

                    raw_lt = prop.get('letter') if apply_letter else None
                    if isinstance(raw_lt, dict) and str(raw_lt.get('gist') or raw_lt.get('text') or '').strip():
                        lid = f'lt_{uuid.uuid4().hex[:8]}'
                        gist = str(raw_lt.get('gist') or raw_lt.get('text') or '').strip()
                        sender = str(raw_lt.get('sender') or raw_lt.get('from') or 'Союзник').strip()
                        delivery = str(raw_lt.get('delivery') or 'waiting').strip().lower()
                        if delivery not in ('waiting', 'road'):
                            delivery = 'waiting'
                        protag_name = pipeline.campaign.protagonist.name
                        st.setdefault('letters', {})[lid] = {
                            'id': lid,
                            'direction': 'in',
                            'sender': sender,
                            'from': sender,
                            'to': protag_name,
                            'to_name': protag_name,
                            'gist': gist,
                            'text': gist,
                            'date': cur_day,
                            'status': 'unread',
                            'delivery': delivery,
                            'quest_id': qid,
                            'source': 'quest_advance',
                            'updated_at': utc_now(),
                        }
                        saved['letter_id'] = lid

                new_cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:quests:advance', lock=pipeline.db_lock)
                resp_payload = {'status': 'saved', 'commit_id': new_cid, 'quest': saved['quest']}
                if saved.get('letter_id'):
                    resp_payload['letter_id'] = saved['letter_id']
                return 200, resp_payload
            proposal = advance_quest_via_llm(
                pipeline,
                state,
                cards,
                quest,
                current_day=cur_day,
                note=str(body.get('note') or ''),
                include_allies=body.get('include_allies', True) is not False,
                allow_letter=body.get('allow_letter', True) is not False,
            )
            return 200, {'status': 'draft', 'proposal': proposal, 'blind_spoiler': quest['blind_spoiler']}

        if action == 'compress-facts':
            qid = str(body.get('quest_id') or body.get('id') or '').strip()
            if not qid:
                return 400, {'error': 'Нужен quest_id.'}
            with pipeline.db_lock:
                head = active_commit(pipeline.db)
                state = pipeline.view.state(head)
                cards = pipeline.view.cards(head)
                cur_day = _resolve_day(pipeline, head, state)
                quest = get_quest(state, qid)
            if not quest:
                return 404, {'error': 'Квест не найден.'}
            if body.get('apply') and isinstance(body.get('after_facts'), list):
                saved = {}

                def mutate(st):
                    cur_q = get_quest(st, qid)
                    if not cur_q:
                        raise KeyError(qid)
                    cur_q['known_facts'] = body['after_facts']
                    saved['quest'] = save_quest(st, cur_q, current_day=cur_day)

                new_cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:quests:compress', lock=pipeline.db_lock)
                return 200, {'status': 'saved', 'commit_id': new_cid, 'quest': saved['quest']}
            draft = compress_quest_facts_via_llm(pipeline, state, cards, quest, current_day=cur_day)
            return 200, {'status': 'draft', **draft}

        if action == 'from-graph':
            line_id = str(body.get('line_id') or '').strip()
            node_id = str(body.get('node_id') or '').strip()
            use_llm = bool(body.get('use_llm', False))
            pause_source = bool(body.get('pause_source', False))
            blind_spoiler = bool(body.get('blind_spoiler', False))
            with pipeline.db_lock:
                head = active_commit(pipeline.db)
                state = pipeline.view.state(head)
                cards = pipeline.view.cards(head)
                cur_day = _resolve_day(pipeline, head, state)
            if use_llm:
                draft = convert_graph_via_llm(
                    pipeline, state, cards, line_id=line_id, node_id=node_id,
                    current_day=cur_day, blind_spoiler=blind_spoiler,
                )
            else:
                draft = build_quest_from_graph(
                    state, line_id=line_id, node_id=node_id,
                    current_day=cur_day, protagonist_id=pipeline.campaign.protagonist.id,
                )
                draft['blind_spoiler'] = blind_spoiler
            saved = {}

            def mutate(st):
                saved['quest'] = save_quest(st, draft, current_day=cur_day)
                if pause_source:
                    sg = (st.get('world_state') or {}).get('story_graph') or {}
                    if node_id and node_id in (sg.get('nodes') or {}):
                        sg['nodes'][node_id]['status'] = 'paused'
                    elif line_id and line_id in (sg.get('lines') or {}):
                        sg['lines'][line_id]['status'] = 'paused'

            new_cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:quests:from_graph', lock=pipeline.db_lock)
            return 200, {'status': 'saved', 'commit_id': new_cid, 'quest': saved['quest']}

        if action == 'close':
            qid = str(body.get('quest_id') or body.get('id') or '').strip()
            new_status = str(body.get('status') or 'completed').strip().lower()
            if new_status not in ('completed', 'failed', 'abandoned'):
                return 400, {'error': 'Статус закрытия должен быть completed, failed или abandoned.'}
            resolution = str(body.get('resolution') or '').strip()
            save_to_memory = bool(body.get('save_to_memory', False))
            if not qid:
                return 400, {'error': 'Нужен quest_id.'}
            with pipeline.db_lock:
                head = active_commit(pipeline.db)
                state = pipeline.view.state(head)
                cur_day = _resolve_day(pipeline, head, state)
                quest = get_quest(state, qid)
            if not quest:
                return 404, {'error': 'Квест не найден.'}
            out: dict = {}

            def mutate(st):
                cur_q = get_quest(st, qid)
                if not cur_q:
                    raise KeyError(qid)
                cur_q['status'] = new_status
                cur_q['pinned'] = False
                cur_q['completed_at'] = cur_day
                cur_q['resolution'] = resolution
                cur_q['updated_at'] = utc_now()
                cur_q['updated_day'] = cur_day
                ensure_quests(st)['items'][qid] = normalize_quest(qid, cur_q, current_day=cur_day)
                out['quest'] = ensure_quests(st)['items'][qid]

            def after_commit(new_cid: int):
                if save_to_memory and not out['quest'].get('archived_memory_id'):
                    entry = build_memory_entry_for_quest(
                        out['quest'],
                        current_day=cur_day,
                        protagonist_id=pipeline.campaign.protagonist.id,
                    )
                    cur = pipeline.db.execute(
                        'INSERT INTO memory_events(commit_id, payload_node) VALUES(?, ?)',
                        (new_cid, node_text(pipeline.tree.put(entry))),
                    )
                    out['memory_event_id'] = cur.lastrowid

            new_cid = write_commit(
                pipeline.db,
                pipeline.tree,
                mutate,
                origin='panel:quests:close',
                after=after_commit,
                lock=pipeline.db_lock,
            )
            if out.get('memory_event_id'):
                mid = str(out['memory_event_id'])

                def mark_mem(st):
                    cur_q = get_quest(st, qid)
                    if cur_q:
                        cur_q['archived_memory_id'] = mid
                        ensure_quests(st)['items'][qid] = cur_q
                        out['quest'] = cur_q

                new_cid = write_commit(pipeline.db, pipeline.tree, mark_mem, origin='panel:quests:link_memory', lock=pipeline.db_lock)
            return 200, {'status': 'closed', 'commit_id': new_cid, 'quest': out['quest'], 'memory_event_id': out.get('memory_event_id')}

        return 404, {'error': f'Неизвестное действие квестов: {action}'}
    except KeyError as exc:
        return 404, {'error': str(exc)}
    except RuntimeError as exc:
        msg = str(exc)
        if msg.startswith('CONFLICT:'):
            return 409, {'error': 'Память изменилась в другом окне. Обнови страницу.', 'active_commit': int(msg.split(':', 1)[1])}
        return 400, {'error': msg}
    except ValueError as exc:
        return 400, {'error': str(exc)}
