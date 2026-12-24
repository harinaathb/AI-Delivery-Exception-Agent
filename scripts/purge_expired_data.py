"""Purge old chat messages (data retention).

Dry run by default. Add ``--apply`` to delete. Uses ``DATABASE_URL`` and
``DATA_RETENTION_DAYS`` (default 90) from the environment.

    python scripts/purge_expired_data.py
    python scripts/purge_expired_data.py --days 30 --apply
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from app.config import Settings  # noqa: E402
from app.db import create_engine_and_session  # noqa: E402
from app.services.retention import purge_old_messages  # noqa: E402


async def main() -> None:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=settings.data_retention_days)
    parser.add_argument("--apply", action="store_true", help="delete rows (default is a dry run)")
    args = parser.parse_args()
    engine, factory = create_engine_and_session(settings)
    try:
        result = await purge_old_messages(factory, days=args.days, apply=args.apply)
    finally:
        await engine.dispose()
    print(json.dumps(result, indent=2))
    if not args.apply:
        print("Dry run only. Add --apply to delete these messages.")


if __name__ == "__main__":
    asyncio.run(main())
