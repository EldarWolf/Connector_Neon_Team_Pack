"""Install evidenced clocks on the matching campaign day after verifying a new SQLite backup."""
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
from ..world.clocks import clock_store, edit_clock, extract_clocks


def seed_clocks(db_path: Path, campaign_dir: Path, *, expected: int) -> dict:
    campaign = load_campaign(campaign_dir)
    pack = json.loads((campaign_dir / 'world_clocks.json').read_text(encoding='utf-8'))
    if campaign.id != pack['campaign_id'] or campaign.protagonist.id != pack['protagonist_id'] or not pack['items']:
        raise ValueError('Набор не соответствует кампании.')
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=rw', uri=True, isolation_level=None)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        if active_commit(db) != expected:
            raise ValueError('Изменилась активная точка.')
        tree = TreeStore(db)
        view = CampaignView(db, tree)
        before = view.state(expected)
        day = before.get('scene', {}).get('clock', '')[:10]
        if day != pack['day'] or before.get('protagonist_id') != campaign.protagonist.id:
            raise ValueError('Проверь дату и протагониста.')
        events = {e['id'] for e in view.events(expected)}
        staged = {'world_state': before['world_state']}
        existing = extract_clocks(before)
        titles = {c['title'].casefold() for c in existing.values()}
        for entry in pack['items']:
            key = entry['id']
            if key in existing or key in clock_store(staged) or entry['title'].casefold() in titles:
                raise ValueError('Такие часы уже существуют.')
            titles.add(entry['title'].casefold())
            if not entry.get('source_events') or set(entry['source_events']) - events:
                raise ValueError(f'Проверь эпизоды для {key}.')
            for actor, belief in entry.get('source_beliefs', {}).items():
                if before['beliefs'].get(actor, {}).get(belief, {}).get('status') != 'active':
                    raise ValueError(f'Проверь источник {actor}/{belief}.')
            edit_clock(staged, entry, day, leap_years=campaign.calendar.leap_years)
            clock_store(staged)[key].update(source='seed', source_events=entry['source_events'],
                                            source_beliefs=entry.get('source_beliefs', {}))
        target = verified_seed_backup(db_path, 'clocks', expected, before)

        def mutate(state):
            clock_store(state).update(clock_store(staged))

        cid = write_commit(db, tree, mutate, expected=expected, origin='clocks:seed:' + campaign.id)
        return {'parent': expected, 'commit_id': cid, 'added': len(pack['items']), 'backup': str(target)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--campaign', required=True)
    parser.add_argument('--expected-commit', type=int, required=True)
    args = parser.parse_args()
    paths = resolve_paths(campaign_id=args.campaign)
    print(json.dumps(seed_clocks(paths.db_path, paths.campaign_dir, expected=args.expected_commit), ensure_ascii=False))
