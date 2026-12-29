"""Opt-in day suggestions. Supply only public evidence and visible projected clock changes."""
import json

from ..connector.transport import extract_assistant_content
from ..world.calendar import add_days
from ..world.clocks import extract_clocks
from ..world.living_world import list_lives
from ..world.rumors import ALL_CIRCLES, rumors_eligible_for_mutation

REQUESTS = {
    'offscreen': ('события за кадром', 3, 'Предложи 2–3 события без участия героя с учётом текущих дел NPC. '
                  'Для каждого укажи title, text, actors (список id участников), location и visible_trace.'),
    'letter': ('входящая почта', 2, 'Предложи 0–2 письма герою от внешних или уехавших лиц. '
               'Укажи sender (имя отправителя) и text (полный текст письма в его голосе).'),
}

_VALID_TRUTHS = {'true', 'partial', 'false', 'unknown'}
_VALID_SPREADS = {'none', 'slow', 'normal', 'fast'}


def _circle_keys():
    if isinstance(ALL_CIRCLES, dict):
        return list(ALL_CIRCLES.keys())
    return list(ALL_CIRCLES)


def _clamp_fade_days(val, default=14):
    try:
        return max(3, min(60, int(val)))
    except (TypeError, ValueError):
        return default


def _rumor_suggestions(pipeline, state, cfg, day, names, ticks, rumors, recent, options, seen):
    want_rumors = bool(options.get('include_rumors'))
    want_mutations = bool(options.get('include_rumor_mutations', want_rumors))
    if not want_rumors and not want_mutations:
        return

    eligible = rumors_eligible_for_mutation(state, day, calendar=cfg.calendar, limit=4) if want_mutations else []
    eligible_by_id = {}
    eligible_ctx = []
    for rm in (eligible or [])[:4]:
        if not isinstance(rm, dict):
            continue
        rid = str(rm.get('id') or '').strip()
        if not rid:
            continue
        eligible_by_id[rid] = rm
        eligible_ctx.append({
            'id': rid,
            'title': str(rm.get('title') or '')[:100],
            'text': str(rm.get('text') or '')[:260],
            'circles': list(rm.get('circles') or []),
            'versions': [
                {'circle': str(v.get('circle') or ''), 'text': str(v.get('text') or '')[:220]}
                for v in (rm.get('versions') or [])
                if isinstance(v, dict) and v.get('text')
            ][-3:],
        })

    if not want_rumors and not eligible_ctx:
        return

    valid_circles = _circle_keys()
    valid_circle_set = set(valid_circles)
    data = dict(
        world=cfg.title,
        date=day,
        protagonist=cfg.protagonist.name,
        public_world=cfg.public_world[:1400],
        cast=names,
        projected_ticks=ticks,
        rumors=rumors[-8:],
        recent_public=recent[-8:],
        circles=valid_circles,
    )
    if eligible_ctx:
        data['eligible_for_mutation'] = eligible_ctx

    parts = []
    if want_rumors:
        parts.append(
            'Предложи 0–2 свежих местных слуха в ключе "items" на основе известных событий. '
            'Для каждого слуха укажи: title (короткий заголовок), text (как это пересказывают), '
            'truth ("true"|"partial"|"false"|"unknown"), note (короткая заметка за кадром для ГМ, не уходит Писателю), '
            'about (список id упомянутых персонажей), circles (1–3 круга из поля circles), '
            'spread ("none"|"slow"|"normal"|"fast"), fade_days (целое 3..60, обычно 14) и requires '
            '(список точных ключей из projected_ticks или []).'
        )
    if eligible_ctx:
        parts.append(
            'Для 0–2 циркулирующих слухов из eligible_for_mutation предложи в ключе "mutations" '
            'искажённую версию («испорченный телефон»): rumor_id (из eligible_for_mutation), '
            'circle (один круг из circles этого слуха или допустимого списка) и text (новая искажённая/преувеличенная формулировка, отличная от оригинала).'
        )

    if want_rumors and eligible_ctx:
        schema_hint = 'Верни только JSON {"items":[...], "mutations":[...]}.'
    elif want_rumors:
        schema_hint = 'Верни только JSON {"items":[...]}.'
    else:
        schema_hint = 'Верни только JSON {"mutations":[...]}.'

    system = (
        ' '.join(parts) + ' ' + schema_hint
        + ' Если оснований мало, верни пустые списки. Не выдавай тайны и будущие события. '
        'Не решай за героя. Различай личное знание и публичные факты.'
    )
    response = pipeline.dispatch_llm('review', {
        'messages': [{'role': 'system', 'content': system},
                     {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}],
        'temperature': 0.45,
    }, purpose='Тик дня · слухи')
    raw = extract_assistant_content(response).strip()
    try:
        result = json.loads(raw[raw.index('{'):raw.rindex('}') + 1])
        if not isinstance(result, dict):
            raise ValueError
        has_items = isinstance(result.get('items'), list)
        has_muts = isinstance(result.get('mutations'), list)
        if want_rumors and not has_items:
            raise ValueError
        if not want_rumors and not has_muts and not has_items:
            raise ValueError
    except ValueError:
        raise ValueError('Тик дня · слухи. Модель не вернула список предложений.') from None

    raw_items = result.get('items') if isinstance(result.get('items'), list) else []
    raw_muts = list(result.get('mutations') or []) if isinstance(result.get('mutations'), list) else []
    rumor_items = []
    for entry in raw_items:
        if isinstance(entry, dict) and entry.get('kind') == 'rumor_mutate':
            raw_muts.append(entry)
        else:
            rumor_items.append(entry)

    allowed_about = set(names.keys()) | {cfg.protagonist.id}
    if want_rumors:
        for i, proposal in enumerate(rumor_items[:2]):
            if not isinstance(proposal, dict):
                continue

            def field(k):
                value = proposal.get(k)
                return value.strip() if isinstance(value, str) else ''

            requires = proposal.get('requires', list(ticks))
            if not isinstance(requires, list) or not all(isinstance(t, str) and t in ticks for t in requires):
                continue
            text = field('text')
            if not text or text in seen:
                continue
            title = field('title') or text[:60]
            truth = field('truth').lower()
            if truth not in _VALID_TRUTHS:
                truth = 'unknown'
            spread = field('spread').lower()
            if spread not in _VALID_SPREADS:
                spread = 'normal'
            about = [a for a in (proposal.get('about') or []) if isinstance(a, str) and a in allowed_about]
            about = list(dict.fromkeys(about))
            circles = [c for c in (proposal.get('circles') or []) if isinstance(c, str) and c in valid_circle_set]
            circles = list(dict.fromkeys(circles)) or ['church', 'other']
            seen.add(text)
            yield dict(
                id=f'new:rumor:{i}',
                kind='rumor',
                date=day,
                requires=requires,
                generated=True,
                title=title,
                text=text,
                truth=truth,
                note=field('note'),
                about=about,
                circles=circles,
                spread=spread,
                fade_days=_clamp_fade_days(proposal.get('fade_days'), 14),
                origin='day_tick',
            )

    if eligible_ctx:
        mut_idx = 0
        seen_mut_ids = set()
        for proposal in raw_muts:
            if mut_idx >= 4:
                break
            if not isinstance(proposal, dict):
                continue
            rid = str(proposal.get('rumor_id') or proposal.get('id') or '').strip()
            if not rid or rid not in eligible_by_id or rid in seen_mut_ids:
                continue
            text = proposal.get('text')
            text = text.strip() if isinstance(text, str) else ''
            orig = eligible_by_id[rid]
            orig_text = str(orig.get('text') or '').strip()
            if not text or text == orig_text or text in seen:
                continue
            circle = proposal.get('circle')
            circle = circle.strip() if isinstance(circle, str) else ''
            if circle not in valid_circle_set:
                orig_circles = [c for c in (orig.get('circles') or []) if c in valid_circle_set]
                circle = orig_circles[0] if orig_circles else 'other'
            seen.add(text)
            seen_mut_ids.add(rid)
            yield dict(
                id=f'new:rumor_mutate:{mut_idx}',
                kind='rumor_mutate',
                date=day,
                requires=[],
                generated=True,
                rumor_id=rid,
                title=str(orig.get('title') or orig_text[:60]),
                original_text=orig_text,
                circle=circle,
                text=text,
            )
            mut_idx += 1


