"""spec §3.1, §3.2, §3.4와 §1: DB 골격, 백업, kb-data 초기화."""
import datetime
import os
import sqlite3
import subprocess
import sys
import time

import pytest

import db.backup
from common.config import load_config
from common.meta import Meta
from conftest import REPO, run_cli
from db.backup import BackupError, run_backup
from db.connection import attach, connect
from db.schema import init_cases_db, init_search_db
from scripts.init_kb_data import init_kb_data

NOW = datetime.datetime(2026, 12, 25, 3, 0, 0)


def add_rows(connection, count, start=0):
    for i in range(start, start + count):
        connection.execute("INSERT INTO cases(origin, title) VALUES ('log', ?)", (f"case {i}",))
        connection.execute("INSERT INTO log_analyses(request_id) VALUES (?)", (f"req-{i}",))
    connection.commit()


@pytest.fixture
def cases_db(tmp_path):
    path = tmp_path / "data" / "cases.db"
    connection = init_cases_db(path)
    add_rows(connection, 3)
    connection.close()
    return path


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "backup"
    path.mkdir()
    return path


def count(path, table):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        connection.close()


def test_schema_tables_and_pragmas(tmp_path):
    cases = init_cases_db(tmp_path / "cases.db")
    search = init_search_db(tmp_path / "search.db")
    names = lambda c: {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert names(cases) == {"cases", "case_sources", "log_analyses"}
    assert {"issues", "changes", "commits", "commit_files", "issue_links", "sync_state",
            "case_checks", "identifiers", "sections"} <= names(search)
    assert {"merge_sha", "is_revert", "reverted"} <= {r[1] for r in search.execute("PRAGMA table_info(changes)")}
    assert [cases.execute(f"PRAGMA {p}").fetchone()[0]
            for p in ("journal_mode", "busy_timeout", "foreign_keys")] == ["wal", 5000, 1]
    init_cases_db(tmp_path / "cases.db")  # 다시 불러도 실패하지 않는다
    attach(search, tmp_path / "cases.db", "cases_db")
    assert search.execute("SELECT COUNT(*) FROM cases_db.cases").fetchone()[0] == 0


def test_case_sources_key_is_ref_and_role(tmp_path):
    cases = init_cases_db(tmp_path / "cases.db")
    cases.execute("INSERT INTO cases(id, origin, title) VALUES (1, 'jira', 'a'), (2, 'jira', 'b')")
    insert = "INSERT INTO case_sources(ref, case_id, role) VALUES ('PROJ-1', ?, ?)"
    cases.execute(insert, (1, "origin"))
    cases.execute(insert, (2, "duplicate"))
    with pytest.raises(sqlite3.IntegrityError):
        cases.execute(insert, (2, "origin"))
    with pytest.raises(sqlite3.IntegrityError):  # foreign_keys=ON
        cases.execute("INSERT INTO case_sources(ref, case_id, role) VALUES ('PROJ-2', 99, 'origin')")


def test_backup_copies_wal_contents_as_single_file(cases_db, target):
    writer = connect(cases_db)
    add_rows(writer, 2, start=100)  # WAL에만 있을 수 있는 최신 행
    result = run_backup(cases_db, target, 30, now=NOW)
    writer.close()
    assert result.name == "cases-20261225-030000.db"
    assert [p.name for p in target.iterdir()] == [result.name]
    assert count(result, "cases") == 5 and count(result, "log_analyses") == 5


WRITER = """
import sys, time
from db.connection import connect
c = connect(sys.argv[1])
i = 0
while True:
    c.execute("INSERT INTO cases(origin, title) VALUES ('log', 'w')")
    c.execute("INSERT INTO log_analyses(request_id) VALUES (?)", (f"w-{i}",))
    c.commit()
    if i == 0: print("writing", flush=True)
    i += 1
    time.sleep(0.001)
"""


def test_backup_succeeds_while_another_process_writes(cases_db, target):
    writer = subprocess.Popen([sys.executable, "-c", WRITER, str(cases_db)], cwd=REPO,
                              stdout=subprocess.PIPE, text=True)
    try:
        assert writer.stdout.readline().strip() == "writing"
        start = count(cases_db, "cases")
        for i in range(10):
            result = run_backup(cases_db, target, 30, now=NOW + datetime.timedelta(seconds=i))
            assert start <= count(result, "cases") <= count(cases_db, "cases")
            time.sleep(0.01)
        assert writer.poll() is None and count(cases_db, "cases") > start  # 쓰기는 계속됐다
    finally:
        writer.kill()
        writer.wait()


def test_backup_does_not_create_missing_target(cases_db, tmp_path):
    with pytest.raises(BackupError):
        run_backup(cases_db, tmp_path / "not-mounted", 30)
    assert not (tmp_path / "not-mounted").exists()


def test_backup_does_not_create_missing_source(tmp_path, target):
    with pytest.raises(BackupError):
        run_backup(tmp_path / "cases.db", target, 30)
    assert not (tmp_path / "cases.db").exists() and not list(target.iterdir())


def old_backup(target, name="cases-20200101-000000.db"):
    path = target / name
    path.write_bytes(b"old")
    return path


@pytest.mark.parametrize("failure", ["rows_lost", "copy_error", "corrupt_copy"])
def test_failed_verification_keeps_old_backups_and_removes_tmp(cases_db, target, monkeypatch, failure):
    old = old_backup(target)
    real_copy = db.backup._copy

    def broken(source, tmp):
        if failure == "copy_error":
            tmp.write_bytes(b"partial")
            raise sqlite3.OperationalError("disk I/O error")
        real_copy(source, tmp)
        if failure == "corrupt_copy":
            tmp.write_bytes(b"not a database" * 100)
            return
        copy = sqlite3.connect(tmp)
        copy.execute("DELETE FROM log_analyses")
        copy.commit()
        copy.close()

    monkeypatch.setattr(db.backup, "_copy", broken)
    with pytest.raises(BackupError):
        run_backup(cases_db, target, 30, now=NOW)
    assert [p.name for p in target.iterdir()] == [old.name]


def test_prune_removes_only_expired_backups(cases_db, target):
    expired = old_backup(target, "cases-20261124-030000.db")   # 31일 전
    kept = old_backup(target, "cases-20261125-030000.db")      # 30일 전
    unrelated = old_backup(target, "cases-manual.db")
    result = run_backup(cases_db, target, 30, now=NOW)
    assert not expired.exists()
    assert kept.exists() and unrelated.exists() and result.exists()


def test_backup_cli(config_file, tmp_path, target):
    path = config_file()
    failed = run_cli("db.backup", "--config", str(path))       # cases.db가 아직 없음
    assert failed.returncode == 1 and "백업 실패" in failed.stderr
    init_cases_db(tmp_path / "data" / "cases.db").close()
    done = run_cli("db.backup", "--config", str(path))
    assert done.returncode == 0, done.stderr
    assert len(list(target.glob("cases-*.db"))) == 1


def test_init_kb_data_cli_creates_skeleton_and_never_overwrites(config_file, tmp_path):
    path = config_file()
    root = tmp_path / "kb-data"
    (root / "meta").mkdir(parents=True)
    (root / "wiki-rules.md").write_text("사람이 쓴 지침\n", encoding="utf-8")
    first = run_cli("scripts.init_kb_data", "--config", str(path))
    assert first.returncode == 0, first.stderr
    for directory in ("raw-data/confluence-data", "raw-data/hld-srs-data", "raw-data/manual-data",
                      "raw-data/llm-notes", "meta/feature-checks", "sources", "wiki/concepts", "wiki-index"):
        assert (root / directory).is_dir()
    assert (root / ".gitattributes").read_text() == "* -text\n"
    assert (root / ".gitignore").read_text().split() == [".llmwiki/lock", ".llmwiki/last-lint.json", "log.md"]
    assert '"recursive": true' in (root / ".llmwiki/config.json").read_text()
    assert (root / "AGENTS.md").is_file()
    assert (root / "wiki-rules.md").read_text(encoding="utf-8") == "사람이 쓴 지침\n"
    (root / "meta/features.yaml").write_text("# 수정함\n", encoding="utf-8")
    assert run_cli("scripts.init_kb_data", "--config", str(path)).returncode == 0
    assert (root / "meta/features.yaml").read_text(encoding="utf-8") == "# 수정함\n"


def test_initialized_meta_files_load(tmp_path):
    init_kb_data(tmp_path)
    meta = Meta.load(tmp_path / "meta")
    assert "L1/TX" in meta.taxonomy["CP"]["layers"]
    assert meta.page_modules == {} and meta.features == {}


def test_cli_reports_config_error(tmp_path):
    result = run_cli("scripts.init_kb_data", "--config", str(tmp_path / "none.yaml"))
    assert result.returncode == 1 and "초기화 실패" in result.stderr
