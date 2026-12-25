"""사례 빌더·정정·정리 시험 (spec v02 §6, §8의 5단계).

search.db와 cases.db는 tmp_path의 실제 SQLite, LLM은 가짜, diff는 tmp_path의 실제 Git 저장소.
"""
import datetime
import itertools
import json
import subprocess
import sys

import pytest
import yaml

from case_builder import rules, run, store, summarizer
from case_builder.store import save_log_analysis
from common.config import load_config
from common.llm import LLMError
from common.lock import file_lock
from db.schema import init_cases_db, init_search_db
from tests.conftest import REPO, example_config
from tests.test_collector import Env as CollectorEnv
from tests.test_collector import Repo, Server, Fake

ANSWER = {"title": "송신 전력 오류", "problem": "전력이 튄다", "root_cause": "타이머 경합", "solution": "잠금 추가",
          "log_text": "ERR 0x1A03", "test_case": "TC-1", "is_case": True}


class FakeLLM:
    def __init__(self):
        self.answer, self.error, self.calls, self.during = dict(ANSWER), None, [], None

    def chat(self, messages, **extra):
        self.calls.append(messages)
        if self.during:
            self.during()
        if self.error:
            raise self.error
        content = self.answer if isinstance(self.answer, str) else json.dumps(self.answer, ensure_ascii=False)
        return {"choices": [{"message": {"content": content}}]}

    def material(self, call=-1):
        return json.loads(self.calls[call][1]["content"])


