"""CLI entry point: python -m connector_neon.migrate --source <evo.sqlite3> --target <neon.sqlite3>"""
import argparse
import json
from pathlib import Path

from .from_evo import migrate_from_evo


def main() -> None:
    parser = argparse.ArgumentParser(description='Read-only migrator from Connector_Evo to Connector_Neon.')
    parser.add_argument('--source', required=True, help='Path to source Connector_Evo SQLite DB (opened read-only).')
    parser.add_argument('--target', required=True, help='Path to target Connector_Neon SQLite DB.')
    parser.add_argument('--protagonist', default='aiden', help='Protagonist actor ID.')
    parser.add_argument('--recent-calls', type=int, default=120, help='Recent calls to copy for TurnLedger.')
    args = parser.parse_args()
    target = Path(args.target)
    if target.exists():
        target.unlink()
    report = migrate_from_evo(
        args.source,
        target,
        protagonist_id=args.protagonist,
        recent_calls=args.recent_calls,
    )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
