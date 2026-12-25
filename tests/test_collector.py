"""수집기·링커·접속 확인 시험 (spec v02 §5, §8의 4단계).

JIRA·GitHub·LLM은 127.0.0.1의 가짜 HTTP 서버, Git은 tmp_path의 실제 저장소, p4는 가짜 runner다.
"""
import base64
import datetime
import json
import logging
import os
import re
import subprocess
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from collector import github, jira, linker, perforce, sync
from collector.web import Bearer, HttpError, get_json, make_session
from common.config import load_config
from common.lock import file_lock
from common.meta import Meta
from db.connection import connect
from db.schema import init_search_db
from db.search_index import search_sections
from tests.conftest import REPO, example_config

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
SECRETS = {"JIRA_PAT": "jira-pat-SECRET", "JIRA_USER": "jira-user", "JIRA_PASSWORD": "jira-pw-SECRET",
           "GIT_USER": "git-user", "GIT_TOKEN": "git-token-SECRET", "P4USER": "p4-user",
           "P4PASSWD": "p4-pw-SECRET", "LLM_API_KEY": "llm-key-SECRET"}


def assert_no_secret(text):
    for name, value in SECRETS.items():
        if name.endswith(("PAT", "PASSWORD", "TOKEN", "PASSWD", "KEY")):
            assert value not in text, name


# ---- 가짜 HTTP 서버 ----

class Server:
    """handler(method, path, query, headers, body) → (status, JSON[, headers])"""

    def __init__(self, handler):
        requests_seen = self.requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                requests_seen.append((parts.path, query, dict(self.headers)))
                status, data, *headers = handler(self.command, parts.path, query, self.headers, body)
                payload = json.dumps(data).encode()
                self.send_response(status)
                for key, value in (headers[0] if headers else {}).items():
                    self.send_header(key, value)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = respond

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def issue(key, summary="제목", description="설명", comments=(), status="Open", resolution=None, duplicate_of=None,
          updated="2026-02-01T00:00:00.000+0900"):
    links = [{"type": {"name": "Duplicate"}, "outwardIssue": {"key": duplicate_of}}] if duplicate_of else []
    return {"key": key, "fields": {
        "summary": summary, "description": description, "updated": updated,
        "comment": {"comments": [{"body": c} for c in comments], "total": len(comments)},
        "status": {"name": status}, "resolution": {"name": resolution} if resolution else None,
        "issuelinks": links}}


class Fake:
    """JIRA(server/cloud), GitHub PR API, LLM을 흉내 낸다."""

    def __init__(self):
        self.issues, self.filtered, self.page_size = {}, [], 2
        self.pulls, self.pull_commits = [], {}
        self.fail = {}          # 경로 앞부분 → 상태 코드
        self.jqls = []

    def add(self, key, in_filter=True, **fields):
        self.issues[key] = issue(key, **fields)
        if in_filter and key not in self.filtered:
            self.filtered.append(key)

    def pr(self, number, commits=(), title="PR", body="", state="closed", merged=True, merge_sha=None,
           updated="2026-02-01T00:00:00Z", branch="main"):
        self.pulls = [p for p in self.pulls if p["number"] != number]
        self.pulls.append({"number": number, "title": title, "body": body, "state": state if merged else "open",
                           "merged_at": updated if merged else None, "merge_commit_sha": merge_sha,
                           "updated_at": updated, "base": {"ref": branch}})
        self.pull_commits[number] = list(commits)

    def handle(self, method, path, query, headers, body):
        for prefix, status in self.fail.items():
            if path.startswith(prefix):
                # 서버가 인증 헤더를 되돌려주는 최악의 경우
                return status, {"error": headers.get("authorization")}
        if path == "/chat/completions":
            message = {"content": "pong"}
            if body.get("tool_choice") == "required":
                message["tool_calls"] = [{"id": "1", "function": {"name": "ping", "arguments": "{}"}}]
            return 200, {"choices": [{"message": message}]}
        if path.startswith("/rest/api/2/"):
            return self.jira(path.removeprefix("/rest/api/2/"), query)
        if match := re.fullmatch(r"/api/repos/team/modem/pulls(?:/(\d+)/commits)?", path):
            if match[1]:
                items = [{"sha": s} for s in self.pull_commits[int(match[1])]]
            else:
                items = sorted(self.pulls, key=lambda p: p["updated_at"], reverse=True)
            page = int(query.get("page", 1))
            return 200, items[(page - 1) * self.page_size:page * self.page_size]
        return 404, {}

    def jira(self, path, query):
        if path in ("search", "search/jql"):
            jql = query["jql"]
            self.jqls.append(jql)
            if match := re.match(r"key in \(([^)]*)\)", jql):
                keys = match[1].split(",")
                if any(k not in self.issues for k in keys):
                    return 400, {"errorMessages": ["없는 키"]}
                found = [self.issues[k] for k in sorted(keys)]
            else:
                found = [self.issues[k] for k in sorted(self.filtered)]
            if path == "search":
                start = int(query.get("startAt", 0))
                return 200, {"issues": found[start:start + self.page_size], "total": len(found), "startAt": start}
            start = int(query.get("nextPageToken", 0))
            page = {"issues": found[start:start + self.page_size]}
            if start + self.page_size < len(found):
                page["nextPageToken"] = str(start + self.page_size)
            return 200, page
        key = path.removeprefix("issue/")
        return (200, self.issues[key]) if key in self.issues else (404, {})


@pytest.fixture
def fake():
    fake = Fake()
    fake.server = Server(fake.handle)
    yield fake
    fake.server.close()


# ---- 실제 Git 저장소 ----

