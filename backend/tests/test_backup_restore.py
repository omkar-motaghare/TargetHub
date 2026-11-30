import hashlib
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def run(script: str, env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPTS / script), *args], env=env, capture_output=True, text=True
    )


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "hub.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("create table targets (name text)")
        conn.execute("insert into targets values ('board-1')")
    env = {"PATH": "/usr/bin:/bin", "DATABASE_URL": f"sqlite:///{path}"}
    return path, env


def names(path: Path) -> list[str]:
    with sqlite3.connect(path) as conn:
        return [row[0] for row in conn.execute("select name from targets order by name")]


def test_sqlite_backup_restore_round_trip(database, tmp_path):
    path, env = database
    out = tmp_path / "backups"
    backup = run("backup.sh", env, str(out))
    assert backup.returncode == 0, backup.stderr
    file = Path(backup.stdout.strip())
    assert file.exists() and oct(file.stat().st_mode & 0o777) == "0o600"

    with sqlite3.connect(path) as conn:
        conn.execute("insert into targets values ('board-2')")
        conn.execute("delete from targets where name = 'board-1'")
    assert names(path) == ["board-2"]

    restore = run("restore.sh", env, "--yes", str(file))
    assert restore.returncode == 0, restore.stderr
    assert names(path) == ["board-1"]
    assert names(Path(f"{path}.pre-restore")) == ["board-2"]


def test_restore_requires_confirmation_and_valid_checksum(database, tmp_path):
    path, env = database
    backup = run("backup.sh", env, str(tmp_path / "b"))
    file = Path(backup.stdout.strip())

    assert run("restore.sh", env, str(file)).returncode == 2

    file.write_bytes(file.read_bytes() + b"corrupt")
    corrupted = run("restore.sh", env, "--yes", str(file))
    assert corrupted.returncode == 1
    assert "checksum mismatch" in corrupted.stderr
    assert names(path) == ["board-1"]


def test_unsupported_database_url_is_rejected(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "DATABASE_URL": "mysql://x/y"}
    assert run("backup.sh", env, str(tmp_path)).returncode == 1


def test_sqlite_restore_rejects_integrity_failure_even_with_valid_checksum(database, tmp_path):
    path, env = database
    backup = run("backup.sh", env, str(tmp_path / "backups"))
    file = Path(backup.stdout.strip())
    file.write_bytes(b"not a sqlite database")
    (file.with_suffix(f"{file.suffix}.sha256")).write_text(
        f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n"
    )

    result = run("restore.sh", env, "--yes", str(file))
    assert result.returncode != 0
    assert "invalid SQLite backup" in result.stderr
    assert names(path) == ["board-1"]


@pytest.fixture
def postgres_fakes(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "postgres.log"
    pg_dump = bin_dir / "pg_dump"
    pg_dump.write_text(
        """#!/usr/bin/env bash
printf 'pg_dump %s\n' "$*" >>"$POSTGRES_LOG"
for arg in "$@"; do
  case "$arg" in --file=*) printf 'fake-archive' >"${arg#--file=}";; esac
done
"""
    )
    pg_restore = bin_dir / "pg_restore"
    pg_restore.write_text(
        """#!/usr/bin/env bash
printf 'pg_restore %s\n' "$*" >>"$POSTGRES_LOG"
if [[ " $* " == *" --list "* ]]; then
  grep -q fake-archive "${@: -1}" 2>/dev/null
fi
"""
    )
    pg_dump.chmod(0o755)
    pg_restore.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "POSTGRES_LOG": str(log),
        "DATABASE_URL": "postgresql://targethub:secret@localhost/targethub",
    }
    return env, log


def test_postgres_backup_and_restore_preflight_archive(postgres_fakes, tmp_path):
    env, log = postgres_fakes
    backup = run("backup.sh", env, str(tmp_path / "backups"))
    assert backup.returncode == 0, backup.stderr
    file = Path(backup.stdout.strip())

    restored = run("restore.sh", env, "--yes", str(file))
    assert restored.returncode == 0, restored.stderr
    calls = log.read_text()
    assert "pg_restore --list" in calls
    assert "--clean --if-exists --no-owner --single-transaction --exit-on-error" in calls


@pytest.mark.skipif(
    not os.environ.get("TARGETHUB_TEST_POSTGRES_URL"),
    reason="set TARGETHUB_TEST_POSTGRES_URL to exercise a live PostgreSQL round trip",
)
def test_postgres_backup_restore_live(tmp_path):
    psycopg = pytest.importorskip("psycopg")
    url = os.environ["TARGETHUB_TEST_POSTGRES_URL"]
    with psycopg.connect(url, autocommit=True) as conn:
        with conn.cursor() as cursor:
            cursor.execute("drop table if exists targethub_backup_probe")
            cursor.execute("create table targethub_backup_probe (name text not null)")
            cursor.execute("insert into targethub_backup_probe values ('before')")

    env = {**os.environ, "DATABASE_URL": url}
    backup = run("backup.sh", env, str(tmp_path / "backups"))
    assert backup.returncode == 0, backup.stderr

    with psycopg.connect(url, autocommit=True) as conn:
        with conn.cursor() as cursor:
            cursor.execute("delete from targethub_backup_probe")
            cursor.execute("insert into targethub_backup_probe values ('after')")

    restore = run("restore.sh", env, "--yes", backup.stdout.strip())
    assert restore.returncode == 0, restore.stderr
    with psycopg.connect(url) as conn:
        with conn.cursor() as cursor:
            cursor.execute("select name from targethub_backup_probe")
            assert cursor.fetchall() == [("before",)]
