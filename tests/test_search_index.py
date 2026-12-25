"""spec §3.3: 절 분할, 식별자, 3단계 검색, 재구축."""
import pytest

from common.meta import Meta
from db.schema import init_search_db
from db.search_index import (extract_identifiers, query_terms, rebuild_wiki_and_sources, reindex_issues,
                             search_sections, split_sections)

VALID_PAGES = ["tx-power-control", "rf-calibration"]  # retired-page는 제외 페이지


@pytest.fixture
def meta(kb_data):
    return Meta.load(kb_data / "meta")


@pytest.fixture
def index(tmp_path, kb_data, meta):
    connection = init_search_db(tmp_path / "search.db")
    rebuild_wiki_and_sources(connection, kb_data, VALID_PAGES, meta)
    yield connection
    connection.close()


def test_split_sections_ignores_headings_inside_fences():
    text = "서두\n# 하나\n본문\n```\n# 코드\n```\n### 셋\n#### 넷\n"
    assert [t for t, _ in split_sections(text, "문서")] == ["문서", "하나", "셋"]
    assert split_sections("본문만")[0][0] == "(overview)"


def test_identifiers_with_korean_particles():
    text = "NV_FEAT_A_ENABLE를 0x1A03이 feat_a_init에서 TX_CONFIG_REQ가 L1_TxConfig와 txPowerCtrl을"
    assert extract_identifiers(text) == ["0x1a03", "nv_feat_a_enable", "feat_a_init", "tx_config_req",
                                         "l1_txconfig", "txpowerctrl"]
    assert extract_identifiers("UTF 송신 power") == []


@pytest.mark.parametrize("query", [
    "NV_FEAT_A_ENABLE", "0x1a03", "feat_a_init", "txPowerCtrl", "L1_TxConfig",
    "NV_FEAT_A_ENABLE를 enable", "0x1A03이 발생", "feat_a_init에서 init power", "TX_CONFIG_REQ가", "txPowerCtrl을",
])
def test_identifier_match_ranks_first(index, query):
    first = search_sections(index, query)[0]
    assert (first["page"], first["section"], first["match_kind"]) == ("tx-power-control", "초기화", "identifier")


@pytest.mark.parametrize("query", ["소모전류", "소모전류를", "소모전류를 알려줘"])
def test_korean_particle_is_stripped(index, query):
    first = search_sections(index, query)[0]
    assert (first["section"], first["match_kind"]) == ("측정", "fts")


def test_particle_variants():
    assert query_terms("소모전류에서 전류를 이 온도 power를") == [
        ["소모전류에서", "소모전류"], ["전류를", "전류"], ["이"], ["온도"], ["power를", "power"]]


def test_long_terms_are_combined_with_or(index):
    assert {r["page"] for r in search_sections(index, "소모전류 보정한다", limit=10)} >= {
        "tx-power-control", "rf-calibration"}


@pytest.mark.parametrize("query", ["전류", "전류를"])
def test_two_letter_word_uses_like(index, query):
    results = [r for r in search_sections(index, query, limit=10) if r["match_kind"] == "like"]
    assert {r["section"] for r in results} == {"측정", "보정 절차"}


def test_like_runs_only_when_earlier_stages_leave_room(index):
    assert [r["match_kind"] for r in search_sections(index, "소모전류 전류", limit=1)] == ["fts"]
    assert "like" in {r["match_kind"] for r in search_sections(index, "소모전류 전류", limit=5)}


def test_like_order_and_wildcard_escape(index):
    index.execute("INSERT INTO sections(title, body, page, type) VALUES"
                  " ('기타', '온도 전압', 'two-words', 'wiki'), ('온도', '내용', 'in-title', 'wiki'),"
                  " ('기타', '온도', 'body-only', 'wiki')")
    pages = [r["page"] for r in search_sections(index, "온도 전압", type="wiki") if r["match_kind"] == "like"]
    assert pages == ["two-words", "in-title", "body-only"]  # 일치 토큰 수, 그다음 제목 일치
    # `_`는 임의 글자가 아니다. 본문에 "we"(power)는 있고 글자 그대로의 "w_"는 없다.
    texts = " ".join(f"{r[0]} {r[1]}" for r in index.execute("SELECT title, body FROM sections")).lower()
    assert "we" in texts and "w_" not in texts
    assert search_sections(index, "w_") == []


