"""MCP 도구 7개의 로직 (spec §7.2, §7.3).

저장(save → cases.db) 말고는 읽기만 한다. meta와 wiki-index/_report.json은 호출할 때마다 읽어
야간 빌드 결과가 재시작 없이 반영된다. LLM은 부르지 않는다.
"""
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from case_builder.store import save_log_analysis
from common.markdown import HEADING, front_matter, lines, without_sources_section
from common.meta import APPLIES, Meta
from db.schema import init_cases_db
from db.search_index import (clean_source, extract_identifiers, query_terms, raw_path, search_sections,
                             source_documents, source_module, split_sections)

SEARCH_TYPES = ("wiki", "source", "issue")
# log 검색에서 버리는 날짜·시각
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
                       r"|(?<![\d.])\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?", re.ASCII)
MATCH_RATIO = 0.3
BODY_COLUMNS = ("title", "problem", "root_cause", "solution", "first_guess", "log_text", "test_case")


class InputError(ValueError):
    """호출한 쪽에 그대로 알려 주는 입력 오류. 메시지에 서버 내부 경로를 넣지 않는다."""


# ---- 공통 ----

@contextmanager
def _read(path: Path):
    """읽기 전용 연결. DB가 아직 없으면 None."""
    if not path.is_file():
        yield None
        return
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    try:
        yield connection
    finally:
        connection.close()


def _meta(config) -> Meta:
    return Meta.load(config.paths.kb_data / "meta")


def _report(config) -> dict:
    """wiki 빌드 보고서. 아직 없으면 빈 dict."""
    path = config.paths.kb_data / "wiki-index" / "_report.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _inside(root: Path, relative: str) -> Path:
    """root 밖(`..`, 절대 경로, 밖을 가리키는 심볼릭 링크)은 거부한다."""
    parts = PurePosixPath(relative)
    if "\0" in relative or parts.is_absolute() or ".." in parts.parts:
        raise InputError("허용되지 않는 경로")
    full = (root / relative).resolve()
    if not full.is_relative_to(root.resolve()):
        raise InputError("허용되지 않는 경로")
    return full


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:  # 너무 긴 이름
        return False


def _limit(config, limit: int) -> int:
    return max(1, min(limit, config.mcp.max_results))


# ---- search ----

def search(config, query: str, type: str | None = None, module: str | None = None, branch: str | None = None,
           limit: int = 5) -> dict:
    if not query or not query.strip():
        raise InputError("query가 비어 있음")
    if type and type not in SEARCH_TYPES:
        raise InputError(f"type은 {' | '.join(SEARCH_TYPES)} 중 하나")
    results = []
    with _read(config.paths.data / "search.db") as connection:
        if connection is not None:
            results = search_sections(connection, query, type, module, branch, _limit(config, limit), _meta(config))
    return {"query": query, "total": len(results), "results": results}


# ---- get_page ----

def _page(page_id, type_="", title="", module="", source="", sections=(), found=False):
    return {"id": page_id, "type": type_, "title": title, "module": module, "source": source,
            "sections": [{"heading": h, "content": c} for h, c in sections], "found": found}


def _source_page(config, page_id):
    path = _inside(config.paths.kb_data / "sources", page_id)
    if not _is_file(path):
        return _page(page_id, "source")
    text = clean_source(path.read_text(encoding="utf-8"))
    title = next((m[2] for line, fence in lines(text) if fence is None
                  and (m := HEADING.fullmatch(line)) and m[1] == "#"), path.stem)
    meta = _meta(config)
    raw_root = config.paths.kb_data / "raw-data"
    raw_files = {name: name for name in (unicodedata.normalize("NFC", p.relative_to(raw_root).as_posix())
                                         for p in raw_root.rglob("*.md"))}
    raw = raw_path(page_id, raw_files)
    module = source_module(meta, source_documents(meta).get(unicodedata.normalize("NFC", raw), []))
    return _page(page_id, "source", title, module, raw, split_sections(text, title), True)


def _issue_page(config, key):
    with _read(config.paths.data / "search.db") as connection:
        issue = connection and connection.execute("SELECT * FROM issues WHERE key = ?", (key,)).fetchone()
    if not issue:
        return _page(key, "issue")
    comments = json.loads(issue["comments"] or "[]")
    body = "\n\n".join(p for p in [issue["description"], *map(str, comments)] if p)
    title = issue["title"] or key
    return _page(key, "issue", title, "", f"jira:{key}", [(title, body)], True)