class Repo:
    def __init__(self, root):
        self.url_path = root / "team" / "modem.git"
        self.work = root / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.url_path)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        self.git("config", "user.name", "dev")
        self.git("config", "user.email", "dev@example.com")
        self.git("remote", "add", "origin", str(self.url_path))

    def git(self, *args, env=None):
        return subprocess.run(["git", "-C", str(self.work), *args], check=True, capture_output=True, text=True,
                              env={**os.environ, **(env or {})}).stdout.strip()

    def commit(self, message, files=("l1/tx/a.c",), date="2026-02-01T00:00:00+00:00"):
        for name in files:
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text((path.read_text() if path.is_file() else "") + message + "\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, env={"GIT_COMMITTER_DATE": date})
        return self.git("rev-parse", "HEAD")

    def revert(self, sha, *options):
        self.git("revert", "--no-edit", *options, sha)
        return self.git("rev-parse", "HEAD")

    def push(self):
        self.git("push", "-q", "origin", "--all")


class Env:
    def __init__(self, tmp_path, config_file, fake, repo, api_type="server"):
        self.tmp, self.fake, self.repo = tmp_path, fake, repo
        data = example_config()
        data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
        data["backup"]["target_dir"] = str(tmp_path / "backup")
        data["jira"].update(base_url=fake.server.url, api_type=api_type, since="2025-01-01",
                            project_keys=["PROJ"])
        data["git"] = {"repos": {"modem": str(repo.url_path)}, "github_api_base": f"{fake.server.url}/api"}
        data["llm"]["base_url"] = fake.server.url
        self.data = data
        self.config_path = config_file(data)
        (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in SECRETS.items()))
        meta = tmp_path / "kb-data" / "meta"
        meta.mkdir(parents=True)
        (meta / "module-map.yaml").write_text('L1/TX: {paths: ["l1/tx/**", "l1/한글 폴더/**"]}\n', encoding="utf-8")
        self.now = NOW

    def sync(self, **options):
        options.setdefault("now", self.now)
        options.setdefault("sleep", lambda seconds: None)
        return sync.run_sync(load_config(self.config_path), **options)

    def query(self, sql, *parameters):
        connection = connect(self.tmp / "data" / "search.db")
        try:
            return [tuple(r) for r in connection.execute(sql, parameters)]
        finally:
            connection.close()

    def execute(self, sql):
        connection = connect(self.tmp / "data" / "search.db")
        connection.executescript(sql)
        connection.close()

    def state(self, source):
        rows = self.query("SELECT last_success_at, last_error FROM sync_state WHERE source = ?", source)
        return rows[0] if rows else (None, None)

    def reverted(self, sha):
        return self.query("SELECT reverted FROM commits WHERE sha = ?", sha)[0][0]

    def change(self, number):
        return self.query("SELECT state, reverted, is_revert FROM changes WHERE ref = ?", f"pr:modem#{number}")[0]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """사용자의 git 설정·프록시와 무관하게, 홈을 건드리지 않고 시험한다."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / "remote")


@pytest.fixture
def env(tmp_path, config_file, fake, repo):
    return Env(tmp_path, config_file, fake, repo)


# ---- JIRA (§5.1) ----

@pytest.mark.parametrize("api_type, path", [("server", "/rest/api/2/search"), ("cloud", "/rest/api/2/search/jql")])
def test_jira_reads_every_page_with_stable_order(tmp_path, config_file, fake, repo, api_type, path):
    env = Env(tmp_path, config_file, fake, repo, api_type)
    for n in range(1, 6):
        fake.add(f"PROJ-{n}", comments=[f"댓글 {n}"], duplicate_of="PROJ-1" if n == 2 else None)
    assert env.sync() == 0
    assert [r[0] for r in env.query("SELECT key FROM issues ORDER BY key")] == [f"PROJ-{n}" for n in range(1, 6)]
    assert fake.jqls[0] == 'filter = 12345 AND updated >= "2025-01-01" ORDER BY key'
    assert sum(p == path for p, _, _ in fake.server.requests) == 3
    assert env.query("SELECT duplicate_of, comments FROM issues WHERE key = 'PROJ-2'") == [
        ("PROJ-1", '["댓글 2"]')]
    scheme = next(h["Authorization"] for p, _, h in fake.server.requests if p == path).split()[0]
    assert scheme == ("Bearer" if api_type == "server" else "Basic")


def test_jira_fetches_comments_cut_off_by_search(env):
    env.fake.add("PROJ-1", comments=["첫 댓글"])
    env.fake.issues["PROJ-1"]["fields"]["comment"]["total"] = 2
    original = env.fake.jira
    env.fake.jira = lambda path, query: ((200, {"comments": [{"body": "둘째 댓글"}]})
                                         if path.endswith("/comment") else original(path, query))
    assert env.sync() == 0
    assert env.query("SELECT comments FROM issues") == [('["첫 댓글", "둘째 댓글"]',)]


@pytest.mark.parametrize("elapsed, expected", [
    (datetime.timedelta(minutes=30), "-40m"), (datetime.timedelta(minutes=30, seconds=1), "-41m")])
def test_jira_uses_relative_time_rounded_up_plus_overlap(env, elapsed, expected):
    env.fake.add("PROJ-1")
    assert env.sync() == 0
    env.fake.jqls.clear()
    env.now = NOW + elapsed
    assert env.sync() == 0
    assert env.fake.jqls[0] == f'filter = 12345 AND updated >= "{expected}" ORDER BY key'


def test_stored_issues_outside_filter_are_queried_again(env):
    env.fake.add("PROJ-1")
    env.fake.add("PROJ-2")
    assert env.sync() == 0
    env.fake.filtered.clear()                       # filter에서 빠짐
    env.fake.issues["PROJ-1"] = issue("PROJ-1", status="Reopened")
    env.fake.jqls.clear()
    assert env.sync() == 0
    assert env.fake.jqls[1] == 'key in (PROJ-1,PROJ-2) AND updated >= "-10m" ORDER BY key'
    assert env.query("SELECT status FROM issues WHERE key = 'PROJ-1'") == [("Reopened",)]


def test_bad_request_falls_back_to_each_key_and_skips_404(env):
    env.fake.add("PROJ-1")
    env.fake.add("PROJ-2")
    assert env.sync() == 0
    env.fake.filtered.clear()
    del env.fake.issues["PROJ-2"]                   # 삭제된 이슈 → key in 전체가 400
    env.fake.issues["PROJ-1"] = issue("PROJ-1", status="Resolved", updated="2026-02-02T00:00:00.000+0900")
    assert env.sync() == 0
    assert env.query("SELECT key, status FROM issues ORDER BY key") == [
        ("PROJ-1", "Resolved"), ("PROJ-2", "Open")]
    assert {"/rest/api/2/issue/PROJ-1", "/rest/api/2/issue/PROJ-2"} <= {p for p, _, _ in env.fake.server.requests}


def test_changed_issues_are_searchable(env):
    env.fake.add("PROJ-1", summary="송신 실패", description="# 켠다\nNV_TX_ISSUE 확인")
    assert env.sync() == 0
    connection = connect(env.tmp / "data" / "search.db")
    assert [r["page"] for r in search_sections(connection, "NV_TX_ISSUE")] == ["PROJ-1"]
    connection.close()


def test_issue_saved_but_not_indexed_is_indexed_next_time(env):
    """1-hop 이슈는 다음 조회 결과에 다시 나오지 않아도 색인되어야 한다."""
    env.fake.add("PROJ-1")
    assert env.sync() == 0
    env.execute("DELETE FROM sections")
    env.fake.filtered.clear()
    env.fake.jira = lambda path, query: (200, {"issues": [], "total": 0})
    assert env.sync() == 0
    assert env.query("SELECT page FROM sections") == [("PROJ-1",)]


# ---- commit (§5.2) ----

def test_commit_files_keep_korean_and_spaces_and_get_modules(env):
    sha = env.repo.commit("여러 줄\n\n본문", files=("l1/한글 폴더/파일 이름.c", "docs/readme.md"))
    env.repo.push()
    assert env.sync() == 0
    assert env.query("SELECT path, module FROM commit_files WHERE sha = ? ORDER BY path", sha) == [
        ("docs/readme.md", None), ("l1/한글 폴더/파일 이름.c", "L1/TX")]
    assert env.query("SELECT message FROM commits WHERE sha = ?", sha) == [("여러 줄\n\n본문",)]


def test_git_log_runs_once_regardless_of_commit_count(env, monkeypatch):
    for n in range(20):
        env.repo.commit(f"c{n}")
    env.repo.push()
    calls = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda args, **k: (calls.append(args), real(args, **k))[1])
    assert env.sync() == 0
    assert sum("log" in args or "rev-list" in args or "show" in args for args in calls) == 1
    assert env.query("SELECT COUNT(*) FROM commits") == [(20,)]


def test_old_commit_merged_late_is_collected(env):
    env.repo.commit("base")
    env.repo.push()
    assert env.sync() == 0
    env.repo.git("checkout", "-q", "-b", "feature")
    old = env.repo.commit("14일 전 작업", date="2026-02-15T00:00:00+00:00")
    env.repo.git("checkout", "-q", "main")
    env.repo.git("merge", "-q", "--no-ff", "feature", "-m", "merge")
    env.repo.push()
    assert env.sync() == 0
    assert env.query("SELECT 1 FROM commits WHERE sha = ?", old)


def test_first_collection_filters_by_since_even_behind_newer_commit(env):
    env.repo.commit("since 전", date="2024-12-31T23:59:00+00:00")
    first_day = env.repo.commit("since 당일", date="2025-01-01T00:00:00+00:00")
    env.repo.commit("시계가 늦은 옛 commit", date="2024-01-01T00:00:00+00:00")
    after = env.repo.commit("이후")
    env.repo.push()
    assert env.sync() == 0
    assert {r[0] for r in env.query("SELECT sha FROM commits")} == {first_day, after}


def test_recreated_search_db_collects_everything_again_ignoring_marks(env):
    sha = env.repo.commit("PROJ-1 fix")
    env.repo.push()
    env.fake.add("PROJ-1")
    assert env.sync() == 0
    mirror = env.tmp / "mirrors" / "modem.git"
    marks = subprocess.run(["git", f"--git-dir={mirror}", "for-each-ref", "--format=%(refname) %(objectname)",
                            "refs/kb/collected"], capture_output=True, text=True).stdout.split()
    assert marks == ["refs/kb/collected/main", sha]
    for path in (env.tmp / "data").glob("search.db*"):
        path.unlink()
    assert env.sync() == 0
    assert env.query("SELECT sha FROM commits") == [(sha,)] and env.query("SELECT key FROM issues") == [("PROJ-1",)]


def test_empty_repository_is_not_an_error(env):
    assert env.sync() == 0
    assert env.query("SELECT COUNT(*) FROM commits") == [(0,)]


@pytest.mark.parametrize("table, source", [("commit_files", "github:modem"), ("issues", "jira")])
def test_failed_db_save_keeps_marks_and_is_collected_next_time(env, table, source):
    env.fake.add("PROJ-1")
    env.repo.commit("base")
    env.repo.push()
    assert env.sync() == 0
    before = env.state(source)[0]
    env.fake.add("PROJ-2")
    sha = env.repo.commit("new")
    env.repo.push()
    env.execute(f"CREATE TRIGGER broken BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    env.now = NOW + datetime.timedelta(hours=1)
    assert env.sync() == 1
    assert env.state(source)[0] == before and "disk full" in env.state(source)[1]
    env.execute("DROP TRIGGER broken")
    assert env.sync() == 0
    assert env.query("SELECT 1 FROM commits WHERE sha = ?", sha) and env.query("SELECT 1 FROM issues WHERE key='PROJ-2'")
    assert env.state(source) == (env.now.isoformat(), None)


# ---- PR ----

def test_pr_links_are_the_same_whether_pr_or_commit_comes_first(env):
    env.repo.commit("base")
    env.repo.push()
    env.repo.git("checkout", "-q", "-b", "feature")
    sha = env.repo.commit("PROJ-7 작업")
    env.fake.pr(1, commits=[sha], title="PROJ-8 PR")          # PR이 먼저: branch는 아직 없음
    assert env.sync() == 0
    assert env.query("SELECT message, change_ref FROM commits WHERE sha = ?", sha) == [(None, "pr:modem#1")]
    env.repo.push()                                            # commit이 나중
    assert env.sync() == 0
    first = env.query("SELECT sha, change_ref, message FROM commits WHERE sha = ?", sha)
    links = env.query("SELECT * FROM issue_links ORDER BY 1, 2")

    for path in (env.tmp / "data").glob("search.db*"):
        path.unlink()
    env.fake.pulls, saved = [], env.fake.pulls
    assert env.sync() == 0                                     # commit이 먼저
    env.fake.pulls = saved
    env.fake.pr(1, commits=[sha], title="PROJ-8 PR", updated="2026-03-02T00:00:00Z")
    assert env.sync() == 0                                     # PR이 나중
    assert env.query("SELECT sha, change_ref, message FROM commits WHERE sha = ?", sha) == first
    assert env.query("SELECT * FROM issue_links ORDER BY 1, 2") == links == [
        ("PROJ-7", "pr:modem#1"), ("PROJ-8", "pr:modem#1")]


def test_pr_pages_are_read_until_older_than_last_success_minus_overlap(env):
    for n in range(1, 6):
        env.fake.pr(n, updated=f"2026-02-0{n}T00:00:00Z")
    env.fake.pr(9, updated="2024-12-31T00:00:00Z")             # since 이전
    assert env.sync() == 0
    assert env.query("SELECT COUNT(*) FROM changes") == [(5,)]
    env.fake.pr(1, title="겹침 구간", updated="2026-03-01T11:51:00Z")   # 12:00 - 10분 뒤
    env.fake.pr(2, title="구간 밖", updated="2026-03-01T11:49:00Z")
    env.now = NOW + datetime.timedelta(minutes=30)
    assert env.sync() == 0
    assert env.query("SELECT title FROM changes WHERE ref IN ('pr:modem#1','pr:modem#2') ORDER BY ref") == [
        ("겹침 구간",), ("PR",)]


def test_commit_in_closed_pr_moves_to_the_merged_one(env):
    sha = env.repo.commit("work")
    env.repo.push()
    env.fake.pr(1, commits=[sha], merged=False, state="closed")
    env.fake.pr(2, commits=[sha])
    assert env.sync() == 0
    assert env.query("SELECT change_ref FROM commits WHERE sha = ?", sha) == [("pr:modem#2",)]
    env.fake.pr(3, commits=[sha])                              # release용 PR이 가져가지 않는다
    assert env.sync() == 0
    assert env.query("SELECT change_ref FROM commits WHERE sha = ?", sha) == [("pr:modem#2",)]


# ---- revert ----

def test_revert_of_revert_makes_the_original_valid_again(env):
    env.repo.commit("base")
    original = env.repo.commit("PROJ-1 fix")
    first = env.repo.revert(original)
    env.repo.push()
    env.fake.pr(1, commits=[original], merge_sha=original)
    assert env.sync() == 0
    assert env.reverted(original) == 1 and env.change(1)[1] == 1
    second = env.repo.revert(first)
    env.repo.push()
    assert env.sync() == 0
    assert (env.reverted(original), env.reverted(first), env.reverted(second)) == (0, 1, 0)
    assert env.change(1) == ("merged", 0, 0)


def test_squash_merge_revert(env):
    env.repo.commit("base")
    env.repo.git("checkout", "-q", "-b", "feature")
    part = env.repo.commit("조각")
    env.repo.push()
    env.repo.git("checkout", "-q", "main")
    env.repo.git("merge", "-q", "--squash", "feature")
    squash = env.repo.commit("PROJ-1 squash (#1)", files=())
    env.repo.revert(squash)
    env.repo.push()
    env.fake.pr(1, commits=[part], merge_sha=squash)
    assert env.sync() == 0
    assert env.change(1)[1] == 1 and env.reverted(squash) == 1


def test_merge_commit_revert(env):
    env.repo.commit("base")
    env.repo.git("checkout", "-q", "-b", "feature")
    part = env.repo.commit("조각", files=("l1/tx/feature.c",))
    env.repo.git("checkout", "-q", "main")
    env.repo.git("merge", "-q", "--no-ff", "feature", "-m", "Merge pull request #1")
    merge = env.repo.git("rev-parse", "HEAD")
    env.repo.revert(merge, "-m", "1")
    env.repo.push()
    env.fake.pr(1, commits=[part], merge_sha=merge)
    assert env.sync() == 0
    assert env.change(1)[1] == 1 and env.reverted(merge) == 1 and env.reverted(part) == 0


def test_pr_is_reverted_when_all_its_commits_are(env):
    env.repo.commit("base")
    one = env.repo.commit("one", files=("l1/tx/one.c",))
    two = env.repo.commit("two", files=("l1/tx/two.c",))
    env.repo.revert(one)
    env.repo.push()
    env.fake.pr(1, commits=[one, two])
    assert env.sync() == 0
    assert env.change(1)[1] == 0
    env.repo.revert(two)
    env.repo.push()
    assert env.sync() == 0
    assert env.change(1)[1] == 1


@pytest.mark.parametrize("reference", ["Reverts #1", "Reverts team/modem#1"])
def test_revert_pr_is_not_a_fix_even_with_the_jira_key(env, reference):
    env.fake.pr(1, title="PROJ-1 fix")
    env.fake.pr(2, title='Revert "PROJ-1 fix"', body=f"{reference}\nPROJ-1")
    assert env.sync() == 0
    assert env.change(1) == ("merged", 1, 0) and env.change(2) == ("merged", 0, 1)
    valid = env.query("SELECT ref FROM issue_links JOIN changes ON ref = change_ref WHERE issue_key = 'PROJ-1'"
                      " AND state = 'merged' AND reverted = 0 AND is_revert = 0")
    assert valid == []
    env.fake.pr(3, title='Reapply "PROJ-1 fix"', body="Reverts #2",
                updated="2026-03-02T00:00:00Z")                 # revert PR을 되돌리면 원 PR이 다시 유효
    assert env.sync() == 0
    assert env.change(1)[1] == 0 and env.change(2)[1] == 1 and env.change(3)[2] == 1


def test_open_revert_pr_does_not_revert(env):
    env.fake.pr(1)
    env.fake.pr(2, body="Reverts #1", merged=False)
    assert env.sync() == 0
    assert env.change(1)[1] == 0


# ---- 1-hop 링크 (§5.4) ----

def test_key_pattern_ignores_look_alikes():
    pattern = linker.key_pattern(["PROJ", "AB2"])
    text = "UTF-8 SHA-256 CAT-4 XPROJ-1 _PROJ-2 PROJ-3a AB2-10, PROJ-11번 (PROJ-12)"
    assert pattern.findall(text) == ["PROJ-3", "AB2-10", "PROJ-11", "PROJ-12"]


def test_only_l1_changes_fetch_issues_and_only_one_hop(env):
    env.repo.commit("base", files=("base.txt",))
    env.repo.commit("PROJ-20 L1 수정 UTF-8", files=("l1/tx/a.c", "app/ui.c"))
    env.repo.commit("PROJ-30 UI 수정", files=("app/ui.c",))
    sha = env.repo.commit("키 없는 L1 commit")
    env.repo.push()
    env.fake.pr(4, commits=[sha], title="PROJ-40 L1 PR")
    env.fake.add("PROJ-20", in_filter=False, description="PROJ-21 참고", duplicate_of="PROJ-22")
    for key in ("PROJ-21", "PROJ-22", "PROJ-30", "PROJ-40"):
        env.fake.add(key, in_filter=False)
    assert env.sync() == 0
    assert [r[0] for r in env.query("SELECT key FROM issues ORDER BY key")] == ["PROJ-20", "PROJ-40"]
    assert env.query("SELECT page FROM sections WHERE page = 'PROJ-20'")
    asked = {p.rsplit("/", 1)[1] for p, _, _ in env.fake.server.requests if "/issue/" in p}
    assert asked == {"PROJ-20", "PROJ-40"}
    # PR 정보가 없는 직접 push는 링크하지 않는다
    assert env.query("SELECT * FROM issue_links") == [("PROJ-40", "pr:modem#4")]


def test_missing_l1_issue_is_skipped(env):
    env.repo.commit("PROJ-999 fix")
    env.repo.push()
    assert env.sync() == 0
    assert env.query("SELECT key FROM issues") == []


# ---- Perforce (§5.3) ----

def p4_output(numbers_to_files):
    calls = []

    def runner(args, environment):
        calls.append((args, environment))
        if "changes" in args:
            return "".join(f"... change {n}\n... desc 요약\n\n" for n in numbers_to_files)
        number = int(args[-1])
        files = "".join(f"... depotFile{i} {f}\n... rev{i} 1\n" for i, f in enumerate(numbers_to_files[number]))
        return f"... change {number}\n... time 1767225600\n... desc PROJ-5 수정\n두 번째 줄\n\n{files}"
    return runner, calls


def test_perforce_saves_changelists_and_skips_stored_ones(env):
    env.data["perforce"] = {"enabled": True, "port": "ssl:p4:1666", "paths": ["//depot/l1/..."]}
    env.config_path.write_text(yaml.safe_dump(env.data))
    (env.tmp / "kb-data" / "meta" / "module-map.yaml").write_text('L1/TX: {paths: ["depot/l1/**"]}\n')
    env.fake.add("PROJ-5", in_filter=False)
    runner, calls = p4_output({123: ["//depot/l1/tx 폴더/a.c", "//depot/l1/b.c"]})
    assert env.sync(p4_runner=runner) == 0
    assert env.query("SELECT ref, title, state, merge_sha FROM changes") == [
        ("p4:123", "PROJ-5 수정", "merged", "p4:123")]
    assert env.query("SELECT message FROM commits") == [("PROJ-5 수정\n두 번째 줄",)]
    assert env.query("SELECT path, module FROM commit_files ORDER BY path") == [
        ("//depot/l1/b.c", "L1/TX"), ("//depot/l1/tx 폴더/a.c", "L1/TX")]
    assert env.query("SELECT * FROM issue_links") == [("PROJ-5", "p4:123")]
    assert env.query("SELECT key FROM issues") == [("PROJ-5",)]
    args, environment = calls[0]
    assert args[-1] == "//depot/l1/...@2025/01/01,@now"
    assert environment["P4PASSWD"] == SECRETS["P4PASSWD"] and SECRETS["P4PASSWD"] not in str([a for a, _ in calls])
    calls.clear()
    assert env.sync(p4_runner=runner) == 0
    assert [a for a, _ in calls if "describe" in a] == []
    assert calls[0][0][-1] == "//depot/l1/...@2026/02/28,@now"


def test_perforce_is_off_by_default(env):
    assert env.sync(p4_runner=lambda *a: pytest.fail("p4를 부르면 안 된다")) == 0
    assert env.state("perforce") == (None, None)


def test_missing_p4_is_reported(monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(perforce.PerforceError):
        perforce.run_p4(["info"], {"PATH": "/nonexistent"})


# ---- sync_state와 오류 격리 ----

def test_one_failing_source_does_not_stop_the_others(env, caplog):
    env.fake.add("PROJ-1")
    env.repo.commit("base")
    env.repo.push()
    env.fake.fail = {"/rest/": 500}
    with caplog.at_level(logging.INFO):
        assert env.sync() == 1
    assert env.state("jira")[0] is None and "HTTP 500" in env.state("jira")[1]
    assert env.state("github:modem") == (NOW.isoformat(), None)
    assert env.query("SELECT COUNT(*) FROM commits") == [(1,)]
    assert_no_secret(caplog.text + env.state("jira")[1])
    env.fake.fail = {"/api/": 401}
    env.now = NOW + datetime.timedelta(hours=1)
    assert env.sync() == 1
    assert env.state("jira") == (env.now.isoformat(), None)
    assert env.state("github:modem")[0] == NOW.isoformat()      # 마지막 성공 시각은 남는다
    assert "HTTP 401" in env.state("github:modem")[1]


def test_secrets_in_error_messages_are_masked(env, caplog, monkeypatch):
    def leak(*args, **kwargs):
        raise RuntimeError(f"실패: {SECRETS['GIT_TOKEN']} {SECRETS['JIRA_PAT']}")

    monkeypatch.setattr(github, "collect_commits", leak)
    with caplog.at_level(logging.INFO):
        assert env.sync() == 1
    assert "***" in env.state("github:modem")[1]
    assert_no_secret(caplog.text + env.state("github:modem")[1])


def test_reconcile_runs_after_collection_and_before_indexing(env):
    env.fake.add("PROJ-1")
    seen = []

    def reconcile(config, connection):
        seen.append((config.jira.filter_id,
                     connection.execute("SELECT COUNT(*) FROM issues").fetchone()[0],
                     connection.execute("SELECT COUNT(*) FROM sections").fetchone()[0],
                     env.state("jira")[0]))
        raise RuntimeError("사례 LLM 실패")

    assert env.sync(reconcile=reconcile) == 1
    assert seen == [(12345, 1, 0, None)]                        # 수집 뒤, 색인·상태 저장 전
    assert env.state("jira") == (NOW.isoformat(), None)         # 상태 저장을 막지 않는다
    assert env.query("SELECT page FROM sections") == [("PROJ-1",)]


def test_reconcile_still_runs_when_a_source_fails(env):
    env.fake.fail = {"/rest/": 500}
    seen = []
    assert env.sync(reconcile=lambda *a: seen.append(1)) == 1
    assert seen == [1]


def test_busy_index_lock_exits_0_without_collecting(env):
    with file_lock(env.tmp / "data" / "index.lock"):
        assert sync.main(["--config", str(env.config_path), "--once"]) == 0
    assert env.fake.server.requests == []


# ---- HTTP와 인증 ----

@pytest.mark.parametrize("status", [429, 503])
def test_http_retries_then_fails(status):
    server = Server(lambda *a: (status, {}))
    delays = []
    with pytest.raises(HttpError) as error:
        get_json(make_session(), server.url, sleep=delays.append)
    server.close()
    assert error.value.status == status and delays == [1, 3] and len(server.requests) == 3


def test_token_is_not_sent_to_another_host_after_redirect():
    target = Server(lambda *a: (200, {"ok": True}))
    moved = target.url.replace("127.0.0.1", "localhost")
    source = Server(lambda *a: (302, {}, {"Location": moved}))
    assert get_json(make_session(Bearer("secret-token")), source.url) == {"ok": True}
    source.close()
    target.close()
    assert source.requests[0][2]["Authorization"] == "Bearer secret-token"
    assert "Authorization" not in target.requests[0][2]


def test_git_token_reaches_server_but_not_argv_or_config(env, monkeypatch):
    """git http-backend를 Basic 인증 뒤에 두고 실제 fetch한다."""
    env.repo.commit("base")
    env.repo.push()
    expected = "Basic " + base64.b64encode(f"git-user:{SECRETS['GIT_TOKEN']}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def run(self):
            if self.headers.get("authorization") != expected:
                self.send_response(401)
                self.send_header("www-authenticate", 'Basic realm="git"')
                self.send_header("content-length", "0")
                self.end_headers()
                return
            parts = urlsplit(self.path)
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            done = subprocess.run(["git", "http-backend"], input=body, capture_output=True, env={
                "PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": str(env.tmp / "remote"), "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": parts.path, "QUERY_STRING": parts.query, "REQUEST_METHOD": self.command,
                "CONTENT_TYPE": self.headers.get("content-type", ""), "CONTENT_LENGTH": str(len(body)),
                "HTTP_CONTENT_ENCODING": self.headers.get("content-encoding", ""),
                "GIT_PROTOCOL": self.headers.get("git-protocol", "")})
            head, _, payload = done.stdout.partition(b"\r\n\r\n")
            self.send_response(200)
            for line in head.decode().splitlines():
                key, _, value = line.partition(": ")
                if key != "Status":
                    self.send_header(key, value)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = run

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env.data["git"]["repos"]["modem"] = f"http://127.0.0.1:{server.server_port}/team/modem.git"
    env.config_path.write_text(yaml.safe_dump(env.data))
    commands, environments = [], []
    real = subprocess.run

    def spy(args, **kwargs):
        commands.append(args)
        environments.append(kwargs.get("env") or {})
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    try:
        assert env.sync() == 0, env.state("github:modem")
    finally:
        server.shutdown()
        server.server_close()
    assert env.query("SELECT COUNT(*) FROM commits") == [(1,)]
    assert_no_secret(str(commands))
    assert_no_secret((env.tmp / "mirrors" / "modem.git" / "config").read_text())
    askpass = next(e["GIT_ASKPASS"] for e in environments if "GIT_ASKPASS" in e)
    assert not os.path.exists(askpass)                         # 임시 스크립트는 지운다


# ---- CLI (subprocess) ----

def cli(env, *args):
    return subprocess.run([sys.executable, "-m", *args, "--config", str(env.config_path)], cwd=REPO,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(env.tmp), "GIT_CONFIG_NOSYSTEM": "1"},
                          capture_output=True, text=True, timeout=120)


def test_sync_cli(env):
    env.fake.add("PROJ-1")
    env.repo.commit("PROJ-1 fix")
    env.repo.push()
    done = cli(env, "collector.sync", "--once")
    assert done.returncode == 0, done.stderr
    assert env.query("SELECT key FROM issues") == [("PROJ-1",)] and env.query("SELECT COUNT(*) FROM commits") == [(1,)]
    env.fake.fail = {"/rest/": 403, "/api/": 403}
    done = cli(env, "collector.sync", "--once")
    assert done.returncode == 1 and "HTTP 403" in done.stderr
    assert_no_secret(done.stdout + done.stderr + env.state("jira")[1] + env.state("github:modem")[1])


def test_check_connections_cli(env):
    done = cli(env, "scripts.check_connections")
    assert done.returncode == 0, done.stdout + done.stderr
    assert [line.split()[1] for line in done.stdout.splitlines()] == [
        "jira", "git:modem", "github-api:modem", "llm", "llm"]
    assert_no_secret(done.stdout + done.stderr)


def test_check_connections_cli_reports_failures_without_secrets(env):
    env.fake.fail = {"/rest/": 401, "/chat/": 401}
    env.data["git"]["repos"]["modem"] = str(env.tmp / "missing" / "team" / "modem.git")
    env.config_path.write_text(yaml.safe_dump(env.data))
    done = cli(env, "scripts.check_connections")
    lines = done.stdout.splitlines()
    assert done.returncode == 1
    assert [line.split()[0] for line in lines] == ["FAIL", "FAIL", "OK", "FAIL", "FAIL"]
    assert_no_secret(done.stdout + done.stderr)


# ---- loop 4 수정 ----

def test_abbreviated_revert_sha_matches_only_that_prefix(env):
    connection = init_search_db(env.tmp / "data" / "search.db")
    target, neighbour, other = "abc1234" + "0" * 33, "abc1235" + "0" * 33, "abc1234" + "f" * 33
    with connection:
        connection.executemany("INSERT INTO commits(sha, message) VALUES (?, ?)", [
            (target, "a"), (neighbour, "b"), (other, "c"), ("f" * 40, "This reverts commit abc1234.")])
    github.recompute_reverts(connection, {})
    assert [r["sha"] for r in connection.execute("SELECT sha FROM commits WHERE reverted = 1 ORDER BY sha")] == [
        target, other]
    connection.close()


def test_pulls_saved_before_a_failure_are_not_read_again(env):
    for n in range(1, 4):
        env.fake.pr(n, commits=[f"{n}" * 40], updated=f"2026-02-0{n}T00:00:00Z")
    env.fake.fail = {"/api/repos/team/modem/pulls/1/commits": 500}     # 최신(3, 2)을 저장한 뒤 실패
    assert env.sync() == 1
    assert env.query("SELECT ref FROM changes ORDER BY ref") == [("pr:modem#2",), ("pr:modem#3",)]
    assert env.state("github:modem")[0] is None
    env.fake.fail = {}
    env.fake.server.requests.clear()
    assert env.sync() == 0
    asked = [p for p, q, _ in env.fake.server.requests if p.endswith("/commits") and q["page"] == "1"]
    assert asked == ["/api/repos/team/modem/pulls/1/commits"]
    assert env.query("SELECT change_ref FROM commits WHERE sha = ?", "1" * 40) == [("pr:modem#1",)]


@pytest.mark.parametrize("merged_order", [(2, 3), (3, 2)])
def test_shared_commit_goes_to_the_same_pr_in_any_save_order(env, merged_order):
    connection = init_search_db(env.tmp / "data" / "search.db")
    for number in merged_order:
        pull = {"number": number, "merged_at": "x", "state": "closed", "updated_at": "x", "base": {"ref": "main"}}
        github.save_pull(connection, f"pr:modem#{number}", pull, ["a" * 40])
    assert connection.execute("SELECT change_ref FROM commits").fetchone()[0] == "pr:modem#2"
    connection.close()


def test_forbidden_issue_is_skipped_but_forbidden_filter_fails(env):
    env.repo.commit("PROJ-50 fix")
    env.repo.push()
    env.fake.add("PROJ-50", in_filter=False)
    env.fake.fail = {"/rest/api/2/issue/PROJ-50": 403}
    assert env.sync() == 0
    assert env.query("SELECT key FROM issues") == []
    env.fake.fail = {"/rest/api/2/search": 403}
    assert env.sync() == 1
    assert "HTTP 403" in env.state("jira")[1]


def test_link_disappears_when_key_is_removed_from_pr_body(env):
    env.fake.pr(1, body="PROJ-1 PROJ-2")
    assert env.sync() == 0
    assert env.query("SELECT issue_key FROM issue_links ORDER BY 1") == [("PROJ-1",), ("PROJ-2",)]
    env.fake.pr(1, body="PROJ-2", updated="2026-03-02T00:00:00Z")
    assert env.sync() == 0
    assert env.query("SELECT issue_key FROM issue_links") == [("PROJ-2",)]


# ---- 리뷰 v02 회귀 시험 ----

def authorization(fake, path):
    return next(h["Authorization"] for p, _, h in fake.server.requests if p == path)


def test_cloud_uses_basic_with_user_and_password_even_when_pat_is_set(tmp_path, config_file, fake, repo):
    from common.env import load_env
    env = Env(tmp_path, config_file, fake, repo, "cloud")
    fake.add("PROJ-1")
    secrets = load_env(tmp_path, SECRETS)
    assert secrets["JIRA_USER"] == "jira-user" and secrets["JIRA_PAT"]  # PAT이 있어도 user/password를 지우지 않는다
    assert env.sync() == 0
    header = authorization(fake, "/rest/api/2/search/jql")
    assert base64.b64decode(header.removeprefix("Basic ")).decode() == "jira-user:jira-pw-SECRET"


def test_server_with_pat_uses_bearer_not_basic(env):
    env.fake.add("PROJ-1")
    assert env.sync() == 0
    assert authorization(env.fake, "/rest/api/2/search") == f"Bearer {SECRETS['JIRA_PAT']}"


def test_merge_commit_of_branch_older_than_since_stores_files(env):
    env.repo.commit("base", files=("docs/readme.md",), date="2024-12-01T00:00:00+00:00")
    env.repo.git("checkout", "-q", "-b", "feature")
    old = env.repo.commit("old work", files=("l1/tx/a.c",), date="2024-12-20T00:00:00+00:00")
    env.repo.git("checkout", "-q", "main")
    env.repo.git("merge", "-q", "--no-ff", "feature", "-m", "merge feature",)
    merge = env.repo.git("rev-parse", "HEAD")
    env.repo.push()
    assert env.sync() == 0
    # since(2025-01-01) 이전의 old는 빠지고, 그 뒤에 만든 merge commit만 first-parent 기준 파일과 함께 저장된다.
    assert env.query("SELECT sha FROM commits WHERE sha IN (?, ?)", old, merge) == [(merge,)]
    assert env.query("SELECT path, module FROM commit_files WHERE sha = ?", merge) == [("l1/tx/a.c", "L1/TX")]


@pytest.mark.parametrize("url, expected", [
    ("git@github.example.com:team/modem.git", "team/modem"),
    ("ssh://git@github.example.com/team/modem.git", "team/modem"),
    ("https://github.example.com/team/modem.git/", "team/modem"),
    ("/srv/git/team/modem.git", "team/modem"),
])
def test_slug_handles_scp_style_urls(url, expected):
    assert github.slug(url) == expected


def test_perforce_parses_every_field_and_keeps_only_desc_multiline():
    output = ("... change 7\n... time 1767225600\n... desc PROJ-5 fix\nsecond line\n\nthird after blank\n"
              "... stream //depot/main\n... depotFile0 //depot/l1/tx/a.c\n... movedFile0 //depot/l1/tx/old.c\n"
              "... depotFile1 //depot/l1/tx/b.c\n\n\n... change 8\n... desc other\n\n")
    first, second = perforce.records(output)
    assert first["desc"] == "PROJ-5 fix\nsecond line\n\nthird after blank"
    assert first["stream"] == "//depot/main"
    assert first["depotFile0"] == "//depot/l1/tx/a.c" and first["movedFile0"] == "//depot/l1/tx/old.c"
    assert first["depotFile1"] == "//depot/l1/tx/b.c"
    assert second == {"change": "8", "desc": "other"}


def test_perforce_skips_empty_describe_output(env):
    env.data["perforce"] = {"enabled": True, "port": "ssl:p4:1666", "paths": ["//depot/l1/..."]}
    env.config_path.write_text(yaml.safe_dump(env.data))
    (env.tmp / "kb-data" / "meta" / "module-map.yaml").write_text('L1/TX: {paths: ["depot/l1/**"]}\n')
    runner, _ = p4_output({1: ["//depot/l1/a.c"], 2: ["//depot/l1/b.c"]})
    empty_for_2 = lambda args, environment: "" if args[-1] == "2" and "describe" in args else runner(args, environment)
    assert env.sync(p4_runner=empty_for_2) == 0
    assert env.query("SELECT ref FROM changes") == [("p4:1",)]


def test_unchanged_issues_from_per_key_fallback_are_not_saved_again(env, monkeypatch):
    for key in ("PROJ-1", "PROJ-2", "PROJ-3"):
        env.fake.add(key)
    assert env.sync() == 0
    env.fake.filtered.clear()
    del env.fake.issues["PROJ-2"]                   # key in (...) 전체가 400
    env.fake.issues["PROJ-1"] = issue("PROJ-1", status="Resolved", updated="2026-02-02T00:00:00.000+0900")
    saved, real = [], jira.save_issues

    def spy(connection, rows):
        rows = list(rows)
        saved.extend(row["key"] for row in rows)
        real(connection, rows)

    monkeypatch.setattr(jira, "save_issues", spy)
    assert env.sync() == 0
    assert env.query("SELECT key, status FROM issues ORDER BY key") == [
        ("PROJ-1", "Resolved"), ("PROJ-2", "Open"), ("PROJ-3", "Open")]
    assert saved == ["PROJ-1"]  # PROJ-3은 updated_at이 같아 다시 저장·색인하지 않는다


@pytest.mark.parametrize("elapsed, overlap, expected", [
    (datetime.timedelta(0), 0, "-1m"), (datetime.timedelta(minutes=-5), 0, "-1m"),
    (datetime.timedelta(minutes=-5), 10, "-10m"), (datetime.timedelta(minutes=30), 0, "-30m")])
def test_updated_since_never_goes_below_one_minute_or_negative(elapsed, overlap, expected):
    config = types.SimpleNamespace(since="2025-01-01")
    assert jira.updated_since(config, NOW, NOW + elapsed, overlap) == expected
