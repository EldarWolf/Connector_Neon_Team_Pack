"""Road & camp event generator for Live Scene journeys (open situations, never hard rails)."""
import json
import re
import uuid

from ..memory import active_commit
from ..memory.model import utc_now
from ..store import transaction
from ..story.session import open_session, session_version
from ..world.calendar import render_calendar_months_rule
from ..world.day_tick import game_day
from ..world.living_world import render_scene_bonds
from ..world.quests import _actors_brief, _parse_json_obj, _resolve_actor_id, select_scene_quests
from ..world.rumors import select_scene_rumors
from ..world.wardrobe import get_actor_visual
from .beats import beat_fields, ensure_current
from .npc_state import replay_npc_states
from .scene_context import scene_turns

ROAD_EVENT_KINDS = {
    'road': '🛣️ Дело на тракте',
    'camp': '🏕️ Привал и лагерь',
    'settlement': '🏘️ Стоянка / деревня',
    'quest_echo': '🧭 Эхо квеста в пути',
}

_RETRY_NOTE = (
    '\nВАЖНО: Ответь максимально лаконично: 1–2 коротких предложения на поле, без воды, '
    'строго валидный JSON, внутри русских строк используй «ёлочки», а не прямые двойные кавычки.'
)


def _extract_content(resp: dict) -> str:
    choices = (resp or {}).get('choices') or []
    if choices:
        return str((choices[0].get('message') or {}).get('content') or '')
    return str((resp or {}).get('content') or '')


def _dispatch_road_json(pipeline, *, sys_prompt: str, payload: dict, temperature: float = 0.55) -> dict:
    user_content = json.dumps(payload, ensure_ascii=False)
    resp = pipeline.dispatch_llm(
        'director',
        {
            'messages': [
                {'role': 'system', 'content': sys_prompt},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': temperature,
        },
        purpose='Живая сцена · генерация дорожного события',
    )
    finish_reason = str((((resp or {}).get('choices') or [{}])[0]).get('finish_reason') or '').strip().lower()
    content = _extract_content(resp)
    if finish_reason != 'length':
        try:
            return _parse_json_obj(content)
        except ValueError:
            pass

    retry_resp = pipeline.dispatch_llm(
        'director',
        {
            'messages': [
                {'role': 'system', 'content': sys_prompt + _RETRY_NOTE},
                {'role': 'user', 'content': user_content},
            ],
            'temperature': min(temperature, 0.35),
            'reasoning': {'enabled': False},
        },
        purpose='Живая сцена · генерация дорожного события (повтор без reasoning)',
    )
    retry_finish = str((((retry_resp or {}).get('choices') or [{}])[0]).get('finish_reason') or '').strip().lower()
    retry_content = _extract_content(retry_resp)
    try:
        return _parse_json_obj(retry_content)
    except ValueError as exc:
        if retry_finish == 'length' or finish_reason == 'length':
            raise ValueError(
                'Ответ модели обрезан по лимиту токенов (finish_reason=length). '
                'Увеличь лимит ответа или отключи Reasoning в пресете роли director.'
            ) from exc
        raise ValueError(f'Модель не вернула валидный JSON ({exc}). Попробуй ещё раз.') from exc


def _resolve_present_list(raw_list, present_actors: list[str], cards: dict, sheets: dict) -> list[str]:
    present_set = set(present_actors)
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_list, str):
        raw_list = [raw_list]
    if not isinstance(raw_list, list):
        return []
    for item in raw_list:
        s = str(item or '').strip()
        if not s:
            continue
        aid = s if s in present_set else _resolve_actor_id(s, cards, sheets)
        if aid in present_set and aid not in seen:
            seen.add(aid)
            out.append(aid)
    return out


def _npc_snapshot(state: dict, cards: dict, present_actors: list[str], npc_states: dict, protagonist_id: str) -> list[dict]:
    sheets = (state.get('characters') or {}).get('sheets') or {}
    out: list[dict] = []
    for aid in present_actors:
        if aid == protagonist_id:
            continue
        card = cards.get(aid) if isinstance(cards.get(aid), dict) else {}
        sh = sheets.get(aid) if isinstance(sheets.get(aid), dict) else {}
        st = npc_states.get(aid) if isinstance(npc_states.get(aid), dict) else {}
        vis = get_actor_visual(state, aid)
        entry = {
            'id': aid,
            'name': str(card.get('name') or sh.get('name') or aid),
        }
        role = str(card.get('role') or card.get('affiliation') or '').strip()
        if role:
            entry['role'] = role[:140]
        pers = str(card.get('personality') or sh.get('personality') or sh.get('summary') or '').strip()
        if pers:
            entry['traits'] = pers[:240]
        if vis.get('outfit_name'):
            entry['outfit'] = vis['outfit_name']
        if st.get('condition'):
            entry['condition'] = str(st['condition'])[:120]
        if st.get('activity'):
            entry['activity'] = str(st['activity'])[:120]
        out.append(entry)
    return out


