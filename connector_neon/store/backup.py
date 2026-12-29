"""Safe online SQLite backup via the SQLite backup API."""
from pathlib import Path
import sqlite3


def backup_database(source: str | Path, target: str | Path, *, pages: int = 250) -> Path:
    source_path = Path(source)
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f'file:{source_path.as_posix()}?mode=ro', uri=True)
    dst = sqlite3.connect(target_path)
    try:
        src.backup(dst, pages=pages)
    finally:
        dst.close()
        src.close()
    return target_path
