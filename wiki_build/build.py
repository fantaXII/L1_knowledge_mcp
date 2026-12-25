"""wiki 빌드 파이프라인 (spec §4). CLI: python -m wiki_build.build [--config ...]"""
import argparse
import datetime
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from common.config import ConfigError, load_config
from common.env import load_env, redact_secrets, setup_logging
from common.git_auth import git_auth
from common.llm import LLMClient
from common.lock import LockBusy, file_lock
from common.meta import Meta
from db.schema import init_search_db
from db.search_index import rebuild_wiki_and_sources
from wiki_build import checks, classify, clean, compiler, index_builder

log = logging.getLogger("wiki_build")

AUTO_PATHS = ("sources", "wiki", "wiki-index", ".llmwiki/state.json")   # 복원 대상
SERVER_PATHS = ("raw-data/llm-notes", "meta/page-modules.yaml")          # 서버가 쓰지만 되돌리지 않는 것
COMMIT_PATHS = (*AUTO_PATHS, *SERVER_PATHS)
SECRET_KEYS = ("LLM_API_KEY", "GIT_USER", "GIT_TOKEN")  # .env에서 읽는 값(로그 마스킹 대상)
REPORT = "wiki-index/_report.json"
KEEP_REPORTS = 30
INDEX_LOCK_TIMEOUT = 30 * 60
GENERATED = re.compile(r"^_\d+ pages \| Generated .*_$", re.M)
SERVER_REPO = Path(__file__).resolve().parent.parent


class BuildError(Exception):
    pass