def generate_road_event(
    pipeline,
    *,
    kind: str = 'road',
    hint: str = '',
    place_key: str = '',
    present_actors: list[str] | None = None,
    blind_spoiler: bool = False,
) -> dict:
    """Generate a lively, open-ended travel/camp event grounded in the current party, place, and quests."""
    kind = str(kind or 'road').strip().lower()
    if kind not in ROAD_EVENT_KINDS:
        kind = 'road'
    hint = str(hint or '').strip()
    camp = pipeline.campaign
    pid = camp.protagonist.id

    with pipeline.db_lock:
        head = active_commit(pipeline.db)
        row = open_session(pipeline.db)
        sid = session_version(row)[0] if row else ''
        state = pipeline.view.state(head)
        cards = pipeline.view.cards(head)
        day = game_day(pipeline, head, state)
        clock = str((state.get('scene') or {}).get('clock') or '')
        if not place_key and row:
            place_key = str(row[1] or '')
        if present_actors is None:
            present_actors = json.loads(row[2] or '[]') if row else []
        present_actors = [str(a).strip() for a in (present_actors or []) if str(a).strip()]
        npc_present = [a for a in present_actors if a != pid]
        turns = scene_turns(pipeline, head, state, scene_id=sid, place=place_key, limit=5)
        recent_texts = [
            {
                'seq': t.get('seq'),
                'clock': t.get('clock', ''),
                'player': str(t.get('player_action') or '')[:260],
                'story': str(t.get('story') or '')[:550],
            }
            for t in turns[-4:]
        ]
        brief_cur = json.loads(row[3] or '{}') if row else {}
        marks = brief_cur.get('marks') or []
        manual_ov = brief_cur.get('manual_npc_state') or {}
        npc_states = replay_npc_states(marks, manual_overrides=manual_ov, present_actors=present_actors)
        quests_sel = select_scene_quests(
            state,
            cards,
            present=present_actors,
            place_key=place_key,
            player_text=hint,
            recent_turns=turns[-3:],
            protagonist_id=pid,
            max_auto=2,
            max_total=3,
        )
        rumors_sel = select_scene_rumors(
            state,
            cards,
            present=present_actors,
            place_key=place_key,
            player_text=hint,
            recent_turns=turns[-3:],
            current_day=day,
            calendar=camp.calendar,
            protagonist_id=pid,
        )
        bonds = render_scene_bonds(state, present_actors)
        cast_brief = _npc_snapshot(state, cards, present_actors, npc_states, pid)
        sheets = (state.get('characters') or {}).get('sheets') or {}

    if kind == 'quest_echo':
        quest_payload = quests_sel.get('selected_gm') or []
    else:
        quest_payload = quests_sel.get('selected') or []

    cal_rule = render_calendar_months_rule(camp.calendar)
    kind_guidance = {
        'road': 'Дело в пути на тракте: встреча с людьми со своими интересами (дезертиры, обоз, дозор, беглецы, гонец, купец), дорожная помеха, подозрительный след или морально-тактическая развилка.',
        'camp': 'Привал и лагерь: не просто «посидели у костра», а живое дело/напряжение на стоянке (делёж караулов, шорох/след в лесу, разговор о прошлом или предстоящей миссии, бытовой конфликт с характером, личный выбор).',
        'settlement': 'Стоянка в деревне/городке/постоялом дворе: короткое местное дело (спор у кузницы/трактира, пропажа, торговый подряд, разговор с сержантом/старостой, местный слух с зацепкой).',
        'quest_echo': 'Косвенное эхо активного квеста в пути: тонкий след, встреча или слух, связанный с квестом. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО раскрывать gm_truth напрямую — только правдоподобный намёк, улика или человек на периферии!',
    }[kind]

    # Check if Director/scene_session has extra fields or needs safe handling
    sys_prompt = (
        'Ты мастер живого мира и режиссёр дорожных приключений RPG. Придумай ОДНО запоминающееся, '
        'приземлённое и живое событие для отряда в пути — такое, где ПРОИСХОДИТ ДЕЛО '
        '(переговоры, выбор, неожиданная встреча, след, напряжение характеров), а НЕ пустая открытка про природу.\n'
        f'ТИП СОБЫТИЯ ({ROAD_EVENT_KINDS[kind]}): {kind_guidance}\n'
        'ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА:\n'
        '1. Пиши СТРОГО на чистом русском языке, без английских вставок; внутри строк используй «ёлочки».\n'
        '2. 2–3 естественных пути решения для игрока (без рельсов, не навязывай решение протагонисту).\n'
        '3. Активная динамика NPC↔NPC: минимум 2 присутствующих спутника должны по-разному отреагировать, '
        'поспорить, поддеть друг друга или предложить разные подходы.\n'
        '4. НЕ повторяй уже случившееся в `recent_turns` и соблюдай время суток, место и состав отряда.\n'
        '5. Для эпизодической массовки придумывай обычные нейтральные имена, НЕ совпадающие с городами, '
        'землями, фамилиями лордов и известными героями.\n'
        '6. Для каждого бита в `beats` обязательны: `text` (направление/поворот, 1–2 предложения без готовых реплик), '
        '`completion` (наблюдаемый результат, подтверждаемый цитатой) и `focus` (список actor_id из `present_ids`).\n'
        'Верни СТРОГО JSON:\n'
        '{"title": str, "hook": str, "author_request": str, "narrator_note": str, '
        '"beats": [{"text": str, "completion": str, "focus": ["actor_id"]}], '
        '"npc_angles": [{"actor_id": str, "angle": str}], '
        '"possible_outcomes": [str]}\n'
        'Краткость: 2–3 бита, 2–3 `npc_angles`, 2–3 `possible_outcomes`, 1–2 предложения на поле. '
        + (cal_rule or '')
    )

    payload = {
        'kind': kind,
        'place_key': place_key,
        'game_date': day,
        'clock': clock,
        'author_hint': hint,
        'protagonist': {'id': pid, 'name': camp.protagonist.name},
        'present_ids': npc_present,
        'party': cast_brief,
        'party_bonds': bonds,
        'active_quests': quest_payload,
        'rumors': (rumors_sel.get('selected') or [])[:3] if isinstance(rumors_sel, dict) else [],
        'recent_turns': recent_texts,
        'actors_ref': _actors_brief(cards, pid, camp.protagonist.name),
    }
    data = _dispatch_road_json(pipeline, sys_prompt=sys_prompt, payload=payload, temperature=0.55)

    fallback_focus = npc_present[:2] if npc_present else ([pid] if pid else [])
    valid_cast = set(present_actors) | ({pid} if pid else set())
    beats: list[dict] = []
    for raw_b in (data.get('beats') or [])[:4]:
        if not isinstance(raw_b, dict):
            continue
        raw_copy = dict(raw_b)
        resolved_focus = _resolve_present_list(raw_copy.get('focus'), present_actors, cards, sheets)
        raw_copy['focus'] = resolved_focus or fallback_focus
        fields = beat_fields(raw_copy, valid_cast, default_focus=fallback_focus)
        if fields:
            beats.append(fields)

    if not beats:
        hook_txt = str(data.get('hook') or data.get('title') or 'Неожиданное дорожное дело').strip()
        beats = [{
            'text': hook_txt,
            'completion': 'Отряд отреагировал на ситуацию и сделал явный выбор, как действовать дальше.',
            'focus': fallback_focus,
        }]

    npc_angles: list[dict] = []
    for raw_a in (data.get('npc_angles') or [])[:5]:
        if not isinstance(raw_a, dict):
            continue
        angle = str(raw_a.get('angle') or raw_a.get('reaction') or '').strip()
        if not angle:
            continue
        raw_aid = str(raw_a.get('actor_id') or raw_a.get('actor') or '').strip()
        resolved = _resolve_present_list([raw_aid], present_actors, cards, sheets)
        aid = resolved[0] if resolved else raw_aid
        if aid:
            npc_angles.append({'actor_id': aid, 'angle': angle})

    outcomes = [
        str(x).strip()
        for x in (data.get('possible_outcomes') or [])[:4]
        if str(x).strip()
    ]
    title = str(data.get('title') or ROAD_EVENT_KINDS[kind]).strip()
    hook = str(data.get('hook') or '').strip()
    author_request = str(data.get('author_request') or hook or title).strip()
    narrator_note = str(data.get('narrator_note') or '').strip()

    return {
        'id': f're_{uuid.uuid4().hex[:8]}',
        'kind': kind,
        'kind_label': ROAD_EVENT_KINDS[kind],
        'title': title,
        'hook': hook,
        'author_request': author_request,
        'narrator_note': narrator_note,
        'beats': beats[:3],
        'npc_angles': npc_angles,
        'possible_outcomes': outcomes,
        'blind_spoiler': bool(blind_spoiler),
    }


