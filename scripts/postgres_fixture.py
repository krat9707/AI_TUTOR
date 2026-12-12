"""Temporary PostgreSQL cluster shared by the database and browser rehearsals."""

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import URL


@contextmanager
def temporary_postgres():
    # libpq can inherit a host address or service independently of the URL.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    with patch.dict(os.environ, environment, clear=True), TemporaryDirectory(prefix="axiom-pg-", dir="/tmp") as tmp:
        directory = Path(tmp)
        data = directory / "data"
        user = "axiom_fixture"
        subprocess.run(["initdb", "-D", data, "-U", user, "--auth=trust",
                        "--encoding=UTF8", "--no-locale", "--no-sync"],
                       check=True, stdout=subprocess.DEVNULL)
        # The temporary directory is owner-only. The cluster has no TCP listener.
        with (data / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{directory}'\nport = 5432\n")
        control = ["pg_ctl", "-D", data, "-w"]
        subprocess.run([*control, "-l", directory / "postgres.log", "start"], check=True)
        try:
            yield directory, URL.create("postgresql+psycopg", username=user, database="postgres",
                                        query={"host": str(directory), "port": "5432"})
        finally:
            subprocess.run([*control, "-m", "fast", "stop"], check=True)
