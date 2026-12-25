# raw-sync 구현 스펙 (v02 보완 스펙, v02판)

- 작성일: 2026-12-25
- **[raw-sync 스펙 v01](sw-지식베이스-mcp-raw-sync-spec-v01.md)을 대체하는 완결 문서다.** v01은 그대로 둔다. 검토 보고서([리뷰 v01](sw-지식베이스-mcp-raw-sync-spec-리뷰-v01.md))의 각 항목을 실측으로 검증해 사실인 것만 반영했고, 결과는 부록 B에 있다.
- **[v02 구현 스펙](sw-지식베이스-mcp-구현-spec-v02.md)을 바꾸지 않는다.** v02에 없는 `raw-sync`만 더하는 보완 스펙이며, 충돌하면 v02가 우선한다(단 §2.1의 "모든 항목 필수" 예외는 §10.1 ⑤에 이유와 함께 기록했다). v02에 반영할 변경은 §8에 모았다.
- 적용 범위: 큰 Git repo의 일부 폴더를 `kb-data/raw-data/<name>/`로 주기 동기화하는 수집기 `collector/raw_sync.py`, 공용 glob 헬퍼 `common/pathglob.py`, 그 설정·시험·운영.
- 코드 인용(이름·동작)은 2026-12-25 기준 저장소 코드에서 확인했다. git 동작은 **git 2.43, Python 3.12** 로컬 실측이다. 확인하지 못한 것은 **"구현 때 확인"** 으로 표시했다. 구현(`collector/raw_sync.py`, 시험 `tests/test_raw_sync.py`)에서 확인된 사항과 스펙과 달라진 점은 본문에 "구현 확인"으로 반영했다.
- 서버는 Linux, git 2.37 이상을 전제한다(v02 §9.2와 같다).
- **Non-Goals (1차 제외)**: `.md` 외 형식(yaml·json·txt) 변환, 동기화 직후 자동 wiki 빌드, 웹 UI, 원본 repo의 커밋 이력 보존(내용만 가져온다), 원본 repo별 별도 인증.

## v01 대비 변경 요약

| 영역 | v01 | 이 문서 | 근거(부록 B) |
|---|---|---|---|
| 원본 파일 읽기 | sparse-checkout + checkout 후 작업 트리 복사 | **작업 트리를 쓰지 않는다.** `fetch` → `ls-tree` → blob 일괄 프리페치(`fetch --stdin`) → `git cat-file --batch`로 저장된 바이트를 그대로 읽는다 | P1-2, P2-5, P3-2 |
| 원격 접속 git 명령 | fetch·push에만 인증 | 원격 접속·promisor 지연 fetch가 가능한 **모든** 명령을 하나의 헬퍼로 실행(인증·timeout 통일) | P1-2, P2-7 |
| glob | `fnmatch` | `common/meta.py`의 `_glob` 의미론을 공용 헬퍼로 추출해 재사용 | P1-3 |
| `raw_sync` 키 | 필수 | **생략 가능(생략 시 `[]`)**, 있으면 엄격 검증 | P2-2 |
| `paths` 검증 | `rev-parse`, 일부 규칙 | `ls-tree -d`로 존재·타입(tree)·id를 한 번에, `.raw-sync.json` 거부, 정규화 값 저장 | P2-3 |
| 롤백 | `restore` 바로 실행 | HEAD에 있을 때만 `restore`, 이어서 `clean -fd`. 쓰기 전 검사 | P1-1 |
| 파일 쓰기 순서 | 추가 → 덮어쓰기 → 삭제 | 삭제 → 빈 폴더 정리 → 추가/덮어쓰기(symlink 선제거) | P1-6 |
| `--check` | `ls-remote --heads <repo> <branch>` | `-- <repo> refs/heads/<branch>` + 출력 정확 일치 | P1-4 |
| 캐시·clone 복구 | 없음 | repo URL 변경·불완전 clone·origin/branch 변경·detached HEAD·상대 경로 origin 처리, 복구 절차 | P1-5, P2-4 |
| push | 시작 때 선행 push + 종료 때 push | **종료 시점 1회**(미푸시 commit이 있으면) | P2-4 |
| dry-run | clone 갱신까지 | 잠금을 잡고, push·reset·pull·commit 없이 `fetch` + `origin/<branch>` 트리와 비교 | P2-1 |
| CLI | `--accept-empty` 전역 | `--accept-empty <name>`(반복), `--prune` 계약·옵션 조합·빈 설정 동작 명시 | P2-6 |
| timeout | 없음 | 명령별 timeout(기본 300초) + low-speed 설정, 초과는 항목 실패 | P2-7 |
| 문서 오류 정정 | `module-map.yaml`에도 접두어 | `meta/features.yaml`의 `docs`에만 등록 | P3-1 |
| 안전·경계 | — | `--`·`--no-tags`·repo/branch 검증·author·NFC 시점·상태 파일 손상·설정만 바뀐 경우·cron 시각 | P3-2, P3-3 |
| 시험 | 17개 영역 | 리뷰 추가 시나리오 반영(§9) | P3-4 |

---

## 0. 배경·목표

L1 skill과 data가 한 repo에 같이 있는 것처럼, **큰 Git repo 안의 일부 폴더(data)만** 지식 베이스 입력으로 쓰려고 한다. 그 폴더를 주기적으로 확인(polling)해 추가·변경·삭제를 `kb-data/raw-data/<name>/`에 반영한다. wiki 변환은 기존 nightly 빌드(`python -m wiki_build.build`)가 그대로 맡는다.

### 0.1 2단계 구조

```text
 원본 repo (예: l1-data)                       kb-data 원격 (origin)
   skill/ ... (안 가져옴)                          ▲            │ 0단계 pull
   data/**.md ──┐                                  │ push       ▼
                │ (1) raw-sync  [cron, 30분마다]    │        서버 kb-data 작업 폴더
                ▼                                  │         │ (2) wiki 빌드 [cron, nightly]
   <data>/raw-sync/repos/<name>   부분 clone        │         │  1단계 raw-data → sources (삭제 동기)
   (작업 트리 없음. 트리만 받고                       │         │  llmwiki compile: state.json 기준으로
    필요한 blob만 일괄 fetch)                        │         │    바뀐/새 문서만 재컴파일
                │ 파일 집합 계산·blob 바이트 읽기     │         │  index·search.db·commit·push
                ▼                                  │
   <data>/raw-sync/kb-data        별도 clone ───────┘
        raw-data/<name>/ 를 원본과 같게 → commit → push
```

- **(1) raw-sync**: 원본 repo의 변경을 확인하고, 바뀌었으면 해당 폴더의 파일만 받아 `raw-data/<name>/`를 원본과 같게 만든다(추가·덮어쓰기·삭제). 서버 `kb-data`가 아니라 **별도 clone**에서 commit·push한다.
- **(2) 기존 wiki 빌드**: 0단계 pull로 raw-sync의 commit을 받고, 1단계에서 `raw-data/**/*.md`를 `sources/`로 정리·복사하며 사라진 원본은 `sources/`에서 지운다. `llmwiki compile`은 `.llmwiki/state.json` 기준으로 바뀐/새 문서만 다시 컴파일한다. 이 단계는 v02 §4 그대로이며 raw-sync가 바꾸는 것은 없다.

### 0.2 변경 감지 두 층

| 층 | 무엇을 보나 | 결정하는 것 |
|---|---|---|
| 원본 repo (raw-sync) | `paths`의 git tree id, 설정, `raw-data/<name>/`의 실제 파일 (§3.2) | 동기화가 필요한가 |
| 파일 내용 (llmwiki) | 문서 내용 해시(`.llmwiki/state.json`) | 다시 변환(LLM 호출)할 문서가 무엇인가 |

- **반영 지연**은 최대 "raw-sync 주기 + nightly 빌드 주기"다. 일반적으로 raw-sync가 nightly 전에 끝나면 다음 nightly에 반영된다.
- **LLM 비용**은 내용이 바뀐 문서만큼만 든다. raw-sync는 LLM을 쓰지 않는다.

---

## 1. 지켜야 하는 v02 제약

| v02 근거 | 제약 | raw-sync에서의 결과 |
|---|---|---|
| §1 `kb-data` 경계 규칙 | `raw-data/`는 "사람 / 내보내기 도구" 소유이고 서버는 기존 문서를 수정하지 않는다(`llm-notes`만 서버). | raw-sync를 **내보내기 도구**로 분류한다. `raw-data/<name>/`는 raw-sync 전용이며 사람이 직접 고치지 않는다. 서버 프로세스(MCP·wiki 빌드)는 읽기만 한다. |
| §4 0단계, §9.2 | 서버 작업 폴더의 사람 경로(`raw-data/` 등)에 미커밋 변경이 있으면 빌드가 중단된다(`wiki_build.build.prepare_git`: `git.dirty()`가 있으면 `BuildError("미커밋 변경이 있어 중단: ...")`). 같은 이유로 Confluence 내보내기도 별도 clone을 쓴다. | 서버 `kb-data`(`paths.kb_data`)에는 **절대 직접 복사하지 않는다.** 별도 clone에서 commit·push하고 서버는 빌드 0단계의 pull로 받는다. |
| §4.1 `clean.py` | 빌드는 `raw-data/**/*.md`만 읽는다(`clean.read_raw`: `raw_root.rglob("*.md")`, 대소문자 구분). 파일명은 NFC, 심볼릭 링크 금지(실제 복사본만). | `.md`가 아닌 파일은 빌드가 무시한다. 상태 파일 `.raw-sync.json`도 읽히지 않는다. 심볼릭 링크는 가져오지 않고, 대상 폴더에 symlink가 있으면 지운다(§3.2). 파일명은 NFC로 정규화한다. |
| §4.1 `clean.py` | UTF-8이 아닌 `.md`가 하나라도 있으면 **빌드 전체가 실패**한다(`read_raw`가 `utf-8-sig` 디코딩 실패 시 `ValueError("UTF-8이 아닌 원본: ...")`를 내고, `run_build`가 이를 잡아 exit 1). | **raw-sync가 걸러야 한다.** `.md`는 UTF-8(BOM 허용)인지 검사해 실패 파일은 가져오지 않고 경고한다(§3.2). |
| §4 3단계, `checks.drop_exceeded` | 유효 페이지가 `wiki.max_page_drop_percent`(기본 20%) 넘게 줄면 4~6단계를 생략·복원하고 exit 1. `--accept-drop`으로만 통과한다. | 대량 삭제는 빌드가 한 번 더 막는다. 그러나 `raw-data/`는 복원 대상이 아니라서(`AUTO_PATHS`에 없음) 삭제 commit이 남은 채 빌드가 매일 중단된다. 이때 운영자가 `--accept-drop`으로 확인한다(§3.2의 빈 집합 안전장치는 그 앞단이다). |
| §2.6 | 잠금은 CLI 진입점에서 한 번만 잡는다. `index.lock`은 `search.db` 쓰기 전체, `build.lock`은 wiki 빌드 중복 방지. | raw-sync는 `search.db`와 서버 `kb-data`를 건드리지 않으므로 `index.lock`·`build.lock`을 잡지 않는다. 전용 `raw-sync.lock`만 쓴다. |
| §2.3 | Git 인증은 URL에 토큰을 넣지 않고 임시 `GIT_ASKPASS`로 전달한다. 로그·예외는 시크릿을 `***`로 치환한다. | `common/git_auth.git_auth`와 `common/env.setup_logging(secrets)`를 그대로 쓴다. |
| §4.1 `features.yaml` `docs`, `db/search_index.py` | 문서의 module·적용 범위는 `meta/features.yaml`의 `docs` 목록으로만 정해진다(`source_documents`, `source_module`, `clean._range_header`). `match_path_to_module`은 코드 경로 전용이다. | raw-sync 문서는 `features.yaml`의 `docs`에 `<name>/<path>/...`로 등록한다(§5.2). |

---

## 2. 설정 (`config.yaml`)

### 2.1 스키마

새 최상위 키 `raw_sync:`(리스트). **키를 생략하면 `[]`로 본다.** 키가 있으면 엄격하게 검증한다(`null`·리스트가 아닌 값 거부). 저장소 예시 `config.yaml`에는 `raw_sync: []`를 둔다.

> v02 §2.2의 "모든 항목 필수" 원칙의 **예외**다. `config.yaml`은 MCP 서버·wiki 빌드·수집기·사례 빌더·백업이 모두 읽는 공유 설정이라, 필수로 두면 raw-sync를 쓰지 않는 기존 운영 환경도 업그레이드 즉시 모든 프로세스가 `ConfigError`로 멈춘다(Conventional Commits 기준 `BREAKING CHANGE`). 이유와 결정은 §10.1 ⑤.

