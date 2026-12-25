"""raw-sync 시험 (plan/sw-지식베이스-mcp-raw-sync-spec-v02.md §9). 원본·origin은 tmp_path의 로컬 git repo, 네트워크 없음."""
import json
import os
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest

from collector import raw_sync
from common.config import load_config
from common.lock import file_lock
from scripts.init_kb_data import init_kb_data
from tests.conftest import example_config

NOTE = "raw-data/manual-data/h.md"


@pytest.fixture(autouse=True)
def clean_git_env(monkeypatch, tmp_path):
    """전역 git 설정이 없는 환경으로 만든다(author는 raw-sync가 스스로 지정해야 한다)."""
    for key in list(os.environ):
        if key.startswith(("GIT_AUTHOR", "GIT_COMMITTER", "KB_GIT", "GIT_CONFIG_")) or key in ("GIT_ASKPASS", "SSH_ASKPASS", "EMAIL"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def git(cwd, *args, input=None, check=True):
    done = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t.t", *args],
                          capture_output=True, input=input)
    if check:
        assert done.returncode == 0, done.stderr.decode()
    return done.stdout


def init_source(path, branch="main"):
    git(path.parent, "init", "-q", "-b", branch, str(path)) if path.parent.exists() else None
    git(path, "config", "uploadpack.allowFilter", "true")      # 부분 clone을 허용


def put(root, files):
    for name, data in files.items():
        path = root / name
        if data is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())


class Env:
    """원본 repo(src), kb-data origin(origin.git), 서버 kb-data, 설정."""

    def __init__(self, tmp_path, config_file, capsys):
        self.tmp, self.capsys, self.config_file = tmp_path, capsys, config_file
        tmp_path.mkdir(exist_ok=True)
        self.src = tmp_path / "src"
        self.src.mkdir()
        init_source(self.src)
        self.origin = tmp_path / "origin.git"
        git(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.kb = tmp_path / "kb-data"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.kb))
        git(self.kb, "config", "user.name", "server")                  # 서버 kb-data(빌드)는 자기 author를 가진다
        git(self.kb, "config", "user.email", "server@t.t")
        (self.kb / ".gitattributes").write_text("* -text\n")
        put(self.kb, {NOTE: "사람 문서\n"})
        git(self.kb, "add", "-A")
        git(self.kb, "commit", "-qm", "init")
        git(self.kb, "push", "-q", "-u", "origin", "main")
        self.data = tmp_path / "data"
        self.entries = [self.entry()]
        self.write_config()

    def entry(self, name="l1-data", repo=None, **fields):
        return {"name": name, "repo": repo or f"file://{self.src}", "branch": "main", "paths": ["data"], **fields}

    def write_config(self):
        data = example_config()
        data["paths"] = {"kb_data": "kb-data", "data": "data", "mirrors": "mirrors"}
        data["backup"]["target_dir"] = str(self.tmp / "backup")
        data["raw_sync"] = self.entries
        self.cfg = self.config_file(data)
        return self.cfg

    def commit_src(self, files, message="c", repo=None):
        root = repo or self.src
        put(root, files)
        git(root, "add", "-A")
        git(root, "commit", "-q", "--allow-empty", "-m", message)
        return git(root, "rev-parse", "HEAD").decode().strip()

    def run(self, *args):
        self.capsys.readouterr()
        code = raw_sync.main(["--config", str(self.cfg), *args])
        captured = self.capsys.readouterr()
        return code, captured.out + captured.err

    def once(self, *args):
        return self.run("--once", *args)

    def ctx(self):
        config = load_config(self.cfg)
        return raw_sync.Ctx(config, {})

    @property
    def clone(self):
        return self.data / "raw-sync" / "kb-data"

    def origin_files(self, prefix="raw-data/l1-data/"):
        names = git(self.origin, "ls-tree", "-r", "-z", "--name-only", "HEAD").split(b"\0")
        return {n.decode()[len(prefix):]: git(self.origin, "cat-file", "blob", f"HEAD:{n.decode()}")
                for n in names if n and n.decode().startswith(prefix)}

    def origin_commits(self):
        return int(git(self.origin, "rev-list", "--count", "HEAD"))

    def subject(self, rev="HEAD"):
        return git(self.origin, "log", "-1", "--format=%B", rev).decode()


@pytest.fixture
def env(tmp_path, config_file, capsys):
    return Env(tmp_path, config_file, capsys)


def doc_files(**more):
    return {"data/a.md": "A\n", "data/sub/b.md": "B\n", "other/x.md": "X\n", "skill/s.md": "S\n", "root.md": "R\n", **more}


# ---- 첫 동기화·변경·삭제 ----

