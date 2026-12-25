# raw-sync 구현 스펙 (v02 보완 스펙, v01)

- 작성일: 2026-12-25
- **[v02 구현 스펙](sw-지식베이스-mcp-구현-spec-v02.md)을 바꾸지 않는다.** v02에 없는 `raw-sync`만 더하는 보완 스펙이다. 충돌하면 v02가 우선한다. v02에 반영할 변경은 §8에 모았다.
- 적용 범위: 큰 Git repo의 일부 폴더를 `kb-data/raw-data/<name>/`로 주기 동기화하는 수집기 `collector/raw_sync.py` 1개와 그 설정·시험·운영.
- 이 문서의 코드 인용(이름·동작)은 2026-12-25 기준 저장소 코드에서 확인했다. 코드에서 확인하지 못한 것은 **"구현 때 확인"** 으로 표시했다.
- 서버는 Linux, git 2.37 이상을 전제한다(v02 §9.2와 같다).
- **Non-Goals (1차 제외)**: `.md` 외 형식(yaml·json·txt) 변환, 동기화 직후 자동 wiki 빌드, 웹 UI, 원본 repo의 커밋 이력 보존(내용만 가져온다), 원본 repo별 별도 인증.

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
                │ 파일 집합 계산·복사·삭제           │         │  llmwiki compile: state.json 기준으로
                ▼                                  │         │    바뀐/새 문서만 재컴파일
   <data>/raw-sync/kb-data        별도 clone ───────┘         │  index·search.db·commit·push
        raw-data/<name>/ 를 원본과 같게 → commit
