"""JIRA 증분 수집 (spec §5.1)."""
import json
import logging
import math
import time

from requests.auth import HTTPBasicAuth

from collector.web import Bearer, HttpError, get_json, make_session

FIELDS = "summary,description,comment,status,resolution,issuelinks,updated"
PAGE_SIZE = 100
log = logging.getLogger("collector.jira")
COLUMNS = ("key", "title", "description", "comments", "status", "resolution", "duplicate_of", "updated_at")


class Jira:
    def __init__(self, config, secrets, sleep=time.sleep):
        """config는 cfg.jira."""
        self.config = config
        self.sleep = sleep
        token = secrets.get("JIRA_PAT")
        if token and config.api_type == "server":
            auth = Bearer(token)
        else:
            auth = HTTPBasicAuth(secrets.get("JIRA_USER", "").encode(), secrets.get("JIRA_PASSWORD", "").encode())
        self.session = make_session(auth)

    def get(self, path, params=None):
        return get_json(self.session, f"{self.config.base_url.rstrip('/')}/rest/api/2/{path}", params, self.sleep)

    def search(self, jql):
        """조건에 맞는 이슈를 끝 페이지까지."""
        params = {"jql": jql, "fields": FIELDS, "maxResults": PAGE_SIZE}
        if self.config.api_type == "cloud":
            while True:
                page = self.get("search/jql", params)
                yield from page["issues"]
                if not page.get("nextPageToken"):
                    return
                params["nextPageToken"] = page["nextPageToken"]
        start = 0
        while True:
            page = self.get("search", {**params, "startAt": start})
            yield from page["issues"]
            start += len(page["issues"])
            if not page["issues"] or start >= page["total"]:
                return

    def row(self, issue) -> dict:
        """API 응답 → issues 행."""
        fields = issue["fields"]
        comment = fields.get("comment") or {}
        comments = comment.get("comments") or []
        # 검색 응답은 댓글을 일부만 줄 수 있다.
        while len(comments) < comment.get("total", 0):
            page = self.get(f"issue/{issue['key']}/comment", {"startAt": len(comments), "maxResults": PAGE_SIZE})
            if not page["comments"]:
                break
            comments = comments + page["comments"]
        duplicate_of = next((link["outwardIssue"]["key"] for link in fields.get("issuelinks") or []
                             if link["type"]["name"] == "Duplicate" and "outwardIssue" in link), None)
        return {
            "key": issue["key"], "title": fields.get("summary") or "", "description": fields.get("description") or "",
            "comments": json.dumps([c.get("body") or "" for c in comments], ensure_ascii=False),
            "status": (fields.get("status") or {}).get("name"),
            "resolution": (fields.get("resolution") or {}).get("name"),
            "duplicate_of": duplicate_of, "updated_at": fields.get("updated"),
        }

    def get_issue(self, key) -> dict | None:
        """없는 이슈(404)와 볼 권한이 없는 이슈(403)는 None."""
        try:
            return self.row(self.get(f"issue/{key}", {"fields": FIELDS}))
        except HttpError as error:
            if error.status in (403, 404):
                if error.status == 403:
                    log.warning("%s: 권한이 없어 건너뜀", key)
                return None
            raise


def save_issues(connection, rows):
    marks = ",".join(f":{c}" for c in COLUMNS)
    with connection:
        connection.executemany(f"INSERT OR REPLACE INTO issues({','.join(COLUMNS)}) VALUES ({marks})", list(rows))


def updated_since(config, last_success_at, now, overlap_minutes) -> str:
    """최초에는 since 날짜, 이후에는 상대 시간(절대 시각은 서비스 계정 시간대로 해석된다)."""
    if last_success_at is None:
        return config.since
    elapsed = max(0, math.ceil((now - last_success_at).total_seconds() / 60))  # 시계가 되돌아가도 음수가 되지 않게
    return f"-{max(1, elapsed + overlap_minutes)}m"


def collect(jira: Jira, connection, since: str) -> list:
    """filter 증분 조회 + 저장된 이슈 재조회. 저장한 이슈 키를 돌려준다."""
    condition = f'updated >= "{since}"'
    rows = {i["key"]: jira.row(i)
            for i in jira.search(f"filter = {jira.config.filter_id} AND {condition} ORDER BY key")}
    updated = {r["key"]: r["updated_at"] for r in connection.execute("SELECT key, updated_at FROM issues ORDER BY key")}
    stored = [key for key in updated if key not in rows]
    for start in range(0, len(stored), PAGE_SIZE):
        keys = stored[start:start + PAGE_SIZE]
        try:
            found = [jira.row(i) for i in jira.search(f"key in ({','.join(keys)}) AND {condition} ORDER BY key")]
        except HttpError as error:
            if error.status != 400:  # 지워졌거나 권한이 없는 키가 섞이면 전체가 400
                raise
            # 개별 조회는 바뀌지 않은 이슈도 돌려준다. 저장된 updated_at과 같으면 다시 저장·색인하지 않는다.
            found = [row for key in keys if (row := jira.get_issue(key)) and row["updated_at"] != updated[key]]
        rows.update((row["key"], row) for row in found)
    save_issues(connection, rows.values())
    return list(rows)
