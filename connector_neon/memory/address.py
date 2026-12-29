"""Author-set speech preferences, scoped to one NPC speaking to the protagonist."""

FORMS = {'informal': 'на «ты»', 'situational': 'по ситуации', 'formal': 'на «вы»'}


def normalize_address(value):
    """The panel accepts comma-separated text. Memory holds an ordered list."""
    if not isinstance(value, dict):
        raise ValueError('Укажи форму общения и варианты обращения.')
    mode = value.get('mode', 'situational')
    if not isinstance(mode, str) or mode not in FORMS:
        raise ValueError('Выбери «Ты», «По ситуации» или «Вы».')
    raw = value.get('names', [])
    if isinstance(raw, str):
        raw = raw.split(',')
    if not isinstance(raw, list) or not all(isinstance(part, str) for part in raw):
        raise ValueError('Перечисли обращения через запятую.')
    names = {}
    for part in raw:
        if ',' in part or '\n' in part or '\r' in part:
            raise ValueError('Запиши обращения в одну строку через запятую.')
        name = ' '.join(part.split())
        if not name.isprintable():
            raise ValueError('Убери управляющие символы из обращения.')
        if name:
            names.setdefault(name.casefold(), name)
    if len(', '.join(names.values())) > 320:
        raise ValueError('Сократи список обращений до 320 символов.')
    return {'mode': mode, 'names': list(names.values())}


def read_address(sheet):
    try:
        return normalize_address(sheet.get('protagonist_address', {}))
    except ValueError:
        # A malformed imported preference must not stop a turn.
        return normalize_address({})


def set_address(sheet, address):
    if address['mode'] == 'situational' and not address['names']:
        sheet.pop('protagonist_address', None)
    else:
        sheet['protagonist_address'] = address


def address_text(sheet):
    address = read_address(sheet)
    mode, names = address['mode'], address['names']
    if not names and mode == 'situational':
        return ''
    text = FORMS[mode]
    if names:
        text += ' · только ' + ' или '.join(f'«{name}»' for name in names)
    return text


def address_block(sheets, actors, names, protagonist_id):
    """Keep author choices above imitated dialogue, scoped to the current speakers."""
    roster = sorted(set(actors) - {protagonist_id})
    if not roster:
        return ''
    lines = []
    for aid in roster:
        sheet = sheets.get(aid)
        text = address_text(sheet) if isinstance(sheet, dict) else ''
        if text:
            lines.append(f'- {names.get(aid, aid)} ({aid}) — {text}')
    rules = [f'[ОБРАЩЕНИЯ К ГЕРОЮ · {names[protagonist_id]}]']
    if lines:
        rules.extend(lines)
        rules.append(
            'Для новых реплик эти настройки важнее старых диалогов и примеров из досье. '
            'Форму «ты» или «вы» соблюдай также в глаголах и местоимениях. '
            'Если список задан, разрешены только варианты из строки говорящего. '
            'Учитывай условия из досье, особенно при посторонних. Неуместное прозвище пропусти. '
            'Правило касается только обращения этого NPC к герою, не реплик между NPC.'
        )
    rules.append(
        'В прямой речи обращение необязательно. Обычно отвечай сразу по существу. '
        'Без заданного списка предпочитай имя героя или пропусти обращение. '
        'Не подхватывай звание из описания, прошлых реплик или чужой речи. '
        'Не повторяй одно обращение хором или из хода в ход.'
    )
    return '\n'.join(rules) + '\n\n'
