"""유효 페이지 판정, 경고, 감소율 안전장치 (spec §4.3)."""
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from common.markdown import front_matter, has_unclosed_fence, without_sources_section
from db.search_index import extract_identifiers, raw_path

EMPTY_LIST_ITEM = re.compile(r"\s*(?:[-*]|\d+\.)\s*")


@dataclass
class Result:
    valid: dict = field(default_factory=dict)      # slug -> 제목
    excluded: dict = field(default_factory=dict)   # slug -> 이유 목록
    truncated: dict = field(default_factory=dict)  # slug -> frontmatter sources
    warnings: list = field(default_factory=list)


def truncation_reasons(body: str) -> list:
    reasons = []
    if has_unclosed_fence(body):
        reasons.append("잘림: 코드 펜스 미닫힘")
    last = next((line.strip() for line in reversed(body.splitlines()) if line.strip()), "")
    if last.startswith("|") and not last.endswith("|"):
        reasons.append("잘림: 표 행이 끝나지 않음")
    if last.count("(") > last.count(")"):
        reasons.append("잘림: 괄호 미닫힘")
    if EMPTY_LIST_ITEM.fullmatch(last):
        reasons.append("잘림: 내용 없는 목록 기호")
    return reasons


def _ranges(source_names, kb_data: Path, meta) -> set:
    """연결된 원본 문서들의 features.yaml 범위 종류."""
    nfc = lambda s: unicodedata.normalize("NFC", s)
    raw_root = kb_data / "raw-data"
    raw_files = {name: name for name in (nfc(p.relative_to(raw_root).as_posix()) for p in raw_root.rglob("*.md"))}
    documents = {raw_path(nfc(name), raw_files) for name in source_names}
    return {(f.get("from"), f.get("until")) for f in (v or {} for v in meta.features.values())
            if documents & {nfc(d) for d in f.get("docs") or []}}


def _source_warnings(slug, sources, body, kb_data: Path, meta) -> list:
    warnings = []
    if len(_ranges(sources, kb_data, meta)) >= 2:
        warnings.append(f"적용 범위 혼합: {slug}")
    original, has_source = [], False
    for name in sources:
        path = kb_data / "sources" / name
        if path.is_file():
            has_source = True
            original += extract_identifiers(path.read_text(encoding="utf-8"))
    if has_source:  # 원문에 식별자가 없어도 wiki가 지어낸 식별자는 잡아야 한다
        written = extract_identifiers(body)
        missing = sorted(set(original) - set(written))
        added = sorted(set(written) - set(original))
        if missing:
            warnings.append(f"누락 식별자: {slug}: {', '.join(missing)}")
        if added:
            warnings.append(f"원문에 없는 식별자: {slug}: {', '.join(added)}")
    return warnings


def check_pages(kb_data, findings, max_lines: int, meta) -> Result:
    kb_data = Path(kb_data)
    by_slug = {}
    for finding in findings:
        path = Path(finding["path"])
        if path.parent.name == "concepts":
            by_slug.setdefault(path.stem, []).append(finding)
    result, titles = Result(), {}
    for path in sorted((kb_data / "wiki" / "concepts").glob("*.md")):
        slug = path.stem
        front, body = front_matter(path.read_text(encoding="utf-8"))
        sources = [str(s) for s in front.get("sources") or []]
        title = str(front.get("title") or slug)
        reasons = []
        if front.get("orphaned") is True:
            reasons.append("orphaned")
        for finding in by_slug.get(slug, []):
            message = finding["message"]
            if finding["severity"] == "warning" and "empty" in message.lower():
                reasons.append(f"빈 페이지: {message}")
            elif finding["severity"] == "error" and not message.startswith("Broken wikilink"):
                reasons.append(f"lint 오류: {message}")
            else:
                result.warnings.append(f"lint {finding['severity']}: {slug}: {message}")
        text = without_sources_section(body)
        length = len(text.strip().splitlines())
        if length > max_lines:
            reasons.append(f"{max_lines}줄 초과: {length}줄")
        cut = truncation_reasons(text)
        if cut and front.get("orphaned") is not True:
            result.truncated[slug] = sources
        reasons += cut
        if reasons:
            result.excluded[slug] = list(dict.fromkeys(reasons))
            continue
        result.valid[slug] = title
        result.warnings += _source_warnings(slug, sources, text, kb_data, meta)
        key = re.sub(r"[\W_]+", "", unicodedata.normalize("NFC", title).lower())
        titles.setdefault(key, []).append(slug)
    result.warnings += [f"제목 중복: {', '.join(slugs)}" for slugs in titles.values() if len(slugs) > 1]
    return result


def drop_exceeded(previous: int | None, current: int, max_percent: int) -> bool:
    """previous가 없으면(첫 실행) 통과한다."""
    return bool(previous) and (previous - current) * 100 > max_percent * previous
