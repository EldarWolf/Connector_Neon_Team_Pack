"""Step 2 can propose custody and sightings. Access to private layers stays with the operator."""
from ..world.keepsakes import get_keepsakes, normalize_keepsake, save_keepsake, transfer_keepsake
from ..world.lore import string_list

SCHEMA = ('{"action":"add"|"transfer"|"seen"|"update"|"archive", "id":str, "name":str, '
          '"kind":"keepsake"|"document"|"token"|"mark"|"key", "holder_type":"actor"|"location", '
          '"holder_id":str, "visibility":"worn_visible"|"carried_hidden"|"placed", '
          '"appearance":str, "meaning":str, "status":"active"|"lost"|"destroyed", '
          '"add_seen_by":[str], "reason":str}')
RULES = (
    '\n11. keepsake_updates обычно пуст. Предлагай только отыгранные изменения значимой вещи или метки. '
    'Проверь existing_keepsakes. Используй точный id, для add оставь id пустым. '
    'Называй вещь нейтрально. Не включай скрытый смысл в name или appearance. '
    'Для transfer укажи нового держателя (id) или место (путь), для update только изменившиеся поля. '
    'Потерю и уничтожение помечай update со статусом lost или destroyed. '
    'Для seen укажи в add_seen_by только явно заметивших вещь. Присутствия, передачи или упоминания недостаточно. '
    'В reason опиши конкретный момент из разбора. Не домысливай смысл, содержимое и знания персонажей.'
)


def existing_keepsakes(state):
    return [{k: item[k] for k in ('id', 'name', 'holder_type', 'holder_id', 'visibility', 'seen_by')}
            for item in get_keepsakes(state).values() if item['status'] == 'active']


def _clean(raw, items, actor_ids, witnesses):
    action = raw.get('action')
    if action not in ('add', 'transfer', 'seen', 'update', 'archive'):
        raise ValueError('Неизвестное изменение вещи.')
    reason = raw.get('reason')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('Укажи основание изменения вещи.')
    entry = {'action': action, 'reason': reason.strip()}
    if action != 'add':
        key = raw.get('id')
        old = items.get(key) if isinstance(key, str) else None
        if not old or old['status'] != 'active':
            raise ValueError('Этой вещи нет среди активных.')
        entry.update(id=key, name=old['name'], before_holder=old['holder_id'], before_type=old['holder_type'])
    if action in ('transfer', 'add'):
        holder = raw.get('holder_id')
        kind = raw.get('holder_type') or ('location' if raw.get('visibility') == 'placed' else 'actor')
        if not isinstance(holder, str) or not holder.strip() or kind not in ('actor', 'location'):
            raise ValueError('Нужен держатель или место.')
        if kind == 'actor' and holder not in actor_ids:
            raise ValueError('Неизвестный держатель.')
        entry.update(holder_type=kind, holder_id=holder.strip(),
                     visibility=raw.get('visibility') or ('placed' if kind == 'location' else 'carried_hidden'))
        if (kind == 'location' and entry['visibility'] != 'placed') or (
                kind == 'actor' and entry['visibility'] not in ('worn_visible', 'carried_hidden')):
            raise ValueError('Проверь видимость вещи.')
    if action == 'add':
        if not isinstance(raw.get('name'), str) or not raw['name'].strip():
            raise ValueError('Нужен заголовок новой вещи.')
        if any(item['name'].casefold() == raw['name'].strip().casefold() for item in items.values()):
            raise ValueError('Это название уже есть на полке или в архиве.')
        entry.update(name=raw['name'].strip(), kind=raw.get('kind') or 'keepsake',
                     aliases=string_list(raw.get('aliases')))
    if action in ('add', 'update'):
        for field in ('appearance', 'meaning'):
            if isinstance(raw.get(field), str) and raw[field].strip():
                entry[field] = raw[field].strip()
    if action == 'update':
        if raw.get('status') in ('lost', 'destroyed', 'archived'):
            entry['status'] = raw['status']
        if raw.get('visibility') and raw['visibility'] != old['visibility']:
            entry['visibility'] = raw['visibility']
        if not any(k in entry for k in ('appearance', 'meaning', 'status', 'visibility')):
            raise ValueError('Нет изменений вещи.')
    if action in ('seen', 'add'):
        seen = string_list(raw.get('add_seen_by'))
        if any(a not in witnesses or a not in actor_ids for a in seen):
            raise ValueError('Свидетеля нет в составе разобранных ходов.')
        if action == 'seen':
            seen = [a for a in seen if a not in old['seen_by']]
            if not seen:
                raise ValueError('Нет новых свидетелей.')
        entry['add_seen_by'] = seen
    if action in ('add', 'update'):
        normalize_keepsake(entry if action == 'add' else {**old, **entry}, actor_ids=actor_ids)
    return entry


def clean_updates(raw, state, actor_ids, witnesses):
    entries = []
    items = get_keepsakes(state)
    for proposal in raw if isinstance(raw, list) else []:
        if not isinstance(proposal, dict):
            continue
        try:
            entries.append(_clean(proposal, items, actor_ids, witnesses))
        except (ValueError, TypeError):
            continue
    return entries


def apply_updates(state, base, changes, *, actor_ids, witnesses, source_calls, day):
    current = get_keepsakes(state)
    edits = [_clean(raw, base, actor_ids, witnesses) for raw in changes]
    for edit in edits:
        if edit.get('id') and current.get(edit['id']) != base[edit['id']]:
            raise ValueError('Карточка вещи изменилась после разбора. Сними отметку или обнови разбор.')
    for edit in edits:
        context = dict(current_day=day, source='review', actor_ids=actor_ids,
                       source_calls=source_calls, reason=edit['reason'])
        action = edit['action']
        key = edit.get('id')
        if key and current[key]['status'] != 'active':
            raise ValueError('Одно из выбранных изменений уже закрыло эту вещь.')
        if action == 'transfer':
            transfer_keepsake(state, key, holder_type=edit['holder_type'], holder_id=edit['holder_id'],
                              visibility=edit['visibility'], **context)
            continue
        if action == 'archive':
            edit['status'] = 'archived'
        if action in ('add', 'seen'):
            edit['seen_by'] = [*current.get(key, {}).get('seen_by', []), *edit['add_seen_by']]
        save_keepsake(state, edit, **context)
