"""절 단위 색인과 3단계 검색 (spec §3.3)."""
import json
import re
import unicodedata
from pathlib import Path

from common.markdown import front_matter, lines, without_sources_section

IDENTIFIER_PATTERNS = [re.compile(p, re.ASCII) for p in (
    r"\b0x[0-9a-fA-F]{2,}\b",
    r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]{2,}\b",
    r"\b[A-Za-z][A-Za-z0-9]*[a-z][A-Z][A-Za-z0-9]{2,}\b|\b[a-z][A-Z][A-Za-z0-9]{2,}\b",
)]
PARTICLES = sorted("에서 으로 을 를 이 가 은 는 에 의 로 와 과 도".split(), key=len, reverse=True)
HANGUL = re.compile("[가-힣]")
SECTION_HEADING = re.compile(r"(#{1,3})\s+(.*?)\s*#*\s*")
SNIPPET_CHARS = 4000
DIAGRAM_STYLE = re.compile(r"\s*(skinparam|style|classDef)\b")


def extract_identifiers(text: str) -> list:
    found = (m.group(0).lower() for p in IDENTIFIER_PATTERNS for m in p.finditer(text))
    return list(dict.fromkeys(found))


def split_sections(markdown: str, default_title: str = "(overview)") -> list:
    """#, ##, ### 기준 [(제목, 본문)]. 내용 없는 서두는 뺀다."""
    sections, title, body, has_heading = [], default_title, [], False

    def flush():
        text = "\n".join(body).strip()
        if has_heading or text:
            sections.append((title, text))

    for line, fence in lines(markdown):
        match = SECTION_HEADING.fullmatch(line) if fence is None else None
        if match:
            flush()
            title, body, has_heading = match[2] or default_title, [], True
        else:
            body.append(line)
    flush()
    return sections


def clean_source(text: str) -> str:
    kept = list(lines(text))
    while kept and (not kept[0][0].strip() or kept[0][0].startswith("> 적용 범위:")):
        kept.pop(0)
    return "\n".join(line for line, fence in kept
                     if not (fence in ("plantuml", "mermaid") and DIAGRAM_STYLE.match(line)))


