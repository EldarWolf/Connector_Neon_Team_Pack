"""LLM Scene Director & Background Corrector runner for Connector Neon."""
import json
import threading
import time
import uuid

from ..memory.model import utc_now
from ..observe.cache import collect_run_usage
from ..observe.ledger import story_keys
from ..store import transaction
from ..story.session import active_for_cast, bound_to, compatible_brief, open_session, session_version
from .beats import beat_fields, duplicate_step, ensure_current, plan_rows
from .corrector import apply_corrector_mark, run_scene_corrector_llm
from .scene_context import KNOWLEDGE_RULES, context_for_scene, fit_director_context, scene_turns

_AUTO_DIRECTOR_LOCK = threading.Lock()
_AUTO_DIRECTOR_IN_FLIGHT: dict[str, float] = {}
_AUTO_DIRECTOR_TTL = 180.0


def is_auto_director_running(place_key: str) -> bool:
    """Return True if a background Auto-Director run is currently in flight for `place_key`."""
    now = time.monotonic()
    with _AUTO_DIRECTOR_LOCK:
        stale = [k for k, ts in _AUTO_DIRECTOR_IN_FLIGHT.items() if now - ts >= _AUTO_DIRECTOR_TTL]
        for k in stale:
            _AUTO_DIRECTOR_IN_FLIGHT.pop(k, None)
        return place_key in _AUTO_DIRECTOR_IN_FLIGHT


def pick_active_story_node(state: dict, present_actors: list[str] | None = None) -> dict | None:
    """Return the active story graph node relevant to the current scene's participants (if any)."""
    return active_for_cast(state or {}, present_actors)


def _node_brief_payload(node: dict | None) -> dict | None:
    if not isinstance(node, dict):
        return None
    return {
        'id': str(node.get('id') or ''),
        'title': str(node.get('title') or ''),
        'kind': str(node.get('kind') or ''),
        'rank': str(node.get('rank') or ''),
        'premise': str(node.get('premise') or '')[:1200],
        'boundaries': str(node.get('boundaries') or '')[:600],
        'progress': str(node.get('progress') or '')[:600],
        'participants': [str(p) for p in (node.get('participants') or []) if p],
        'beats': [
            {k: b[k] for k in ('id', 'text', 'status', 'completion', 'focus') if k in b}
            for b in (node.get('beats') or [])
            if isinstance(b, dict) and str(b.get('text') or '').strip()
        ],
    }


def _parse_json(text: str) -> dict:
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