def test_first_sync_adds_files_state_and_one_commit(env):
    sha = env.commit_src(doc_files())
    before = env.origin_commits()
    code, out = env.once()
    assert code == 0, out
    files = env.origin_files()
    assert set(files) == {"data/a.md", "data/sub/b.md", ".raw-sync.json"}      # paths 밖 파일은 가져오지 않는다
    assert env.origin_commits() == before + 1
    message = env.subject()
    assert message.startswith(f"chore(raw): sync l1-data@{sha[:7]}")
    assert "l1-data: 추가 2, 변경 0, 삭제 0" in message
    assert git(env.origin, "log", "-1", "--format=%an <%ae>").decode().strip() == "kb-raw-sync <kb-raw-sync@localhost>"
    state = json.loads(files[".raw-sync.json"])
    assert state["sha"] == sha and state["version"] == 1 and set(state["files"]) == {"data/a.md", "data/sub/b.md"}
    assert state["trees"].keys() == {"data"}
    assert git(env.origin, "cat-file", "blob", f"HEAD:{NOTE}") == "사람 문서\n".encode()   # 사람 폴더는 그대로


def test_changes_and_deletions_are_applied_and_empty_folders_removed(env):
    env.commit_src(doc_files())
    env.once()
    env.commit_src({"data/a.md": "A2\n", "data/c.md": "C\n", "data/sub/b.md": None, "data/new/d.md": "D\n"})
    code, out = env.once()
    assert code == 0, out
    files = env.origin_files()
    assert set(files) == {"data/a.md", "data/c.md", "data/new/d.md", ".raw-sync.json"}
    assert files["data/a.md"] == b"A2\n"
    assert not (env.clone / "raw-data/l1-data/data/sub").exists()               # 빈 폴더 정리
    assert "추가 2, 변경 1, 삭제 1" in env.subject()


def test_unchanged_run_and_unrelated_commit_make_no_commit(env):
    env.commit_src(doc_files())
    env.once()
    before = env.origin_commits()
    state = env.origin_files()[".raw-sync.json"]
    assert env.once()[0] == 0
    env.commit_src({"other/y.md": "paths 밖 변경\n"})                             # sha만 바뀐다
    assert env.once()[0] == 0
    assert env.origin_commits() == before
    assert env.origin_files()[".raw-sync.json"] == state


def test_hand_edits_symlinks_and_extra_files_are_repaired(env, tmp_path):
    env.commit_src(doc_files())
    env.once()
    ctx = env.ctx()
    root = env.clone / "raw-data/l1-data"
    outside = tmp_path / "outside.txt"
    outside.write_text("원래\n")
    (root / "data/a.md").unlink()
    (root / "data/a.md").symlink_to(outside)                                      # symlink 위에 쓰면 밖이 바뀐다
    (root / "data/extra.md").write_text("손으로 추가\n")
    (root / "data/sub/b.md").write_text("손으로 고침\n")
    (root / "data/link-dir").symlink_to(tmp_path)
    result = raw_sync.sync_item(ctx, ctx.entries["l1-data"])                      # 건너뛰지 않고 복구한다
    assert result.status == "changed"
    assert outside.read_text() == "원래\n"
    assert not (root / "data/a.md").is_symlink() and (root / "data/a.md").read_bytes() == b"A\n"
    assert (root / "data/sub/b.md").read_bytes() == b"B\n"
    assert not (root / "data/extra.md").exists() and not os.path.lexists(root / "data/link-dir")


def test_changing_only_path_order_does_not_resync(env):
    env.commit_src({**doc_files(), "docs/e.md": "E\n"})
    env.entries = [env.entry(paths=["data", "docs"])]
    env.write_config()
    env.once()
    before = env.origin_commits()
    env.entries = [env.entry(paths=["docs", "data"])]
    env.write_config()
    assert env.once()[0] == 0 and env.origin_commits() == before


def test_config_only_change_updates_state_with_one_empty_commit(env):
    env.commit_src(doc_files())
    env.once()
    before = env.origin_commits()
    env.entries = [env.entry(exclude=["*.nothing"])]
    env.write_config()
    assert env.once()[0] == 0
    assert env.origin_commits() == before + 1
    assert "추가 0, 변경 0, 삭제 0" in env.subject()
    assert json.loads(env.origin_files()[".raw-sync.json"])["exclude"] == ["*.nothing"]
    assert env.once()[0] == 0 and env.origin_commits() == before + 1              # 다음 실행은 건너뜀


def test_multiple_paths_keep_original_paths_and_shrinking_deletes(env):
    env.commit_src({**doc_files(), "docs/e.md": "E\n"})
    env.entries = [env.entry(paths=["data", "docs"])]
    env.write_config()
    env.once()
    assert {"data/a.md", "docs/e.md"} <= set(env.origin_files())
    env.entries = [env.entry(paths=["data"])]
    env.write_config()
    env.once()
    files = env.origin_files()
    assert "docs/e.md" not in files and "data/a.md" in files


# ---- include/exclude, 파일 종류, 인코딩 ----

def test_include_exclude_matching_rules(env):
    env.commit_src({"data/a.md": "a", "data/b.tmp.md": "b", "data/draft/c.md": "c", "data/n.txt": "n",
                    "data/sub/d.md": "d", "data/sub/deep/e.md": "e", "data/x.log.md": "x"})
    env.entries = [env.entry(include=["*.md", "*.tmp.md"], exclude=["*.tmp.md", "**/draft/**", "data/sub/*.md"])]
    env.write_config()
    assert env.once()[0] == 0
    # 파일 이름만(`*.tmp.md`), 어느 깊이든(`**/draft/**`), 전체 경로 한 폴더(`data/sub/*.md`)는 deep을 막지 않는다
    assert set(env.origin_files()) == {"data/a.md", "data/sub/deep/e.md", "data/x.log.md", ".raw-sync.json"}
    env.entries = [env.entry()]                                                   # exclude 변경은 재동기화
    env.write_config()
    env.once()
    assert {"data/b.tmp.md", "data/draft/c.md", "data/sub/d.md"} <= set(env.origin_files()) \
        and "data/n.txt" not in env.origin_files()