def suggestions(pipeline, state, cards, events, plan, options):
    cfg = pipeline.campaign
    day = plan['to_day']
    yesterday = add_days(day, -1, leap_years=cfg.calendar.leap_years)
    clocks = extract_clocks(state)
    ticks = {r['id']: {k: r[k] for k in ('title', 'filled', 'segments', 'date', 'milestone')}
             for r in plan['clocks_due'] if clocks[r['clock_id']]['visible_to_writer']}
    rumors = [str(r['text'])[:300] for r in state.get('rumors', {}).get('items', {}).values()
              if isinstance(r, dict) and r.get('text') and r.get('status', 'active') == 'active'
              and not r.get('secret') and r.get('visibility', 'public') == 'public']
    recent = [str(e.get('text') or '')[:500] for e in events if e.get('visibility') == 'public'
              and not e.get('secret') and not e.get('retired') and (e.get('game_date') or e.get('date')) in (yesterday, day)]
    names = {key: c.get('name') or key for key, c in {**cfg.cast_catalog, **cards}.items()
             if key != cfg.protagonist.id}
    seen = set(rumors)
    for kind, (purpose, limit, instruction) in REQUESTS.items():
        if not options.get('include_' + (kind if kind == 'offscreen' else kind + 's')):
            continue
        data = dict(world=cfg.title, date=day, protagonist=cfg.protagonist.name, public_world=cfg.public_world[:1400],
                    cast=names, projected_ticks=ticks, rumors=rumors[-8:], recent_public=recent[-8:])
        if kind == 'offscreen':
            data['lives'] = {r['actor_id']: r['current_focus'][:240] for r in list_lives(state)
                             if r['status'] == 'active' and r['actor_id'] in names}
        system = (instruction + ' Верни только JSON {"items":[...]}. Если оснований мало, верни пустой список. '
                  'Не выдавай тайны и будущие события. Не решай за героя. Различай личное знание и публичные факты. '
                  'Если предложение опирается на шаг часов, укажи в requires список его точных ключей из projected_ticks. '
                  'Для независимых предложений верни requires: [].')
        response = pipeline.dispatch_llm('review', {
            'messages': [{'role': 'system', 'content': system},
                         {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}],
            'temperature': 0.45,
        }, purpose='Тик дня · ' + purpose)
        raw = extract_assistant_content(response).strip()
        try:
            result = json.loads(raw[raw.index('{'):raw.rindex('}') + 1])
            if not isinstance(result.get('items'), list):
                raise ValueError
        except ValueError:
            raise ValueError(f'Тик дня · {purpose}. Модель не вернула список предложений.') from None
        for i, proposal in enumerate(result['items'][:limit]):
            if not isinstance(proposal, dict):
                continue

            def field(k):
                value = proposal.get(k)
                return value.strip() if isinstance(value, str) else ''

            requires = proposal.get('requires', list(ticks))
            if not isinstance(requires, list) or not all(isinstance(t, str) and t in ticks for t in requires):
                continue
            text = field('text')
            if not text or text in seen:
                continue
            row = dict(id=f'new:{kind}:{i}', text=text, date=day, kind=kind, requires=requires, generated=True)
            if kind == 'letter':
                sender = field('sender')
                if not sender or sender.casefold() in {s.casefold() for s in cfg.protagonist.all_names()}:
                    continue
                row['sender'] = sender
            if kind == 'offscreen':
                actors = proposal.get('actors')
                if not isinstance(actors, list) or not actors or not all(isinstance(a, str) and a in names for a in actors):
                    continue
                row.update(actors=list(dict.fromkeys(actors)), title=field('title') or 'За кадром',
                           location=field('location'), visible_trace=field('visible_trace'))
            seen.add(text)
            yield row

    yield from _rumor_suggestions(pipeline, state, cfg, day, names, ticks, rumors, recent, options, seen)
