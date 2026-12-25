"""llm-notes 내보내기와 raw-data → sources 정리 (spec §4.1)."""
import hashlib
import ipaddress
import re
import sqlite3
import unicodedata
from pathlib import Path

from common.markdown import FENCE, HEADING, lines
from wiki_build import diagrams

NOTES = "llm-notes"
LINE_NUMBER = re.compile(r"(?<![A-Za-z0-9_./:-])([A-Za-z0-9_./-]+\.(?:c|h|cpp|hpp|cc|py)):[0-9]+(?![0-9/])")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", re.ASCII)
RULE_LINE = re.compile(r"\s*([-*_=])(\s*\1){2,}\s*")
NAME_BYTES = 100  # 파일 이름 한 조각의 최대 UTF-8 바이트


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _file_part(text: str) -> str:
    part = re.sub(r"[^\w-]+", "-", text).strip("-")
    return part.encode()[:NAME_BYTES].decode(errors="ignore") or "section"


# ---- llm-notes ----

def note_name(request_id: str) -> str:
    digest = hashlib.sha256(request_id.encode()).hexdigest()[:8]
    return f"note-{_file_part(nfc(request_id))}-{digest}.md"


def read_log_analyses(cases_db) -> list:
    """사용 중인 DB를 읽기 전용 연결로 직접 읽는다. 파일 복사는 쓰기·checkpoint와 겹치면 깨진다."""
    cases_db = Path(cases_db)
    if not cases_db.is_file():
        return []
    connection = sqlite3.connect(f"{cases_db.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in connection.execute("SELECT * FROM log_analyses ORDER BY id")]
    finally:
        connection.close()


def llm_note_changes(rows):
    """(쓸 파일 {이름: 내용}, 지울 이름). DB에 없는 파일은 건드리지 않는다."""
    writes, deletes = {}, []
    for row in rows:
        name = note_name(row["request_id"])
        if row["correction_type"] == "general" and row["correction"]:
            parts = [f"# 정정 지식: {' '.join((row['symptom'] or row['request_id']).split())}", row["correction"]]
            if row["log_text"]:
                # 로그 안의 백틱 연속보다 긴 펜스를 써야 코드 블록이 깨지지 않는다.
                fence = "`" * max(3, max(map(len, re.findall("`+", row["log_text"])), default=0) + 1)
                parts.append(f"## 관련 로그\n\n{fence}\n{row['log_text']}\n{fence}")
            writes[name] = "\n\n".join(parts) + "\n"
        else:
            deletes.append(name)
    return writes, deletes


# ---- 정리 규칙 ----

def _log(removal_log, source, rule, samples):
    if samples:
        removal_log.append({"source": source, "rule": rule, "count": len(samples), "sample": samples[0]})


def _strip_line_numbers(source, text, removal_log):
    _log(removal_log, source, "line-number", [m[0] for m in LINE_NUMBER.finditer(text)])
    return LINE_NUMBER.sub(r"\1", text)


def _edge_lines(text: str) -> dict:
    """선두/후미 3줄 중 반복 header/footer 후보 {줄 번호: 줄}."""
    body = list(lines(text))
    used = [i for i, (line, _) in enumerate(body) if line.strip()]
    if not used:
        return {}
    first, last = used[0], used[-1]
    window = {*range(first, min(first + 3, last + 1)), *range(max(last - 2, first), last + 1)}
    result = {}
    for i in window:
        line, fence = body[i]
        stripped = line.strip()
        if stripped and fence is None and not HEADING.fullmatch(stripped) and not stripped.startswith("|") \
                and not FENCE.match(stripped) and not RULE_LINE.fullmatch(stripped):
            result[i] = stripped
    return result


def _strip_repeated(documents: dict, removal_log) -> dict:
    if len(documents) < 5:
        return documents
    edges = {name: _edge_lines(text) for name, text in documents.items()}
    counts = {}
    for found in edges.values():
        for line in set(found.values()):
            counts[line] = counts.get(line, 0) + 1
    repeated = {line for line, n in counts.items() if n >= 3 and n >= 0.3 * len(documents)}
    result = {}
    for name, text in documents.items():
        drop = {i for i, line in edges[name].items() if line in repeated}
        _log(removal_log, name, "header-footer", [edges[name][i] for i in sorted(drop)])
        result[name] = "\n".join(line for i, line in enumerate(text.splitlines()) if i not in drop)
    return result


def _mask_ips(source, text, networks, removal_log):
    masked = []

    def replace(match):
        try:
            address = ipaddress.ip_address(match[0])
        except ValueError:
            return match[0]
        if not any(address in network for network in networks):
            return match[0]
        masked.append("<IP>")  # 보고서에는 원래 주소를 남기지 않는다
        return "<IP>"

    text = IPV4.sub(replace, text)
    _log(removal_log, source, "internal-ip", masked)
    return text


def _drop_headings(source, text, headings, removal_log):
    squash = lambda s: "".join(s.split())
    unwanted = {squash(h) for h in headings}
    kept, dropped, level = [], [], None
    for line, fence in lines(text):
        match = HEADING.fullmatch(line) if fence is None else None
        if match and level is not None and len(match[1]) <= level:
            level = None
        if match and level is None and squash(match[2]) in unwanted:
            level = len(match[1])
            dropped.append(line)
        if level is None:
            kept.append(line)
    _log(removal_log, source, "drop-heading", dropped)
    return "\n".join(kept)


def _convert_diagrams(source, text, unconverted):
    output, code, marker, language = [], [], None, None
    for line in text.splitlines():
        match = FENCE.match(line)
        output.append(line)
        if marker is None:
            if match:
                marker, language, code = match[1], match[2], []
        elif match and match[1].startswith(marker) and not match[2]:
            if language in ("plantuml", "mermaid"):
                converted = diagrams.convert("\n".join(code), language)
                if converted is None:
                    unconverted.append(f"{source}: {language}")
                else:
                    output += ["", "<!-- diagram-text -->", *converted]
            marker = None
        else:
            code.append(line)
    return "\n".join(output)


def _split(text: str):
    """`##` 헤딩 기준 [(헤딩, 내용)]. 서두는 첫 조각에 붙는다. `##`가 없으면 빈 목록."""
    preamble, parts = [], []
    for line, fence in lines(text):
        match = HEADING.fullmatch(line) if fence is None else None
        if match and len(match[1]) == 2:
            parts.append((match[2], [line]))
        else:
            (parts[-1][1] if parts else preamble).append(line)
    if parts:
        parts[0][1][:0] = preamble
    return [(title, "\n".join(body)) for title, body in parts]


def _range_header(raw_name, meta):
    names = [n for n, f in meta.features.items() if raw_name in {nfc(d) for d in (f or {}).get("docs") or []}]
    if not names:
        return ""
    start, end = meta.feature_range(names)
    scope = f"{start or ''} ~ {end or ''}".strip() if start or end else "모름"
    return f"> 적용 범위: {scope} / 관련 feature: {', '.join(names)}\n\n"


def read_raw(raw_root) -> dict:
    """{상대 경로(NFC): 본문(NFC)}."""
    raw_root = Path(raw_root)
    documents = {}
    for path in sorted(raw_root.rglob("*.md")):
        if not path.is_file():
            continue
        relative = path.relative_to(raw_root).as_posix()
        try:
            documents[nfc(relative)] = nfc(path.read_text(encoding="utf-8-sig"))
        except UnicodeDecodeError as error:
            raise ValueError(f"UTF-8이 아닌 원본: raw-data/{relative}: {error}") from error
    return documents


def clean_documents(documents: dict, config, meta):
    """(sources {상대 경로: 내용}, removal_log, unconverted_diagrams, warnings)."""
    removal_log, unconverted, warnings = [], [], []
    documents = {name: _strip_line_numbers(name, text, removal_log) for name, text in documents.items()}
    documents = _strip_repeated(documents, removal_log)
    networks = [ipaddress.ip_network(n, strict=False) for n in config.clean.internal_ip_ranges]
    outputs, taken = {}, set(documents)
    for name, text in documents.items():
        text = _mask_ips(name, text, networks, removal_log)
        text = _drop_headings(name, text, config.clean.drop_headings, removal_log)
        text = _convert_diagrams(name, text, unconverted).strip("\n") + "\n"
        header = _range_header(name, meta)
        parts = _split(text) if len(text) > config.wiki.split_max_chars else []
        if not parts:
            if len(text) > config.wiki.split_max_chars:
                warnings.append(f"`##` 헤딩이 없어 나누지 않음: {name}")
            outputs[name] = header + text
            continue
        stem = name.removesuffix(".md")
        for title, body in parts:
            base = f"{stem}--{_file_part(title)}"
            target, number = f"{base}.md", 1
            while target in taken:
                number += 1
                target = f"{base}-{number}.md"
            taken.add(target)
            outputs[target] = header + body.strip("\n") + "\n"
    return outputs, removal_log, unconverted, warnings


def sync_sources(sources_root, outputs: dict):
    """sources/를 outputs와 같게 만든다. 원본이 없어진 파일(분할본 포함)은 지운다."""
    root = Path(sources_root)
    root.mkdir(parents=True, exist_ok=True)
    for path in root.rglob("*.md"):
        if path.relative_to(root).as_posix() not in outputs or path.is_symlink():
            path.unlink()
    for name, text in outputs.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8", newline="\n")
