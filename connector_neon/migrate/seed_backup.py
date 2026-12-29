"""Make a restorable copy of the exact campaign snapshot before installing a pack."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from ..memory import CampaignView, active_commit
from ..store import TreeStore, backup_database


def verified_seed_backup(db_path: Path, kind: str, expected: int, state: dict) -> Path:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    target = db_path.parent / 'backups' / f'neon_pre_{kind}_{expected}_{stamp}.sqlite3'
    backup_database(db_path, target)
    with closing(sqlite3.connect(target.resolve().as_uri() + '?mode=ro', uri=True)) as snapshot:
        if (snapshot.execute('PRAGMA integrity_check').fetchone() != ('ok',)
                or active_commit(snapshot) != expected
                or CampaignView(snapshot, TreeStore(snapshot)).state(expected) != state):
            raise RuntimeError('Проверка резервной копии не пройдена.')
    return target
