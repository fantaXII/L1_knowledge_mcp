"""config.yaml 로더 (spec §2.2). 모든 항목이 필수이고 알 수 없는 키는 거부한다."""
import datetime
import ipaddress
import math
import os
import re
from pathlib import Path
from types import SimpleNamespace

import yaml


class ConfigError(Exception):
    pass


def _str(v):
    if not isinstance(v, str) or not v.strip():
        raise ValueError("비어 있지 않은 문자열이어야 함")
    return v


def _int(low=None, high=None):
    def check(v):
        if type(v) is not int:  # bool 제외
            raise ValueError("정수여야 함")
        if (low is not None and v < low) or (high is not None and v > high):
            raise ValueError(f"범위를 벗어남 (최소 {low}, 최대 {high})")
        return v
    return check


def _positive_number(v):
    if type(v) not in (int, float) or not (math.isfinite(v) and v > 0):
        raise ValueError("0보다 큰 수여야 함")
    return v


def _bool(v):
    if type(v) is not bool:
        raise ValueError("true 또는 false여야 함")
    return v


def _choice(*allowed):
    def check(v):
        if v not in allowed:
            raise ValueError(f"{' | '.join(allowed)} 중 하나여야 함")
        return v
    return check


def _str_list(v):
    if not isinstance(v, list):
        raise ValueError("목록이어야 함")
    return [_str(item) for item in v]


def _nonempty_str_list(v):
    if not _str_list(v):
        raise ValueError("비어 있으면 안 됨")
    return v


def _str_map(v):
    if not isinstance(v, dict):
        raise ValueError("이름: 값 형태여야 함")
    return {_str(k): _str(value) for k, value in v.items()}


def _date(v):
    if type(v) is datetime.date:  # 따옴표 없는 YAML 날짜
        return v.isoformat()
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v, re.ASCII):
        raise ValueError("YYYY-MM-DD 형식이어야 함")
    datetime.date.fromisoformat(v)
    return v


def _networks(v):
    for item in _str_list(v):
        ipaddress.ip_network(item, strict=False)
    return v


def _optional_str(v):
    if v is not None and not isinstance(v, str):
        raise ValueError("문자열 또는 비워 두어야 함")
    return v


def _any_list(v):
    if v is None:
        return []
    return _str_list(v)


SCHEMA = {
    "paths": {"kb_data": _str, "data": _str, "mirrors": _str},
    "polling": {"overlap_minutes": _int(0)},
    "jira": {
        "base_url": _str, "api_type": _choice("server", "cloud"), "filter_id": _int(),
        "since": _date, "project_keys": _nonempty_str_list, "resolved_status": _str_list,
        "exclude_resolution": _str_list, "duplicate_resolution": _str_list,
    },
    "git": {"repos": _str_map, "github_api_base": _str},
    # port/paths는 enabled일 때만 비어 있으면 안 된다(아래에서 검사).
    "perforce": {"enabled": _bool, "port": _optional_str, "paths": _any_list},
    "llm": {
        "base_url": _str, "model": _str, "max_output_tokens": _int(1024),
        "timeout_seconds": _positive_number,
        "token_param": _choice("max_tokens", "max_completion_tokens"),
    },
    "wiki": {"max_lines": _int(1), "max_page_drop_percent": _int(0, 100), "split_max_chars": _int(1000)},
    "clean": {"internal_ip_ranges": _networks, "drop_headings": _str_list},
    "cases": {"delete_uncorrected_after_days": _int(1), "max_llm_per_run": _int(1)},
    "mcp": {
        "host": _str, "port": _int(1, 65535), "max_concurrency": _int(1), "max_results": _int(1),
        "allowed_hosts": _str_list, "allowed_origins": _str_list, "auth_enabled": _bool,
    },
    "backup": {"target_dir": _str, "keep_days": _int(1)},
}


def _check_keys(data, expected, where):
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: 매핑이어야 함")
    unknown = [str(k) for k in data if k not in expected]
    if unknown:
        raise ConfigError(f"{where}: 알 수 없는 키 {', '.join(unknown)}")
    missing = [k for k in expected if k not in data]
    if missing:
        raise ConfigError(f"{where}: 필수 항목 없음 {', '.join(missing)}")


def config_path(cli_path=None) -> Path:
    """우선순위: --config → 환경 변수 KB_CONFIG → ./config.yaml"""
    return Path(cli_path or os.environ.get("KB_CONFIG") or "config.yaml").resolve()


def load_config(cli_path=None) -> SimpleNamespace:
    """검증한 설정을 cfg.<섹션>.<키>로 돌려준다. cfg.config_dir은 config.yaml의 폴더."""
    path = config_path(cli_path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError) as error:
        raise ConfigError(f"설정 파일을 읽을 수 없음: {path}: {error}") from error
    _check_keys(data, SCHEMA, "config")
    sections = {}
    for name, fields in SCHEMA.items():
        _check_keys(data[name], fields, name)
        values = {}
        for key, check in fields.items():
            try:
                values[key] = check(data[name][key])
            except ValueError as error:
                raise ConfigError(f"{name}.{key}: {error}") from error
        sections[name] = SimpleNamespace(**values)
    perforce = sections["perforce"]
    if perforce.enabled and not (perforce.port and perforce.port.strip() and perforce.paths):
        raise ConfigError("perforce.enabled가 true면 port와 paths가 필요함")
    for key in SCHEMA["paths"]:
        value = Path(getattr(sections["paths"], key))
        setattr(sections["paths"], key, (path.parent / value).resolve())
    return SimpleNamespace(config_dir=path.parent, **sections)
