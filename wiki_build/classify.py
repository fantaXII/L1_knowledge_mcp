"""신규 페이지의 모듈/feature 분류 (spec §4.4). page-modules.yaml 끝에 덧붙이기만 한다."""
import json
from pathlib import Path

import yaml

from common.llm import LLMError
from common.markdown import front_matter

UNCLASSIFIED = "_unclassified"
BODY_CHARS = 2000


def taxonomy_names(taxonomy) -> list:
    return [str(name) for group in (taxonomy or {}).values()
            for names in (group or {}).values() for name in names or []]


def _ask(llm, modules, features, title, body) -> dict:
    prompt = (
        "다음 wiki 페이지를 분류하라. 아래 목록에 있는 이름만 사용한다.\n"
        f"modules 목록: {', '.join(modules)}\nfeatures 목록: {', '.join(features)}\n"
        'JSON만 출력한다: {"modules": [...], "features": [...]}\n\n'
        f"제목: {title}\n본문 앞부분:\n{body[:BODY_CHARS]}")
    response = llm.chat([{"role": "user", "content": prompt}])
    content = response["choices"][0]["message"]["content"]
    answer = json.loads(content[content.index("{"):content.rindex("}") + 1])
    chosen = {k: [n for n in dict.fromkeys(answer.get(k) or []) if n in allowed]
              for k, allowed in (("modules", modules), ("features", features))}
    chosen["modules"] = chosen["modules"] or [UNCLASSIFIED]
    return chosen


def classify_new_pages(kb_data, valid: dict, meta, llm) -> list:
    """경고 목록을 돌려준다. LLM에 실패한 페이지는 기록하지 않아 다음 빌드에서 재시도된다."""
    kb_data = Path(kb_data)
    modules, features = taxonomy_names(meta.taxonomy), list(meta.features)
    added, warnings = {}, []
    for slug, title in valid.items():
        if slug in meta.page_modules:
            continue
        _, body = front_matter((kb_data / "wiki" / "concepts" / f"{slug}.md").read_text(encoding="utf-8"))
        try:
            added[slug] = _ask(llm, modules, features, title, body)
        except (LLMError, KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
            warnings.append(f"분류 실패(다음 빌드에서 재시도): {slug}: {error}")
    if added:
        _append(kb_data / "meta" / "page-modules.yaml", added)
    return warnings


def _append(path: Path, entries: dict):
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    new = old + "".join(yaml.safe_dump({slug: entry}, allow_unicode=True, default_flow_style=None, sort_keys=False,
                                        width=10**6)
                        for slug, entry in entries.items())
    try:
        loaded = yaml.safe_load(new)
    except yaml.YAMLError:
        loaded = None
    if not isinstance(loaded, dict) or not entries.keys() <= loaded.keys():
        raise ValueError(f"{path}: 끝에 덧붙일 수 없는 형식(최상위가 `slug:` 블록 형식 매핑이어야 함)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new, encoding="utf-8")
