"""kb-data/meta/*.yaml 로더와 branch/module 판정 (spec §2.4)."""
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml

APPLIES, OTHER_BRANCH, UNKNOWN = "적용", "다른 branch", "모름"


def _load(path: Path, default):
    if not path.is_file():
        return default
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return default if data is None else data


def normalize_path(path: str) -> str:
    path = unicodedata.normalize("NFC", path.replace("\\", "/"))
    while path.startswith(("./", "/")):
        path = path[2:] if path.startswith("./") else path[1:]
    return path


@lru_cache(maxsize=None)
def _glob(pattern: str):
    """`**`는 여러 폴더, `*`와 `?`는 한 폴더 안에서만 일치한다."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(wildcards.get(p, re.escape(p)) for p in parts))


class Meta:
    def __init__(self, taxonomy=None, module_map=None, features=None, page_modules=None, feature_checks=None):
        features = features or {}
        branches = features.get("branches") or {}
        self.taxonomy = taxonomy or {}
        self.module_map = module_map or {}
        self.branch_order = branches.get("order") or []
        self.customer_branches = branches.get("customer") or {}
        self.features = features.get("features") or {}
        self.page_modules = page_modules or {}
        self.feature_checks = feature_checks or {}

    @classmethod
    def load(cls, meta_dir):
        meta_dir = Path(meta_dir)
        return cls(
            taxonomy=_load(meta_dir / "taxonomy.yaml", {}),
            module_map=_load(meta_dir / "module-map.yaml", {}),
            features=_load(meta_dir / "features.yaml", {}),
            page_modules=_load(meta_dir / "page-modules.yaml", {}),
            feature_checks={p.stem: _load(p, []) for p in sorted((meta_dir / "feature-checks").glob("*.yaml"))},
        )

    def resolve_dev_branch(self, branch: str | None) -> str | None:
        if branch in self.branch_order:
            return branch
        return self.customer_branches.get(branch)

    def check_branch_applicability(self, target_branch, from_branch, until_branch) -> str:
        target = self.resolve_dev_branch(target_branch)
        order = self.branch_order
        if target not in order or not (from_branch or until_branch):
            return UNKNOWN
        if any(b and b not in order for b in (from_branch, until_branch)):
            return UNKNOWN
        index = order.index(target)
        if from_branch and index < order.index(from_branch):
            return OTHER_BRANCH
        if until_branch and index > order.index(until_branch):
            return OTHER_BRANCH
        return APPLIES

    def match_path_to_module(self, path: str, branch: str | None = None) -> str | None:
        """가장 구체적인(와일드카드를 뺀 글자가 가장 많은) 패턴의 모듈."""
        path = normalize_path(path)
        best, best_length = None, -1
        for module, spec in self.module_map.items():
            for rule in (spec or {}).get("paths") or []:
                rule = {"path": rule} if isinstance(rule, str) else rule
                # "모름"(범위 없는 규칙 포함)은 후보로 둔다. 다른 branch가 확실할 때만 뺀다.
                if branch is not None and self.check_branch_applicability(
                        branch, rule.get("from"), rule.get("until")) == OTHER_BRANCH:
                    continue
                pattern = normalize_path(rule["path"])
                length = len(re.sub(r"[*?]", "", pattern))
                if length > best_length and _glob(pattern).fullmatch(path):
                    best, best_length = module, length
        return best

    def feature_range(self, names) -> tuple:
        """연결된 feature들의 (from, until)이 모두 같을 때만 그 범위, 아니면 (None, None)."""
        ranges = {((self.features.get(n) or {}).get("from"), (self.features.get(n) or {}).get("until"))
                  for n in names}
        return ranges.pop() if len(ranges) == 1 else (None, None)
