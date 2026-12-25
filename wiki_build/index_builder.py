"""3단계 계층 index, feature 매트릭스, 미커버 장 (spec §4.5)."""
import re
import unicodedata
from pathlib import Path

from common.markdown import HEADING, lines
from common.meta import APPLIES, OTHER_BRANCH, UNKNOWN
from wiki_build.classify import UNCLASSIFIED, taxonomy_names

MARKS = {APPLIES: "O", OTHER_BRANCH: "-", UNKNOWN: "?"}
MAX_ENTRIES = 50


def _safe(name: str) -> str:
    """폴더/파일 이름 한 조각."""
    name = re.sub(r"[/\\\0]+", "-", str(name)).strip()
    return name if name.strip(".") else "_"


def _squash(text: str) -> str:
    return "".join(unicodedata.normalize("NFC", text).split())


def uncovered_chapters(kb_data: Path, meta, warnings: list) -> dict:
    """확인 항목 파일이 있는 feature마다, 확인 항목이 0개인 원문 `##` 장."""
    result = {}
    for name, checks in meta.feature_checks.items():
        covered = {_squash(str(c.get("source", ""))) for c in checks or []}
        missing = []
        for doc in (meta.features.get(name) or {}).get("docs") or []:
            path = kb_data / "raw-data" / doc
            if not path.is_file():
                warnings.append(f"feature 문서 없음: {name}: {doc}")
                continue
            for line, fence in lines(path.read_text(encoding="utf-8-sig")):
                match = HEADING.fullmatch(line) if fence is None else None
                if match and len(match[1]) == 2 and _squash(f"{doc}#{match[2]}") not in covered:
                    missing.append(f"{doc}#{match[2]}")
        result[name] = missing
    return result


def build_index(kb_data, valid: dict, meta):
    """({wiki-index/ 상대 경로: 내용}, uncovered_chapters, warnings). 유효 페이지만 넣는다."""
    kb_data = Path(kb_data)
    files, warnings = {}, []
    uncovered = uncovered_chapters(kb_data, meta, warnings)
    by_module, by_feature = {}, {}
    names = taxonomy_names(meta.taxonomy)
    known = {*names, *(name.partition("/")[0] for name in names)}
    for slug in sorted(valid):
        info = meta.page_modules.get(slug) or {}
        # taxonomy에 없는 모듈만 가진 페이지도 index에서 빠지지 않게 한다.
        for module in [m for m in info.get("modules") or [] if m in known] or [UNCLASSIFIED]:
            by_module.setdefault(module, []).append(slug)
        for feature in info.get("features") or []:
            by_feature.setdefault(feature, []).append(slug)

    def page_links(slugs, path):
        up = "../" * (path.count("/") + 1)
        return [f"- [{valid[s]}]({up}wiki/concepts/{s}.md) `{s}`" for s in slugs]

    def add(path, title, body):
        entries = sum(line.startswith("- ") for line in body)
        if entries > MAX_ENTRIES:
            warnings.append(f"index 항목 {MAX_ENTRIES}개 초과: {path}: {entries}개")
        files[path] = "\n".join([f"# {title}", "", *body]).rstrip() + "\n"

    def add_group(group, spec):
        """group(CP, AP...)의 overall/layers/cross-cutting 트리를 만들고 <group>/index.md의 본문을 돌려준다."""
        top = _safe(group)
        body = ["## overall", "- [overall](overall/index.md)", "", "## layers"]
        overall = []
        path = f"{top}/overall/index.md"
        for name in spec.get("overall") or []:
            overall += [f"## {name}", *page_links(by_module.get(name, []), path), ""]
        add(path, "overall", overall)

        layers = {}
        for name in spec.get("layers") or []:
            layer, _, sub = str(name).partition("/")
            layers.setdefault(layer, {})
            if sub:
                layers[layer][sub] = name
        for layer, subs in layers.items():
            folder = f"layers/{_safe(layer)}"
            body.append(f"- [{layer}]({folder}/index.md)")
            body += [f"  - [{sub}]({folder}/{_safe(sub)}/index.md)" for sub in subs]
            path = f"{top}/{folder}/index.md"
            add(path, layer, [*(f"- [{sub}]({_safe(sub)}/index.md)" for sub in subs),
                              *page_links(by_module.get(layer, []), path)])
            for sub, module in subs.items():
                path = f"{top}/{folder}/{_safe(sub)}/index.md"
                add(path, module, page_links(by_module.get(module, []), path))

        body += ["", "## cross-cutting"]
        for name in spec.get("cross-cutting") or []:
            path = f"{top}/cross-cutting/{_safe(name)}/index.md"
            body.append(f"- [{name}](cross-cutting/{_safe(name)}/index.md)")
            add(path, name, page_links(by_module.get(name, []), path))
        return body

    taxonomy = meta.taxonomy or {}
    body = add_group("CP", taxonomy.get("CP") or {})
    # CP 밖의 최상위 그룹(AP)도 같은 구조로 만들고 CP/index.md에서 잇는다.
    others = [str(group) for group in taxonomy if group != "CP"]
    for group in others:
        body_of_group = add_group(group, taxonomy[group] or {})
        add(f"{_safe(group)}/index.md", group, body_of_group)
    if others:
        body += ["", "## 그 밖의 분류", *(f"- [{group}](../{_safe(group)}/index.md)" for group in others)]
    body += ["", "## features", "- [features](features/index.md)"]
    if by_module.get(UNCLASSIFIED):
        body += ["", f"## {UNCLASSIFIED}", *page_links(by_module[UNCLASSIFIED], "CP/index.md")]
    add("CP/index.md", "CP", body)

    _features(meta, by_feature, uncovered, page_links, add)
    return files, uncovered, warnings


def _features(meta, by_feature, uncovered, page_links, add):
    order = meta.branch_order
    applies = {name: {b: meta.check_branch_applicability(b, (f or {}).get("from"), (f or {}).get("until"))
                      for b in order} for name, f in meta.features.items()}
    table = ["| feature | " + " | ".join(order) + " |", "|---" * (len(order) + 1) + "|"]
    table += [f"| [{name}]({_safe(name)}.md) | " + " | ".join(MARKS[row[b]] for b in order) + " |"
              for name, row in applies.items()]
    for before, after in zip(order, order[1:]):
        added = [n for n, r in applies.items() if r[after] == APPLIES and r[before] != APPLIES]
        removed = [n for n, r in applies.items() if r[before] == APPLIES and r[after] != APPLIES]
        table += ["", f"## {before} → {after}", f"- 추가: {', '.join(added) or '없음'}",
                  f"- 제외: {', '.join(removed) or '없음'}"]
    add("CP/features/index.md", "features", table)

    for name, feature in meta.features.items():
        feature = feature or {}
        path = f"CP/features/{_safe(name)}.md"
        body = [f"- {key}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
                for key in ("from", "until", "replaces", "modules", "jira", "functions", "nv", "docs")
                if (v := feature.get(key))]
        body += ["", "## wiki", *page_links(by_feature.get(name, []), path)]
        if name in meta.feature_checks:
            body += ["", "## 확인 항목", f"- [feature-checks/{name}.yaml](../../../meta/feature-checks/{name}.yaml)"]
            body += [f"- {c.get('id')}: {c.get('requirement')}" for c in meta.feature_checks[name] or []]
        if uncovered.get(name):
            body += ["", "## 경고: 확인 항목이 없는 원문 장", *(f"- {c}" for c in uncovered[name])]
        add(path, name, body)