def test_symlinks_submodules_and_nfd_names(env):
    nfd = unicodedata.normalize("NFD", "한글") + ".md"
    env.commit_src({"data/a.md": "A\n", f"data/{nfd}": "한글\n"})
    os.symlink("a.md", env.src / "data/link.md")
    git(env.src, "update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},data/sm")
    git(env.src, "add", "-A")
    git(env.src, "commit", "-qm", "special")
    assert env.once()[0] == 0
    names = set(env.origin_files())
    assert names == {"data/a.md", f"data/{unicodedata.normalize('NFC', '한글')}.md", ".raw-sync.json"}


def test_nfc_collision_fails_the_item_but_ignored_files_do_not(env):
    nfc = unicodedata.normalize("NFC", "문")
    nfd = unicodedata.normalize("NFD", "문")
    env.commit_src({"data/a.md": "A\n", f"data/{nfc}.png": b"1", f"data/{nfd}.png": b"2"})
    assert env.once()[0] == 0                                                     # include 밖은 충돌로 보지 않는다
    env.commit_src({f"data/{nfc}.md": "1\n", f"data/{nfd}.md": "2\n"})
    before = env.origin_commits()
    code, out = env.once()
    assert code == 1 and "이름이 같은 파일" in out and env.origin_commits() == before


def test_non_utf8_md_is_skipped_with_warning_and_bom_is_kept(env):
    bom = b"\xef\xbb\xbfhello\n"
    env.commit_src({"data/ok.md": "ok\n", "data/bad.md": b"\xb0\xa1\n", "data/bom.md": bom, "data/gone.md": "g\n"})
    code, out = env.once()
    assert code == 0 and "UTF-8이 아님: data/bad.md" in out
    files = env.origin_files()
    assert "data/bad.md" not in files and files["data/bom.md"] == bom
    env.commit_src({"data/gone.md": b"\xb0\xa1\n"})                               # 이미 있던 파일이 non-UTF-8이 되면 삭제
    env.once()
    assert "data/gone.md" not in env.origin_files()


def test_non_utf8_file_name_is_skipped_with_warning(env):
    env.commit_src({"data/ok.md": "ok\n"})
    with open(os.path.join(bytes(env.src), b"data/\xb0\xa1.md"), "wb") as handle:
        handle.write(b"x\n")
    git(env.src, "add", "-A")
    git(env.src, "commit", "-qm", "name")
    code, out = env.once()
    assert code == 0 and "UTF-8이 아닌 파일명" in out
    assert set(env.origin_files()) == {"data/ok.md", ".raw-sync.json"}


