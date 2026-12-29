"""Long-term visual appearance & switchable wardrobe for NPCs and protagonist."""
from copy import deepcopy
import json
import re
import uuid

from ..air.baseline_filter import (
    _OPINION_TAG_RE,
    _SPAN_RE,
    _find_bracket_blocks,
    _fold,
)
from ..connector.transport import extract_assistant_content
from ..store import text_node

OUTFIT_TAGS: dict[str, str] = {
    'study': 'Учёба / академия',
    'combat': 'Бой / доспех',
    'casual': 'Город / повседневное',
    'rest': 'Отдых / домашнее',
    'formal': 'Парадное / бал',
    'other': 'Другое',
}

GEAR_TAGS: dict[str, str] = {
    'combat': 'Бой',
    'training': 'Тренировка',
    'stealth': 'Скрытое',
    'travel': 'Поход',
    'everyday': 'Повседневное',
}

_META_PAREN_RE = re.compile(r'[ \t]*\(\s*(?:Faction|Health|mod|Status|Opinion of you)\s*[:\s][^()]*\)', re.I)


def normalize_outfit(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get('name') or '').strip()
    text = str(raw.get('text') or '').strip()
    if not name and not text:
        return None
    tag = str(raw.get('tag') or 'other').strip().lower()
    if tag not in OUTFIT_TAGS:
        tag = 'other'
    oid = str(raw.get('id') or '').strip() or f'out_{uuid.uuid4().hex[:8]}'
    return {
        'id': oid,
        'name': name or 'Без названия',
        'tag': tag,
        'text': text,
    }


