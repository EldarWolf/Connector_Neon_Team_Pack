"""World lore lives in the campaign snapshot. Only public fields participate in search."""
from dataclasses import dataclass, field
import sqlite3
import uuid

from ..memory.model import LORE_DEFAULTS, utc_now
from ..names import compile_phrase

CATEGORIES = {
    'geography': 'География', 'factions': 'Фракции', 'history': 'История',
    'magic_crests': 'Магия и Знаки', 'organizations': 'Организации',
    'customs': 'Обычаи', 'other': 'Прочее',
}
HEADER = '[ЛОР МИРА (СПРАВКА ПО ТЕМЕ СЦЕНЫ)]'
GM_ONLY = '[ТОЛЬКО ДЛЯ ВЕДУЩЕГО — ПРИСУТСТВУЮЩИЕ NPC ЭТОГО НЕ ЗНАЮТ]'
LIST_FIELDS = ('aliases', 'locations', 'actors', 'secret_known_by', 'secret_factions')


def get_lore(state: dict) -> dict:
    """Read legacy snapshots without writing a migration commit or mutating cached nodes."""
    raw = (state.get('world_state') or {}).get('lore') or {}
    return {'settings': {**LORE_DEFAULTS, **(raw.get('settings') or {})},
            'items': dict(raw.get('items') or {})}


def string_list(value) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
        raise ValueError('Ожидался список строк.')
    return list(dict.fromkeys(s.strip() for s in value if s.strip()))


def normalize_article(raw: dict, *, source: str, article_id: str = '') -> dict:
    if not isinstance(raw, dict):
        raise ValueError('Ожидалась статья.')
    item = {'id': article_id or 'lore_' + uuid.uuid4().hex[:16], 'source': source, 'updated_at': utc_now()}
    for key in ('title', 'public_text', 'secret_text'):
        text = raw.get(key) or ''
        if not isinstance(text, str):
            raise ValueError('Название и оба слоя статьи должны быть текстом.')
        item[key] = text.strip()
    if not item['title'] or not item['public_text']:
        raise ValueError('Нужны название и общеизвестный текст статьи.')
    if len(item['title']) > 200 or '\n' in item['title']:
        raise ValueError('Название должно занимать одну строку до 200 символов.')
    item['category'] = raw.get('category') or 'other'
    item['secret_mode'] = raw.get('secret_mode') or 'known_only'
    if item['category'] not in CATEGORIES or item['secret_mode'] not in ('known_only', 'gm_only'):
        raise ValueError('Проверь категорию и режим доступа к тайне.')
    for key in LIST_FIELDS:
        item[key] = string_list(raw.get(key))
    for key, default in (('enabled', True), ('always_on', False)):
        value = raw.get(key, default)
        if not isinstance(value, bool):
            raise ValueError('Флаги статьи должны быть логическими значениями.')
        item[key] = value
    return item


def _public(item: dict) -> str:
    return f"\n\n• {item['title']}\n{item['public_text']}"


def save_lore(state: dict, lore: dict) -> None:
    """Check that all pinned public entries fit, even after a settings change."""
    cfg = lore['settings']
    if (set(cfg) != set(LORE_DEFAULTS)
            or not all(isinstance(cfg[k], bool) for k in ('enabled', 'use_llm_selector'))
            or type(cfg['max_entries']) is not int or not 1 <= cfg['max_entries'] <= 12
            or type(cfg['max_chars']) is not int or not 1 <= cfg['max_chars'] <= 32000
            or type(cfg['min_score']) not in (int, float) or not 0 <= cfg['min_score'] <= 1):
        raise ValueError('Допустимо 1–12 статей, 1–32000 символов и порог от 0 до 1.')
    pinned = [a for a in lore['items'].values() if a['enabled'] and a['always_on']]
    if pinned and (len(pinned) > cfg['max_entries']
                   or len(HEADER) + sum(len(_public(a)) for a in pinned) > cfg['max_chars']):
        raise ValueError('Закреплённые статьи не помещаются. Увеличь лимиты или сними закрепление.')
    state.setdefault('world_state', {})['lore'] = lore