def _insert(connection, title, body, page, type_, module="", from_branch=None, until_branch=None, source=""):
    cursor = connection.execute(
        "INSERT INTO sections(title, body, page, type, module, from_branch, until_branch, source)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (title, body, page, type_, module, from_branch, until_branch, source))
    connection.executemany(
        "INSERT INTO identifiers(value, section_id) VALUES (?, ?)",
        [(value, cursor.lastrowid) for value in extract_identifiers(f"{title}\n{body}")])


def _delete(connection, where: str, parameters=()):
    connection.execute(
        f"DELETE FROM identifiers WHERE section_id IN (SELECT rowid FROM sections WHERE {where})", parameters)
    connection.execute(f"DELETE FROM sections WHERE {where}", parameters)


def _index_wiki(connection, kb_data: Path, valid_pages, meta):
    for slug in sorted(valid_pages):
        front, body = front_matter((kb_data / "wiki" / "concepts" / f"{slug}.md").read_text(encoding="utf-8"))
        info = meta.page_modules.get(slug) or {}
        from_branch, until_branch = meta.feature_range(info.get("features") or [])
        source = ", ".join(front.get("sources") or []) or f"wiki/concepts/{slug}.md"
        for title, text in split_sections(without_sources_section(body), str(front.get("title") or slug)):
            _insert(connection, title, text, slug, "wiki", ", ".join(info.get("modules") or []),
                    from_branch, until_branch, source)


def raw_path(relative: str, raw_files: dict) -> str:
    """sources/ 경로에 대응하는 raw-data/ 경로. 분할본(<stem>--<heading>.md)은 원본을 찾는다."""
    if relative in raw_files:
        return raw_files[relative]
    stem = relative.removesuffix(".md")
    while "--" in stem:
        stem = stem.rsplit("--", 1)[0]
        if f"{stem}.md" in raw_files:
            return raw_files[f"{stem}.md"]
    return relative


def source_documents(meta) -> dict:
    """NFC 정규화한 원문 경로 → 그 문서를 docs로 가진 feature 이름들."""
    documents = {}
    for name, feature in meta.features.items():
        for doc in (feature or {}).get("docs") or []:
            documents.setdefault(unicodedata.normalize("NFC", doc), []).append(name)
    return documents


def source_module(meta, features) -> str:
    """원문에 연결된 feature들의 modules를 순서를 지켜 중복 없이 ", "로 잇는다 (spec §3.3)."""
    modules = [m for name in features for m in (meta.features.get(name) or {}).get("modules") or []]
    return ", ".join(dict.fromkeys(modules))


def _index_sources(connection, kb_data: Path, meta):
    nfc = lambda s: unicodedata.normalize("NFC", s)
    raw_root = kb_data / "raw-data"
    raw_files = {nfc(r): r for r in (p.relative_to(raw_root).as_posix() for p in raw_root.rglob("*.md"))}
    documents = source_documents(meta)
    root = kb_data / "sources"
    for path in sorted(root.rglob("*.md")):
        relative = path.relative_to(root).as_posix()
        raw = raw_path(nfc(relative), raw_files)
        features = documents.get(nfc(raw), [])
        from_branch, until_branch = meta.feature_range(features)
        module = source_module(meta, features)
        text = clean_source(path.read_text(encoding="utf-8"))
        first = next((m for line, fence in lines(text) if fence is None
                      and (m := SECTION_HEADING.fullmatch(line)) and m[1] == "#"), None)
        for title, body in split_sections(text, first[2] if first else path.stem):
            _insert(connection, title, body, relative, "source", module, from_branch, until_branch, raw)


def rebuild_wiki_and_sources(connection, kb_data, valid_pages, meta):
    """wiki·source 색인 전체를 한 트랜잭션에서 교체한다. valid_pages는 wiki slug 목록(§4.3).

    쓰기 충돌은 호출자가 index.lock으로 막는다.
    """
    kb_data = Path(kb_data)
    with connection:
        _delete(connection, "type IN ('wiki', 'source')")
        _index_wiki(connection, kb_data, valid_pages, meta)
        _index_sources(connection, kb_data, meta)


def reindex_issues(connection, keys):
    """바뀐 이슈의 색인만 교체한다. issues 테이블에 없는 키는 색인에서 빠진다.

    이슈 하나가 절 하나다. JIRA 문법의 줄 앞 `# `는 번호 목록이라 제목으로 나누지 않는다.
    """
    keys = json.dumps(list(keys))
    selected = "(SELECT value FROM json_each(?))"
    with connection:
        _delete(connection, f"type = 'issue' AND page IN {selected}", (keys,))
        for issue in connection.execute(f"SELECT * FROM issues WHERE key IN {selected}", (keys,)).fetchall():
            comments = json.loads(issue["comments"] or "[]")
            body = "\n\n".join(p for p in [issue["description"], *map(str, comments)] if p)
            _insert(connection, issue["title"] or issue["key"], body, issue["key"], "issue",
                    source=f"jira:{issue['key']}")


def query_terms(query: str) -> list:
    """토큰별 변형 목록. 한글 토큰은 원형과 끝 조사를 뗀 형태(2글자 이상)를 함께 쓴다."""
    terms = []
    for token in dict.fromkeys(re.findall(r"\w+", query)):
        variants = [token]
        if HANGUL.search(token):
            stem = next((token[:-len(p)] for p in PARTICLES
                         if token.endswith(p) and len(token) - len(p) >= 2), None)
            if stem:
                variants.append(stem)
        terms.append(variants)
    return terms


def _escape_like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_sections(connection, query: str, type: str | None = None, module: str | None = None,
                    branch: str | None = None, limit: int = 5, meta=None) -> list:
    """① 식별자 정확 일치 → ② FTS5 trigram(3글자 이상, OR) → ③ 2글자 LIKE. branch는 표시만 한다."""
    where, filters = [], []
    if type:
        where.append("s.type = ?")
        filters.append(type)
    if module:
        where.append("(', ' || s.module || ', ') LIKE ? ESCAPE '\\'")
        filters.append(_escape_like(f", {module}, "))
    extra = "".join(f" AND {clause}" for clause in where)
    columns = "s.rowid AS id, s.title, s.body, s.page, s.type, s.module, s.from_branch, s.until_branch, s.source"
    results, seen = [], set()

    def add(rows, kind):
        for row in rows:
            if row["id"] in seen or len(results) >= limit:
                continue
            seen.add(row["id"])
            status = meta.check_branch_applicability(branch, row["from_branch"], row["until_branch"]) \
                if meta else "모름"
            results.append({
                "page": row["page"], "section": row["title"], "type": row["type"], "module": row["module"],
                "branch_status": status, "source": row["source"], "snippet": row["body"][:SNIPPET_CHARS],
                "truncated": len(row["body"]) > SNIPPET_CHARS,
                "match_kind": kind, "score": row["score"],
            })

    identifiers = extract_identifiers(query)
    if identifiers:
        marks = ",".join("?" * len(identifiers))
        add(connection.execute(
            f"SELECT {columns}, COUNT(DISTINCT i.value) AS score FROM identifiers i"
            f" JOIN sections s ON s.rowid = i.section_id WHERE i.value IN ({marks}){extra}"
            " GROUP BY s.rowid ORDER BY score DESC, s.rowid LIMIT ?",
            (*identifiers, *filters, limit)), "identifier")

    terms = query_terms(query)
    long_words = list(dict.fromkeys(v for variants in terms for v in variants if len(v) >= 3))
    if long_words:
        match = " OR ".join('"' + w.replace('"', '""') + '"' for w in long_words)
        add(connection.execute(
            f"SELECT {columns}, -bm25(sections, 5.0, 1.0) AS score FROM sections s"
            f" WHERE sections MATCH ?{extra} ORDER BY score DESC, s.rowid LIMIT ?",
            (match, *filters, limit + len(seen))), "fts")

    short = [words for variants in terms if (words := [v for v in variants if len(v) == 2])]
    if short and len(results) < limit:
        like = "s.{} LIKE ? ESCAPE '\\'"
        hits, title_hits, hit_values, title_values = [], [], [], []
        for words in short:
            title = [like.format("title") for _ in words]
            either = title + [like.format("body") for _ in words]
            patterns = [_escape_like(w) for w in words]
            hits.append(f"({' OR '.join(either)})")
            title_hits.append(f"({' OR '.join(title)})")
            hit_values += patterns + patterns
            title_values += patterns
        score = " + ".join(hits)
        add(connection.execute(
            f"SELECT {columns}, ({score}) AS score, ({' + '.join(title_hits)}) AS in_title FROM sections s"
            f" WHERE ({score}) > 0{extra} ORDER BY score DESC, in_title DESC, s.rowid LIMIT ?",
            (*hit_values, *title_values, *hit_values, *filters, limit + len(seen))), "like")
    return results