| 필드 | 필수 | 타입 | 설명 |
|---|---|---|---|
| `name` | 필수 | 문자열 | `raw-data/<name>/` 폴더 이름. 중복 불가 |
| `repo` | 필수 | 문자열 | 원본 repo URL. HTTPS 또는 SSH(`git@host:org/repo.git`, `ssh://...`) |
| `branch` | 필수 | 문자열 | 추적할 branch |
| `paths` | 필수 | 문자열 목록(1개 이상) | 원본 repo 기준 상대 **폴더** |
| `include` | 선택 | 문자열 목록(1개 이상) | 가져올 파일 glob. 기본 `["*.md"]` |
| `exclude` | 선택 | 문자열 목록 | 제외할 파일 glob. 기본 `[]` |

항목에 **모르는 키가 있으면 거부**한다(오타로 인한 기본값 동작 방지, v02 §2.2).

```yaml
raw_sync:
  - name: l1-data
    repo: https://github.example.com/team/l1-skill-and-data.git
    branch: main
    paths: [data/l1, data/common]
    include: ["*.md"]
    exclude: ["**/draft/**", "*.tmp.md"]
  - name: rf-data
    repo: git@github.example.com:team/rf-repo.git
    branch: release
    paths: [docs/rf]          # include/exclude 생략 → include ["*.md"], exclude []
```

### 2.2 검증 규칙

위반하면 `ConfigError`(어느 항목·필드인지 포함)로 **즉시 종료**한다.