def test_bytes_are_the_stored_bytes_not_the_checkout_bytes(env, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.autocrlf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    env.commit_src({".gitattributes": "*.md text eol=crlf\n", "data/a.md": b"a\nb\n"})
    assert env.once()[0] == 0
    assert env.origin_files()["data/a.md"] == b"a\nb\n"                            # 작업 트리라면 a\r\nb\r\n
    before = env.origin_commits()
    assert env.once()[0] == 0 and env.origin_commits() == before


class Recorder:
    """raw-sync가 띄우는 git 명령(cmd, env)을 기록한다."""

    def __init__(self, monkeypatch):
        self.calls = []
        real = subprocess.Popen

        def popen(command, *args, **kwargs):
            if "core.quotePath=false" in command and "-C" in command:
                self.calls.append((list(command), kwargs.get("env") or {}))
            return real(command, *args, **kwargs)
        monkeypatch.setattr(subprocess, "Popen", popen)

    def verbs(self, verb, cwd_part=None):
        found = []
        for command, env in self.calls:
            args = command[command.index("core.quotePath=false") + 1:]
            args = [a for a in args if not a.startswith("http.low") and a not in ("-c",) and not a.startswith(("credential.", "http.follow"))]
            if args and args[0] == verb and (cwd_part is None or cwd_part in command[2]):
                found.append((command, env))
        return found


def test_blobs_are_prefetched_once_and_read_offline(env, monkeypatch):
    env.commit_src({f"data/f{i}.md": f"{i}\n" for i in range(6)})
    rec = Recorder(monkeypatch)
    assert env.once()[0] == 0
    stdin_fetches = [c for c, _ in rec.verbs("fetch", "repos") if "--stdin" in c]
    assert len(stdin_fetches) == 1                                                 # 파일마다 원격 왕복이 아니다
    for forbidden in ("checkout", "reset", "sparse-checkout"):
        assert not rec.verbs(forbidden, "repos")                                  # 작업 트리를 쓰지 않는다
    cache = env.data / "raw-sync/repos/l1-data"
    assert not (cache / "data").exists()
    src_off = env.tmp / "src-off"
    env.src.rename(src_off)
    out = git(cache, "cat-file", "blob", "refs/remotes/origin/main:data/f3.md")      # 원본이 없어도 읽힌다
    assert out == b"3\n"
    src_off.rename(env.src)


# ---- 안전장치 ----

def test_empty_set_is_blocked_until_accepted_per_entry(env):
    env.commit_src({**doc_files(), "docs/e.md": "E\n"})
    env.entries = [env.entry(), env.entry("rf-data", paths=["docs"])]
    env.write_config()
    assert env.once()[0] == 0
    env.commit_src({"data/a.md": None, "data/sub/b.md": None, "docs/e.md": None, "data/keep.txt": "k", "docs/keep.txt": "k"})
    code, out = env.once()
    assert code == 1 and "--accept-empty l1-data" in out and "--accept-empty rf-data" in out
    assert "data/a.md" in env.origin_files() and "docs/e.md" in env.origin_files("raw-data/rf-data/")
    code, out = env.once("--accept-empty", "l1-data")
    assert code == 1                                                              # rf-data는 아직 막혀 있다
    assert "data/a.md" not in env.origin_files() and "docs/e.md" in env.origin_files("raw-data/rf-data/")
    assert env.once("--accept-empty", "rf-data")[0] == 0
    assert "docs/e.md" not in env.origin_files("raw-data/rf-data/")


def test_first_sync_with_no_files_only_warns(env):
    env.commit_src({"data/n.txt": "n\n"})
    code, out = env.once()
    assert code == 0 and "가져올 파일이 없음" in out
    assert not env.origin_files()


def corrupt_state(env):
    git(env.kb, "pull", "-q", "--rebase")
    put(env.kb, {"raw-data/l1-data/.raw-sync.json": "{깨짐"})
    git(env.kb, "add", "-A")
    git(env.kb, "commit", "-qm", "corrupt")
    git(env.kb, "push", "-q")


def test_corrupt_state_file_is_resynced_and_empty_guard_still_works(env):
    env.commit_src(doc_files())
    env.once()
    corrupt_state(env)
    before = env.origin_files()
    code, out = env.once()
    assert code == 0 and "손상" in out
    after = env.origin_files()
    assert {k: v for k, v in after.items() if k != ".raw-sync.json"} == {k: v for k, v in before.items() if k != ".raw-sync.json"}
    assert json.loads(after[".raw-sync.json"])["version"] == 1
    corrupt_state(env)
    env.commit_src({"data/a.md": None, "data/sub/b.md": None, "data/keep.txt": "k"})
    code, out = env.once()
    assert code == 1 and "--accept-empty" in out                                   # 상태 파일이 깨져도 실제 파일 수로 막는다


def test_paths_must_be_existing_folders_and_accept_empty_cannot_skip_it(env):
    env.commit_src(doc_files())
    for paths, text in ((["data/a.md"], "폴더가 아님"), (["nope"], "원본에 없는 폴더")):
        env.entries = [env.entry(paths=paths)]
        env.write_config()
        for extra in ((), ("--accept-empty", "l1-data")):
            code, out = env.once(*extra)
            assert code == 1 and text in out
    assert not env.origin_files()


def test_file_folder_swap_and_symlink_safety(env):
    env.commit_src({"data/x.md": "파일\n", "data/a.md": "A\n"})
    env.once()
    env.commit_src({"data/x.md": None, "data/x.md/b.md": "폴더 안\n"})
    code, out = env.once()
    assert code == 0, out
    assert set(env.origin_files()) == {"data/x.md/b.md", "data/a.md", ".raw-sync.json"}
    shutil.rmtree(env.src / "data/x.md")
    env.commit_src({"data/x.md": "다시 파일\n"})
    assert env.once()[0] == 0
    assert env.origin_files()["data/x.md"] == "다시 파일\n".encode()


# ---- 롤백, 이름 충돌, 오류 격리 ----

def test_first_sync_failure_rolls_back_without_blocking_other_entries(env, monkeypatch):
    env.commit_src({**doc_files(), "data/boom.md": "boom\n", "docs/e.md": "E\n"})
    env.entries = [env.entry(), env.entry("rf-data", paths=["docs"])]
    env.write_config()
    real = raw_sync.write_file

    def flaky(path, data):
        if path.name == "boom.md":
            raise OSError("쓰기 오류 주입")
        real(path, data)
    monkeypatch.setattr(raw_sync, "write_file", flaky)
    code, out = env.once()
    assert code == 1 and "쓰기 오류 주입" in out and "pathspec" not in out
    assert not env.origin_files() and "docs/e.md" in env.origin_files("raw-data/rf-data/")
    assert not (env.clone / "raw-data/l1-data").exists()
    monkeypatch.setattr(raw_sync, "write_file", real)
    assert env.once()[0] == 0 and "data/boom.md" in env.origin_files()


def test_existing_folder_failure_restores_head_state(env, monkeypatch):
    env.commit_src(doc_files())
    env.once()
    env.commit_src({"data/a.md": "A2\n", "data/sub/b.md": None, "data/c.md": "C\n", "data/z.md": "Z\n"})
    real = raw_sync.write_file

    def flaky(path, data):
        if path.name == "z.md":
            raise OSError("쓰기 오류 주입")
        real(path, data)
    monkeypatch.setattr(raw_sync, "write_file", flaky)
    assert env.once()[0] == 1
    assert git(env.clone, "status", "--porcelain").decode() == ""
    assert (env.clone / "raw-data/l1-data/data/sub/b.md").read_bytes() == b"B\n"
    assert (env.clone / "raw-data/l1-data/data/a.md").read_bytes() == b"A\n"
    assert not (env.clone / "raw-data/l1-data/data/c.md").exists()


def test_name_collision_with_a_human_folder_is_rejected(env):
    env.commit_src({**doc_files(), "docs/e.md": "E\n"})
    put(env.kb, {"raw-data/l1-data/mine.md": "사람이 만든 폴더\n"})
    git(env.kb, "add", "-A")
    git(env.kb, "commit", "-qm", "human")
    git(env.kb, "push", "-q")
    env.entries = [env.entry(), env.entry("rf-data", paths=["docs"])]
    env.write_config()
    code, out = env.once()
    assert code == 1 and "사람 폴더" in out
    assert set(env.origin_files()) == {"mine.md"}
    assert "docs/e.md" in env.origin_files("raw-data/rf-data/")                  # 다른 항목은 계속된다


def test_failing_entry_does_not_stop_others(env):
    env.commit_src(doc_files())
    env.entries = [env.entry("bad-repo", repo=f"file://{env.tmp}/없는-repo"), env.entry()]
    env.write_config()
    code, out = env.once()
    assert code == 1 and "[bad-repo] 동기화 실패" in out
    assert "data/a.md" in env.origin_files()


# ---- config에서 지운 항목, --status, --prune ----

def test_removed_entry_keeps_folder_warns_and_prune_deletes_it(env):
    env.commit_src(doc_files())
    env.once()
    env.entries = []
    env.write_config()
    code, out = env.once()
    assert code == 0 and "config.yaml에 없는 raw-sync 폴더 raw-data/l1-data" in out
    assert "data/a.md" in env.origin_files()
    code, out = env.run("--status")
    assert code == 0 and "l1-data: config에 없음" in out
    before = env.origin_commits()
    assert env.run("--prune", "../meta")[0] == 1
    assert env.run("--prune", "manual-data")[0] == 1                               # 상태 파일 없는 사람 폴더
    assert git(env.origin, "cat-file", "blob", f"HEAD:{NOTE}")
    assert env.origin_commits() == before
    code, out = env.run("--prune", "l1-data")
    assert code == 0 and "--accept-drop" in out
    assert not env.origin_files() and env.subject().startswith("chore(raw): prune l1-data")
    assert not (env.data / "raw-sync/repos/l1-data").exists()
    assert git(env.origin, "cat-file", "blob", f"HEAD:{NOTE}")


def test_prune_refuses_entries_still_in_config_and_status_shows_unsynced(env):
    env.commit_src(doc_files())
    code, out = env.run("--status")
    assert code == 0 and "l1-data: 아직 동기화하지 않음" in out
    env.once()
    assert env.run("--prune", "l1-data")[0] == 1
    assert "data/a.md" in env.origin_files()
    code, out = env.run("--status")
    assert "l1-data: sha" in out and "파일 2개" in out


# ---- 캐시·kb-data clone 복구 ----

def test_repo_url_change_recreates_cache_and_branch_change_reuses_it(env):
    env.commit_src(doc_files())
    env.once()
    src2 = env.tmp / "src2"
    shutil.copytree(env.src, src2)
    env.commit_src({"data/a.md": "다른 repo\n"}, repo=src2)
    env.entries = [env.entry(repo=f"file://{src2}")]
    env.write_config()
    assert env.once()[0] == 0
    assert env.origin_files()["data/a.md"] == "다른 repo\n".encode()
    cache = env.data / "raw-sync/repos/l1-data"
    assert git(cache, "config", "remote.origin.url").decode().strip() == f"file://{src2}"
    git(src2, "checkout", "-q", "-b", "release")
    env.commit_src({"data/a.md": "release\n"}, repo=src2)
    git(src2, "checkout", "-q", "main")
    env.entries = [env.entry(repo=f"file://{src2}", branch="release")]
    env.write_config()
    assert env.once()[0] == 0 and env.origin_files()["data/a.md"] == b"release\n"


def test_force_push_is_followed(env):
    env.commit_src(doc_files())
    env.once()
    env.commit_src({"data/a.md": "나중\n"})
    env.once()
    git(env.src, "reset", "-q", "--hard", "HEAD~1")
    env.commit_src({"data/a.md": "다시 쓴 이력\n"})
    assert env.once()[0] == 0 and env.origin_files()["data/a.md"] == "다시 쓴 이력\n".encode()


def test_half_made_caches_are_recreated(env):
    env.commit_src(doc_files())
    (env.data / "raw-sync/repos/l1-data/.git").mkdir(parents=True)                 # 반쯤 만들어진 원본 캐시
    (env.clone / ".git").mkdir(parents=True)                                       # 반쯤 만들어진 kb-data clone
    code, out = env.once()
    assert code == 0, out
    assert "data/a.md" in env.origin_files()


def test_server_kb_data_detached_head_fails(env):
    env.commit_src(doc_files())
    git(env.kb, "checkout", "-q", "--detach")
    code, out = env.once()
    assert code == 1 and "detached HEAD" in out


def test_relative_origin_url_is_resolved_against_server_kb_data(env):
    env.commit_src(doc_files())
    git(env.kb, "remote", "set-url", "origin", "../origin.git")
    code, out = env.once()
    assert code == 0, out
    assert git(env.clone, "config", "remote.origin.url").decode().strip() == str(env.origin)


def test_origin_change_reclones_unless_unpushed_commits_exist(env):
    env.commit_src(doc_files())
    env.once()
    origin2 = env.tmp / "origin2.git"
    git(env.tmp, "clone", "-q", "--bare", str(env.origin), str(origin2))
    git(env.kb, "remote", "set-url", "origin", str(origin2))
    assert env.once()[0] == 0
    assert git(env.clone, "config", "remote.origin.url").decode().strip() == str(origin2)
    put(env.clone, {"local.txt": "미푸시\n"})
    git(env.clone, "add", "-A")
    git(env.clone, "commit", "-qm", "unpushed")
    git(env.kb, "remote", "set-url", "origin", str(env.origin))
    code, out = env.once()
    assert code == 1 and "미푸시 commit" in out
    assert (env.clone / "local.txt").exists()


# ---- push ----

def test_push_is_retried_after_rebase_and_happens_once(env, monkeypatch):
    env.commit_src(doc_files())
    env.once()
    env.commit_src({"data/a.md": "A2\n"})
    real, state = raw_sync.Git.remote, {"raced": False}

    def racing(self, cwd, *args, **kwargs):
        if args and args[0] == "push" and not state["raced"]:
            state["raced"] = True
            git(env.kb, "pull", "-q", "--rebase")
            put(env.kb, {"meta/other.txt": "서버가 먼저 push\n"})
            git(env.kb, "add", "-A")
            git(env.kb, "commit", "-qm", "server")
            git(env.kb, "push", "-q")
        return real(self, cwd, *args, **kwargs)
    monkeypatch.setattr(raw_sync.Git, "remote", racing)
    rec = Recorder(monkeypatch)
    code, out = env.once()
    assert code == 0, out
    assert env.origin_files()["data/a.md"] == b"A2\n"
    assert git(env.origin, "cat-file", "blob", "HEAD:meta/other.txt") == "서버가 먼저 push\n".encode()
    assert len([c for c, _ in rec.verbs("push")]) == 2                              # 거부 1 + 재시도 1(시작 때 선행 push 없음)


def test_single_push_per_run_and_leftover_commit_is_pushed_even_when_skipping(env):
    env.commit_src(doc_files())
    hook = env.origin / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho 거부 >&2\nexit 1\n")
    hook.chmod(0o755)
    before = env.origin_commits()
    code, out = env.once()
    assert code == 1 and "push 실패" in out and env.origin_commits() == before
    hook.unlink()
    code, out = env.once()                                                         # 모든 항목이 건너뜀이어도 남은 commit을 올린다
    assert code == 0 and env.origin_commits() == before + 1 and "data/a.md" in env.origin_files()


def test_rebase_conflict_aborts_and_recovers_after_clone_removal(env):
    env.commit_src(doc_files())
    env.once()
    put(env.clone, {"raw-data/l1-data/data/a.md": "로컬\n"})
    git(env.clone, "commit", "-qam", "local")
    git(env.kb, "pull", "-q", "--rebase")
    put(env.kb, {"raw-data/l1-data/data/a.md": "사람이 고침\n"})
    git(env.kb, "commit", "-qam", "human")
    git(env.kb, "push", "-q")
    for _ in range(2):
        code, out = env.once()
        assert code == 1 and "pull --rebase 실패" in out
        assert not (env.clone / ".git/rebase-merge").exists() and not (env.clone / ".git/rebase-apply").exists()
    shutil.rmtree(env.clone)                                                       # 복구 절차
    code, out = env.once()
    assert code == 0, out
    assert env.origin_files()["data/a.md"] == b"A\n"                               # 원본 내용으로 다시 맞춘다


# ---- dry-run, 잠금 ----

def test_dry_run_lists_changes_without_touching_anything(env):
    env.commit_src(doc_files())
    env.once()
    put(env.clone, {"local.txt": "미푸시\n"})
    git(env.clone, "add", "-A")
    git(env.clone, "commit", "-qm", "unpushed")
    env.commit_src({"data/a.md": "A2\n", "data/new.md": "N\n", "data/sub/b.md": None})
    snapshot = (git(env.clone, "rev-parse", "HEAD"), git(env.clone, "status", "--porcelain"), env.origin_commits(),
                (env.clone / "raw-data/l1-data/.raw-sync.json").read_bytes())
    code, out = env.once("--dry-run")
    assert code == 0, out
    assert "추가: data/new.md" in out and "변경: data/a.md" in out and "삭제: data/sub/b.md" in out and "미푸시" in out
    assert snapshot == (git(env.clone, "rev-parse", "HEAD"), git(env.clone, "status", "--porcelain"),
                        env.origin_commits(), (env.clone / "raw-data/l1-data/.raw-sync.json").read_bytes())
    assert env.origin_files()["data/a.md"] == b"A\n"                               # push하지 않았다


def test_dry_run_on_first_run_clones_cache_but_changes_no_data(env):
    env.commit_src(doc_files())
    before = env.origin_commits()
    code, out = env.once("--dry-run")
    assert code == 0 and "추가: data/a.md" in out
    assert env.origin_commits() == before and not (env.clone / "raw-data/l1-data").exists()


def test_dry_run_reports_empty_set_and_errors(env):
    env.commit_src(doc_files())
    env.once()
    env.commit_src({"data/a.md": None, "data/sub/b.md": None, "data/keep.txt": "k"})
    code, out = env.once("--dry-run")
    assert "삭제: data/a.md" not in out and "--accept-empty l1-data" in out and code == 1


def test_lock_held_means_exit_zero_and_no_change(env):
    env.commit_src(doc_files())
    before = env.origin_commits()
    with file_lock(env.data / "raw-sync.lock"):
        for args in (("--once",), ("--once", "--dry-run"), ("--prune", "l1-data")):
            code, out = env.run(*args)
            assert code == 0 and "다른 raw-sync가 실행 중" in out
    assert env.origin_commits() == before and not env.clone.exists()


# ---- --check, 옵션, 빈 설정 ----

def test_check_distinguishes_missing_branch_suffix_match_and_missing_repo(env):
    env.commit_src(doc_files())
    only_feature = env.tmp / "only-feature"
    only_feature.mkdir()
    init_source(only_feature, "feature/main")
    env.commit_src({"data/a.md": "A\n"}, repo=only_feature)
    env.entries = [env.entry(), env.entry("no-branch", branch="nope"),
                   env.entry("suffix", repo=f"file://{only_feature}"), env.entry("no-repo", repo=f"file://{env.tmp}/없음")]
    env.write_config()
    code, out = env.run("--check")
    assert code == 1
    assert "[l1-data] 접속 확인" in out and "kb-data origin 접속 확인: main" in out
    for name in ("no-branch", "suffix", "no-repo"):
        assert f"[{name}] 실패" in out
    assert not env.origin_files()                                                  # 아무것도 만들지 않는다


def test_check_warns_about_non_md_include_and_fails_on_detached_head(env):
    env.commit_src(doc_files())
    env.entries = [env.entry(include=["*.md", "*.txt"])]
    env.write_config()
    code, out = env.run("--check")
    assert code == 0 and "*.txt" in out and "경고" in out
    git(env.kb, "checkout", "-q", "--detach")
    code, out = env.run("--check")
    assert code == 1 and "detached HEAD" in out


@pytest.mark.parametrize("args", [("--dry-run",), ("--accept-empty", "l1-data"), ("--check", "--once"),
                                  ("--once", "--dry-run", "--accept-empty", "l1-data"), ("--once", "--accept-empty", "없는-항목"),
                                  ("--prune", "a", "--status"), ()])
def test_invalid_option_combinations_exit_2(env, args):
    with pytest.raises(SystemExit) as stop:
        raw_sync.main(["--config", str(env.cfg), *args])
    assert stop.value.code == 2


def test_empty_raw_sync_does_nothing(env):
    env.entries = []
    env.write_config()
    assert env.once()[0] == 0 and not env.clone.exists()
    code, out = env.run("--check")
    assert code == 0 and "raw_sync 항목 없음" in out
    assert env.run("--status")[1].strip() == "raw_sync 항목 없음"


# ---- 인증, 인젝션, author, timeout ----

def write_env(env, **values):
    (env.cfg.parent / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))