def _wiki_page(config, slug):
    if "/" in slug or slug.startswith("."):
        raise InputError("허용되지 않는 경로")
    path = _inside(config.paths.kb_data / "wiki" / "concepts", f"{slug}.md")
    if not _is_file(path):
        return _page(slug, "wiki")
    front, body = front_matter(path.read_text(encoding="utf-8"))
    title = str(front.get("title") or slug)
    module = ", ".join((_meta(config).page_modules.get(slug) or {}).get("modules") or [])
    source = ", ".join(front.get("sources") or []) or f"wiki/concepts/{slug}.md"
    page = _page(slug, "wiki", title, module, source, split_sections(without_sources_section(body), title), True)
    if reasons := (_report(config).get("excluded") or {}).get(slug):
        page.update(excluded=True, excluded_reason=", ".join(reasons))
    return page


def get_page(config, id: str, section: str | None = None) -> dict:
    page_id = unicodedata.normalize("NFC", id or "")
    if not page_id.strip():
        raise InputError("id가 비어 있음")
    keys = "|".join(map(re.escape, config.jira.project_keys))
    if page_id.endswith(".md"):
        page = _source_page(config, page_id)
    elif re.fullmatch(rf"(?:{keys})-[0-9]+", page_id):
        page = _issue_page(config, page_id)
    else:
        page = _wiki_page(config, page_id)
    if section and page["found"]:
        page["sections"] = [s for s in page["sections"] if s["heading"] == section]
        page["found"] = bool(page["sections"])
    return page


# ---- browse_index ----

def browse_index(config, path: str = "CP") -> dict:
    root = config.paths.kb_data / "wiki-index"
    target = _inside(root, path or ".")
    result = {"path": path, "content": "", "children": [], "found": False}
    if _is_file(target) and target.suffix == ".md":
        result.update(content=target.read_text(encoding="utf-8"), found=True)
    elif root.is_dir() and target.is_dir():
        for child in sorted(target.iterdir()):
            if child.resolve().is_relative_to(root.resolve()) \
                    and (child.is_dir() or (child.suffix == ".md" and child.name != "index.md")):
                result["children"].append(child.relative_to(root.resolve()).as_posix())
        index = target / "index.md"
        if index.is_file() and index.resolve().is_relative_to(root.resolve()):
            result["content"] = index.read_text(encoding="utf-8")
        result["found"] = True
    return result


# ---- get_feature / get_module ----

def get_feature(config, name: str, branch: str | None = None) -> dict:
    meta = _meta(config)
    feature = meta.features.get(name)
    found = name in meta.features
    feature = feature or {}
    raw_root = config.paths.kb_data / "raw-data"
    docs = []
    for doc in feature.get("docs") or []:
        path = _inside(raw_root, doc)
        chapters = []
        if _is_file(path):
            for line, fence in lines(path.read_text(encoding="utf-8-sig")):
                match = HEADING.fullmatch(line) if fence is None else None
                if match and len(match[1]) == 2:
                    chapters.append(match[2])
        docs.append({"path": doc, "chapters": chapters})
    start, end = feature.get("from"), feature.get("until")
    return {
        "name": name, "branch_status": meta.check_branch_applicability(branch, start, end),
        "from": start, "until": end, "replaces": feature.get("replaces"),
        **{key: feature.get(key) or [] for key in ("modules", "jira", "functions", "nv")},
        "docs": docs, "checks": (meta.feature_checks.get(name) or []) if found else [],
        "uncovered_chapters": (_report(config).get("uncovered_chapters") or {}).get(name) or [],
        "found": found,
    }


def get_module(config, name: str | None = None, path: str | None = None, branch: str | None = None) -> dict:
    if not name and not path:
        raise InputError("name 또는 path 중 하나가 필요함")
    meta = _meta(config)
    if not name:
        name = meta.match_path_to_module(path, branch)
    taxonomy = {str(n) for group in meta.taxonomy.values() for names in (group or {}).values() for n in names or []}
    if name not in meta.module_map and name not in taxonomy:  # 별칭으로 찾는다
        name_by_alias = next((m for m, spec in meta.module_map.items() if name in ((spec or {}).get("aliases") or [])),
                             None)
        name = name_by_alias or name
    if name not in meta.module_map and name not in taxonomy:
        return {"module": name or "", "paths": [], "aliases": [], "features": [], "wiki_pages": [], "found": False}
    spec = meta.module_map.get(name) or {}
    rules = []
    for rule in spec.get("paths") or []:
        rule = {"path": rule} if isinstance(rule, str) else rule
        start, end = rule.get("from"), rule.get("until")
        if not (start or end) and meta.resolve_dev_branch(branch):
            status = APPLIES  # 범위 없는 경로 규칙은 모든 branch에 적용 (§2.4)
        else:
            status = meta.check_branch_applicability(branch, start, end)
        rules.append({"path": rule["path"], "from": start, "until": end, "branch_status": status})
    excluded = _report(config).get("excluded") or {}
    concepts = config.paths.kb_data / "wiki" / "concepts"
    pages = sorted(slug for slug, info in meta.page_modules.items()
                   if name in ((info or {}).get("modules") or []) and slug not in excluded
                   and _is_file(concepts / f"{slug}.md"))
    return {
        "module": name, "paths": rules, "aliases": spec.get("aliases") or [],
        "features": [f for f, value in meta.features.items() if name in ((value or {}).get("modules") or [])],
        "wiki_pages": pages, "found": True,
    }


