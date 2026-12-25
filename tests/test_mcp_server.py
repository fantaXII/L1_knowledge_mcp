"""MCP 서버 시험 (spec v02 §7, §8의 6단계).

도구는 mcp_server.tools의 함수를 직접, 서버 동작(인증·Host/Origin·동시성·로그)은 127.0.0.1의 실제 HTTP와
실제 mcp 클라이언트로 확인한다. LLM과 외부 접속은 없다. 모든 파일은 tmp_path에 만든다.
"""
import asyncio
import contextlib
import hashlib
import json
import logging
import shutil
import socket
import subprocess
import sys
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
import yaml
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from case_builder.store import save_log_analysis
from common.config import load_config
from common.meta import Meta
from db.schema import init_cases_db, init_search_db
from db.search_index import rebuild_wiki_and_sources, reindex_issues
from mcp_server import server, tools
from tests.conftest import REPO, example_config, run_cli

TOKEN = "mcp-token-SECRET-1234"
TOOL_NAMES = ["browse_index", "find_cases", "get_feature", "get_module", "get_page", "save", "search"]


# ---- 준비 ----

class Kb:
    """fixture kb-data를 색인한 search.db, wiki-index, 설정."""

    def __init__(self, tmp_path, config_file, **mcp):
        self.tmp, self.data = tmp_path, tmp_path / "data"
        self.kb = tmp_path / "kb-data"
        shutil.copytree(REPO / "tests" / "fixtures" / "kb_data", self.kb, dirs_exist_ok=True)
        self.write("meta/feature-checks/feature-A.yaml",
                   "".join(f"- {{id: C{i}, requirement: 확인 {i}}}\n" for i in range(30)))
        self.write("wiki-index/_report.json", json.dumps(
            {"excluded": {"retired-page": ["orphaned"]}, "uncovered_chapters": {"feature-A": ["측정 조건"]}},
            ensure_ascii=False))
        self.write("wiki-index/CP/index.md", "# CP\n")
        self.write("wiki-index/CP/layers/index.md", "# layers\n")
        self.write("wiki-index/CP/overall.md", "# overall\n")
        data = example_config()
        data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
        data["backup"]["target_dir"] = str(tmp_path / "backup")
        data["mcp"].update(mcp)
        self.config_data = data
        self.config_path = config_file(data)
        self.config = load_config(self.config_path)
        connection = init_search_db(self.data / "search.db")
        rebuild_wiki_and_sources(connection, self.kb, ["tx-power-control", "rf-calibration"],
                                 Meta.load(self.kb / "meta"))
        with connection:
            connection.execute("INSERT INTO issues(key, title, description, comments) VALUES (?, ?, ?, ?)",
                               ("PROJ-1", "송신 중 crash", "h2. 증상\n# 재부팅", json.dumps(["ASSERT_TX_01 발생"])))
        reindex_issues(connection, ["PROJ-1"])
        connection.close()
        init_cases_db(self.data / "cases.db").close()

    def write(self, relative, text):
        path = self.kb / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def case(self, title, updated="2026-02-01", active=1, duplicates=(), **fields):
        for name in ("files", "functions"):
            fields[name] = json.dumps(fields.get(name, []))
        columns = {"origin": "jira", "title": title, "active": active, "updated_at": updated, **fields}
        connection = init_cases_db(self.data / "cases.db")
        with connection:
            case_id = connection.execute(
                f"INSERT INTO cases({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                tuple(columns.values())).lastrowid
            for ref, symptom, log_text in duplicates:
                connection.execute("INSERT INTO case_sources VALUES (?, ?, 'duplicate', ?, ?)",
                                   (ref, case_id, symptom, log_text))
        connection.close()
        return case_id

    def found(self, **conditions):
        return [c["title"] for c in tools.find_cases(self.config, **conditions)["results"]]

    def rows(self, sql):
        connection = init_cases_db(self.data / "cases.db")
        try:
            return [dict(r) for r in connection.execute(sql)]
        finally:
            connection.close()


@pytest.fixture
def make_kb(tmp_path, config_file, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    return lambda **mcp: Kb(tmp_path, config_file, **mcp)


@pytest.fixture
def kb(make_kb):
    return make_kb()


@contextlib.contextmanager
def serve(kb, tokens=()):
    """실제 uvicorn을 빈 포트에 띄운다. 돌려주는 값은 MCP 주소."""
    app = server.build_app(kb.config, list(tokens))
    instance = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not instance.started:
            assert thread.is_alive() and time.monotonic() < deadline, "서버가 뜨지 않음"
            time.sleep(0.01)
        yield f"http://127.0.0.1:{instance.servers[0].sockets[0].getsockname()[1]}/mcp"
    finally:
        instance.should_exit = True
        thread.join(20)


def with_client(url, work, token=None):
    """실제 mcp 클라이언트로 접속해 await work(client)를 실행한다."""
    async def main():
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx2.AsyncClient(headers=headers, trust_env=False, timeout=30) as http:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                return await work(client)
    return asyncio.run(asyncio.wait_for(main(), 60))


def call(url, name, arguments, token=None):
    async def work(client):
        result = await client.call_tool(name, arguments)
        return result.is_error, result.content[0].text
    return with_client(url, work, token)


def post(url, **headers):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    return httpx.post(url, json=body, trust_env=False, timeout=30,
                      headers={"accept": "application/json, text/event-stream", **headers})


# ---- search / get_page (§7.2) ----

def test_search_returns_sections_with_metadata_and_writes_nothing(kb):
    database = kb.data / "search.db"
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    result = tools.search(kb.config, "NV_FEAT_A_ENABLE", branch="Z")
    assert result["query"] == "NV_FEAT_A_ENABLE" and result["total"] == len(result["results"]) > 0
    first = result["results"][0]
    assert (first["page"], first["section"], first["type"], first["match_kind"]) == (
        "tx-power-control", "초기화", "wiki", "identifier")
    assert first["branch_status"] == "다른 branch" and first["module"] == "L1/TX" and not first["truncated"]
    assert [r["page"] for r in tools.search(kb.config, "ASSERT_TX_01", type="issue")["results"]] == ["PROJ-1"]
    assert tools.search(kb.config, "NV_FEAT_A_ENABLE", module="RF")["total"] == 0
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("arguments", [{"query": "  "}, {"query": "a", "type": "case"}])
def test_search_rejects_bad_input(kb, arguments):
    with pytest.raises(tools.InputError):
        tools.search(kb.config, **arguments)


@pytest.mark.parametrize("asked, got", [(100, 2), (0, 1), (-5, 1), (1, 1)])
def test_limit_is_kept_between_1_and_max_results(make_kb, asked, got):
    kb = make_kb(max_results=2)
    for i in range(4):
        kb.case(f"crash {i}", problem="crash")
    assert len(tools.find_cases(kb.config, text="crash", limit=asked)["results"]) == got
    assert tools.search(kb.config, "전류 온도 송신 crash", limit=asked)["total"] == got


def test_get_page_reads_wiki_source_and_issue(kb):
    wiki = tools.get_page(kb.config, "tx-power-control")
    assert (wiki["found"], wiki["type"], wiki["title"], wiki["module"]) == (True, "wiki", "송신 전력 제어", "L1/TX")
    assert [s["heading"] for s in wiki["sections"]] == ["송신 전력 제어", "초기화", "측정"]
    assert "SOURCES_ONLY_ID" not in json.dumps(wiki) and "excluded" not in wiki
    only = tools.get_page(kb.config, "tx-power-control", section="측정")
    assert [s["heading"] for s in only["sections"]] == ["측정"] and only["found"]
    assert tools.get_page(kb.config, "tx-power-control", section="없는 절")["found"] is False

    source = tools.get_page(kb.config, "hld-srs-data/feat-a-hld.md")
    assert (source["found"], source["type"], source["title"]) == (True, "source", "feature-A HLD")
    assert source["source"] == "hld-srs-data/feat-a-hld.md"
    text = json.dumps(source, ensure_ascii=False)
    assert "THERMAL_LIMIT_IND" in text and "skinparam" not in text

    issue = tools.get_page(kb.config, "PROJ-1")
    assert (issue["found"], issue["type"], issue["title"]) == (True, "issue", "송신 중 crash")
    assert "ASSERT_TX_01" in issue["sections"][0]["content"]


@pytest.mark.parametrize("page_id", ["no-such-page", "PROJ-999", "nothing/here.md", "x" * 500])
def test_get_page_reports_missing_pages(kb, page_id):
    page = tools.get_page(kb.config, page_id)
    assert page["found"] is False and page["sections"] == []


def test_get_page_marks_excluded_wiki_pages(kb):
    page = tools.get_page(kb.config, "retired-page")
    assert page["found"] and page["excluded"] is True and page["excluded_reason"] == "orphaned"


@pytest.mark.parametrize("path", ["../meta/features.yaml", "CP/../../config.yaml", "..", "/etc/passwd",
                                  "../../secret.md", "link.md", "linkdir/secret.md", "linkdir"])
def test_paths_cannot_leave_the_allowed_folder(kb, path):
    outside = kb.tmp / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# OUTSIDE_SECRET\n", encoding="utf-8")
    for root in (kb.kb / "wiki-index", kb.kb / "sources", kb.kb / "wiki" / "concepts"):
        (root / "link.md").symlink_to(outside / "secret.md")
        (root / "linkdir").symlink_to(outside)
    for tool in (tools.browse_index, tools.get_page):
        try:
            result = tool(kb.config, path)
        except tools.InputError as error:
            assert str(kb.tmp) not in str(error)
        else:
            assert result["found"] is False and "OUTSIDE_SECRET" not in json.dumps(result)
    # 확장자가 없는 링크 이름도 wiki slug로 따라가지 않는다
    with pytest.raises(tools.InputError):
        tools.get_page(kb.config, "link")


@pytest.mark.parametrize("tool, argument", [
    (tools.browse_index, "../wiki-index/CP"), (tools.browse_index, "/etc"), (tools.browse_index, "link.md"),
    (tools.get_page, "../x.md"), (tools.get_page, "/etc/hostname.md"), (tools.get_page, "link.md")])
def test_escaping_paths_are_refused_not_just_missing(kb, tool, argument):
    outside = kb.write("../secret.md", "# s\n")
    for root in (kb.kb / "wiki-index", kb.kb / "sources"):
        (root / "link.md").symlink_to(outside)
    with pytest.raises(tools.InputError):
        tool(kb.config, argument)


def test_listing_hides_links_that_point_outside(kb):
    (kb.kb / "wiki-index" / "CP" / "linked.md").symlink_to(kb.write("../secret.md", "# s\n"))
    assert "CP/linked.md" not in tools.browse_index(kb.config, "CP")["children"]


# ---- browse_index / get_feature / get_module ----

def test_browse_index_walks_down_the_tree(kb):
    top = tools.browse_index(kb.config)
    assert (top["path"], top["content"], top["children"], top["found"]) == (
        "CP", "# CP\n", ["CP/layers", "CP/overall.md"], True)
    assert tools.browse_index(kb.config, "CP/layers")["content"] == "# layers\n"
    assert tools.browse_index(kb.config, "CP/overall.md")["content"] == "# overall\n"
    assert tools.browse_index(kb.config, "CP/none")["found"] is False


def test_get_feature(kb):
    feature = tools.get_feature(kb.config, "feature-A", branch="customer-a-y")
    assert (feature["found"], feature["branch_status"], feature["from"], feature["until"]) == (True, "적용", "X", "Y")
    assert feature["modules"] == ["L1/TX"] and feature["jira"] == [] and feature["nv"] == []
    assert feature["docs"] == [{"path": "hld-srs-data/feat-a-hld.md", "chapters": ["온도 제한"]}]
    assert [c["id"] for c in feature["checks"]] == [f"C{i}" for i in range(30)]      # 개수 제한 없음
    assert feature["uncovered_chapters"] == ["측정 조건"]
    assert tools.get_feature(kb.config, "feature-B")["replaces"] == "feature-A"
    assert tools.get_feature(kb.config, "feature-A", branch="Z")["branch_status"] == "다른 branch"
    assert tools.get_feature(kb.config, "nope")["found"] is False


def test_get_module_by_name_and_by_path(kb):
    module = tools.get_module(kb.config, name="L1/TX", branch="Z")
    assert module["found"] and [(p["path"], p["branch_status"]) for p in module["paths"]] == [
        ("l1/tx/**", "다른 branch"), ("phy_ctrl/tx/**", "적용")]
    assert module["features"] == ["feature-A", "feature-B"]
    assert module["wiki_pages"] == ["rf-calibration", "tx-power-control"]          # 제외 페이지는 빠진다
    assert tools.get_module(kb.config, path="l1/tx/power/a.c")["module"] == "L1/TX/power"
    assert tools.get_module(kb.config, name="RF", branch="X")["paths"][0]["branch_status"] == "적용"
    assert tools.get_module(kb.config, path="app/ui.c")["found"] is False
    assert tools.get_module(kb.config, name="nope")["found"] is False
    with pytest.raises(tools.InputError):
        tools.get_module(kb.config)


def test_meta_and_report_are_read_on_every_call(kb):
    assert tools.get_feature(kb.config, "feature-C")["found"] is False
    kb.write("meta/features.yaml", "features: {feature-C: {modules: [RF]}}\n")
    kb.write("wiki-index/_report.json", '{"excluded": {"rf-calibration": ["lint"]}, "uncovered_chapters": {}}')
    assert tools.get_feature(kb.config, "feature-C")["modules"] == ["RF"]
    assert tools.get_page(kb.config, "rf-calibration")["excluded_reason"] == "lint"


def test_tools_answer_when_nothing_has_been_built_yet(tmp_path, config_file):
    config = load_config(config_file())
    assert tools.search(config, "전류")["results"] == []
    assert tools.find_cases(config, text="crash") == {"results": []}
    assert tools.browse_index(config)["found"] is False
    assert tools.get_page(config, "PROJ-1")["found"] is False
    assert tools.get_page(config, "some-page")["found"] is False
    assert tools.get_page(config, "a.md")["found"] is False
    assert tools.get_feature(config, "feature-A")["found"] is False
    assert tools.get_module(config, name="L1/TX")["found"] is False
    assert not (tmp_path / "data").exists()                                        # 읽기는 아무것도 만들지 않는다


# ---- find_cases (§7.3) ----

def test_find_cases_needs_a_condition(kb):
    with pytest.raises(tools.InputError):
        tools.find_cases(kb.config, text=" ")


def test_find_cases_returns_the_case_with_duplicate_symptoms(kb):
    kb.case("원본", problem="전력 제한", root_cause="타이머", files=["l1/tx/a.c"], functions=["tx_init"],
            duplicates=[("PROJ-2", "화면 멈춤", "WDT_RESET")])
    kb.case("비활성", problem="화면 멈춤", active=0)
    result, = tools.find_cases(kb.config, log="WDT_RESET")["results"]
    assert result["title"] == "원본" and result["matched_on"] == ["log"]
    assert result["files"] == ["l1/tx/a.c"] and result["functions"] == ["tx_init"]
    assert result["duplicate_symptoms"] == [{"ref": "PROJ-2", "symptom": "화면 멈춤", "log_text": "WDT_RESET"}]
    assert kb.found(text="화면 멈춤") == ["원본"]


@pytest.mark.parametrize("words, matched", [(1, False), (2, False), (3, True), (10, True)])
def test_text_needs_30_percent_of_the_tokens(kb, words, matched):
    vocabulary = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet"]
    kb.case("사례", problem=" ".join(vocabulary[:words]))
    assert bool(kb.found(text=" ".join(vocabulary))) is matched


def test_camel_case_identifier_alone_matches_with_score_at_least_half(kb):
    """식별자는 소문자화하기 전 원문으로 뽑아야 camelCase가 잡힌다."""
    kb.case("사례", problem="txPowerCtrl failed after reset")
    for text in ("txPowerCtrl alpha bravo charlie delta echo foxtrot", "txPowerCtrl alpha bravo"):
        result, = tools.find_cases(kb.config, text=text)["results"]
        assert result["matched_on"] == ["text"] and result["score"] >= 0.5
    assert kb.found(text="TXPOWERCTRL alpha bravo charlie delta echo foxtrot") == []  # 대문자만 같은 식별자는 아니다


def test_source_page_and_search_carry_the_modules_of_linked_features(kb):
    page = tools.get_page(kb.config, "hld-srs-data/feat-a-hld.md")
    assert page["module"] == "L1/TX"
    assert tools.get_page(kb.config, "hld-srs-data/feat-a-hld.md")["found"]
    hits = tools.search(kb.config, "THERMAL_LIMIT_IND", type="source", module="L1/TX")["results"]
    assert hits and {h["module"] for h in hits} == {"L1/TX"}


def test_a_word_and_its_stem_count_as_one_token(kb):
    kb.case("사례", problem="전류")
    # 토큰 3개 중 1개(33%). 조사 뗀 형태를 따로 세면 1/4이 되어 빠진다.
    result, = tools.find_cases(kb.config, text="전류를 bravo charlie")["results"]
    assert result["score"] == pytest.approx(1 / 3)


def test_log_ignores_numbers_and_timestamps(kb):
    kb.case("사례", log_text="radio link failure 1234 12:00:01")
    assert kb.found(log="2026-02-01 12:00:01.123 1234 5678 99 boot ok done") == []
    assert kb.found(log="2026-02-01T09:00:00Z 1234 radio link") == ["사례"]
    assert kb.found(text="1234 alpha") == ["사례"]                                  # text의 숫자는 토큰이다
    # 시각을 지우지 않으면 01T09, 00Z 같은 조각이 분모를 늘려 30%에 못 미친다.
    stamps = " ".join(f"2026-02-01T09:00:0{i}Z" for i in range(6))
    assert kb.found(log=f"{stamps} radio link") == ["사례"]


def test_one_matching_identifier_is_enough_and_scores_at_least_half(kb):
    kb.case("사례", log_text="ERR 0x1A03 in tx_power_update")
    result, = tools.find_cases(kb.config, log="0x1A03 a1 b2 c3 d4 e5 f6 g7 h8 i9")["results"]
    assert result["score"] == 0.5


def test_path_scores_file_above_module(kb):
    kb.case("모듈만", module="L1/TX", files=["l1/tx/other.c"])
    kb.case("같은 파일", module="L1/TX", files=["l1/tx/a.c"])
    kb.case("다른 모듈", module="RF", files=["rf/b.c"])
    results = tools.find_cases(kb.config, path="l1\\tx\\a.c")["results"]
    assert [(r["title"], r["score"]) for r in results] == [("같은 파일", 1.0), ("모듈만", 0.3)]


def test_function_scores_exact_above_body(kb):
    kb.case("본문", root_cause="tx_init()에서 실패")
    kb.case("정확", functions=["tx_init"])
    kb.case("비슷한 이름", root_cause="tx_initialize 실패")
    results = tools.find_cases(kb.config, function="tx_init")["results"]
    assert [(r["title"], r["score"]) for r in results] == [("정확", 1.0), ("본문", 0.5)]


def test_results_are_ordered_by_matched_count_then_score_then_recency(kb):
    kb.case("조건 둘, 낮은 점수", module="L1/TX", root_cause="tx_init 호출", updated="2026-01-01")   # 0.3 + 0.5
    kb.case("조건 하나, 옛것", functions=["tx_init"], updated="2026-01-01")                          # 1.0
    kb.case("조건 하나, 새것", functions=["tx_init"], updated="2026-03-01")                          # 1.0
    kb.case("조건 하나, 낮은 점수", module="L1/TX", updated="2026-04-01")                            # 0.3
    assert kb.found(path="l1/tx/a.c", function="tx_init") == [
        "조건 둘, 낮은 점수", "조건 하나, 새것", "조건 하나, 옛것", "조건 하나, 낮은 점수"]


# ---- save (§6.2) ----

def test_save_creates_then_merges(kb):
    created = tools.save(kb.config, "log_analysis", "r1", {"symptom": "crash", "files": ["a.c"]})
    assert created == {"ok": True, "kind": "log_analysis", "id": "r1", "action": "created"}
    assert tools.save(kb.config, "log_analysis", "r1", {"correction": "타이머", "correction_type": "case",
                                                        "symptom": None})["action"] == "updated"
    row, = kb.rows("SELECT symptom, files, correction FROM log_analyses")
    assert row == {"symptom": "crash", "files": '["a.c"]', "correction": "타이머"}
    case, = tools.find_cases(kb.config, text="crash")["results"]
    assert (case["origin"], case["root_cause"]) == ("log", "타이머")


@pytest.mark.parametrize("kind, request_id, data", [
    ("case", "r1", {}), ("log_analysis", "", {}), ("log_analysis", "x" * 201, {}),
    ("log_analysis", "r1", {"unknown": "x"}), ("log_analysis", "r1", {"correction_type": "wrong"}),
    ("log_analysis", "r1", {"files": "a.c"}), ("log_analysis", "r1", {"symptom": 3})])
def test_save_rejects_bad_input_and_stores_nothing(kb, kind, request_id, data):
    with pytest.raises(tools.InputError):
        tools.save(kb.config, kind, request_id, data)
    assert kb.rows("SELECT * FROM log_analyses") == []


# ---- 서버 (§7.1) ----

def test_server_imports_no_llm_collector_or_requests():
    code = ("import sys, mcp_server.server; "
            "print([m for m in sys.modules if m.split('.')[0] in ('requests', 'collector', 'wiki_build')"
            " or m in ('common.llm', 'case_builder.summarizer', 'case_builder.rules')])")
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "[]", done.stderr


def test_seven_tools_with_descriptions_over_http(kb):
    async def work(client):
        return (await client.list_tools()).tools
    with serve(kb) as url:
        listed = with_client(url, work)
    assert sorted(t.name for t in listed) == TOOL_NAMES
    assert all(t.description and any("가" <= c <= "힣" for c in t.description) for t in listed)


def test_server_info_reports_the_release_version(kb):
    with serve(kb) as url:
        async def work(client):
            return client.server_info
        info = with_client(url, work)
    assert info.name == "l1-knowledge" and info.version == (REPO / "VERSION").read_text().strip()


def test_bearer_token(kb):
    kb.config.mcp.__dict__.update(auth_enabled=True)
    with serve(kb, [TOKEN, "second-token"]) as url:
        for header in ({}, {"authorization": "Bearer wrong"}, {"authorization": TOKEN},
                       {"authorization": f"Bearer {TOKEN}x"}):
            response = post(url, **header)
            assert response.status_code == 401
            assert int(response.headers["content-length"]) == len(response.content)
        for token in (TOKEN, "second-token"):
            assert post(url, authorization=f"Bearer {token}").status_code == 200
        assert call(url, "search", {"query": "전류"}, token=TOKEN)[0] is False


def test_bearer_scheme_is_case_insensitive_but_token_is_not(kb):
    kb.config.mcp.__dict__.update(auth_enabled=True)
    with serve(kb, [TOKEN]) as url:
        for scheme in ("bearer", "BEARER", "Bearer"):
            assert post(url, authorization=f"{scheme} {TOKEN}").status_code == 200
        for header in (f"bearer {TOKEN.upper()}", f"Basic {TOKEN}", f"Bearer{TOKEN}"):
            assert post(url, authorization=header).status_code == 401


def test_no_token_needed_when_auth_is_off(kb):
    with serve(kb) as url:
        assert post(url).status_code == 200


@pytest.mark.parametrize("allowed_hosts, host, status", [
    ([], "evil.example.com", 421), ([], "localhost:9999", 200), ([], "[::1]:9999", 200),
    ([], "kb.example.com", 421), (["kb.example.com"], "kb.example.com", 200),
    (["kb.example.com"], "127.0.0.1:1", 200), (["kb.example.com"], "evil.example.com", 421)])
def test_host_header_check(make_kb, allowed_hosts, host, status):
    with serve(make_kb(allowed_hosts=allowed_hosts)) as url:
        assert post(url, host=host).status_code == status


@pytest.mark.parametrize("allowed_origins, origin, status", [
    ([], None, 200), ([], "http://localhost:3000", 200), ([], "http://evil.example.com", 403),
    (["https://kb.example.com"], "https://kb.example.com", 200),
    (["https://kb.example.com"], "http://localhost:3000", 403)])
def test_origin_header_check(make_kb, allowed_origins, origin, status):
    with serve(make_kb(allowed_origins=allowed_origins)) as url:
        assert post(url, **({"origin": origin} if origin else {})).status_code == status


def test_tools_run_in_parallel_up_to_max_concurrency(make_kb, monkeypatch):
    kb = make_kb(max_concurrency=3)
    lock, running, peak = threading.Lock(), [0], [0]
    together = threading.Barrier(3)        # 3개가 동시에 들어오지 않으면 timeout으로 실패한다

    def slow(config, *args):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        together.wait(timeout=20)
        time.sleep(0.2)                    # 제한이 없으면 이 사이에 다음 호출이 들어온다
        with lock:
            running[0] -= 1
        return {"results": []}

    monkeypatch.setattr(tools, "search", slow)

    async def work(client):
        return await asyncio.gather(*(client.call_tool("search", {"query": "x"}) for _ in range(9)))

    with serve(kb) as url:
        results = with_client(url, work)
    assert [r.is_error for r in results] == [False] * 9
    assert peak[0] == 3


def test_tool_errors_hide_paths_and_tracebacks(kb, monkeypatch):
    def crash(config, *args):
        raise RuntimeError(f"{kb.data}/search.db 손상")

    with serve(kb) as url:
        assert call(url, "get_module", {}) == (
            True, "Error executing tool get_module: name 또는 path 중 하나가 필요함")
        failed, text = call(url, "get_page", {"id": "../../etc/passwd.md"})
        assert failed and "허용되지 않는 경로" in text and str(kb.tmp) not in text
        monkeypatch.setattr(tools, "search", crash)
        failed, text = call(url, "search", {"query": "x"})
        assert failed and str(kb.tmp) not in text and "Traceback" not in text and "손상" not in text
        assert call(url, "browse_index", {})[0] is False                          # 서버는 살아 있다


def test_each_call_is_logged_with_time_count_and_error(kb, caplog):
    caplog.set_level(logging.INFO)
    with serve(kb) as url:
        call(url, "search", {"query": "NV_FEAT_A_ENABLE"})
        call(url, "get_module", {})
    logged = [json.loads(r.getMessage()) for r in caplog.records if r.name == "mcp_server"]
    assert [(e["tool"], e["count"] > 0, e["error"]) for e in logged] == [
        ("search", True, False), ("get_module", False, True)]
    assert all(e["ms"] >= 0 for e in logged)


# ---- 시작 조건과 CLI ----

@pytest.mark.parametrize("host, auth, tokens, allowed", [
    ("127.0.0.1", False, [], True), ("localhost", False, [], True), ("::1", False, [], True),
    ("0.0.0.0", False, ["t"], False), ("10.0.0.5", False, [], False), ("0.0.0.0", True, ["t"], True),
    ("0.0.0.0", True, [], False), ("127.0.0.1", True, [], False)])
def test_startup_refusal(make_kb, host, auth, tokens, allowed):
    config = make_kb(host=host, auth_enabled=auth).config
    with contextlib.nullcontext() if allowed else pytest.raises(server.StartupError):
        server.check_startup(config, tokens)


def test_cli_refuses_to_start_without_tokens(kb):
    kb.config_data["mcp"]["auth_enabled"] = True
    kb.config_path.write_text(yaml.safe_dump(kb.config_data, allow_unicode=True), encoding="utf-8")
    done = run_cli("mcp_server.server", "--config", str(kb.config_path))
    assert done.returncode == 1 and "MCP_AUTH_TOKENS" in done.stderr


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def server_process(config_path, port, log_path):
    """`python -m mcp_server.server`를 띄우고 접속될 때까지 기다린다. 로그는 log_path에 모은다."""
    with open(log_path, "w", encoding="utf-8") as log_file:
        process = subprocess.Popen([sys.executable, "-m", "mcp_server.server", "--config", str(config_path)],
                                   cwd=REPO, env={"PATH": "/usr/bin:/bin"}, stdout=log_file, stderr=log_file)
        try:
            deadline = time.monotonic() + 30
            while True:
                assert process.poll() is None and time.monotonic() < deadline, log_path.read_text()
                with socket.socket() as probe:
                    if probe.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.05)
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            process.terminate()
            process.wait(20)


def test_server_process_serves_and_never_logs_the_token(make_kb):
    port = free_port()
    kb = make_kb(port=port, auth_enabled=True)
    (kb.tmp / ".env").write_text(f"MCP_AUTH_TOKENS={TOKEN}, other-token-5678\n")
    log_path = kb.tmp / "server.log"
    with server_process(kb.config_path, port, log_path) as url:
        assert post(url).status_code == 401
        assert post(url, authorization="Bearer wrong").status_code == 401
        assert post(url, authorization=f"Bearer {TOKEN}", host="evil.example.com").status_code == 421
        assert call(url, "search", {"query": TOKEN}, token=TOKEN)[0] is False
        assert call(url, "get_page", {"id": f"../{TOKEN}.md"}, token=TOKEN)[0] is True
        # SDK가 헤더 값을 그대로 경고 로그에 남기는 경로
        assert post(url, authorization=f"Bearer {TOKEN}", host=TOKEN).status_code == 421
    output = log_path.read_text(encoding="utf-8")
    assert "Invalid Host header: '***'" in output
    assert '"tool": "search"' in output and '"tool": "get_page"' in output
    assert TOKEN not in output and "other-token-5678" not in output
