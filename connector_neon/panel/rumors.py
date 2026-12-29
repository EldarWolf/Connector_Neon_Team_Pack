"""Panel operations for the structured Rumors system (catalog, CRUD, sandbox preview, reputation bridge)."""
from ..memory import active_commit, write_commit
from ..world.day_tick import game_day
from ..world.living_world import list_reputation_circles
from ..world.pacing import normalize_ego
from ..world.rumors import (
    ALL_CIRCLES,
    EXTERNAL_CIRCLES,
    INWARD_ONLY_CIRCLES,
    ISOLATED_CIRCLES,
    MONASTERY_CIRCLES,
    actor_circles,
    delete_rumor,
    list_rumors,
    promote_rumor_to_reputation,
    render_rumors_for_director,
    render_rumors_for_writer,
    save_rumor,
    select_scene_rumors,
)


def _str_list(val) -> list[str]:
    if isinstance(val, str):
        return [s.strip() for s in val.replace('\n', ',').split(',') if s.strip()]
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _circles_metadata() -> tuple[list[dict], dict[str, dict]]:
    monastery = set(MONASTERY_CIRCLES)
    inward = set(INWARD_ONLY_CIRCLES)
    isolated = set(ISOLATED_CIRCLES)
    external = set(EXTERNAL_CIRCLES)
    closed = inward | isolated

    if isinstance(ALL_CIRCLES, dict):
        pairs = list(ALL_CIRCLES.items())
    else:
        pairs = [
            (item[0], item[1]) if isinstance(item, (tuple, list)) and len(item) >= 2 else (str(item), str(item))
            for item in ALL_CIRCLES
        ]

    meta_list = []
    meta_map = {}
    for cid, label in pairs:
        cid_s = str(cid)
        entry = {
            'id': cid_s,
            'label': str(label),
            'closed': cid_s in closed,
            'inward_only': cid_s in inward,
            'isolated': cid_s in isolated,
            'monastery': cid_s in monastery,
            'external': cid_s in external,
        }
        meta_list.append(entry)
        meta_map[cid_s] = entry
    return meta_list, meta_map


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


def _resolve_day(pipeline, cid, state: dict) -> str:
    try:
        day = game_day(pipeline, cid, state)
    except Exception:
        day = ''
    if not day:
        day = str((state.get('scene') or {}).get('clock') or '')[:10]
    return day or pipeline.campaign.calendar.default_date


def catalog(pipeline) -> dict:
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        cards = pipeline.view.cards(cid) if cid is not None else {}
        cur_day = _resolve_day(pipeline, cid, state)
    cal = pipeline.campaign.calendar
    rumors = list_rumors(state, current_day=cur_day, calendar=cal)
    circles_list, circles_map = _circles_metadata()
    actors, _ = _actors_and_names(pipeline, state, cards)
    ego = normalize_ego((state.get('world_state') or {}).get('ego'))
    return {
        'commit_id': cid,
        'current_day': cur_day,
        'rumors': rumors,
        'items': {r['id']: r for r in rumors},
        'circles': circles_list,
        'circles_map': circles_map,
        'reputation_circles': list_reputation_circles(state),
        'actors': actors,
        'ego_rumors': int(ego.get('rumors', 5)),
    }


def _preview(pipeline, body: dict) -> dict:
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        cards = pipeline.view.cards(cid) if cid is not None else {}
        cur_day = _resolve_day(pipeline, cid, state)

    scene = state.get('scene') or {}
    if 'present' in body or 'present_actors' in body:
        present = _str_list(body.get('present') if 'present' in body else body.get('present_actors'))
    else:
        present = _str_list(scene.get('present'))

    if 'context_tags' in body:
        tags = [t.lower() for t in _str_list(body.get('context_tags'))]
    else:
        tags = [t.lower() for t in _str_list(scene.get('context_tags'))]

    player_text = str(body.get('player_text') if 'player_text' in body else body.get('player_action') or '')
    recent_turns = body.get('recent_turns') or []
    if not isinstance(recent_turns, list):
        raise ValueError('recent_turns должен быть списком.')
    place_key = str(body.get('place_key') if 'place_key' in body else scene.get('location') or '')
    day = str(body.get('current_day') or '').strip() or cur_day

    ego_default = int(normalize_ego((state.get('world_state') or {}).get('ego')).get('rumors', 5))
    raw_ego = body.get('ego_rumors')
    ego_rumors = int(raw_ego) if raw_ego not in (None, '') else ego_default
    ego_rumors = max(1, min(10, ego_rumors))

    recent_ids = _str_list(body.get('recently_surfaced_ids'))
    raw_limit = body.get('limit_override')
    limit_override = int(raw_limit) if raw_limit not in (None, '') else None

    _, name_map = _actors_and_names(pipeline, state, cards)
    pid = pipeline.campaign.protagonist.id
    present_npcs = [a for a in present if a != pid]
    res = select_scene_rumors(
        state,
        cards,
        present=present_npcs,
        player_text=player_text,
        recent_turns=recent_turns,
        context_tags=tags,
        current_day=day,
        place_key=place_key,
        ego_rumors=ego_rumors,
        recently_surfaced_ids=recent_ids,
        calendar=pipeline.campaign.calendar,
        limit_override=limit_override,
        protagonist_id=pid,
    )
    selected = res.get('selected') or []
    writer_block = render_rumors_for_writer(selected, name_map=name_map)
    director_lines = render_rumors_for_director(selected, name_map=name_map)
    return {
        'commit_id': cid,
        'selected': selected,
        'skipped': res.get('skipped') or [],
        'budget': res.get('budget', 0),
        'blocked_reason': res.get('blocked_reason') or '',
        'writer_block': writer_block,
        'director_lines': director_lines,
        'present_circles': sorted(actor_circles(cards, present_npcs, sheets=(state.get('characters') or {}).get('sheets'))),
        'current_day': day,
        'ego_rumors': ego_rumors,
    }