```

- **(1) raw-sync**: 원본 repo의 변경을 확인하고, 바뀌었으면 해당 폴더만 받아 `raw-data/<name>/`를 원본과 같게 만든다(추가·덮어쓰기·삭제). 서버 `kb-data`가 아니라 **별도 clone**에서 commit·push한다.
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
| §4.1 `clean.py` | 빌드는 `raw-data/**/*.md`만 읽는다(`clean.read_raw`: `raw_root.rglob("*.md")`, 대소문자 구분). 파일명은 NFC, 심볼릭 링크 금지(실제 복사본만). | `.md`가 아닌 파일은 빌드가 무시한다. 상태 파일 `.raw-sync.json`도 읽히지 않는다. 심볼릭 링크는 가져오지 않는다(§3.2). 파일명은 NFC로 정규화한다. |
| §4.1 `clean.py` | UTF-8이 아닌 `.md`가 하나라도 있으면 **빌드 전체가 실패**한다(`read_raw`가 `utf-8-sig` 디코딩 실패 시 `ValueError("UTF-8이 아닌 원본: ...")`를 내고, `run_build`가 이를 잡아 exit 1). | **raw-sync가 걸러야 한다.** `.md`는 UTF-8(BOM 허용)인지 검사해 실패 파일은 가져오지 않고 경고한다(§3.2). |
| §4 3단계, `checks.drop_exceeded` | 유효 페이지가 `wiki.max_page_drop_percent`(기본 20%) 넘게 줄면 4~6단계를 생략·복원하고 exit 1. `--accept-drop`으로만 통과한다. | 대량 삭제는 빌드가 한 번 더 막는다. 그러나 `raw-data/`는 복원 대상이 아니라서(`AUTO_PATHS`에 없음) 삭제 commit이 남은 채 빌드가 매일 중단된다. 이때 운영자가 `--accept-drop`으로 확인한다(§3.4의 `--accept-empty`는 그 앞단 안전장치다). |
| §2.6 | 잠금은 CLI 진입점에서 한 번만 잡는다. `index.lock`은 `search.db` 쓰기 전체, `build.lock`은 wiki 빌드 중복 방지. | raw-sync는 `search.db`와 서버 `kb-data`를 건드리지 않으므로 `index.lock`·`build.lock`을 잡지 않는다. 전용 `raw-sync.lock`만 쓴다. |
| §2.3 | Git 인증은 URL에 토큰을 넣지 않고 임시 `GIT_ASKPASS`로 전달한다. 로그·예외는 시크릿을 `***`로 치환한다. | `common/git_auth.git_auth`와 `common/env.setup_logging(secrets)`를 그대로 쓴다. |

---

## 2. 설정 (`config.yaml`)

### 2.1 스키마

새 최상위 키 `raw_sync:`(리스트). v02 §2.2의 "모든 항목 필수" 원칙에 맞춰 **키는 필수**이고 빈 리스트(`[]`)를 허용한다. 저장소 예시 `config.yaml`에는 `raw_sync: []`를 넣는다.

| 필드 | 필수 | 타입 | 설명 |
|---|---|---|---|
| `name` | 필수 | 문자열 | `raw-data/<name>/` 폴더 이름. 중복 불가 |
| `repo` | 필수 | 문자열 | 원본 repo URL. HTTPS 또는 SSH(`git@host:org/repo.git`, `ssh://...`) |
| `branch` | 필수 | 문자열 | 추적할 branch |
| `paths` | 필수 | 문자열 목록(1개 이상) | 원본 repo 기준 상대 폴더 |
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
| `raw_sync` | 리스트여야 한다(없거나 `null`이면 "필수 항목 없음"). 빈 리스트 허용 |
| 항목 | 매핑이어야 하고 모르는 키 거부, `name`·`repo`·`branch`·`paths` 누락 거부 |
| `name` | `^[a-z0-9][a-z0-9-]*$`. 항목 간 중복 금지. **예약 이름 금지**: `confluence-data`, `hld-srs-data`, `manual-data`, `llm-notes`(`scripts/init_kb_data.py`의 `DIRECTORIES`와 같은 이름) |
| `repo`, `branch` | 비어 있지 않은 문자열(`config._str`과 같은 기준) |
| `paths` | 1개 이상. 각 값: 비어 있지 않은 문자열, 절대 경로(`/`로 시작)·`\`·`..` 구성요소 금지, `*?[` 같은 glob 문자 금지(폴더 이름 그대로여야 한다). 정규화(`posixpath.normpath`, 끝의 `/` 제거) 뒤 `.`(= repo 전체)이면 금지. **정규화 후 중복 금지, 서로 포함 관계(`a`와 `a/b`)도 금지** |
| `include` | 문자열 목록, 1개 이상(비면 아무것도 안 가져오므로 거부). 선택이며 생략하면 `["*.md"]` |
| `exclude` | 문자열 목록(빈 목록 허용). 생략하면 `[]` |

**glob 매칭 규칙** (`fnmatch.fnmatchcase`, 대소문자 구분):

- 매칭 대상은 **원본 repo 루트 기준 POSIX 경로**(NFC 정규화, 예: `data/l1/tx/a.md`)다.
- 패턴에 `/`가 **없으면** 파일 이름(마지막 구성요소)만 비교한다(`*.md` → 모든 폴더의 `.md`).
- 패턴에 `/`가 **있으면** 전체 경로를 비교한다.
- `fnmatch`에서 `*`는 `/`도 포함해 매칭한다. 따라서 `**`와 `*`는 같다(`**/draft/**` → 경로 어디든 `draft` 폴더).
- 가져오는 파일 = (`paths` 중 하나 아래) **그리고** (`include` 중 하나와 일치) **그리고** (`exclude` 어느 것과도 불일치).
- `include`에 `.md`로 끝나지 않는 패턴이 있으면 `--check`가 경고한다. 빌드는 `.md`만 읽으므로(§1) 그런 파일은 `raw-data/`에 쌓이기만 한다.

> **구현 때 확인 — 로더 변경 필요**: `common/config.py`의 `SCHEMA`는 "섹션 이름 → 필드 검증기 매핑"이고 `load_config`가 `_check_keys(data[name], fields, name)`로 모든 섹션을 **매핑**으로 가정한다. `raw_sync`는 리스트이므로 `SCHEMA`에 넣지 못하고, 최상위 키 검사(`_check_keys(data, SCHEMA, "config")`)에 `raw_sync`를 따로 허용하는 처리와 항목 검증 함수가 필요하다. `cfg.raw_sync`는 `SimpleNamespace` 리스트(`name`, `repo`, `branch`, `paths`, `include`, `exclude`)로 돌려준다.
>
> **구현 때 확인 — 기존 설정 파일**: 키가 필수이므로 `raw_sync`가 없는 기존 `config.yaml`과 `tests/`의 설정 문자열·픽스처는 모두 "필수 항목 없음 raw_sync"로 실패한다. 저장소 `config.yaml`, README 예시, `tests/test_common_config.py` 등 설정을 만드는 시험을 같이 고쳐야 한다(어떤 파일인지는 구현 때 `grep`으로 확인).

### 2.3 작업 폴더 (새 config 키 없음)

`paths.data`(`<data>`) 아래에 경로 규칙으로 정한다.

| 경로 | 용도 |
|---|---|
| `<data>/raw-sync.lock` | 잠금 (§3.1) |
| `<data>/raw-sync/repos/<name>/` | 원본 repo **부분 clone**(sparse, blob 지연). 항목별 캐시 |
| `<data>/raw-sync/kb-data/` | kb-data **별도 clone**. origin은 서버 kb-data의 origin URL |

- 서버 kb-data의 origin URL은 `git -C <paths.kb_data> remote get-url origin`으로 읽는다. origin이 없으면 시작하지 않는다(`--check`도 실패).
- `<mirrors>`(collector가 쓰는 bare mirror)와는 별개다. 용도(전체 이력 vs 일부 폴더 내용)가 달라 공유하지 않는다.
- clone이 바라보는 branch는 서버 kb-data의 현재 branch와 같게 한다(구현 때 확인: `git -C <kb_data> rev-parse --abbrev-ref HEAD`).

### 2.4 인증

- `.env`의 `GIT_USER`/`GIT_TOKEN`(v02 §2.3)을 읽어 **원본 fetch와 kb-data push에 같은 방식으로** 적용한다. `wiki_build.build.SECRET_KEYS`처럼 `load_env(config.config_dir, ("GIT_USER", "GIT_TOKEN"))`로 필요한 키만 읽는다.
- `common.git_auth.git_auth(secrets)`(컨텍스트 매니저)가 토큰이 있으면 임시 `GIT_ASKPASS` 스크립트와 환경 변수(`KB_GIT_USER`, `KB_GIT_TOKEN`)를 만들고, 항상 `GIT_TERMINAL_PROMPT=0`을 준다. 토큰은 명령행·`.git/config`·URL에 남지 않는다.
- 토큰이 있을 때는 `wiki_build.build.Git.remote`와 같이 `-c credential.helper= -c http.followRedirects=false`를 붙인다(토큰 저장 방지, redirect된 호스트로 인증 전송 방지).
- `GIT_TOKEN`이 없으면 환경 그대로 실행한다(SSH 키, 로컬 경로 등). SSH URL에는 토큰이 쓰이지 않는다.
- **한계**: 토큰 하나를 원본 repo와 kb-data origin에 공통으로 쓴다. 두 곳이 다른 호스트·계정이면 한쪽은 SSH를 써야 한다(§10.2).

### 2.5 설정 반영 시점

`raw_sync` 항목의 추가·변경은 **다음 실행부터 자동 반영**된다. raw-sync는 cron으로 실행될 때마다 `config.yaml`을 읽으므로(MCP 서버와 달리 상시 프로세스가 아님) 서버 재시작이 필요 없다.

---

## 3. 동작 (`collector/raw_sync.py`, CLI `python -m collector.raw_sync`)

### 3.1 한 번의 실행

```text
1. config 로드·검증 (실패 시 exit 1)
2. <data>/raw-sync.lock 잠금 — 잡혀 있으면 로그를 남기고 exit 0
3. kb-data 별도 clone 준비 (§3.3)
4. 항목별 동기화 (§3.2) — 한 항목 실패는 격리
5. 변경이 있는 항목만 한 번에 commit → push (§3.5)
6. config에서 지워진 항목 경고 (§3.6)
7. 한 항목이라도 실패했거나 push가 실패했으면 exit 1, 아니면 exit 0
```

- **잠금**: `common.lock.file_lock(<data>/raw-sync.lock)`(timeout 0)을 쓴다. `LockBusy`면 "다른 raw-sync가 실행 중"을 로그로 남기고 **exit 0**으로 끝난다(다음 주기에 따라잡음, v02 §2.6의 `collector.sync`와 같은 정책). `index.lock`·`build.lock`은 잡지 않는다.
- 실행 중 비정상 종료해도 `flock`은 프로세스와 함께 풀린다(`file_lock`의 docstring).

### 3.2 항목별 동기화

한 항목의 순서이다. 어느 단계에서든 실패하면 그 항목은 **kb-data clone의 `raw-data/<name>/`를 되돌리고**(`git restore --source=HEAD --staged --worktree -- raw-data/<name>` 후 `git clean -fd -- raw-data/<name>`) 실패로 기록한다(§3.5 항목 오류 격리).

**1) 원본 부분 clone 준비** — `<data>/raw-sync/repos/<name>/`

- 없으면 만든다:

```bash
git clone --filter=blob:none --no-checkout --branch <branch> <repo> repos/<name>
git -C repos/<name> sparse-checkout set <paths...>
git -C repos/<name> checkout <branch>
```

- 있으면 sparse 설정을 config와 맞추고 최신으로 맞춘다:

```bash
git -C repos/<name> sparse-checkout set <paths...>        # paths가 바뀌었을 수 있다
git -C repos/<name> fetch origin <branch>
git -C repos/<name> reset --hard origin/<branch>           # force-push로 이력이 바뀌어도 따라간다
```

- `--filter=blob:none` + sparse로 **필요한 폴더의 blob만** 받는다(큰 repo에서도 skill 등 나머지 blob은 받지 않는다).
- 로컬 git 2.43으로 위 순서(부분 clone → sparse 지정 → checkout, paths 변경, fetch+reset, 원본의 파일 삭제 반영)가 동작함을 확인했다. 이 확인에서 알게 된 점:
  - `sparse-checkout set`은 기본이 **cone 모드**이고, cone 모드는 **repo 루트의 파일도 함께 checkout**한다. 루트 파일은 `paths` 밖이므로 가져오지 않고 무시한다(작은 파일이라 비용은 작다).
  - 작업 트리가 아니라 `git ls-tree -r -z --full-tree HEAD -- <paths>`가 대상 목록의 기준이다. `ls-tree`는 파일 모드를 주므로 심볼릭 링크(`120000`)와 서브모듈(`160000`)을 거를 수 있다.
- **구현 때 확인**: 브랜치가 없을 때·인증 실패·네트워크 지연의 오류 메시지, git 명령에 거는 timeout(cron의 `timeout`과 별개로 `subprocess` timeout을 둘지), `paths`에 있는 폴더가 원본에서 사라졌을 때 `ls-tree`의 동작(아래 3단계에서 실패로 처리).

**2) 변경 확인** — 건너뛸지 결정

상태 파일(§3.4)과 비교해 아래가 **모두 같으면** 이 항목을 건너뛴다(쓰기·commit 없음).

- `repo`, `branch`, `paths`, `include`, `exclude`가 상태 파일과 같다.
- `paths` 각각의 git tree id(`git rev-parse HEAD:<path>`)가 상태 파일의 `trees`와 같다.
- `raw-data/<name>/`의 실제 파일 목록이 상태 파일의 파일 목록과 같다(없어졌거나 늘어난 파일이 없고, 각 파일의 sha256이 같다. 누가 손으로 고쳤어도 다음 실행에서 되돌린다).

원본 repo의 commit sha(`git rev-parse HEAD`)는 상태 파일의 `sha`에 **기록**하지만 건너뛰기 판단에는 쓰지 않는다. 큰 repo에서는 `paths`와 무관한 commit이 계속 생겨 sha가 자주 바뀌는데, sha가 다르다는 이유만으로 상태 파일을 고쳐 쓰면 내용이 같은 commit이 반복되기 때문이다. 대신 `paths`의 tree id가 같으면 폴더 내용이 같다고 본다. 그래서 상태 파일의 `sha`는 "마지막으로 이 폴더의 변경을 반영한 원본 commit"이다.

> 지시안("원본 sha와 상태 파일의 sha가 같으면 건너뜀")과 다른 점이다. 의도(변경 없으면 무변경)는 같게 두고, sha 대신 tree id를 쓴다. 이유는 위와 같다. 단순한 sha 비교를 원하면 결정을 바꿀 수 있다(§10.1).

**3) 원하는 파일 집합 계산**

- 후보: `git ls-tree -r -z --full-tree HEAD -- <path>`(각 `paths`)의 결과. `core.quotePath=false`로 한글 경로를 그대로 받는다.
- **심볼릭 링크(`120000`)·서브모듈(`160000`)은 건너뛴다**(v02 §4.1의 "심볼릭 링크 금지"와 일관).
- `include`에 맞고 `exclude`에 안 맞는 것만 남긴다(§2.2 glob 규칙).
- 대상 경로: `raw-data/<name>/<원본 경로 그대로>`. 예: `data/l1/tx/a.md` → `raw-data/l1-data/data/l1/tx/a.md`. `paths`가 둘 이상이어도 충돌하지 않도록 **원본 경로를 유지**한다. 따라서 `sources/`에는 `l1-data/data/l1/tx/a.md`로 나타나고, `meta/features.yaml`의 `docs`에 적을 경로도 이 모양이다(§5.2).
- **파일명은 NFC로 정규화**한다. 정규화한 이름이 서로 같은 파일이 둘 이상이면 모호하므로 이 항목을 실패 처리한다.
- **`.md`(대소문자 구분, `clean.read_raw`와 같은 기준) 파일은 UTF-8(BOM 허용) 디코딩을 시험**한다. 실패한 파일은 **가져오지 않고** 경고(`UTF-8이 아님: <원본 경로>`)를 남긴다. 이 파일은 집합에서 빠지므로 이미 `raw-data/`에 있었어도 삭제 대상이 된다(§3.2 5단계). 내용은 **바이트 그대로** 복사한다(BOM 제거·줄바꿈 변환 없음. 서버 쪽 `.gitattributes`의 `* -text`와 같은 취지).
- `paths` 중 원본에 **없는 폴더**가 있으면 이 항목은 실패한다(오설정·원본 이동 의심). 4단계의 빈 집합 안전장치와는 별개이며 `--accept-empty`로 넘길 수 없다. 의도한 변경이면 `config.yaml`에서 그 경로를 지운다.

**4) 안전장치 — 빈 집합**

원하는 집합이 **0개**인데 상태 파일상 이전에 **1개 이상**이었으면 이 항목을 **중단**한다(경로 오설정·include/exclude 실수·원본 폴더 이동·UTF-8 오류 일괄 발생 의심). `--accept-empty`를 줬을 때만 진행한다. 처음 동기화(상태 파일 없음)에서 0개면 파일을 만들지 않고 경고만 남긴다.

**5) 대상 폴더를 원하는 집합과 같게**

kb-data clone의 `raw-data/<name>/` 안에서만 다음을 한다.

- **추가**: 집합에 있고 대상에 없는 파일을 쓴다.
- **덮어쓰기**: 대상의 내용(sha256)이 다른 파일을 덮어쓴다.
- **삭제**: 대상에 있는데 집합에 없는 파일을 지운다. 상태 파일 `.raw-sync.json`은 대상이 아니다.
- 파일이 모두 빠진 **빈 폴더를 정리**한다(`.raw-sync.json`이 든 `<name>` 폴더 자체는 남긴다).
- 이 폴더 밖은 건드리지 않는다. 대상 경로를 만들 때 `raw-data/<name>/` 아래인지 확인한다(경로 탈출 차단).

**6) 상태 파일 갱신** — 변경이 있었을 때만 쓴다(§3.4).

### 3.3 kb-data 별도 clone 준비

- `<data>/raw-sync/kb-data/`가 **없으면** 서버 kb-data의 origin을 clone한다.
- **있으면** 실행 시작 때 먼저 남은 미커밋 변경을 버린다(`git reset --hard HEAD`, `git clean -fd`; 이 clone은 raw-sync 전용이라 사람의 작업이 없다). 그다음 `git pull --rebase`. 실패하면 `git rebase --abort`를 하고 **그 회차는 실패**(exit 1)로 끝낸다(`wiki_build.build.Git.pull`과 같은 동작).
- pull 뒤 **push되지 않은 commit이 남아 있으면**(지난 회차에서 push가 실패했던 경우) 먼저 push한다. 이게 없으면 "상태가 이미 같아서 건너뜀"이 되어 그 commit이 영영 올라가지 않는다.
- commit author가 환경에 설정돼 있지 않을 수 있으므로 이 clone에는 `user.name`/`user.email`을 로컬로 지정한다(예: `kb-raw-sync`). **구현 때 확인**: 서버 환경의 git 전역 설정 유무. `wiki_build.build.Git.commit`은 author를 지정하지 않는다.

### 3.4 상태 파일 `raw-data/<name>/.raw-sync.json`

```json
{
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

- `files`의 키는 `raw-data/<name>/` 기준 상대 경로(NFC), 값은 파일 내용의 sha256이다.
- 상태 파일은 **commit에 포함**된다(clone이 여러 번 만들어져도 상태가 유지되고 서버·사람이 마지막 동기화를 볼 수 있다).
- `.md`가 아니라서 빌드가 읽지 않는다. **구현 때 확인**: `clean.read_raw`가 `*.md`만 읽는 것을 시험으로 고정한다(§9).
- 상태 파일이 있는 `raw-data/<name>/` 폴더만 "raw-sync 소유"로 본다(§3.6). 상태 파일은 파일 이름 충돌을 피하려고 `paths`가 `.`를 허용하지 않는 규칙(§2.2) 덕분에 원본 파일과 겹치지 않는다.
- **기존 폴더와 이름 충돌**: `raw-data/<name>/`가 이미 있는데 **상태 파일이 없으면** 사람이 만든 폴더이므로 그 항목을 거부한다(실패로 기록, 아무것도 쓰지 않음).

### 3.5 commit·push와 오류 격리

**commit**: 변경된 항목이 하나 이상이면 **한 회차에 commit 한 개**를 만든다.

```text
chore(raw): sync l1-data@0123abc, rf-data@4567def

l1-data: 추가 3, 변경 2, 삭제 1
rf-data: 추가 0, 변경 1, 삭제 0
```

- 제목은 변경된 항목만 `<name>@<원본 short sha>`로 나열한다(Conventional Commits의 `chore(raw):`).
- `git add -A -- raw-data/<name>`을 **변경된 항목만** 대상으로 한다(`wiki_build.build.Git.commit(paths, message)`처럼 지정한 경로의 변경만 담는 방식이 이미 있다).
- 변경이 없으면 commit도 push도 하지 않는다(건너뜀 항목만 있는 정상 회차).

**push**: `git push -q`(인증은 §2.4). **거부되면** `pull --rebase`(실패 시 abort) 후 **1회 재시도**한다(`wiki_build.build.Git.push`와 같은 동작). 그래도 실패하면 exit 1이고 commit은 clone에 남아 다음 회차 시작에서 push된다(§3.3). 서버의 wiki 빌드도 같은 origin에 push하므로 거부는 정상적으로 일어날 수 있다(rebase는 서로 다른 경로만 건드려 충돌하지 않는다).

**항목 오류 격리**: 한 항목이 실패(인증·네트워크·검증·UTF-8 외 안전장치)해도 **다른 항목은 계속** 진행한다. 실패한 항목의 `raw-data/<name>/`는 되돌리고(§3.2), 이유를 로그(`ERROR`)로 남긴다. **성공한 항목만 commit**하고 종료 코드는 1이다.

### 3.6 config에서 지운 항목

- raw-sync가 소유한 폴더(`raw-data/<name>/`에 `.raw-sync.json`이 있음)인데 `config.yaml`에 그 `name`이 없으면 **폴더를 남기고 동기화만 멈춘다.** 실행할 때마다 `WARNING`으로 알린다(종료 코드에는 영향 없음). `--status`에도 "config에 없음"으로 보인다.
- 실제 삭제는 **`--prune <name>`**으로만 한다(폴더 삭제 commit·push). 자동으로 지우지 않는 이유: `config.yaml`을 잘못 고치거나 브랜치를 바꿔 항목이 잠깐 빠졌을 때 문서가 지워지면 wiki 페이지가 사라지고, 삭제가 push된 뒤에는 감소율 안전장치(§1)까지 밟아야 한다.
- **상태 파일이 없는 폴더(사람 폴더)는 절대 건드리지 않는다.** `--prune`도 상태 파일이 있는 폴더만 지운다. 아직 config에 있는 항목은 거부한다(바로 다시 만들어지므로).

---

## 4. CLI

`python -m collector.raw_sync [--config ...] <동작> [옵션]` (`--config`는 다른 CLI와 같다: `--config` → `KB_CONFIG` → `./config.yaml`).

| 동작 / 옵션 | 설명 |
|---|---|
| `--check` | config 검증 + 항목별 원본 접속 확인(`git ls-remote --heads <repo> <branch>`: 접속·인증·branch 존재) + kb-data origin 접속 확인. 파일을 만들거나 바꾸지 않는다. `include`가 `.md`가 아닌 패턴이면 경고. 하나라도 실패면 exit 1 |
| `--once` | 동기화 1회(§3.1). cron이 부르는 형태 |
| `--once --dry-run` | 항목별 **추가/변경/삭제 파일 목록만** 출력. `raw-data/` 쓰기·commit·push·상태 파일 쓰기가 없다. 작업 폴더 캐시(`repos/<name>`, kb-data clone)의 fetch/clone은 한다 |
| `--status` | 항목별 마지막 반영 sha(`sha`)·시각(`synced_at`)·파일 수와, config에 없는 **고아 폴더**(상태 파일은 있는데 config에 없음)를 표시. 네트워크를 쓰지 않고 kb-data clone의 상태 파일만 읽는다 |
| `--prune <name>` | 고아 폴더 삭제 commit·push (§3.6). 잠금을 잡는다 |
| `--accept-empty` | 빈 집합 안전장치(§3.2 4단계)를 넘긴다. `--once`와 같이 쓴다 |

- `--once`와 `--dry-run`의 조합 외에 동작(`--check`, `--once`, `--status`, `--prune`)은 한 번에 하나만 받는다.
- **종료 코드**: 0 = 정상(건너뜀·`LockBusy` 포함), 1 = 실패 있음(항목 실패, push 실패, config 오류, `--check` 실패).
- **로그 마스킹**: 다른 CLI처럼 `setup_logging()`으로 시작하고 config 로드 뒤 `setup_logging(secrets.values())`로 시크릿을 `***`로 가린다(`common/env.RedactingFormatter`, `redact_secrets`). git의 stderr를 오류 메시지에 담을 때도 같은 치환을 거친다.
- **구현 때 확인**: `--status`가 kb-data clone이 아직 없을 때 보여줄 내용(빈 결과 + 안내), `--dry-run`이 clone을 처음 만들 때 걸리는 시간.

---

## 5. 운영

### 5.1 cron

```cron
*/30 * * * *  cd /srv/kb/kb-server && timeout -k 60 20m .venv/bin/python -m collector.raw_sync --once
0 1 * * *     cd /srv/kb/kb-server && .venv/bin/python -m wiki_build.build
```

- 위 예는 raw-sync를 30분마다 돌린다. 반영은 **다음 nightly 빌드**다. 동기화가 거의 필요 없는 환경이면 nightly 30분 전 1회(`30 0 * * *`)로 충분하다.
- 동기화 직후 바로 빌드해 즉시 반영하려면 같은 줄에 `&& python -m wiki_build.build`를 이을 수 있다. 다만 변경이 있을 때마다 LLM이 호출되고 빌드 시간이 길어진다(§10.2의 열린 항목). 1차는 권장하지 않는다.
- `cd`가 필요한 이유와 줄 분리 원칙은 v02 §9.1과 같다(cron이 HOME에서 실행되기 때문).
- raw-sync와 wiki 빌드는 서로 다른 잠금을 쓰므로 겹쳐 실행돼도 안전하다(빌드는 서버 kb-data, raw-sync는 별도 clone). 빌드가 도는 중 raw-sync가 push해도 빌드의 push는 `pull --rebase` 재시도로 흡수된다(`Git.push`).

### 5.2 `meta/features.yaml`

module/branch 필터가 걸리려면 `meta/features.yaml`의 `docs`에 **`<name>/<path>/...` 경로**를 적어야 한다(v02 §2.4 `docs`, §4.1 7번 "적용 범위 머리말", §3.3). 빌드에서 원본 경로는 `raw-data/` 기준 상대 경로이기 때문이다.

```yaml
features:
  feature-a: {from: X, until: Y, modules: [L1/TX], docs: [l1-data/data/l1/tx/feat-a.md]}
```

`module-map.yaml`의 경로 규칙도 `l1-data/data/l1/**`처럼 이 접두어를 포함해야 한다(경로 매칭이 원본 경로 기준일 때). **구현 때 확인**: `common/meta.py`가 문서 경로에 무엇을 넣어 `match_path_to_module`을 부르는지(코드 경로용인지 문서 경로용인지)는 이 보완 스펙에서 확인하지 못했다.

### 5.3 kb-data 안내

`raw-data/<name>/`은 raw-sync가 관리하므로 직접 수정하지 않는다는 안내를 `scripts/init_kb_data.py`의 `FILES`에 넣는다. 현재 템플릿에는 README가 없고 `AGENTS.md`(자동 생성 폴더·llm-notes 편집 금지 안내)가 있으므로 **그 `AGENTS.md`에 한 줄을 추가**한다(README를 새로 만들지는 구현 때 결정).

- 추가할 줄 예: ``- `raw-data/<name>/`(안에 `.raw-sync.json`이 있는 폴더)은 raw-sync가 원본 repo에서 가져온다. 직접 고치지 않는다.``
- `init_kb_data`는 **이미 있는 파일을 덮어쓰지 않으므로**(`open(..., "x")`) 이미 운영 중인 kb-data의 `AGENTS.md`에는 반영되지 않는다. 그 경우 운영자가 한 번 손으로 추가한다.

### 5.4 컨테이너

Docker/컨테이너 환경에서도 같다. 이미지에 git 2.37 이상이 있어야 하고 sparse-checkout·partial clone을 쓴다. 작업 폴더(`<data>/raw-sync/`)는 컨테이너 밖 볼륨에 두어 재시작해도 캐시가 유지되게 한다.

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

---

## 8. v02 스펙에 반영할 변경 목록

이 문서가 확정되면 v02 본문에 아래를 반영한다(이 문서에서는 v02를 수정하지 않았다).

| v02 위치 | 변경 |
|---|---|
| §1 디렉토리 구조 | `collector/` 아래에 `raw_sync.py`(원본 repo 일부 폴더 → `raw-data/<name>/` 동기화) 추가. `tests/`에 `test_raw_sync.py` 추가 |
| §1 `kb-data` 경계 규칙 표 | `raw-data/<name>/`(`.raw-sync.json`이 있는 폴더): 관리 주체 **raw-sync(내보내기 도구)**, 수동 수정 금지. 기존 `raw-data/{confluence-data,...}` 행과 구분 |
| §2.1 `config.yaml` | `raw_sync: []` 키와 예시 |
| §2.2 검증 규칙 | `raw_sync` 항목 검증(§2.2)과 `common/config.py` 로더의 리스트 처리 |
| §2.6 잠금 표 | `<data>/raw-sync.lock` 행: raw-sync 중복 실행 방지, 못 얻으면 로그를 남기고 **exit 0** |
| §9.1 cron 예시 | raw-sync 줄 추가(§5.1) |
| §9.2 시작 전 확인 | `python -m collector.raw_sync --check` 항목 추가(원본 접속, sparse 설정) |
| README | "실행" 표에 `collector.raw_sync` 행, cron 예, 시험 표에 `test_raw_sync.py` 행 |
| `scripts/init_kb_data.py` | 템플릿 `AGENTS.md`에 안내 한 줄(§5.3). `DIRECTORIES`는 바꾸지 않는다(폴더는 동기화가 만든다) |
| `.env.example` | 변경 없음(`GIT_USER`/`GIT_TOKEN` 재사용) |
| 구현 단계(§8) | 단계 추가 대신 이 문서의 부록 A를 따른다 |

---

## 9. 시험 (`tests/test_raw_sync.py`, 네트워크 없이 로컬 git repo로)

원본 repo와 kb-data origin을 `tmp_path`의 로컬 git repo(`git init`, `file://` 또는 경로)로 만든다. 부분 clone이 로컬 원본에서 동작하도록 원본 repo에 `uploadpack.allowFilter=true`를 설정한다(이 설정은 로컬 git 2.43에서 `--filter=blob:none` clone으로 확인했다). 실제 네트워크·LLM은 쓰지 않는다. 기존 시험처럼 `GIT_ASKPASS`·`KB_GIT_*` 환경 변수는 `monkeypatch.delenv`로 비운다.

| 영역 | 시험 |
|---|---|
| config 검증 | `raw_sync` 키 없음 → 거부, 빈 리스트 허용. `name` 형식 위반·중복·예약 이름 4개 각각, `paths`의 절대 경로·`..`·빈 문자열·`.`·중복·포함 관계, `include` 빈 목록, 모르는 키(최상위·항목), `repo`/`branch` 누락 |
| 첫 동기화 | 원본 폴더의 `.md`가 `raw-data/<name>/<path>/...`에 생기고 상태 파일이 만들어지며 kb-data origin에 commit 1개가 push된다. 메시지·본문이 §3.5 형식 |
| 변경·삭제 반영 | 파일 추가·수정·삭제·이름 변경이 모두 반영되고, 빈 폴더가 정리되며, 대상 폴더 밖 파일은 그대로다 |
| 건너뜀 | 변경이 없으면 commit이 생기지 않는다. `paths` 밖 commit만 생겨 sha가 바뀌어도 commit이 생기지 않는다(tree id). 손으로 고친 대상 파일은 다음 실행에서 되돌아온다 |
| 여러 paths | 둘 이상의 `paths`가 원본 경로를 유지해 충돌 없이 들어간다. `paths`를 줄이면 빠진 쪽 파일이 삭제된다 |
| include/exclude | `*.md`만 가져온다. `/` 없는 패턴은 파일 이름, `/` 있는 패턴은 전체 경로로 매칭. exclude가 include보다 우선. include·exclude 변경이 상태 불일치로 재동기화된다 |
| 파일 종류 | symlink·서브모듈은 건너뛴다. NFD 파일명이 NFC로 저장된다. 정규화 후 이름이 같은 두 파일은 항목 실패 |
| non-UTF-8 | non-UTF-8 `.md`는 가져오지 않고 경고. BOM 있는 UTF-8은 가져오되 **바이트가 그대로** 인지 확인. 이미 있던 파일이 non-UTF-8로 바뀌면 삭제된다 |
| 빈 집합 | 이전 1개 이상 → 0개면 중단(파일 유지, exit 1). `--accept-empty`면 비운다. 첫 동기화 0개는 경고만. `paths` 폴더가 원본에서 사라지면 실패하고 `--accept-empty`로도 못 넘긴다 |
| config 삭제 항목 | 항목을 지워도 폴더가 남고 경고가 난다(exit 0). `--status`가 고아로 표시. `--prune`이 폴더를 삭제 commit·push한다. config에 있는 항목·상태 파일 없는 폴더의 `--prune`은 거부 |
| 이름 충돌 | 상태 파일 없는 같은 이름 폴더가 `raw-data/`에 이미 있으면 그 항목 거부(파일 변경 없음) |
| push 거부 | origin이 먼저 앞서가 push가 거부되면 `pull --rebase` 후 재시도로 성공. 계속 실패하면 exit 1이고 다음 회차에 남은 commit이 push된다 |
| 오류 격리 | 한 항목의 원본 접속 실패(없는 repo)에도 다른 항목은 동기화·commit되고 exit 1. 실패 항목의 폴더는 되돌려진다 |
| dry-run | `--once --dry-run`이 추가/변경/삭제 목록을 출력하고 kb-data clone의 `raw-data/`·commit·상태 파일이 바뀌지 않는다 |
| 인증 | `GIT_TOKEN`이 있으면 git 호출 환경에 `GIT_ASKPASS`/`KB_GIT_TOKEN`이 전달되고 명령행·`.git/config`에 토큰이 없다. 없으면 `GIT_ASKPASS`를 만들지 않는다. 오류 로그에 토큰이 `***`로 가려진다 |
| 잠금 | 잠금이 잡혀 있으면 아무것도 바꾸지 않고 exit 0 |
| `--check` | 접속 가능한 repo와 없는 branch·repo를 구분해 보고 |
| 빌드와의 통합 | 동기화한 `.md`를 `wiki_build.build`(`--skip-compile` 또는 mock `runner`)가 `sources/<name>/<path>/...`로 가져가고, 원본에서 삭제한 뒤 다시 동기화·pull하면 `sources/`에서도 삭제된다. 상태 파일 `.raw-sync.json`은 `sources/`에 나타나지 않는다. non-UTF-8을 걸렀기 때문에 빌드가 실패하지 않는다 |

---

## 10. 결정 기록 / 열린 항목

### 10.1 결정 (사용자 미응답, 권장안 채택, 변경 가능)

| # | 결정 | 이유 |
|---|---|---|
| ① | config에서 항목을 지우면 **폴더 유지 + 경고 + `--prune`으로 수동 삭제** | 설정 실수로 wiki 페이지가 사라지는 것을 막는다(§3.6) |
| ② | `include` 기본값은 **`["*.md"]`** | 빌드가 `.md`만 읽는다(§1) |
| ③ | (구현 판단) 건너뛰기 판단은 원본 commit sha가 아니라 **`paths`의 tree id** | sha는 `paths`와 무관한 commit에도 바뀌어 상태 파일이 불필요하게 바뀐다(§3.2). sha는 기록만 한다. sha 비교로 바꾸면 `paths`와 무관한 commit마다 상태 파일이 바뀌어 commit이 반복될 수 있다 |
| ④ | 원본 파일 경로를 `raw-data/<name>/` 아래에 **그대로 유지** | 여러 `paths`의 충돌 방지 |

### 10.2 열린 항목

- `.md` 외 형식(yaml·json·txt)을 wiki 입력으로 변환할지. 지금은 `.md`만 의미가 있다(§1).
- 동기화 직후 wiki 빌드를 트리거할지(즉시 반영 vs LLM 비용·빌드 시간, §5.1).
- 동기화 결과를 빌드 보고서(`wiki-index/_report.json` 또는 `<data>/reports/build-*.json`)에 합칠지. 지금은 raw-sync 로그와 `--status`만 있다.
- **원본 repo가 force-push로 이력을 바꾼 경우**: 위 구현은 `fetch` + `reset --hard origin/<branch>`로 새 이력을 그대로 따라간다(이전 commit과의 연속성을 요구하지 않는다). 내용 기준으로 비교하므로 이력이 바뀌어도 폴더 내용이 같으면 commit이 생기지 않는다. 대량 삭제가 섞이면 빈 집합·감소율 안전장치가 걸린다.
- 원본 repo마다 **다른 인증**(호스트가 다른 토큰)이 필요한 경우. 지금은 `GIT_USER`/`GIT_TOKEN` 하나다(§2.4).
- 공통 git 호출 코드의 위치: `wiki_build/build.py`의 `Git`·`BuildError`를 `common/`으로 옮겨 raw-sync와 공유할지(이미 `git_auth`는 `common/git_auth.py`로 옮겨 `collector/github.py`가 다시 내보낸다), 아니면 `collector/raw_sync.py`에 작은 헬퍼를 둘지. `build.py`를 import하면 `db`·`common.llm`까지 딸려 들어온다.
- kb-data clone이 커질 때(`sources/`, `wiki/` 포함) `raw-data`만 sparse로 받을지(`--filter=blob:none --sparse`).
- 한 파일의 최대 크기, 한 항목의 최대 파일 수 같은 상한(원본 오설정 방어). 지금은 빈 집합 안전장치만 있다.

---

## 부록 A. 구현 단계

순서대로 구현하고 각 단계의 시험이 통과한 뒤 다음으로 넘어간다(v02 §8과 같은 방식). `.venv/bin/python -m pytest`가 네트워크·실제 LLM 없이 통과해야 한다.

| 단계 | 내용 | 시험 |
|---|---|---|
| **1** config·검증 | `common/config.py`에 `raw_sync` 로더·검증, `config.yaml`에 `raw_sync: []`, 기존 설정 문자열·시험 갱신 | `tests/test_common_config.py` (+ `tests/test_raw_sync.py`의 config 검증) |
| **2** 원본 부분 clone·파일 집합 | `repos/<name>` clone/갱신(sparse·fetch·reset), `ls-tree` 기준 후보, include/exclude·NFC·UTF-8·symlink 필터, 빈 집합 판단 | `test_raw_sync.py`의 파일 종류·include/exclude·non-UTF-8 |
| **3** 대상 동기화·상태 파일 | `raw-data/<name>/` 추가·덮어쓰기·삭제·빈 폴더 정리, `.raw-sync.json`, 건너뜀 판단, 이름 충돌 | 변경·삭제·건너뜀·여러 paths·이름 충돌 |
| **4** commit·push·잠금 | kb-data clone 준비, commit 형식, push 재시도·남은 commit push, 오류 격리, 잠금, 인증 | push 거부·오류 격리·인증·잠금 |
| **5** CLI·문서 | `--check/--once/--dry-run/--status/--prune/--accept-empty`, 로그 마스킹, README·`init_kb_data.py`·v02 반영(§8) | dry-run·config 삭제·`--check`·`--prune` |
| **6** 통합 시험 | raw-sync → wiki 빌드(mock runner) 통합, 삭제 동기화 | 빌드와의 통합 |
