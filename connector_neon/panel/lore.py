"""Panel operations for the world codex. Preview/AI calls run outside the DB lock."""
from dataclasses import asdict

from ..director.ensemble import detect_scene_tags
from ..memory import active_commit, write_commit
from ..review.lore_assistant import draft_articles
from ..world.lore import (
    CATEGORIES, add_articles, get_lore, normalize_article, save_lore, select_lore, string_list,
)


def catalog(pipeline):
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        lore = get_lore(pipeline.view.state(cid))
    return {**lore, 'commit_id': cid, 'categories': CATEGORIES, 'factions': pipeline.campaign.factions}


def _preview_or_draft(pipeline, op, body):
    with pipeline.db_lock:
        cid = active_commit(pipeline.db)
        state = pipeline.view.state(cid)
        cards = pipeline.view.cards(cid)
    campaign = pipeline.campaign
    if op == 'preview':
        history = body.get('history') or []
        if not isinstance(history, list):
            raise ValueError('История должна быть списком ходов.')
        place = str(body.get('place_key') or '')
        action = str(body.get('player_action') or '')
        result = select_lore(
            state=state, campaign=campaign, cards=cards, present_actors=string_list(body.get('present_actors')),
            player_action=action, history=history, place_key=place,
            scene_tags=detect_scene_tags(place, action, history),
            semantic=pipeline.semantic, selector=pipeline.select_lore_ids,
        )
        return {'commit_id': cid, **asdict(result)}
    sheets = (state.get('characters') or {}).get('sheets') or {}
    actors = {aid: (cards.get(aid) or {}).get('name') or (sheets.get(aid) or {}).get('name') or aid
              for aid in sorted(set(cards) | set(sheets)) if aid != campaign.protagonist.id}
    articles = draft_articles(
        pipeline, mode=body.get('mode'), text=body.get('text'), actors=actors,
        titles=[a['title'] for a in get_lore(state)['items'].values()],
    )
    return {'commit_id': cid, 'drafts': articles}


def handle_lore(pipeline, op, body):
    try:
        if op in ('preview', 'draft'):
            return 200, _preview_or_draft(pipeline, op, body)
        if op not in ('settings', 'save', 'delete', 'accept'):
            return 404, {'error': 'Неизвестная операция с лором.'}
        ids = []

        def mutate(state):
            lore = get_lore(state)
            items = lore['items']
            if op == 'settings':
                if not isinstance(body.get('settings'), dict):
                    raise ValueError('Нужны настройки.')
                lore['settings'].update(body['settings'])
            elif op == 'delete':
                key = str(body.get('id') or '')
                if key not in items:
                    raise ValueError('Статья не найдена.')
                del items[key]
            elif op == 'accept':
                source = body.get('source')
                articles = body.get('articles')
                if source not in ('import', 'ai_draft') or not isinstance(articles, list) or not articles:
                    raise ValueError('Выбери статьи для сохранения.')
                ids.extend(add_articles(state, articles, source=source))
                return
            else:
                article = body.get('item')
                if not isinstance(article, dict):
                    raise ValueError('Нужна статья.')
                key = str(article.get('id') or '')
                if not key:
                    ids.extend(add_articles(state, [article], source='manual'))
                    return
                if key not in items:
                    raise ValueError('Статья не найдена.')
                old = items[key]
                updated = normalize_article({**old, **article}, source=old['source'], article_id=key)
                if any(k != key and a['title'].casefold() == updated['title'].casefold() for k, a in items.items()):
                    raise ValueError('Статья с таким названием уже есть.')
                items[key] = {**old, **updated}
                ids.append(key)
            save_lore(state, lore)

        expected = body.get('expected_commit')
        with pipeline.db_lock:
            if expected is not None and expected != active_commit(pipeline.db):
                return 409, {'error': 'Память изменилась. Обнови вкладку и сверь правки.'}
            cid = write_commit(pipeline.db, pipeline.tree, mutate, origin='panel:lore:' + op, expected=expected)
        return 200, {'status': 'saved', 'commit_id': cid, 'ids': ids}
    except (ValueError, TypeError) as exc:
        return 400, {'error': str(exc)}
