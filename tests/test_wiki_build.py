"""wiki 빌드 시험 (spec v02 §4, §8의 2단계). llmwiki와 LLM은 가짜, Git은 tmp_path의 실제 저장소."""
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys

import pytest
import yaml

from common.config import load_config
from common.llm import LLMError
from common.lock import file_lock
from common.meta import Meta
from db.connection import connect
from db.schema import init_cases_db
from db.search_index import search_sections
from scripts.init_kb_data import init_kb_data
from tests.conftest import REPO, example_config
from wiki_build import build, checks, classify, clean, compiler, diagrams, index_builder

FIXTURE = REPO / "tests" / "fixtures" / "kb_data"
HLD = "hld-srs-data/feat-a-hld.md"


# ---- 도우미 ----

class FakeLlmwiki:
    """sources/의 문서 하나당 wiki 페이지 하나를 만드는 llmwiki 흉내.

    bodies[slug]로 본문을, findings로 lint 결과를, compile_exit로 실패를 정한다.
    """

    def __init__(self):
        self.bodies, self.findings, self.compile_exit, self.calls, self.output = {}, [], 0, [], ""
        self.runs = 0

    def __call__(self, args, cwd, env):
        self.calls.append(args[1])
        return getattr(self, args[1])(cwd)

    def compile(self, kb):
        self.runs += 1
        concepts = kb / "wiki" / "concepts"
        concepts.mkdir(parents=True, exist_ok=True)
        state_path = kb / ".llmwiki" / "state.json"
        state = json.loads(state_path.read_text()) if state_path.is_file() else {"version": 1, "sources": {}}
        sources = {p.relative_to(kb / "sources").as_posix(): p for p in (kb / "sources").rglob("*.md")}
        for name, path in sources.items():
            slug = path.stem
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if state["sources"].get(name, {}).get("hash") == digest:
                continue
            body = self.bodies.get(slug, f"{slug} 설명 문단이다.")
            (concepts / f"{slug}.md").write_text(
                f"---\ntitle: {slug}\nsources:\n  - {name}\n---\n\n{body}\n\n## Sources\n\n- {name}\n",
                encoding="utf-8")
            state["sources"][name] = {"hash": digest}
        for name in set(state["sources"]) - set(sources):
            del state["sources"][name]
            page = concepts / f"{name.rsplit('/', 1)[-1].removesuffix('.md')}.md"
            page.write_text(page.read_text(encoding="utf-8").replace("---\n", "---\norphaned: true\n", 1),
                            encoding="utf-8")
        state_path.parent.mkdir(exist_ok=True)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        (kb / "wiki" / "index.md").write_text(
            f"# Wiki\n\n_{len(sources)} pages | Generated 2026-01-01T00:00:{self.runs:02d}Z_\n", encoding="utf-8")
        return self.compile_exit, self.output

    def lint(self, kb):
        lines = [f"\x1b[31mx\x1b[39m {severity} {kb}/wiki/concepts/{slug}.md:3 {message}"
                 for severity, slug, message in self.findings if (kb / "wiki" / "concepts" / f"{slug}.md").exists()]
        return (1 if any(" error " in line for line in lines) else 0), "\n".join(lines)


class FakeLLM:
    def __init__(self, answer=None, error=None):
        self.answer = answer or {"modules": ["RF"], "features": []}
        self.error, self.prompts = error, []

    def chat(self, messages, **extra):
        self.prompts.append(messages[0]["content"])
        if self.error:
            raise self.error
        return {"choices": [{"message": {"content": f"```json\n{json.dumps(self.answer)}\n```"}}]}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "core.quotePath=false", *args],
                          capture_output=True, text=True, check=True).stdout


def write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def hashes(*roots):
    """SQLite의 -wal/-shm 보조 파일은 파일 변경으로 보지 않는다."""
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for root in roots for p in sorted(root.rglob("*"))
            if p.is_file() and not p.name.endswith(("-wal", "-shm"))}


class Env:
    """kb-data(초기 골격 + fixture의 meta·원본), 설정, 가짜 llmwiki/LLM."""

    def __init__(self, tmp_path, config_file):
        self.tmp = tmp_path
        self.kb = tmp_path / "kb-data"
        self.data = tmp_path / "data"
        self.config_path = config_file()
        init_kb_data(self.kb)
        shutil.copytree(FIXTURE / "meta", self.kb / "meta", dirs_exist_ok=True)
        (self.kb / "meta" / "page-modules.yaml").write_text(
            "# 사람이 남긴 주석\nfeat-a-hld: {modules: [L1/TX], features: [feature-A]}\n", encoding="utf-8")
        shutil.copytree(FIXTURE / "raw-data", self.kb / "raw-data", dirs_exist_ok=True)
        self.wiki = FakeLlmwiki()
        self.llm = FakeLLM()

    def add_docs(self, count, prefix="doc"):
        for i in range(count):
            write(self.kb, f"raw-data/manual-data/{prefix}{i}.md", f"# {prefix}{i}\n\n{prefix}{i} 내용\n")

    def build(self, **options):
        options.setdefault("skip_git", True)
        return build.run_build(load_config(self.config_path), runner=self.wiki, llm=self.llm, **options)

    def report(self):
        return json.loads((self.kb / "wiki-index" / "_report.json").read_text(encoding="utf-8"))

    def data_reports(self):
        return [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted((self.data / "reports").glob("build-*.json"))]

    def search(self, query):
        connection = connect(self.data / "search.db")
        try:
            return search_sections(connection, query, limit=20)
        finally:
            connection.close()


@pytest.fixture
def env(tmp_path, config_file, monkeypatch):
    # 사용자의 git 설정과 무관하게, 홈을 건드리지 않고 시험한다.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return Env(tmp_path, config_file)