def add_articles(state: dict, articles: list[dict], *, source: str, source_calls=None) -> list[str]:
    """Append approved drafts, never overwrite by a model-supplied ID."""
    lore = get_lore(state)
    titles = {a['title'].casefold() for a in lore['items'].values()}
    added = []
    for raw in articles:
        seed_id = raw.get('id', '') if source == 'seed' else ''
        item = normalize_article(raw, source=source, article_id=seed_id)
        if item['id'] in lore['items'] or item['title'].casefold() in titles:
            raise ValueError(f'В лоре уже есть статья «{item["title"]}».')
        if source == 'review':
            item['source_calls'] = list(source_calls or [])
            item['evidence'] = str(raw.get('evidence') or '')
        lore['items'][item['id']] = item
        titles.add(item['title'].casefold())
        added.append(item['id'])
    save_lore(state, lore)
    return added


def _members(present, cards, sheets, campaign):
    members = {}
    for aid in present:
        if not aid or aid == campaign.protagonist.id:
            continue
        card = cards.get(aid) or {}
        sheet = sheets.get(aid) or {}
        base = campaign.cast_catalog.get(aid) or {}
        # A current group overrides the campaign default, even if it is unclassified.
        group = (card.get('group') or card.get('faction') or sheet.get('faction')
                 or sheet.get('group') or base.get('group') or base.get('faction'))
        name = card.get('name') or sheet.get('name') or base.get('name') or aid
        members[aid] = (name, group if group in campaign.factions else None)
    return members


def _secret(item, members):
    if not item.get('secret_text'):
        return '', []
    if item.get('secret_mode') == 'gm_only':
        return f"\n{GM_ONLY} Не раскрывай в репликах и действиях NPC.\n{item['secret_text']}", []
    if item.get('secret_mode', 'known_only') != 'known_only':
        return '', []
    knowers = [aid for aid, (_, group) in members.items()
               if aid in (item.get('secret_known_by') or [])
               or (group and group in (item.get('secret_factions') or []))]
    if not knowers:
        return '', []
    names = ', '.join(f'{members[aid][0]} ({aid})' for aid in knowers)
    return (f"\n[ТАЙНА — ИЗ ПРИСУТСТВУЮЩИХ ЗНАЮТ ТОЛЬКО {names}. "
            f"Остальным не приписывай это знание.]\n{item['secret_text']}"), knowers


@dataclass
class LoreSelection:
    text: str = ''
    public_text: str = ''
    selected: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    selector: str = 'off'
    semantic: bool = False