def test_excluded_pages_and_stripped_parts_are_not_searchable(index):
    for query in ("RETIRED_ONLY_ID", "폐기절차", "SOURCES_ONLY_ID", "monochrome", "skinparam"):
        assert search_sections(index, query) == [], query
    assert search_sections(index, "THERMAL_LIMIT_IND")[0]["type"] == "source"
    bodies = " ".join(r[0] for r in index.execute("SELECT body FROM sections"))
    assert "적용 범위:" not in bodies and "orphaned" not in bodies


def test_branch_is_annotated_not_hidden(index, meta):
    def statuses(branch):
        return {r["page"]: r["branch_status"]
                for r in search_sections(index, "전류", type="wiki", branch=branch, meta=meta, limit=10)}
    assert statuses("Z") == {"tx-power-control": "다른 branch", "rf-calibration": "적용"}
    assert statuses("customer-a-y") == {"tx-power-control": "적용", "rf-calibration": "다른 branch"}
    assert set(statuses(None).values()) == {"모름"}


def test_type_and_module_filters(index):
    assert {r["type"] for r in search_sections(index, "TX power", type="source", limit=10)} == {"source"}
    assert {r["page"] for r in search_sections(index, "전류", module="RF")} == {"rf-calibration"}
    assert {r["page"] for r in search_sections(index, "전류", module="L1/TX")} == {
        "rf-calibration", "tx-power-control"}
    assert search_sections(index, "전류", module="L1") == []


def test_result_fields(index):
    wiki = search_sections(index, "txPowerCtrl")[0]
    assert (wiki["module"], wiki["source"]) == ("L1/TX", "hld-srs-data/feat-a-hld.md")
    assert "에러 코드 0x1A03" in wiki["snippet"]
    source = search_sections(index, "THERMAL_LIMIT_IND")[0]
    assert (source["page"], source["source"]) == ("hld-srs-data/feat-a-hld.md", "hld-srs-data/feat-a-hld.md")


def test_split_source_points_to_original_and_keeps_range(index, kb_data, meta):
    (kb_data / "sources/hld-srs-data/feat-a-hld--온도-제한-2.md").write_text("## 분할\nSPLIT_PART_ID\n",
                                                                           encoding="utf-8")
    rebuild_wiki_and_sources(index, kb_data, VALID_PAGES, meta)
    result = search_sections(index, "SPLIT_PART_ID", branch="Z", meta=meta)[0]
    assert (result["source"], result["branch_status"]) == ("hld-srs-data/feat-a-hld.md", "다른 branch")


def add_issue(connection, key, title, description, comments="[]"):
    connection.execute("INSERT OR REPLACE INTO issues(key, title, description, comments) VALUES (?,?,?,?)",
                       (key, title, description, comments))
    connection.commit()


def test_issue_reindex_replaces_only_that_issue(index):
    add_issue(index, "PROJ-1", "전송 실패", "OLD_ERROR_ID 발생", '["COMMENT_ID_X 확인"]')
    add_issue(index, "PROJ-2", "설명 없는 이슈", None)
    reindex_issues(index, ["PROJ-1", "PROJ-2"])
    found = search_sections(index, "COMMENT_ID_X")[0]
    assert (found["page"], found["type"], found["source"]) == ("PROJ-1", "issue", "jira:PROJ-1")
    assert search_sections(index, "설명 없는 이슈")[0]["page"] == "PROJ-2"
    add_issue(index, "PROJ-1", "전송 실패", "NEW_ERROR_ID 발생")
    reindex_issues(index, ["PROJ-1"])
    assert search_sections(index, "OLD_ERROR_ID") == []
    assert search_sections(index, "NEW_ERROR_ID")[0]["page"] == "PROJ-1"
    assert search_sections(index, "설명 없는 이슈")[0]["page"] == "PROJ-2"


