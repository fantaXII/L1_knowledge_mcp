"""큰 원본 repo의 일부 폴더를 kb-data의 raw-data/<name>/로 동기화한다 (plan/sw-지식베이스-mcp-raw-sync-spec-v02.md).

CLI: python -m collector.raw_sync [--config ...] (--check | --once [--dry-run] [--accept-empty NAME ...] | --status | --prune NAME)

- 원본은 작업 트리 없이 읽는다: fetch → ls-tree → fetch --stdin(blob 일괄) → cat-file --batch.
- kb-data는 서버 작업 폴더가 아니라 <data>/raw-sync/kb-data의 별도 clone에서 commit·push한다.
- git 명령은 모두 git_remote(원격 접속 가능) / git_local 헬퍼를 거친다. 둘 다 timeout을 건다.
"""
import argparse
import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import unicodedata
from pathlib import Path
from types import SimpleNamespace

from common.config import STATE_FILE, ConfigError, load_config
from common.env import load_env, redact_secrets, setup_logging
from common.git_auth import git_auth
from common.lock import LockBusy, file_lock
from common.pathglob import glob_match

log = logging.getLogger("collector.raw_sync")

GIT_TIMEOUT = 300       # 원격 git 명령 하나의 제한(초)
CLONE_TIMEOUT = 1800    # 최초 clone만 따로 길게
SECRET_KEYS = ("GIT_USER", "GIT_TOKEN")
LOW_SPEED = ("-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=60")
STATE_FIELDS = ("version", "repo", "branch", "paths", "include", "exclude", "sha", "trees", "synced_at", "files")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*", re.ASCII)


class RawSyncError(Exception):
    pass


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


# ---- git 헬퍼 ----

