"""Branch-local narrative possessions. Custody and each kind of knowledge are independent."""
from dataclasses import dataclass, field
import re
import uuid

from ..memory.model import utc_now
from ..names import compile_phrase
from .calendar import date_ordinal
from .lore import GM_ONLY, string_list

HEADER = '[ЗНАЧИМЫЕ ВЕЩИ И МЕТКИ В СЦЕНЕ]'
KINDS = ('keepsake', 'document', 'token', 'mark', 'key')
STATUSES = ('active', 'lost', 'destroyed', 'archived')
ACCESS = ('seen_by', 'meaning_known_by', 'secret_known_by')
TEXT_FIELDS = ('name', 'appearance', 'meaning', 'secret_text', 'origin_date')
EDITABLE = (*TEXT_FIELDS, *ACCESS, 'aliases', 'kind', 'status', 'secret_mode',
            'holder_type', 'holder_id', 'visibility')


def get_keepsakes(state):
    """Legacy snapshots need no migration or implicit write."""
    return (state.get('world_state') or {}).get('keepsakes') or {}


def actor_names(campaign, state, cards):
    sheets = (state.get('characters') or {}).get('sheets') or {}
    names = {aid: (cards.get(aid) or {}).get('name') or (sheets.get(aid) or {}).get('name')
             or (campaign.cast_catalog.get(aid) or {}).get('name') or aid
             for aid in set(cards) | set(sheets) | set(campaign.cast_catalog)}
    names[campaign.protagonist.id] = campaign.protagonist.name
    return names


def _text(value):
    if not isinstance(value, str):
        raise ValueError('Ожидался текст в карточке вещи.')
    return value.strip()


def normalize_keepsake(raw, *, actor_ids=None):
    item = {key: _text(raw.get(key, '')) for key in TEXT_FIELDS}
    for key in (*ACCESS, 'aliases'):
        item[key] = string_list(raw.get(key))
    item['holder_id'] = _text(raw.get('holder_id', ''))
    for key, values in [('kind', KINDS), ('status', STATUSES), ('secret_mode', ('known_only', 'gm_only')),
                        ('holder_type', ('actor', 'location'))]:
        item[key] = raw.get(key, values[0])
        if item[key] not in values:
            raise ValueError(f'Некорректное поле {key} в карточке вещи.')
    placed = item['holder_type'] == 'location'
    allowed = ('placed',) if placed else ('carried_hidden', 'worn_visible')
    item['visibility'] = raw.get('visibility', allowed[0])
    if item['visibility'] not in allowed:
        raise ValueError('Видимость не соответствует месту хранения.')
    if not item['holder_id'] or not item['name'] or '\n' in item['name'] or len(item['name']) > 160:
        raise ValueError('Укажи держателя или место и короткое название вещи.')
    if item['origin_date'] and (len(item['origin_date']) != 10 or
                                date_ordinal(item['origin_date'], leap_years=True) is None):
        raise ValueError('Укажи игровую дату в формате ГГГГ-ММ-ДД или оставь её пустой.')
    if actor_ids is not None:
        actors = set().union(*(item[k] for k in ACCESS))
        if not placed:
            actors.add(item['holder_id'])
        if actors - set(actor_ids):
            raise ValueError('Проверь участников карточки. Неизвестный персонаж.')
    return item


def save_keepsake(state, body, *, current_day='', actor_ids=None, source='manual',
                  source_calls=(), reason=''):
    if not isinstance(body, dict):
        raise ValueError('Нужна карточка вещи.')
    items = get_keepsakes(state)
    key = _text(body.get('id') or '') or 'ks_' + uuid.uuid4().hex[:16]
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,96}', key):
        raise ValueError('Некорректный ID вещи.')
    old = items.get(key, {})
    merged = {**old, **{k: body[k] for k in EDITABLE if k in body}}
    if 'holder_type' in body and body['holder_type'] != old.get('holder_type') and 'visibility' not in body:
        merged.pop('visibility', None)
    if not old and 'origin_date' not in body:
        merged['origin_date'] = current_day
    item = normalize_keepsake(merged, actor_ids=actor_ids)
    if any(k != key and v.get('name', '').casefold() == item['name'].casefold() for k, v in items.items()):
        raise ValueError('Такое название уже есть на полке или в архиве. Уточни, о какой вещи речь.')
    rec = {**old, **item, 'id': key, 'source': old.get('source') or source, 'updated_at': utc_now()}
    if source == 'seed':
        rec['source_events'] = list(body.get('source_events') or [])
        rec['source_turns'] = list(body.get('source_turns') or [])
        rec['source_beliefs'] = dict(body.get('source_beliefs') or {})
    if source_calls:
        rec['source_calls'] = list(dict.fromkeys([*old.get('source_calls', []), *source_calls]))
    location_fields = ('holder_type', 'holder_id', 'visibility', 'status')
    if not old or reason or any(old.get(k) != item[k] for k in location_fields):
        entry = {k: item[k] for k in location_fields}
        entry.update(date=current_day, source=source, reason=_text(reason), source_calls=list(source_calls))
        rec['history'] = [*old.get('history', []), entry]
    state.setdefault('world_state', {}).setdefault('keepsakes', {})[key] = rec
    return rec


