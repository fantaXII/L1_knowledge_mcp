"""spec §2: 설정 엄격 검증, 시크릿, 잠금, meta 판정, LLM 클라이언트."""
import http.client
import json
import logging
import subprocess
import sys
import threading
import unicodedata
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from common.config import ConfigError, load_config
from common.env import RedactingFormatter, load_env, redact_secrets
from common.llm import LLMClient, LLMError
from common.lock import LockBusy, file_lock
from common.meta import Meta, normalize_path
from conftest import REPO, example_config

DELETE = object()


def changed(dotted, value):
    data = example_config()
    *parents, key = dotted.split(".")
    node = data
    for parent in parents:
        node = node[parent]
    if value is DELETE:
        del node[key]
    else:
        node[key] = value
    return data


def test_repository_example_config_is_valid():
    config = load_config(REPO / "config.yaml")
    assert config.jira.project_keys == ["PROJ"]
    assert config.paths.kb_data == (REPO.parent / "kb-data").resolve()


# spec §2.2의 규칙마다 하나 이상
REJECTED = [
    ("unknown_top", 1), ("jira.filterid", 1), ("polling.interval_minutes", 30), ("wiki.build_at", "01:00"),
    ("backup.at", "03:00"), ("jira.project_key_regex", "x"),
    ("jira.base_url", DELETE), ("wiki", DELETE), ("wiki", []),
    ("polling.overlap_minutes", -1), ("polling.overlap_minutes", 1.5), ("polling.overlap_minutes", True),
    ("jira.api_type", "datacenter"), ("jira.since", "2025/01/01"), ("jira.since", "2025-13-01"),
    ("jira.since", "20250101"), ("jira.project_keys", []), ("jira.project_keys", "PROJ"),
    ("llm.max_output_tokens", 1023), ("llm.timeout_seconds", 0), ("llm.timeout_seconds", float("inf")),
    ("llm.timeout_seconds", float("nan")), ("perforce.port", 1666), ("perforce.port", ["a"]), ("llm.token_param", "max_output_tokens"),
    ("wiki.max_lines", 0), ("wiki.max_page_drop_percent", -1), ("wiki.max_page_drop_percent", 101),
    ("wiki.split_max_chars", 999),
    ("clean.internal_ip_ranges", ["10.0.0.0/33"]), ("clean.internal_ip_ranges", ["not-an-ip"]),
    ("cases.delete_uncorrected_after_days", 0), ("cases.max_llm_per_run", 0),
    ("mcp.max_concurrency", 0), ("mcp.max_results", 0), ("mcp.port", 0), ("mcp.port", 65536),
    ("mcp.auth_enabled", "yes"), ("backup.keep_days", 0),
]


@pytest.mark.parametrize("dotted,value", REJECTED, ids=[f"{k}={'없음' if v is DELETE else v}" for k, v in REJECTED])
def test_invalid_setting_is_rejected(config_file, dotted, value):
    with pytest.raises(ConfigError):
        load_config(config_file(changed(dotted, value)))


@pytest.mark.parametrize("key,empty", [("port", ""), ("port", "   "), ("port", None), ("paths", [])])
def test_enabled_perforce_needs_port_and_paths(config_file, key, empty):
    data = changed("perforce.enabled", True)
    load_config(config_file(data))
    data["perforce"][key] = empty
    with pytest.raises(ConfigError):
        load_config(config_file(data))


def test_config_path_priority_and_relative_paths(tmp_path, config_file, monkeypatch):
    path = config_file()
    monkeypatch.setenv("KB_CONFIG", str(path))
    monkeypatch.chdir(REPO)
    assert load_config().paths.data == tmp_path / "data"           # KB_CONFIG가 ./config.yaml보다 먼저
    assert load_config(REPO / "config.yaml").config_dir == REPO    # --config가 KB_CONFIG보다 먼저