def test_token_reaches_every_remote_command_and_never_the_command_line(env, monkeypatch):
    write_env(env, GIT_USER="bot", GIT_TOKEN="tok123secret")
    env.commit_src(doc_files())
    rec = Recorder(monkeypatch)
    assert env.once()[0] == 0
    remote_verbs = {"ls-remote", "clone", "fetch", "pull", "push", "cat-file"}
    checked = set()
    for command, environment in rec.calls:
        args = command[command.index("core.quotePath=false") + 1:]
        verb = next(a for a in args if not a.startswith("-") and "=" not in a and a != "http.lowSpeedLimit")
        assert "tok123secret" not in " ".join(command)
        if verb in remote_verbs or "repos" in command[2]:
            checked.add(verb)
            assert environment.get("KB_GIT_TOKEN") == "tok123secret" and environment.get("GIT_ASKPASS")
            assert "credential.helper=" in command and "http.followRedirects=false" in command
            assert "http.lowSpeedLimit=1000" in command and "http.lowSpeedTime=60" in command
            assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert {"clone", "fetch", "push", "cat-file"} <= checked
    for config in (env.clone / ".git/config", env.data / "raw-sync/repos/l1-data/.git/config"):
        assert "tok123secret" not in config.read_text()


def test_without_token_no_askpass_is_created(env, monkeypatch):
    env.commit_src(doc_files())
    rec = Recorder(monkeypatch)
    assert env.once()[0] == 0
    assert all("GIT_ASKPASS" not in environment for _, environment in rec.calls)
    assert all("credential.helper=" not in command for command, _ in rec.calls)


