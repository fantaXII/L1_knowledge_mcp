"""cases.db 백업 (spec §3.4). CLI: python -m db.backup [--config ...]"""
import argparse
import datetime
import logging
import os
import re
import sqlite3
import sys
from pathlib import Path

from common.config import ConfigError, load_config
from common.env import setup_logging
from db.connection import connect

TABLES = ("cases", "log_analyses")
NAME = re.compile(r"cases-(\d{8}-\d{6})\.db", re.ASCII)
STAMP = "%Y%m%d-%H%M%S"
log = logging.getLogger("db.backup")


class BackupError(Exception):
    pass


def _counts(connection) -> dict:
    return {t: connection.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def _verify(tmp: Path, source, before: dict):
    """사본을 단일 파일로 만든 뒤 무결성과 '백업 전 ≤ 사본 ≤ 백업 후'를 확인한다."""
    after = _counts(source)
    copy = sqlite3.connect(tmp)
    try:
        copy.execute("PRAGMA journal_mode=DELETE")
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise BackupError(f"integrity_check 실패: {result}")
        counts = _counts(copy)
    finally:
        copy.close()
    for table in TABLES:
        if not before[table] <= counts[table] <= after[table]:
            raise BackupError(f"{table} 건수 불일치: 전 {before[table]}, 사본 {counts[table]}, 후 {after[table]}")


def _copy(source, tmp: Path):
    target = sqlite3.connect(tmp)
    try:
        source.backup(target)
    finally:
        target.close()


def _prune(target_dir: Path, keep_days: int, now, keep: Path):
    cutoff = now - datetime.timedelta(days=keep_days)
    for path in target_dir.iterdir():
        match = NAME.fullmatch(path.name)
        if match and path != keep and datetime.datetime.strptime(match[1], STAMP) < cutoff:
            path.unlink()


def run_backup(cases_db, target_dir, keep_days: int, now=None) -> Path:
    cases_db, target_dir = Path(cases_db), Path(target_dir)
    now = now or datetime.datetime.now()
    if not target_dir.is_dir():
        raise BackupError(f"백업 폴더가 없음(마운트 확인): {target_dir}")
    if not cases_db.is_file():
        raise BackupError(f"원본이 없음: {cases_db}")
    final = target_dir / f"cases-{now.strftime(STAMP)}.db"
    tmp = final.with_name(final.name + ".tmp")
    try:
        source = connect(cases_db)
        try:
            before = _counts(source)
            _copy(source, tmp)
            _verify(tmp, source, before)
        finally:
            source.close()
        os.replace(tmp, final)
    except (sqlite3.Error, OSError) as error:
        raise BackupError(str(error)) from error
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{tmp}{suffix}").unlink(missing_ok=True)
    _prune(target_dir, keep_days, now, keep=final)
    return final


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m db.backup", description="cases.db 백업")
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_config(args.config)
        path = run_backup(config.paths.data / "cases.db", config.backup.target_dir, config.backup.keep_days)
    except (ConfigError, BackupError) as error:
        log.error("백업 실패: %s", error)
        return 1
    log.info("백업 완료: %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