# ---- find_cases ----

def _match_text(query: str, body: str, lowered: str, is_log: bool):
    """일치하면 점수, 아니면 None. 식별자는 원문 body(camelCase는 대소문자가 필요)로, 단어는 소문자 lowered로 비교한다."""
    if is_log:
        query = TIMESTAMP.sub(" ", query)
    identifiers = set(extract_identifiers(query)) & set(extract_identifiers(body))
    # query_terms의 한 항목은 원형과 조사 뗀 형태이며 한 토큰으로 센다.
    terms = [usable for variants in query_terms(query)
             if (usable := [v.lower() for v in variants if len(v) >= 2 and not (is_log and v.isdigit())])]
    ratio = sum(any(v in lowered for v in variants) for variants in terms) / len(terms) if terms else 0
    if identifiers:
        return max(ratio, 0.5)
    return ratio if ratio >= MATCH_RATIO else None


def _match_case(case, duplicates, conditions, meta):
    """{조건 이름: 점수}."""
    body = "\n".join([*(case[c] or "" for c in BODY_COLUMNS),
                      *(d[k] or "" for d in duplicates for k in ("symptom", "log_text"))])
    lowered = body.lower()
    files, functions = json.loads(case["files"] or "[]"), json.loads(case["functions"] or "[]")
    matched = {}
    for name in ("text", "log"):
        if conditions.get(name) and (score := _match_text(conditions[name], body, lowered, name == "log")) is not None:
            matched[name] = score
    if path := conditions.get("path"):
        file_name = PurePosixPath(path.replace("\\", "/")).name
        module = meta.match_path_to_module(path)
        if file_name in {PurePosixPath(f).name for f in files}:
            matched["path"] = 1.0
        elif module and module in (case["module"] or "").split(", "):
            matched["path"] = 0.3
    if function := conditions.get("function"):
        if function in functions:
            matched["function"] = 1.0
        elif re.search(rf"(?<![A-Za-z0-9_]){re.escape(function)}(?![A-Za-z0-9_])", body):
            matched["function"] = 0.5
    return matched


def find_cases(config, text: str | None = None, path: str | None = None, log: str | None = None,
               function: str | None = None, limit: int = 5) -> dict:
    conditions = {k: v for k, v in (("text", text), ("path", path), ("log", log), ("function", function))
                  if v and v.strip()}
    if not conditions:
        raise InputError("text, path, log, function 중 하나 이상이 필요함")
    meta = _meta(config)
    found = []
    with _read(config.paths.data / "cases.db") as connection:
        if connection is not None:
            duplicates = {}
            for row in connection.execute("SELECT ref, case_id, symptom, log_text FROM case_sources"
                                          " WHERE role = 'duplicate' ORDER BY ref"):
                duplicates.setdefault(row["case_id"], []).append(
                    {"ref": row["ref"], "symptom": row["symptom"], "log_text": row["log_text"]})
            for case in connection.execute("SELECT * FROM cases WHERE active = 1"):
                if matched := _match_case(case, duplicates.get(case["id"], []), conditions, meta):
                    order = (len(matched), sum(matched.values()), case["updated_at"] or "")
                    found.append((order, case, matched, duplicates.get(case["id"], [])))
    found.sort(key=lambda item: item[0], reverse=True)
    fields = ("id", "origin", "title", "problem", "root_cause", "solution", "first_guess", "fix_ref", "module",
              "feature")
    return {"results": [
        {**{f: case[f] for f in fields},
         "files": json.loads(case["files"] or "[]"), "functions": json.loads(case["functions"] or "[]"),
         "log_text": case["log_text"], "test_case": case["test_case"], "duplicate_symptoms": symptoms,
         "matched_on": list(matched), "score": order[1]}
        for order, case, matched, symptoms in found[:_limit(config, limit)]]}


# ---- save ----

def save(config, kind: str, id: str, data: dict) -> dict:
    if kind != "log_analysis":
        raise InputError("kind는 log_analysis만 지원함")
    connection = init_cases_db(config.paths.data / "cases.db")
    try:
        action = save_log_analysis(connection, id, data)
    except ValueError as error:
        raise InputError(str(error)) from error
    finally:
        connection.close()
    return {"ok": True, "kind": kind, "id": id, "action": action}
