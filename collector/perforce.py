"""Perforce submitted changelist 수집 (spec §5.3). 기본은 꺼져 있다."""
import datetime
import os
import re
import subprocess

FIELD = re.compile(r"\.\.\. ([A-Za-z0-9_]+)(?: (.*))?")


class PerforceError(Exception):
    pass


def run_p4(args, env) -> str:
    """기본 runner."""
    try:
        done = subprocess.run(["p4", *args], env=env, capture_output=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise PerforceError(f"p4 실행 실패: {error}") from error
    if done.returncode != 0:
        raise PerforceError(f"p4 실패 (exit {done.returncode}): {done.stderr.strip()[-500:]}")
    return done.stdout


def environment(config, secrets) -> dict:
    """접속 정보는 환경 변수로 넘긴다. config는 cfg.perforce."""
    env = {**os.environ, "P4PORT": str(config.port)}
    env.update((key, secrets[key]) for key in ("P4USER", "P4PASSWD") if secrets.get(key))
    return env


def records(output: str) -> list:
    """`p4 -ztag` 출력 → [dict]. `... <키> <값>`은 모두 읽는다. 여러 줄은 desc만 이어 붙이고,
    다른 필드 뒤의 빈 줄 같은 나머지는 버린다."""
    found, name = [], None
    for line in output.splitlines():
        match = FIELD.fullmatch(line)
        if match:
            name, value = match[1], match[2] or ""
            if name == "change":
                found.append({})
            if found:
                found[-1][name] = value
        elif found and name == "desc":
            found[-1]["desc"] += f"\n{line}"
    for record in found:
        if "desc" in record:
            record["desc"] = record["desc"].rstrip("\n")  # 레코드 끝의 빈 줄
    return found


def collect(connection, config, secrets, meta, since: datetime.date, runner=run_p4):
    """since 날짜 이후의 CL 중 저장하지 않은 것. config는 cfg.perforce."""
    env = environment(config, secrets)
    numbers = set()
    for path in config.paths:
        output = runner(["-ztag", "changes", "-s", "submitted", "-l", f"{path}@{since:%Y/%m/%d},@now"], env)
        numbers.update(int(r["change"]) for r in records(output))
    stored = {r["sha"] for r in connection.execute("SELECT sha FROM commits WHERE sha LIKE 'p4:%'")}
    details = [found[0] for n in sorted(numbers) if f"p4:{n}" not in stored
               if (found := records(runner(["-ztag", "describe", "-s", str(n)], env)))]
    with connection:
        for change in details:
            ref = f"p4:{change['change']}"
            description = change.get("desc", "").strip()
            at = datetime.datetime.fromtimestamp(int(change["time"]), datetime.timezone.utc).isoformat()
            connection.execute(
                "INSERT OR REPLACE INTO changes(ref, title, body, state, updated_at, merge_sha)"
                " VALUES (?, ?, ?, 'merged', ?, ?)", (ref, description.partition("\n")[0], description, at, ref))
            connection.execute("INSERT OR REPLACE INTO commits(sha, change_ref, message, committed_at)"
                               " VALUES (?, ?, ?, ?)", (ref, ref, description, at))
            files = [value for key, value in change.items() if key.startswith("depotFile")]
            connection.executemany("INSERT OR REPLACE INTO commit_files(sha, path, module) VALUES (?, ?, ?)",
                                   [(ref, f, meta.match_path_to_module(f)) for f in files])