def _director_body(payload):
    payload = dict(payload)
    addresses = payload.pop('address_block', '')
    auto_mode = bool(payload.get('auto_mode', False))
    auto_rule = (
        '9. РЕЖИМ ФОНОВОГО АВТО-РЕЖИССЁРА: явной заявки автора нет. Собери 3–4 лёгких, живых, не-рельсовых бита, '
        'которые органично продолжают already_happened_recently и текущую обстановку без искусственных катастроф, '
        'нападений или ломки планов героя. Считай и уважай эмоциональный тон и запрос игрока из '
        'already_happened_recently / unconfirmed_turn, а также фактическое time_of_day: не гони героев спать '
        'вечером и не превращай флирт, нежность или отдых в нотацию и опеку. '
        'Обязательно задействуй реальные различия характеров и интересов присутствующих.\n'
        if auto_mode else ''
    )
    return {
        'messages': [
            {
                'role': 'system',
                'content': addresses + (
                    'Ты режиссёр живой сцены интерактивной RPG. По месту, участникам, активному сюжетному узлу (если задан), уже сыгранным ходам и заявке автора собери строго JSON:\n'
                    '{"theme": str, "rationale": str, '
                    '"beats": [{"text": str, "completion": str, "focus": [str]}], '
                    '"participants": [{"actor_id": str, "entry_prep": str, "arrives_later": bool}]}.\n'
                    'ПРАВИЛА:\n'
                    '1. Пиши СТРОГО на чистом русском языке (без английских слов).\n'
                    '2. Если в запросе передан active_story_node — это ГЛАВНАЯ сюжетная ось сцены! Построй theme, последовательность битов (раскрой замысел premise, границы boundaries и опорные биты узла в живые шаги без жёстких рельс) и подготовку участников именно вокруг этого узла, естественно вплетая его в обстановку из already_happened_recently. ЗАПРЕЩЕНО игнорировать active_story_node и уводить сцену в постороннюю прогулку.\n'
                    '3. Опирайся на характеры и отношения участников из present и уже случившееся в already_happened_recently — не противоречь роли протагониста и не начинай заново то, что уже идёт.\n'
                    '4. Каждый бит — это 1–2 предложения направления/события (что меняется в динамике сцены), а НЕ дословный сценарий с заготовленными репликами.\n'
                    '5. НЕ делай сцену пресной или услужливой по отношению к протагонисту. Построй живую драматургию на реальных различиях характеров, целей, лояльностей, conflicts и bonds из present и episodes: '
                    'если в сцене есть реальное напряжение в conflicts, целях, лояльностях или episodes — раскрой его (для 2+ NPC: живая динамика NPC↔NPC, а не хор вокруг героя; если в сцене 1 NPC — личное напряжение, невысказанный интерес или столкновение ожиданий между ним и героем). '
                    'Если же сцена тёплая, домашняя, интимная или игривая и реального конфликта нет (особенно когда игрок в already_happened_recently или unconfirmed_turn явно задаёт тепло, флирт или отдых) — НЕ выдумывай искусственных ссор, нотаций («пора спать», «ты что-то скрываешь») или ложных бытовых проблем («не ужинал») вопреки фактам: строй живое тепло, поддразнивание, соучастие, личную химию или смену темпа.\n'
                    '6. unconfirmed_turn — последний ответ AIR, который ещё может измениться. Учитывай как предварительное '
                    'продолжение, не повторяй его начало, не объявляй его фактом и не засчитывай исполнение битов. '
                    'У already_happened_recently учитывай время, место и состав. Нельзя заново разыгрывать уже произошедшее.\n'
                    '7. previous_plan — предыдущий план. Закрытые и закреплённые шаги сохраняются отдельно. '
                    'Верни только новые шаги. Для каждого обязательны непустой completion и focus из ID присутствующих. '
                    'completion — наблюдаемый в тексте результат, который можно подтвердить цитатой. Укажи, что именно '
                    'должно измениться. Начало разговора о задаче не равно её выполнению. Не навязывай решение герою.\n'
                    '8. director_notes — авторские указания. possible_development — возможности, не случившиеся факты. '
                    'Учитывай, кто слышал каждую версию сведений. absent — отсутствовали, не слышали. '
                    'mentioned_offstage — только справка об отсутствующих. Не вводи их в комнату без основания.\n'
                    + auto_rule
                    + KNOWLEDGE_RULES
                ),
            },
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'temperature': 0.35,
    }


def run_scene_director(
    pipeline,
    *,
    place_key: str,
    present_actors: list[str],
    author_request: str = '',
    desired_beats: int = 4,
    narrator_note: str = '',
    prepare_for: dict | None = None,
    auto_mode: bool = False,
) -> dict:
    """Ask the Scene Director LLM to compose theme, beats (with completion criteria), and participant preps."""
    from ..connector.transport import extract_assistant_content
    from ..memory import active_commit
    from ..world.day_tick import game_day

    started = time.monotonic()
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        row = open_session(pipeline.db)
        version = session_version(row)
        state = pipeline.view.state(cid)
        cards = pipeline.view.cards(cid)
        events = pipeline.view.events(cid)
        turns = scene_turns(pipeline, cid, state, scene_id=version[0], place=place_key, limit=11)
        day = game_day(pipeline, cid, state)
        brief = json.loads(row[3] or '{}') if row and row[1] in ('', place_key) else {}

    active_node = prepare_for or pick_active_story_node(state, present_actors)
    active_node_payload = _node_brief_payload(active_node)
    brief = compatible_brief(brief, active_node)
    with collect_run_usage() as calls:
        payload = context_for_scene(
            pipeline, state=state, cards=cards, events=events, actors=present_actors,
            place=place_key, day=day, turns=turns, brief=brief, node=active_node_payload,
            prompt='\n'.join(filter(None, (author_request, narrator_note, brief.get('theme')))))
        selector = payload.pop('selector')
        previous = brief.get('beats') or []
        payload.update(author_request=author_request[:4000], narrator_note=narrator_note[:2400],
                       desired_beats=max(2, min(10, int(desired_beats or 4))),
                       previous_plan=plan_rows(previous), previous_theme=brief.get('theme', ''),
                       auto_mode=bool(auto_mode))
        trimmed = fit_director_context(payload, pipeline.presets.load().get('max_context_chars'))
        route = pipeline.presets.route_for('director')
        body = _director_body(payload)
        resp = pipeline.dispatch_llm(
            'director',
            body,
            purpose='Фоновый авто-режиссёр сцены' if auto_mode else 'Режиссёр сцены (план и биты)',
        )
    parsed = _parse_json(extract_assistant_content(resp))
    elapsed = round(time.monotonic() - started, 2)

    raw_beats = parsed.get('beats') if isinstance(parsed.get('beats'), list) else []
    preserved = [b for b in previous if b.get('pinned') or b.get('status') in ('done', 'skipped')]
    beats = []
    skipped = []
    for idx, raw in enumerate(raw_beats, start=1):
        if len(beats) == payload['desired_beats']:
            break
        # A single actor ID is unambiguous in a new plan. Corrector patches
        # still have to match the strict schema before touching existing steps.
        if isinstance(raw, dict) and isinstance(raw.get('focus'), str):
            raw = dict(raw, focus=[raw['focus'].strip()])
        fields = beat_fields(raw, present_actors)
        if not fields:
            skipped.append({'index': idx, 'reason': 'неполные или некорректные поля'})
            continue
        if duplicate_step(fields['text'], preserved + beats):
            skipped.append({'index': idx, 'reason': 'повтор'})
            continue
        beats.append(dict(fields, id=f'dir_{idx}_{uuid.uuid4().hex[:6]}', pinned=False, status='next'))
    if not beats:
        raise ValueError('Режиссёр не вернул подходящих новых битов с критерием завершения. Предыдущий план не изменён.')
    ensure_current(beats)

    now = utc_now()
    # Do not advertise missing prices (e.g. local CLI, failed selector) as zero.
    priced = bool(calls) and all(c['usd'] is not None for c in calls)
    main = next((c for c in calls if c['role'] == 'director'), {})
    meta = {
        'model': route.model or route.name, 'elapsed_seconds': elapsed,
        'llm_calls': len(calls), 'total_usd': sum(c['usd'] for c in calls) if priced else None,
        'prompt_tokens': main.get('prompt_tokens'), 'cached_tokens': main.get('cached_tokens'),
        'accepted_beats': len(beats), 'skipped_beats': skipped,
        'through_seq': turns[-1]['seq'] if turns else 0,
        'episode_ids': [e['id'] for e in payload['episodes']],
        'selector': selector,
        'trimmed': trimmed,
        'input_chars': sum(len(m['content']) for m in body['messages']),
        'recent_seqs': [t['seq'] for t in payload['already_happened_recently']],
        'pending_seq': (payload.get('unconfirmed_turn') or {}).get('seq'),
        'rationale': str(parsed.get('rationale') or ''),
        'auto_mode': bool(auto_mode),
        'active_node_id': active_node_payload['id'] if active_node_payload else '', 'updated_at': now,
    }
    with transaction(pipeline.db, lock=pipeline.db_lock):
        row = open_session(pipeline.db)
        if active_commit(pipeline.db) != cid or version != session_version(row):
            raise RuntimeError('Сцена или память изменилась во время работы Режиссёра.')
        # Manual AIR edits can change the evidence without changing the memory head.
        if turns != scene_turns(pipeline, cid, state, scene_id=version[0], place=place_key, limit=11):
            raise RuntimeError('История AIR изменилась во время работы Режиссёра. Обнови сцену.')
        if prepare_for is not None:
            theme = str(parsed.get('theme') or '').strip()
            return dict(theme=theme, summary=theme or prepare_for['title'], beats=beats, director_meta=meta,
                        participants_prep=parsed['participants'] if isinstance(parsed.get('participants'), list) else [])
        if row and row[1] and row[1] != place_key:
            pipeline.db.execute("UPDATE scene_sessions SET status='closed', closed_at=?, close_reason='location_change' "
                                "WHERE id=?", (now, row[0]))
            row = None
        if row is None:
            sid = f'scene_{uuid.uuid4().hex[:10]}'
            brief = {'marks': []}
            rev = 0
        else:
            sid, rev = version

        brief['theme'] = str(parsed.get('theme') or brief.get('theme') or '').strip()
        brief['summary'] = brief['theme'] or brief.get('summary') or f'Сцена: {place_key}'
        if author_request:
            brief['author_request'] = author_request
        if narrator_note:
            brief['narrator_note'] = narrator_note
        brief['desired_beats'] = payload['desired_beats']
        for key in ('resolved', 'resolution_note', 'corrector_meta'):
            brief.pop(key, None)
        brief['beats'] = preserved + beats
        ensure_current(brief['beats'])
        if isinstance(parsed.get('participants'), list):
            brief['participants_prep'] = parsed['participants']
        if active_node_payload:
            brief['active_node_id'] = active_node_payload['id']
            brief['active_node_title'] = active_node_payload['title']
            brief['activation_id'] = active_node.get('activation_id', '')
        brief['director_meta'] = meta

        if row is None:
            pipeline.db.execute(
                "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                "VALUES(?, 'open', ?, ?, ?, ?, ?, 1)",
                (sid, place_key, json.dumps(present_actors, ensure_ascii=False), json.dumps(brief, ensure_ascii=False), now, now),
            )
        else:
            pipeline.db.execute(
                'UPDATE scene_sessions SET place_key=?, roster_json=?, brief_json=?, updated_at=?, revision=? WHERE id=?',
                (place_key, json.dumps(present_actors, ensure_ascii=False), json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
            )
    return {'scene_id': sid, 'brief': brief}


def run_corrector_for_turn(
    pipeline,
    *,
    call_id: str,
    story: str,
    player_action: str,
    place_key: str,
    day: str,
    present_actors: list[str],
) -> dict | None:
    """Run the 3-job in-scene corrector on one turn and persist mark to the open scene_session."""
    if not story or not story.strip():
        return None
    started = time.monotonic()
    from ..memory import active_commit
    with pipeline.db_lock:
        row = open_session(pipeline.db)
        if row is None or row[1] != place_key:
            return None
        sid, _rev = session_version(row)
        brief = json.loads(row[3] or '{}')
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        turn = pipeline.db.execute('SELECT scene_id,packet_json FROM director_log WHERE call_id=?',
                                   (call_id,)).fetchone()
        turns = scene_turns(pipeline, cid, state, scene_id=sid, place=place_key)
        source = turns[-1] if turn and turns else None
        if turn:
            if (not source or not source['same_scene'] or source['call_id'] != call_id
                    or story_keys(source['story'])[0] != story_keys(story)[0]):
                return None
            story, player_action = source['story'], source['player_action']
            day = source['clock'][:10] or day
            present_actors = [a for a in present_actors if a in source['roster']]
        cards = pipeline.view.cards(cid)
        events = pipeline.view.events(cid)
    node = pick_active_story_node(state, present_actors)
    if brief.get('active_node_id') and not bound_to(brief, node):
        return None
    if turn:
        packet = json.loads(turn[1] or '{}')
        if (turn[0] != sid or packet.get('active_node_id', '') != (node or {}).get('id', '')
                or packet.get('activation_id', '') != (node or {}).get('activation_id', '')):
            return None
    active_node_payload = _node_brief_payload(node)

    cutoff = (brief.get('director_meta') or {}).get('through_seq') or 0
    plan_locked = (any(m.get('call_id') == call_id for m in brief.get('marks') or [])
                   or bool(source and source['seq'] <= cutoff))
    context = context_for_scene(
        pipeline, state=state, cards=cards, events=events, actors=present_actors,
        place=place_key, day=day, turns=turns, brief=brief, node=active_node_payload,
        prompt=player_action, current_story=story, call_id=call_id)
    if source:
        context['turn'] = {k: source[k] for k in ('seq', 'clock', 'status')}
    route = pipeline.presets.route_for('corrector')
    raw_out = run_scene_corrector_llm(
        pipeline,
        brief=brief,
        story=story,
        player_action=player_action,
        present_actors=present_actors,
        context=context, plan_locked=plan_locked,
    )
    elapsed = round(time.monotonic() - started, 2)

    with transaction(pipeline.db, lock=pipeline.db_lock):
        cur_row = pipeline.db.execute("SELECT brief_json, revision FROM scene_sessions WHERE id=? AND status='open'",
                                      (sid,)).fetchone()
        if cur_row is None or cur_row[1] != _rev or active_commit(pipeline.db) != cid:
            return None
        if source:
            check = scene_turns(pipeline, cid, state, scene_id=sid, place=place_key, limit=1)
            if not check or check[0]['call_id'] != call_id or check[0]['story'] != story:
                return None
        if not raw_out:
            raise ValueError('Корректор не вернул разбор. План сохранён без изменений.')
        latest_brief = json.loads(cur_row[0] or '{}')
        latest_rev = int(cur_row[1])
        updated = apply_corrector_mark(
            latest_brief,
            call_id=call_id,
            story=story,
            place_key=place_key,
            day=day,
            raw_output=raw_out,
            present_actors=present_actors, plan_locked=plan_locked,
        )
        progress = raw_out.get('beat_progress')
        updated['corrector_meta'] = {
            'model': route.model or route.name,
            'elapsed_seconds': elapsed,
            'last_call_id': call_id,
            'turn_seq': source['seq'] if source else None,
            'plan_locked': plan_locked,
            'episode_ids': [e['id'] for e in context['episodes']],
            'reason': str(progress.get('reason') or '')[:500] if isinstance(progress, dict) and not plan_locked else '',
            'changed_beats': [] if plan_locked else updated['marks'][-1]['changed_beats'],
            'also_closed': [] if plan_locked else updated['marks'][-1].get('also_closed', []),
            'appended_beats': [] if plan_locked else updated['marks'][-1].get('appended_beats', []),
            'summary': str(raw_out.get('summary') or ''),
            'updated_at': utc_now(),
        }
        pipeline.db.execute(
            'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
            (json.dumps(updated, ensure_ascii=False), utc_now(), latest_rev + 1, sid),
        )
    return updated


def maybe_run_auto_director(
    pipeline,
    *,
    place_key: str,
    present_actors: list[str],
    desired_beats: int = 4,
) -> dict | None:
    """Run background Auto-Director when a fresh scene has 1+ NPC and no existing plan or active story node."""
    from ..memory import active_commit

    pid = pipeline.campaign.protagonist.id
    npcs = [str(a) for a in (present_actors or []) if a and str(a) not in (pid, '__protagonist__')]
    if not npcs:
        return None
    with pipeline.db_lock:
        row = open_session(pipeline.db)
        if row is not None:
            if row[1] and row[1] != place_key:
                return None
            brief = json.loads(row[3] or '{}')
            if (brief.get('resolved') or brief.get('beats')
                    or brief.get('director_meta') or brief.get('active_node_id')):
                return None
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid) if cid is not None else {}
        if pick_active_story_node(state, npcs) is not None:
            return None
    now = time.monotonic()
    with _AUTO_DIRECTOR_LOCK:
        stale = [k for k, ts in _AUTO_DIRECTOR_IN_FLIGHT.items() if now - ts >= _AUTO_DIRECTOR_TTL]
        for k in stale:
            _AUTO_DIRECTOR_IN_FLIGHT.pop(k, None)
        if place_key in _AUTO_DIRECTOR_IN_FLIGHT:
            return None
        _AUTO_DIRECTOR_IN_FLIGHT[place_key] = now
    try:
        return run_scene_director(
            pipeline,
            place_key=place_key,
            present_actors=npcs,
            desired_beats=desired_beats,
            auto_mode=True,
        )
    finally:
        with _AUTO_DIRECTOR_LOCK:
            _AUTO_DIRECTOR_IN_FLIGHT.pop(place_key, None)


def spawn_background_corrector(
    pipeline,
    *,
    call_id: str,
    story: str,
    player_action: str,
    place_key: str,
    day: str,
    present_actors: list[str],
    run_corrector: bool = True,
    run_auto_director: bool = False,
) -> threading.Thread:
    """Fire-and-forget sequential background worker: Corrector first, then Auto-Director (1+ NPC)."""
    def _record_meta_error(meta_key: str, exc: Exception) -> None:
        try:
            with transaction(pipeline.db, lock=pipeline.db_lock):
                row = pipeline.db.execute("SELECT id, place_key, brief_json, revision FROM scene_sessions WHERE status='open' LIMIT 1").fetchone()
                if row and (meta_key == 'corrector_meta' or not row[1] or row[1] == place_key):
                    b = json.loads(row[2] or '{}')
                    b[meta_key] = {**(b.get(meta_key) or {}), 'last_error': str(exc)[:300], 'updated_at': utc_now()}
                    pipeline.db.execute(
                        'UPDATE scene_sessions SET brief_json=?, updated_at=?, revision=? WHERE id=?',
                        (json.dumps(b, ensure_ascii=False), utc_now(), int(row[3]) + 1, row[0]),
                    )
        except Exception:
            pass

    def _worker():
        if run_corrector:
            try:
                run_corrector_for_turn(
                    pipeline,
                    call_id=call_id,
                    story=story,
                    player_action=player_action,
                    place_key=place_key,
                    day=day,
                    present_actors=present_actors,
                )
            except Exception as exc:
                _record_meta_error('corrector_meta', exc)
        if run_auto_director:
            try:
                maybe_run_auto_director(
                    pipeline,
                    place_key=place_key,
                    present_actors=present_actors,
                )
            except Exception as exc:
                _record_meta_error('director_meta', exc)

    t = threading.Thread(target=_worker, name=f'neon-corrector-{call_id[:8]}', daemon=True)
    t.start()
    return t
