"""kb-data 초기 골격 생성 (spec §1). 이미 있는 파일은 덮어쓰지 않는다.

CLI: python -m scripts.init_kb_data [--config ...]
"""
import argparse
import logging
import sys
from pathlib import Path

from common.config import ConfigError, load_config
from common.env import setup_logging

log = logging.getLogger("scripts.init_kb_data")

DIRECTORIES = (
    "raw-data/confluence-data", "raw-data/hld-srs-data", "raw-data/manual-data", "raw-data/llm-notes",
    "meta/feature-checks", "sources", "wiki/concepts", "wiki-index", ".llmwiki",
)

FILES = {
    "meta/taxonomy.yaml": """\
# index의 뼈대
CP:
  overall: [sw-architecture, abbreviation]
  layers: [HIU, NAS, RRC, L2, L1/TX, L1/RX, L1/front, L1/controller, L1/dual-SIM, Phy, RF]
  cross-cutting: [소모전류, deadlock, crash]
""",
    "meta/module-map.yaml": """\
# 모듈의 폴더 범위. 예:
# L1/TX:
#   paths:
#     - {path: "l1/tx/**", until: Y}
#     - {path: "phy_ctrl/tx/**", from: Z}
{}
""",
    "meta/features.yaml": """\
# branch 순서와 feature. 예:
# features:
#   feature-A: {from: X, until: Y, modules: [L1/TX], docs: [hld-srs-data/feat-a-hld.md]}
branches:
  order: []
  customer: {}
features: {}
""",
    "meta/page-modules.yaml": "# <page-slug>: {modules: [...], features: [...]}\n",
    "wiki-rules.md": """\
# wiki 작성 지침

- 주제 하나에 페이지 하나. 본문은 최대 400줄이며 머리말(YAML)과 `## Sources`는 빼고 센다.
- 절마다 제목을 붙이고, 한 절만 읽어도 뜻이 통하게 쓴다.
- 한국어로 쓰고 용어를 통일한다. 식별자(NV, 함수명, 에러 코드)는 원문 그대로 쓴다.
- 적용 범위가 다른 내용은 한 페이지에 섞지 않는다.
""",
    ".gitattributes": "* -text\n",
    ".gitignore": ".llmwiki/lock\n.llmwiki/last-lint.json\nlog.md\n",
    ".llmwiki/config.json": '{"version": 1, "sources": {"recursive": true, "exclude": []}}\n',
    "AGENTS.md": """\
# kb-data 작업 규칙 (LLM 에이전트용)

- `sources/`, `wiki/`, `wiki-index/`, `.llmwiki/state.json`은 자동 생성이다. 직접 고치지 않는다.
- `raw-data/llm-notes/`는 서버가 쓴다. 직접 고치지 않는다.
- `raw-data/<name>/`(안에 `.raw-sync.json`이 있는 폴더)은 raw-sync가 원본 repo에서 가져온다. 직접 고치지 않는다.
- `llmwiki`를 직접 실행하지 않는다. kb-server의 wiki 빌드로만 실행한다.
""",
}


def init_kb_data(root) -> list:
    """새로 만든 파일의 상대 경로 목록을 돌려준다."""
    root = Path(root)
    for directory in DIRECTORIES:
        (root / directory).mkdir(parents=True, exist_ok=True)
    created = []
    for relative, content in FILES.items():
        try:
            with open(root / relative, "x", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
        except FileExistsError:
            continue
        created.append(relative)
    return created


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.init_kb_data", description="kb-data 골격 생성")
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        root = load_config(args.config).paths.kb_data
        created = init_kb_data(root)
    except (ConfigError, OSError) as error:
        log.error("초기화 실패: %s", error)
        return 1
    log.info("%s: 새 파일 %d개 %s", root, len(created), ", ".join(created))
    return 0


if __name__ == "__main__":
    sys.exit(main())
