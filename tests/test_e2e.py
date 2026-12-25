"""전체 흐름 시험 (spec v02 §8의 6단계).

init_kb_data → wiki_build → collector.sync → MCP 서버에서 도구 7개 → save(case, general) → 다시 build.
JIRA·GitHub·LLM은 127.0.0.1의 가짜 HTTP 서버, llmwiki는 가짜, Git 저장소와 SQLite는 tmp_path의 실제 것이다.
collector.sync와 MCP 서버는 실제 `python -m ...` 프로세스이고, MCP 호출은 실제 mcp 클라이언트가 한다.
"""
import json
import shutil
import subprocess

from common.config import load_config
from scripts.init_kb_data import init_kb_data
from tests.test_collector import Env, Fake, Repo, Server, cli, isolated  # noqa: F401  (isolated는 autouse)
from tests.test_mcp_server import TOKEN, call, free_port, server_process, with_client
from tests.test_wiki_build import FIXTURE, FakeLlmwiki, git
from wiki_build import build

SUMMARY = {"title": "송신 전력 crash", "problem": "송신 중 재부팅", "root_cause": "타이머 경합",
           "solution": "타이머 정지 순서 변경", "log_text": "ASSERT_TX_01", "test_case": "연속 송신"}


class KbFake(Fake):
    """빌드의 페이지 분류와 사례 요약에 답하는 LLM을 더한다."""

    def handle(self, method, path, query, headers, body):
        if path == "/chat/completions":
            is_case = "결함 사례" in body["messages"][0]["content"]
            answer = SUMMARY if is_case else {"modules": ["L1/TX"], "features": []}
            return 200, {"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}]}
        return super().handle(method, path, query, headers, body)


def prepare(tmp_path, config_file):
    """kb-data(git 저장소 + remote), 수집 대상 JIRA·GitHub, 설정."""
    fake = KbFake()
    fake.server = Server(fake.handle)
    repo = Repo(tmp_path / "remote")
    env = Env(tmp_path, config_file, fake, repo)
    port = free_port()
    env.data["mcp"].update(port=port, auth_enabled=True)
    env.config_path = config_file(env.data)
    with open(tmp_path / ".env", "a") as dotenv:
        dotenv.write(f"MCP_AUTH_TOKENS={TOKEN}\n")

    kb = tmp_path / "kb-data"
    shutil.rmtree(kb)                                  # 초기화부터 시작한다
    init_kb_data(kb)
    shutil.copytree(FIXTURE / "meta", kb / "meta", dirs_exist_ok=True)
    shutil.copytree(FIXTURE / "raw-data", kb / "raw-data", dirs_exist_ok=True)
    remote = tmp_path / "kb-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    git(kb, "init", "-q", "-b", "main")
    git(kb, "config", "user.name", "kb-server")
    git(kb, "config", "user.email", "kb@example.com")
    git(kb, "add", "-A")
    git(kb, "commit", "-q", "-m", "init")
    git(kb, "remote", "add", "origin", str(remote))
    git(kb, "push", "-q", "-u", "origin", "main")

    fake.add("PROJ-1", summary="송신 전력 crash", description="송신 중 ASSERT_TX_01 발생", status="Resolved")
    sha = repo.commit("PROJ-1 타이머 정지 순서 변경")
    repo.push()
    fake.pr(1, commits=[sha], title="PROJ-1 crash 수정", body="원인: 타이머 경합", merge_sha=sha)
    return env, port


def test_from_empty_kb_to_answers_and_back(tmp_path, config_file):
    env, port = prepare(tmp_path, config_file)
    wiki = FakeLlmwiki()
    wiki.bodies["feat-a-hld"] = "## 온도 제한\n\nTX power를 제한한다."
    try:
        assert build.run_build(load_config(env.config_path), runner=wiki) == 0
        synced = cli(env, "collector.sync", "--once")
        assert synced.returncode == 0, synced.stderr

        with server_process(env.config_path, port, tmp_path / "server.log") as url:
            def ask(name, arguments):
                failed, text = call(url, name, arguments, token=TOKEN)
                assert not failed, text
                return json.loads(text)

            # 도구 7개
            pages = {(r["type"], r["page"]) for r in ask("search", {"query": "TX power ASSERT_TX_01"})["results"]}
            assert {("wiki", "feat-a-hld"), ("source", "hld-srs-data/feat-a-hld.md"), ("issue", "PROJ-1")} <= pages
            assert ask("get_page", {"id": "feat-a-hld"})["sections"][0]["heading"] == "온도 제한"
            assert ask("browse_index", {})["found"]
            assert ask("get_feature", {"name": "feature-A"})["docs"][0]["chapters"] == ["온도 제한"]
            assert ask("get_module", {"path": "l1/tx/a.c"})["module"] == "L1/TX"
            case, = ask("find_cases", {"log": "ASSERT_TX_01"})["results"]
            assert (case["origin"], case["root_cause"], case["files"]) == ("jira", "타이머 경합", ["l1/tx/a.c"])
            assert ask("save", {"kind": "log_analysis", "id": "case-1", "data": {
                "issue_key": "PROJ-1", "suspected_cause": "전압 강하", "correction": "타이머 경합이 맞음",
                "correction_type": "case"}})["ok"]
            assert ask("save", {"kind": "log_analysis", "id": "case-2", "data": {
                "symptom": "수신 끊김", "log_text": "ERR 0x2B04", "correction": "버퍼 초기화 누락",
                "correction_type": "case"}})["action"] == "created"
            assert ask("save", {"kind": "log_analysis", "id": "general-1", "data": {
                "symptom": "보정 뒤 전류 증가", "correction": "CALIB_RESET_REQ 뒤에는 100ms를 기다린다",
                "correction_type": "general"}})["action"] == "created"
            # §6.2: JIRA 결론이 있는 사례는 first_guess만 바뀌고, 이슈가 없는 정정은 새 사례가 된다.
            case, = ask("find_cases", {"log": "ASSERT_TX_01"})["results"]
            assert (case["origin"], case["root_cause"], case["first_guess"]) == ("jira", "타이머 경합", "전압 강하")
            case, = ask("find_cases", {"log": "0x2B04"})["results"]
            assert (case["origin"], case["root_cause"]) == ("log", "버퍼 초기화 누락")

            # 야간 빌드 뒤에는 서버를 다시 띄우지 않아도 정정 지식이 검색된다.
            assert ask("search", {"query": "CALIB_RESET_REQ"})["total"] == 0
            assert build.run_build(load_config(env.config_path), runner=wiki) == 0
            found = ask("search", {"query": "CALIB_RESET_REQ"})["results"]
            # 가짜 llmwiki의 페이지에는 본문이 옮겨지지 않으므로 원문(source) 검색으로 확인한다.
            assert [r["type"] for r in found] == ["source"] and found[0]["page"].startswith("llm-notes/")
            assert ask("get_page", {"id": found[0]["page"]})["found"]

            async def tool_count(client):
                return len((await client.list_tools()).tools)
            assert with_client(url, tool_count, TOKEN) == 7
    finally:
        env.fake.server.close()
