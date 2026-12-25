"""사례 정리 (spec §6). CLI: python -m case_builder.run [--config ...] [--cleanup-only]"""
import argparse
import logging
import sys

from case_builder.rules import ReconcileError, reconcile_all
from case_builder.store import cleanup
from common.config import ConfigError, load_config
from common.env import load_env, setup_logging
from common.lock import LockBusy, file_lock
from db.schema import init_cases_db, init_search_db

log = logging.getLogger("case_builder.run")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m case_builder.run", description="사례 정리")
    parser.add_argument("--config")
    parser.add_argument("--cleanup-only", action="store_true", help="오래된 분석 기록만 삭제")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_config(args.config)
        setup_logging(load_env(config.config_dir, ["LLM_API_KEY"]).values())
        with file_lock(config.paths.data / "index.lock"):
            if args.cleanup_only:
                connection = init_cases_db(config.paths.data / "cases.db")
                try:
                    deleted = cleanup(connection, config.cases.delete_uncorrected_after_days)
                finally:
                    connection.close()
                log.info("분석 기록 %d건 삭제", deleted)
            else:
                connection = init_search_db(config.paths.data / "search.db")
                try:
                    reconcile_all(config, connection)
                finally:
                    connection.close()
        return 0
    except LockBusy:
        log.info("다른 작업이 search.db를 쓰는 중이라 이번 주기는 건너뜀")
        return 0
    except ReconcileError as error:
        log.error("%s", error)
        return 1
    except Exception as error:
        log.error("사례 정리 실패: %s: %s", type(error).__name__, error,
                  exc_info=not isinstance(error, (ConfigError, OSError)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
