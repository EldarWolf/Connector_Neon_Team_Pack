"""Focused 3-job in-scene corrector for Connector Neon.

Replaces Connector_Evo's overloaded 11-job corrector with 3 crisp responsibilities:
1. Beat progression: marks the current 'now' beat `done`/`skipped` ONLY when backed by a
   confirming quote in `story`, auto-advances the next beat to 'now', and only replans
   unpinned (`pinned=False`) future beats.
2. Two-layer `npc_state` updates (persistent clothing/condition/items + room position/activity/interest).
3. Scene resolution / departure signals (quote-grounded).

Marks are bound to `(call_id, story_hash)` so AIR Undo/rerolls cleanly revert progress.
"""
from copy import deepcopy
import json
import uuid

from ..memory.model import utc_now
from ..observe.ledger import normalized_text, story_keys
from .beats import beat_fields, duplicate_step, ensure_current, plan_rows


def _quote_present(quote: str, story: str) -> bool:
    if not isinstance(quote, str):
        return False
    symbols = str.maketrans('ё—–«»“”', 'е--""""')
    q = normalized_text(quote).translate(symbols).strip('" ')
    s = normalized_text(story).translate(symbols)
    return len(q) >= 8 and q in s


def apply_corrector_mark(
    brief: dict,
    *,
    call_id: str,
    story: str,
    place_key: str,
    day: str,
    raw_output: dict,
    present_actors: list[str] | None = None,
    plan_locked: bool = False,
) -> dict:
    """Validate and apply one corrector mark to a scene session's `brief` dict (non-destructive)."""
    out = deepcopy(brief) if isinstance(brief, dict) else {}
    beats = list(out.get('beats') or [])
    marks = list(out.get('marks') or [])
    story_hash, _ = story_keys(story)

    previous = next((m for m in reversed(marks) if m.get('call_id') == call_id), None)
    if previous:
        # AIR can replay the last response, and the panel can request another reading.
        # Neither is a second piece of evidence for the next step.
        plan_locked = True
        marks = [m for m in marks if m.get('call_id') != call_id]
    current = ensure_current(beats) if not plan_locked else None
    beat_action = raw_output.get('beat_progress')
    beat_action = beat_action if isinstance(beat_action, dict) else {}
    b_status = str(beat_action.get('status') or '').lower()
    b_quote = beat_action.get('quote')
    progressed = False
    if (current and b_status in ('done', 'skipped')
            and beat_action.get('beat_id', current.get('id')) == current.get('id') and _quote_present(b_quote, story)):
        current.update(status=b_status, quote=b_quote[:400], reason=str(beat_action.get('reason') or '')[:500])
        progressed = True

    also_closed = []
    raw_also = raw_output.get('also_completed')
    if not plan_locked and isinstance(raw_also, list):
        for item in raw_also[:3]:
            if not isinstance(item, dict):
                continue
            bid = item.get('beat_id')
            st = str(item.get('status') or '').lower()
            if not isinstance(bid, str) or st not in ('done', 'skipped') or not _quote_present(item.get('quote'), story):
                continue
            target = next(
                (b for b in beats if b.get('id') == bid and b is not current and b.get('status') in ('next', 'pending')),
                None,
            )
            if not target:
                continue
            target.update(status=st, quote=item['quote'][:400], reason=str(item.get('reason') or '')[:500])
            if bid not in also_closed:
                also_closed.append(bid)

    # Address individual future beats by ID. Missing, invalid and old string lists are no-ops.
    # Advance only AFTER applying changes to the previously future steps.
    changed = []
    patches = raw_output.get('replan_future')
    if not plan_locked and isinstance(patches, list):
        editable = {b['id']: b for b in beats if b.get('id') and b.get('status') in ('next', 'pending')
                    and not b.get('pinned')}
        for patch in patches[:10]:
            if not isinstance(patch, dict) or not isinstance(patch.get('id'), str):
                continue
            target = editable.get(patch['id'])
            if not target or not _quote_present(patch.get('quote'), story):
                continue
            fields = beat_fields(patch, present_actors or target.get('focus') or [],
                                 default_focus=target.get('focus'))
            if not fields or duplicate_step(fields['text'], beats, ignore=target):
                continue
            target.update(fields)
            changed.append(patch['id'])
            del editable[patch['id']]
    if progressed or also_closed:
        ensure_current(beats)

    # 2. Quote-checked npc_state updates (keep quote for UI inspection!)
    npc_updates = {}
    raw_npcs = raw_output.get('npc_state') if isinstance(raw_output.get('npc_state'), dict) else {}
    for aid, patch in raw_npcs.items():
        if not isinstance(patch, dict) or (present_actors is not None and aid not in present_actors):
            continue
        if not _quote_present(patch.get('quote'), story):
            continue
        fields = ('clothing', 'condition', 'items', 'position', 'activity', 'interest', 'talk_to')
        clean_patch = {k: patch[k].strip()[:450] for k in fields
                       if isinstance(patch.get(k), str) and patch[k].strip()
                       and not patch[k].lower().startswith(('не описан', 'не указан', 'не упомянут', 'неизвестно'))}
        if clean_patch:
            npc_updates[str(aid)] = dict(clean_patch, quote=patch['quote'][:400])

    leaving = raw_output.get('departures')
    departures = [x for x in leaving if isinstance(x, str) and x in (present_actors or [])] if isinstance(leaving, list) else []

    # 2b. Confident continuation: allow Corrector to append 1-2 soft, quote-grounded beats
    # when open beats ran out or the room roster shifted substantially (never on locked plans or active story nodes).
    appended = []
    open_after = sum(1 for b in beats if b.get('status') not in ('done', 'skipped'))
    raw_append = raw_output.get('append_beats')
    if (not plan_locked and not out.get('active_node_id') and isinstance(raw_append, list)
            and (open_after == 0 or len(departures) >= 2)):
        cast = list(present_actors or [])
        for idx, item in enumerate(raw_append[:2], start=1):
            if not isinstance(item, dict) or not _quote_present(item.get('quote'), story):
                continue
            fields = beat_fields(item, cast, default_focus=cast[:2])
            if not fields or duplicate_step(fields['text'], beats):
                continue
            new_id = f'corr_{idx}_{uuid.uuid4().hex[:6]}'
            beats.append(dict(
                fields,
                id=new_id,
                pinned=False,
                status='next',
                source='corrector',
                quote=str(item.get('quote') or '')[:400],
            ))
            appended.append(new_id)
        if appended:
            ensure_current(beats)

    # 3. Resolution signal — never prematurely close scene while open beats remain unless room emptied
    res_raw = raw_output.get('resolution') if isinstance(raw_output.get('resolution'), dict) else {}
    open_beats_left = sum(1 for b in beats if b.get('status') not in ('done', 'skipped'))
    all_left = bool(present_actors) and set(present_actors).issubset(departures)
    resolved = (not plan_locked and res_raw.get('ended') is True
                and _quote_present(res_raw.get('quote'), story)
                and (open_beats_left == 0 or all_left))

    if resolved:
        out['scene_tension'] = ''
    elif not plan_locked and isinstance(raw_output.get('scene_tension'), str):
        out['scene_tension'] = raw_output['scene_tension'].strip()[:260]

    mark = {
        'call_id': call_id,
        'story_hash': story_hash,
        'place_key': place_key,
        'day': day,
        'progressed': progressed,
        'npc_state': npc_updates,
        'departures': departures,
        'resolved': resolved,
        'resolution_note': str(res_raw.get('note') or '') if resolved else '',
        'created_at': utc_now(),
    }
    mark.update(changed_beats=changed, appended_beats=appended, also_closed=also_closed, beat_id=current.get('id') if progressed else None)
    if previous and previous.get('story_hash') == story_hash:
        # Preserve evidence of a past transition even if this reading only updates the NPCs.
        mark = {**previous, 'npc_state': {**previous.get('npc_state', {}), **npc_updates}}
    marks.append(mark)
    out['beats'] = beats
    out['marks'] = marks[-40:]
    if resolved:
        out['resolved'] = True
        out['resolution_note'] = mark['resolution_note']
    return out


