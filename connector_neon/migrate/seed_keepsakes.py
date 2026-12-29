"""Import verified narrative possessions in one backed-up, branch-local commit."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from ..campaign import load_campaign
from ..memory import CampaignView, active_commit, write_commit
from ..observe.ledger import TurnLedger
from ..runtime import resolve_paths
from ..store import TreeStore
from .seed_backup import verified_seed_backup
from ..world.keepsakes import actor_names, get_keepsakes, save_keepsake


def seed_keepsakes(db_path: Path, campaign_dir: Path, *, expected: int) -> dict:
    campaign = load_campaign(campaign_dir)
    pack = json.loads((campaign_dir / 'keepsakes.json').read_text(encoding='utf-8'))
    items = pack['items']
    if not items or campaign.id != pack['campaign_id'] or campaign.protagonist.id != pack['protagonist_id']:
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
        actors = actor_names(campaign, before, view.cards(expected))
        events = {e['id'] for e in view.events(expected) if not e.get('retired')}
        meta = before.get('review_meta') or {}
        statuses = TurnLedger(db).statuses(undo_calls=set(meta.get('undo_calls') or []))
        calls = {seq: key for seq, key in db.execute('SELECT seq, call_id FROM turn_log')
                 if statuses.get(key) == 'applied'}
        day = str((before.get('scene') or {}).get('clock') or '')[:10]
        # Validate and stage the entire pack in memory before opening a write transaction.
        staged = {'world_state': {'keepsakes': dict(get_keepsakes(before))}}
        for item in items:
            key = item.get('id')
            if not key or key in get_keepsakes(staged):
                raise ValueError('Набор уже загружен или ID занят.')
            if not item.get('source_events') or set(item['source_events']) - events:
                raise ValueError(f'Нет подтверждённых эпизодов для {key}.')
            for actor, belief in item.get('source_beliefs', {}).items():
                record = before.get('beliefs', {}).get(actor, {}).get(belief, {})
                if record.get('status') != 'active':
                    raise ValueError(f'Проверь источник {actor}/{belief} для {key}.')
            turns = item.get('source_turns') or []
            if set(turns) - calls.keys():
                raise ValueError(f'Проверь ходы для {key}.')
            save_keepsake(staged, item, source='seed', current_day=day, actor_ids=actors,
                          source_calls=[calls[seq] for seq in turns])
        target = verified_seed_backup(db_path, 'keepsakes', expected, before)

        def mutate(state):
            state['world_state']['keepsakes'] = get_keepsakes(staged)

        cid = write_commit(db, tree, mutate, expected=expected, origin='keepsakes:seed:' + campaign.id)
        return {'parent': expected, 'commit_id': cid, 'added': len(items), 'backup': str(target)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--campaign', required=True)
    parser.add_argument('--expected-commit', type=int, required=True)
    args = parser.parse_args()
    paths = resolve_paths(campaign_id=args.campaign)
    print(json.dumps(seed_keepsakes(paths.db_path, paths.campaign_dir, expected=args.expected_commit),
                     ensure_ascii=False))