@pytest.fixture
def repo(env):
    """env의 kb-data를 bare remote와 연결된 저장소로 만든다. env.other는 사람의 별도 clone."""
    env.remote = env.tmp / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(env.remote)], check=True)
    git(env.kb, "init", "-q", "-b", "main")
    git(env.kb, "config", "user.name", "kb-server")
    git(env.kb, "config", "user.email", "kb@example.com")
    git(env.kb, "add", "-A")
    git(env.kb, "commit", "-q", "-m", "init")
    git(env.kb, "remote", "add", "origin", str(env.remote))
    git(env.kb, "push", "-q", "-u", "origin", "main")
    env.other = env.tmp / "human"
    subprocess.run(["git", "clone", "-q", str(env.remote), str(env.other)], check=True)
    git(env.other, "config", "user.name", "human")
    git(env.other, "config", "user.email", "human@example.com")
    return env


def head(path):
    return git(path, "rev-parse", "HEAD").strip()


def human_push(env, relative, text):
    git(env.other, "pull", "-q", "--rebase")
    write(env.other, relative, text)
    git(env.other, "add", "-A")
    git(env.other, "commit", "-q", "-m", "human edit")
    git(env.other, "push", "-q")


# ---- 정리 규칙 (§4.1) ----

def clean_one(config_file, documents, features=None, **wiki):
    data = example_config()
    data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
    data["wiki"].update(wiki)
    meta = Meta(features={"features": features or {}})
    return clean.clean_documents(documents, load_config(config_file(data)), meta)


def test_line_numbers_are_removed_but_versions_and_url_ports_are_kept(config_file):
    text = ("l1_tx.c:120에서 설정하고 src/a/b.cpp:7 참고\n"
            "버전 1.2.3.4 와 http://host.example.com:8080/x.c:1 은 유지, 비율 a.c:1/2 유지\n")
    outputs, removal_log, _, _ = clean_one(config_file, {"a.md": text})
    assert outputs["a.md"] == ("l1_tx.c에서 설정하고 src/a/b.cpp 참고\n"
                               "버전 1.2.3.4 와 http://host.example.com:8080/x.c:1 은 유지, 비율 a.c:1/2 유지\n")
    assert removal_log == [{"source": "a.md", "rule": "line-number", "count": 2, "sample": "l1_tx.c:120"}]


def test_only_internal_ips_are_masked_even_with_korean_particles(config_file):
    outputs, removal_log, _, _ = clean_one(config_file, {"a.md": "10.0.0.1에서 8.8.8.8로, 버전 1.2.3.4\n"})
    assert outputs["a.md"] == "<IP>에서 8.8.8.8로, 버전 1.2.3.4\n"
    assert removal_log[0]["rule"] == "internal-ip" and "10.0.0.1" not in json.dumps(removal_log)


def test_repeated_header_and_footer_need_five_documents(config_file):
    def documents(count):
        return {f"d{i}.md": f"대외비 문서\n\n# 제목 {i}\n\n본문 {i}\n\n가운데 {i}\n\n끝 {i}\n\n회사 저작권\n"
                for i in range(count)}

    kept, _, _, _ = clean_one(config_file, documents(4))
    assert all("대외비 문서" in text for text in kept.values())
    removed, removal_log, _, _ = clean_one(config_file, documents(5))
    for i in range(5):
        text = removed[f"d{i}.md"]
        assert "대외비" not in text and "저작권" not in text
        assert f"# 제목 {i}" in text and f"가운데 {i}" in text
    assert {entry["rule"] for entry in removal_log} == {"header-footer"}


def test_repeated_table_rows_and_headings_are_not_treated_as_header(config_file):
    documents = {f"d{i}.md": f"## 개요\n\n본문 {i}\n\n| 이름 | 값 |\n" for i in range(6)}
    outputs, removal_log, _, _ = clean_one(config_file, documents)
    assert all("## 개요" in t and "| 이름 | 값 |" in t for t in outputs.values()) and removal_log == []


def test_dropped_sections_end_at_same_or_higher_heading(config_file):
    text = "# 문서\n\n## 목 차\n\n- 1장\n\n### 하위\n\n목차 하위\n\n## 본론\n\n남는 내용\n"
    outputs, _, _, _ = clean_one(config_file, {"a.md": text})
    assert "1장" not in outputs["a.md"] and "목차 하위" not in outputs["a.md"]
    assert "## 본론\n\n남는 내용" in outputs["a.md"]


def test_sequence_diagram_aliases_are_resolved_and_code_is_kept(config_file):
    code = ('@startuml\nskinparam backgroundColor white\nparticipant "L1 Controller" as C\nparticipant TX\n'
            'C -> TX: TX_CONFIG_REQ\nalt 성공\n  TX --> C: TX_CONFIG_CNF\nelse 실패\n  C <- TX: NACK\nend\n@enduml')
    outputs, _, unconverted, _ = clean_one(config_file, {"a.md": f"```plantuml\n{code}\n```\n"})
    text = outputs["a.md"]
    assert code in text and unconverted == []
    described = text.split("<!-- diagram-text -->")[1]
    assert "1. L1 Controller -> TX: TX_CONFIG_REQ" in described
    assert "2. TX -> L1 Controller: TX_CONFIG_CNF" in described
    assert "3. TX -> L1 Controller: NACK" in described
    assert "[alt 성공]" in described and "[else 실패]" in described and "skinparam" not in described


def test_mermaid_and_state_diagrams():
    mermaid = "sequenceDiagram\n  participant C as L1 Controller\n  C->>+TX: REQ\n  loop 3회\n  TX-->>-C: CNF\n  end"
    assert [line.strip() for line in diagrams.convert(mermaid, "mermaid")] == [
        "1. L1 Controller -> TX: REQ", "[loop 3회]", "2. TX -> L1 Controller: CNF", "[end]"]
    state = "@startuml\n[*] --> IDLE\nIDLE --> ACTIVE : TX_START\n@enduml"
    assert diagrams.convert(state, "plantuml") == ["1. [*] -> IDLE", "2. IDLE -> ACTIVE: TX_START"]