def test_error_output_masks_the_token(env):
    write_env(env, GIT_USER="bot", GIT_TOKEN="tok123secret")
    env.entries = [env.entry("masked", repo=f"file://{env.tmp}/tok123secret-없음")]
    env.write_config()
    code, out = env.once()
    assert code == 1 and "tok123secret" not in out and "***" in out


def test_every_git_call_uses_double_dash_and_no_tags(env, monkeypatch):
    env.commit_src(doc_files())
    rec = Recorder(monkeypatch)
    assert env.once()[0] == 0
    for verb in ("clone", "ls-tree"):
        calls = rec.verbs(verb)
        assert calls
        for command, _ in calls:
            assert "--" in command
    for command, _ in rec.verbs("clone"):
        assert "--no-tags" in command
    assert all("--no-tags" in c for c, _ in rec.verbs("fetch"))
    code, out = env.run("--check")
    assert all("--" in c for c, _ in rec.verbs("ls-remote"))


def test_timeout_makes_the_entry_fail_and_the_others_continue(env, monkeypatch):
    import time
    other = env.tmp / "other-src"
    other.mkdir()
    init_source(other)
    env.commit_src({"data/o.md": "O\n"}, repo=other)
    env.commit_src(doc_files())
    env.entries = [env.entry("slow-data", repo=f"file://{other}"), env.entry()]
    env.write_config()
    assert env.once()[0] == 0
    hang = env.tmp / "hang.sh"                                                      # 응답하지 않는 원격
    hang.write_text("#!/bin/sh\nsleep 60\n")
    hang.chmod(0o755)
    git(env.data / "raw-sync/repos/slow-data", "config", "remote.origin.uploadpack", str(hang))
    env.commit_src({"data/o.md": "O2\n"}, repo=other)
    env.commit_src({"data/a.md": "A2\n"})
    monkeypatch.setattr(raw_sync, "GIT_TIMEOUT", 2)
    started = time.monotonic()
    code, out = env.once()
    assert code == 1 and "[slow-data] 동기화 실패: git fetch 시간 초과(2초)" in out
    assert time.monotonic() - started < 30                                          # 하위 프로세스(sleep)까지 정리한다
    assert env.origin_files()["data/a.md"] == b"A2\n"                               # 다른 항목은 계속
    assert env.origin_files("raw-data/slow-data/")["data/o.md"] == b"O\n"           # 실패한 항목은 그대로


