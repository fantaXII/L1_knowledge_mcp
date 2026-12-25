"""수집 실행 (spec §5). CLI: python -m collector.sync [--config ...] [--once]"""
import argparse
import datetime
import logging
import sys
import time

from case_builder.rules import reconcile_all
from collector import github, jira, linker, perforce
from common.config import ConfigError, load_config
from common.env import load_env, redact_secrets, setup_logging
from common.lock import LockBusy, file_lock
from common.meta import Meta
from db.schema import init_search_db
from db.search_index import reindex_issues

log = logging.getLogger("collector.sync")

SECRET_KEYS = ("JIRA_PAT", "JIRA_USER", "JIRA_PASSWORD", "GIT_USER", "GIT_TOKEN", "P4USER", "P4PASSWD",
               "LLM_API_KEY")  # LLM은 사례 정리에서 쓴다. 로그 마스킹에 포함


def _last_success(connection, source):
    row = connection.execute("SELECT last_success_at FROM sync_state WHERE source = ?", (source,)).fetchone()
    return datetime.datetime.fromisoformat(row[0]) if row and row[0] else None


def _save_state(connection, sources, errors, started):
    with connection:
        for source in sources:
            success = None if source in errors else started.isoformat()
            connection.execute(
                "INSERT INTO sync_state(source, last_success_at, last_error) VALUES (?, ?, ?) ON CONFLICT(source)"
                " DO UPDATE SET last_success_at = COALESCE(excluded.last_success_at, sync_state.last_success_at),"
                " last_error = excluded.last_error", (source, success, errors.get(source)))


def run_sync(config, *, reconcile=None, p4_runner=perforce.run_p4, sleep=time.sleep, now=None) -> int:
    """1~6단계. 하나라도 실패하면 1. index.lock은 호출자가 잡는다.

    reconcile(config, search_db 연결)은 사례 정리(§6)이며 CLI는 reconcile_all을 넘긴다.
    """
    secrets = load_env(config.config_dir, SECRET_KEYS)
    started = now or datetime.datetime.now(datetime.timezone.utc)
    overlap = config.polling.overlap_minutes
    since_date = datetime.date.fromisoformat(config.jira.since)
    since_time = datetime.datetime.combine(since_date, datetime.time(), datetime.timezone.utc)
    meta = Meta.load(config.paths.kb_data / "meta")
    client = jira.Jira(config.jira, secrets, sleep)
    connection = init_search_db(config.paths.data / "search.db")
    errors, fetched = {}, set()

    def guard(source, step):
        """한 소스의 실패는 다른 소스를 막지 않는다."""
        try:
            step()
        except Exception as error:
            message = redact_secrets(f"{type(error).__name__}: {error}", secrets.values())
            errors[source] = message
            log.error("%s 실패: %s", source, message)

    def collect_jira():
        since = jira.updated_since(config.jira, _last_success(connection, "jira"), started, overlap)
        fetched.update(jira.collect(client, connection, since))

    def collect_github(name, url):
        last = _last_success(connection, f"github:{name}")
        github.collect_commits(connection, config.paths.mirrors / f"{name}.git", url, secrets, meta,
                               None if last else config.jira.since)
        cutoff = last - datetime.timedelta(minutes=overlap) if last else since_time
        github.collect_pulls(connection, name, config.git.github_api_base, url, secrets, cutoff, sleep)

    def collect_perforce():
        last = _last_success(connection, "perforce")
        # p4의 시각은 서버 시간대라 날짜 단위로 하루 겹쳐 조회한다. 저장한 CL은 건너뛴다.
        since = (last - datetime.timedelta(days=1)).date() if last else since_date
        perforce.collect(connection, config.perforce, secrets, meta, since, p4_runner)

    def link():
        missing = linker.link(connection, config.jira.project_keys)
        fetched.update(linker.fetch_missing(connection, client, missing))

    def index_issues():
        # 앞선 실행에서 저장만 되고 색인되지 못한 이슈도 함께 넣는다.
        rows = connection.execute(
            "SELECT key FROM issues WHERE key NOT IN (SELECT page FROM sections WHERE type = 'issue')")
        reindex_issues(connection, sorted(fetched | {row[0] for row in rows}))

    try:
        sources = ["jira", *(f"github:{name}" for name in config.git.repos)]
        guard("jira", collect_jira)
        for name, url in config.git.repos.items():
            guard(f"github:{name}", lambda: collect_github(name, url))
        if config.perforce.enabled:
            sources.append("perforce")
            guard("perforce", collect_perforce)
        # 저장된 데이터로 계속한다.
        guard("revert", lambda: github.recompute_reverts(connection, config.git.repos))
        guard("jira", link)
        if reconcile:
            guard("reconcile", lambda: reconcile(config, connection))  # sync_state 저장을 막지 않는다
        # 색인에 실패하면 jira 표식을 옮기지 않아 다음 실행에서 다시 색인한다.
        guard("jira", index_issues)
        _save_state(connection, sources, errors, started)
    finally:
        connection.close()
    return 1 if errors else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m collector.sync", description="JIRA/GitHub/Perforce 수집")
    parser.add_argument("--config")
    parser.add_argument("--once", action="store_true", help="한 번 실행(항상 한 번만 실행하며 주기는 cron)")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_config(args.config)
        secrets = load_env(config.config_dir, SECRET_KEYS)
        setup_logging(secrets.values())
        with file_lock(config.paths.data / "index.lock"):
            return run_sync(config, reconcile=reconcile_all)
    except LockBusy:
        log.info("다른 작업이 search.db를 쓰는 중이라 이번 주기는 건너뜀")
        return 0
    except Exception as error:
        log.error("수집 실패: %s: %s", type(error).__name__, error,
                  exc_info=not isinstance(error, (ConfigError, OSError)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