def _check_expected(body: dict):
    expected = body.get('expected_commit')
    if expected is not None and type(expected) is not int:
        raise ValueError('Некорректный номер точки памяти (expected_commit).')
    return expected


def handle_rumors(pipeline, op: str, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return 400, {'error': 'Нужен JSON-объект.'}
    try:
        if op == 'preview':
            return 200, _preview(pipeline, body)
        if op not in ('save', 'delete', 'promote', 'promote-reputation'):
            return 404, {'error': 'Неизвестная операция со слухами.'}

        expected = _check_expected(body)
        result: dict = {}

        if op == 'save':
            raw_item = body.get('item') if isinstance(body.get('item'), dict) else body
            item_in = {k: v for k, v in raw_item.items() if k != 'expected_commit'}
            rid = str(item_in.get('id') or '').strip()
            has_text = bool(str(item_in.get('text') or '').strip())
            has_title = bool(str(item_in.get('title') or '').strip())
            has_status = bool(str(item_in.get('status') or '').strip())
            if not rid and not has_text and not has_title:
                return 400, {'error': 'Нужен текст слуха.'}
            if rid and not has_text and not has_title and not has_status and len(item_in) <= 1:
                return 400, {'error': 'Нужны данные для обновления слуха.'}

            def mutate(state: dict):
                cur_day = _resolve_day(pipeline, head, state)
                existing = ((state.get('rumors') or {}).get('items') or {}).get(rid) if rid else None
                merged = {**existing, **item_in} if isinstance(existing, dict) else dict(item_in)
                if not str(merged.get('text') or '').strip() and str(merged.get('title') or '').strip():
                    merged['text'] = str(merged['title']).strip()
                if not str(merged.get('text') or '').strip():
                    raise ValueError('Нужен текст слуха.')
                origin = str(merged.get('origin') or (existing.get('origin') if isinstance(existing, dict) else '') or 'manual')
                saved = save_rumor(state, merged, current_day=cur_day, origin=origin, calendar=pipeline.campaign.calendar)
                result['id'] = saved['id']
                result['rumor'] = saved

        elif op == 'delete':
            rid = str(body.get('id') or body.get('rumor_id') or '').strip()
            if not rid:
                return 400, {'error': 'Укажи ID слуха.'}

            def mutate(state: dict):
                if not delete_rumor(state, rid):
                    raise KeyError(rid)
                result['id'] = rid

        else:  # promote / promote-reputation
            rid = str(body.get('rumor_id') or body.get('id') or '').strip()
            circle_id = str(body.get('circle_id') or '').strip()
            note_text = str(body.get('note_text') if 'note_text' in body else body.get('text') or '').strip()
            if not rid or not circle_id:
                return 400, {'error': 'Нужны rumor_id и circle_id.'}

            def mutate(state: dict):
                cur_day = _resolve_day(pipeline, head, state)
                updated = promote_rumor_to_reputation(state, rid, circle_id, note_text=note_text, current_day=cur_day)
                result['circle'] = updated
                result['rumor_id'] = rid
                result['circle_id'] = circle_id

        with pipeline.db_lock:
            head = active_commit(pipeline.db)
            if expected is not None and expected != head:
                return 409, {'error': 'Память изменилась. Обнови вкладку слухов и повтори.'}
            cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:rumors:' + op, expected=head)
        return 200, {'status': 'deleted' if op == 'delete' else 'saved', 'commit_id': cid, **result}
    except KeyError:
        return 404, {'error': 'Слух не найден в текущей точке памяти.'}
    except (ValueError, TypeError) as exc:
        return 400, {'error': str(exc)}
    except RuntimeError as exc:
        if str(exc).startswith('Head commit mismatch'):
            return 409, {'error': 'Память изменилась. Обнови вкладку слухов.'}
        raise


def offscreen_to_rumor(pipeline, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return 400, {'error': 'Нужен JSON-объект.'}
    vtrace = str(body.get('visible_trace') or '').strip()
    raw_text = str(body.get('text') or '').strip()
    text = vtrace or raw_text
    title = str(body.get('title') or '').strip()
    if not text:
        return 400, {'error': 'Нет текста для слуха.'}

    about = _str_list(body.get('actors') or body.get('about'))
    explicit_circles = _str_list(body.get('circles'))
    gm_note = str(body.get('note') or '').strip()
    if not gm_note and vtrace and raw_text and raw_text != vtrace:
        gm_note = raw_text

    result: dict = {}
    with pipeline.db_lock:
        head = active_commit(pipeline.db)
        cards = pipeline.view.cards(head) if head is not None else {}
        cur_state = pipeline.view.state(head) if head is not None else {}
        cur_sheets = (cur_state.get('characters') or {}).get('sheets')
        circles = explicit_circles or (sorted(actor_circles(cards, about, sheets=cur_sheets)) if about else [])

        def mutate(state: dict):
            cur_day = _resolve_day(pipeline, head, state)
            payload = {
                'title': title,
                'text': text,
                'about': about,
                'circles': circles,
                'note': gm_note,
                'truth': str(body.get('truth') or 'partial'),
                'spread': str(body.get('spread') or 'normal'),
                'fade_days': body.get('fade_days') or 10,
                'origin': 'offscreen',
            }
            saved = save_rumor(state, payload, current_day=cur_day, origin='offscreen', calendar=pipeline.campaign.calendar)
            result['id'] = saved['id']
            result['rumor'] = saved

        cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:offscreen_to_rumor', expected=head)
    return 200, {'status': 'saved', 'commit_id': cid, **result}