class Git:
    def __init__(self, root: Path, secrets=None):
        self.root = root
        self.secrets = secrets or {}

    def run(self, *args, check=True, env=None):
        done = subprocess.run(["git", "-C", str(self.root), "-c", "core.quotePath=false", *args],
                              env=env or {**os.environ, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace")
        if check and done.returncode != 0:
            raise BuildError(f"git {' '.join(args)} 실패: {done.stderr.strip() or done.stdout.strip()}")
        return done

    def dirty(self, *paths) -> list:
        output = self.run("status", "--porcelain", "-z", "--untracked-files=all", "--", *paths).stdout
        return [entry[3:] for entry in output.split("\0") if len(entry) > 3]

    def restore_auto(self):
        """자동 생성 경로만 HEAD로 되돌린다."""
        self.run("reset", "-q", "HEAD", "--", *AUTO_PATHS)
        in_head = [p for p in AUTO_PATHS if self.run("ls-tree", "--name-only", "HEAD", "--", p).stdout]
        if in_head:
            self.run("checkout", "-q", "HEAD", "--", *in_head)
        self.run("clean", "-qfd", "--", *AUTO_PATHS)

    def commit(self, paths, message) -> bool:
        """paths의 변경만 한 commit에 담는다. 바뀐 것이 없으면 False."""
        # 파일이 하나도 없는 경로를 git add에 넘기면 오류가 난다.
        paths = [p for p in paths
                 if self.run("ls-files", "--cached", "--others", "--exclude-standard", "--", p).stdout]
        if not paths:
            return False
        self.run("add", "-A", "--", *paths)
        changed = self.run("diff", "--cached", "--name-only", "--no-renames", "-z", "--", *paths).stdout
        if not changed:
            return False
        self.run("commit", "-q", "-m", message, "--", *filter(None, changed.split("\0")))
        return True

    def remote(self, *args, check=True):
        """원격에 접속하는 명령. GIT_TOKEN이 있으면 임시 GIT_ASKPASS로 인증하고, 없으면 기존 동작 그대로다."""
        if not self.secrets.get("GIT_TOKEN"):
            return self.run(*args, check=check)
        # credential.helper를 비워 토큰이 저장되지 않게 하고, redirect된 host에 인증을 보내지 않는다.
        with git_auth(self.secrets) as env:
            return self.run("-c", "credential.helper=", "-c", "http.followRedirects=false", *args,
                            check=check, env=env)

    def pull(self):
        if self.remote("pull", "-q", "--rebase", check=False).returncode != 0:
            status = self.run("status", check=False).stdout
            aborted = self.run("rebase", "--abort", check=False).returncode == 0
            raise BuildError(f"git pull --rebase 실패{'(rebase 취소함)' if aborted else ''}: {status.strip()[:500]}")

    def push(self):
        if self.remote("push", "-q", check=False).returncode == 0:
            return
        self.pull()
        self.remote("push", "-q")


def commit_message(text="nightly build") -> str:
    sha = subprocess.run(["git", "-C", str(SERVER_REPO), "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True).stdout.strip()
    return f"chore(wiki): {text} [kb-server:{sha or 'unknown'}]"


def prepare_git(git: Git):
    """0단계: 자동 생성 경로 복원, 서버 변경 commit, 사람 변경 확인, pull."""
    if git.run("rev-parse", "--verify", "-q", "HEAD", check=False).returncode != 0:
        raise BuildError(f"commit이 있는 git 저장소가 아님: {git.root}")
    git.restore_auto()
    if git.dirty(*SERVER_PATHS):
        git.commit(SERVER_PATHS, commit_message("남은 서버 변경"))
    if human := git.dirty():
        raise BuildError(f"미커밋 변경이 있어 중단: {', '.join(human[:20])}")
    git.pull()


def previous_valid_count(kb_data: Path, git: Git | None):
    """감소율 기준: HEAD에 commit된 보고서(--skip-git이면 덮어쓰기 전 파일)."""
    if git:
        done = git.run("show", f"HEAD:{REPORT}", check=False)
        text = done.stdout if done.returncode == 0 else None
    else:
        path = kb_data / REPORT
        text = path.read_text(encoding="utf-8") if path.is_file() else None
    return None if text is None else json.loads(text)["valid_page_count"]


def save_report(data_dir: Path, report: dict, secrets):
    folder = data_dir / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    text = json.dumps(report, ensure_ascii=False, indent=1)
    (folder / f"build-{stamp}.json").write_text(redact_secrets(text, secrets), encoding="utf-8")
    for old in sorted(folder.glob("build-*.json"))[:-KEEP_REPORTS]:
        old.unlink()


def _write_index(kb_data: Path, files: dict, report: dict):
    root = kb_data / "wiki-index"
    if root.exists():
        shutil.rmtree(root)
    files = {**files, "_report.json": json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n"}
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")


def _compile(kb_data: Path, env, runner):
    """llmwiki는 바뀐 것이 없어도 wiki/index.md의 생성 시각을 다시 쓴다. 그 차이뿐이면 되돌린다."""
    index = kb_data / "wiki" / "index.md"
    before = index.read_text(encoding="utf-8") if index.is_file() else None
    warnings = compiler.compile_wiki(kb_data, env, runner)
    if before is not None and index.is_file():
        after = index.read_text(encoding="utf-8")
        if after != before and GENERATED.sub("", after) == GENERATED.sub("", before):
            index.write_text(before, encoding="utf-8")
    return warnings


def _forget_truncated(kb_data: Path, findings, config, meta) -> list:
    """--retry-truncated: 잘린 페이지의 원본을 state.json에서 지워 다시 compile되게 한다."""
    truncated = checks.check_pages(kb_data, findings, config.wiki.max_lines, meta).truncated
    path = kb_data / ".llmwiki" / "state.json"
    if not truncated or not path.is_file():
        return []
    state = json.loads(path.read_text(encoding="utf-8"))
    names = {name for sources in truncated.values() for name in sources}
    forgotten = sorted(names & state["sources"].keys())
    for name in forgotten:
        del state["sources"][name]
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return forgotten


def _stages(config, meta_dir, options, git, runner, llm, env, report):
    """1~5단계. 감소율 초과면 False."""
    kb_data = config.paths.kb_data
    meta = Meta.load(meta_dir)

    # 1. llm-notes 내보내기, 정리·복사
    writes, deletes = clean.llm_note_changes(clean.read_log_analyses(config.paths.data / "cases.db"))
    notes = kb_data / "raw-data" / clean.NOTES
    notes.mkdir(parents=True, exist_ok=True)
    for name, text in writes.items():
        (notes / name).write_text(text, encoding="utf-8")
    for name in deletes:
        (notes / name).unlink(missing_ok=True)
    outputs, removal_log, unconverted, warnings = clean.clean_documents(
        clean.read_raw(kb_data / "raw-data"), config, meta)
    clean.sync_sources(kb_data / "sources", outputs)
    report.update(removal_log=removal_log, unconverted_diagrams=unconverted)

    # 2. 컴파일·lint
    if not options["skip_compile"]:
        if options["retry_truncated"]:
            findings = compiler.lint_wiki(kb_data, env, runner)
            report["retried_sources"] = _forget_truncated(kb_data, findings, config, meta)
        report["compile_warnings"] = _compile(kb_data, env, runner)
    findings = compiler.lint_wiki(kb_data, env, runner)

    # 3. 품질·안전 검사
    result = checks.check_pages(kb_data, findings, config.wiki.max_lines, meta)
    warnings += result.warnings
    previous = previous_valid_count(kb_data, git)
    report.update(excluded=result.excluded, warnings=warnings, valid_page_count=len(result.valid),
                  previous_valid_page_count=previous)
    if checks.drop_exceeded(previous, len(result.valid), config.wiki.max_page_drop_percent) \
            and not options["accept_drop"]:
        return False

    # 4. 신규 분류
    report["classify_warnings"] = classify.classify_new_pages(kb_data, result.valid, meta, llm)

    # 5. 계층 index
    meta = Meta.load(meta_dir)
    files, uncovered, index_warnings = index_builder.build_index(kb_data, result.valid, meta)
    warnings += index_warnings
    report["uncovered_chapters"] = uncovered
    # 매 실행 달라지는 값(시각, compile·분류 경고)은 넣지 않는다.
    _write_index(kb_data, files, {k: report[k] for k in (
        "valid_page_count", "excluded", "warnings", "unconverted_diagrams", "removal_log", "uncovered_chapters")})
    report["valid_pages"] = sorted(result.valid)
    return True


def dry_run(config, runner, env) -> dict:
    """LLM 호출, kb-data·data의 파일 변경, DB 변경 없이 바뀔 내용과 현재 wiki 검사 결과."""
    kb_data = config.paths.kb_data
    meta = Meta.load(kb_data / "meta")
    documents = clean.read_raw(kb_data / "raw-data")
    writes, deletes = clean.llm_note_changes(clean.read_log_analyses(config.paths.data / "cases.db"))
    documents.update({f"{clean.NOTES}/{name}": clean.nfc(text) for name, text in writes.items()})
    for name in deletes:
        documents.pop(f"{clean.NOTES}/{name}", None)
    outputs, removal_log, unconverted, warnings = clean.clean_documents(
        dict(sorted(documents.items())), config, meta)
    root = kb_data / "sources"
    current = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*.md")}
    with tempfile.TemporaryDirectory() as folder:
        # lint는 .llmwiki/last-lint.json을 쓰므로 사본에서 실행한다.
        for name in ("wiki", "sources", "raw-data", ".llmwiki"):
            if (kb_data / name).is_dir():
                shutil.copytree(kb_data / name, Path(folder) / name)
        findings = []
        if (Path(folder) / "wiki" / "concepts").is_dir():
            findings = compiler.lint_wiki(Path(folder), env, runner)
        result = checks.check_pages(Path(folder), findings, config.wiki.max_lines, meta)
    return {
        "sources": {"added": sorted(outputs.keys() - current.keys()),
                    "changed": sorted(n for n in outputs.keys() & current.keys() if outputs[n] != current[n]),
                    "deleted": sorted(current.keys() - outputs.keys())},
        "removal_log": removal_log, "unconverted_diagrams": unconverted,
        "excluded": result.excluded, "warnings": warnings + result.warnings,
        "valid_page_count": len(result.valid),
    }


def run_build(config, *, skip_git=False, skip_compile=False, accept_drop=False, retry_truncated=False,
              runner=compiler.run_process, llm=None, index_lock_timeout=INDEX_LOCK_TIMEOUT) -> int:
    """0~6단계. 성공하면 0, 실패·중단하면 1."""
    kb_data, data_dir = config.paths.kb_data, config.paths.data
    secrets = load_env(config.config_dir, SECRET_KEYS)
    api_key = secrets.get("LLM_API_KEY", "")
    env = compiler.build_env(config, api_key)
    llm = llm or LLMClient(config.llm, api_key)
    options = dict(skip_compile=skip_compile, accept_drop=accept_drop, retry_truncated=retry_truncated)
    git = None if skip_git else Git(kb_data, secrets)
    report = {"status": "failed", "started_at": datetime.datetime.now().isoformat(timespec="seconds")}

    def restore():
        if git:
            git.restore_auto()

    try:
        with file_lock(data_dir / "build.lock"):
            try:
                if git:
                    prepare_git(git)
                try:
                    if not _stages(config, kb_data / "meta", options, git, runner, llm, env, report):
                        restore()
                        report["status"] = "aborted"
                        log.error("유효 페이지가 %s → %s로 줄어 중단(의도한 삭제면 --accept-drop)",
                                  report["previous_valid_page_count"], report["valid_page_count"])
                        return 1
                    # 6. commit → search.db → push
                    if git:
                        report["committed"] = git.commit(COMMIT_PATHS, commit_message())
                except BaseException:
                    restore()
                    raise
                with file_lock(data_dir / "index.lock", timeout=index_lock_timeout):
                    connection = init_search_db(data_dir / "search.db")
                    try:
                        rebuild_wiki_and_sources(connection, kb_data, report["valid_pages"],
                                                 Meta.load(kb_data / "meta"))
                    finally:
                        connection.close()
                if git:
                    git.push()
                report["status"] = "ok"
                log.info("빌드 완료: 유효 페이지 %d, 제외 %d", report["valid_page_count"], len(report["excluded"]))
                return 0
            except Exception as error:
                report["error"] = f"{type(error).__name__}: {error}"
                log.error("빌드 실패: %s", report["error"],
                          exc_info=not isinstance(error, (BuildError, compiler.CompileError, LockBusy)))
                return 1
            finally:
                save_report(data_dir, report, secrets.values())
    except LockBusy:
        log.error("다른 빌드가 실행 중이라 시작하지 않음")
        return 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m wiki_build.build", description="wiki 빌드")
    parser.add_argument("--config")
    for flag in ("--dry-run", "--skip-git", "--skip-compile", "--accept-drop", "--retry-truncated"):
        parser.add_argument(flag, action="store_true")
    args = vars(parser.parse_args(argv))
    config_path, dry = args.pop("config"), args.pop("dry_run")
    setup_logging()
    try:
        config = load_config(config_path)
        secrets = load_env(config.config_dir, SECRET_KEYS)
        setup_logging(secrets.values())
        if dry:
            env = compiler.build_env(config, secrets.get("LLM_API_KEY", ""))
            print(json.dumps(dry_run(config, compiler.run_process, env), ensure_ascii=False, indent=1))
            return 0
    except (ConfigError, compiler.CompileError, OSError, ValueError) as error:
        log.error("빌드 실패: %s", error)
        return 1
    return run_build(config, **args)


if __name__ == "__main__":
    sys.exit(main())