def run_scene_corrector_llm(
    pipeline,
    *,
    brief: dict,
    story: str,
    player_action: str,
    present_actors: list[str],
    active_story_node: dict | None = None,
    context: dict | None = None,
    plan_locked: bool = False,
) -> dict:
    """The played text is evidence. Earlier turns and the full plan are context only."""
    from .scene_context import KNOWLEDGE_RULES, excerpt
    all_beats = plan_rows(brief.get('beats') or [])
    current_beat = ensure_current(all_beats)
    payload = {
        **(context or {}),
        'theme': brief.get('theme') or brief.get('summary') or '',
        'author_request': brief.get('author_request', ''),
        'narrator_note': brief.get('narrator_note', ''),
        'participants_prep': brief.get('participants_prep') or [],
        'beats': all_beats,
        'current_beat': current_beat,
        'remaining_open_beats': sum(1 for b in all_beats if b.get('status') not in ('done', 'skipped')),
        'plan_locked': plan_locked,
        'present_actors': present_actors,
        'player_action': excerpt(player_action, 6000),
        'story': excerpt(story, 20000),
    }
    if active_story_node:
        payload['active_story_node'] = active_story_node
    addresses = payload.pop('address_block', '')
    body = {
        'messages': [
            {
                'role': 'system',
                'content': addresses + (
                    'Ты корректор живой сцены RPG. Верни строго JSON:\n'
                    '{"summary": "1–2 предложения, что произошло в ходе", '
                    '"scene_tension": "1 короткая фраза до 240 символов о главном нерве/трении текущего момента или пусто", '
                    '"beat_progress":{"beat_id":str,"status":"none"|"done"|"skipped","reason":str,"quote":str}, '
                    '"also_completed":[{"beat_id":str,"status":"done"|"skipped","reason":str,"quote":str}], '
                    '"npc_state":{"actor_id":{"clothing":str,"condition":str,"items":str,"position":str,'
                    '"activity":str,"interest":str,"talk_to":str,"quote":str}}, '
                    '"departures":[str],"resolution":{"ended":bool,"note":str,"quote":str}, '
                    '"replan_future":[{"id":str,"text":str,"completion":str,"focus":[str],"quote":str}], '
                    '"append_beats":[{"text":str,"completion":str,"focus":[str],"quote":str}]}.\n'
                    'Оцени только текущий ход story. player_action задаёт намерение. Источник доказательств — '
                    'только story, а не планы, история или память. quote — точная цитата из story не короче 8 символов.\n'
                    '1. Сверь current_beat с его completion. Если критерия нет, проверь наблюдаемый результат text. '
                    'done только если весь результат состоялся. Подготовка или обещание недостаточны. '
                    'skipped — если событие явно отменено, стало невозможным, ИЛИ если герой/NPC сознательно ушли '
                    'от вопроса, сменили тему, попрощались или покинули сцену (чтобы открытый бит не стопорил очередь). '
                    'В остальных случаях none. Объясни в reason, что из критерия выполнено и чего ещё недостаёт. '
                    'В also_completed (по умолчанию []) можно закрыть до 3 будущих шагов next, отличных от current_beat, '
                    'если они явно отыграны или обойдены/отменены в этом же story, с точной цитатой-подтверждением.\n'
                    '2. По умолчанию replan_future=[]. Меняй конкретный будущий шаг next, если сыгранный '
                    'факт сделал его неуместным, ИЛИ если игрок уже ответил на вопрос, поправил фактическую ошибку '
                    'либо явно сменил эмоциональный тон сцены (например, с опеки/нотации на тепло, флирт или отдых) — '
                    'чтобы исчерпанные бытовые конфликты не проигрывались заново под новым предлогом. '
                    'Сохрани id. Дай новый text, наблюдаемый критерий completion, '
                    'focus из ID присутствующих и цитату-основание. Не дублируй текущий шаг и не переписывай весь план. '
                    'Не меняй закреплённые, текущие или закрытые шаги. Если активен active_story_node, '
                    'соблюдай его замысел и границы.\n'
                    '3. scene_tension — одна короткая ёмкая фраза (до 240 символов) о живом напряжении, трении '
                    'или невысказанной ставке прямо сейчас. НЕ переноси исчерпанный бытовой предлог (вроде «кормить/укладывать»), '
                    'если игрок уже ответил, поправил факт или попросил покоя/тепла — в спокойной, тёплой или завершённой сцене верни пустую строку "".\n'
                    '4. append_beats — по умолчанию []. Ты можешь уверенно добавить 1–2 мягких следующих шага ТОЛЬКО '
                    'если plan_locked=false, нет active_story_node, и либо открытые биты закончились, либо состав '
                    'комнаты заметно сменился (ушли 2+ NPC). Каждый шаг обязан опираться на точную цитату из story, '
                    'иметь наблюдаемый completion и не дублировать существующие биты. Не создавай искусственный план с нуля, '
                    'если его вообще нет (для этого работает фоновый авто-режиссёр).\n'
                    '5. В npc_state передавай только подтверждённые изменения присутствующих NPC с цитатой. '
                    'Поле interest должно отражать ОБНОВЛЁННЫЙ настрой NPC после того, как он услышал игрока '
                    '(не копируй старую отвергнутую цель вроде «накормить вопреки отказу», если ответ уже услышан). '
                    'Не затирай прежние сведения заглушками. departures — ID явно ушедших NPC. '
                    'Не завершай сцену при открытых шагах, кроме ухода всех NPC. '
                    'При plan_locked=true это повтор или ход старше плана. Обнови только summary и npc_state.\n'
                    'Отвечай коротко и без затянутых рассуждений: при пограничном выборе бери ближайший простой вариант и сразу возвращай валидный JSON.\n'
                    + KNOWLEDGE_RULES
                ),
            },
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'temperature': 0.1,
    }
    from ..connector.transport import extract_assistant_content
    resp = pipeline.dispatch_llm('corrector', body, purpose='Корректор живой сцены')
    raw = extract_assistant_content(resp).strip()
    if not raw and isinstance(resp, dict):
        choices = resp.get('choices')
        first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        if first.get('finish_reason') == 'length':
            raise ValueError('Корректор упёрся в лимит токенов (reasoning съел ответ) — отключи reasoning или увеличь max_tokens у пресета корректора.')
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
