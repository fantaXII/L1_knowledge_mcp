"""spec v02 §2.2 경계값 '허용' 시험. 거부 시험(test_common_config.py)의 바로 안쪽 값은 통과해야 한다.

기대값은 spec §2.2 문장에서 가져왔다(구현 코드를 베끼지 않는다).
"""
import pytest

from common.config import load_config
from conftest import example_config

ACCEPTED = [
    ("polling.overlap_minutes", 0),                       # 0 이상 정수
    ("llm.max_output_tokens", 1024),                      # >= 1024
    ("llm.timeout_seconds", 0.1),                         # > 0
    ("llm.token_param", "max_completion_tokens"),         # 허용 값 2개 중 다른 쪽
    ("wiki.max_lines", 1),                                # >= 1
    ("wiki.max_page_drop_percent", 0),                    # 0 이상 100 이하 (하한)
    ("wiki.max_page_drop_percent", 100),                  # 0 이상 100 이하 (상한)
    ("wiki.split_max_chars", 1000),                       # >= 1000
    ("clean.internal_ip_ranges", ["10.0.0.0/8"]),         # CIDR 파싱
    ("cases.delete_uncorrected_after_days", 1),           # >= 1
    ("cases.max_llm_per_run", 1),                         # >= 1
    ("mcp.max_concurrency", 1),                           # >= 1
    ("mcp.max_results", 1),                               # >= 1
    ("mcp.port", 1),                                      # 1 이상 65535 이하 (하한)
    ("mcp.port", 65535),                                  # 1 이상 65535 이하 (상한)
    ("backup.keep_days", 1),                              # >= 1
    ("jira.api_type", "cloud"),                           # {server, cloud}
    ("jira.since", "2025-01-01"),                         # YYYY-MM-DD
]


@pytest.mark.parametrize("dotted,value", ACCEPTED, ids=[f"{k}={v}" for k, v in ACCEPTED])
def test_boundary_value_is_accepted(config_file, dotted, value):
    data = example_config()
    *parents, key = dotted.split(".")
    node = data
    for parent in parents:
        node = node[parent]
    node[key] = value
    load_config(config_file(data))  # 예외가 나면 시험 실패


def test_perforce_disabled_allows_empty_port_and_paths(config_file):
    data = example_config()
    data["perforce"]["enabled"] = False
    data["perforce"]["port"] = ""
    data["perforce"]["paths"] = []
    load_config(config_file(data))


def test_raw_sync_boundary_values_are_accepted(config_file):
    data = example_config()
    data["raw_sync"] = [
        {"name": "a", "repo": "git@host:org/repo.git", "branch": "release/1.0", "paths": ["d"], "include": ["*"], "exclude": []},
        {"name": "0-9", "repo": "/srv/git/x.git", "branch": "main", "paths": ["a/b", "a-c", ".hidden/x"]},
    ]
    entries = load_config(config_file(data)).raw_sync
    assert [e.name for e in entries] == ["a", "0-9"] and entries[1].include == ["*.md"]
