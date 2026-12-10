"""Explicit schema-management CLI. Run against a backup or fresh database first."""

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from ..database import Database, database_url
from . import schema_version, upgrade_database
from .transfer import copy_sqlite


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "upgrade", "copy-sqlite"))
    parser.add_argument("--source", type=Path, help="Existing SQLite file for copy-sqlite")
    args = parser.parse_args()
    load_dotenv()
    root = Path(__file__).resolve().parents[2]
    if args.action == "copy-sqlite" and (not args.source or not os.getenv("DATABASE_URL")):
        parser.error("copy-sqlite requires --source and an explicit DATABASE_URL target")
    url = database_url(os.getenv("DATABASE_URL"), root / "instance" / "axiom.db")
    if os.getenv("AXIOM_ENV", "development").lower() == "production" and (url.get_backend_name() != "postgresql" or url.query.get("sslmode") != "verify-full"):
        parser.error("Production requires PostgreSQL with sslmode=verify-full")
    if args.action == "upgrade" and url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    database = Database(url)
    try:
        if args.action == "copy-sqlite":
            counts = copy_sqlite(args.source, database)
            print("Verified rows copied:", counts)
        else:
            version = upgrade_database(database.engine) if args.action == "upgrade" else schema_version(database.engine)
            print(f"Schema version: {version}")
    finally:
        database.close()


if __name__ == "__main__":
    main()
