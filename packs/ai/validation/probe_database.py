"""Verify disposable pg0 storage using the qualified Hindsight environment."""
import json
import os
import secrets
import socket
import subprocess
from contextlib import closing
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg2


def exercise(root):
    # No external DSN, existing cluster or operator home participates in this test.
    for key in list(os.environ):
        if key.startswith(("PG", "HINDSIGHT_")):
            del os.environ[key]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    password = secrets.token_hex(24)
    os.environ.update(HOME=str(root), USERPROFILE=str(root), PG0_HOME=str(root),
                      PG0_PASSWORD=password, PGPASSWORD=password, PGHOST="127.0.0.1",
                      PGPORT=port, PGUSER="postgres", PGCONNECT_TIMEOUT="5",
                      HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      HINDSIGHT_API_EMBEDDINGS_PROVIDER="tei",
                      HINDSIGHT_API_EMBEDDINGS_TEI_URL="http://127.0.0.1:1",
                      HINDSIGHT_API_RERANKER_PROVIDER="none")
    suffix = ".exe" if os.name == "nt" else ""
    binary = distribution("pg0-embedded").locate_file("pg0/bin/pg0" + suffix)

    def run(*args):
        # pg0 emits its temporary connection details on stdout.
        subprocess.run(args, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=60)

    try:
        run(binary, "start", "--name", "proof", "--port", port,
            "-c", "listen_addresses=127.0.0.1", "-c", "unix_socket_directories=")
        tools = next((root / "installation").glob("*/bin/pg_dump" + suffix)).parent
        return round_trip(root, port, tools, suffix, run)
    finally:
        run(binary, "stop", "--name", "proof")


def round_trip(root, port, tools, suffix, run):
    from hindsight_api.migrations import run_migrations

    with closing(psycopg2.connect(dbname="postgres")) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute("SHOW listen_addresses")
            if cursor.fetchone()[0] != "127.0.0.1":
                raise RuntimeError("Expected loopback only.")
            cursor.execute("CREATE ROLE reader NOLOGIN NOSUPERUSER")
            cursor.execute("CREATE DATABASE original")
            cursor.execute("CREATE DATABASE restored")

    run_migrations(f"postgresql://postgres@127.0.0.1:{port}/original")
    receipt = {}
    for database in ("original", "restored"):
        with closing(psycopg2.connect(dbname=database)) as db, db.cursor() as cursor:
            if database == "original":
                cursor.execute("SHOW server_version")
                receipt["postgres"] = cursor.fetchone()[0]
                cursor.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                receipt["pgvector"] = cursor.fetchone()[0]
                # Keep synthetic rows independent of the provider's private tables.
                cursor.execute("CREATE TABLE fixture (source text, locator text, embedding vector(3))")
                cursor.execute("INSERT INTO fixture VALUES ('fixture-B','page-8','[0,1,0]'),"
                               " ('fixture-A','page-7','[1,0,0]')")
                cursor.execute("GRANT SELECT ON fixture TO reader")
                db.commit()
            cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
            receipt["revision" if database == "original" else "restored_revision"] = cursor.fetchall()
            cursor.execute("SET ROLE reader")
            cursor.execute("SELECT has_table_privilege('fixture', 'INSERT')")
            if cursor.fetchone()[0]:
                raise RuntimeError("Fixture reader has write privileges.")
            cursor.execute("SELECT source, locator FROM fixture ORDER BY embedding <=> '[1,0,0]' LIMIT 1")
            receipt["nearest" if database == "original" else "restored"] = cursor.fetchone()
        if database == "original":
            backup = root / "fixture.dump"
            run(tools / ("pg_dump" + suffix), "-Fc", "-f", backup, "original")
            run(tools / ("pg_restore" + suffix), "--exit-on-error", "-d", "restored", backup)
    return receipt


def main():
    with TemporaryDirectory(prefix="bank-proof-") as directory:
        receipt = exercise(Path(directory).resolve())
    if receipt["nearest"] != receipt["restored"] or receipt["nearest"] != ("fixture-A", "page-7"):
        raise RuntimeError("Vector retrieval or restored source locator mismatch.")
    if receipt["revision"] != receipt["restored_revision"] or not receipt["revision"]:
        raise RuntimeError("Hindsight schema revision mismatch.")
    print(json.dumps({"database": "PASS", "backup_restore": "PASS",
                      "postgres": receipt["postgres"], "pgvector": receipt["pgvector"],
                      "revision": receipt["revision"], "bank_api": "NOT_CHECKED"}))


if __name__ == "__main__":
    main()