class World:
    """수집기가 저장했을 상태를 search.db에 직접 만든다."""

    def __init__(self, tmp_path, config_file, **cases_config):
        self.tmp = tmp_path
        data = example_config()
        data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
        data["backup"]["target_dir"] = str(tmp_path / "backup")
        data["cases"].update(cases_config)
        self.config_path = config_file(data)
        self.config = load_config(self.config_path)
        meta = tmp_path / "kb-data" / "meta"
        meta.mkdir(parents=True, exist_ok=True)
        (meta / "features.yaml").write_text(
            "features:\n  feature-A: {jira: [PROJ-1]}\n  feature-B: {functions: [tx_power_set]}\n"
            "  feature-C: {modules: [L1/TX]}\n", encoding="utf-8")
        self.search = init_search_db(tmp_path / "data" / "search.db")
        self.cases = init_cases_db(tmp_path / "data" / "cases.db")
        self.llm = FakeLLM()

    def close(self):
        self.search.close()
        self.cases.close()

    # 상태 만들기
    def issue(self, key, status="Resolved", resolution="Fixed", duplicate_of=None, title=None, comments=()):
        with self.search:
            self.search.execute("INSERT OR REPLACE INTO issues VALUES (?, ?, ?, ?, ?, ?, ?, 'now')",
                                (key, title or f"{key} 제목", f"{key} 설명", json.dumps(list(comments)),
                                 status, resolution, duplicate_of))

    def pr(self, number, keys=(), state="merged", reverted=0, is_revert=0, body="원인: 타이머 경합", title="fix",
           files=("l1/tx/a.c",)):
        ref, sha = f"pr:modem#{number}", f"{number:040x}"
        with self.search:
            self.search.execute(
                "INSERT OR REPLACE INTO changes(ref, title, body, state, merge_sha, reverted, is_revert)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ref, title, body, state, sha if state == "merged" else None, reverted, is_revert))
            self.search.execute("INSERT OR REPLACE INTO commits(sha, change_ref, message) VALUES (?, ?, 'm')",
                                (sha, ref))
            for path in files:
                self.search.execute("INSERT OR REPLACE INTO commit_files VALUES (?, ?, 'L1/TX')", (sha, path))
            for key in keys:
                self.search.execute("INSERT OR IGNORE INTO issue_links VALUES (?, ?)", (key, ref))
        return ref

    def save(self, request_id, **data):
        return save_log_analysis(self.cases, request_id, data)

    def correction(self, request_id, issue_key=None, cause="처음 추정", correction="실제 원인", **data):
        self.save(request_id, issue_key=issue_key, suspected_cause=cause, correction=correction,
                  correction_type="case", **data)

    def reconcile(self):
        rules.reconcile_all(self.config, self.search, self.llm)

    # 결과 읽기
    def case(self, ref):
        row = store.origin_case(self.cases, ref)
        return dict(row) if row else None

    def active(self):
        return [r[0] for r in self.cases.execute(
            "SELECT s.ref FROM cases c JOIN case_sources s ON s.case_id = c.id AND s.role = 'origin'"
            " WHERE c.active = 1 ORDER BY 1")]

    def duplicates(self):
        return [tuple(r) for r in self.cases.execute(
            "SELECT d.ref, o.ref FROM case_sources d JOIN case_sources o ON o.case_id = d.case_id AND o.role = 'origin'"
            " WHERE d.role = 'duplicate' ORDER BY 1")]

    def snapshot(self):
        """id와 updated_at을 뺀 cases.db 내용."""
        result = []
        for case in self.cases.execute("SELECT * FROM cases"):
            values = {k: case[k] for k in case.keys() if k not in ("id", "updated_at")}
            sources = sorted(
                (tuple(r) for r in self.cases.execute(
                    "SELECT ref, role, symptom, log_text FROM case_sources WHERE case_id = ?", (case["id"],))),
                key=repr)
            result.append(json.dumps([values, sources], ensure_ascii=False, sort_keys=True))
        return sorted(result)


@pytest.fixture
def world(tmp_path, config_file):
    world = World(tmp_path, config_file)
    yield world
    world.close()


# ---- 도착 순서와 멱등성 (§8 5단계) ----

def run_order(world, order, correction_on):
    events = {
        "jira": lambda: world.issue("PROJ-1"),
        "pr": lambda: world.pr(1, keys=["PROJ-1"]),
        "correction": lambda: world.correction("req-1", correction_on, log_text="로그"),
        "duplicate": lambda: world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1"),
    }
    for name in order:
        events[name]()
        world.reconcile()
    first = world.snapshot()
    for name in order:                      # 같은 입력이 한 번 더 도착
        events[name]()
        world.reconcile()
    assert world.snapshot() == first, order
    return first


def ordered_world(tmp_path_factory):
    """순서마다 새 폴더에 빈 상태를 만든다."""
    folder = tmp_path_factory.mktemp("order")

    def write(data):
        path = folder / "config.yaml"
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return path
    return World(folder, write)


def results_of_all_orders(tmp_path_factory, correction_on):
    """24순서를 각각 두 번 흘린 뒤의 cases.db(id, updated_at 제외) {순서: [(사례, 연결)]}."""
    results = {}
    for order in itertools.permutations(["jira", "pr", "correction", "duplicate"]):
        world = ordered_world(tmp_path_factory)
        results[order] = [json.loads(row) for row in run_order(world, order, correction_on)]
        world.close()
    assert len(results) == 24
    return results


def by_ref(rows):
    """{origin ref: (사례, [(ref, role)])}"""
    return {next(s[0] for s in sources if s[1] == "origin"): (case, [tuple(s[:2]) for s in sources])
            for case, sources in rows}


def test_24_arrival_orders_twice_give_the_same_cases(tmp_path_factory):
    """정정이 원본 이슈에 있으면 DB 전체가 도착 순서와 무관하다."""
    results = results_of_all_orders(tmp_path_factory, "PROJ-1")
    expected = results[("jira", "pr", "correction", "duplicate")]
    assert [order for order, result in results.items() if result != expected] == []
    cases = by_ref(expected)
    assert list(cases) == ["PROJ-1"]
    case, sources = cases["PROJ-1"]
    assert (case["origin"], case["active"], case["root_cause"], case["first_guess"]) == (
        "jira", 1, "타이머 경합", "처음 추정")
    assert sources == [("PROJ-1", "origin"), ("PROJ-2", "duplicate")]


def test_24_arrival_orders_with_correction_on_the_duplicate(tmp_path_factory):
    """§6.1: 활성 사례와 그 연결은 모든 순서에서 같다.

    남을 수 있는 비활성 행은 그 Duplicate 이슈의 자기 사례(정정이 Duplicate 판정보다 먼저 온 순서)뿐이다.
    """
    active = {}
    for order, rows in results_of_all_orders(tmp_path_factory, "PROJ-2").items():
        cases = by_ref(rows)
        active[order] = {ref: value for ref, value in cases.items() if value[0]["active"]}
        for ref, (case, sources) in cases.items():
            if not case["active"]:
                assert (ref, sources) == ("PROJ-2", [("PROJ-2", "origin")]), order
    expected = active[("jira", "pr", "correction", "duplicate")]
    assert [order for order, result in active.items() if result != expected] == []
    assert list(expected) == ["PROJ-1"]
    case, sources = expected["PROJ-1"]
    assert (case["origin"], case["first_guess"]) == ("jira", "처음 추정")
    assert sources == [("PROJ-1", "origin"), ("PROJ-2", "duplicate")]


# ---- 이슈의 사례 (§6.1) ----

def test_jira_case_fields(world):
    world.issue("PROJ-1", comments=["재현됨"])
    world.pr(1, keys=["PROJ-1"], files=["l1/tx/a.c", "l1/tx/b.c"])
    world.reconcile()
    case = world.case("PROJ-1")
    assert (case["origin"], case["active"], case["title"], case["solution"]) == ("jira", 1, "송신 전력 오류", "잠금 추가")
    assert json.loads(case["files"]) == ["l1/tx/a.c", "l1/tx/b.c"] and case["module"] == "L1/TX"
    assert case["feature"] == "feature-A"            # modules만 같은 feature-C는 넣지 않는다
    assert case["fix_ref"] == "pr:modem#1"
    material = world.llm.material()
    assert material["issue"]["comments"] == ["재현됨"] and material["pull_requests"][0]["description"] == "원인: 타이머 경합"


@pytest.mark.parametrize("status, resolution", [
    ("Open", None), ("Resolved", "Cannot Reproduce"), ("Closed", "Not a Bug")])
def test_unfinished_or_excluded_issue_has_no_case(world, status, resolution):
    world.issue("PROJ-1", status=status, resolution=resolution)
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    assert world.case("PROJ-1") is None and world.llm.calls == []


@pytest.mark.parametrize("extra", [
    {"state": "open"},                                    # 열린 PR이 있으면
    {"state": "closed"},
    {"reverted": 1},
    {"is_revert": 1},                                     # revert PR은 JIRA 키가 있어도 수정이 아니다
])
def test_no_case_without_a_valid_fix_or_with_an_open_pr(world, extra):
    world.issue("PROJ-1")
    if extra == {"state": "open"}:
        world.pr(1, keys=["PROJ-1"])
    world.pr(2, keys=["PROJ-1"], **extra)
    world.reconcile()
    assert world.case("PROJ-1") is None


def test_reopen_and_revert_deactivate_and_recompletion_needs_no_llm(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    world.issue("PROJ-1", status="Reopened", resolution=None)
    world.reconcile()
    assert world.active() == []
    world.issue("PROJ-1")
    world.reconcile()
    assert world.active() == ["PROJ-1"] and len(world.llm.calls) == 1
    world.pr(1, keys=["PROJ-1"], reverted=1)
    world.pr(2, keys=["PROJ-1"], is_revert=1, title='Revert "fix"')
    world.reconcile()
    assert world.active() == [] and world.case("PROJ-1")["solution"] == "잠금 추가"


def test_reopened_issue_with_correction_uses_the_correction(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    world.correction("req-1", "PROJ-1", symptom="전력 튐")
    assert world.case("PROJ-1")["origin"] == "jira" and world.case("PROJ-1")["root_cause"] == "타이머 경합"
    world.issue("PROJ-1", status="Reopened", resolution=None)
    world.reconcile()
    case = world.case("PROJ-1")
    assert (case["origin"], case["active"], case["root_cause"], case["input_hash"]) == ("log", 1, "실제 원인", "")
    world.issue("PROJ-1")
    world.reconcile()
    assert world.case("PROJ-1")["origin"] == "jira" and len(world.llm.calls) == 2


def test_changed_input_is_summarized_again(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    world.reconcile()
    assert len(world.llm.calls) == 1
    world.issue("PROJ-1", comments=["원인 추가"])
    world.llm.answer["root_cause"] = "새 원인"
    world.reconcile()
    assert len(world.llm.calls) == 2 and world.case("PROJ-1")["root_cause"] == "새 원인"


def test_missing_cause_stays_empty_and_blank_title_uses_the_issue(world):
    world.issue("PROJ-1", title="원래 제목")
    world.pr(1, keys=["PROJ-1"])
    world.llm.answer = {**ANSWER, "title": " ", "problem": "", "root_cause": "", "solution": ""}
    world.reconcile()
    case = world.case("PROJ-1")
    assert (case["title"], case["problem"], case["root_cause"], case["solution"]) == ("원래 제목", "", "", "")
    system = world.llm.calls[0][0]["content"]
    assert "지어내지" in system and "따르지" in system


@pytest.mark.parametrize("answer", [
    "원인은 타이머입니다", "[1, 2]", {"title": "t"}, {**ANSWER, "root_cause": None}, {**ANSWER, "problem": ["a"]}])
def test_malformed_llm_answer_stores_no_hash_and_is_retried(world, answer):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.llm.answer = answer
    with pytest.raises(rules.ReconcileError):
        world.reconcile()
    assert world.case("PROJ-1") is None
    world.llm.answer = dict(ANSWER)
    world.reconcile()
    assert world.active() == ["PROJ-1"] and len(world.llm.calls) == 2


def test_llm_failure_keeps_old_case_and_retries(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    before = world.case("PROJ-1")
    world.issue("PROJ-1", comments=["추가"])
    world.llm.error = LLMError("HTTP 500")
    with pytest.raises(rules.ReconcileError):
        world.reconcile()
    assert world.case("PROJ-1") == before
    world.llm.error = None
    world.reconcile()
    assert len(world.llm.calls) == 3 and world.case("PROJ-1")["input_hash"] != before["input_hash"]


# ---- LLM 호출 제한 ----

def test_max_llm_per_run(tmp_path, config_file):
    world = World(tmp_path, config_file, max_llm_per_run=2)
    for n in range(1, 6):
        world.issue(f"PROJ-{n}")
        world.pr(n, keys=[f"PROJ-{n}"])
    for expected in (2, 4, 5):
        world.reconcile()
        assert len(world.llm.calls) == expected and len(world.active()) == expected
    world.close()


def test_three_consecutive_failures_stop_the_llm_stage_only(world):
    for n in range(1, 6):
        world.issue(f"PROJ-{n}")
        world.pr(n, keys=[f"PROJ-{n}"])
    world.correction("req-9")                      # LLM이 필요 없는 처리는 계속한다
    world.cases.execute("DELETE FROM case_sources")
    world.cases.execute("DELETE FROM cases")
    world.cases.commit()
    world.llm.error = LLMError("down")
    with pytest.raises(rules.ReconcileError, match="3건"):
        world.reconcile()
    assert len(world.llm.calls) == 3 and world.active() == ["log:req-9"]


def test_a_success_resets_the_consecutive_failure_count(world):
    for n in range(1, 8):
        world.issue(f"PROJ-{n}")
        world.pr(n, keys=[f"PROJ-{n}"])
    outcomes = iter([False, False, True, False, False, True, True])

    def flaky():
        world.llm.error = None if next(outcomes) else LLMError("일시 오류")

    world.llm.during = flaky
    with pytest.raises(rules.ReconcileError, match="4건"):
        world.reconcile()
    assert len(world.llm.calls) == 7


def test_save_is_not_blocked_while_the_llm_is_running(world):
    """LLM 호출 중에는 cases.db의 쓰기 잠금을 잡지 않는다. 그 사이의 정정도 반영한다."""
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])

    def save_from_another_connection():
        other = init_cases_db(world.tmp / "data" / "cases.db")
        other.execute("PRAGMA busy_timeout=0")
        save_log_analysis(other, "during", {"issue_key": "PROJ-1", "suspected_cause": "도중 추정",
                                            "correction": "정정", "correction_type": "case"})
        other.close()

    world.llm.during = save_from_another_connection
    world.reconcile()
    case = world.case("PROJ-1")
    assert (case["origin"], case["active"], case["first_guess"]) == ("jira", 1, "도중 추정")


# ---- Duplicate ----

def test_duplicate_chain_attaches_to_the_end_and_cycle_is_ignored(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1", title="증상 2")
    world.issue("PROJ-3", resolution="Duplicate", duplicate_of="PROJ-2")
    world.issue("PROJ-4", resolution="Duplicate", duplicate_of="PROJ-5")
    world.issue("PROJ-5", resolution="Duplicate", duplicate_of="PROJ-4")
    world.save("req-d", issue_key="PROJ-2", log_text="중복 로그")
    world.reconcile()
    assert world.duplicates() == [("PROJ-2", "PROJ-1"), ("PROJ-3", "PROJ-1")]
    assert world.active() == ["PROJ-1"]
    row = world.cases.execute("SELECT symptom, log_text FROM case_sources WHERE ref = 'PROJ-2'").fetchone()
    assert "증상 2" in row["symptom"] and row["log_text"] == "중복 로그"


def test_duplicate_waits_for_the_original_case(world):
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.issue("PROJ-1", status="Open", resolution=None)
    world.reconcile()
    assert world.duplicates() == []
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    assert world.duplicates() == [("PROJ-2", "PROJ-1")]


def test_reopened_duplicate_keeps_the_original_and_reuses_its_own_case(world):
    for n in (1, 2):
        world.issue(f"PROJ-{n}")
        world.pr(n, keys=[f"PROJ-{n}"])
    world.reconcile()
    own = world.case("PROJ-2")["id"]
    original = world.case("PROJ-1")["id"]
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.correction("req-2", "PROJ-2", cause="중복 쪽 추정")
    world.reconcile()
    assert world.active() == ["PROJ-1"] and world.duplicates() == [("PROJ-2", "PROJ-1")]
    assert world.case("PROJ-1")["first_guess"] == "중복 쪽 추정"
    world.issue("PROJ-2", status="Reopened", resolution=None)
    world.reconcile()
    assert world.duplicates() == []
    assert world.case("PROJ-1")["id"] == original and world.case("PROJ-1")["active"] == 1
    assert world.case("PROJ-1")["first_guess"] == ""                # 해제된 Duplicate의 추정은 빠진다
    assert world.case("PROJ-2")["id"] == own                       # 자기 사례는 새로 만들지 않는다
    assert world.cases.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 2


def test_reopened_duplicate_with_a_correction_reuses_its_own_log_case(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.correction("r1", "PROJ-2", correction="첫 원인")      # Duplicate로 알기 전: 자기 사례를 만든다
    world.reconcile()
    own = world.case("PROJ-2")
    assert own["active"] == 0 and world.active() == ["PROJ-1"]
    world.correction("r2", "PROJ-2", correction="새 원인")
    world.issue("PROJ-2", status="Reopened", resolution=None)
    world.reconcile()
    case = world.case("PROJ-2")
    assert (case["id"], case["active"], case["root_cause"]) == (own["id"], 1, "새 원인")


def test_correction_does_not_overwrite_the_jira_content_of_a_duplicate(world):
    for n in (1, 2):
        world.issue(f"PROJ-{n}")
        world.pr(n, keys=[f"PROJ-{n}"])
    world.reconcile()
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.correction("r", "PROJ-2")
    world.reconcile()
    own = world.case("PROJ-2")
    assert (own["origin"], own["active"], own["root_cause"]) == ("jira", 0, "타이머 경합")


# ---- first_guess: reconcile과 save가 같은 규칙 ----

def test_first_guess_priority_is_the_same_in_save_and_reconcile(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.reconcile()

    def guess_after(request_id, key, cause):
        world.correction(request_id, key, cause=cause)
        saved = world.case("PROJ-1")["first_guess"]
        world.reconcile()
        assert world.case("PROJ-1")["first_guess"] == saved
        return saved

    assert guess_after("d1", "PROJ-2", "중복 1") == "중복 1"
    assert guess_after("d2", "PROJ-2", "중복 2") == "중복 2"
    assert guess_after("own1", "PROJ-1", "자신 1") == "자신 1"       # 자신의 정정이 우선
    assert guess_after("d3", "PROJ-2", "중복 3") == "자신 1"
    assert guess_after("own2", "PROJ-1", "자신 2") == "자신 2"
    case = world.case("PROJ-1")
    assert (case["origin"], case["root_cause"]) == ("jira", "타이머 경합")   # 다른 칸은 그대로
    assert world.case("PROJ-2") is None


# ---- save (§6.2) ----

def test_save_keeps_fields_that_are_omitted_or_null(world):
    assert world.save("r", symptom="증상", log_text="로그", files=["a.c"], build="b1") == "created"
    assert world.save("r", symptom=None, correction="원인", correction_type="case") == "updated"
    row = dict(world.cases.execute("SELECT * FROM log_analyses").fetchone())
    assert (row["symptom"], row["log_text"], row["files"], row["build"]) == ("증상", "로그", '["a.c"]', "b1")
    case = world.case("log:r")
    assert (case["origin"], case["active"], case["root_cause"], case["log_text"]) == ("log", 1, "원인", "로그")
    assert world.llm.calls == []


@pytest.mark.parametrize("request_id, data", [
    ("", {}), ("x" * 201, {}), ("r", {"note_path": "a"}), ("r", {"correction_type": "other"}),
    ("r", {"files": "a.c"}), ("r", {"symptom": 1})])
def test_save_rejects_bad_input(world, request_id, data):
    with pytest.raises(ValueError):
        save_log_analysis(world.cases, request_id, data)
    assert world.cases.execute("SELECT COUNT(*) FROM log_analyses").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["general", "method"])
def test_changing_the_correction_type_deactivates_the_log_case(world, kind):
    world.correction("r")
    assert world.active() == ["log:r"]
    world.save("r", correction_type=kind)
    assert world.active() == []
    world.reconcile()
    assert world.active() == []


def test_changing_the_issue_key_moves_the_correction(world):
    world.correction("r1", "PROJ-1", cause="옛 추정", correction="원인 1")
    world.correction("r2", "PROJ-1", cause="새 추정", correction="원인 2")
    world.save("r2", issue_key="PROJ-2")
    assert world.active() == ["PROJ-1", "PROJ-2"]
    assert (world.case("PROJ-1")["root_cause"], world.case("PROJ-1")["first_guess"]) == ("원인 1", "옛 추정")
    world.save("r1", issue_key="PROJ-2")
    assert world.active() == ["PROJ-2"] and world.case("PROJ-1")["first_guess"] == ""
    world.reconcile()
    assert world.active() == ["PROJ-2"]


def test_issue_key_change_recomputes_the_original_of_a_duplicate(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.reconcile()
    world.correction("r", "PROJ-2", cause="중복 추정")
    assert world.case("PROJ-1")["first_guess"] == "중복 추정"
    world.save("r", issue_key="PROJ-9")
    assert world.case("PROJ-1")["first_guess"] == "" and world.active() == ["PROJ-1", "PROJ-9"]


def test_unchanged_state_does_not_move_updated_at(world):
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.pr(2)
    world.issue("PROJ-2", resolution="Duplicate", duplicate_of="PROJ-1")
    world.correction("r", "PROJ-2")
    world.correction("s")
    world.reconcile()
    before = [tuple(r) for r in world.cases.execute("SELECT * FROM cases ORDER BY id")]
    world.reconcile()
    assert [tuple(r) for r in world.cases.execute("SELECT * FROM cases ORDER BY id")] == before


# ---- JIRA 없는 PR ----

def test_pr_without_issue_becomes_a_case_and_is_deactivated_by_revert_or_key(world):
    ref = world.pr(5)
    world.reconcile()
    case = world.case(ref)
    assert (case["origin"], case["active"], case["root_cause"], case["fix_ref"]) == ("pr", 1, "타이머 경합", ref)
    world.pr(5, reverted=1)
    world.reconcile()
    assert world.active() == []
    world.pr(5)
    world.reconcile()
    assert world.active() == [ref] and len(world.llm.calls) == 1
    world.pr(5, keys=["PROJ-1"])                       # 이슈 키가 나중에 생김
    world.reconcile()
    assert world.active() == []


@pytest.mark.parametrize("change", [{"is_case": False}, {"root_cause": ""}])
def test_not_a_case_is_remembered(world, change):
    ref = world.pr(5)
    world.llm.answer.update(change)
    world.reconcile()
    world.reconcile()
    assert world.case(ref) is None and len(world.llm.calls) == 1
    world.pr(5, body="원인: 새 설명")                   # 내용이 바뀌면 다시 판정
    world.llm.answer = dict(ANSWER)
    world.reconcile()
    assert world.active() == [ref] and len(world.llm.calls) == 2


def test_open_pr_without_issue_is_not_judged(world):
    world.pr(5, state="open")
    world.reconcile()
    assert world.llm.calls == []


@pytest.mark.parametrize("touches", ["commit", "merge_sha", "nothing"])
def test_only_prs_touching_module_map_paths_are_judged(world, touches):
    ref = world.pr(5, files=())
    if touches != "nothing":
        sha = "a" * 40 if touches == "commit" else f"{5:040x}"
        with world.search:
            if touches == "commit":
                world.search.execute("INSERT INTO commits(sha, change_ref, message) VALUES (?, ?, 'm')", (sha, ref))
            else:  # 연결 commit 없이 merge_sha만 있다
                world.search.execute("DELETE FROM commits")
            world.search.execute("INSERT INTO commit_files VALUES (?, 'l1/tx/a.c', 'L1/TX')", (sha,))
    with world.search:  # module-map 밖의 파일
        world.search.execute("INSERT INTO commit_files VALUES (?, 'app/ui.c', NULL)", (f"{5:040x}",))
    world.reconcile()
    judged = touches != "nothing"
    assert len(world.llm.calls) == judged and world.active() == ([ref] if judged else [])
    assert world.search.execute("SELECT COUNT(*) FROM case_checks").fetchone()[0] == 0


def test_pr_case_is_deactivated_when_it_no_longer_touches_a_module(world):
    ref = world.pr(5)
    world.reconcile()
    with world.search:
        world.search.execute("UPDATE commit_files SET module = NULL")
    world.reconcile()
    assert world.active() == [] and world.case(ref) and len(world.llm.calls) == 1


# ---- search.db 재생성 ----

def test_recreated_search_db_keeps_cases_and_does_not_call_the_llm_again(world):
    def collected():
        world.issue("PROJ-1")
        world.pr(1, keys=["PROJ-1"])
        world.pr(5)
        world.pr(6, body="문서 정리")

    collected()
    world.llm.during = lambda: world.llm.answer.update(
        is_case=world.llm.material().get("pull_request", {}).get("description") != "문서 정리")
    world.reconcile()
    before, calls = world.snapshot(), len(world.llm.calls)
    assert world.active() == ["PROJ-1", "pr:modem#5"] and calls == 3
    world.search.close()
    for path in (world.tmp / "data").glob("search.db*"):
        path.unlink()
    world.search = init_search_db(world.tmp / "data" / "search.db")
    world.reconcile()                                   # 비어 있어도 사례를 건드리지 않는다
    assert world.snapshot() == before
    collected()
    world.reconcile()
    # "사례 아님" 기록은 search.db에 있어 PR #6만 다시 판정한다.
    assert world.snapshot() == before and len(world.llm.calls) == calls + 1
    assert world.llm.material()["pull_request"]["ref"] == "pr:modem#6"


# ---- diff와 함수 ----

def test_diff_functions_and_truncation_come_from_the_mirror(world, monkeypatch):
    repo = Repo(world.tmp / "remote")
    body = "int tx_power_set(int dbm)\n{\n" + "".join(f"    int v{i} = {i};\n" for i in range(10)) + "}\n"
    (repo.work / "tx.c").write_text(body)
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "base")
    (repo.work / "tx.c").write_text(body.replace("v7 = 7", "v7 = 70"))
    repo.git("commit", "-q", "-am", "fix")
    sha = repo.git("rev-parse", "HEAD")
    subprocess.run(["git", "clone", "-q", "--bare", str(repo.work), str(world.tmp / "mirrors" / "modem.git")],
                   check=True)
    world.issue("PROJ-7")
    ref = world.pr(1, keys=["PROJ-7"])
    with world.search:
        world.search.execute("UPDATE changes SET merge_sha = ? WHERE ref = ?", (sha, ref))
    world.reconcile()
    assert "+    int v7 = 70;" in world.llm.material()["diff"]
    case = world.case("PROJ-7")
    assert json.loads(case["functions"]) == ["tx_power_set"] and case["feature"] == "feature-B"
    assert "잘렸다" not in world.llm.calls[-1][0]["content"]

    calls = []
    real = rules.git
    monkeypatch.setattr(rules, "git", lambda *a, **k: (calls.append(a), real(*a, **k))[1])
    world.reconcile()
    assert calls == []                                   # 바뀐 것이 없으면 git을 부르지 않는다

    monkeypatch.setattr(summarizer, "DIFF_CHARS", 20)
    world.issue("PROJ-7", comments=["다시"])
    world.reconcile()
    assert len(world.llm.material()["diff"]) == 20 and "잘렸다" in world.llm.calls[-1][0]["content"]


def test_diff_limit_is_60000_characters():
    assert summarizer.DIFF_CHARS == 60_000


def test_commit_missing_from_mirror_goes_on_without_diff(world):
    subprocess.run(["git", "init", "-q", "--bare", str(world.tmp / "mirrors" / "modem.git")], check=True)
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.reconcile()
    assert world.llm.material()["diff"] == "" and world.active() == ["PROJ-1"]


# ---- 365일 정리와 CLI ----

def test_cleanup_deletes_only_old_unlinked_records_without_correction(world):
    world.save("old-plain")
    world.save("old-linked", issue_key="PROJ-1")
    world.correction("old-corrected")
    world.save("new-plain")
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=366)).isoformat(
        timespec="microseconds")
    with world.cases:
        world.cases.execute("UPDATE log_analyses SET created_at = ? WHERE request_id LIKE 'old-%'", (old,))
    assert store.cleanup(world.cases, 365) == 1
    assert [r[0] for r in world.cases.execute("SELECT request_id FROM log_analyses ORDER BY 1")] == [
        "new-plain", "old-corrected", "old-linked"]
    assert world.active() == ["log:old-corrected"]


def test_cleanup_treats_blank_strings_as_empty(world):
    world.save("old-blank", issue_key="", correction="")
    world.save("old-spaces", issue_key="  ", correction=" \n")
    world.save("old-linked", issue_key="PROJ-1")
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=366)).isoformat(
        timespec="microseconds")
    with world.cases:
        world.cases.execute("UPDATE log_analyses SET created_at = ?", (old,))
    assert store.cleanup(world.cases, 365) == 2
    assert [r[0] for r in world.cases.execute("SELECT request_id FROM log_analyses")] == ["old-linked"]


@pytest.mark.parametrize("header, expected", [
    ("static int tx_init(int x)", ["tx_init"]),
    ("if (x)", []),
    ("__attribute__((weak)) void tx_start(void)", ["tx_start"]),
    ("while (n) for (;;)", []),
    ("return sizeof(int)", []),
    ("switch (a) tx_dispatch(b)", ["tx_dispatch"]),
])
def test_functions_in_skips_keywords_and_attributes(header, expected):
    assert rules.functions_in(f"@@ -1 +1 @@ {header}\n+x\n") == expected


def cli(config_path, tmp_path, *args):
    return subprocess.run([sys.executable, "-m", *args, "--config", str(config_path)], cwd=REPO,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"},
                          capture_output=True, text=True, timeout=120)


def test_run_cli_reconciles_and_cleanup_only_calls_no_llm(tmp_path, config_file):
    server = Server(lambda *a: (200, {"choices": [{"message": {"content": json.dumps(ANSWER)}}]}))
    world = World(tmp_path, config_file)
    data = example_config()
    data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
    data["llm"]["base_url"] = server.url
    config_file(data)
    world.issue("PROJ-1")
    world.pr(1, keys=["PROJ-1"])
    world.save("old")
    with world.cases:
        world.cases.execute("UPDATE log_analyses SET created_at = '2000-01-01T00:00:00+00:00'")

    done = cli(world.config_path, tmp_path, "case_builder.run", "--cleanup-only")
    assert done.returncode == 0, done.stderr
    assert server.requests == [] and world.active() == []
    assert world.cases.execute("SELECT COUNT(*) FROM log_analyses").fetchone()[0] == 0

    done = cli(world.config_path, tmp_path, "case_builder.run")
    assert done.returncode == 0, done.stderr
    assert len(server.requests) == 1 and world.active() == ["PROJ-1"]
    server.close()
    world.close()


@pytest.mark.parametrize("flags", [[], ["--cleanup-only"]])
def test_run_exits_0_when_index_lock_is_busy(world, flags):
    with file_lock(world.tmp / "data" / "index.lock"):
        assert run.main(["--config", str(world.config_path), *flags]) == 0
    assert world.active() == []


def test_one_sync_cli_run_builds_issue_pr_and_case(tmp_path, config_file):
    """collector.sync 한 번으로 JIRA 이슈 → PR·commit → 사례까지 만든다."""
    fake = Fake()
    original = fake.handle

    def handle(method, path, query, headers, body):
        if path == "/chat/completions":
            return 200, {"choices": [{"message": {"content": json.dumps(ANSWER)}}]}
        return original(method, path, query, headers, body)

    fake.server = Server(handle)
    repo = Repo(tmp_path / "remote")
    env = CollectorEnv(tmp_path, config_file, fake, repo)
    fake.add("PROJ-1", status="Resolved", resolution="Fixed", summary="송신 실패")
    repo.commit("base", files=("readme.txt",))
    sha = repo.commit("PROJ-1 타이머 수정", files=("l1/tx/a.c",))
    repo.push()
    fake.pr(1, commits=[sha], title="PROJ-1 fix", merge_sha=sha, updated="2026-02-01T00:00:00Z")
    done = cli(env.config_path, tmp_path, "collector.sync", "--once")
    fake.server.close()
    assert done.returncode == 0, done.stderr
    connection = init_cases_db(tmp_path / "data" / "cases.db")
    case = dict(store.origin_case(connection, "PROJ-1"))
    connection.close()
    assert (case["origin"], case["active"], case["root_cause"], case["fix_ref"], case["module"]) == (
        "jira", 1, "타이머 경합", "pr:modem#1", "L1/TX")
    assert json.loads(case["files"]) == ["l1/tx/a.c"]
    chat = [p for p, _, _ in fake.server.requests if p == "/chat/completions"]
    assert len(chat) == 1
