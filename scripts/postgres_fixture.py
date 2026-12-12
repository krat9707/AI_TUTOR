"""Temporary PostgreSQL cluster shared by the database and browser rehearsals."""

import os
import secrets
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import URL


@contextmanager
def temporary_postgres(*, tls=None):
    # libpq can inherit a host address or service independently of the URL.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    with patch.dict(os.environ, environment, clear=True), TemporaryDirectory(prefix="axiom-pg-", dir="/tmp") as tmp:
        directory = Path(tmp)
        data = directory / "data"
        user = "axiom_fixture"
        initdb = ["initdb", "-D", data, "-U", user, "--auth-local=trust", "--encoding=UTF8", "--no-locale", "--no-sync"]
        port = 5432
        server_settings = [f"unix_socket_directories = '{directory}'", "listen_addresses = ''"]
        url = URL.create("postgresql+psycopg", username=user, database="postgres",
                         query={"host": str(directory), "port": str(port)})
        if tls:
            cert, key = tls
            password = secrets.token_urlsafe(32)
            password_file = directory / "password"
            password_file.write_text(password + "\n", encoding="ascii")
            initdb.extend(["--auth-host=scram-sha-256", "--pwfile", password_file])
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            server_settings.extend(["listen_addresses = '127.0.0.1'", "ssl = on",
                                    f"ssl_cert_file = '{cert}'", f"ssl_key_file = '{key}'"])
            url = url.set(password=password, host="127.0.0.1", port=port,
                          query={"sslmode": "verify-full", "sslrootcert": str(cert)})
        else:
            initdb.append("--auth-host=reject")
        subprocess.run(initdb, check=True, stdout=subprocess.DEVNULL)
        if tls:
            password_file.unlink()
            (data / "pg_hba.conf").write_text("local all all trust\nhostssl all all 127.0.0.1/32 scram-sha-256\n",
                                             encoding="ascii")
        with (data / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write("\n" + "\n".join([*server_settings, f"port = {port}"]) + "\n")
        control = ["pg_ctl", "-D", data, "-w"]
        log = directory / "postgres.log"
        try:
            subprocess.run([*control, "-l", log, "start"], check=True)
        except subprocess.CalledProcessError as error:
            raise RuntimeError(log.read_text(encoding="utf-8")) from error
        try:
            yield directory, url
        finally:
            subprocess.run([*control, "-m", "fast", "stop"], check=True)