def transfer_keepsake(state, key, *, holder_id, holder_type='actor', visibility=None, **context):
    old = get_keepsakes(state).get(key)
    if not old or old['status'] != 'active':
        raise ValueError('Передать можно только активную вещь.')
    return save_keepsake(state, {
        'id': key, 'holder_id': holder_id, 'holder_type': holder_type,
        'visibility': visibility or ('placed' if holder_type == 'location' else 'carried_hidden'),
    }, **context)


def _path(place):
    return tuple(' '.join(p.casefold().replace('ё', 'е').split())
                 for p in re.split(r'->|→', place or '') if p.strip())


def _mentioned(item, corpus):
    return any(compile_phrase(t).search(corpus) for t in (item['name'], *item.get('aliases', [])) if t.strip())


@dataclass
class KeepsakeSelection:
    text: str = ''
    public_text: str = ''
    selected: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    reminder_skipped: int = 0


def select_keepsakes(state, *, present_actors, protagonist_id, place_key, player_action,
                     history, name_map, max_items=6, max_chars=1800):
    """Select on public names only. Neither a mention nor a transfer grants knowledge."""
    result = KeepsakeSelection()
    if not get_keepsakes(state):
        return result
    actors = set(present_actors) - {protagonist_id}
    present = actors | {protagonist_id}
    room = _path(place_key)
    action = (player_action or '').casefold().replace('ё', 'е')
    recent = '\n'.join(
        '\n'.join(str(h.get(k) or '') for k in ('player', 'player_input', 'player_action', 'story'))
        if isinstance(h, dict) else str(h) for h in (history or [])[-2:]
    ).casefold().replace('ё', 'е')
    candidates = []
    for key, item in get_keepsakes(state).items():
        if item.get('status', 'active') != 'active':
            continue
        holder = item['holder_id']
        location = item.get('holder_type') == 'location'
        dest = _path(holder) if location else ()
        here = bool(dest and room[-len(dest):] == dest) if location else holder in present
        visible = here and item['visibility'] in ('worn_visible', 'placed')
        seen, meaning, secret = ([a for a in item.get(k, []) if a in present] for k in ACCESS)
        if item.get('secret_mode') != 'known_only' or not item.get('secret_text'):
            secret = []
        if _mentioned(item, action):
            priority, reason = 0, 'mention'
        elif recent and _mentioned(item, recent):
            priority, reason = 1, 'history'
        elif visible:
            priority, reason = (2, 'location') if location else (3, 'visible')
        elif here and not location:
            # A second NPC can recognise the object. Custody alone grants no knowledge.
            familiar = actors.intersection(seen + meaning + secret)
            if familiar - {holder}:
                priority, reason = 4, 'known_hidden'
            elif holder in familiar:
                priority, reason = 5, 'holder_reminder'
            else:
                continue
        else:
            continue
        candidates.append((priority, key, item, reason, here, visible, seen, meaning, secret))

    def names(ids):
        return ', '.join(name_map.get(a) or a for a in ids)

    reminder_used = False
    for _, key, item, reason, here, visible, seen, meaning, secret in sorted(candidates):
        if len(result.selected) >= max_items:
            result.skipped.append(key)
            continue
        if reason == 'holder_reminder' and reminder_used:
            result.skipped.append(key)
            result.reminder_skipped += 1
            continue
        holder = item['holder_id']
        where = ('место: ' + holder if item['holder_type'] == 'location'
                 else 'держатель: ' + (name_map.get(holder) or holder))
        if not here:
            mode = 'вне сцены, только справка'
        elif visible:
            mode = 'на виду' if item['visibility'] == 'worn_visible' else 'в этом месте'
        else:
            mode = 'скрыто, не выдавай присутствие вещи'
        base = f"\n• {item['name']} ({where}, {mode})"
        if item.get('appearance'):
            base += ' — ' + item['appearance']
        line = base.rstrip('. ')
        if seen:
            line += '. Ранее видели: ' + names(seen)
        line += '. Сам вид вещи не раскрывает её смысл и тайну.'
        prefix = result.text or HEADER
        if len(prefix + line) > max_chars:
            result.skipped.append(key)
            continue
        record = {'id': key, 'name': item['name'], 'reason': reason, 'holder_id': holder,
                  'holder_type': item['holder_type'], 'visibility': item['visibility'],
                  'seen_by': seen, 'meaning_known_by': [], 'secret_known_by': [],
                  'meaning_included': False, 'secret_included': False, 'secret_mode': None}
        if item.get('meaning') and meaning:
            layer = f"\n  [Смысл знают только {names(meaning)}] {item['meaning']}"
            if len(prefix + line + layer) <= max_chars:
                line += layer
                record.update(meaning_included=True, meaning_known_by=meaning)
            else:
                record['meaning_budget_skipped'] = True
        gm = item.get('secret_mode') == 'gm_only'
        if item.get('secret_text') and (gm or secret):
            scope = GM_ONLY if gm else f'[Тайну знают только {names(secret)}]'
            layer = f"\n  {scope} {item['secret_text']}"
            if len(prefix + line + layer) <= max_chars:
                line += layer
                record.update(secret_included=True, secret_mode=item['secret_mode'], secret_known_by=secret)
            else:
                record['secret_budget_skipped'] = True
        result.text = prefix + line
        result.selected.append(record)
        if reason == 'holder_reminder':
            reminder_used = True
        if visible:
            result.public_text = (result.public_text or HEADER) + base
    return result
