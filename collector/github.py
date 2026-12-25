"""GitHub commit·PR 수집과 revert 재계산 (spec §5.2)."""
import bisect
import datetime
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from collector.web import Bearer, get_json, make_session

COLLECTED = "refs/kb/collected/"
RECORD = "\x01\x02"
PAGE_SIZE = 100
REVERTS_COMMIT = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.ASCII)
REVERTS_PR = re.compile(r"\bReverts\s+([\w.-]+/[\w.-]+)?#(\d+)", re.ASCII)
ASKPASS = '#!/bin/sh\ncase "$1" in\n  Username*) printf \'%s\\n\' "$KB_GIT_USER";;\n  *) printf \'%s\\n\' "$KB_GIT_TOKEN";;\nesac\n'


class GitError(Exception):
    pass


def slug(url: str) -> str:
    """저장소 URL → owner/repo."""
    return "/".join(urlsplit(url).path.removesuffix("/").removesuffix(".git").split("/")[-2:])


@contextmanager
def git_auth(secrets):
    """토큰은 환경 변수로만 넘긴다(명령행과 .git/config에 남지 않는다)."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if not secrets.get("GIT_TOKEN"):
        yield env
        return
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "askpass.sh"
        script.write_text(ASKPASS)
        script.chmod(0o700)
        yield {**env, "GIT_ASKPASS": str(script), "KB_GIT_USER": secrets.get("GIT_USER") or "x-access-token",
               "KB_GIT_TOKEN": secrets["GIT_TOKEN"]}


def git(args, env=None, stdin=None) -> str:
    # credential.helper를 비워 토큰이 저장되지 않게 하고, redirect된 host에 인증을 보내지 않는다.
    done = subprocess.run(["git", "-c", "credential.helper=", "-c", "http.followRedirects=false", *args],
                          env=env, input=stdin, capture_output=True, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        command = next(a for a in args if not a.startswith("-") and "/" not in a)
        raise GitError(f"git {command} 실패: {done.stderr.strip()[-500:]}")
    return done.stdout


def fetch_mirror(mirror: Path, url: str, secrets):
    repo = f"--git-dir={mirror}"
    if not (mirror / "HEAD").is_file():
        git(["init", "-q", "--bare", str(mirror)])
    git([repo, "config", "remote.origin.url", url])
    git([repo, "config", "remote.origin.fetch", "+refs/heads/*:refs/heads/*"])
    with git_auth(secrets) as env:
        git([repo, "fetch", "-q", "--prune", "--no-tags", "origin"], env=env)


def new_commits(mirror: Path, full_since: str | None) -> list:
    """표식(refs/kb/collected) 이후의 commit. full_since가 있으면 표식을 무시하고 그 날부터 전부.

    [(sha, 시각, 메시지, [파일])]. commit 수와 무관하게 git log 한 번으로 읽는다.
    """
    if not git([f"--git-dir={mirror}", "for-each-ref", "--count=1", "refs/heads"]):
        return []  # branch가 없으면 git log가 HEAD를 찾다가 실패한다
    # 시각을 안 붙이면 git은 그 날의 "지금 시각"부터로 해석한다.
    select = [f"--since-as-filter={full_since}T00:00:00Z"] if full_since else ["--not", f"--glob={COLLECTED}*"]
    output = git([f"--git-dir={mirror}", "log", "--branches", *select, "-z", "--name-only", "--no-renames",
                  "--format=%x01%x02%H%x00%cI%x00%B%x00"])
    commits = []
    for record in output.split(RECORD)[1:]:
        sha, committed_at, message, *files = record.split("\0")
        commits.append((sha, committed_at, message.strip(),
                        [name for f in files if (name := f.removeprefix("\n"))]))
    return commits


def mark_collected(mirror: Path):
    """표식을 현재 heads와 같게 만든다."""
    repo = f"--git-dir={mirror}"
    refs = dict(line.split(" ", 1) for line in
                git([repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", COLLECTED]).splitlines())
    heads = {COLLECTED + name.removeprefix("refs/heads/"): sha
             for name, sha in refs.items() if name.startswith("refs/heads/")}
    # 지워진 branch의 표식을 먼저 지워야 같은 이름의 폴더형 ref를 만들 수 있다.
    for commands in ([f"delete {ref}" for ref in refs if ref.startswith(COLLECTED) and ref not in heads],
                     [f"update {ref} {sha}" for ref, sha in heads.items()]):
        if commands:
            git([repo, "update-ref", "--stdin"], stdin="".join(f"{c}\n" for c in commands))


def save_commit(connection, sha, committed_at, message, files, meta):
    """PR 수집이 채운 change_ref는 건드리지 않는다."""
    connection.execute(
        "INSERT INTO commits(sha, message, committed_at) VALUES (?, ?, ?) ON CONFLICT(sha) DO UPDATE"
        " SET message = excluded.message, committed_at = excluded.committed_at", (sha, message, committed_at))
    connection.executemany("INSERT OR REPLACE INTO commit_files(sha, path, module) VALUES (?, ?, ?)",
                           [(sha, path, meta.match_path_to_module(path)) for path in files])


def collect_commits(connection, mirror: Path, url: str, secrets, meta, full_since: str | None):
    fetch_mirror(mirror, url, secrets)
    commits = new_commits(mirror, full_since)
    with connection:
        for commit in commits:
            save_commit(connection, *commit, meta)
    mark_collected(mirror)  # DB 저장이 성공한 뒤에만


def _pages(session, url, params, sleep):
    page = 1
    while items := get_json(session, url, {**params, "per_page": PAGE_SIZE, "page": page}, sleep):
        yield from items
        page += 1


def _priority(ref, state):
    """작을수록 우선: merge된 PR, 그다음 번호가 작은 PR."""
    return state != "merged", int(ref.rsplit("#", 1)[1])


def _link_commit(connection, sha, ref, state):
    """한 commit이 여러 PR에 있으면 저장 순서와 무관하게 같은 PR에 연결한다."""
    current = connection.execute(
        "SELECT commits.change_ref, changes.state FROM commits LEFT JOIN changes ON changes.ref = commits.change_ref"
        " WHERE sha = ?", (sha,)).fetchone()
    if current is None:
        connection.execute("INSERT INTO commits(sha, change_ref) VALUES (?, ?)", (sha, ref))
    elif current["change_ref"] is None or _priority(ref, state) < _priority(current["change_ref"], current["state"]):
        connection.execute("UPDATE commits SET change_ref = ? WHERE sha = ?", (ref, sha))


def save_pull(connection, ref: str, pull: dict, commit_shas: list):
    """PR과 그 commit 목록을 한 트랜잭션으로 저장한다(저장된 PR은 목록까지 있다)."""
    state = "merged" if pull.get("merged_at") else pull["state"]
    merge_sha = pull.get("merge_commit_sha") if state == "merged" else None
    with connection:
        connection.execute(
            "INSERT INTO changes(ref, title, body, branch, state, updated_at, merge_sha) VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(ref) DO UPDATE SET title=excluded.title, body=excluded.body, branch=excluded.branch,"
            " state=excluded.state, updated_at=excluded.updated_at, merge_sha=excluded.merge_sha",
            (ref, pull.get("title") or "", pull.get("body") or "", pull["base"]["ref"], state,
             pull["updated_at"], merge_sha))
        for sha in [*commit_shas, *([merge_sha] if merge_sha else [])]:
            _link_commit(connection, sha, ref, state)


def collect_pulls(connection, repo: str, api_base: str, url: str, secrets, cutoff: datetime.datetime,
                  sleep=time.sleep):
    """cutoff 이후에 바뀐 PR을 하나씩 저장한다. 중간에 실패해도 저장한 PR은 다음에 다시 읽지 않는다."""
    session = make_session(Bearer(secrets["GIT_TOKEN"]) if secrets.get("GIT_TOKEN") else None)
    base = f"{api_base.rstrip('/')}/repos/{slug(url)}/pulls"
    for pull in _pages(session, base, {"state": "all", "sort": "updated", "direction": "desc"}, sleep):
        if datetime.datetime.fromisoformat(pull["updated_at"]) < cutoff:
            break
        ref = f"pr:{repo}#{pull['number']}"
        stored = connection.execute("SELECT updated_at FROM changes WHERE ref = ?", (ref,)).fetchone()
        if stored and stored["updated_at"] == pull["updated_at"]:
            continue
        shas = [c["sha"] for c in _pages(session, f"{base}/{pull['number']}/commits", {}, sleep)]
        save_pull(connection, ref, pull, shas)


def recompute_reverts(connection, repos: dict):
    """DB 전체에서 commits.reverted, changes.reverted/is_revert를 다시 계산한다. repos는 {이름: URL}."""
    commits = connection.execute("SELECT sha, change_ref, message FROM commits").fetchall()
    changes = connection.execute("SELECT ref, title, body, state, merge_sha FROM changes").fetchall()
    shas = sorted(c["sha"] for c in commits)

    reverters = {}  # 대상 sha -> 그것을 되돌린 sha들
    for commit in commits:
        for target in REVERTS_COMMIT.findall(commit["message"] or ""):
            i = bisect.bisect_left(shas, target)  # 앞부분이 같은 sha는 정렬하면 이어져 있다
            while i < len(shas) and shas[i].startswith(target):
                if shas[i] != commit["sha"]:
                    reverters.setdefault(shas[i], []).append(commit["sha"])
                i += 1
    memo = {}

    def commit_reverted(sha):
        if sha not in memo:
            memo[sha] = False  # 순환 방지
            memo[sha] = any(not commit_reverted(r) for r in reverters.get(sha, []))
        return memo[sha]

    names = {slug(url): name for name, url in repos.items()}
    linked, pointed_by, is_revert = {}, {}, set()
    for commit in commits:
        if commit["change_ref"] and commit["message"] is not None:
            linked.setdefault(commit["change_ref"], []).append(commit["sha"])
    for change in changes:
        if not change["ref"].startswith("pr:"):
            continue
        targets = REVERTS_PR.findall(change["body"] or "")
        if targets or (change["title"] or "").startswith(("Revert", "Reapply")):
            is_revert.add(change["ref"])
        own = change["ref"].removeprefix("pr:").rsplit("#", 1)[0]
        for other, number in targets:
            repo = names.get(other) if other else own
            pointed_by.setdefault(f"pr:{repo}#{number}", []).append(change)
    pr_memo = {}

    def pr_reverted(change_ref, merge_sha):
        if change_ref not in pr_memo:
            pr_memo[change_ref] = False
            own_commits = linked.get(change_ref, [])
            pr_memo[change_ref] = bool(
                (merge_sha and commit_reverted(merge_sha))
                or any(c["state"] == "merged" and not pr_reverted(c["ref"], c["merge_sha"])
                       for c in pointed_by.get(change_ref, []))
                or (own_commits and all(map(commit_reverted, own_commits))))
        return pr_memo[change_ref]

    with connection:
        connection.executemany("UPDATE commits SET reverted = ? WHERE sha = ?",
                               [(commit_reverted(sha), sha) for sha in shas])
        connection.executemany("UPDATE changes SET reverted = ?, is_revert = ? WHERE ref = ?",
                               [(pr_reverted(c["ref"], c["merge_sha"]), c["ref"] in is_revert, c["ref"])
                                for c in changes if c["ref"].startswith("pr:")])