| 대상 | 규칙 |
|---|---|
| `raw_sync` | 키가 없으면 `[]`. 있으면 리스트여야 한다(`null` 거부). 빈 리스트 허용 |
| 항목 | 매핑이어야 하고 모르는 키 거부, `name`·`repo`·`branch`·`paths` 누락 거부 |
| `name` | `^[a-z0-9][a-z0-9-]*$`. 항목 간 중복 금지. **예약 이름 금지**: `confluence-data`, `hld-srs-data`, `manual-data`, `llm-notes`(`scripts/init_kb_data.py`의 `DIRECTORIES`와 같은 이름) |
| `repo` | 비어 있지 않은 문자열. **선두 `-` 거부**, 개행·제어 문자 거부(git 옵션 주입 방지) |
| `branch` | 비어 있지 않은 문자열. **선두 `-` 거부**, 공백·제어 문자·`..`·`\`·`~^:?*[`·`@{`·끝의 `/`·`.lock` 거부(구현 때 `git check-ref-format --branch`로 대체할 수 있는지 확인) |
| `paths` | 1개 이상. 각 값: 앞뒤 공백 **거부**, 비어 있는 값·제어 문자·`\`·`*?[` 거부, 절대 경로(`/`로 시작)·`..` 구성요소 거부. 정규화(`posixpath.normpath`, 끝의 `/` 제거) 뒤 `.`(= repo 전체)이면 거부. **정규화 뒤 첫 구성요소가 `.raw-sync.json`이면 거부**(상태 파일과 충돌). **정규화 후 중복 금지, 서로 포함 관계(`a`와 `a/b`)도 금지** |
| `include` | 문자열 목록, 1개 이상(비면 아무것도 안 가져오므로 거부). 생략하면 `["*.md"]` |
| `exclude` | 문자열 목록(빈 목록 허용). 생략하면 `[]` |
| `include`/`exclude` 패턴 | 비어 있지 않은 문자열, 제어 문자·`\` 거부. **`[`·`]` 거부**(`_glob`이 대괄호 클래스를 지원하지 않아 글자 그대로 취급되므로, 의도와 다르게 동작하는 것을 막는다) |

- 로더는 **정규화한 값**을 `cfg.raw_sync[i].paths`에 저장한다(`"data/l1/"` → `"data/l1"`). 이후 모든 비교·상태 파일 기록은 이 값을 쓴다.
- `cfg.raw_sync`는 항상 리스트이고 항목은 `SimpleNamespace`(`name`, `repo`, `branch`, `paths`, `include`, `exclude`)다. 키를 생략했거나 `[]`이면 빈 리스트다.

**glob 매칭 규칙** — `common/meta.py`의 `_glob` 의미론을 **공용 헬퍼 `common/pathglob.py`로 추출**해 쓴다.

```python
# common/pathglob.py (이름·동작은 meta.py의 현재 _glob과 같다)
@lru_cache(maxsize=None)
def compile_glob(pattern: str):
    """`**/` → (?:.*/)?, `**` → .*, `*` → [^/]*, `?` → [^/]. 그 밖의 글자는 그대로."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(wildcards.get(p, re.escape(p)) for p in parts))

def glob_match(pattern: str, path: str) -> bool:
    return compile_glob(pattern).fullmatch(path) is not None
```

- `common/meta.py`는 `_glob`을 이 헬퍼를 부르는 **얇은 별칭**으로 남기고(`_glob = compile_glob`, `match_path_to_module`의 `_glob(pattern).fullmatch(path)` 호출은 그대로) **동작을 바꾸지 않는다.** `_glob`을 쓰는 곳은 `common/meta.py` 한 곳뿐임을 확인했다(`grep`). 기존 `tests/test_common_config.py`의 `match_path_to_module` 시험이 그대로 통과해야 한다.
- 매칭 대상은 **원본 repo 루트 기준 POSIX 경로**(NFC 정규화, 예: `data/l1/tx/a.md`)다.
- 패턴에 `/`가 **없으면** 파일 이름(마지막 구성요소)만 비교한다(`*.md` → 모든 폴더의 `.md`).
- 패턴에 `/`가 **있으면** 루트 기준 전체 경로를 비교한다. 루트에 고정되므로 "어느 깊이든"은 `**/`로 쓴다.
- `*`와 `?`는 **한 폴더 안에서만**, `**`는 여러 폴더에 걸쳐 일치한다. 실측(`common.meta._glob` vs `fnmatch.fnmatchcase`):

| 경로 | 패턴 | `_glob`(채택) | `fnmatch`(v01) |
|---|---|---|---|
| `data/draft/a.md` | `**/draft/**` | 일치 | 일치 |
| `draft/a.md` | `**/draft/**` | **일치** | 불일치 |
| `data/l1/a.md` | `data/l1/*.md` | 일치 | 일치 |
| `data/l1/sub/a.md` | `data/l1/*.md` | **불일치** | 일치(하위 폴더까지 번짐) |

- 가져오는 파일 = (`paths` 중 하나 아래) **그리고** (`include` 중 하나와 일치) **그리고** (`exclude` 어느 것과도 불일치).
- `include`에 `.md`로 끝나지 않는 패턴이 있으면 `--check`가 경고한다. 빌드는 `.md`만 읽으므로(§1) 그런 파일은 `raw-data/`에 쌓이기만 한다.

> **구현 확인 — 로더 변경**(`common/config.py`에서 처리함: 최상위 키 검사에서 `raw_sync`를 선택 키로 빼고 `_raw_sync_entries`로 항목을 검증, `cfg.raw_sync`는 항상 리스트): `common/config.py`의 `SCHEMA`는 "섹션 이름 → 필드 검증기 매핑"이고 `load_config`가 `_check_keys(data, SCHEMA, "config")`로 **모든 최상위 키를 필수**로 보고 `_check_keys(data[name], fields, name)`로 모든 섹션을 **매핑**으로 가정한다. `raw_sync`는 리스트이고 생략 가능하므로 `SCHEMA`에 넣지 못한다. 최상위 키 검사에서 `raw_sync`를 선택 키로 허용하고(알 수 없는 키 거부는 유지), 항목 검증 함수를 따로 둔다.
>
> **확인한 시험 영향**: `tests/`의 설정은 `tests/conftest.py`의 `example_config()`가 저장소 루트 `config.yaml`을 읽어 만든다(`test_common_config.py`, `test_config_boundary_accept.py`, `test_mcp_server.py`, `test_case_builder.py`가 사용). 따라서 키 생략을 허용하면 기존 시험은 수정 없이 통과한다. 루트 `config.yaml`에 `raw_sync: []`를 추가해도 같다. `tests/test_common_config.py`와 `tests/test_config_boundary_accept.py`에 `raw_sync` 검증·경계 시험만 더한다.

### 2.3 작업 폴더 (새 config 키 없음)

`paths.data`(`<data>`) 아래에 경로 규칙으로 정한다.

| 경로 | 용도 |
|---|---|
| `<data>/raw-sync.lock` | 잠금 (§3.1) |
| `<data>/raw-sync/repos/<name>/` | 원본 repo **부분 clone**(blob 지연, 작업 트리 없음). 항목별 캐시 |
| `<data>/raw-sync/kb-data/` | kb-data **별도 clone**. origin은 서버 kb-data의 origin URL |

- **서버 kb-data origin URL**: `git -C <paths.kb_data> remote get-url origin`으로 읽는다. origin이 없으면 시작하지 않는다(`--check`도 실패). **로컬 경로(스킴 `://`가 없고 첫 `/` 앞에 `:`도 없는 값)이면서 상대 경로**이면 `paths.kb_data` 기준 절대 경로로 바꾼다(`git remote get-url`은 `../kb-data-origin.git` 같은 값을 그대로 돌려주는데 실측, raw-sync clone은 다른 폴더에 있어 그대로 쓰면 가리키는 곳이 달라진다).
- **서버 kb-data branch**: `git -C <paths.kb_data> symbolic-ref --short -q HEAD`. **detached HEAD이면 실패**한다(`rev-parse --abbrev-ref HEAD`는 detached에서 문자열 `HEAD`를 돌려주므로 branch 이름으로 쓰지 않는다. 실측). 이 branch가 kb-data clone의 branch다.
- `<mirrors>`(collector가 쓰는 bare mirror)와는 별개다. 용도(전체 이력 vs 일부 폴더 내용)가 달라 공유하지 않는다.

### 2.4 git 명령 실행 헬퍼와 인증

구현은 **헬퍼 두 개**로 통일한다(`collector/raw_sync.py` 안. 공용으로 옮길지는 §10.2).

| 헬퍼 | 쓰는 명령 | 붙이는 것 |
|---|---|---|
| `git_remote(cwd, *args, input=None)` | **원격에 접속하거나 promisor 지연 fetch를 할 수 있는 모든 명령**(아래 표) | `git_auth(secrets)` 환경(토큰이 있을 때 `GIT_ASKPASS`·`KB_GIT_USER`·`KB_GIT_TOKEN`, 항상 `GIT_TERMINAL_PROMPT=0`), 토큰이 있을 때 `-c credential.helper= -c http.followRedirects=false`, 항상 `-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 -c core.quotePath=false`, `subprocess` timeout |
| `git_local(cwd, *args, input=None)` | 그 밖의 로컬 명령(`rev-parse`, `config`, `ls-tree`(kb-data), `add`, `commit`, `restore`, `clean`, `rm`, `status`, `rev-list` 등) | `GIT_TERMINAL_PROMPT=0`, `-c core.quotePath=false`, timeout |

- 출력은 **bytes**로 받는다. 경로·blob 바이트를 디코딩 오류 없이 다루기 위해서다. 오류 메시지는 `errors="replace"`로 디코딩하고 시크릿을 `***`로 치환한다.
- `GIT_TOKEN`이 없으면 `git_auth`가 환경만 넘기고 `GIT_ASKPASS`를 만들지 않는다(SSH 키, 로컬 경로는 그대로 동작). SSH URL에는 토큰이 쓰이지 않는다.
- `.env`에서는 `load_env(config.config_dir, ("GIT_USER", "GIT_TOKEN"))`로 필요한 키만 읽는다(`wiki_build.build.SECRET_KEYS`와 같은 방식).

**`git_remote`로 실행하는 명령** — 실측: 부분 clone(`--filter=blob:none`)에서 blob이 없는 상태로 `checkout`·`reset --hard`·`cat-file blob`은 원격에 접속하고(원본을 접근 불가로 만들자 `fatal: could not fetch <oid> from promisor remote`), 작업 트리가 있으면 `sparse-checkout set`도 checkout을 해 접속한다.

| 대상 | 명령 |
|---|---|
| 원본 `repos/<name>` | `ls-remote`, `clone`, `fetch`(branch ref), `fetch --stdin`(blob 프리페치), `cat-file --batch`. **`repos/<name>` 안의 git 명령은 모두 `git_remote`로 실행**한다(`ls-tree`·`rev-parse` 포함. 지연 fetch 가능성을 따지지 않고 규칙을 하나로 둔다) |
| kb-data clone | `ls-remote`, `clone`, `fetch`, `pull --rebase`, `push` |

이 설계는 `checkout`·`reset`·`sparse-checkout`을 **쓰지 않는다**(§3.2). 그래도 위 규칙을 유지하는 이유는, 프리페치 누락 같은 오류가 있어도 인증 없는 지연 fetch로 조용히 실패하지 않게 하기 위해서다.

**timeout** (P2-7): `GIT_TIMEOUT = 300`(초, 모듈 상수)을 모든 `git_remote`·`git_local`에 `subprocess` timeout으로 준다. `-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60`은 전송이 1000 B/s 미만으로 60초 지속되면 git이 스스로 끊게 한다. `TimeoutExpired`는 **항목 실패**로 처리한다(§3.2의 롤백 후 다음 항목). kb-data 단계(§3.3, §3.5)의 timeout은 **회차 실패**다. cron의 `timeout -k 60 20m`(§5.1)은 전체의 상한이다. **구현 확인**: `subprocess.run(timeout=)`은 git이 띄운 하위 프로세스가 stdout·stderr 파이프를 쥐고 있으면 kill 뒤에도 그 프로세스가 끝날 때까지 기다린다. 그래서 헬퍼는 `subprocess.Popen(start_new_session=True)`로 새 세션에서 띄우고 `communicate(timeout=)`이 초과되면 `os.killpg(pid, SIGKILL)`로 **프로세스 그룹째** 죽인 뒤 `RawSyncError("git <명령> 시간 초과(<N>초)")`를 낸다(시험: 오래 자는 `uploadpack` 스크립트가 있어도 제한 안에 끝남). `GIT_TIMEOUT`(300)과 최초 clone용 `CLONE_TIMEOUT`(1800)은 모듈 상수다(큰 원본은 README에 수동 선행 clone 안내).

### 2.5 설정 반영 시점

`raw_sync` 항목의 추가·변경은 **다음 실행부터 자동 반영**된다. raw-sync는 cron으로 실행될 때마다 `config.yaml`을 읽으므로(MCP 서버와 달리 상시 프로세스가 아님) 서버 재시작이 필요 없다.

---

## 3. 동작 (`collector/raw_sync.py`, CLI `python -m collector.raw_sync`)

### 3.1 한 번의 실행

```text
1. config 로드·검증 (실패 시 exit 1)
2. <data>/raw-sync.lock 잠금 — 잡혀 있으면 로그를 남기고 exit 0 (--dry-run 포함)
3. kb-data origin·branch 확인, 별도 clone 준비 (§3.3) — 실패하면 회차 실패(exit 1)
4. 항목별 동기화 (§3.2) — 한 항목 실패는 격리
5. 변경이 있는 항목만 한 번에 commit (§3.5)
6. 종료 시점에 미푸시 commit이 있으면 push 1회 (§3.5)
7. config에서 지워진 항목 경고 (§3.6)
8. 한 항목이라도 실패했거나 push가 실패했으면 exit 1, 아니면 exit 0
```

- **잠금**: `common.lock.file_lock(<data>/raw-sync.lock)`(timeout 0)을 쓴다. `LockBusy`면 "다른 raw-sync가 실행 중"을 로그로 남기고 **exit 0**으로 끝난다(다음 주기에 따라잡음, v02 §2.6의 `collector.sync`와 같은 정책). `--once --dry-run`, `--prune`도 같은 잠금을 잡는다(같은 git 디렉터리에서 `index.lock` 충돌을 막기 위해). `--check`·`--status`는 쓰기를 하지 않으므로 잡지 않는다. `index.lock`·`build.lock`은 잡지 않는다.
- 실행 중 비정상 종료해도 `flock`은 프로세스와 함께 풀린다(`file_lock`의 docstring).
- `raw_sync`가 빈 리스트일 때의 동작은 §4.

### 3.2 항목별 동기화

한 항목의 순서다. **쓰기 전 검사(0~5단계)에서 실패하면 롤백이 필요 없다**(파일을 아직 건드리지 않았다). 6단계(쓰기)에서 실패하거나 timeout이 나면 §3.2 끝의 **롤백**을 한 뒤 실패로 기록하고 다음 항목으로 넘어간다.

**0) 이름 충돌 검사** (쓰기 전)

kb-data clone에 `raw-data/<name>/`가 이미 있는데 `.raw-sync.json`이 **없으면** 사람이 만든 폴더이므로 이 항목을 거부한다(실패로 기록, 아무것도 쓰지 않음, 롤백·clean을 하지 않는다). `.raw-sync.json`이 있으면(내용이 깨졌어도) raw-sync 소유 폴더다(§3.4).

**1) 원본 캐시 준비와 fetch** — `<data>/raw-sync/repos/<name>/`

- **캐시가 유효한지** 확인한다. 아래 중 하나라도 해당하면 `repos/<name>`을 **삭제하고 다시 clone**한다.
  - 폴더는 있는데 `git rev-parse --verify -q HEAD`가 실패한다(불완전 clone. 실측: 빈 `.git`에서 exit 1. `git clone`은 실패하면 스스로 폴더를 지우지만 `timeout -k`의 SIGKILL로 죽으면 남을 수 있다).
  - `git config remote.origin.url`이 `config.repo`와 다르다(옛 저장소를 계속 바라보지 않게 하고, 다른 repo의 promisor 객체가 섞이지 않게 한다).
- **branch가 바뀐 경우**는 재clone하지 않는다. 이 설계는 작업 트리·HEAD를 쓰지 않고 branch ref만 fetch하므로(아래) 새 branch를 같은 캐시에서 받는다(실측: `--single-branch`로 만든 clone에 다른 branch를 refspec으로 fetch해 `origin/feature/main` 생성).
- 없으면 만든다(모든 명령 `git_remote`, 인자 앞에 `--`):

```bash
git clone --filter=blob:none --no-checkout --no-tags --single-branch --branch <branch> -- <repo> repos/<name>
```

- 최신으로 맞춘다. **`reset --hard`·`checkout`·`sparse-checkout`은 하지 않는다**:

```bash
git -C repos/<name> fetch --no-tags -- origin +refs/heads/<branch>:refs/remotes/origin/<branch>
```

- `--filter=blob:none`이라 clone·fetch에서 **commit과 tree만** 받고, 파일(blob)은 4단계에서 필요한 것만 받는다. 작업 트리가 없으므로 원본의 `.gitattributes`(EOL·smudge 필터·ident)가 파일 바이트에 영향을 줄 수 없다(§3.2 4단계).
- force-push로 이력이 바뀌어도 `+` refspec이 새 이력을 그대로 따라간다.
- 비교 기준 rev는 `refs/remotes/origin/<branch>`(이하 `REV`)다.

**2) `paths` 검증과 tree id** — 한 번의 `ls-tree`

```bash
git -C repos/<name> ls-tree -d -z --full-tree REV -- <paths...>
```

- 출력(NUL로 끝나는 `<mode> tree <id>\t<path>` 항목, bytes로 받아 UTF-8 엄격 디코딩)에서 **`paths`의 각 값이 정확히 한 번, 모드 `040000`(tree)으로** 나와야 한다. 출력에 **없는 경로**는 `-d` 없이 `git ls-tree -z --full-tree REV -- <path>`로 다시 물어 구분한다: 무언가 나오면 **파일·symlink·서브모듈이라 폴더가 아님**(`폴더가 아님`), 아무것도 안 나오면 **원본에 없음**(`원본에 없는 폴더`). 출력에 있어도 모드가 `040000`이 아니면 `폴더가 아님`이다. 어느 쪽이든 **이 항목은 실패**한다(오설정·원본 이동 의심). 4단계의 빈 집합 안전장치와 별개이며 `--accept-empty`로 넘길 수 없다. 의도한 변경이면 `config.yaml`에서 그 경로를 고친다.
- 실측: `paths`가 `data/a`이면 `040000 tree <id>	data/a`가 나온다. **없는 경로뿐 아니라 파일 경로도 `-d` 출력에는 아무것도 나오지 않는다**(orchestrator 재현. 이 문서 이전 판의 "파일은 `100644 blob`으로 나온다"는 틀렸다). 그래서 `-d` 출력만으로는 "없음"과 "파일"을 구분할 수 없고 위처럼 `-d` 없이 다시 묻는다(구현 확인: `tree_ids`, 시험 `test_paths_must_be_existing_folders_...`). 파일 경로를 `sparse-checkout set`(cone 모드)에 넘기면 `fatal: '<path>' is not a directory`(exit 128)로 실패한다 — 이 설계는 sparse-checkout을 쓰지 않지만 파일 경로를 거부하는 이유는 같다(폴더 단위 동기화여야 삭제·추가 의미가 맞다).
- 실측 주의: `ls-tree -d`에 서로 포함 관계인 경로(`data/a`와 `data/a/f1.md`)를 같이 주면 **아무것도 출력하지 않는다.** `paths`의 포함 관계를 설정에서 거부하는 이유 중 하나이며, 출력이 기대와 다르면 실패로 취급한다.
- 이 단계에서 얻은 각 `paths`의 tree id를 `trees`라 한다(`{path: tree id}`).

**3) 변경 확인** — 건너뛸지 결정 (blob을 받지 않는다)

상태 파일(§3.4)을 읽는다. 아래가 **모두 같으면** 이 항목을 건너뛴다(쓰기·commit 없음).

- 상태 파일이 있고 유효하다(JSON이 파싱되고 필수 필드가 모두 있다. 아니면 "상태 없음"으로 보고 아래를 모두 건너뛰지 않는다).
- `repo`, `branch`, `include`, `exclude`가 상태 파일과 같고, `paths`는 **순서와 무관하게**(정렬해서) 같다.
- `trees`가 상태 파일의 `trees`와 같다.
- `raw-data/<name>/`의 실제 내용이 상태 파일의 `files`와 같다. 비교는 `.raw-sync.json`을 **제외하고** `lstat`로 걷는다: 일반 파일이 아닌 것(**symlink**, 소켓 등)·`files`에 없는 파일(숨김 파일 포함)·`files`에 있는데 없는 파일·sha256이 다른 파일이 하나라도 있으면 불일치다(손으로 고친 것은 다음 실행에서 원본대로 되돌린다).

원본 commit sha(`git rev-parse REV`)는 상태 파일의 `sha`에 **기록**하지만 건너뛰기 판단에는 쓰지 않는다. 큰 repo는 `paths`와 무관한 commit으로 sha가 자주 바뀌는데, sha가 다르다는 이유만으로 상태 파일을 고쳐 쓰면 내용이 같은 commit이 반복되기 때문이다. `paths`의 tree id가 같으면 폴더 내용이 같다고 본다. 그래서 `sha`는 "마지막으로 이 폴더의 변경을 반영한 원본 commit"이다(§10.1 ③).

**4) 원하는 파일 집합 계산과 blob 읽기**

- **후보 목록**: `git ls-tree -r -z --full-tree REV -- <paths...>`를 **bytes**로 받는다. 각 항목 `<mode> blob <id>\t<path>`에서 경로를 **UTF-8 엄격 디코딩**한다. 디코딩에 실패한 경로는 **경고(`UTF-8이 아닌 파일명: <repr>`)를 남기고 건너뛴다**(항목 전체를 실패시키지 않는다). 실측: EUC-KR 같은 바이트 이름은 `ls-tree -z`가 원시 바이트로 내보내며 `b'\xb0\xa1.md'`는 UTF-8 엄격 디코딩에 실패하고 `errors="replace"`로는 `��.md`가 된다.
- **필터**: 모드가 `120000`(symlink)·`160000`(서브모듈)인 항목은 건너뛴다(v02 §4.1의 "심볼릭 링크 금지"와 일관). 경로를 NFC로 정규화하고 `include`에 맞고 `exclude`에 안 맞는 것만 남긴다(§2.2 glob 규칙).
- **NFC 충돌 검사는 이 필터를 통과한 집합에만** 한다. 정규화한 이름이 서로 같은 파일이 둘 이상이거나, 한 이름이 다른 이름의 **디렉터리 구성요소**와 같아지면(예: `a`(파일)와 `a/b.md`) 모호하므로 이 항목을 실패 처리한다. `include` 밖의 파일(예: `.png`)이 NFC로 겹쳐도 `.md` 동기화를 막지 않는다.
- **대상 경로**: `raw-data/<name>/<원본 경로 그대로>`. 예: `data/l1/tx/a.md` → `raw-data/l1-data/data/l1/tx/a.md`. `paths`가 둘 이상이어도 충돌하지 않도록 **원본 경로를 유지**한다. 따라서 `sources/`에는 `l1-data/data/l1/tx/a.md`로 나타나고, `meta/features.yaml`의 `docs`에 적을 경로도 이 모양이다(§5.2).
- **blob 일괄 프리페치**: 남은 파일의 blob id를 모아 한 번에 받는다.

```bash
printf '%s\n' <blob id...> | git -C repos/<name> fetch --no-tags --no-write-fetch-head --filter=blob:none origin --stdin
```

  실측(blob 6개): blob마다 `cat-file`을 부르면 **원격 왕복 6회**(`GIT_TRACE`로 센 lazy fetch 실행 수), `sparse-checkout`+`checkout`은 1회로 묶이지만 작업 트리가 생긴다(루트 파일 포함, `.gitattributes` 영향). **`fetch --stdin`은 작업 트리 없이 packfile 1회로 받고**, 이어지는 `cat-file --batch`는 **원본을 접근 불가로 해도** 성공했다. 이미 받은 blob만 다시 요청하면 packfile이 오지 않는다. 서버 쪽 설정은 `uploadpack.allowFilter`만 필요했다(`allowAnySHA1InWant` 불필요). → **확정: `fetch --stdin` 일괄 프리페치**.
- **바이트 읽기**: `git cat-file --batch`(stdin에 blob id를 한 줄씩, 출력 `<id> blob <size>\n<내용>\n`)로 **git에 저장된 바이트**를 읽는다. 작업 트리 파일은 읽지 않는다. 실측: 원본에 `*.md text eol=crlf`가 있으면 작업 트리 파일은 `a\r\nb\r\n`이지만 `cat-file`은 저장된 `a\nb\n`이다. 따라서 `.gitattributes`·smudge 필터·`autocrlf`의 영향이 없다(BOM 제거·줄바꿈 변환도 하지 않는다).
- **UTF-8 검사**: `.md`(대소문자 구분, `clean.read_raw`와 같은 기준) 파일은 `utf-8-sig`로 디코딩이 되는지 시험한다. 실패한 파일은 **가져오지 않고** 경고(`UTF-8이 아님: <원본 경로>`)를 남긴다. 이 파일은 집합에서 빠지므로 이미 `raw-data/`에 있었어도 삭제 대상이 된다. 내용은 **바이트 그대로** 쓴다(BOM 유지).
- **구현 확인**: `cat-file --batch`는 입력 전체를 `communicate(input)`로 넘기고 출력을 한꺼번에 받으므로 파이프 교착이 없다. 대신 한 항목에서 **선택된 파일 전체를 메모리에 올린다**(문서 크기를 가정). 파일 크기·개수 상한은 두지 않았다(§10.2).

**5) 안전장치 — 빈 집합** (쓰기 전)

원하는 집합이 **0개**인데 대상 폴더에 **이미 파일이 1개 이상**(`.raw-sync.json` 제외, 실제 파일 수)이면 이 항목을 **중단**한다(경로 오설정·include/exclude 실수·원본 폴더 이동·UTF-8 오류 일괄 발생 의심). 이전 상태를 상태 파일이 아니라 **실제 파일 수**로 보므로 상태 파일이 깨졌어도 동작한다. `--accept-empty <name>`을 준 항목만 진행한다. 처음 동기화(대상 폴더에 파일이 없음)에서 0개면 파일을 만들지 않고 경고만 남긴다.

**6) 대상 폴더를 원하는 집합과 같게** — 순서 고정

kb-data clone의 `raw-data/<name>/` 안에서만 다음을 이 순서로 한다. 경로를 만들 때마다 결과가 `raw-data/<name>/` 아래인지 확인한다(경로 탈출 차단).

1. **삭제**: 대상 폴더에 있는데 원하는 집합에 없는 파일, **그리고 symlink(집합에 있는 경로여도)** 를 지운다. 상태 파일 `.raw-sync.json`은 대상이 아니다.
2. **빈 폴더 정리**: 파일이 모두 빠진 폴더를 지운다(`<name>` 폴더 자체는 남긴다).
3. **추가/덮어쓰기**: 집합에 있고 대상에 없거나 내용(sha256)이 다른 파일을 쓴다. 쓰기 전 대상이 symlink면 `unlink`한다(symlink를 따라 폴더 밖 파일이 바뀌는 것을 막는다).

이 순서가 필요한 이유(실측): 원본에서 `data/a`가 파일이었다가 폴더(`data/a/b.md`)로, 또는 그 반대로 바뀌면 추가를 먼저 할 때 파일 위에 폴더를 만들면 `FileExistsError`, 폴더 위에 파일을 쓰면 `IsADirectoryError`가 난다. 또 `raw-data/<name>/` 안에 symlink가 있으면 그 위에 쓰는 것이 링크 대상(폴더 밖 파일)을 바꾼다(`/tmp/...` 파일이 `orig` → `changed`).

**7) 상태 파일 갱신** (§3.4)

6단계에서 파일이 하나라도 바뀌었거나, **파일은 같은데 설정(`repo`, `branch`, `paths`, `include`, `exclude`)·`trees`가 상태 파일과 다를 때**(설정만 바뀐 경우) 상태 파일을 쓴다. 두 번째 경우에는 `.raw-sync.json`만 바뀌지만 commit한다(`추가 0, 변경 0, 삭제 0`). 갱신하지 않으면 다음 실행마다 설정 불일치로 파일 해시를 다시 계산하게 된다.

**롤백** — 6~7단계에서 실패하거나 timeout이 난 항목:

```bash
# HEAD에 raw-data/<name>이 있을 때만 restore (없는 첫 동기화에서는 pathspec 오류로 실패한다)
git ls-tree --name-only HEAD -- raw-data/<name>        # 출력이 있으면
git restore --source=HEAD --staged --worktree -- raw-data/<name>
git clean -fd -- raw-data/<name>                        # 항상
```

- 실측: `raw-data/<name>`이 HEAD에 없을 때 `git restore --source=HEAD --staged --worktree -- raw-data/new`는 `error: pathspec 'raw-data/new' did not match any file(s) known to git`(exit 1)이다. 기존 `wiki_build/build.py`의 `Git.restore_auto`도 `ls-tree --name-only HEAD`로 존재를 확인한 뒤에만 `checkout`한다.
- 롤백은 해당 폴더에만 한다. 이름 충돌(0단계)·설정 검증 실패·paths 검증·집합 계산·안전장치는 쓰기 전에 끝나므로 롤백하지 않는다.
- **구현 확인**: 위 `restore`+`clean -fd` 순서가 첫 동기화(HEAD에 없음)와 기존 폴더(수정·추가·삭제가 섞임)를 모두 HEAD 상태로 되돌리고 `git status --porcelain`이 비는 것을 시험으로 확인했다(`test_first_sync_failure_rolls_back_...`, `test_existing_folder_failure_restores_head_state`).

### 3.3 kb-data 별도 clone 준비

이 단계는 `--once`(`--dry-run` 제외), `--prune`이 쓴다. `--once --dry-run`은 §4.

1. **origin·branch 결정**(§2.3): 서버 kb-data의 origin URL(상대 경로는 절대로), branch(detached HEAD면 실패). 실패하면 회차 실패(exit 1).
2. **clone이 없으면** 만든다: `git_remote` `git clone --no-tags --branch <kb-branch> -- <origin> <data>/raw-sync/kb-data`.
3. **clone이 있으면 먼저 점검**한다.
   - **불완전 clone**(`.git`이 없거나 `rev-parse --verify -q HEAD`가 실패)이면, 지울 commit이 없으므로 삭제 후 재clone한다(미푸시 commit이 있으면 HEAD가 유효하므로 이 분기에 오지 않는다). 원본 캐시 `repos/<name>`도 같은 기준(`.git` 없음·HEAD 실패)이다. 방금 만든 clone의 HEAD가 없으면(origin에 commit이 없음) 오류로 중단한다.
   - `remote.origin.url`이 위 origin URL과 다르거나 현재 branch가 kb-branch와 다르면(서버 kb-data의 origin·branch가 바뀐 경우): **미푸시 commit**(`git rev-list --count HEAD --not --remotes`)이 있으면 **이 회차를 실패**로 하고 "미푸시 commit이 있어 origin/branch 변경을 반영하지 못함"을 알린다(운영자가 처리, §5.3). 없으면 삭제 후 재clone한다.
4. **정리 후 갱신**: 이 clone은 raw-sync 전용이라 사람의 작업이 없다. 남은 미커밋 변경을 버린다(`git reset --hard HEAD`, `git clean -fd`). 이어서 `git_remote` `git pull --rebase`. 실패하면 **`git rebase --abort`를 `check=False`로** 실행(rebase가 시작도 안 된 인증·네트워크 오류에서는 `abort`가 `fatal: No rebase in progress?`(exit 128)로 실패하지만 원래 오류 메시지를 덮지 않는다. `wiki_build.build.Git.pull`과 같은 처리)하고 **그 회차는 실패**(exit 1)로 끝낸다.
5. **author 설정**: commit과 rebase가 쓰도록 이 clone의 로컬 설정을 **매 실행 지정**한다: `user.name = kb-raw-sync`, `user.email = kb-raw-sync@localhost`. 실측: 전역 설정이 없으면 `git commit`이 `Author identity unknown`으로 실패한다. `wiki_build.build.Git.commit`은 author를 지정하지 않는다. commit과 add에는 `-c core.autocrlf=false`를 붙여 줄바꿈이 바뀌지 않게 한다.

**미푸시 commit의 push는 여기서 하지 않는다**(§3.5의 종료 시점 한 번으로 통합). 시작 때 push했다가 새 변경이 있는 회차에서 한 번 더 push하는 이중 push를 없애기 위해서다.

### 3.4 상태 파일 `raw-data/<name>/.raw-sync.json`

```json
{
  "version": 1,
  "repo": "https://github.example.com/team/l1-skill-and-data.git",
  "branch": "main",
  "paths": ["data/l1", "data/common"],
  "include": ["*.md"],
  "exclude": ["**/draft/**", "*.tmp.md"],
  "sha": "0123abcd...(전체 40자)",
  "trees": {"data/l1": "<tree id>", "data/common": "<tree id>"},
  "synced_at": "2026-12-25T01:30:00+09:00",
  "files": {"data/l1/tx/a.md": "<sha256>", "data/common/b.md": "<sha256>"}
}
```

- `files`의 키는 `raw-data/<name>/` 기준 상대 경로(NFC), 값은 파일 내용(원본 바이트)의 sha256이다.
- **유효**: JSON으로 파싱되고 위 필드가 모두 있다. 아니면 **손상**이다.
- **손상 처리**: 상태 파일이 있으면(내용이 깨졌어도) **raw-sync 소유 폴더**로 인정한다. 손상은 "상태 없음"으로 보고 **재동기화**하며(건너뛰기 판단을 모두 불일치로 둔다) 경고(`.raw-sync.json 손상: <name>`)를 남긴다. 파일 내용은 원하는 집합과 바이트 비교로 맞추므로 실제 변경이 없으면 파일은 바뀌지 않고 상태 파일만 새로 쓰인다.
- 상태 파일은 **commit에 포함**된다(clone이 여러 번 만들어져도 상태가 유지되고 서버·사람이 마지막 동기화를 볼 수 있다).
- `.md`가 아니라서 빌드가 읽지 않는다. **구현 확인**: 통합 시험이 `sources/` 아래에 `.raw-sync.json`이 나타나지 않음을 확인한다(§9 "빌드와의 통합").
- 상태 파일이 있는 `raw-data/<name>/` 폴더만 "raw-sync 소유"로 본다(§3.6). `paths`는 첫 구성요소가 `.raw-sync.json`이면 설정 단계에서 거부되므로(§2.2) 원본 파일과 상태 파일이 겹치지 않는다.
- **기존 폴더와 이름 충돌**: `raw-data/<name>/`가 이미 있는데 **상태 파일이 없으면** 사람이 만든 폴더이므로 그 항목을 거부한다(§3.2 0단계).

### 3.5 commit·push와 오류 격리

**commit**: 변경된 항목(파일이 바뀌었거나 상태 파일만 바뀐 항목)이 하나 이상이면 **한 회차에 commit 한 개**를 만든다.

```text
chore(raw): sync l1-data@0123abc, rf-data@4567def

l1-data: 추가 3, 변경 2, 삭제 1
rf-data: 추가 0, 변경 1, 삭제 0
```

- 제목은 변경된 항목만 `<name>@<원본 short sha>`로 나열한다(Conventional Commits의 `chore(raw):`). 설정만 바뀐 항목은 본문에 `추가 0, 변경 0, 삭제 0`으로 나온다.
- `git add -A -- raw-data/<name>`을 **변경된 항목만** 대상으로 한다(`wiki_build.build.Git.commit(paths, message)`처럼 지정한 경로의 변경만 담는 방식이 이미 있다).
- 변경이 없으면 commit하지 않는다(건너뜀 항목만 있는 정상 회차).

**push — 종료 시점 1회**: 항목 처리와 commit이 끝난 뒤, `git rev-list --count @{u}..HEAD`가 0보다 크면(이번 회차 commit **또는** 이전 회차에서 push하지 못한 commit) `git_remote` `git push -q`를 한다. 모든 항목이 건너뜀이어도 미푸시 commit이 남아 있으면 올라간다. **거부되면** `pull --rebase`(실패 시 `rebase --abort`(`check=False`) 후 회차 실패) 후 **1회 재시도**한다(`wiki_build.build.Git.push`와 같은 동작). 그래도 실패하면 exit 1이고 commit은 clone에 남아 다음 회차의 같은 단계에서 push된다. 서버의 wiki 빌드도 같은 origin에 push하므로 거부는 정상적으로 일어날 수 있다. 일부 항목이 실패한 회차에서도 성공한 항목의 commit은 push한다.

**항목 오류 격리**: 한 항목이 실패(인증·네트워크·검증·timeout·안전장치)해도 **다른 항목은 계속** 진행한다. 쓰기 단계 실패는 롤백하고(§3.2), 이유를 로그(`ERROR`)로 남긴다. **성공한 항목만 commit**하고 종료 코드는 1이다.

### 3.6 config에서 지운 항목

- raw-sync가 소유한 폴더(`raw-data/<name>/`에 `.raw-sync.json`이 있음)인데 `config.yaml`에 그 `name`이 없으면 **폴더를 남기고 동기화만 멈춘다.** 실행할 때마다 `WARNING`으로 알린다(종료 코드에는 영향 없음). `--status`에도 "config에 없음"으로 보인다.
- 실제 삭제는 **`--prune <name>`**으로만 한다(§4). 자동으로 지우지 않는 이유: `config.yaml`을 잘못 고치거나 branch를 바꿔 항목이 잠깐 빠졌을 때 문서가 지워지면 wiki 페이지가 사라지고, 삭제가 push된 뒤에는 감소율 안전장치(§1)까지 밟아야 한다.
- **상태 파일이 없는 폴더(사람 폴더)는 절대 건드리지 않는다.** `--prune`도 상태 파일이 있는 폴더만 지운다. 아직 config에 있는 항목은 거부한다(바로 다시 만들어지므로).

---

## 4. CLI

`python -m collector.raw_sync [--config ...] <동작> [옵션]` (`--config`는 다른 CLI와 같다: `--config` → `KB_CONFIG` → `./config.yaml`).

| 동작 / 옵션 | 설명 |
|---|---|
| `--check` | config 검증 + 항목별 원본 접속 확인(`git ls-remote --heads -- <repo> refs/heads/<branch>`: 접속·인증·branch 존재) + kb-data origin 접속 확인(`refs/heads/<kb-branch>`, detached HEAD 거부). 파일을 만들거나 바꾸지 않는다. `include`가 `.md`가 아닌 패턴이면 경고. git 버전이 2.37 미만이면 경고. 하나라도 실패면 exit 1 |
| `--once` | 동기화 1회(§3.1). cron이 부르는 형태 |
| `--once --dry-run` | 항목별 **추가/변경/삭제 파일 목록만** 출력. §4.1 |
| `--once --accept-empty <name>` | 이름의 항목만 빈 집합 안전장치(§3.2 5단계)를 넘긴다. **여러 번 지정 가능**(`action="append"`). 이름은 `config.yaml`의 항목이어야 한다(아니면 옵션 오류, exit 2) |
| `--status` | 항목별 마지막 반영 sha(`sha`)·시각(`synced_at`)·파일 수와, config에 없는 **고아 폴더**(상태 파일은 있는데 config에 없음)를 표시. 네트워크를 쓰지 않고 kb-data clone의 상태 파일만 읽는다 |
| `--prune <name>` | 고아 폴더 삭제(§4.2) |

**`--check`의 branch 확인** (P1-4): `ls-remote`는 원격에 branch가 없어도 **exit 0과 빈 출력**을 내고(실측), 패턴이 접미사로 일치해 `main`을 물으면 `refs/heads/feature/main`도 돌려준다(실측: `main`을 물었을 때 `refs/heads/feature/main`과 `refs/heads/main` 두 줄). 그래서 `refs/heads/<branch>`를 물은 출력에서 `<id>\t<ref>` 각 줄의 `<ref>`가 **정확히 `refs/heads/<branch>`인 줄이 1개**인지 확인한다. kb-data도 같다.

**옵션 조합**: `--check`, `--once`, `--status`, `--prune` 중 **하나만** 받는다(`argparse` 상호 배타). `--dry-run`과 `--accept-empty`는 `--once`에서만 쓸 수 있고, 둘을 함께 쓰는 것은 거부한다(dry-run은 빈 집합이면 "중단 대상"으로 표시만 한다). 위반하면 usage 오류(exit 2). `--accept-empty` 이름이 `config.yaml`에 없을 때도 같다(exit 2). 반대로 **실행 중에 거부하는 경우**(`--prune`의 이름 형식 위반·config에 아직 있는 항목·`.raw-sync.json`이 없는 폴더·`../meta` 같은 이름)는 로그를 남기고 **exit 1**이다.

**출력·종료 코드**: 출력은 **사람용 텍스트**다(JSON 아님). **종료 코드**: 0 = 정상(건너뜀·`LockBusy` 포함), 1 = 실패 있음(항목 실패, push 실패, config 오류, `--check` 실패), 2 = 옵션 오류.

**`raw_sync`가 빈 리스트(또는 생략)일 때**:

| 동작 | 결과 |
|---|---|
| `--check` | **config 검증만** 하고 "raw_sync 항목 없음"을 출력, exit 0. kb-data origin은 확인하지 않는다 |
| `--once` | kb-data clone이 **없으면 아무것도 하지 않고** exit 0(clone도 만들지 않는다). 있으면 고아 경고(§3.6)만 한다(네트워크 없음) |
| `--status` | 항목 없음 + 고아 폴더 표시 |
| `--prune <name>` | 정상 동작(§4.2) |

**로그 마스킹**: 다른 CLI처럼 `setup_logging()`으로 시작하고 config 로드 뒤 `setup_logging(secrets.values())`로 시크릿을 `***`로 가린다(`common/env.RedactingFormatter`, `redact_secrets`). git의 stderr를 오류 메시지에 담을 때도 같은 치환을 거친다.

**구현 확인**: kb-data clone이 아직 없어도 `--status`는 config 항목마다 `<name>: 아직 동기화하지 않음`을 출력하고(항목이 없으면 `raw_sync 항목 없음`) 네트워크를 쓰지 않는다.

### 4.1 `--once --dry-run`

- `raw-sync.lock`을 잡는다(잡혀 있으면 로그 후 exit 0).
- **push·`reset`·`pull`·commit을 하지 않는다.** kb-data clone이 없으면 clone하고(캐시 만들기), 있으면 **`fetch`만** 한다. 원본 캐시 `repos/<name>`의 clone·fetch·blob 프리페치는 한다(캐시일 뿐 `raw-data/`를 바꾸지 않는다).
- 비교 대상은 작업 트리가 아니라 **`origin/<kb-branch>`의 `raw-data/<name>` 트리**다. `git ls-tree -r -z --full-tree origin/<kb-branch> -- raw-data/<name>`의 각 blob을 kb-data clone(전체 clone이라 로컬에 있다)에서 `git cat-file --batch`로 읽어 **sha256**으로 만들고, 원하는 집합 각 파일의 sha256과 비교해 추가/변경/삭제를 낸다(구현 확인: 상태 파일의 `files`와 같은 형식이라 작업 트리 경로와 코드를 공유한다. blob id(`sha1("blob <크기>\0" + 내용)`) 비교로 해도 결과는 같다). 상태 파일도 같은 트리에서 `cat-file`로 읽어 건너뜀 판단(§3.2 3단계, 파일 비교 부분은 이 트리 기준)을 한다. symlink(`120000`)는 작업 트리의 symlink처럼 불일치로 본다. 같은 방식이라 `raw-data/`·`.git`·상태 파일이 바뀌지 않는다.
- kb-data clone에 **미푸시 commit이 남아 있으면** 그 사실을 출력에 적는다(비교 기준이 origin이라 그 commit은 반영되지 않았다).
- 빈 집합 안전장치에 걸리는 항목은 "중단 대상(`--accept-empty <name>` 필요)"으로 표시한다. 실패하는 항목(경로 없음 등)은 오류로 표시하고 exit 1.

### 4.2 `--prune <name>`

1. `<name>`이 `^[a-z0-9][a-z0-9-]*$`가 아니면 거부한다(exit 1, `../meta` 같은 경로 탈출 차단).
2. `raw-sync.lock`을 잡고 §3.3의 clone 준비(없으면 clone 후 진행)를 한다.
3. `raw-data/<name>/`에 `.raw-sync.json`이 **있어야** 한다(없으면 사람 폴더이므로 거부). `config.yaml`에 **아직 있는 항목은 거부**한다(둘 다 exit 1). 구현은 config 항목 거부를 clone 준비보다 먼저 한다.
4. `git rm -r -q -- raw-data/<name>` 후 commit `chore(raw): prune <name>`, push(§3.5와 같은 재시도).
5. `<data>/raw-sync/repos/<name>/` 캐시를 삭제한다(큰 repo 캐시가 남지 않게).
6. 로그로 알린다: "다음 wiki 빌드에서 유효 페이지 감소율(`wiki.max_page_drop_percent`)에 걸려 중단될 수 있음. 의도한 삭제면 `python -m wiki_build.build --accept-drop`".

---

## 5. 운영

### 5.1 cron

```cron
15,45 * * * *  cd /srv/kb/kb-server && timeout -k 60 20m .venv/bin/python -m collector.raw_sync --once
0 1 * * *      cd /srv/kb/kb-server && timeout -k 60 100m .venv/bin/python -m wiki_build.build
```

- raw-sync는 `:15`, `:45`에 돌려 `*/30`(`:00`, `:30`)으로 도는 `collector.sync`와, 01:00 `wiki_build.build`와 **시각이 겹치지 않게** 한다. 00:45 동기화가 01:00 빌드 전에 끝나 push 경합도 줄어든다. 빌드 줄은 `README.md`의 `timeout -k 60 100m`과 같다.
- 반영은 **다음 nightly 빌드**다. 동기화가 거의 필요 없는 환경이면 nightly 30분 전 1회(`30 0 * * *`)로 충분하다.
- 동기화 직후 바로 빌드해 즉시 반영하려면 같은 줄에 빌드를 이을 수 있다. 다만 변경이 있을 때마다 LLM이 호출되고 빌드 시간이 길어진다(§10.2). 1차는 권장하지 않는다.
- `cd`가 필요한 이유와 줄 분리 원칙은 v02 §9.1과 같다(cron이 HOME에서 실행되기 때문).
- raw-sync와 wiki 빌드는 서로 다른 잠금을 쓰므로 겹쳐 실행돼도 안전하다(빌드는 서버 kb-data, raw-sync는 별도 clone). 빌드가 도는 중 raw-sync가 push해도 빌드의 push는 `pull --rebase` 재시도로 흡수된다(`Git.push`).

### 5.2 `meta/features.yaml`

module·적용 범위가 걸리려면 `meta/features.yaml`의 `docs`에 **`<name>/<path>/...` 경로**를 적어야 한다(v02 §4.1 7번 "적용 범위 머리말", `db/search_index.py`의 `source_documents`·`source_module`). 빌드에서 원본 경로는 `raw-data/` 기준 상대 경로이기 때문이다.

```yaml
features:
  feature-a: {from: X, until: Y, modules: [L1/TX], docs: [l1-data/data/l1/tx/feat-a.md]}
```

**`module-map.yaml`에는 등록하지 않는다.** `module-map.yaml`은 **코드 경로 전용**이다. `match_path_to_module`의 호출처 4곳(`collector/github.py:90`, `collector/perforce.py:74`, `mcp_server/tools.py:217`, `mcp_server/tools.py:275`)이 모두 코드 파일 경로(commit 파일·사용자가 준 코드 path)를 넘긴다. v01의 "`module-map.yaml` 경로 규칙도 접두어를 포함해야 한다"는 문장은 사실이 아니어서 삭제했다.

### 5.3 kb-data 안내와 복구 절차

**안내**: `raw-data/<name>/`은 raw-sync가 관리하므로 직접 수정하지 않는다는 안내를 `scripts/init_kb_data.py`의 `FILES`에 넣는다. 현재 템플릿에는 README가 없고 `AGENTS.md`(자동 생성 폴더·llm-notes 편집 금지 안내)가 있으므로 **그 `AGENTS.md`에 한 줄을 추가**한다(README를 새로 만들지는 구현 때 결정).

- 추가할 줄 예: ``- `raw-data/<name>/`(안에 `.raw-sync.json`이 있는 폴더)은 raw-sync가 원본 repo에서 가져온다. 직접 고치지 않는다.``
- `init_kb_data`는 **이미 있는 파일을 덮어쓰지 않으므로**(`open(..., "x")`) 이미 운영 중인 kb-data의 `AGENTS.md`에는 반영되지 않는다. 그 경우 운영자가 한 번 손으로 추가한다.

**복구 절차** — raw-sync가 계속 실패할 때(예: 누군가 kb-data 원격의 `raw-data/<name>/`을 직접 고쳐 push해, raw-sync의 미푸시 commit이 rebase 충돌로 매 회차 실패하는 경우. 실측: 충돌하는 미푸시 commit이 있으면 `pull --rebase`가 매번 exit 1):

1. 로그에서 원인을 확인한다(`pull --rebase 실패`, `미푸시 commit이 있어 ...` 등).
2. cron을 잠시 멈추거나 실행 중이 아닌 것을 확인한다.
3. `<data>/raw-sync/kb-data/`를 삭제한다. 미푸시 commit은 사라지지만 `raw-data/<name>/`은 원본에서 언제든 다시 만들어지므로 손실이 아니다.
4. `python -m collector.raw_sync --once`를 다시 실행한다(clone부터 새로 만든다).
5. `<data>/raw-sync/repos/<name>/`이 이상하면 삭제해도 안전하다(다음 실행이 다시 받는다).

### 5.4 컨테이너

Docker/컨테이너 환경에서도 같다. 이미지에 git 2.37 이상이 있어야 하고 부분 clone(`--filter=blob:none`)·`fetch --stdin`을 쓴다. 작업 폴더(`<data>/raw-sync/`)는 컨테이너 밖 볼륨에 두어 재시작해도 캐시가 유지되게 한다.

---

## 6. UI 결정

**1차는 UI를 만들지 않는다.** CLI(`--check`, `--once --dry-run`, `--status`)로 대신한다.

- 항목을 추가하는 사람은 관리자 소수이고 변경 빈도가 낮다.
- `config.yaml`은 Git 이력·리뷰·되돌리기가 이미 가능하다. UI는 이 장점을 버리고 별도 저장소(설정 이중화)가 생긴다.
- 웹 UI는 인증·권한, 설정 동시 수정, **쓰기가 가능한 관리 화면 노출 위험**(원본 repo URL과 토큰 사용 범위를 바꿀 수 있는 화면)을 새로 떠안는다. MCP 서버는 읽기 전용으로 두는 것이 v02의 방침이다.
- **재검토 조건**: 비개발자가 항목을 추가해야 하는 요구가 생길 때, 또는 대상 수가 늘어 `config.yaml` 관리가 어려워질 때. 그때는 CLI를 감싸는 관리 화면으로 시작한다(설정을 새로 만들지 않고 CLI를 호출).

---

## 7. 검토했으나 택하지 않은 방식

| 방식 | 택하지 않은 이유 |
|---|---|
| **git submodule / subtree** | 원본 repo 전체를 참조한다(큰 repo의 skill·불필요한 파일까지). 서버의 pull 흐름(`prepare_git`의 `git pull --rebase`)에 submodule 갱신이 끼어들고 pointer commit이 따로 필요하다. 형식(`.md`만)·UTF-8 필터를 걸 수 없어 non-UTF-8이 있으면 빌드가 실패한다(§1). 폴더 단위 삭제 동기도 submodule로는 표현하기 어렵다 |
| **wiki 빌드 0단계에서 복사** | 빌드가 서버 kb-data의 `raw-data/`를 직접 바꾸면 v02 §1(서버는 기존 문서 수정 금지) 위반이고, 그 변경이 commit되기 전에 `dirty()` 검사에 걸려 다음 빌드가 "미커밋 변경으로 중단"된다. 원본 장애가 빌드 전체 실패로 번진다 |
| **서버 kb-data에 직접 복사** | 같은 이유로 `prepare_git`가 미커밋 변경을 사람 변경으로 보고 빌드를 중단한다(§9.2의 Confluence 내보내기 원칙) |
| **sparse-checkout + checkout으로 작업 트리를 받아 복사**(v01) | 원본의 `.gitattributes`(EOL·smudge)가 바이트를 바꾸고(실측), 작업 트리 생성 시 지연 fetch가 인증 없는 명령에서 실패할 수 있으며, cone 모드가 루트 파일도 받는다. `fetch --stdin` + `cat-file --batch`가 더 단순하고 바이트가 정확하다 |

---

## 8. v02 스펙에 반영할 변경 목록

이 문서가 확정되면 v02 본문에 아래를 반영한다(이 문서에서는 v02를 수정하지 않았다).

| v02 위치 | 변경 |
|---|---|
| §1 디렉토리 구조 | `collector/` 아래에 `raw_sync.py`(원본 repo 일부 폴더 → `raw-data/<name>/` 동기화), `common/` 아래에 `pathglob.py`(공용 glob). `tests/`에 `test_raw_sync.py` 추가 |
| §1 `kb-data` 경계 규칙 표 | `raw-data/<name>/`(`.raw-sync.json`이 있는 폴더): 관리 주체 **raw-sync(내보내기 도구)**, 수동 수정 금지. 기존 `raw-data/{confluence-data,...}` 행과 구분 |
| §2.1 `config.yaml` | `raw_sync: []` 키와 예시 |
| §2.2 검증 규칙 | `raw_sync` 항목 검증(이 문서 §2.2)과 `common/config.py` 로더의 선택 키·리스트 처리. **"모든 항목 필수" 원칙의 예외 명시**(`raw_sync` 생략 가능) |
| §2.4 `common/meta.py` | glob 의미론을 `common/pathglob.py`로 추출(동작 불변) |
| §2.6 잠금 표 | `<data>/raw-sync.lock` 행: raw-sync(`--once`, `--once --dry-run`, `--prune`) 중복 실행 방지, 못 얻으면 로그를 남기고 **exit 0** |
| §9.1 cron 예시 | raw-sync 줄 추가(이 문서 §5.1) |
| §9.2 시작 전 확인 | `python -m collector.raw_sync --check` 항목 추가(원본 접속, branch 존재). 서버가 부분 clone(`--filter`)을 지원하는지 |
| README | "실행" 표에 `collector.raw_sync` 행, cron 예, 시험 표에 `test_raw_sync.py` 행, `config.yaml` 설명(`README.md` 39행 "모든 항목이 필요하고...")에 `raw_sync`는 생략 가능하다는 예외 한 줄 |
| `scripts/init_kb_data.py` | 템플릿 `AGENTS.md`에 안내 한 줄(§5.3). `DIRECTORIES`는 바꾸지 않는다(폴더는 동기화가 만든다) |
| `.env.example` | 변경 없음(`GIT_USER`/`GIT_TOKEN` 재사용) |
| `tests/test_common_config.py`, `tests/test_config_boundary_accept.py` | `raw_sync` 생략·`[]`·검증 시험 추가(§9). 나머지 시험은 `example_config()` 덕분에 수정 불필요 |
| 구현 단계(§8) | 단계 추가 대신 이 문서의 부록 A를 따른다 |

---

## 9. 시험 (`tests/test_raw_sync.py`, 네트워크 없이 로컬 git repo로)

원본 repo와 kb-data origin을 `tmp_path`의 로컬 git repo(`git init`, `file://` 또는 경로)로 만든다. 부분 clone이 로컬 원본에서 동작하도록 원본 repo에 `uploadpack.allowFilter=true`를 설정한다(`--filter=blob:none` clone과 blob `fetch --stdin`이 이 설정만으로 동작함을 로컬 git 2.43에서 확인했다. `allowAnySHA1InWant`는 필요 없었다). 실제 네트워크·LLM은 쓰지 않는다. 기존 시험처럼 `GIT_ASKPASS`·`KB_GIT_*` 환경 변수는 `monkeypatch.delenv`로 비운다. 전역 git 설정이 없는 환경(`GIT_CONFIG_GLOBAL=/dev/null`)에서도 통과해야 한다(author 시험).

| 영역 | 시험 |
|---|---|
| config 검증 | `raw_sync` 키 **생략** → `[]`, `[]` 허용, `null`·리스트 아님 거부. `name` 형식 위반·중복·예약 이름 4개 각각. `paths`의 절대 경로·`..`·빈 문자열·앞뒤 공백·`.`·glob 문자·중복·포함 관계·**첫 구성요소 `.raw-sync.json`**. 정규화 값 저장(`"data/l1/"` → `"data/l1"`). `include` 빈 목록·`[`/`]` 포함. 모르는 키(최상위·항목). `repo`/`branch`/`name` 누락. **`repo`·`branch`의 선두 `-` 거부** |
| 공용 glob | `common/pathglob` 헬퍼: `**/draft/**`가 `draft/a.md`와 `data/draft/a.md`에 모두 일치, `data/l1/*.md`가 `data/l1/a.md`에는 일치하고 `data/l1/sub/a.md`에는 불일치, `/` 없는 패턴은 파일 이름 비교. 기존 `match_path_to_module` 시험이 그대로 통과(meta.py 동작 불변) |
| 첫 동기화 | 원본 폴더의 `.md`가 `raw-data/<name>/<path>/...`에 생기고 상태 파일이 만들어지며 kb-data origin에 commit 1개가 push된다. 메시지·본문이 §3.5 형식 |
| 변경·삭제 반영 | 파일 추가·수정·삭제·이름 변경이 모두 반영되고, 빈 폴더가 정리되며, 대상 폴더 밖 파일은 그대로다 |
| 건너뜀 | 변경이 없으면 commit이 생기지 않는다. `paths` 밖 commit만 생겨 sha가 바뀌어도 commit이 생기지 않는다(tree id). 손으로 고친 대상 파일·**수동으로 놓은 symlink·추가 파일**은 다음 실행에서 원본대로 복구된다. `paths` 순서만 바꿔도 재동기화하지 않는다. 건너뜀 비교에서 `.raw-sync.json`은 제외된다 |
| 설정만 바뀜 | `include`·`exclude`·`branch` 변경으로 결과 파일이 100% 같으면 상태 파일만 갱신해 commit 1개(`추가 0, 변경 0, 삭제 0`)가 생기고, 다음 실행은 건너뛴다 |
| 여러 paths | 둘 이상의 `paths`가 원본 경로를 유지해 충돌 없이 들어간다. `paths`를 줄이면 빠진 쪽 파일이 삭제된다 |
| include/exclude | `*.md`만 가져온다. `/` 없는 패턴은 파일 이름, `/` 있는 패턴은 전체 경로로 매칭. exclude가 include보다 우선. include·exclude 변경이 상태 불일치로 재동기화된다 |
| 파일 종류 | symlink·서브모듈은 건너뛴다. NFD 파일명이 NFC로 저장된다. 정규화 후 이름이 같은 두 파일은 항목 실패. **`include` 밖 파일(`.png`)의 NFD/NFC 중복은 `.md` 동기화를 막지 않는다.** 디렉터리명과 파일명이 NFC로 겹치면 충돌 |
| non-UTF-8 | non-UTF-8 `.md`는 가져오지 않고 경고. BOM 있는 UTF-8은 가져오되 **바이트가 그대로** 인지 확인. 이미 있던 파일이 non-UTF-8로 바뀌면 삭제된다. **non-UTF-8 파일명**(`b"\xb0\xa1.md"`)은 경고 후 건너뛰고 항목은 성공 |
| 바이트 무변조 | 원본에 `*.md text eol=crlf`가 있어도 git blob 바이트(LF) 그대로 복사된다(작업 트리를 쓰지 않음). `core.autocrlf=true` 환경 변수에서도 같다 |
| blob 프리페치 | 파일이 여러 개여도 원격 접속(blob fetch)이 1회로 끝난다(`GIT_TRACE`로 lazy fetch 실행 수를 센다). 프리페치 뒤 `cat-file --batch`는 원본을 접근 불가로 만들어도 성공한다 |
| 빈 집합 | 이전 파일이 있다가 0개가 되면 중단(파일 유지, exit 1). `--accept-empty <name>`이면 비운다. **다른 항목의 안전장치는 풀리지 않는다**(항목 두 개 중 한 이름만 지정). 상태 파일이 깨진 폴더에서도 실제 파일 수로 동작. 첫 동기화 0개는 경고만 |
| `paths` 타입·존재 | `paths`가 원본에서 **파일(blob)** 이면 `폴더가 아님`, 없는 폴더는 `원본에 없는 폴더`로 각각 항목 실패(`--accept-empty`로 못 넘김). `-d` 출력만으로는 둘이 구분되지 않으므로 `-d` 없이 다시 묻는 경로를 시험한다. 포함 관계 경로는 설정 단계에서 거부 |
| 파일↔폴더 전환 | 원본에서 `data/a`가 파일 ↔ `data/a/b.md` 폴더로 바뀌어도 동기화가 성공한다(삭제 먼저). 대상 폴더 내 symlink 위에 쓰지 않고 링크 밖 파일이 바뀌지 않는다 |
| 롤백 | **첫 동기화** 항목이 쓰기 중 실패(예: 쓰기 오류 주입)해도 `git restore` 오류 없이 다른 항목이 정상 commit·push된다. 기존 폴더가 있던 항목의 실패는 HEAD 상태로 돌아간다(수정·추가·삭제 혼합). 이름 충돌 항목은 롤백·clean 없이 거부된다 |
| 이름 충돌 | 상태 파일 없는 같은 이름 폴더가 `raw-data/`에 이미 있으면 그 항목 거부(파일 변경 없음). 상태 파일이 있으나 JSON이 깨진 폴더는 소유로 인정되어 경고와 함께 재동기화된다 |
| config 삭제 항목 | 항목을 지워도 폴더가 남고 경고가 난다(exit 0). `--status`가 고아로 표시. `--prune`이 폴더를 삭제 commit(`chore(raw): prune <name>`)·push하고 `repos/<name>` 캐시를 지운다. config에 있는 항목·상태 파일 없는 폴더·`../meta` 같은 이름의 `--prune`은 거부 |
| 캐시 변경 | 기존 `repos/<name>`이 있는 상태에서 `config.repo` URL이 바뀌면 재clone한다. `branch`가 바뀌면 같은 캐시에서 새 branch를 받는다. 원본 force-push(이력 재작성)를 따라간다. 반쯤 만들어진 `repos/<name>`(빈 폴더/빈 `.git`)이 있으면 자동으로 재clone 후 성공 |
| kb-data clone | 서버 kb-data가 detached HEAD면 실패. origin URL이 상대 경로면 `paths.kb_data` 기준 절대 경로로 쓴다. 기존 clone의 origin/branch가 서버와 다르면(미푸시 commit 없음) 재clone, 미푸시 commit이 있으면 그 회차 실패. 불완전 clone은 재clone |
| push | origin이 먼저 앞서가 push가 거부되면 `pull --rebase` 후 재시도로 성공. 계속 실패하면 exit 1이고 다음 회차 종료 시점에 남은 commit이 push된다. **push는 회차당 1번만**(시작 때 선행 push 없음). 모든 항목이 건너뜀이어도 미푸시 commit이 있으면 push |
| rebase 충돌 | 충돌하는 미푸시 commit이 있으면 `rebase --abort` 후 회차 실패(exit 1), 작업 트리가 rebase 도중 상태로 남지 않는다. clone 삭제 후 재실행하면 성공(복구 절차) |
| 오류 격리 | 한 항목의 원본 접속 실패(없는 repo)에도 다른 항목은 동기화·commit되고 exit 1. 실패 항목의 폴더는 되돌려진다 |
| timeout | 응답하지 않는 원격(예: `remote.origin.uploadpack`을 오래 자는 명령으로 지정한 repo)에서 `GIT_TIMEOUT`을 짧게(2초) 바꾼 시험이 "git fetch 시간 초과"를 항목 실패로 처리하고 다른 항목은 계속하며, 하위 프로세스(`sleep`)까지 정리되어 시험이 제한 안에 끝난다. **구현 확인**: 처음 만들 때는 `uploadpack.packObjectsHook`(보호된 설정 범위 문제로 추정, 호출되지 않음)을 쓰는 대신, 이미 만든 캐시의 `remote.origin.uploadpack`을 hang 스크립트로 바꿔 fetch를 멈추게 했다 `git_remote`에 `http.lowSpeedLimit`·`lowSpeedTime`이 항상 붙는다 |
| dry-run | `--once --dry-run`이 추가/변경/삭제 목록을 출력하고 kb-data clone의 `raw-data/`·commit·상태 파일·HEAD가 바뀌지 않는다. **미푸시 commit이 남아 있어도 push하지 않는다.** `raw-sync.lock`이 잡혀 있으면 아무것도 하지 않고 exit 0. 비교는 `origin/<branch>` 트리 기준 |
| 인증 | `GIT_TOKEN`이 있으면 `git_remote`로 실행하는 **모든** 명령(`ls-remote`·`clone`·`fetch`·`fetch --stdin`·`cat-file`·`pull`·`push`)에 `GIT_ASKPASS`/`KB_GIT_TOKEN`과 `credential.helper=`·`http.followRedirects=false`가 전달되고 명령행·`.git/config`에 토큰이 없다. 없으면 `GIT_ASKPASS`를 만들지 않는다. 오류 로그에 토큰이 `***`로 가려진다 |
| 인젝션 방지 | 선두 `-`인 `repo`/`branch`는 설정 단계에서 거부. 모든 git 호출이 `--`를 쓴다(인자 목록 시험) |
| author | 전역 git 설정이 없어도 clone에서 commit·rebase가 성공한다(`kb-raw-sync <kb-raw-sync@localhost>`) |
| 잠금 | 잠금이 잡혀 있으면 아무것도 바꾸지 않고 exit 0(`--once`, `--once --dry-run`, `--prune`) |
| `--check` | 접속 가능한 repo, **없는 branch**(exit 0 빈 출력), **접미사만 같은 `feature/main`**, 없는 repo를 구분해 보고. kb-data detached HEAD 실패. `raw_sync: []`이면 config 검증만 하고 exit 0 |
| 옵션 조합 | `--accept-empty`·`--dry-run`을 `--once` 없이 쓰거나 둘을 함께 쓰면 exit 2. 동작 옵션 둘 이상은 exit 2. `--accept-empty` 이름이 config에 없으면 오류 |
| 빈 설정 | `raw_sync: []`이고 kb-data clone이 없으면 `--once`가 아무것도 하지 않고 exit 0(clone도 안 만듦). clone이 있고 고아 폴더가 있으면 경고만 |
| 빌드와의 통합 | 동기화한 `.md`를 `wiki_build.build`(`--skip-compile` 또는 mock `runner`)가 `sources/<name>/<path>/...`로 가져가고, 원본에서 삭제한 뒤 다시 동기화·pull하면 `sources/`에서도 삭제된다. 상태 파일 `.raw-sync.json`은 `sources/`에 나타나지 않는다. non-UTF-8을 걸렀기 때문에 빌드가 실패하지 않는다. `features.yaml`의 `docs`에 `<name>/<path>/...`를 등록하면 적용 범위 머리말이 붙는다 |

---

## 10. 결정 기록 / 열린 항목

### 10.1 결정 (사용자 미응답, 권장안 채택, 변경 가능)

| # | 결정 | 이유 |
|---|---|---|
| ① | config에서 항목을 지우면 **폴더 유지 + 경고 + `--prune`으로 수동 삭제** | 설정 실수로 wiki 페이지가 사라지는 것을 막는다(§3.6) |
| ② | `include` 기본값은 **`["*.md"]`** | 빌드가 `.md`만 읽는다(§1) |
| ③ | (구현 판단) 건너뛰기 판단은 원본 commit sha가 아니라 **`paths`의 tree id** | sha는 `paths`와 무관한 commit에도 바뀌어 상태 파일이 불필요하게 바뀐다(§3.2). sha는 기록만 한다. sha 비교로 바꾸면 `paths`와 무관한 commit마다 상태 파일이 바뀌어 commit이 반복될 수 있다 |
| ④ | 원본 파일 경로를 `raw-data/<name>/` 아래에 **그대로 유지** | 여러 `paths`의 충돌 방지 |
| ⑤ | `raw_sync` 키는 **생략 가능(`[]`로 간주), 있으면 엄격 검증**. 저장소 `config.yaml`에는 `raw_sync: []`. v02 "모든 항목 필수" 원칙의 **예외** (리뷰 P2-2 안 A) | (a) `config.yaml`은 모든 프로세스가 공유하므로 필수로 하면 raw-sync를 안 쓰는 기존 운영 환경이 업그레이드 즉시 `ConfigError`로 멈춘다. (b) 필수 키 추가는 Conventional Commits 기준 `BREAKING CHANGE`로 major 버전을 올려야 한다. (c) 하위 호환을 지키면서도 키가 있으면 `null`·모르는 키를 거부해 오타 방지(v02 §2.2의 목적)는 유지한다. 필수로 되돌리려면 §8과 README에 업그레이드 절차(`raw_sync: []` 추가)를 넣고 major를 올린다 |
| ⑥ | 원본은 **작업 트리 없이** `fetch` → `ls-tree` → `fetch --stdin`(blob 일괄) → `cat-file --batch`로 읽는다(sparse-checkout·checkout·reset 미사용) | 저장된 바이트 그대로(`.gitattributes` 영향 없음), 원격 왕복 1회, 인증이 필요한 지점이 줄어든다(§3.2, 부록 B) |
| ⑦ | `branch` 변경 시 `repos/<name>`을 재clone하지 않고 새 branch ref를 fetch한다. `repo` URL 변경·불완전 clone은 재clone | 작업 트리·HEAD를 쓰지 않아 같은 repo의 다른 branch는 객체를 공유해도 안전하다 |

### 10.2 열린 항목

- `.md` 외 형식(yaml·json·txt)을 wiki 입력으로 변환할지. 지금은 `.md`만 의미가 있다(§1).
- 동기화 직후 wiki 빌드를 트리거할지(즉시 반영 vs LLM 비용·빌드 시간, §5.1).
- 동기화 결과를 빌드 보고서(`wiki-index/_report.json` 또는 `<data>/reports/build-*.json`)에 합칠지. 지금은 raw-sync 로그와 `--status`만 있다.
- **원본 repo가 force-push로 이력을 바꾼 경우**: `+refs/heads/<branch>:refs/remotes/origin/<branch>` fetch로 새 이력을 그대로 따라간다(이전 commit과의 연속성을 요구하지 않는다). 내용(`paths`의 tree id) 기준으로 비교하므로 이력이 바뀌어도 폴더 내용이 같으면 commit이 생기지 않는다. 대량 삭제가 섞이면 빈 집합·감소율 안전장치가 걸린다.
- 원본 repo마다 **다른 인증**(호스트가 다른 토큰)이 필요한 경우. 지금은 `GIT_USER`/`GIT_TOKEN` 하나다.
- 공통 git 호출 코드의 위치: `wiki_build/build.py`의 `Git`·`BuildError`와 §2.4의 두 헬퍼를 `common/`으로 옮겨 공유할지(이미 `git_auth`는 `common/git_auth.py`로 옮겨 `collector/github.py`가 다시 내보낸다), 아니면 `collector/raw_sync.py`에 두고 시작할지. `build.py`를 import하면 `db`·`common.llm`까지 딸려 들어온다. 1차는 `collector/raw_sync.py`에 두는 것을 권장한다.
- kb-data clone이 커질 때(`sources/`, `wiki/` 포함) `raw-data`만 sparse로 받을지(`--filter=blob:none --sparse`). 이 경우 `pull --rebase`·`rev-list` 동작을 다시 확인해야 한다.
- 한 파일의 최대 크기, 한 항목의 최대 파일 수 같은 상한(원본 오설정 방어). 지금은 빈 집합 안전장치만 있다.
- **첫 clone 시간**: 최초 clone은 `CLONE_TIMEOUT`(1800초)를 따로 쓰도록 구현했다(§2.4). 그보다 큰 원본은 운영자가 `repos/<name>`을 수동으로 먼저 clone해 두면 이후 `fetch`만 한다(README에 안내). 상수를 더 올릴지는 실제 크기를 보고 정한다.
- **서버가 부분 clone 필터를 지원하지 않을 때**: git은 경고만 내고 전체 clone을 할 수 있다(구현 때 확인). `--check`가 `uploadpack.allowFilter` 지원 여부를 알아낼 수 있는지.
- `include`/`exclude`의 대괄호 문자 클래스(`[abc]`)는 `_glob`이 지원하지 않아 거부한다. 필요해지면 헬퍼를 확장하되 `meta.py` 동작을 바꾸지 않도록 별도 결정한다.

---

## 부록 A. 구현 단계

순서대로 구현하고 각 단계의 시험이 통과한 뒤 다음으로 넘어간다(v02 §8과 같은 방식). `.venv/bin/python -m pytest`가 네트워크·실제 LLM 없이 통과해야 한다.

| 단계 | 내용 | 시험 |
|---|---|---|
| **1** config·검증·glob | `common/pathglob.py` 추출(`meta.py` 동작 불변), `common/config.py`에 `raw_sync` 선택 키·검증, `config.yaml`에 `raw_sync: []` | `tests/test_common_config.py`·`test_config_boundary_accept.py`(+ `test_raw_sync.py`의 config·glob) |
| **2** git 헬퍼·원본 캐시·파일 집합 | `git_remote`/`git_local`(인증·timeout), `repos/<name>` clone/검증/재clone/fetch, `ls-tree -d` 검증, `ls-tree -r` bytes 디코딩, 필터, blob 프리페치·`cat-file --batch` | `test_raw_sync.py`의 캐시 변경·파일 종류·include/exclude·non-UTF-8·바이트 무변조·blob 프리페치·paths 타입·인증·timeout |
| **3** 대상 동기화·상태 파일 | `raw-data/<name>/` 삭제→빈 폴더→추가·덮어쓰기, `.raw-sync.json`, 건너뜀 판단, 설정만 바뀐 경우, 이름 충돌, 롤백, 빈 집합 | 변경·삭제·건너뜀·여러 paths·파일↔폴더 전환·이름 충돌·롤백·빈 집합 |
| **4** kb-data clone·commit·push·잠금 | kb-data origin/branch 결정(상대 경로·detached HEAD), clone 준비·점검·재clone, author, commit 형식, 종료 시점 push 1회·재시도, 오류 격리, 잠금 | kb-data clone·push·rebase 충돌·오류 격리·author·잠금 |
| **5** CLI·문서 | `--check/--once/--dry-run/--status/--prune/--accept-empty <name>`, 옵션 조합·빈 설정, 로그 마스킹, README·`init_kb_data.py`·v02 반영(§8) | dry-run·config 삭제·`--check`·`--prune`·옵션 조합·빈 설정 |
| **6** 통합 시험 | raw-sync → wiki 빌드(mock runner) 통합, 삭제 동기화 | 빌드와의 통합 |

---

## 부록 B. 리뷰 v01 검증 결과

검증 환경: git 2.43.0, Python 3.12, 로컬 `file://` 원본(`uploadpack.allowFilter=true`)과 임시 폴더. "사실" = 스펙 v01 그대로 구현하면 문제가 발생함을 재현·확인함. 리뷰의 코드 줄 번호는 일부 어긋난다(예: `Git.restore_auto`는 `wiki_build/build.py:58-64`, `Git.pull`의 `rebase --abort`는 `:92`).

| 항목 | 판정 | 근거(실행 명령·결과 요약 또는 코드 위치) | v02 반영 위치 |
|---|---|---|---|
| **P1-1** 첫 동기화 `restore` 롤백 실패 | 사실 | `git restore --source=HEAD --staged --worktree -- raw-data/new` (HEAD에 없는 경로) → `error: pathspec 'raw-data/new' did not match any file(s) known to git`, exit 1. `git ls-tree --name-only HEAD -- raw-data/new` 출력 0줄. `wiki_build/build.py`의 `restore_auto`도 `ls-tree`로 확인 후에만 checkout. (`clean -fd` 단계의 효과는 권한 문제로 실행하지 못해 시험으로 고정하도록 남김) | §3.2 롤백, 0단계 |
| **P1-2** partial clone 지연 fetch 인증 누락 | 사실 | 부분 clone 후 원본을 `mv`로 접근 불가로 만들고: `checkout`·`reset --hard` → `fatal: could not fetch <oid> from promisor remote`, `cat-file blob origin/main:<path>` 동일. `sparse-checkout set`은 작업 트리가 없는 `--no-checkout` 상태에서는 원격이 필요 없고(exit 0), 작업 트리가 있으면 checkout을 하므로 접속한다(일부 정정). `git clone`·`pull`은 접속 명령 | §2.4(헬퍼·명령 표), §3.3 |
| **P1-3** `fnmatch` 규칙·예시 모순 | 사실 | Python 3.12: `fnmatchcase("draft/a.md","**/draft/**")`=False(`_glob`=True), `fnmatchcase("data/l1/sub/a.md","data/l1/*.md")`=True(`_glob`=False). `common/meta.py:26-31`의 `_glob`이 `**/`→`(?:.*/)?`, `**`→`.*`, `*`→`[^/]*`, `?`→`[^/]`. `_glob` 사용처는 `common/meta.py:89` 한 곳 | §2.2 glob 규칙·표, `common/pathglob.py` |
| **P1-4** `ls-remote` 빈 출력 exit 0·접미사 매칭 | 사실 | `git ls-remote --heads -- file://src nonexistent` → 출력 없음, exit 0. 원격에 `main`·`feature/main`이 있을 때 `... main` → `refs/heads/feature/main`·`refs/heads/main` 두 줄, `... refs/heads/main` → 1줄 | §4 `--check` |
| **P1-5** repo URL·kb-data origin/branch 변경, detached HEAD, 상대 경로 | 사실 | detached 상태에서 `git rev-parse --abbrev-ref HEAD` → `HEAD`. `remote.origin.url`을 `../rel.git`으로 두면 `git remote get-url origin` → `../rel.git`(기준 폴더에 따라 달라짐). repo URL 변경 무시는 v01 §3.2 1) 문구(기존 origin에서 fetch만)로 확인. 부분 clone의 다른 repo 객체 혼입 위험은 재현하지 않고 보수적으로 재clone으로 처리 | §2.3, §3.2 1), §3.3 |
| **P1-6** 파일↔디렉터리 전환·symlink 쓰기 | 사실 | Python: 폴더 위에 `write_text` → `IsADirectoryError`, 파일 위에 `mkdir` → `FileExistsError`, symlink 위에 `write_text` → 링크 대상 파일이 `orig`→`changed`로 바뀜 | §3.2 6단계 |
| **P2-1** dry-run 잠금 누락·미푸시 push 부작용 | 사실 | v01 §4가 dry-run에 잠금을 명시하지 않았고 §3.3이 "미푸시 commit을 먼저 push"를 공통 단계로 둠(문서 대조). 코드 재현 대상 아님 | §3.1, §4.1 |
| **P2-2** `raw_sync` 필수 → Breaking Change | 사실 | `common/config.py`의 `load_config`가 `_check_keys(data, SCHEMA, "config")`로 모든 최상위 키를 필수로 검사하고 `SCHEMA`는 매핑 섹션만 가정. `load_config`는 collector·wiki_build·mcp_server·case_builder·db가 모두 호출. 따라서 필수 키 추가는 기존 `config.yaml`을 즉시 실패시킴 | §2.1, §2.2, §10.1 ⑤ |
| **P2-3** `paths` 타입 검증·`.raw-sync.json` 충돌·정규화 저장 | 사실(보정 있음) | 폴더가 아닌 `paths`: 체크아웃된 cone 모드 repo에서 `git sparse-checkout set data/a/f1.md` → `fatal: '...' is not a directory`, exit 128(작업 트리가 없는 `--no-checkout` 상태에서는 exit 0이라 리뷰 재현은 체크아웃 후에만 성립). `ls-tree -d`는 폴더 `040000 tree`를 내고 **없는 경로와 파일 경로는 모두 출력 없음**(이 항목의 이전 판은 파일이 `100644 blob`으로 나온다고 잘못 적었다 → `-d` 없이 다시 물어 구분, §3.2 2). **보정**: `ls-tree -d`에 포함 관계 경로(`data/a`, `data/a/f1.md`)를 같이 주면 출력이 비어 있음(실측) → 출력 기대와 다르면 실패 취급. `.raw-sync.json` 경로 충돌·공백·순서는 논리 검토(v01 §2.2·§3.4) | §2.2, §3.2 2)·3) |
| **P2-4** rebase 교착·불완전 clone·선행 push 흐름 | 일부 사실 | 교착: 충돌하는 미푸시 commit 상태에서 `git pull -q --rebase`가 2회 연속 exit 1(사실). 불완전 clone: `git clone`은 실패하면 스스로 폴더를 지우지만(동작 확인은 못 함) `timeout -k`의 SIGKILL로 죽으면 남을 수 있어 방어가 필요, 빈 `.git`에서 `rev-parse --verify -q HEAD` exit 1, 비어 있지 않은 폴더에 `git clone` → `destination path already exists and is not an empty directory`(사실). 선행 push 실패 시 흐름·이중 push는 v01 §3.3·§3.5 문구 대조(사실) | §3.3, §3.5, §5.3 |
| **P2-5** `.gitattributes` 변조·non-UTF-8 파일명 | 사실 | 원본에 `*.md text eol=crlf`: 작업 트리 파일 `a\r\nb\r\n`, `git cat-file blob`은 `a\nb\n`. 파일명 `b"\xb0\xa1.md"`: `ls-tree -z` 원시 바이트 출력, `decode("utf-8")` 실패, `errors="replace"`로는 `��.md`. `wiki_build/build.py`의 `Git.run`이 `text=True, errors="replace"`(`:46-49`). **프리페치 방식 확정**: blob 6개에서 `cat-file` 개별 조회 = lazy fetch 6회, `sparse-checkout`+`checkout` = 1회(작업 트리 생김), `fetch --stdin` = packfile 1회·작업 트리 없음, 이후 `cat-file --batch`는 원본 접근 불가에서도 성공, 재요청 시 packfile 없음 | §3.2 4), §10.1 ⑥ |
| **P2-6** `--accept-empty` 전역·`--prune`·CLI 계약 | 사실 | v01 §4가 `--accept-empty`에 이름 인자가 없고 `--prune`의 입력 검증·commit 메시지·캐시 정리·clone 선행·옵션 조합·출력·`raw_sync: []` 동작을 정하지 않음(문서 대조) | §4, §4.2 (구현으로 오류 코드 확정: 옵션 오류 2, 실행 중 거부 1) |
| **P2-7** git timeout 부재 | 사실 | v01은 "구현 때 확인"만 두고 cron `timeout -k 60 20m`만 있음(§5.1). 한 항목의 hang이 전체 상한을 소진하는 것은 논리상 성립(재현은 시험으로: §9 timeout. 구현 확인: `subprocess.run(timeout)`만으로는 하위 프로세스 파이프 때문에 대기하므로 `Popen`+`killpg`, §2.4) | §2.4 timeout, §9 |
| **P3-1** `module-map.yaml` 설명 오류 | 사실 | `grep match_path_to_module`: `collector/github.py:90`, `collector/perforce.py:74`, `mcp_server/tools.py:217`, `:275` 모두 코드 경로. 문서 module·범위는 `db/search_index.py:93-109`(`source_documents`, `source_module`)·`wiki_build/clean.py:182`(`_range_header`)가 `features.yaml`의 `docs`만 사용 | §5.2, §1 표 |
| **P3-2** 옵션 인젝션·`--no-tags`·tree 선비교·`rebase --abort`·author | 사실 | (1) `git ls-remote --upload-pack=true <repo>`는 옵션으로 해석되어 `fatal: Could not read from remote repository`; `-- --upload-pack=x`는 `strange pathname ... blocked`(`--` 사용 시 차단). (2) `clone`·`fetch` 모두 `--no-tags`와 `--`·명시 refspec으로 동작 확인(`clone -- <url>`, `fetch -- origin +refs/heads/...`). `collector/github.py`의 `fetch_mirror`도 `--no-tags`. (3) 이 설계는 checkout·reset을 쓰지 않아 해소(fetch 후 tree 선비교만). (4) `git rebase --abort`를 rebase 중이 아닐 때 실행하면 `fatal: No rebase in progress?`, exit 128 → `check=False`. (5) 전역 설정 없이 `git commit` → `Author identity unknown` | §2.2, §3.2 1)·3), §3.3 |
| **P3-3** 경계 조건 6건 | 사실 | (1) NFC 검사 시점·디렉터리/파일명 겹침, (2) 상태 파일 손상, (3) 건너뜀 비교에서 `.raw-sync.json` 제외·symlink·숨김, (4) 설정만 바뀐 경우 commit: v01 §3.2·§3.4 문구 대조(미정의). (5) README에는 `0 1 * * * ... timeout -k 60 100m ... wiki_build.build`가 있고 v01 §5.1 예시에는 없으며 `*/30`은 01:00에 빌드와 겹침. (6) **`tests/conftest.py:example_config()`가 저장소 루트 `config.yaml`을 읽고**(`test_common_config.py`·`test_config_boundary_accept.py`·`test_mcp_server.py`·`test_case_builder.py`가 사용) 거의 모든 시험이 그 경로로 설정을 만든다 → 키 생략 허용(⑤)이면 수정 없이 통과. **v01의 "시험의 설정 문자열이 모두 깨진다"는 서술은 과장이어서 정정** | §2.2, §3.2, §3.4, §5.1, §9 |
| **P3-4** 시험 시나리오 추가 | 사실 | P1~P3의 사실 항목에 대응하는 시험을 §9 표에 반영(첫 동기화 실패 롤백, 모든 원격 명령 인증, glob 경계, `--check` 정밀성, repo/branch 변경, 파일↔폴더·symlink, dry-run 안전성, paths 타입, 불완전 clone, `.gitattributes` 무변조, `--prune` 안전성, NFC 시점 등) | §9 |

사실이 아닌 항목은 **없다**(P2-4의 "반쯤 만들어진 clone"은 일부 사실로 보정, P2-3·P1-2는 재현 조건을 정정해 반영, P3-3.6은 리뷰가 맞고 v01의 서술이 과장이었음). 리뷰의 권장 수정과 다르게 반영한 곳은 결과 파일에 따로 적었다.
