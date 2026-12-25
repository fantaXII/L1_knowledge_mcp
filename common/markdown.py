"""색인과 wiki 빌드가 함께 쓰는 Markdown 처리: 코드 펜스, frontmatter, `## Sources`."""
import re

import yaml

HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*")
FENCE = re.compile(r"\s*(`{3,}|~{3,})\s*([\w-]*)")


def lines(markdown: str):
    """(줄, 펜스 언어 또는 None). 펜스를 여닫는 줄도 펜스 안으로 본다."""
    marker, language = None, None
    for line in markdown.splitlines():
        match = FENCE.match(line)
        if marker is None and match:
            marker, language = match[1], match[2]
            yield line, language
        elif marker is not None:
            yield line, language
            if match and match[1].startswith(marker) and not match[2]:
                marker = None
        else:
            yield line, None


def has_unclosed_fence(markdown: str) -> bool:
    marker = None
    for line in markdown.splitlines():
        match = FENCE.match(line)
        if marker is None and match:
            marker = match[1]
        elif marker is not None and match and match[1].startswith(marker) and not match[2]:
            marker = None
    return marker is not None


def front_matter(text: str):
    """(frontmatter dict, 본문)."""
    match = re.match(r"---\n(.*?)\n---[ \t]*(?:\n|$)", text, re.S)
    if not match:
        return {}, text
    try:
        data = yaml.safe_load(match[1])
    except (yaml.YAMLError, ValueError):
        data = None
    return (data if isinstance(data, dict) else {}), text[match.end():]


def without_sources_section(body: str) -> str:
    kept = []
    for line, fence in lines(body):
        if fence is None and re.fullmatch(r"##\s+Sources\s*", line):
            break
        kept.append(line)
    return "\n".join(kept)
