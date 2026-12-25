"""commit·PR·CL에서 JIRA 키 추출, issue_links, 1-hop 이슈 조회 (spec §5.4)."""
import re

from collector.jira import save_issues


def key_pattern(project_keys):
    return re.compile(rf"(?<![A-Za-z0-9_])(?:{'|'.join(map(re.escape, project_keys))})-[0-9]+(?![0-9])")


def link(connection, project_keys) -> list:
    """DB 전체에서 issue_links를 다시 계산해 교체하고, L1 경로를 건드린 것의 키 중 issues에 없는 것을 돌려준다."""
    pattern = key_pattern(project_keys)
    keys = lambda *texts: set(pattern.findall("\n".join(t or "" for t in texts)))
    touched = {r["sha"] for r in connection.execute("SELECT DISTINCT sha FROM commit_files WHERE module IS NOT NULL")}
    commits = connection.execute("SELECT sha, change_ref, message FROM commits").fetchall()
    touched_changes = {c["change_ref"] for c in commits if c["sha"] in touched and c["change_ref"]}
    links, wanted = set(), set()
    for commit in commits:
        found = keys(commit["message"])
        if commit["change_ref"]:
            links.update((key, commit["change_ref"]) for key in found)
        if commit["sha"] in touched or commit["change_ref"] in touched_changes:
            wanted |= found
    for change in connection.execute("SELECT ref, title, body FROM changes"):
        found = keys(change["title"], change["body"])
        links.update((key, change["ref"]) for key in found)
        if change["ref"] in touched_changes:
            wanted |= found
    with connection:
        connection.execute("DELETE FROM issue_links")
        connection.executemany("INSERT INTO issue_links(issue_key, change_ref) VALUES (?, ?)", sorted(links))
    stored = {r["key"] for r in connection.execute("SELECT key FROM issues")}
    return sorted(wanted - stored)


def fetch_missing(connection, jira, keys) -> list:
    """키의 이슈를 직접 조회해 저장한다(한 단계만: 그 이슈의 링크는 따라가지 않는다)."""
    rows = [row for key in keys if (row := jira.get_issue(key))]
    save_issues(connection, rows)
    return [row["key"] for row in rows]
