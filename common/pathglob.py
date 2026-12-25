"""경로 glob 의미론 (spec raw-sync §2.2). `common/meta.py`와 `collector/raw_sync.py`가 함께 쓴다."""
import re
from functools import lru_cache


@lru_cache(maxsize=None)
def compile_glob(pattern: str):
    """`**`는 여러 폴더, `*`와 `?`는 한 폴더 안에서만 일치한다."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(wildcards.get(p, re.escape(p)) for p in parts))


def glob_match(pattern: str, path: str) -> bool:
    return compile_glob(pattern).fullmatch(path) is not None