def test_unparseable_diagram_keeps_code_only_and_is_reported(config_file):
    text = "```mermaid\nflowchart TD\n  A[시작] --> B\n```\n\n```plantuml\n:동작;\n```\n"
    outputs, _, unconverted, _ = clean_one(config_file, {"a.md": text})
    assert outputs["a.md"] == text
    assert unconverted == ["a.md: mermaid", "a.md: plantuml"]


def test_large_document_is_split_by_h2_outside_fences(config_file):
    filler = "가" * 700
    text = f"# 대형\n\n서두\n\n## 초기화\n\n{filler}\n\n```\n## 코드 안\n```\n\n## 초기화\n\n{filler}\n"
    features = {"feature-A": {"from": "X", "until": "Y", "docs": ["big.md"]}}
    outputs, _, _, warnings = clean_one(config_file, {"big.md": text, "flat.md": "나" * 1500},
                                        features, split_max_chars=1000)
    assert sorted(outputs) == ["big--초기화-2.md", "big--초기화.md", "flat.md"]
    header = "> 적용 범위: X ~ Y / 관련 feature: feature-A\n"
    assert outputs["big--초기화.md"].startswith(header) and outputs["big--초기화-2.md"].startswith(header)
    assert "서두" in outputs["big--초기화.md"] and "## 코드 안" in outputs["big--초기화.md"]
    assert warnings == ["`##` 헤딩이 없어 나누지 않음: flat.md"]


def test_header_line_says_unknown_when_feature_ranges_differ(config_file):
    features = {"feature-A": {"until": "Y", "docs": ["a.md"]}, "feature-B": {"from": "Z", "docs": ["a.md"]}}
    outputs, _, _, _ = clean_one(config_file, {"a.md": "본문\n"}, features)
    assert outputs["a.md"].startswith("> 적용 범위: 모름 / 관련 feature: feature-A, feature-B\n\n")


def test_stale_split_files_and_deleted_documents_leave_sources(env):
    env.add_docs(1)
    write(env.kb, "sources/manual-data/doc0--옛장.md", "old")
    assert env.build() == 0
    assert not (env.kb / "sources" / "manual-data" / "doc0--옛장.md").exists()
    (env.kb / "raw-data" / "manual-data" / "doc0.md").unlink()
    assert env.build(accept_drop=True) == 0
    assert not (env.kb / "sources" / "manual-data" / "doc0.md").exists()
    assert [r["page"] for r in env.search("doc0")] == []


def test_nfd_names_and_bodies_are_written_as_nfc(env):
    import unicodedata
    nfd = unicodedata.normalize("NFD", "소모전류")
    write(env.kb, f"raw-data/manual-data/{nfd}.md", f"{nfd} 설명\n")
    assert env.build() == 0
    path = env.kb / "sources" / "manual-data" / "소모전류.md"
    assert path.read_text(encoding="utf-8") == "소모전류 설명\n" and not path.is_symlink()


def test_general_corrections_are_exported_and_removed_only_when_type_changes(env):
    env.data.mkdir()
    connection = init_cases_db(env.data / "cases.db")
    with connection:
        connection.execute("INSERT INTO log_analyses(request_id, symptom, correction, correction_type)"
                           " VALUES ('req/1', '송신 실패', 'NV_X_ENABLE을 켠다', 'general')")
    notes = env.kb / "raw-data" / "llm-notes"
    keep = write(env.kb, "raw-data/llm-notes/note-keep.md", "DB에 없는 노트\n")
    assert env.build() == 0
    name = f"note-req-1-{hashlib.sha256(b'req/1').hexdigest()[:8]}.md"
    assert "NV_X_ENABLE을 켠다" in (notes / name).read_text(encoding="utf-8")
    assert (env.kb / "sources" / "llm-notes" / name).is_file() and keep.is_file()
    with connection:
        connection.execute("UPDATE log_analyses SET correction_type = 'case'")
    connection.close()
    assert env.build(accept_drop=True) == 0
    assert not (notes / name).exists() and keep.is_file()


def test_log_analyses_are_read_from_the_live_db_without_copying_it(tmp_path, monkeypatch):
    """사용 중인 cases.db를 파일로 복사하면 쓰기·checkpoint와 겹쳐 깨질 수 있다."""
    writer = init_cases_db(tmp_path / "cases.db")
    with writer:
        writer.execute("INSERT INTO log_analyses(request_id) VALUES ('committed')")   # WAL에만 있다
    writer.execute("INSERT INTO log_analyses(request_id) VALUES ('uncommitted')")      # 쓰기 진행 중
    for name in ("copy", "copy2", "copyfile", "copyfileobj"):
        monkeypatch.setattr(shutil, name, lambda *a, **k: pytest.fail("DB 파일을 복사하면 안 된다"))
    opened = []
    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: (opened.append(a[0]), real_connect(*a, **k))[1])
    assert [row["request_id"] for row in clean.read_log_analyses(tmp_path / "cases.db")] == ["committed"]
    assert opened == [f"{(tmp_path / 'cases.db').as_uri()}?mode=ro"]
    writer.close()


# ---- llmwiki 래퍼 (§4.2) ----

