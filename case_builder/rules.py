"""저장된 상태에서 사례를 다시 판단한다 (spec §6.1). index.lock은 호출자가 잡는다."""
import hashlib
import json
import logging
import re

from case_builder import store
from case_builder.summarizer import SummaryError, summarize
from collector.github import git
from common.env import load_env
from common.llm import LLMClient
from common.meta import Meta
from db.schema import init_cases_db

log = logging.getLogger("case_builder")

MAX_CONSECUTIVE_FAILURES = 3
HUNK = re.compile(r"^@@ [^@]* @@ (.+)$", re.M)
FUNCTION_NAME = re.compile(r"([A-Za-z_~][A-Za-z0-9_:~]*)\s*\(")
NOT_FUNCTIONS = {"if", "for", "while", "switch", "return", "sizeof", "__attribute__"}


class ReconcileError(Exception):
    pass


def functions_in(diff: str) -> list:
    """`git diff -U0`의 hunk 헤더에 적힌 함수 이름."""
    names = (next((n for n in FUNCTION_NAME.findall(header) if n not in NOT_FUNCTIONS), None)
             for header in HUNK.findall(diff))
    return sorted({name for name in names if name})


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Reconciler:
    def __init__(self, config, search, cases, llm):
        self.config, self.search, self.cases, self.llm = config, search, cases, llm
        self.meta = Meta.load(config.paths.kb_data / "meta")
        self.issues = {r["key"]: r for r in search.execute("SELECT * FROM issues")}
        self.changes = {r["ref"]: r for r in search.execute("SELECT * FROM changes")}
        self.links = {}
        for row in search.execute("SELECT issue_key, change_ref FROM issue_links"):
            self.links.setdefault(row["issue_key"], set()).add(row["change_ref"])
        self.linked = set().union(*self.links.values()) if self.links else set()
        self.commits = {}  # change_ref -> [(sha, git에서 수집했는가)]
        for row in search.execute("SELECT sha, change_ref, message IS NOT NULL AS collected FROM commits"
                                  " WHERE change_ref IS NOT NULL ORDER BY sha"):
            self.commits.setdefault(row["change_ref"], []).append((row["sha"], row["collected"]))
        self.calls = self.failures = self.consecutive = 0

    # ---- 판정 ----

    def _done(self, issue) -> bool:
        jira = self.config.jira
        return issue["status"] in jira.resolved_status \
            and issue["resolution"] not in [*jira.exclude_resolution, *jira.duplicate_resolution]

    def _is_duplicate(self, issue) -> bool:
        jira = self.config.jira
        return bool(issue["status"] in jira.resolved_status and issue["resolution"] in jira.duplicate_resolution
                    and issue["duplicate_of"])

    def _original(self, key):
        """Duplicate 사슬의 끝. 순환이면 None."""
        seen = {key}
        while (issue := self.issues.get(key)) is not None and self._is_duplicate(issue):
            key = issue["duplicate_of"]
            if key in seen:
                return None
            seen.add(key)
        return key

    @staticmethod
    def _is_fix(change) -> bool:
        return change["state"] == "merged" and not change["reverted"] and not change["is_revert"]

    # ---- 결정적 항목 ----

    def _commit_shas(self, ref) -> list:
        merge_sha = self.changes[ref]["merge_sha"]
        return [sha for sha, _ in self.commits.get(ref, [])] + ([merge_sha] if merge_sha else [])

    def _derived(self, key, refs, functions: list) -> dict:
        """commit_files와 features.yaml에서 LLM 없이 채우는 항목."""
        files, modules = set(), set()
        for ref in refs:
            for row in self.search.execute(
                    "SELECT path, module FROM commit_files WHERE sha IN (SELECT value FROM json_each(?))",
                    (json.dumps(self._commit_shas(ref)),)):
                files.add(row["path"])
                if row["module"]:
                    modules.add(row["module"])
        features = [name for name, feature in self.meta.features.items()
                    if key in ((feature or {}).get("jira") or [])
                    or set(functions) & set((feature or {}).get("functions") or [])]
        return {"files": json.dumps(sorted(files), ensure_ascii=False), "module": ", ".join(sorted(modules)),
                "feature": ", ".join(sorted(features)), "fix_ref": ", ".join(refs)}

    def _diff(self, ref) -> str:
        """bare mirror의 diff. Perforce이거나 mirror에 commit이 없으면 빈 문자열."""
        if not ref.startswith("pr:"):
            return ""
        mirror = self.config.paths.mirrors / f"{ref[3:].rsplit('#', 1)[0]}.git"
        if not mirror.is_dir():
            return ""
        repo = f"--git-dir={mirror}"
        merge_sha = self.changes[ref]["merge_sha"]
        present = set()
        if shas := self._commit_shas(ref):
            present = set(git([repo, "rev-list", "--no-walk", "--ignore-missing", *shas]).split())
        # merge(squash) commit이 있으면 그 하나가 PR 전체의 변경이다.
        chosen = [merge_sha] if merge_sha in present else [s for s, _ in self.commits.get(ref, []) if s in present]
        return "".join(git([repo, "show", "-U0", "--diff-merges=first-parent", "--format=", sha]) for sha in chosen)

    def _fingerprint(self, ref):
        """sha가 같으면 diff도 같으므로 diff를 읽지 않고 비교한다."""
        change = self.changes[ref]
        return [ref, change["title"], change["body"], change["merge_sha"], self.commits.get(ref, [])]

    # ---- LLM ----

    def _summarize(self, name, material, diff_refs, pr_only=False):
        """(성공 여부, 요약 또는 None, diff의 함수 목록). 호출 한도나 연속 실패면 부르지 않는다."""
        if self.calls >= self.config.cases.max_llm_per_run or self.consecutive >= MAX_CONSECUTIVE_FAILURES:
            return False, None, []
        try:
            diff = "".join(self._diff(ref) for ref in diff_refs)
            self.calls += 1
            summary = summarize(self.llm, material, diff, pr_only)
        except Exception as error:  # 한 사례의 실패가 나머지를 막지 않는다. hash를 저장하지 않아 다음에 재시도한다.
            self.failures += 1
            self.consecutive += 1
            log.warning("%s 요약 실패: %s: %s", name, type(error).__name__, error)
            return False, None, []
        self.consecutive = 0
        return True, summary, functions_in(diff)

    # ---- 이슈 ----

    def _unlink_duplicate(self, key, keep_case_id=None):
        """key의 duplicate 행(keep_case_id 제외)을 지우고 그 원본의 first_guess를 다시 정한다."""
        rows = self.cases.execute("SELECT case_id FROM case_sources WHERE ref = ? AND role = 'duplicate'"
                                  " AND case_id IS NOT ?", (key, keep_case_id)).fetchall()
        for row in rows:
            self.cases.execute("DELETE FROM case_sources WHERE ref = ? AND role = 'duplicate' AND case_id = ?",
                               (key, row["case_id"]))
            store.refresh_first_guess(self.cases, row["case_id"])

    def evaluate_issue(self, key):
        issue = self.issues[key]
        refs = sorted(r for r in self.links.get(key, ()) if r in self.changes)
        fixes = [r for r in refs if self._is_fix(self.changes[r])]
        valid = self._done(issue) and fixes and not any(self.changes[r]["state"] == "open" for r in refs)
        with store.transaction(self.cases):
            self._unlink_duplicate(key)
            if not valid:
                store.apply_corrections(self.cases, key, keep_jira=False)
                return
        comments = json.loads(issue["comments"] or "[]")
        digest = _hash([issue["title"], issue["description"], comments, [self._fingerprint(r) for r in fixes]])
        case = store.origin_case(self.cases, key)
        if case and case["origin"] == "jira" and case["input_hash"] == digest:
            values = {"active": 1, **self._derived(key, fixes, json.loads(case["functions"] or "[]"))}
        else:
            material = {"issue": {"key": key, "title": issue["title"], "description": issue["description"],
                                  "comments": comments},
                        "pull_requests": [{"ref": r, "title": self.changes[r]["title"],
                                           "description": self.changes[r]["body"]} for r in fixes]}
            ok, summary, functions = self._summarize(key, material, fixes)
            if not ok:
                return  # 사례를 그대로 두고 다음 주기에 다시 한다
            values = {**summary, "title": summary["title"].strip() or issue["title"] or key, "origin": "jira",
                      "functions": json.dumps(functions, ensure_ascii=False), "input_hash": digest, "active": 1,
                      **self._derived(key, fixes, functions)}
        with store.transaction(self.cases):  # LLM 호출 중에 save가 있었을 수 있어 여기서 다시 읽는다
            case = store.origin_case(self.cases, key)
            case_id = store.upsert_case(self.cases, case["id"] if case else None, key, values)
            store.refresh_first_guess(self.cases, case_id)

    def evaluate_duplicate(self, key):
        issue, original = self.issues[key], self._original(key)
        with store.transaction(self.cases):
            target = original and store.origin_case(self.cases, original)
            self._unlink_duplicate(key, target["id"] if target else None)
            own = store.origin_case(self.cases, key)
            if own:
                store.upsert_case(self.cases, own["id"], key, {"active": 0})
                store.refresh_first_guess(self.cases, own["id"])
            if not target:
                return  # 원본 사례가 생기면 다음 주기에 연결한다
            row = self.cases.execute(
                "SELECT log_text FROM log_analyses WHERE issue_key = ? AND COALESCE(log_text, '') <> ''"
                " ORDER BY created_at DESC, id DESC LIMIT 1", (key,)).fetchone()
            symptom = "\n\n".join(p for p in (issue["title"], issue["description"]) if p)
            self.cases.execute(
                "INSERT INTO case_sources(ref, case_id, role, symptom, log_text) VALUES (?, ?, 'duplicate', ?, ?)"
                " ON CONFLICT(ref, role) DO UPDATE SET symptom = excluded.symptom, log_text = excluded.log_text",
                (key, target["id"], symptom, row["log_text"] if row else ""))
            store.refresh_first_guess(self.cases, target["id"])

    # ---- JIRA 없는 PR ----

    def _touches_module(self, ref) -> bool:
        """연결 commit이나 merge_sha가 module-map 경로를 건드렸는가."""
        return bool(self.search.execute(
            "SELECT 1 FROM commit_files WHERE module IS NOT NULL AND sha IN (SELECT value FROM json_each(?))",
            (json.dumps(self._commit_shas(ref)),)).fetchone())

    def evaluate_change(self, ref):
        change = self.changes[ref]
        case = store.origin_case(self.cases, ref)

        def deactivate():
            if case:
                with store.transaction(self.cases):
                    store.upsert_case(self.cases, case["id"], ref, {"active": 0})

        if not self._is_fix(change) or ref in self.linked or not self._touches_module(ref):
            deactivate()
            return
        digest = _hash(self._fingerprint(ref))
        if case and case["input_hash"] == digest:
            values = {"active": 1, **self._derived(None, [ref], json.loads(case["functions"] or "[]"))}
        else:
            if self.search.execute("SELECT 1 FROM case_checks WHERE ref = ? AND input_hash = ? AND result = 'not_case'",
                                   (ref, digest)).fetchone():
                deactivate()
                return
            material = {"pull_request": {"ref": ref, "title": change["title"], "description": change["body"]}}
            ok, summary, functions = self._summarize(ref, material, [ref], pr_only=True)
            if not ok:
                return
            if summary is None:
                with self.search:
                    self.search.execute("INSERT OR REPLACE INTO case_checks(ref, input_hash, result)"
                                        " VALUES (?, ?, 'not_case')", (ref, digest))
                deactivate()
                return
            values = {**summary, "title": summary["title"].strip() or change["title"] or ref, "origin": "pr",
                      "first_guess": "", "functions": json.dumps(functions, ensure_ascii=False), "input_hash": digest,
                      "active": 1, **self._derived(None, [ref], functions)}
        with store.transaction(self.cases):
            store.upsert_case(self.cases, case["id"] if case else None, ref, values)

    def run(self):
        duplicates = {k for k, issue in self.issues.items() if self._is_duplicate(issue)}
        # 원본 사례를 먼저 만들어야 같은 실행에서 Duplicate를 붙일 수 있다.
        for key in sorted(self.issues.keys() - duplicates):
            self.evaluate_issue(key)
        for key in sorted(duplicates):
            self.evaluate_duplicate(key)
        for ref in sorted(self.changes):
            self.evaluate_change(ref)
        # 이슈가 없는 정정 (search.db에 없는 이슈의 사례는 건드리지 않는다)
        logs = self.cases.execute(
            "SELECT 'log:' || request_id AS ref FROM log_analyses WHERE COALESCE(issue_key, '') = ''"
            " AND correction_type = 'case' AND COALESCE(correction, '') <> ''"
            " UNION SELECT ref FROM case_sources WHERE role = 'origin' AND ref LIKE 'log:%'").fetchall()
        for row in logs:
            with store.transaction(self.cases):
                store.apply_corrections(self.cases, row["ref"], keep_jira=False)


def reconcile_all(config, search, llm=None):
    """search는 search.db 연결. LLM에 실패한 것이 있으면 나머지를 마친 뒤 ReconcileError."""
    if llm is None:
        llm = LLMClient(config.llm, load_env(config.config_dir, ["LLM_API_KEY"]).get("LLM_API_KEY", ""))
    cases = init_cases_db(config.paths.data / "cases.db")
    try:
        reconciler = Reconciler(config, search, cases, llm)
        reconciler.run()
    finally:
        cases.close()
    log.info("사례 정리: LLM 호출 %d, 실패 %d", reconciler.calls, reconciler.failures)
    if reconciler.failures:
        raise ReconcileError(f"LLM 요약 실패 {reconciler.failures}건(다음 주기에 재시도)")
