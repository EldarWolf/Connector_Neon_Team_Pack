"""Install the campaign lore pack as one child of a specified commit, after a fresh backup."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from ..campaign import load_campaign
from ..memory import CampaignView, active_commit, write_commit
from ..runtime import resolve_paths
from ..store import TreeStore
from .seed_backup import verified_seed_backup
from ..world.lore import add_articles, get_lore


def seed_lore(db_path: Path, campaign_dir: Path, *, expected: int) -> dict:
    campaign = load_campaign(campaign_dir)
    pack = json.loads((campaign_dir / 'lore.json').read_text(encoding='utf-8'))
    articles = pack['items']
    if not articles or campaign.id != pack['campaign_id'] or campaign.protagonist.id != pack['protagonist_id']:
        raise ValueError('Набор не соответствует кампании.')
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=rw', uri=True, isolation_level=None)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        if active_commit(db) != expected:
            raise ValueError('Изменилась активная точка.')
        tree = TreeStore(db)
        view = CampaignView(db, tree)
        before = view.state(expected)
        if before.get('protagonist_id') != campaign.protagonist.id:
            raise ValueError('В базе другой протагонист.')
        cards = view.cards(expected)
        for item in articles:
            if not item.get('id') or set(item.get('secret_factions', [])) - campaign.factions.keys():
                raise ValueError(f'Проверь ID и фракции статьи {item.get("title")}.')
            if (set(item.get('actors', [])) | set(item.get('secret_known_by', []))) - cards.keys():
                raise ValueError(f'Проверь персонажей статьи {item["title"]}.')
        if any(a['id'] in get_lore(before)['items'] for a in articles):
            raise ValueError('Набор уже загружен или ID занят.')
        target = verified_seed_backup(db_path, 'lore', expected, before)

        def mutate(state):
            add_articles(state, articles, source='seed')

        cid = write_commit(db, tree, mutate, expected=expected, origin='lore:seed:' + campaign.id)
        return {'parent': expected, 'commit_id': cid, 'added': len(articles), 'backup': str(target)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--campaign', required=True)
    parser.add_argument('--expected-commit', type=int, required=True)
    args = parser.parse_args()
    paths = resolve_paths(campaign_id=args.campaign)
    print(json.dumps(seed_lore(paths.db_path, paths.campaign_dir, expected=args.expected_commit), ensure_ascii=False))