def test_llmwiki_gets_no_other_api_keys(config_file, tmp_path, monkeypatch):
    """실제 하위 프로세스(가짜 llmwiki 실행 파일)가 받은 환경 변수를 확인한다."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "llmwiki"
    script.write_text(f"#!{sys.executable}\nimport json, os\nprint(json.dumps(dict(os.environ)))\n")
    script.chmod(0o755)
    monkeypatch.setattr(compiler, "NODE_BIN", bin_dir)
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "LLM_API_KEY", "JIRA_PAT"):
        monkeypatch.setenv(key, "sk-must-not-leak")
    config = load_config(config_file())
    code, output = compiler.run_process(["llmwiki"], tmp_path, compiler.build_env(config, "key-from-dotenv"))
    seen = json.loads(output)
    assert code == 0 and "sk-must-not-leak" not in output
    seen.pop("LC_CTYPE", None)  # 자식 Python이 스스로 넣는 값
    assert seen.keys() == {"PATH", "HOME", "LLMWIKI_PROVIDER", "OPENAI_BASE_URL", "LLMWIKI_MODEL", "OPENAI_API_KEY",
                           "LLMWIKI_MAX_TOKENS", "LLMWIKI_EMBEDDINGS", "LLMWIKI_OPENAI_TOKEN_PARAM"}
    assert seen["OPENAI_API_KEY"] == "key-from-dotenv" and seen["LLMWIKI_PROVIDER"] == "openai"
    assert seen["LLMWIKI_EMBEDDINGS"] == "off" and seen["OPENAI_BASE_URL"] == config.llm.base_url


def test_compile_command_and_warnings_and_lint_parsing(tmp_path):
    seen = []

    def runner(args, cwd, env):
        seen.append(args)
        if args[1] == "compile":
            return 0, ("+ a.md [new]\n! 소모전류.md: no concepts — will retry.\n"
                       "i Frozen: 송신-전력-제어 (required source extraction failed)\n")
        return 1, ("\x1b[31mx\x1b[39m \x1b[31merror\x1b[39m /kb dir/wiki/concepts/소모전류.md:30 "
                   "Broken wikilink [[없는 페이지]] — no matching page found\n"
                   "! warning /kb dir/wiki/concepts/a b.md Page body is empty or too short (< 50 chars)\n"
                   "* 1 error(s), 1 warning(s), 0 info\n")

    warnings = compiler.compile_wiki(tmp_path, {}, runner)
    assert seen[0] == ["llmwiki", "compile", "--lang", "Korean", "--instructions", "./wiki-rules.md"]
    assert len(warnings) == 2 and "will retry" in warnings[0] and "Frozen" in warnings[1]
    assert compiler.lint_wiki(tmp_path, {}, runner) == [
        {"severity": "error", "path": "/kb dir/wiki/concepts/소모전류.md", "line": 30,
         "message": "Broken wikilink [[없는 페이지]] — no matching page found"},
        {"severity": "warning", "path": "/kb dir/wiki/concepts/a b.md", "line": None,
         "message": "Page body is empty or too short (< 50 chars)"}]


def test_lint_that_fails_without_findings_fails_the_build(env):
    env.wiki.lint = lambda kb: (1, "TypeError: crashed")
    assert env.build() == 1
    assert "lint exit 1" in env.data_reports()[-1]["error"]


# ---- 검사 (§4.3) ----

@pytest.mark.parametrize("body", [
    "설명\n\n| 이름 | 값 |\n|---|---|\n| a | 1 |",   # 표로 끝나는 페이지
    "다음 값을 쓴다:",
    "본문\n\n---",
    "- 항목\n- 다음 항목",
    "```c\nint x;\n```",
])
def test_complete_page_endings_are_valid(body):
    assert checks.truncation_reasons(body) == []


@pytest.mark.parametrize("body", [
    "설명\n\n```c\nvoid tx_power_set(int dbm,",
    "| a | 1 |\n| b | 2",
    "함수는 tx_set(dbm",
    "목록:\n\n-",
    "1. 하나\n2.",
])
def test_truncated_page_endings_are_detected(body):
    assert checks.truncation_reasons(body) != []


def test_build_excludes_long_orphaned_and_broken_pages(env):
    env.add_docs(5)
    env.wiki.bodies = {
        "doc0": "\n".join(f"줄 {i} EXCLUDED_LONG" for i in range(401)),
        "doc1": "\n".join(f"줄 {i}" for i in range(400)),
        "doc2": "EXCLUDED_CITATION 설명",
        "doc3": "| EXCLUDED_CUT | 1",
        "doc4": "WIKILINK_PAGE 설명 [[없는 페이지]]",
    }
    env.wiki.findings = [("error", "doc2", "Broken citation ^[x.md] — source file not found"),
                         ("error", "doc4", "Broken wikilink [[없는 페이지]] — no matching page found")]
    assert env.build() == 0
    report = env.report()
    assert sorted(report["excluded"]) == ["doc0", "doc2", "doc3"]
    assert report["valid_page_count"] == 3
    assert any("Broken wikilink" in w for w in report["warnings"])
    assert {r["page"] for r in env.search("WIKILINK_PAGE") if r["type"] == "wiki"} == {"doc4"}
    index = "".join(p.read_text(encoding="utf-8") for p in (env.kb / "wiki-index").rglob("*.md"))
    for slug in ("doc0", "doc2", "doc3"):
        assert f"concepts/{slug}.md" not in index
    for word in ("EXCLUDED_LONG", "EXCLUDED_CITATION", "EXCLUDED_CUT"):
        assert [r for r in env.search(word) if r["type"] == "wiki"] == []

    # 원본을 지우면 페이지는 고아가 되어 색인에서 빠진다
    (env.kb / "raw-data" / "manual-data" / "doc4.md").unlink()
    assert env.build(accept_drop=True) == 0
    assert env.report()["excluded"]["doc4"] == ["orphaned"]
    assert env.search("WIKILINK_PAGE") == []


def test_source_warnings_for_mixed_ranges_identifiers_and_titles(env):
    write(env.kb, "raw-data/manual-data/both.md", "NV_ONLY_IN_SOURCE 와 NV_SHARED_ONE\n")
    features = yaml.safe_load((env.kb / "meta" / "features.yaml").read_text())
    features["features"]["feature-A"]["docs"].append("manual-data/both.md")
    features["features"]["feature-B"]["docs"] = ["manual-data/both.md"]
    write(env.kb, "meta/features.yaml", yaml.safe_dump(features))
    env.wiki.bodies = {"both": "NV_SHARED_ONE 과 NV_INVENTED_ONE"}
    assert env.build() == 0
    warnings = env.report()["warnings"]
    assert "적용 범위 혼합: both" in warnings
    assert "누락 식별자: both: nv_only_in_source" in warnings
    assert "원문에 없는 식별자: both: nv_invented_one" in warnings

    pages = env.kb / "wiki" / "concepts"
    write(pages, "a.md", "---\ntitle: TX 전력-제어\n---\n본문\n")
    write(pages, "b.md", "---\ntitle: tx 전력 제어!\n---\n본문\n")
    assert "제목 중복: a, b" in checks.check_pages(env.kb, [], 400, Meta()).warnings


@pytest.mark.parametrize("previous, current, exceeded", [
    (None, 0, False), (0, 0, False), (10, 8, False), (10, 7, True), (10, 12, False)])
def test_drop_threshold(previous, current, exceeded):
    assert checks.drop_exceeded(previous, current, 20) is exceeded


def test_retry_truncated_forgets_only_truncated_sources(env):
    env.add_docs(2)
    env.wiki.bodies = {"doc0": "```c\nvoid f("}
    assert env.build() == 0
    assert "doc0" in env.report()["excluded"]
    env.wiki.bodies = {"doc0": "다시 생성된 RETRIED_PAGE 본문", "doc1": "바뀌면 안 됨"}
    assert env.build() == 0                      # 원본이 그대로면 다시 만들지 않는다
    assert "doc0" in env.report()["excluded"]
    assert env.build(retry_truncated=True) == 0
    assert env.report()["excluded"] == {}
    assert env.data_reports()[-1]["retried_sources"] == ["manual-data/doc0.md"]
    assert "바뀌면 안 됨" not in (env.kb / "wiki" / "concepts" / "doc1.md").read_text(encoding="utf-8")


# ---- 분류 (§4.4) ----

def test_only_new_pages_are_classified_and_existing_entries_are_preserved(env):
    env.add_docs(1)
    before = (env.kb / "meta" / "page-modules.yaml").read_text(encoding="utf-8")
    env.llm.answer = {"modules": ["RF", "없는모듈"], "features": ["feature-B", "없는기능"]}
    assert env.build() == 0
    after = (env.kb / "meta" / "page-modules.yaml").read_text(encoding="utf-8")
    assert after.startswith(before)
    assert yaml.safe_load(after) == {"feat-a-hld": {"modules": ["L1/TX"], "features": ["feature-A"]},
                                     "doc0": {"modules": ["RF"], "features": ["feature-B"]}}
    assert len(env.llm.prompts) == 1 and "L1/TX" in env.llm.prompts[0] and "doc0" in env.llm.prompts[0]


def test_empty_modules_become_unclassified_and_llm_failure_is_retried_later(env):
    env.add_docs(1)
    env.llm = FakeLLM(error=LLMError("LLM 요청 실패: HTTP 500"))
    assert env.build() == 0                                             # 빌드는 계속
    assert "doc0" not in Meta.load(env.kb / "meta").page_modules
    assert env.data_reports()[-1]["classify_warnings"]
    env.llm = FakeLLM(answer={"modules": ["없는모듈"], "features": []})
    assert env.build() == 0
    assert Meta.load(env.kb / "meta").page_modules["doc0"]["modules"] == ["_unclassified"]
    assert "concepts/doc0.md" in (env.kb / "wiki-index" / "CP" / "index.md").read_text(encoding="utf-8")


def test_unparseable_classification_is_skipped(env):
    env.llm.chat = lambda messages: {"choices": [{"message": {"content": "모르겠습니다"}}]}
    env.add_docs(1)
    assert env.build() == 0
    assert "doc0" not in Meta.load(env.kb / "meta").page_modules


def test_appending_to_flow_style_file_does_not_corrupt_it(tmp_path):
    path = write(tmp_path, "page-modules.yaml", "{}\n")
    with pytest.raises(ValueError):
        classify._append(path, {"a": {"modules": ["RF"], "features": []}})
    assert path.read_text(encoding="utf-8") == "{}\n"


# ---- 계층 index (§4.5) ----

def test_index_tree_feature_matrix_and_uncovered_chapters(kb_data):
    write(kb_data, "raw-data/hld-srs-data/feat-a-hld.md", "# HLD\n\n## 온도 제한\n\n본문\n\n## 전력 표\n\n본문\n")
    write(kb_data, "meta/feature-checks/feature-A.yaml",
          '- {id: A-1, requirement: "온도 제한 확인", source: "hld-srs-data/feat-a-hld.md#온도 제한"}\n')
    valid = {"tx-power-control": "송신 전력 제어", "rf-calibration": "RF 보정"}
    files, uncovered, _ = index_builder.build_index(kb_data, valid, Meta.load(kb_data / "meta"))
    assert {"CP/index.md", "CP/overall/index.md", "CP/cross-cutting/소모전류/index.md", "CP/layers/L1/index.md",
            "CP/layers/L1/TX/index.md", "CP/layers/RF/index.md", "CP/features/index.md",
            "CP/features/feature-A.md", "CP/features/feature-B.md"} <= set(files)
    assert all(path.count("/") <= 4 for path in files)
    assert "(../../../../../wiki/concepts/tx-power-control.md)" in files["CP/layers/L1/TX/index.md"]
    assert "rf-calibration" in files["CP/layers/RF/index.md"]
    matrix = files["CP/features/index.md"]
    assert "| [feature-A](feature-A.md) | O | O | - |" in matrix
    assert "| [feature-B](feature-B.md) | - | - | O |" in matrix
    assert "## Y → Z\n- 추가: feature-B\n- 제외: feature-A" in matrix
    assert uncovered == {"feature-A": ["hld-srs-data/feat-a-hld.md#전력 표"]}
    feature = files["CP/features/feature-A.md"]
    assert "- A-1: 온도 제한 확인" in feature and "#전력 표" in feature and "tx-power-control" in feature
    assert not any("retired-page" in content for content in files.values())


def test_more_than_50_entries_is_reported(kb_data):
    meta = Meta(taxonomy={"CP": {"layers": ["RF"]}},
                page_modules={f"p{i}": {"modules": ["RF"]} for i in range(51)})
    _, _, warnings = index_builder.build_index(kb_data, {f"p{i}": "t" for i in range(51)}, meta)
    assert warnings == ["index 항목 50개 초과: CP/layers/RF/index.md: 51개"]


def test_taxonomy_ap_group_gets_its_own_index_tree_linked_from_cp(kb_data):
    taxonomy = {"CP": {"layers": ["RF"]}, "AP": {"overall": ["앱 개요"], "layers": ["RIL", "RIL/call"],
                                                  "cross-cutting": ["보안"]}}
    meta = Meta(taxonomy=taxonomy, page_modules={
        "rf-page": {"modules": ["RF"]}, "ap-page": {"modules": ["RIL"]}, "call-page": {"modules": ["RIL/call"]},
        "sec-page": {"modules": ["보안"]}, "overview-page": {"modules": ["앱 개요"]}})
    valid = {slug: slug for slug in meta.page_modules}
    files, _, _ = index_builder.build_index(kb_data, valid, meta)
    assert {"AP/index.md", "AP/overall/index.md", "AP/layers/RIL/index.md", "AP/layers/RIL/call/index.md",
            "AP/cross-cutting/보안/index.md"} <= set(files)
    assert "ap-page" in files["AP/layers/RIL/index.md"] and "call-page" in files["AP/layers/RIL/call/index.md"]
    assert "(../../../../../wiki/concepts/call-page.md)" in files["AP/layers/RIL/call/index.md"]
    assert "sec-page" in files["AP/cross-cutting/보안/index.md"] and "overview-page" in files["AP/overall/index.md"]
    assert "[AP](../AP/index.md)" in files["CP/index.md"]
    assert "(layers/RIL/index.md)" in files["AP/index.md"]
    indexed = "".join(files.values())
    assert all(slug in indexed for slug in valid)          # 어느 페이지도 index에서 사라지지 않는다
    assert "_unclassified" not in files["CP/index.md"]


def test_cp_only_taxonomy_output_has_no_extra_groups(kb_data):
    meta = Meta(taxonomy={"CP": {"layers": ["RF"]}}, page_modules={"p": {"modules": ["RF"]}})
    files, _, _ = index_builder.build_index(kb_data, {"p": "t"}, meta)
    assert not any(path.startswith("AP/") for path in files) and "그 밖의 분류" not in files["CP/index.md"]


def test_wiki_identifiers_are_compared_even_when_source_has_none(tmp_path):
    write(tmp_path, "sources/plain.md", "식별자 없는 본문\n")
    write(tmp_path, "wiki/concepts/plain.md",
          "---\ntitle: plain\nsources: [plain.md]\n---\nNV_HALLUCINATED_ID 를 쓴다\n")
    assert "원문에 없는 식별자: plain: nv_hallucinated_id" in checks.check_pages(tmp_path, [], 400, Meta()).warnings
    # 원문 파일이 하나도 없으면 비교하지 않는다
    write(tmp_path, "wiki/concepts/nosource.md", "---\ntitle: n\nsources: [none.md]\n---\nNV_SOME_ID\n")
    assert not [w for w in checks.check_pages(tmp_path, [], 400, Meta()).warnings if "nosource" in w]


def test_llm_note_fence_is_longer_than_backticks_in_log():
    log = "앞\n```c\ncode\n```\n````\n뒤"
    rows = [{"request_id": "r1", "correction_type": "general", "correction": "정정", "symptom": "증상",
             "log_text": log}]
    writes, _ = clean.llm_note_changes(rows)
    (text,) = writes.values()
    assert f"\n`````\n{log}\n`````\n" in text
    plain = clean.llm_note_changes([{**rows[0], "log_text": "평범한 로그"}])[0]
    assert "\n```\n평범한 로그\n```\n" in next(iter(plain.values()))


def test_git_pull_and_push_use_askpass_only_when_token_is_set(repo, monkeypatch):
    for name in ("GIT_ASKPASS", "SSH_ASKPASS", "KB_GIT_USER", "KB_GIT_TOKEN"):
        monkeypatch.delenv(name, raising=False)  # 실행 환경에 이미 있는 값과 섞이지 않게
    seen = []
    real = subprocess.run

    def spy(args, **kwargs):
        seen.append((args, kwargs.get("env") or {}))
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    secrets = {"GIT_USER": "git-user", "GIT_TOKEN": "git-token-SECRET"}
    authed = build.Git(repo.kb, secrets)
    authed.pull()
    authed.push()
    remote_calls = [(a, e) for a, e in seen if any(x in a for x in ("pull", "push"))]
    assert len(remote_calls) == 2
    for args, environment in remote_calls:
        assert "GIT_ASKPASS" in environment and environment["KB_GIT_TOKEN"] == "git-token-SECRET"
        assert environment["KB_GIT_USER"] == "git-user" and environment["GIT_TERMINAL_PROMPT"] == "0"
        assert "git-token-SECRET" not in " ".join(args) and "credential.helper=" in args
    seen.clear()
    plain = build.Git(repo.kb)
    plain.pull()
    plain.push()
    assert seen and not any("GIT_ASKPASS" in e or "KB_GIT_TOKEN" in e for _, e in seen)


def test_build_reads_git_credentials_and_masks_them(repo, monkeypatch):
    (repo.tmp / ".env").write_text("LLM_API_KEY=llm-key-SECRET\nGIT_USER=git-user-X\nGIT_TOKEN=git-token-SECRET\n")
    assert set(build.SECRET_KEYS) >= {"LLM_API_KEY", "GIT_USER", "GIT_TOKEN"}
    environments = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: (environments.append((args, kw.get("env") or {})),
                                                               real(args, **kw))[1])
    assert repo.build(skip_git=False) == 0
    assert any("GIT_ASKPASS" in e for a, e in environments if "pull" in a or "push" in a)
    assert "git-token-SECRET" not in "".join(p.read_text(encoding="utf-8") for p in (repo.data / "reports").glob("*"))


# ---- 색인·보고서·잠금 ----

def test_build_without_git_writes_index_and_reports_and_keeps_30(env):
    reports = env.data / "reports"
    for i in range(35):
        write(reports, f"build-20000101-000000-{i:06d}.json", "{}")
    assert env.build() == 0
    assert len(list(reports.glob("build-*.json"))) == 30
    assert env.data_reports()[-1]["status"] == "ok"
    assert env.search("NV_UNKNOWN_X") == [] and env.search("온도 제한")[0]["page"] == HLD
    for key in ("started_at", "status", "committed", "compile_warnings"):
        assert key not in env.report()


def test_skip_compile_runs_lint_but_not_compile(env):
    assert env.build(skip_compile=True) == 0
    assert env.wiki.calls == ["lint"]


def test_second_build_does_not_start_while_one_is_running(env):
    with file_lock(env.data / "build.lock"):
        assert env.build() == 1
    assert env.wiki.calls == []


def test_index_lock_timeout_fails_but_keeps_commit_for_next_build(repo):
    with file_lock(repo.data / "index.lock"):
        assert repo.build(skip_git=False, index_lock_timeout=0.3) == 1
    assert "nightly build" in git(repo.kb, "log", "-1", "--format=%s")
    assert head(repo.remote) != head(repo.kb)
    assert repo.build(skip_git=False) == 0
    assert head(repo.remote) == head(repo.kb) and repo.search("온도 제한")


# ---- Git (§4 0단계, §4.6) ----

def test_one_commit_with_only_generated_and_server_paths_then_no_commit(repo):
    env = repo
    write(env.kb, "raw-data/llm-notes/note-x.md", "남아 있던 서버 노트\n")
    before = head(env.kb)
    assert env.build(skip_git=False) == 0
    assert head(env.remote) == head(env.kb)
    log = git(env.kb, "log", "--format=%s", f"{before}..HEAD").splitlines()
    assert len(log) == 2 and log[0].startswith("chore(wiki): nightly build [kb-server:")
    # 남아 있던 서버 변경은 먼저 별도 commit, 빌드 결과는 한 commit
    assert git(env.kb, "show", "--name-only", "--format=", "HEAD~1").split() == ["raw-data/llm-notes/note-x.md"]
    files = git(env.kb, "show", "--name-only", "--format=", "HEAD").split()
    allowed = ("sources/", "wiki/", "wiki-index/", "meta/page-modules.yaml", "raw-data/llm-notes/",
               ".llmwiki/state.json")
    assert files and all(f.startswith(allowed) for f in files)
    assert {".llmwiki/state.json", "wiki-index/_report.json"} <= set(files)
    assert git(env.kb, "status", "--porcelain") == ""

    second = head(env.kb)
    assert env.build(skip_git=False) == 0
    assert head(env.kb) == second and head(env.remote) == second
    assert env.data_reports()[-1]["committed"] is False


def test_new_llm_note_and_classification_are_in_the_build_commit(repo):
    env = repo
    env.add_docs(1)
    git(env.kb, "add", "-A")
    git(env.kb, "commit", "-q", "-m", "docs")
    env.data.mkdir()
    connection = init_cases_db(env.data / "cases.db")
    with connection:
        connection.execute("INSERT INTO log_analyses(request_id, correction, correction_type)"
                           " VALUES ('r1', '일반 지식', 'general')")
    connection.close()
    assert env.build(skip_git=False) == 0
    files = git(env.kb, "show", "--name-only", "--format=", "HEAD").split()
    assert "meta/page-modules.yaml" in files
    assert any(f.startswith("raw-data/llm-notes/note-r1-") for f in files)


def test_human_push_is_pulled_before_building(repo):
    env = repo
    human_push(env, "raw-data/manual-data/pushed.md", "# pushed\n\nPUSHED_BY_HUMAN 내용\n")
    assert env.build(skip_git=False) == 0
    assert (env.kb / "sources" / "manual-data" / "pushed.md").is_file()
    assert head(env.remote) == head(env.kb)


@pytest.mark.parametrize("relative", ["raw-data/manual-data/draft.md", "meta/taxonomy.yaml"])
def test_uncommitted_human_change_aborts_without_touching_it(repo, relative):
    env = repo
    path = write(env.kb, relative, "# 작성 중\n")
    before = head(env.kb)
    assert env.build(skip_git=False) == 1
    assert path.read_text(encoding="utf-8") == "# 작성 중\n"
    assert head(env.kb) == before and env.wiki.calls == []
    assert relative in env.data_reports()[-1]["error"]


def test_hand_edits_in_generated_paths_are_restored(repo):
    env = repo
    assert env.build(skip_git=False) == 0
    page = env.kb / "wiki" / "concepts" / "feat-a-hld.md"
    original = page.read_text(encoding="utf-8")
    page.write_text("손으로 고침", encoding="utf-8")
    stray = write(env.kb, "sources/stray.md", "남은 파일")
    assert env.build(skip_git=False) == 0
    assert page.read_text(encoding="utf-8") == original and not stray.exists()


def assert_generated_paths_restored(env, commit):
    assert head(env.kb) == commit and head(env.remote) == commit
    assert git(env.kb, "status", "--porcelain", "--", *build.AUTO_PATHS) == ""


def test_compile_failure_restores_generated_paths_only(repo):
    env = repo
    assert env.build(skip_git=False) == 0
    commit = head(env.kb)
    human_push(env, "raw-data/manual-data/new.md", "새 문서\n")
    env.wiki.compile_exit, env.wiki.output = 1, "compile crashed"
    env.data.joinpath("search.db").unlink()
    assert env.build(skip_git=False) == 1
    assert git(env.kb, "status", "--porcelain", "--", *build.AUTO_PATHS) == ""
    assert not (env.kb / "sources" / "manual-data" / "new.md").exists()
    assert (env.kb / "raw-data" / "manual-data" / "new.md").is_file()     # 사람 경로는 그대로
    assert head(env.kb) == head(env.remote) != commit                       # pull만 반영, 빌드 commit 없음
    assert not (env.data / "search.db").exists()
    assert "compile crashed" in env.data_reports()[-1]["error"]


def test_drop_abort_also_aborts_next_run_until_accepted(repo):
    env = repo
    env.add_docs(9)
    git(env.kb, "add", "-A")
    git(env.kb, "commit", "-q", "-m", "docs")
    git(env.kb, "push", "-q")
    assert env.build(skip_git=False) == 0
    assert env.report()["valid_page_count"] == 10
    for i in range(5):
        git(env.kb, "rm", "-q", f"raw-data/manual-data/doc{i}.md")
    git(env.kb, "commit", "-q", "-m", "remove")
    git(env.kb, "push", "-q")
    commit = head(env.kb)
    for _ in range(2):
        assert env.build(skip_git=False) == 1
        assert_generated_paths_restored(env, commit)
        report = env.data_reports()[-1]
        assert report["status"] == "aborted" and report["previous_valid_page_count"] == 10
        assert report["valid_page_count"] == 5 and report["removal_log"] == []
    assert env.report()["valid_page_count"] == 10
    assert env.build(skip_git=False, accept_drop=True) == 0
    assert env.report()["valid_page_count"] == 5 and head(env.remote) == head(env.kb) != commit


def test_drop_abort_without_git_keeps_previous_report(env):
    env.add_docs(9)
    assert env.build() == 0
    for i in range(5):
        (env.kb / "raw-data" / "manual-data" / f"doc{i}.md").unlink()
    assert env.build() == 1
    assert env.build() == 1
    assert env.report()["valid_page_count"] == 10


def test_rejected_push_is_retried_after_pull(repo):
    env = repo
    original = env.wiki.compile

    def compile_while_human_pushes(kb):
        human_push(env, "raw-data/manual-data/late.md", "빌드 중 push\n")
        return original(kb)

    env.wiki.compile = compile_while_human_pushes
    assert env.build(skip_git=False) == 0
    assert head(env.remote) == head(env.kb)
    subjects = git(env.kb, "log", "-2", "--format=%s").splitlines()
    assert subjects[0].startswith("chore(wiki)") and subjects[1] == "human edit"


def test_push_that_keeps_failing_exits_1(repo):
    hook = write(repo.remote, "hooks/pre-receive", "#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert repo.build(skip_git=False) == 1
    assert "push" in repo.data_reports()[-1]["error"]


def test_pull_conflict_aborts_rebase(repo):
    env = repo
    human_push(env, "wiki-rules.md", "사람 쪽 변경\n")
    write(env.kb, "wiki-rules.md", "서버 쪽 변경\n")
    git(env.kb, "commit", "-q", "-am", "local")
    assert env.build(skip_git=False) == 1
    assert "rebase" not in git(env.kb, "status")
    assert (env.kb / "wiki-rules.md").read_text(encoding="utf-8") == "서버 쪽 변경\n"


# ---- --dry-run ----

def test_dry_run_changes_no_file_and_calls_no_llm(repo, monkeypatch, capsys):
    env = repo
    assert env.build(skip_git=False) == 0
    env.add_docs(1)
    env.data.joinpath("cases.db").unlink(missing_ok=True)
    connection = init_cases_db(env.data / "cases.db")     # 연결을 열어 둔 채(WAL에만 있는 행)
    with connection:
        connection.execute("INSERT INTO log_analyses(request_id, correction, correction_type)"
                           " VALUES ('r1', '일반 지식', 'general')")
    before = hashes(env.kb, env.data)
    calls = []

    def lint_only(args, cwd, environment):
        calls.append((args[1], cwd))
        write(cwd, ".llmwiki/last-lint.json", "{}")           # 실제 lint가 쓰는 파일
        return env.wiki(args, cwd, environment)

    monkeypatch.setattr(compiler, "run_process", lint_only)
    monkeypatch.setattr(build, "LLMClient", lambda *a: pytest.fail("dry-run은 LLM을 만들지 않는다"))
    assert build.main(["--config", str(env.config_path), "--dry-run"]) == 0
    assert hashes(env.kb, env.data) == before
    connection.close()
    assert [name for name, _ in calls] == ["lint"] and calls[0][1] != env.kb
    result = json.loads(capsys.readouterr().out)
    note = f"llm-notes/note-r1-{hashlib.sha256(b'r1').hexdigest()[:8]}.md"
    assert result["sources"]["added"] == [note, "manual-data/doc0.md"]
    assert result["sources"]["deleted"] == [] and result["valid_page_count"] == 1
