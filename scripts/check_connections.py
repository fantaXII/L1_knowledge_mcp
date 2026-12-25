"""시작 전 접속 확인 (spec §9.2). CLI: python -m scripts.check_connections [--config ...]"""
import argparse
import logging
import sys

from collector import github, jira, perforce
from collector.web import Bearer, get_json, make_session
from common.config import ConfigError, load_config
from common.env import load_env, redact_secrets, setup_logging
from common.llm import LLMClient

log = logging.getLogger("scripts.check_connections")

SECRET_KEYS = ("JIRA_PAT", "JIRA_USER", "JIRA_PASSWORD", "GIT_USER", "GIT_TOKEN", "P4USER", "P4PASSWD",
               "LLM_API_KEY")


def checks(config, secrets):
    """(이름, 실패하면 예외를 내는 함수)."""
    client = jira.Jira(config.jira, secrets)

    def check_jira():
        next(client.search(f"filter = {config.jira.filter_id} ORDER BY key"), None)

    yield "jira", check_jira

    session = make_session(Bearer(secrets["GIT_TOKEN"]) if secrets.get("GIT_TOKEN") else None)
    for name, url in config.git.repos.items():
        def check_git(url=url):
            with github.git_auth(secrets) as env:
                github.git(["ls-remote", "--heads", url], env=env)

        def check_api(url=url):
            base = config.git.github_api_base.rstrip("/")
            get_json(session, f"{base}/repos/{github.slug(url)}/pulls", {"state": "all", "per_page": 1})

        yield f"git:{name}", check_git
        yield f"github-api:{name}", check_api

    if config.perforce.enabled:
        env = perforce.environment(config.perforce, secrets)
        yield "perforce", lambda: [perforce.run_p4(["changes", "-m", "1", p], env) for p in config.perforce.paths]

    llm = LLMClient(config.llm, secrets.get("LLM_API_KEY", ""))

    def check_llm():
        llm.chat([{"role": "user", "content": "ping"}])["choices"][0]["message"]

    def check_tool_choice():
        if not llm.probe_tool_choice_required():
            raise RuntimeError('tool_choice="required"를 줘도 도구 호출이 돌아오지 않음')

    yield f"llm (max_output_tokens={config.llm.max_output_tokens})", check_llm
    yield "llm tool_choice=required", check_tool_choice


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.check_connections", description="접속 확인")
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_config(args.config)
    except ConfigError as error:
        log.error("설정 오류: %s", error)
        return 1
    secrets = load_env(config.config_dir, SECRET_KEYS)
    setup_logging(secrets.values())
    failed = 0
    for name, check in checks(config, secrets):
        try:
            check()
            print(f"OK   {name}")
        except Exception as error:
            failed += 1
            message = " ".join(f"{type(error).__name__}: {error}".split())  # 항목당 한 줄
            print(f"FAIL {name}: {redact_secrets(message, secrets.values())}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
