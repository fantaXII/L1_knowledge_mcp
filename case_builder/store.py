"""cases.db 저장 규칙 (spec §6.1의 first_guess, §6.2, §6.3).

`save_log_analysis`(MCP가 부름)와 `reconcile_all`이 같은 함수를 써서 결과가 갈리지 않게 한다.
LLM, search.db, 파일에 접근하지 않는다.
"""
import datetime
import json
from contextlib import contextmanager

FIELDS = ("issue_key", "build", "symptom", "suspected_cause", "files", "log_text", "correction", "correction_type")
CORRECTION_TYPES = ("case", "general", "method")
BLANK = "' ' || char(9, 10, 13)"  # SQL: TRIM이 공백으로 보는 문자(스페이스, 탭, 줄바꿈)


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="microseconds")


@contextmanager
def transaction(connection):
    """읽고 판단해 쓰는 동안 다른 쓰기가 끼어들지 않게 처음부터 쓰기 잠금을 잡는다."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    connection.commit()


def origin_case(connection, ref):
    return connection.execute(
        "SELECT c.* FROM cases c JOIN case_sources s ON s.case_id = c.id WHERE s.ref = ? AND s.role = 'origin'",
        (ref,)).fetchone()


def latest_correction(connection, ref):
    """ref(이슈 키 또는 log:<request_id>)의 최신 `case` 정정."""
    if ref.startswith("log:"):
        where, value = "request_id = ? AND COALESCE(issue_key, '') = ''", ref[4:]
    else:
        where, value = "issue_key = ?", ref
    return connection.execute(
        f"SELECT * FROM log_analyses WHERE {where} AND correction_type = 'case'"
        f" AND TRIM(COALESCE(correction, ''), {BLANK}) <> ''"
        " ORDER BY created_at DESC, id DESC LIMIT 1", (value,)).fetchone()


def first_guess(connection, case_id) -> str:
    """사례 이슈 자신의 최신 case 정정, 없으면 그 Duplicate 이슈들의 최신 case 정정의 추정 원인."""
    refs = {role: [] for role in ("origin", "duplicate")}
    for row in connection.execute("SELECT ref, role FROM case_sources WHERE case_id = ?", (case_id,)):
        refs[row["role"]].append(row["ref"])
    for role in ("origin", "duplicate"):
        found = [row for ref in refs[role] if (row := latest_correction(connection, ref))]
        if found:
            return max(found, key=lambda r: (r["created_at"], r["id"]))["suspected_cause"] or ""
    return ""


def upsert_case(connection, case_id, ref, values: dict) -> int:
    """case_id가 None이면 ref를 origin으로 하는 사례를 만든다. 값이 바뀔 때만 updated_at을 옮긴다."""
    if case_id is None:
        columns = [*values, "updated_at"]
        case_id = connection.execute(
            f"INSERT INTO cases({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
            (*values.values(), now())).lastrowid
        connection.execute("INSERT INTO case_sources(ref, case_id, role) VALUES (?, ?, 'origin')", (ref, case_id))
        return case_id
    current = connection.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    changed = {k: v for k, v in values.items() if current[k] != v}
    if changed:
        assignments = ",".join(f"{k} = ?" for k in [*changed, "updated_at"])
        connection.execute(f"UPDATE cases SET {assignments} WHERE id = ?", (*changed.values(), now(), case_id))
    return case_id


def refresh_first_guess(connection, case_id):
    upsert_case(connection, case_id, None, {"first_guess": first_guess(connection, case_id)})


def _log_case(ref, row) -> dict:
    """`case` 정정만으로 만드는 사례의 내용."""
    title = (row["symptom"] or "").strip().partition("\n")[0][:200] or ref
    return {"origin": "log", "title": title, "problem": row["symptom"] or "", "root_cause": row["correction"],
            "solution": "", "fix_ref": "", "module": "", "feature": "", "files": row["files"] or "[]",
            "functions": "[]", "log_text": row["log_text"] or "", "test_case": "", "input_hash": "", "active": 1}


def apply_corrections(connection, ref, keep_jira=True):
    """ref의 현재 `case` 정정을 사례에 반영한다. 트랜잭션 안에서 부른다.

    keep_jira: 활성 jira 사례를 그대로 둔다(save). reconcile_all은 JIRA 결론이 유효하지 않을 때 False로 부른다.
    """
    originals = [r["case_id"] for r in connection.execute(
        "SELECT case_id FROM case_sources WHERE ref = ? AND role = 'duplicate'", (ref,))]
    if originals:  # Duplicate 이슈의 정정은 원본 사례의 first_guess만 바꾼다
        for case_id in originals:
            refresh_first_guess(connection, case_id)
        return
    case, latest = origin_case(connection, ref), latest_correction(connection, ref)
    case_id = case["id"] if case else None
    if keep_jira and case and case["active"] and case["origin"] == "jira":
        pass
    elif latest:
        case_id = upsert_case(connection, case_id, ref, _log_case(ref, latest))
    elif case and (case["origin"] == "log" or not keep_jira):
        upsert_case(connection, case_id, ref, {"active": 0})
    if case_id is not None:
        refresh_first_guess(connection, case_id)


def _ref(row) -> str:
    return row["issue_key"] or f"log:{row['request_id']}"


def _validate(request_id, data):
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 200 or not request_id.strip():
        raise ValueError("id는 1~200자여야 함")
    if unknown := [k for k in data if k not in FIELDS]:
        raise ValueError(f"알 수 없는 항목: {', '.join(unknown)}")
    values = {k: v for k, v in data.items() if v is not None}
    for key, value in values.items():
        if key == "files":
            if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                raise ValueError("files는 문자열 목록이어야 함")
            values[key] = json.dumps(value, ensure_ascii=False)
        elif not isinstance(value, str):
            raise ValueError(f"{key}는 문자열이어야 함")
    if "correction_type" in values and values["correction_type"] not in CORRECTION_TYPES:
        raise ValueError(f"correction_type은 {' | '.join(CORRECTION_TYPES)} 중 하나여야 함")
    return values


def save_log_analysis(connection, request_id: str, data: dict) -> str:
    """connection은 cases.db. 보내지 않았거나 null인 항목은 기존 값을 유지한다. "created" | "updated"."""
    values = _validate(request_id, data)
    with transaction(connection):
        select = "SELECT * FROM log_analyses WHERE request_id = ?"
        old = connection.execute(select, (request_id,)).fetchone()
        if old is None:
            connection.execute("INSERT INTO log_analyses(request_id, files, created_at) VALUES (?, '[]', ?)",
                               (request_id, now()))
        if values:
            connection.execute(f"UPDATE log_analyses SET {','.join(f'{k} = ?' for k in values)} WHERE request_id = ?",
                               (*values.values(), request_id))
        new = connection.execute(select, (request_id,)).fetchone()
        is_case = lambda row: row["correction_type"] == "case" and bool((row["correction"] or "").strip())
        if old and is_case(old) and (not is_case(new) or _ref(old) != _ref(new)):
            apply_corrections(connection, _ref(old))
        if is_case(new):
            apply_corrections(connection, _ref(new))
    return "updated" if old else "created"


def cleanup(connection, keep_days: int, today=None) -> int:
    """정정도 이슈 연결도 없는 오래된 분석 기록을 지운다. 사례는 지우지 않는다."""
    today = today or datetime.datetime.now(datetime.timezone.utc)
    cutoff = (today - datetime.timedelta(days=keep_days)).isoformat(timespec="microseconds")
    with transaction(connection):
        return connection.execute(
            f"DELETE FROM log_analyses WHERE TRIM(COALESCE(correction, ''), {BLANK}) = ''"
            f" AND TRIM(COALESCE(issue_key, ''), {BLANK}) = '' AND created_at < ?",
            (cutoff,)).rowcount