def select_lore(*, state, campaign, cards, present_actors, player_action, history,
                place_key, scene_tags, semantic=None, selector=None) -> LoreSelection:
    result = LoreSelection()
    lore = get_lore(state)
    cfg = lore['settings']
    if not cfg['enabled']:
        return result
    items = {k: v for k, v in lore['items'].items() if v.get('enabled', True)}
    if not items:
        return result
    sheets = (state.get('characters') or {}).get('sheets') or {}
    members = _members(present_actors, cards, sheets, campaign)
    turns = [str(h.get('story') or '')[-800:] if isinstance(h, dict) else str(h)[-800:]
             for h in history[-2:]]
    recent = '\n'.join(turns)
    action = player_action.casefold().replace('ё', 'е')
    context = recent.casefold().replace('ё', 'е')
    place_norm = place_key.casefold().replace('ё', 'е')
    # Ancestors repeat the setting name on every turn. Match bindings against
    # the full path, but only embed the current room and recent scene.
    details = [' '.join(scene_tags)[:80], ', '.join(str(m[0]) for m in members.values())[:140]]
    scene = '\n'.join([place_key.split('->')[-1].strip(), *details, *(t[-400:] for t in turns)]).strip()
    query = '\n'.join([player_action[:500], place_key, *details, recent]).strip()
    scores = {}
    if semantic and query:
        docs = {key: '\n'.join([a['title'], ', '.join(a.get('aliases') or []), a['public_text']])
                for key, a in items.items()}
        try:
            scores = semantic.score_texts(player_action or scene, docs, context=scene if player_action else '')
            result.semantic = bool(scores)
        except (OSError, sqlite3.Error):
            pass  # An unavailable local cache must not break lexical search.
    ranked = []
    actor_soft_floor = max(0.20, cfg['min_score'] - 0.12)
    for key, item in items.items():
        terms = [item['title'], *(item.get('aliases') or [])]
        score = 0.0
        triggers = []
        if item.get('always_on'):
            triggers.append('always_on')
        for label, corpus, weight in (('keyword', action, 1.0), ('history', context, 0.65)):
            if corpus and any(compile_phrase(t).search(corpus) for t in terms if t.strip()):
                score += weight
                triggers.append(label)
        location = any(loc.casefold().replace('ё', 'е') in place_norm for loc in item.get('locations') or [] if loc)
        if location:
            score += 0.35
            triggers.append('location')
        similarity = scores.get(key, 0)
        if similarity > 0 and similarity >= cfg['min_score']:
            score += similarity
            triggers.append('MiniLM')
        # Actor binding acts as a contextual boost (not an unconditional trigger that fills all slots during tea chat).
        actor = bool(members.keys() & set(item.get('actors') or []))
        if actor and (triggers or (similarity > 0 and similarity >= actor_soft_floor)):
            if not triggers:
                score += similarity
                triggers.append('MiniLM')
            if not location:
                score += 0.25
            triggers.append('actor')
        if triggers:
            ranked.append({'id': key, 'title': item['title'], 'triggers': triggers,
                           'score': round(score, 4), 'similarity': similarity})
    ranked.sort(key=lambda hit: ('always_on' not in hit['triggers'], -hit['score'], hit['id']))
    limit = cfg['max_entries']
    pinned = [h for h in ranked if 'always_on' in h['triggers']]
    if cfg['use_llm_selector'] and selector and len(ranked) > limit > len(pinned):
        pool = {h['id']: h for h in ranked[len(pinned):len(pinned) + 12]}
        catalog = [{'id': key, 'title': hit['title'], 'text': items[key]['public_text'][:240]}
                   for key, hit in pool.items()]
        try:
            picks = selector(query, catalog, limit - len(pinned))
            if not isinstance(picks, list) or any(not isinstance(k, str) or k not in pool for k in picks):
                raise ValueError('Invalid selector response')
            chosen = [pool[k] for k in dict.fromkeys(picks)]
            for hit in chosen:
                hit['triggers'].append('selector')
            ranked = pinned + chosen
            result.selector = 'used'
        except Exception:
            result.selector = 'fallback'

    remaining = cfg['max_chars'] - len(HEADER)
    reserved = sum(len(_public(items[h['id']])) for h in pinned)
    blocks = []
    for hit in ranked:
        if len(blocks) == limit:
            break
        item = items[hit['id']]
        public = _public(item)
        if item.get('always_on'):
            reserved -= len(public)
        if len(public) > remaining:
            result.skipped.append(hit['id'])
            continue
        remaining -= len(public)
        secret, knowers = _secret(item, members)
        over_budget = bool(secret) and len(secret) > remaining - reserved
        if over_budget:
            secret = ''
        remaining -= len(secret)
        blocks.append(public + secret)
        result.selected.append({**hit, 'secret_included': bool(secret),
                                'secret_mode': item.get('secret_mode') if secret else None,
                                'secret_budget_skipped': over_budget, 'known_by': knowers if secret else []})
    if blocks:
        result.text = HEADER + ''.join(blocks)
        result.public_text = HEADER + ''.join(_public(items[h['id']]) for h in result.selected)
    return result