def apply_road_event_to_live_scene(
    pipeline,
    event: dict,
    *,
    mode: str = 'replace_beats',
    place_key: str = '',
    present_actors: list[str] | None = None,
    blind_spoiler: bool = False,
) -> dict:
    """Apply a generated road/camp event into the currently open scene_session."""
    mode = str(mode or 'replace_beats').strip().lower()
    if mode not in ('replace_beats', 'append_beats', 'request_only'):
        mode = 'replace_beats'

    raw_beats = event.get('beats') if isinstance(event.get('beats'), list) else []
    new_beats: list[dict] = []
    for idx, b in enumerate(raw_beats, start=1):
        if not isinstance(b, dict):
            continue
        txt = str(b.get('text') or '').strip()
        comp = str(b.get('completion') or '').strip()
        if not txt:
            continue
        beat = {
            'id': f'road_{idx}_{uuid.uuid4().hex[:6]}',
            'text': txt,
            'completion': comp or 'Ситуация получила развязку или явное решение отряда.',
            'focus': [str(a) for a in (b.get('focus') or []) if a],
            'pinned': False,
            'status': 'next',
        }
        if blind_spoiler:
            beat['blind'] = True
        new_beats.append(beat)

    now = utc_now()
    title = str(event.get('title') or '').strip()
    author_request = str(event.get('author_request') or event.get('hook') or title).strip()
    narrator_note = str(event.get('narrator_note') or '').strip()
    if not narrator_note and event.get('npc_angles'):
        angles_txt = '; '.join(f"{a.get('actor_id')}: {a.get('angle')}" for a in event['npc_angles'][:3])
        if angles_txt:
            narrator_note = f'Динамика NPC в событии: {angles_txt}'

    with transaction(pipeline.db, lock=pipeline.db_lock):
        row = open_session(pipeline.db)
        if row is None:
            sid = f'scene_{uuid.uuid4().hex[:10]}'
            rev = 0
            cur_place = str(place_key or '')
            cur_roster = list(present_actors or [])
            brief = {'marks': [], 'beats': []}
        else:
            sid, rev = session_version(row)
            cur_place = str(row[1] or place_key or '')
            cur_roster = json.loads(row[2] or '[]') or list(present_actors or [])
            brief = json.loads(row[3] or '{}')

        existing_beats = list(brief.get('beats') or [])
        if mode == 'replace_beats':
            preserved = [b for b in existing_beats if b.get('pinned') or b.get('status') in ('done', 'skipped')]
            brief['beats'] = preserved + new_beats
            ensure_current(brief['beats'])
            if title and not blind_spoiler:
                brief['theme'] = title
                brief['summary'] = title
            elif blind_spoiler and not brief.get('theme'):
                brief['theme'] = str(event.get('kind_label') or 'Событие в пути')
                brief['summary'] = brief['theme']
            if author_request:
                brief['author_request'] = author_request
            if narrator_note:
                brief['narrator_note'] = narrator_note
            for key in ('resolved', 'resolution_note'):
                brief.pop(key, None)
        elif mode == 'append_beats':
            brief['beats'] = existing_beats + new_beats
            ensure_current(brief['beats'])
            if narrator_note:
                prev_note = str(brief.get('narrator_note') or '').strip()
                brief['narrator_note'] = (prev_note + '\n' + narrator_note).strip() if prev_note else narrator_note
            if not brief.get('theme') and title and not blind_spoiler:
                brief['theme'] = title
                brief['summary'] = title
        else:  # request_only
            if title and not blind_spoiler:
                brief['theme'] = title
                brief['summary'] = title
            if author_request:
                brief['author_request'] = author_request
            if narrator_note:
                brief['narrator_note'] = narrator_note

        if row is None:
            pipeline.db.execute(
                "INSERT INTO scene_sessions(id, status, place_key, roster_json, brief_json, opened_at, updated_at, revision) "
                "VALUES(?, 'open', ?, ?, ?, ?, ?, 1)",
                (sid, cur_place, json.dumps(cur_roster, ensure_ascii=False), json.dumps(brief, ensure_ascii=False), now, now),
            )
        else:
            pipeline.db.execute(
                'UPDATE scene_sessions SET place_key=?, roster_json=?, brief_json=?, updated_at=?, revision=? WHERE id=?',
                (cur_place, json.dumps(cur_roster, ensure_ascii=False), json.dumps(brief, ensure_ascii=False), now, rev + 1, sid),
            )

    return {
        'scene_id': sid,
        'beats_count': len(new_beats) if mode != 'request_only' else 0,
        'mode': mode,
    }