class Git:
    """git_remote(원격 접속·promisor 지연 fetch가 가능한 명령)와 git_local."""

    def __init__(self, secrets):
        self.secrets = secrets

    def _run(self, cwd, args, env, prefix, input, check, timeout):
        verb = next((a for a in args if not a.startswith("-") and "=" not in a), args[0])
        command = ["git", "-C", str(cwd), "-c", "core.quotePath=false", *prefix, *args]
        # 하위 프로세스(git-remote-https, ssh, hook)까지 정리하려고 새 세션으로 띄워 timeout 때 그룹째 죽인다.
        process = subprocess.Popen(command, env=env, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            stdout, stderr = process.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise RawSyncError(f"git {verb} 시간 초과({timeout}초)") from None
        done = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        if check and done.returncode != 0:
            message = (done.stderr or done.stdout).decode("utf-8", "replace").strip()
            raise RawSyncError(f"git {verb} 실패: {redact_secrets(message, self.secrets.values())[-500:]}")
        return done

    def local(self, cwd, *args, input=None, check=True, timeout=None):
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        return self._run(cwd, args, env, (), input, check, timeout or GIT_TIMEOUT)

    def remote(self, cwd, *args, input=None, check=True, timeout=None):
        prefix = list(LOW_SPEED)
        if self.secrets.get("GIT_TOKEN"):  # 토큰 저장 방지, redirect된 호스트로 인증 전송 방지
            prefix = ["-c", "credential.helper=", "-c", "http.followRedirects=false", *prefix]
        with git_auth(self.secrets) as env:
            return self._run(cwd, args, env, prefix, input, check, timeout or GIT_TIMEOUT)

    def text(self, done) -> str:
        return done.stdout.decode("utf-8", "replace").strip()


class Ctx:
    def __init__(self, config, secrets):
        self.config = config
        self.secrets = secrets
        self.git = Git(secrets)
        self.work = config.paths.data / "raw-sync"
        self.repos = self.work / "repos"
        self.clone = self.work / "kb-data"
        self.entries = {e.name: e for e in config.raw_sync}
        self.kb_url = self.kb_branch = None

    @property
    def kb_ref(self) -> str:
        return f"refs/remotes/origin/{self.kb_branch}"


# ---- kb-data 별도 clone (spec §3.3) ----

def _is_relative_path(url: str) -> bool:
    head = url.split("/", 1)[0]
    return "://" not in url and not url.startswith("/") and ":" not in head


def server_remote(ctx):
    """서버 kb-data의 origin URL(상대 경로는 절대로)과 branch. detached HEAD면 실패한다."""
    kb_data = ctx.config.paths.kb_data
    done = ctx.git.local(kb_data, "remote", "get-url", "origin", check=False)
    url = ctx.git.text(done)
    if done.returncode != 0 or not url:
        raise RawSyncError(f"서버 kb-data({kb_data})에 origin이 없음")
    if _is_relative_path(url):
        url = str((kb_data / url).resolve())
    done = ctx.git.local(kb_data, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    if done.returncode != 0 or not ctx.git.text(done):
        raise RawSyncError(f"서버 kb-data({kb_data})가 detached HEAD라 branch를 알 수 없음")
    ctx.kb_url, ctx.kb_branch = url, ctx.git.text(done)


def _git_ok(ctx, cwd, *args) -> bool:
    return ctx.git.local(cwd, *args, check=False).returncode == 0


def _fresh_kb_clone(ctx):
    ctx.work.mkdir(parents=True, exist_ok=True)
    try:
        ctx.git.remote(ctx.work, "clone", "--no-tags", "--branch", ctx.kb_branch, "--", ctx.kb_url, str(ctx.clone),
                       timeout=CLONE_TIMEOUT)
    except BaseException:
        shutil.rmtree(ctx.clone, ignore_errors=True)
        raise
    if not _git_ok(ctx, ctx.clone, "rev-parse", "--verify", "-q", "HEAD"):
        raise RawSyncError("kb-data origin에 commit이 없음")


def prepare_kb_clone(ctx, *, update: bool):
    """update=True: 미커밋 변경을 버리고 pull --rebase. False(dry-run): 없으면 clone, 있으면 fetch만."""
    server_remote(ctx)
    if ctx.clone.exists():
        git = ctx.git
        if not (ctx.clone / ".git").exists() or not _git_ok(ctx, ctx.clone, "rev-parse", "--verify", "-q", "HEAD"):
            shutil.rmtree(ctx.clone)                                    # 불완전 clone: 지울 commit이 없다
        else:
            url = git.text(git.local(ctx.clone, "config", "remote.origin.url", check=False))
            branch = git.text(git.local(ctx.clone, "symbolic-ref", "--short", "-q", "HEAD", check=False))
            if url != ctx.kb_url or branch != ctx.kb_branch:
                unpushed = git.text(git.local(ctx.clone, "rev-list", "--count", "HEAD", "--not", "--remotes"))
                if unpushed != "0":
                    raise RawSyncError("미푸시 commit이 있어 서버 kb-data의 origin/branch 변경을 반영하지 못함: "
                                       f"{ctx.clone}를 확인하세요")
                shutil.rmtree(ctx.clone)
    if not ctx.clone.exists():
        _fresh_kb_clone(ctx)
    elif not update:
        ctx.git.remote(ctx.clone, "fetch", "-q", "--no-tags", "--", "origin")
    if update:
        git = ctx.git
        git.local(ctx.clone, "config", "user.name", "kb-raw-sync")
        git.local(ctx.clone, "config", "user.email", "kb-raw-sync@localhost")
        git.local(ctx.clone, "reset", "-q", "--hard", "HEAD")
        git.local(ctx.clone, "clean", "-qfd")
        pull_rebase(ctx)


def pull_rebase(ctx):
    if ctx.git.remote(ctx.clone, "pull", "-q", "--rebase", check=False).returncode != 0:
        status = ctx.git.text(ctx.git.local(ctx.clone, "status", check=False))
        aborted = ctx.git.local(ctx.clone, "rebase", "--abort", check=False).returncode == 0
        raise RawSyncError(f"kb-data pull --rebase 실패{'(rebase 취소함)' if aborted else ''}: {status[:300]}")


def push_pending(ctx) -> bool:
    """미푸시 commit이 있으면 push한다(거부되면 pull --rebase 후 1회 재시도). 실패하면 False."""
    git = ctx.git
    ahead = git.local(ctx.clone, "rev-list", "--count", "@{u}..HEAD", check=False)
    if ahead.returncode != 0 or git.text(ahead) == "0":
        return True
    try:
        if git.remote(ctx.clone, "push", "-q", check=False).returncode != 0:
            pull_rebase(ctx)
            git.remote(ctx.clone, "push", "-q")
    except RawSyncError as error:
        log.error("kb-data push 실패(commit은 clone에 남아 다음 회차에 다시 push됨): %s", error)
        return False
    return True


# ---- 원본 캐시 (spec §3.2 1~2) ----

def prepare_cache(ctx, entry):
    """repos/<name>을 준비하고 (캐시 폴더, REV)를 돌려준다. 작업 트리는 만들지 않는다."""
    git, cache = ctx.git, ctx.repos / entry.name
    if cache.exists():
        valid = (cache / ".git").exists() and git.remote(cache, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0 \
            and git.text(git.remote(cache, "config", "remote.origin.url", check=False)) == entry.repo
        if not valid:
            log.info("[%s] 원본 캐시가 없거나 repo가 바뀌어 다시 clone", entry.name)
            shutil.rmtree(cache)
    if not cache.exists():
        ctx.repos.mkdir(parents=True, exist_ok=True)
        try:
            git.remote(ctx.repos, "clone", "--filter=blob:none", "--no-checkout", "--no-tags", "--single-branch",
                       "--branch", entry.branch, "--", entry.repo, str(cache), timeout=CLONE_TIMEOUT)
        except BaseException:
            shutil.rmtree(cache, ignore_errors=True)
            raise
    rev = f"refs/remotes/origin/{entry.branch}"
    git.remote(cache, "fetch", "-q", "--no-tags", "--", "origin", f"+refs/heads/{entry.branch}:{rev}")
    if git.remote(cache, "rev-parse", "--verify", "-q", rev, check=False).returncode != 0:
        raise RawSyncError(f"원본에 branch가 없음: {entry.branch}")
    return cache, rev


def _tree_entries(output: bytes):
    """ls-tree -z 출력 → [(mode, type, id, 경로 bytes)]."""
    result = []
    for item in output.split(b"\0"):
        if item:
            meta, path = item.split(b"\t", 1)
            mode, kind, oid = meta.decode().split()
            result.append((mode, kind, oid, path))
    return result


def tree_ids(ctx, entry, cache, rev) -> dict:
    """paths가 모두 폴더(040000 tree)인지 확인하고 {path: tree id}를 돌려준다."""
    output = ctx.git.remote(cache, "ls-tree", "-d", "-z", "--full-tree", rev, "--", *entry.paths).stdout
    found = {}
    for mode, kind, oid, raw in _tree_entries(output):
        found[raw.decode("utf-8", "replace")] = (mode, oid)
    for path in entry.paths:
        if path not in found:
            # -d는 파일 경로를 출력하지 않으므로 -d 없이 다시 물어 "없음"과 "폴더가 아님"을 구분한다
            other = ctx.git.remote(cache, "ls-tree", "-z", "--full-tree", rev, "--", path).stdout
            if other.strip(b"\0"):
                raise RawSyncError(f"폴더가 아님(파일·symlink·서브모듈): {path}")
            raise RawSyncError(f"원본에 없는 폴더: {path}")
        if found[path][0] != "040000":
            raise RawSyncError(f"폴더가 아님(파일·symlink·서브모듈): {path}")
    if len(found) != len(entry.paths):
        raise RawSyncError(f"paths 확인 결과가 기대와 다름: {sorted(found)}")
    return {path: found[path][1] for path in entry.paths}


def _selected(path: str, entry) -> bool:
    def hit(pattern):
        return glob_match(pattern, path if "/" in pattern else path.rsplit("/", 1)[-1])
    return any(hit(p) for p in entry.include) and not any(hit(p) for p in entry.exclude)


def candidates(ctx, entry, cache, rev, warnings) -> dict:
    """{NFC 경로: blob id}. symlink·서브모듈·UTF-8이 아닌 이름·include 밖은 뺀다."""
    output = ctx.git.remote(cache, "ls-tree", "-r", "-z", "--full-tree", rev, "--", *entry.paths).stdout
    result = {}
    for mode, kind, oid, raw in _tree_entries(output):
        if kind != "blob" or mode == "120000":
            continue
        try:
            path = nfc(raw.decode("utf-8"))
        except UnicodeDecodeError:
            warnings.append(f"UTF-8이 아닌 파일명: {raw!r}")
            continue
        if not _selected(path, entry):
            continue
        if path in result:
            raise RawSyncError(f"NFC 정규화하면 이름이 같은 파일이 둘 이상: {path}")
        result[path] = oid
    names = set(result)
    for path in names:
        parts = path.split("/")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) in names:
                raise RawSyncError(f"파일 이름이 다른 파일의 폴더 이름과 겹침: {'/'.join(parts[:i])}")
    return result


def read_blobs(ctx, cache, oids) -> dict:
    """blob을 한 번에 받아(작업 트리 없이) git에 저장된 바이트 그대로 읽는다."""
    unique = sorted(set(oids))
    if not unique:
        return {}
    request = ("\n".join(unique) + "\n").encode()
    ctx.git.remote(cache, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--filter=blob:none", "origin",
                   "--stdin", input=request)
    data, blobs, position = ctx.git.remote(cache, "cat-file", "--batch", input=request).stdout, {}, 0
    for oid in unique:
        end = data.index(b"\n", position)
        header = data[position:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise RawSyncError(f"blob을 읽지 못함: {oid}")
        size = int(header[2])
        blobs[oid] = data[end + 1:end + 1 + size]
        position = end + 1 + size + 1
    return blobs


# ---- 대상(raw-data/<name>) 상태 ----

def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_state(raw):
    """유효하면 dict, 없거나 손상이면 None."""
    if raw is None:
        return None
    try:
        state = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(state, dict) or any(k not in state for k in STATE_FIELDS):
        return None
    if not isinstance(state["files"], dict) or not isinstance(state["trees"], dict) \
            or not all(isinstance(state[k], list) for k in ("paths", "include", "exclude")):
        return None
    return state


def worktree_view(root: Path):
    """(상태 파일 bytes 또는 None, {상대 경로: sha256}, [symlink·특수 파일 경로], 폴더가 있는가)."""
    if not os.path.lexists(root):
        return None, {}, [], False
    files, weird = {}, []
    for folder, dirs, names in os.walk(root, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(folder, name)
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                weird.append(rel)
            elif path.is_file() and rel != STATE_FILE:
                files[rel] = sha256(path.read_bytes())
            elif not path.is_dir() and rel != STATE_FILE:
                weird.append(rel)
    state = root / STATE_FILE
    return (state.read_bytes() if state.is_file() else None), files, weird, True


def origin_view(ctx, name):
    """--dry-run: origin/<branch>의 raw-data/<name> 트리를 같은 형식으로 본다(작업 트리는 보지 않는다)."""
    clone, git = ctx.clone, ctx.git
    prefix = f"raw-data/{name}/"
    output = git.local(clone, "ls-tree", "-r", "-z", "--full-tree", ctx.kb_ref, "--", f"raw-data/{name}",
                       check=False).stdout
    files, weird, state_oid, found = {}, [], None, False
    wanted = []
    for mode, kind, oid, raw in _tree_entries(output):
        found = True
        rel = raw.decode("utf-8", "replace")[len(prefix):]
        if rel == STATE_FILE:
            state_oid = oid
        elif mode == "120000" or kind != "blob":
            weird.append(rel)
        else:
            wanted.append((rel, oid))
    ids = [oid for _, oid in wanted] + ([state_oid] if state_oid else [])
    request = ("\n".join(ids) + "\n").encode() if ids else None
    blobs, position = {}, 0
    if request:
        data = git.local(clone, "cat-file", "--batch", input=request).stdout
        for oid in ids:
            end = data.index(b"\n", position)
            size = int(data[position:end].split()[2])
            blobs[oid] = data[end + 1:end + 1 + size]
            position = end + 1 + size + 1
    files = {rel: sha256(blobs[oid]) for rel, oid in wanted}
    return (blobs[state_oid] if state_oid else None), files, weird, found


def _same_config(state, entry, trees) -> bool:
    return (state["repo"] == entry.repo and state["branch"] == entry.branch and state["include"] == entry.include
            and state["exclude"] == entry.exclude and sorted(state["paths"]) == sorted(entry.paths)
            and state["trees"] == trees)


# ---- 항목 동기화 (spec §3.2) ----

def write_file(path: Path, data: bytes):
    path.write_bytes(data)


def apply_changes(root: Path, wanted: dict, existing: dict, weird: list, state_text: str):
    """삭제 → 빈 폴더 정리 → 추가/덮어쓰기. root 밖은 건드리지 않는다."""
    base = root.resolve()

    def inside(path: Path):
        if os.path.commonpath([base, path.parent.resolve() / path.name]) != str(base):
            raise RawSyncError(f"raw-data/{root.name} 밖의 경로: {path}")

    root.mkdir(parents=True, exist_ok=True)
    for rel in [*(r for r in existing if r not in wanted), *weird]:
        path = root / rel
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    for folder, _, _ in os.walk(root, topdown=False):
        if Path(folder) != root and not os.listdir(folder):
            os.rmdir(folder)
    for rel, data in wanted.items():
        path = root / rel
        inside(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        if not path.is_file() or path.read_bytes() != data:
            write_file(path, data)
    (root / STATE_FILE).write_text(state_text, encoding="utf-8", newline="\n")


def rollback(ctx, name):
    """HEAD에 있을 때만 restore한 뒤 clean (HEAD에 없는 첫 동기화에서 restore는 pathspec 오류가 난다)."""
    rel = f"raw-data/{name}"
    if ctx.git.text(ctx.git.local(ctx.clone, "ls-tree", "--name-only", "HEAD", "--", rel)):
        ctx.git.local(ctx.clone, "restore", "--source=HEAD", "--staged", "--worktree", "--", rel)
    ctx.git.local(ctx.clone, "clean", "-qfd", "--", rel)


def sync_item(ctx, entry, *, dry_run=False, accept_empty=()) -> SimpleNamespace:
    """한 항목. 결과: status(skipped|changed|empty), added/changed/deleted(경로 목록), sha, warnings."""
    result = SimpleNamespace(name=entry.name, status="skipped", added=[], changed=[], deleted=[], sha="",
                             warnings=[], state_only=False)
    view = origin_view(ctx, entry.name) if dry_run else worktree_view(ctx.clone / "raw-data" / entry.name)
    state_raw, existing, weird, exists = view
    if exists and state_raw is None:                                      # 0) 이름 충돌: 사람 폴더
        raise RawSyncError(f"raw-data/{entry.name}가 이미 있고 {STATE_FILE}이 없어 사람 폴더로 보고 거부")
    cache, rev = prepare_cache(ctx, entry)
    trees = tree_ids(ctx, entry, cache, rev)
    result.sha = ctx.git.text(ctx.git.remote(cache, "rev-parse", rev))
    state = parse_state(state_raw)
    if state_raw is not None and state is None:
        result.warnings.append(f"{STATE_FILE} 손상: {entry.name}")
    if state and _same_config(state, entry, trees) and not weird and existing == state["files"]:
        return result                                                       # 3) 건너뜀
    found = candidates(ctx, entry, cache, rev, result.warnings)
    blobs = read_blobs(ctx, cache, found.values())
    wanted = {}
    for path, oid in found.items():
        data = blobs[oid]
        if path.endswith(".md"):
            try:
                data.decode("utf-8-sig")
            except UnicodeDecodeError:
                result.warnings.append(f"UTF-8이 아님: {path}")
                continue
        wanted[path] = data
    if not wanted and existing:
        if entry.name not in accept_empty:
            raise RawSyncError("원하는 파일이 0개인데 이미 파일이 있어 중단(경로·include·원본을 확인하세요. "
                               f"의도한 것이면 --accept-empty {entry.name})")
    elif not wanted:
        result.warnings.append("가져올 파일이 없음")
        result.status = "empty"
        return result
    hashes = {path: sha256(data) for path, data in wanted.items()}
    bad = set(weird)
    result.added = sorted(p for p in hashes if p not in existing and p not in bad)
    result.changed = sorted(p for p in hashes if p in bad or (p in existing and existing[p] != hashes[p]))
    result.deleted = sorted([p for p in existing if p not in hashes] + [p for p in weird if p not in hashes])
    result.state_only = not (result.added or result.changed or result.deleted)
    if result.state_only and state and _same_config(state, entry, trees) and state["files"] == hashes:
        return result
    result.status = "changed"
    if dry_run:
        return result
    new_state = {"version": 1, "repo": entry.repo, "branch": entry.branch, "paths": entry.paths,
                 "include": entry.include, "exclude": entry.exclude, "sha": result.sha, "trees": trees,
                 "synced_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "files": hashes}
    state_text = json.dumps(new_state, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    try:
        apply_changes(ctx.clone / "raw-data" / entry.name, wanted, existing, weird, state_text)
    except BaseException:
        try:
            rollback(ctx, entry.name)
        except Exception as error:                                         # 원래 오류를 덮지 않는다
            log.error("[%s] 롤백 실패: %s", entry.name, error)
        raise
    return result


# ---- 한 회차 (spec §3.1, §3.5, §3.6) ----

def commit_message(results) -> str:
    title = ", ".join(f"{r.name}@{r.sha[:7]}" for r in results)
    body = "\n".join(f"{r.name}: 추가 {len(r.added)}, 변경 {len(r.changed)}, 삭제 {len(r.deleted)}" for r in results)
    return f"chore(raw): sync {title}\n\n{body}\n"


def owned_folders(ctx) -> list:
    root = ctx.clone / "raw-data"
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if (p / STATE_FILE).is_file())


def warn_orphans(ctx) -> list:
    orphans = [name for name in owned_folders(ctx) if name not in ctx.entries]
    for name in orphans:
        log.warning("config.yaml에 없는 raw-sync 폴더 raw-data/%s: 동기화를 멈췄고 폴더는 그대로 둠(지우려면 --prune %s)",
                    name, name)
    return orphans


def run_once(ctx, *, accept_empty=()) -> int:
    if not ctx.entries:
        if ctx.clone.exists():
            warn_orphans(ctx)
        else:
            log.info("raw_sync 항목이 없어 할 일이 없음")
        return 0
    prepare_kb_clone(ctx, update=True)
    results, failed = [], False
    for entry in ctx.config.raw_sync:
        try:
            result = sync_item(ctx, entry, accept_empty=accept_empty)
        except Exception as error:
            failed = True
            log.error("[%s] 동기화 실패: %s", entry.name, error if isinstance(error, RawSyncError) else
                      f"{type(error).__name__}: {error}")
            continue
        for warning in result.warnings:
            log.warning("[%s] %s", entry.name, warning)
        if result.status == "changed":
            results.append(result)
            log.info("[%s] 추가 %d, 변경 %d, 삭제 %d", entry.name, len(result.added), len(result.changed),
                     len(result.deleted))
        elif result.status == "skipped":
            log.info("[%s] 변경 없음", entry.name)
    try:
        if results:
            paths = [f"raw-data/{r.name}" for r in results]
            git = ctx.git
            git.local(ctx.clone, "-c", "core.autocrlf=false", "add", "-A", "--", *paths)
            if git.local(ctx.clone, "diff", "--cached", "--name-only", "-z", "--", *paths).stdout:
                git.local(ctx.clone, "commit", "-q", "-F", "-", input=commit_message(results).encode())
    except RawSyncError as error:
        log.error("commit 실패: %s", error)
        failed = True
    if not push_pending(ctx):
        failed = True
    warn_orphans(ctx)
    return 1 if failed else 0


def run_dry(ctx) -> int:
    if not ctx.entries:
        print("raw_sync 항목 없음")
        return 0
    prepare_kb_clone(ctx, update=False)
    git = ctx.git
    if git.text(git.local(ctx.clone, "rev-list", "--count", f"{ctx.kb_ref}..HEAD", check=False)) not in ("", "0"):
        print("참고: kb-data clone에 미푸시 commit이 있음(비교 기준은 origin이라 반영되지 않았다)")
    failed = False
    for entry in ctx.config.raw_sync:
        try:
            result = sync_item(ctx, entry, dry_run=True)
        except Exception as error:
            failed = True
            print(f"[{entry.name}] 오류: {error}")
            continue
        for warning in result.warnings:
            print(f"[{entry.name}] 경고: {warning}")
        if result.status != "changed":
            print(f"[{entry.name}] 변경 없음" if result.status == "skipped" else f"[{entry.name}] 가져올 파일 없음")
            continue
        print(f"[{entry.name}] 추가 {len(result.added)}, 변경 {len(result.changed)}, 삭제 {len(result.deleted)}"
              f"{'(상태 파일만 갱신)' if result.state_only else ''}")
        for label, paths in (("추가", result.added), ("변경", result.changed), ("삭제", result.deleted)):
            for path in paths:
                print(f"  {label}: {path}")
    return 1 if failed else 0


def run_status(ctx) -> int:
    for name, entry in ctx.entries.items():
        raw = None
        path = ctx.clone / "raw-data" / name / STATE_FILE
        if path.is_file():
            raw = path.read_bytes()
        state = parse_state(raw)
        if state:
            print(f"{name}: sha {state['sha'][:7]}, 동기화 {state['synced_at']}, 파일 {len(state['files'])}개")
        else:
            print(f"{name}: {'상태 파일 손상' if raw is not None else '아직 동기화하지 않음'}")
    for name in owned_folders(ctx):
        if name not in ctx.entries:
            print(f"{name}: config에 없음(고아 폴더). 지우려면 --prune {name}")
    if not ctx.entries and not owned_folders(ctx):
        print("raw_sync 항목 없음")
    return 0


def ls_remote_branch(ctx, url, branch) -> None:
    """refs/heads/<branch>가 정확히 하나 있어야 한다(없어도 exit 0, 접미사도 일치하므로 출력을 본다)."""
    ctx.work.mkdir(parents=True, exist_ok=True)
    out = ctx.git.remote(ctx.work, "ls-remote", "--heads", "--", url, f"refs/heads/{branch}").stdout.decode()
    refs = [line.split("\t", 1)[1] for line in out.splitlines() if "\t" in line]
    if refs.count(f"refs/heads/{branch}") != 1:
        raise RawSyncError(f"원격에 branch가 없음: {branch}")


def run_check(ctx) -> int:
    print(f"config 검증 통과: raw_sync 항목 {len(ctx.entries)}개")
    if not ctx.entries:
        print("raw_sync 항목 없음")
        return 0
    failed = False
    ctx.work.mkdir(parents=True, exist_ok=True)
    try:
        version = ctx.git.text(ctx.git.local(ctx.work.parent, "--version"))
        numbers = tuple(int(n) for n in re.findall(r"\d+", version)[:2])
        if numbers < (2, 37):
            print(f"경고: git 2.37 이상이 필요함({version})")
    except (RawSyncError, ValueError, OSError) as error:
        print(f"경고: git 버전을 확인하지 못함: {error}")
    for entry in ctx.config.raw_sync:
        for pattern in entry.include:
            if not pattern.endswith(".md"):
                print(f"[{entry.name}] 경고: include {pattern!r}는 .md가 아니라 빌드가 읽지 않음")
        try:
            ls_remote_branch(ctx, entry.repo, entry.branch)
            print(f"[{entry.name}] 접속 확인: {entry.branch}")
        except RawSyncError as error:
            failed = True
            print(f"[{entry.name}] 실패: {error}")
    try:
        server_remote(ctx)
        ls_remote_branch(ctx, ctx.kb_url, ctx.kb_branch)
        print(f"kb-data origin 접속 확인: {ctx.kb_branch}")
    except RawSyncError as error:
        failed = True
        print(f"kb-data 실패: {error}")
    return 1 if failed else 0


def run_prune(ctx, name) -> int:
    if not NAME_RE.fullmatch(name):
        log.error("이름 형식이 올바르지 않음: %r", name)
        return 1
    if name in ctx.entries:
        log.error("%s는 config.yaml에 아직 있어 지우지 않음(항목을 먼저 지우세요)", name)
        return 1
    prepare_kb_clone(ctx, update=True)
    rel = f"raw-data/{name}"
    if not (ctx.clone / rel / STATE_FILE).is_file():
        log.error("%s에 %s이 없어 raw-sync 폴더가 아님(사람 폴더는 지우지 않음)", rel, STATE_FILE)
        return 1
    git = ctx.git
    git.local(ctx.clone, "rm", "-r", "-q", "--", rel)
    git.local(ctx.clone, "commit", "-q", "-m", f"chore(raw): prune {name}")
    pushed = push_pending(ctx)
    shutil.rmtree(ctx.repos / name, ignore_errors=True)
    log.warning("다음 wiki 빌드에서 유효 페이지 감소율(wiki.max_page_drop_percent)에 걸려 중단될 수 있음. "
                "의도한 삭제면 python -m wiki_build.build --accept-drop")
    return 0 if pushed else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m collector.raw_sync", description="원본 repo 일부 폴더 동기화")
    parser.add_argument("--config")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="config 검증과 원본·kb-data 접속 확인")
    mode.add_argument("--once", action="store_true", help="동기화 1회(주기는 cron)")
    mode.add_argument("--status", action="store_true", help="항목별 마지막 동기화와 고아 폴더")
    mode.add_argument("--prune", metavar="NAME", help="config에서 지운 항목의 폴더 삭제")
    parser.add_argument("--dry-run", action="store_true", help="--once와 함께: 목록만 출력")
    parser.add_argument("--accept-empty", action="append", default=[], metavar="NAME",
                        help="--once와 함께: 이 항목의 빈 집합 안전장치를 넘김(여러 번 지정 가능)")
    args = parser.parse_args(argv)
    if (args.dry_run or args.accept_empty) and not args.once:
        parser.error("--dry-run과 --accept-empty는 --once와 함께만 쓸 수 있음")
    if args.dry_run and args.accept_empty:
        parser.error("--dry-run과 --accept-empty는 함께 쓸 수 없음")
    setup_logging()
    try:
        config = load_config(args.config)
        secrets = load_env(config.config_dir, SECRET_KEYS)
        setup_logging(secrets.values())
        ctx = Ctx(config, secrets)
        unknown = [n for n in args.accept_empty if n not in ctx.entries]
        if unknown:
            parser.error(f"--accept-empty: config.yaml에 없는 항목: {', '.join(unknown)}")
        if args.check:
            return run_check(ctx)
        if args.status:
            return run_status(ctx)
        with file_lock(config.paths.data / "raw-sync.lock"):
            if args.prune:
                return run_prune(ctx, args.prune)
            return run_dry(ctx) if args.dry_run else run_once(ctx, accept_empty=args.accept_empty)
    except LockBusy:
        log.info("다른 raw-sync가 실행 중이라 이번 주기는 건너뜀")
        return 0
    except (ConfigError, RawSyncError, OSError) as error:
        log.error("raw-sync 실패: %s", error)
        return 1
    except Exception as error:
        log.error("raw-sync 실패: %s: %s", type(error).__name__, error, exc_info=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