def test_local_commit_works_without_any_git_identity(env):
    env.commit_src(doc_files())
    assert env.once()[0] == 0
    env.commit_src({"data/a.md": "A2\n"})
    assert env.once()[0] == 0                                                      # commit·rebase 모두 clone의 로컬 설정으로 동작


# ---- wiki 빌드와의 통합 ----

def test_build_picks_up_synced_files_and_follows_deletions(env, tmp_path):
    from tests.test_wiki_build import FakeLLM, FakeLlmwiki
    from tests.conftest import REPO
    from wiki_build import build
    init_kb_data(env.kb)
    shutil.copytree(REPO / "tests/fixtures/kb_data/meta", env.kb / "meta", dirs_exist_ok=True)
    (env.kb / "meta/features.yaml").write_text(
        "branches: {order: [X, Y, Z], customer: {}}\n"
        "features:\n  feature-A: {from: X, until: Y, modules: [L1/TX], docs: [l1-data/data/doc0.md]}\n")
    (env.kb / "meta/page-modules.yaml").write_text("# 주석\n")
    git(env.kb, "add", "-A")
    git(env.kb, "commit", "-qm", "골격")
    git(env.kb, "push", "-q")
    docs = {f"data/doc{i}.md": f"# 문서 {i}\n\n내용 {i}\n" for i in range(6)}
    env.commit_src({**docs, "data/bad.md": b"\xb0\xa1\n"})                          # non-UTF-8을 걸러 빌드가 깨지지 않는다
    assert env.once()[0] == 0
    wiki, llm = FakeLlmwiki(), FakeLLM()
    config = load_config(env.cfg)
    assert build.run_build(config, runner=wiki, llm=llm) == 0
    sources = env.kb / "sources/l1-data/data"
    assert sorted(p.name for p in sources.glob("*.md")) == [f"doc{i}.md" for i in range(6)]
    assert not list((env.kb / "sources").rglob(".raw-sync.json")) and not list((env.kb / "sources").rglob("*.json"))
    assert (sources / "doc0.md").read_text(encoding="utf-8").startswith("> 적용 범위: X ~ Y")
    env.commit_src({"data/doc5.md": None})
    assert env.once()[0] == 0                                                      # 빌드가 push한 commit 위로 rebase된다
    assert build.run_build(config, runner=wiki, llm=llm) == 0
    assert not (sources / "doc5.md").exists() and (sources / "doc4.md").exists()


def test_init_kb_data_template_tells_not_to_edit_raw_sync_folders(tmp_path):
    init_kb_data(tmp_path)
    assert ".raw-sync.json" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