def normalize_wardrobe(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    out: list[dict] = []
    seen_ids: set[str] = set()
    for item in raw_list:
        clean = normalize_outfit(item)
        if clean is None:
            continue
        oid = clean['id']
        if oid in seen_ids:
            clean['id'] = f'out_{uuid.uuid4().hex[:8]}'
        seen_ids.add(clean['id'])
        out.append(clean)
    return out


def normalize_gear_item(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get('name') or '').strip()
    text = str(raw.get('text') or '').strip()
    if not name and not text:
        return None
    raw_tags = raw.get('tags') if isinstance(raw.get('tags'), list) else []
    tags: list[str] = []
    for t in raw_tags:
        tk = str(t or '').strip().lower()
        if tk in GEAR_TAGS and tk not in tags:
            tags.append(tk)
    gid = str(raw.get('id') or '').strip() or f'gear_{uuid.uuid4().hex[:8]}'
    return {
        'id': gid,
        'name': name or 'Предмет',
        'text': text,
        'tags': tags,
        'hidden': bool(raw.get('hidden', False)),
        'equipped': bool(raw.get('equipped', False)),
    }


def normalize_gear(raw_list) -> list[dict]:
    if not isinstance(raw_list, list):
        return []
    out: list[dict] = []
    seen_ids: set[str] = set()
    for item in raw_list:
        clean = normalize_gear_item(item)
        if clean is None:
            continue
        gid = clean['id']
        if gid in seen_ids:
            clean['id'] = f'gear_{uuid.uuid4().hex[:8]}'
        seen_ids.add(clean['id'])
        out.append(clean)
    return out


def format_gear_summary(gear_items: list[dict], *, include_hidden: bool = True) -> str:
    """Format equipped gear items for Writer/Arbiter (`include_hidden=True`) or Image Prompt (`False`)."""
    parts: list[str] = []
    for g in normalize_gear(gear_items):
        if not g['equipped']:
            continue
        if g['hidden'] and not include_hidden:
            continue
        label = f"{g['name']} ({g['text']})" if g['text'] else g['name']
        if g['hidden']:
            label += ' [скрыто под одеждой]'
        parts.append(label)
    return '; '.join(parts)


def get_actor_visual(state: dict, actor_id: str, *, protagonist_id: str = '') -> dict:
    """Return normalized visual override, active wardrobe outfit & checkbox gear for an NPC or protagonist."""
    chars = (state or {}).get('characters') or {}
    if protagonist_id and actor_id == protagonist_id:
        ps = chars.get('protagonist_sheet') if isinstance(chars.get('protagonist_sheet'), dict) else {}
        app_raw = ps.get('appearance')
        appearance = str(app_raw.get('text') if isinstance(app_raw, dict) else (app_raw or '')).strip()
        wardrobe = normalize_wardrobe(ps.get('wardrobe'))
        active_id = str(ps.get('active_outfit_id') or '').strip()
        active_outfit = next((o for o in wardrobe if o['id'] == active_id), None)
        if active_outfit is None:
            active_id = ''
        fallback_raw = ps.get('outfit')
        fallback_text = str(fallback_raw.get('text') if isinstance(fallback_raw, dict) else (fallback_raw or '')).strip()
        gear = normalize_gear(ps.get('gear'))
        return {
            'enabled': True,
            'appearance': appearance,
            'wardrobe': wardrobe,
            'active_outfit_id': active_id,
            'active_outfit': active_outfit,
            'outfit_text': active_outfit['text'] if active_outfit else fallback_text,
            'gear': gear,
            'equipped_gear': [g for g in gear if g['equipped']],
            'replace_native_equipped': bool(ps.get('gear_replace_native', False)),
        }

    baselines = chars.get('baselines') if isinstance(chars.get('baselines'), dict) else {}
    rec = baselines.get(actor_id) if isinstance(baselines.get(actor_id), dict) else {}
    enabled = bool(rec.get('visual_override_enabled', False))
    appearance = str(rec.get('appearance') or '').strip()
    wardrobe = normalize_wardrobe(rec.get('wardrobe'))
    active_id = str(rec.get('active_outfit_id') or '').strip()
    active_outfit = next((o for o in wardrobe if o['id'] == active_id), None)
    if active_outfit is None:
        active_id = ''
    gear = normalize_gear(rec.get('gear'))
    return {
        'enabled': enabled,
        'appearance': appearance,
        'wardrobe': wardrobe,
        'active_outfit_id': active_id,
        'active_outfit': active_outfit,
        'outfit_text': active_outfit['text'] if active_outfit else '',
        'gear': gear,
        'equipped_gear': [g for g in gear if g['equipped']],
        'replace_native_equipped': False,
    }


def find_latest_native_details(
    db,
    tree,
    *,
    actor_id: str,
    card: dict | None = None,
    sheet: dict | None = None,
    limit: int = 120,
) -> str:
    """Extract the most recent native AIR visual/clothing description for an actor from call history."""
    card = card if isinstance(card, dict) else {}
    sheet = sheet if isinstance(sheet, dict) else {}
    names = {_fold(actor_id)}
    for val in (card.get('name'), sheet.get('name'), *(card.get('aliases') or ())):
        if val:
            names.add(_fold(str(val)))
    names.discard('')
    if not names:
        return ''

    rows = db.execute(
        'SELECT request_node FROM calls WHERE adapted=1 AND request_node IS NOT NULL ORDER BY seq DESC LIMIT ?',
        (max(1, int(limit)),),
    ).fetchall()
    for (req_node,) in rows:
        try:
            body = tree.get(text_node(req_node))
            if not isinstance(body, dict):
                continue
            sc = ''
            for msg in reversed(body.get('messages') or []):
                if isinstance(msg, dict) and msg.get('role') == 'user':
                    content = msg.get('content')
                    if isinstance(content, str):
                        parsed = json.loads(content)
                        if isinstance(parsed, dict):
                            sc = str(parsed.get('scenario_context') or '')
                    break
            if not sc:
                continue
            for start, end, raw_name, body_start in _find_bracket_blocks(sc):
                if _fold(raw_name) not in names:
                    continue
                raw_body = sc[body_start:end - 1]
                m = _SPAN_RE.search(raw_body)
                visual = raw_body[:m.start()] if m else raw_body
                visual = _OPINION_TAG_RE.sub('', visual)
                visual = _META_PAREN_RE.sub('', visual)
                visual = re.sub(r'[ \t]{2,}', ' ', visual)
                visual = re.sub(r'\n{3,}', '\n\n', visual).strip()
                if visual:
                    return visual
        except Exception:
            continue
    return ''


def _parse_json_obj(raw_text: str) -> dict:
    raw = (raw_text or '').strip()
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


def extract_visual_and_outfit_via_llm(
    pipeline,
    *,
    actor_name: str,
    raw_native_text: str,
) -> dict:
    """Split raw AIR appearance+clothing text into permanent `appearance` and first `outfit`."""
    tags_list = '|'.join(OUTFIT_TAGS.keys())
    system = (
        'Ты аккуратный редактор карточек RPG. Раздели исходное описание персонажа из AIR на три части '
        'и верни СТРОГО JSON без markdown-пояснений:\n'
        '{\n'
        '  "appearance": "только постоянная внешность БЕЗ одежды, оружия и съёмных вещей",\n'
        '  "outfit_name": "короткое понятное название наряда (2–4 слова)",\n'
        f'  "outfit_tag": "{tags_list}",\n'
        '  "outfit_text": "одежда, мундир, обувь, плащ-часть формы и украшения на одежде",\n'
        '  "gear": [{"name": "название предмета", "text": "краткое описание", "tags": ["combat"], "hidden": false}]\n'
        '}\n'
        'Правила:\n'
        '- В `appearance` оставляй рост, возраст, телосложение, кожу, лицо, глаза, волосы, причёску, шрамы, '
        'татуировки, особую мимику/осанку. Не добавляй туда одежду, сапоги, мундир, плащ или оружие.\n'
        '- В `outfit_text` перенеси базовую одежду (мундир, рубаха, юбка, брюки, обувь, чулки, пояса/украшения на одежде). '
        'Если в исходнике одежды нет — оставь `outfit_text` пустым.\n'
        '- В `gear` вынеси отдельно оружие и съёмное снаряжение (меч, копьё, лук, колчан, кинжалы, щит, '
        'доспех/панцирь или походный плащ поверх формы, если они упомянуты). Допустимые теги: '
        '`combat`, `training`, `stealth`, `travel`, `everyday`. Если ничего такого нет — верни `[]`.\n'
        '- Не выдумывай новых деталей, сохраняй все точные факты и формулировки исходного текста.\n'
        '- Тег наряда выбери по смыслу: `study` (форма академии/учёба), `combat` (доспех/боевой), `casual` (повседневное/город), '
        '`rest` (домашнее/отдых), `formal` (парадное/бал), `other` (иное).'
    )
    payload = {
        'character': actor_name,
        'source_description': raw_native_text,
    }
    resp = pipeline.dispatch_llm(
        'utility',
        {
            'messages': [
                {'role': 'system', 'content': system},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ],
            'temperature': 0.1,
        },
        purpose=f'Разделение внешности и одежды из AIR ({actor_name})',
    )
    parsed = _parse_json_obj(extract_assistant_content(resp))
    appearance = str(parsed.get('appearance') or '').strip()
    outfit_text = str(parsed.get('outfit_text') or '').strip()
    outfit_name = str(parsed.get('outfit_name') or '').strip() or 'Базовый (из AIR)'
    outfit_tag = str(parsed.get('outfit_tag') or 'other').strip().lower()
    if outfit_tag not in OUTFIT_TAGS:
        outfit_tag = 'other'
    raw_gear = parsed.get('gear') if isinstance(parsed.get('gear'), list) else []
    gear_with_equipped = [
        {**item, 'equipped': True}
        for item in raw_gear
        if isinstance(item, dict)
    ]
    return {
        'appearance': appearance or raw_native_text,
        'outfit': {
            'id': '',
            'name': outfit_name,
            'tag': outfit_tag,
            'text': outfit_text,
        } if outfit_text else None,
        'gear': normalize_gear(gear_with_equipped),
        'raw_source': raw_native_text,
    }


def clone_wardrobe_for_client(wardrobe: list[dict]) -> list[dict]:
    return [deepcopy(o) for o in normalize_wardrobe(wardrobe)]