def test_missing_or_broken_config_file(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "none.yaml")
    broken = tmp_path / "broken.yaml"
    broken.write_text("a: [", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(broken)


def test_env_reads_only_requested_keys_and_keeps_jira_credentials(tmp_path):
    (tmp_path / ".env").write_text(
        "# comment\nJIRA_PAT=pat-12345\nJIRA_USER=bot\nJIRA_PASSWORD=pw-12345\n"
        "LLM_API_KEY=\"sk-test-value\"\nMCP_AUTH_TOKENS=a,b\nGIT_TOKEN=\n", encoding="utf-8")
    assert load_env(tmp_path, ["MCP_AUTH_TOKENS"]) == {"MCP_AUTH_TOKENS": "a,b"}
    # 인증 방식(server+PAT→Bearer, 그 외 Basic)은 Jira가 고르므로 PAT이 있어도 user/password를 지우지 않는다.
    assert load_env(tmp_path, ["JIRA_PAT", "JIRA_USER", "JIRA_PASSWORD", "LLM_API_KEY", "GIT_TOKEN"]) == {
        "JIRA_PAT": "pat-12345", "JIRA_USER": "bot", "JIRA_PASSWORD": "pw-12345", "LLM_API_KEY": "sk-test-value"}
    assert load_env(tmp_path / "none", ["LLM_API_KEY"]) == {}


def test_secrets_are_masked_in_messages_and_tracebacks():
    assert redact_secrets("key=abcd1234 abcd", ["abcd", "abcd1234", "abc"]) == "key=*** ***"
    assert redact_secrets("abc", ["abc"]) == "abc"  # 4자 미만은 그대로
    try:
        raise RuntimeError("bad token tok-secret")
    except RuntimeError:
        record = logging.LogRecord("t", logging.ERROR, "f", 1, "failed %s", ("tok-secret",), sys.exc_info())
    output = RedactingFormatter(["tok-secret"]).format(record)
    assert "tok-secret" not in output and "failed ***" in output


def test_lock_held_by_another_process(tmp_path):
    lock = tmp_path / "data" / "index.lock"
    code = ("import sys; from common.lock import file_lock\n"
            "with file_lock(sys.argv[1]): print('held', flush=True); sys.stdin.read()")
    holder = subprocess.Popen([sys.executable, "-c", code, str(lock)], cwd=REPO,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(LockBusy):
            with file_lock(lock):
                pass
        with pytest.raises(LockBusy):
            with file_lock(lock, timeout=0.3):
                pass
        threading.Timer(0.3, holder.stdin.close).start()
        with file_lock(lock, timeout=10):  # 상대가 놓으면 기다리던 쪽이 얻는다
            pass
    finally:
        holder.kill()
        holder.wait()


@pytest.fixture
def meta(kb_data):
    return Meta.load(kb_data / "meta")


@pytest.mark.parametrize("target,start,end,expected", [
    ("Y", "X", "Y", "적용"), ("Z", "X", "Y", "다른 branch"), ("X", "Y", None, "다른 branch"),
    ("Z", "Y", None, "적용"), ("X", None, "Y", "적용"), ("customer-a-y", "Y", "Y", "적용"),
    ("Y", None, None, "모름"),  # unknown은 전체 적용이 아니다
    (None, "X", "Y", "모름"), ("unknown", "X", "Y", "모름"), ("Y", "Q", None, "모름"),
])
def test_branch_applicability(meta, target, start, end, expected):
    assert meta.check_branch_applicability(target, start, end) == expected


def test_resolve_dev_branch(meta):
    assert [meta.resolve_dev_branch(b) for b in ("Z", "customer-a-y", "nope", None)] == ["Z", "Y", None, None]


def test_path_to_module(meta):
    assert meta.match_path_to_module("./l1/tx/a.c") == "L1/TX"
    assert meta.match_path_to_module("\\l1\\tx\\power\\a.c") == "L1/TX/power"  # 더 구체적인 패턴
    assert meta.match_path_to_module("/rf/x/y.c") == "RF"
    assert meta.match_path_to_module("l2/a.c") is None
    assert meta.match_path_to_module("l1/tx/a.c", branch="Y") == "L1/TX"
    assert meta.match_path_to_module("l1/tx/a.c", branch="Z") is None
    assert meta.match_path_to_module("phy_ctrl/tx/a.c", branch="Z") == "L1/TX"
    # spec §2.4: branch를 주면 "적용"인 규칙만. 범위 없는 규칙은 "모름"이다.
    # 범위 없는 규칙은 모든 branch에 적용한다
    assert meta.match_path_to_module("rf/a.c", branch="Z") == "RF"


def test_path_is_normalized_to_nfc(tmp_path):
    nfd = unicodedata.normalize("NFD", "l1/한글 폴더/a.c")
    assert nfd != "l1/한글 폴더/a.c"
    assert normalize_path(nfd) == "l1/한글 폴더/a.c"
    meta = Meta(module_map={"L1/TX": {"paths": ["l1/한글 폴더/**"]}})
    assert meta.match_path_to_module(nfd) == "L1/TX"


def test_feature_range_only_when_all_equal(meta):
    assert meta.feature_range(["feature-A"]) == ("X", "Y")
    assert meta.feature_range(["feature-A", "feature-B"]) == (None, None)
    assert meta.feature_range([]) == (None, None)


class _LLMHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append((self.path, self.headers["authorization"], body))
        status, payload = self.server.replies.pop(0)
        self.send_response(status)
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def llm(monkeypatch):
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LLMHandler)
    server.requests, server.replies = [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = SimpleNamespace(base_url=f"http://127.0.0.1:{server.server_port}/v1", model="m",
                             max_output_tokens=2048, timeout_seconds=5, token_param="max_completion_tokens")
    sleeps = []
    yield SimpleNamespace(client=LLMClient(config, "k-test", sleep=sleeps.append), server=server, sleeps=sleeps)
    server.shutdown()
    server.server_close()


def test_llm_request_and_retry(llm):
    llm.server.replies = [(500, b""), (200, b"not json"), (200, b'{"choices": []}')]
    assert llm.client.chat([{"role": "user", "content": "hi"}]) == {"choices": []}
    path, auth, body = llm.server.requests[0]
    assert (path, auth, body["max_completion_tokens"]) == ("/v1/chat/completions", "Bearer k-test", 2048)
    assert llm.sleeps == [1, 3]


def test_llm_gives_up_after_two_retries_and_does_not_retry_4xx(llm):
    llm.server.replies = [(429, b"")] * 3
    with pytest.raises(LLMError):
        llm.client.chat([])
    assert len(llm.server.requests) == 3
    llm.server.replies = [(400, b"")]
    with pytest.raises(LLMError):
        llm.client.chat([])
    assert len(llm.server.requests) == 4


def test_llm_retries_connection_cut_mid_body_and_raises_llm_error(llm, monkeypatch):
    """응답 도중 연결이 끊기면(IncompleteRead는 OSError도 ValueError도 아니다) 재시도 후 LLMError."""
    calls = []

    def cut(*args, **kwargs):
        calls.append(1)
        raise http.client.IncompleteRead(b"par", 10)

    monkeypatch.setattr(urllib.request, "urlopen", cut)
    with pytest.raises(LLMError):
        llm.client.chat([])
    assert len(calls) == 3 and llm.sleeps == [1, 3]


def test_llm_tool_choice_probe(llm):
    llm.server.replies = [(200, b'{"choices":[{"message":{"tool_calls":[{"id":"1"}]}}]}'),
                          (200, b'{"choices":[{"message":{"content":"pong"}}]}')]
    assert llm.client.probe_tool_choice_required() is True
    assert llm.client.probe_tool_choice_required() is False
    assert llm.server.requests[0][2]["tool_choice"] == "required"


def test_path_rules_are_excluded_only_when_surely_another_branch():
    meta = Meta(module_map={"L1/TX": {"paths": [{"path": "l1/**", "until": "Y"}]},
                            "RF": {"paths": [{"path": "rf/**", "from": "없는branch"}]},
                            "Phy": {"paths": ["phy/**"]}},
                features={"branches": {"order": ["X", "Y", "Z"]}})
    assert meta.match_path_to_module("l1/a.c", branch="Z") is None
    assert meta.match_path_to_module("l1/a.c", branch="모르는branch") == "L1/TX"
    assert meta.match_path_to_module("rf/a.c", branch="X") == "RF"       # 판정 "모름"
    assert meta.match_path_to_module("phy/a.c", branch="Z") == "Phy"


# ---- raw_sync 설정 (raw-sync spec §2.1~2.2) ----

def raw_entry(**fields):
    return {"name": "l1-data", "repo": "https://h.example.com/t/r.git", "branch": "main", "paths": ["data/l1"], **fields}


def with_raw_sync(value):
    data = example_config()
    data["raw_sync"] = value
    return data


def test_raw_sync_key_may_be_omitted_or_empty(config_file):
    data = example_config()
    data.pop("raw_sync", None)
    assert load_config(config_file(data)).raw_sync == []
    assert load_config(config_file(with_raw_sync([]))).raw_sync == []
    assert load_config(REPO / "config.yaml").raw_sync == []        # 저장소 예시는 raw_sync: []


def test_raw_sync_entry_defaults_and_normalized_paths(config_file):
    config = load_config(config_file(with_raw_sync([raw_entry(paths=["data/l1/", "docs//rf"])])))
    entry = config.raw_sync[0]
    assert (entry.name, entry.include, entry.exclude) == ("l1-data", ["*.md"], [])
    assert entry.paths == ["data/l1", "docs/rf"]              # 정규화한 값을 저장


RAW_REJECTED = [
    ("null", None), ("리스트 아님", {"name": "a"}), ("항목이 매핑 아님", ["l1-data"]),
    ("모르는 키", [raw_entry(extra=1)]), ("name 없음", [{k: v for k, v in raw_entry().items() if k != "name"}]),
    ("repo 없음", [{k: v for k, v in raw_entry().items() if k != "repo"}]),
    ("branch 없음", [{k: v for k, v in raw_entry().items() if k != "branch"}]),
    ("paths 없음", [{k: v for k, v in raw_entry().items() if k != "paths"}]),
    ("name 대문자", [raw_entry(name="L1")]), ("name 선두 -", [raw_entry(name="-a")]), ("name 밑줄", [raw_entry(name="a_b")]),
    ("name 중복", [raw_entry(), raw_entry(repo="https://x/y.git")]),
    *[(f"예약 이름 {n}", [raw_entry(name=n)]) for n in ("confluence-data", "hld-srs-data", "manual-data", "llm-notes")],
    ("repo 선두 -", [raw_entry(repo="--upload-pack=x")]), ("repo 개행", [raw_entry(repo="a\nb")]),
    ("branch 선두 -", [raw_entry(branch="-x")]), ("branch 공백", [raw_entry(branch="a b")]),
    ("branch ..", [raw_entry(branch="a..b")]), ("branch glob", [raw_entry(branch="rel*")]),
    ("paths 빈 목록", [raw_entry(paths=[])]), ("paths 빈 문자열", [raw_entry(paths=[""])]),
    ("paths 절대", [raw_entry(paths=["/data"])]), ("paths ..", [raw_entry(paths=["a/../b"])]),
    ("paths .", [raw_entry(paths=["."])]), ("paths ./", [raw_entry(paths=["./"])]),
    ("paths 앞뒤 공백", [raw_entry(paths=[" data"])]), ("paths glob", [raw_entry(paths=["data/*"])]),
    ("paths 역슬래시", [raw_entry(paths=["a\\b"])]),
    ("paths 상태 파일", [raw_entry(paths=[".raw-sync.json"])]), ("paths 상태 파일 하위", [raw_entry(paths=[".raw-sync.json/x"])]),
    ("paths 중복", [raw_entry(paths=["a", "a/"])]), ("paths 포함 관계", [raw_entry(paths=["a", "a/b"])]),
    ("include 빈 목록", [raw_entry(include=[])]), ("include 대괄호", [raw_entry(include=["[ab].md"])]),
    ("exclude 대괄호", [raw_entry(exclude=["a]"])]), ("exclude 문자열", [raw_entry(exclude="*.tmp")]),
]


@pytest.mark.parametrize("value", [v for _, v in RAW_REJECTED], ids=[i for i, _ in RAW_REJECTED])
def test_invalid_raw_sync_is_rejected(config_file, value):
    with pytest.raises(ConfigError):
        load_config(config_file(with_raw_sync(value)))


def test_raw_sync_allows_empty_exclude_and_two_entries(config_file):
    data = with_raw_sync([raw_entry(exclude=[]), raw_entry(name="rf-data", paths=["docs"], include=["*.md", "*.txt"])])
    assert [e.name for e in load_config(config_file(data)).raw_sync] == ["l1-data", "rf-data"]


def test_unknown_top_level_key_is_still_rejected_next_to_raw_sync(config_file):
    data = with_raw_sync([])
    data["raw_syncs"] = []
    with pytest.raises(ConfigError):
        load_config(config_file(data))


def test_shared_glob_helper_semantics():
    from common.pathglob import glob_match
    assert glob_match("**/draft/**", "draft/a.md") and glob_match("**/draft/**", "data/draft/a.md")
    assert not glob_match("**/draft/**", "mydraft/a.md")
    assert glob_match("data/l1/*.md", "data/l1/a.md") and not glob_match("data/l1/*.md", "data/l1/sub/a.md")
    assert glob_match("*.md", "a.md") and glob_match("a?.md", "ab.md") and not glob_match("a?.md", "a/.md")
