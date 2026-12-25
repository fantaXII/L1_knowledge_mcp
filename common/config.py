"""config.yaml 로더 (spec §2.2). 모든 항목이 필수이고 알 수 없는 키는 거부한다."""
import datetime
import ipaddress
import math
import os
import posixpath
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


RESERVED_NAMES = ("confluence-data", "hld-srs-data", "manual-data", "llm-notes")  # scripts/init_kb_data.py DIRECTORIES
STATE_FILE = ".raw-sync.json"
RAW_SYNC_KEYS = {"name", "repo", "branch", "paths", "include", "exclude"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _raw_sync_str(value, where):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: 비어 있지 않은 문자열이어야 함")
    if _CONTROL.search(value):
        raise ConfigError(f"{where}: 제어 문자를 쓸 수 없음")
    return value


def _raw_sync_branch(value, where):
    _raw_sync_str(value, where)
    if value.startswith("-") or re.search(r"\s|\.\.|\\|[~^:?*\[]|@\{", value) or value.endswith(("/", ".lock")):
        raise ConfigError(f"{where}: 올바른 branch 이름이 아님: {value!r}")
    return value


def _raw_sync_path(value, where):
    _raw_sync_str(value, where)
    if value != value.strip():
        raise ConfigError(f"{where}: 앞뒤 공백을 쓸 수 없음: {value!r}")
    if "\\" in value or re.search(r"[*?\[]", value):
        raise ConfigError(f"{where}: 폴더 이름 그대로여야 함(\\ * ? [ 불가): {value!r}")
    if value.startswith("/") or ".." in value.split("/"):
        raise ConfigError(f"{where}: 절대 경로나 '..'를 쓸 수 없음: {value!r}")
    normal = posixpath.normpath(value)
    if normal == ".":
        raise ConfigError(f"{where}: repo 전체(.)는 지정할 수 없음")
    if normal.split("/")[0] == STATE_FILE:
        raise ConfigError(f"{where}: {STATE_FILE}은 상태 파일 이름이라 쓸 수 없음")
    return normal


def _raw_sync_patterns(value, where, *, allow_empty):
    if not isinstance(value, list):
        raise ConfigError(f"{where}: 목록이어야 함")
    if not value and not allow_empty:
        raise ConfigError(f"{where}: 비어 있으면 안 됨")
    for pattern in value:
        _raw_sync_str(pattern, where)
        if "\\" in pattern or "[" in pattern or "]" in pattern:
            raise ConfigError(f"{where}: \\ [ ] 는 지원하지 않음: {pattern!r}")
    return list(value)


def _raw_sync_entries(value) -> list:
    """config.yaml의 raw_sync 항목 검증 (raw-sync spec §2.2). 생략하면 빈 목록."""
    if not isinstance(value, list):
        raise ConfigError("raw_sync: 목록이어야 함")
    entries, names = [], set()
    for index, item in enumerate(value):
        where = f"raw_sync[{index}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{where}: 매핑이어야 함")
        unknown = [str(k) for k in item if k not in RAW_SYNC_KEYS]
        if unknown:
            raise ConfigError(f"{where}: 알 수 없는 키 {', '.join(unknown)}")
        missing = [k for k in ("name", "repo", "branch", "paths") if k not in item]
        if missing:
            raise ConfigError(f"{where}: 필수 항목 없음 {', '.join(missing)}")
        name = item["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name, re.ASCII):
            raise ConfigError(f"{where}.name: ^[a-z0-9][a-z0-9-]*$ 형식이어야 함: {name!r}")
        if name in RESERVED_NAMES:
            raise ConfigError(f"{where}.name: 예약된 이름: {name}")
        if name in names:
            raise ConfigError(f"{where}.name: 중복: {name}")
        names.add(name)
        repo = _raw_sync_str(item["repo"], f"{where}.repo")
        if repo.startswith("-"):
            raise ConfigError(f"{where}.repo: '-'로 시작할 수 없음")
        raw_paths = item["paths"]
        if not isinstance(raw_paths, list) or not raw_paths:
            raise ConfigError(f"{where}.paths: 1개 이상의 목록이어야 함")
        paths = [_raw_sync_path(p, f"{where}.paths") for p in raw_paths]
        for i, a in enumerate(paths):
            for b in paths[i + 1:]:
                if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                    raise ConfigError(f"{where}.paths: 중복되거나 서로 포함됨: {a}, {b}")
        entries.append(SimpleNamespace(
            name=name, repo=repo, branch=_raw_sync_branch(item["branch"], f"{where}.branch"), paths=paths,
            include=_raw_sync_patterns(item.get("include", ["*.md"]), f"{where}.include", allow_empty=False),
            exclude=_raw_sync_patterns(item.get("exclude", []), f"{where}.exclude", allow_empty=True)))
    return entries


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
    # raw_sync는 v02 "모든 항목 필수"의 예외다: 생략하면 [] (raw-sync spec §10.1 ⑤)
    raw_sync = data.get("raw_sync", []) if isinstance(data, dict) else []
    _check_keys({k: v for k, v in data.items() if k != "raw_sync"} if isinstance(data, dict) else data,
                SCHEMA, "config")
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
    return SimpleNamespace(config_dir=path.parent, raw_sync=_raw_sync_entries(raw_sync), **sections)