def test_rebuild_replaces_wiki_and_sources_but_keeps_issues(index, kb_data, meta):
    add_issue(index, "PROJ-1", "이슈", "ISSUE_ONLY_ID")
    reindex_issues(index, ["PROJ-1"])
    before = index.execute("SELECT COUNT(*) FROM sections").fetchone()[0]
    rebuild_wiki_and_sources(index, kb_data, VALID_PAGES, meta)
    assert index.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == before
    assert index.execute("SELECT COUNT(*) FROM identifiers WHERE section_id NOT IN"
                         " (SELECT rowid FROM sections)").fetchone()[0] == 0
    assert search_sections(index, "ISSUE_ONLY_ID")[0]["type"] == "issue"


def test_failed_rebuild_keeps_previous_index(index, kb_data, meta):
    with pytest.raises(OSError):
        rebuild_wiki_and_sources(index, kb_data, ["tx-power-control", "missing-page"], meta)
    assert search_sections(index, "txPowerCtrl")[0]["page"] == "tx-power-control"
    assert search_sections(index, "대기 전류")[0]["page"] == "rf-calibration"


def test_jira_numbered_list_does_not_split_issue_into_sections(index):
    """JIRA 문법에서 줄 앞 `# `는 번호 목록이다. 이슈는 절 하나(제목=이슈 제목)다."""
    add_issue(index, "PROJ-3", "재현 절차 이슈", "재현 절차\n# 전원을 켠다\n# NV_STEP_TWO 를 설정한다",
              '["## 원인\\n# 타이머 만료"]')
    reindex_issues(index, ["PROJ-3"])
    rows = index.execute("SELECT title, body FROM sections WHERE page = 'PROJ-3'").fetchall()
    assert [r["title"] for r in rows] == ["재현 절차 이슈"]
    assert "# 전원을 켠다" in rows[0]["body"] and "타이머 만료" in rows[0]["body"]
    assert search_sections(index, "NV_STEP_TWO")[0]["section"] == "재현 절차 이슈"


@pytest.mark.parametrize("length, truncated", [(4000, False), (4001, True)])
def test_snippet_is_cut_at_4000_characters(index, length, truncated):
    body = "NV_LONG_BODY " + "가" * (length - len("NV_LONG_BODY "))
    add_issue(index, "PROJ-9", "긴 이슈", body, "[]")
    reindex_issues(index, ["PROJ-9"])
    result = search_sections(index, "NV_LONG_BODY")[0]
    assert result["snippet"] == body[:4000] and result["truncated"] is truncated


def test_source_sections_carry_modules_of_linked_features_without_duplicates(tmp_path, kb_data, meta):
    meta.features["feature-C"] = {"modules": ["RF", "L1/TX"], "docs": ["hld-srs-data/feat-a-hld.md"]}
    meta.features["feature-A"]["modules"] = ["L1/TX", "L1/RX"]
    connection = init_search_db(tmp_path / "search.db")
    rebuild_wiki_and_sources(connection, kb_data, VALID_PAGES, meta)
    modules = {r[0] for r in connection.execute("SELECT module FROM sections WHERE type = 'source'")}
    assert modules == {"L1/TX, L1/RX, RF"}  # docs로 이어진 feature 순서대로, 중복 없이
    assert search_sections(connection, "THERMAL_LIMIT_IND", type="source", module="RF")
    connection.close()


def test_source_filtered_by_module_is_found(index):
    hits = search_sections(index, "THERMAL_LIMIT_IND", type="source", module="L1/TX")
    assert hits and all(h["type"] == "source" and h["module"] == "L1/TX" for h in hits)
