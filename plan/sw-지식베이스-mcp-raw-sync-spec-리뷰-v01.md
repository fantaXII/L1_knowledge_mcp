# raw-sync 구현 스펙 (v01) 검토 및 리뷰 보고서

- 검토일: 2026-12-25
- 대상 문서: [sw-지식베이스-mcp-raw-sync-spec-v01.md](sw-지식베이스-mcp-raw-sync-spec-v01.md)
- 참고 기준: [sw-지식베이스-mcp-구현-spec-v02.md](sw-지식베이스-mcp-구현-spec-v02.md) 및 현재 저장소 코드(`common/`, `wiki_build/`, `collector/`, `db/`, `mcp_server/`, `scripts/`, `tests/`)
- 목적: 구현 전 스펙의 설계 결함·누락·코드베이스 불일치·운영 리스크를 식별하고, v02 개정 또는 구현 시 바로 반영할 수정안을 정리

---

## 1. 총평

전반적으로 v02 아키텍처 경계(`raw-data/` 소유권 분리, 별도 clone에서 commit·push, 잠금 분리, UTF-8 사전 필터링, 빈 집합 안전장치, 고아 폴더 수동 `--prune`, UI 배제 결정)를 매우 일관성 있게 설계했다. 특히 원본 repo 전체 sha가 아니라 `paths`의 tree id로 변경을 판단하는 설계와 항목별 오류 격리 방향은 실무 운영에 적합하다.

다만 로컬 `git 2.43` 및 Python 실측과 현재 코드베이스 대조를 통해 **그대로 구현하면 오동작하는 설계 결함 6건(P1)**, **중요 누락·동시성·호환성 리스크 7건(P2)**, **코드베이스 확인 결과에 따른 스펙 오류 및 세부 보완 4건(P3)**을 확인했다.

### 심각도 요약

| 심각도 | 건수 | 성격 |
|---|---|---|
| **P1 (높음)** | 6건 | 스펙대로 구현 시 실제 오류·오탐·격리 붕괴가 발생하는 결함 |
| **P2 (중간)** | 7건 | 동시성 충돌, Breaking Change, 운영 교착, 보안/무결성 누락 |
| **P3 (낮음)** | 4건 | "구현 때 확인" 항목 실측 결과, 성능·경계 조건·시험 보강 |

---

## 2. 발견된 문제 상세

---

### [P1-1] 첫 동기화 실패 시 `git restore --source=HEAD` 롤백이 실패해 오류 격리가 깨짐

- **위치**: §3.2 서두 (항목 실패 시 되돌리기)
- **스펙 문구**:
  > 어느 단계에서든 실패하면 그 항목은 kb-data clone의 `raw-data/<name>/`를 되돌리고(`git restore --source=HEAD --staged --worktree -- raw-data/<name>` 후 `git clean -fd -- raw-data/<name>`) 실패로 기록한다.
- **실측 결과** (git 2.43):
  - `raw-data/<name>`이 `HEAD`에 아직 없는 **첫 동기화**에서 `git restore --source=HEAD --staged --worktree -- raw-data/new-item`을 실행하면 **`exit 1` (`error: pathspec 'raw-data/new-item' did not match any file(s) known to git`)** 로 실패한다.
  - 기존 `wiki_build/build.py:55-60`(`Git.restore_auto`)도 같은 이유로 `ls-tree --name-only HEAD`로 경로 존재를 먼저 확인한 뒤 있을 때만 복원한다.
- **영향**: 첫 동기화 항목 A가 실패할 때 롤백 명령 자체가 예외를 내어 전체 실행이 중단되고, 이어지는 정상 항목 B의 동기화·commit까지 막아 §3.5의 항목 오류 격리가 깨진다.
- **권장 수정**:
  - `git ls-tree --name-only HEAD -- raw-data/<name>`으로 `HEAD` 존재 여부를 먼저 확인해, 있을 때만 `git restore --source=HEAD --staged --worktree -- raw-data/<name>`을 실행하고, 이어서 `git clean -fd -- raw-data/<name>`을 실행한다.
  - 아울러 §3.4의 **이름 충돌**(상태 파일 없는 기존 폴더)은 쓰기 시작 전에 검사해 실패 시 해당 폴더에 롤백/clean을 아예 수행하지 않도록 명시한다.

---

### [P1-2] Partial clone(`--filter=blob:none`)의 `checkout`/`reset`/`sparse-checkout`에 Git 인증 누락 위험

- **위치**: §2.4 인증, §3.2 1), §3.3
- **스펙 문구**:
  > §2.4: `.env`의 `GIT_USER`/`GIT_TOKEN`을 읽어 **원본 fetch와 kb-data push에 같은 방식으로** 적용한다.
- **문제**:
  1. `--filter=blob:none` 부분 clone에서는 `git clone` / `git fetch` 때 blob을 받지 않고, 이후 **`git checkout <branch>`, `git reset --hard origin/<branch>`, `git sparse-checkout set <paths...>`** 실행 시점에 Git이 원격 promisor 서버로 **지연 blob fetch(HTTPS 요청)** 를 발생시킨다.
  2. 스펙 문구대로 `fetch`와 `push`에만 `git_auth(secrets)`를 감싸면, HTTPS 토큰 인증이 필요한 원본 repo에서 `checkout`·`reset --hard`·`sparse-checkout set`이 모두 인증 실패로 중단된다.
  3. §3.3의 `kb-data` 별도 clone 최초 `git clone`과 매 회차 `git pull --rebase` 역시 원격 접속이므로 동일하게 `git_auth` 적용 대상이지만 §2.4에 빠져 있다.
- **권장 수정**:
  - §2.4를 "원격 접속 또는 promisor blob fetch가 일어날 수 있는 **모든 git 명령**(원본 `ls-remote`/`clone`/`fetch`/`sparse-checkout`/`checkout`/`reset`, kb-data `ls-remote`/`clone`/`pull`/`push`)"에 `git_auth(secrets)` + `-c credential.helper= -c http.followRedirects=false`를 적용하도록 명시한다.

---

### [P1-3] `fnmatch.fnmatchcase` 규칙이 스펙 자체 예시(`**/draft/**`) 및 설명과 모순됨

- **위치**: §2.1 예시, §2.2 glob 매칭 규칙
- **스펙 문구**:
  > `exclude: ["**/draft/**", "*.tmp.md"]`
  > `fnmatch`에서 `*`는 `/`도 포함해 매칭한다. 따라서 `**`와 `*`는 같다(`**/draft/**` → 경로 어디든 `draft` 폴더).
- **실측 결과** (Python 3.12):
  - `fnmatch.fnmatchcase("data/draft/a.md", "**/draft/**")` → `True`
  - `fnmatch.fnmatchcase("draft/a.md", "**/draft/**")` → **`False`** (선두 `/`가 필요해 루트 바로 아래 `draft/`를 매칭하지 못함 → "경로 어디든 `draft` 폴더" 설명과 모순)
  - `fnmatch.fnmatchcase("data/l1/sub/a.md", "data/l1/*.md")` → **`True`** (`*`가 `/`를 넘어가므로 단일 폴더 매칭을 기대한 패턴이 하위 폴더 전체에 매칭됨)
- **코드베이스 불일치**:
  - 기존 `common/meta.py:25-29`의 `_glob(pattern)`은 이미 `**/` → `(?:.*/)?`, `**` → `.*`, `*` → `[^/]*`, `?` → `[^/]`로 표준 glob 의미론을 구현하고 있다.
- **권장 수정**:
  - `fnmatch` 대신 `common/meta.py`의 `_glob` 규칙(공용 헬퍼로 추출 권장, 필요 시 `[...]` 지원 여부 결정)을 재사용해 `**/draft/**`가 `draft/a.md`와 `data/draft/a.md`를 모두 매칭하고 `*`는 한 폴더 안에서만 매칭되도록 통일한다. (만약 `fnmatch`를 유지한다면 위 제약을 정확히 적고 예시와 설명을 고쳐야 한다.)

---

### [P1-4] `--check`의 `git ls-remote --heads <repo> <branch>`가 없는 branch·접미사 일치를 통과시킴

- **위치**: §4 CLI (`--check`)
- **스펙 문구**:
  > 항목별 원본 접속 확인(`git ls-remote --heads <repo> <branch>`: 접속·인증·branch 존재)
- **실측 결과** (git 2.43):
  1. 원격에 `<branch>`가 **없어도** `git ls-remote --heads -- <repo> nonexistent`는 **종료 코드 `0`** 과 빈 stdout(`""`)을 반환한다. 종료 코드만 보면 없는 branch가 통과한다.
  2. 원격에 `feature/main`만 있고 `main`은 없을 때, `git ls-remote --heads -- <repo> main`은 **`refs/heads/feature/main`을 반환**한다(`ls-remote`가 ref 접미사로 매칭하기 때문).
- **권장 수정**:
  - `git ls-remote --heads -- <repo> refs/heads/<branch>`로 전체 ref 경로를 지정하고, stdout 각 줄에서 탭 뒤의 ref 이름이 정확히 `refs/heads/<branch>`와 일치하는 행이 1개 있는지 확인한다(`branch`에 `*` 등 glob 문자가 들어가도 오탐 방지).
  - `kb-data` origin 확인에도 동일하게 `refs/heads/<kb_branch>` 존재 여부를 검증한다.

---

### [P1-5] `config.yaml`의 `repo` URL 변경 및 `kb-data` origin URL·branch 변경·detached HEAD 미처리

- **위치**: §2.3 작업 폴더, §3.2 1), §3.3
- **문제**:
  1. **원본 `repo` URL 변경**: `<data>/raw-sync/repos/<name>/`가 이미 있으면 §3.2 1)은 `remote.origin.url`을 확인·갱신하지 않고 기존 `origin`에서 `fetch`한다. URL이 바뀐 경우 옛 저장소를 계속 바라보게 된다(참고: `collector/github.py:39`는 매번 `remote.origin.url`을 갱신한다. 다만 partial clone은 다른 repo로 URL이 바뀌면 promisor 객체가 꼬일 수 있어 URL이 다르면 `repos/<name>`을 삭제 후 재clone하는 편이 안전하다).
  2. **서버 `kb-data`의 `origin` URL 또는 branch 변경**: `<data>/raw-sync/kb-data/`가 이미 존재할 때 서버 `kb-data`의 origin URL이나 branch가 바뀌어도 기존 clone이 갱신되지 않는다.
  3. **서버 `kb-data`가 detached HEAD일 때**: §2.3의 `git -C <kb_data> rev-parse --abbrev-ref HEAD`는 detached HEAD에서 문자열 `"HEAD"`를 반환한다. 이를 검증 없이 clone/pull에 쓰면 오동작한다.
  4. **상대 경로 origin URL**: 로컬 테스트나 로컬 bare repo 운영 시 `git -C <kb_data> remote get-url origin`이 `../kb-data-origin.git` 같은 상대 경로를 돌려줄 수 있다. `<data>/raw-sync/kb-data`에서 그대로 쓰면 기준 폴더가 달라 실패한다.
- **권장 수정**:
  - `repos/<name>` 준비 시 현재 `remote.origin.url`이 `config.repo`와 다르면 캐시 디렉토리를 지우고 다시 clone한다.
  - `kb-data`의 `rev-parse --abbrev-ref HEAD` 결과가 `"HEAD"`이면 명시적 오류로 중단한다.
  - `kb-data` origin URL이 로컬 상대 경로(스킴 없음 & `:` 없는 경로)이면 `paths.kb_data` 기준으로 절대 경로로 해석한다.
  - 기존 `<data>/raw-sync/kb-data`의 `origin` URL과 branch가 서버 `kb-data`와 다르면 갱신(`remote set-url` / branch 전환)하는 절차를 §3.3에 명시한다.

---

### [P1-6] §3.2 5) 파일 동기화 순서(추가→덮어쓰기→삭제)에서 파일↔디렉토리 전환 시 충돌

- **위치**: §3.2 5) 대상 폴더를 원하는 집합과 같게
- **스펙 문구**:
  > 추가 → 덮어쓰기 → 삭제 → 빈 폴더 정리
- **문제**:
  1. 원본에서 예전에 파일이었던 `data/l1/foo`(예: `include`가 바뀐 경우 등)가 폴더 `data/l1/foo/bar.md`로 바뀌었거나, 반대로 폴더 `data/l1/foo/bar.md`가 파일 `data/l1/foo`로 바뀐 경우, **삭제보다 추가를 먼저 수행하면** `mkdir` / 파일 쓰기에서 `FileExistsError` 또는 `IsADirectoryError`가 발생한다.
  2. `raw-data/<name>/` 안에 수동으로 심볼릭 링크가 놓인 상태에서 그대로 덮어쓰면 **심볼릭 링크가 가리키는 폴더 밖 파일이 변조**될 수 있다.
- **권장 수정**:
  - 순서를 **① 삭제(집합에 없는 파일 및 심볼릭 링크 제거) → ② 빈 폴더 정리 → ③ 추가/덮어쓰기(쓰기 전 대상이 심볼릭 링크면 `unlink` 후 생성)** 로 고정한다.

---

### [P2-1] `--once --dry-run`의 잠금 누락과 미푸시 커밋 push 부작용

- **위치**: §3.3, §4 CLI (`--once --dry-run`)
- **문제**:
  1. **잠금 누락**: `--once --dry-run`은 "`repos/<name>`, kb-data clone의 fetch/clone은 한다"고 명시하면서도 `raw-sync.lock` 획득 여부가 빠져 있다. cron의 `--once`와 수동 `--once --dry-run`이 동시에 돌면 같은 Git 디렉토리에서 `.git/index.lock` 충돌·작업 트리 손상이 발생한다.
  2. **push 부작용**: `--once --dry-run`은 "push가 없다"고 정의했지만, §3.3은 kb-data clone 준비 단계에서 "push되지 않은 commit이 남아 있으면 먼저 push한다"고 되어 있다. §3.3을 그대로 공유하면 `--dry-run`이 원격에 push를 실행해 버린다.
- **권장 수정**:
  - `--once --dry-run`도 `raw-sync.lock`을 잡도록 명시한다(잡혀 있으면 동일하게 로그 후 종료 또는 오류 여부 결정).
  - `--dry-run` 모드에서는 §3.3의 미푸시 커밋 push를 절대 실행하지 않도록 명시한다(로컬 clone의 `reset/clean/pull --rebase`는 허용할지, 아니면 `fetch` 후 `origin/<branch>` 트리 기준으로 비교만 할지도 명확히 한다. 특히 미푸시 커밋이 남아 있을 때 `dry-run`이 무엇을 기준으로 diff를 계산하는지 정의 필요).

---

### [P2-2] `raw_sync` 최상위 키 필수로 인한 기존 운영 환경 Breaking Change

- **위치**: 문서 서두, §2.1, §2.2
- **문제**:
  - 문서 서두는 "**v02 구현 스펙을 바꾸지 않는다. 충돌하면 v02가 우선한다**"고 밝혔지만, §2.1은 새 최상위 키 `raw_sync`를 **필수**로 규정한다.
  - `common/config.py`는 `mcp_server`, `wiki_build`, `collector.sync`, `case_builder`, `db.backup` **모든 프로세스**가 공유하므로, `raw_sync`를 필수로 추가하면 `raw-sync`를 쓰지 않는 기존 운영 환경도 업그레이드 즉시 모든 프로세스가 `ConfigError`로 중단된다.
  - 저장소의 Conventional Commits / `release-it` 규칙(`AGENTS.md`, `README.md`)상 이는 major 버전을 올려야 하는 `BREAKING CHANGE`다.
- **권장 수정 (택일 명시)**:
  - **안 A (하위 호환 권장)**: `raw_sync` 최상위 키는 생략 시 `[]`로 간주하되, 키가 존재하면 엄격 검증(`null` 거부, 모르는 항목 키 거부 등)을 적용하고 저장소 `config.yaml` 예시에는 `raw_sync: []`를 둔다.
  - **안 B (필수 유지)**: v02 §2.2의 "모든 항목 필수" 원칙을 우선해 필수로 유지한다면, §10.1 결정 기록과 §8에 **Breaking Change 및 업그레이드 전 `config.yaml`에 `raw_sync: []` 추가 절차**를 명시한다.

---

### [P2-3] `paths`의 폴더(tree) 타입 검증 누락, `.raw-sync.json` 경로 충돌, 정규화 값 저장 미명시

- **위치**: §2.2, §3.2 1)~3), §3.4
- **문제**:
  1. **파일(blob) 경로 지정**: 사용자가 `paths: [data/file.md]`처럼 폴더가 아닌 파일 경로를 넣었을 때, `git rev-parse HEAD:data/file.md`는 blob 해시를 반환하며 통과하지만 `git sparse-checkout set data/file.md`(cone 모드)는 실측 결과 **`exit 128` (`fatal: 'data/file.md' is not a directory`)** 로 실패한다.
  2. **2단계와 3단계의 존재 검사 시점 불일치**: §3.2 3)에서 "`paths` 중 원본에 없는 폴더가 있으면 실패"라고 적었으나, 실제로는 2단계에서 `git rev-parse HEAD:<path>`를 먼저 실행하므로 없는 폴더 실패는 2단계에서 발생한다.
  3. **`.raw-sync.json` 경로 충돌**: §3.4는 `paths`가 `.`을 금지하므로 상태 파일과 겹치지 않는다고 했으나, 원본 repo 루트에 `.raw-sync.json/` 폴더가 있어 `paths: [".raw-sync.json"]`으로 설정되면 `raw-data/<name>/.raw-sync.json/...`과 상태 파일 `raw-data/<name>/.raw-sync.json`이 충돌한다.
  4. **정규화 결과 저장 및 순서**: `paths: ["data/l1/"]`를 정규화한 `"data/l1"`이 `cfg.raw_sync[i].paths`에 저장되는지, `paths`의 선행/후행 공백(`" data/l1 "`)은 거부할지, `paths` 순서만 바꿨을 때 재동기화 여부(상태 파일 `paths` 비교 시 순서 민감 여부)가 명시되어 있지 않다.
- **권장 수정**:
  - tree id 조회는 `git rev-parse HEAD:<path>` 대신 **`git ls-tree -d -z --full-tree HEAD -- <paths...>`** 를 사용해 ① 존재 여부, ② 모드가 `040000 tree`인지(파일·심볼릭링크·서브모듈 거부), ③ tree id를 한 번에 검증한다.
  - §2.2 검증 규칙에 ① 정규화 후 첫 경로 구성요소가 `.raw-sync.json`이면 거부, ② `paths` 각 원소의 앞뒤 공백 금지(또는 정규화 결과 저장 명시), ③ `cfg.raw_sync[i].paths`에 정규화된 문자열을 저장함을 명시한다.

---

### [P2-4] `kb-data` clone의 rebase 충돌 영구 교착(deadlock) 및 반쯤 생성된 clone 복구 누락

- **위치**: §3.2 1), §3.3, §3.5, §5 운영
- **문제**:
  1. **rebase 충돌 영구 교착**: §3.5는 "rebase는 서로 다른 경로만 건드려 충돌하지 않는다"고 가정하지만, 누군가 실수로 `kb-data` 원격의 `raw-data/<name>/`를 직접 수정해 push한 상태에서 raw-sync의 미푸시 커밋이 rebase 충돌을 겪으면, 다음 실행(§3.3)의 `pull --rebase`도 같은 미푸시 커밋 때문에 **매 30분마다 영구히 충돌 실패**한다.
  2. **반쯤 만들어진 clone 디렉토리**: 최초 `git clone` 도중 `timeout`이나 네트워크 단절로 `<data>/raw-sync/repos/<name>/` 또는 `<data>/raw-sync/kb-data/` 디렉토리만 생기고 `.git`/HEAD가 불완전하게 끝나면, 다음 실행은 디렉토리가 이미 존재한다고 판단해 "기존 clone 갱신" 분기로 들어가 **영구 실패**한다.
  3. **미푸시 커밋 선행 push 실패 시 흐름 불명확**: §3.3에서 "pull 뒤 push되지 않은 commit이 남아 있으면 먼저 push한다"고 했는데, 이 선행 push가 실패했을 때 이번 회차를 즉시 중단(exit 1)할지 계속 진행할지 명시되지 않았다. 또한 새 변경이 있는 회차에서는 시작 시 1회 + 종료 시 1회 총 2회 push가 발생한다.
- **권장 수정**:
  - `repos/<name>`은 `git rev-parse --verify HEAD`가 실패하는 불완전 clone이면 자동 삭제 후 재clone한다. `kb-data` clone도 `.git`이 불완전(HEAD 없음)하면 재clone한다(단, 유효한 unpushed commit이 있을 때는 자동 삭제하지 않음).
  - §3.3의 선행 push 대신 **§3.5 종료 시점에 "이번 회차 새 commit이 있거나 `@{u}..HEAD`에 미푸시 commit이 남아 있으면 1회 push"** 로 통합하면 push 횟수를 줄이면서도 "건너뜀이어도 미푸시 커밋이 올라가는" 요구를 동일하게 만족한다.
  - §5 운영에 rebase 충돌 영구 교착 발생 시 복구 절차(예: 원인 확인 후 `<data>/raw-sync/kb-data` 삭제 후 재실행 — `raw-data/<name>/`은 원본에서 언제든 재생성 가능)를 추가한다.

---

### [P2-5] 원본 repo의 `.gitattributes`(EOL/smudge 필터) 변조 및 non-UTF-8 파일명 처리 누락

- **위치**: §3.2 3) 원하는 파일 집합 계산
- **스펙 문구**:
  > 내용은 **바이트 그대로** 복사한다(BOM 제거·줄바꿈 변환 없음).
- **문제**:
  1. **`.gitattributes` 변조**: `repos/<name>`의 체크아웃된 작업 트리에서 파일을 복사하면, 원본 repo에 설정된 `.gitattributes`(`text=auto`, `eol=crlf`, `$Id$` ident, custom smudge/LFS filter 등)가 체크아웃 시점에 파일 바이트를 변형하거나 필터 오류를 낼 수 있다.
  2. **non-UTF-8 파일명**: `git ls-tree -z`는 원시 바이트를 출력한다. `wiki_build/build.py:45`처럼 `text=True, errors="replace"`로 디코딩하면 EUC-KR 등 non-UTF-8 파일명이 `\ufffd`로 깨져 파일 열기 실패나 잘못된 파일명이 생길 수 있다.
- **권장 수정**:
  - `sparse-checkout`으로 blob을 일괄 프리페치한 뒤, 실제 파일 바이트는 작업 트리가 아니라 **`git cat-file --batch`**(로컬 object store에서 `ls-tree`의 blob sha로 직접 읽기)로 읽으면 추가 네트워크 왕복 없이 `.gitattributes`의 줄바꿈/smudge 필터 영향을 완전히 차단하고 정확히 "git에 저장된 바이트 그대로" 복사할 수 있다. (작업 트리를 쓸 경우에도 `-c core.autocrlf=false` 등 제한이 필요하지만 `.gitattributes`의 `eol=`은 `autocrlf=false`로도 막지 못한다.)
  - `ls-tree -z` 출력은 `bytes`로 받아 경로를 UTF-8 엄격 디코딩하고, 디코딩 실패 경로는 경고 후 건너뛸지 항목 실패로 볼지 명시한다.

---

### [P2-6] `--accept-empty` 전역 스코프 위험, `--prune` 안전·형식 누락, CLI 계약 불명확

- **위치**: §3.2 4), §3.6, §4 CLI
- **문제**:
  1. **`--accept-empty` 전역 적용 위험**: 항목이 여러 개(`l1-data`, `rf-data`, `phy-data`)일 때 `l1-data`만 비우려고 `--once --accept-empty`를 실행하면, 그 시점에 우연히 오설정/장애로 0개가 된 `rf-data`까지 안전장치가 해제되어 삭제 commit이 올라간다.
  2. **`--prune <name>` 명세 누락**:
     - `<name>` 인자 검증(`^[a-z0-9][a-z0-9-]*$`, 경로 탈출 `../meta` 차단) 미명시.
     - `--prune`의 commit 메시지 형식 미명시(§3.5에는 `chore(raw): sync ...`만 정의됨. 예: `chore(raw): prune <name>`).
     - `--prune <name>` 실행 시 `<data>/raw-sync/repos/<name>/` 로컬 캐시 폴더도 함께 삭제할지 미명시(남겨두면 큰 repo 캐시가 디스크에 영구 잔존).
     - `<data>/raw-sync/kb-data`가 아직 없을 때 `--prune`이 clone부터 하는지 미명시.
  3. **CLI 조합·출력·빈 설정 동작 미정의**:
     - `--accept-empty`를 `--once` 없이(`--check`, `--status`, `--prune`과 함께 또는 단독) 주었을 때 거부 규칙.
     - `--check`, `--once --dry-run`, `--status`의 출력 형식(사람용 텍스트 vs JSON).
     - `raw_sync: []`(빈 목록)일 때 `--check`/`--once`가 여전히 `kb-data` origin 필수 검사를 수행하는지 여부.
- **권장 수정**:
  - `--accept-empty <name>`(복수 지정 가능: `action="append"`)처럼 항목 이름을 명시하게 해 다른 항목의 안전장치가 함께 풀리는 사고를 막는다.
  - `--prune <name>`의 입력 검증, commit 메시지(`chore(raw): prune <name>`), `repos/<name>` 캐시 정리, 삭제 후 다음 nightly 빌드에서 `max_page_drop_percent`에 걸릴 수 있음을 안내하는 로그를 스펙에 추가한다.
  - CLI 출력 형식과 옵션 조합 제약, `raw_sync: []` 동작을 §4 표 아래에 3~4줄로 명시한다.

---

### [P2-7] Git 하위 프로세스 타임아웃 부재 시 항목 오류 격리 무력화

- **위치**: §3.2 1) "구현 때 확인", §5.1 cron
- **문제**:
  - §5.1은 전체 CLI에 `timeout -k 60 20m`을 씌우지만, 개별 git 명령에 타임아웃이 없으면 **1번 항목의 원격 서버가 TCP hang에 빠졌을 때 20분을 전부 소진**하고 프로세스가 강제 종료되어 2번·3번 정상 항목이 아예 동기화되지 못한다.
  - 이 경우 항목 오류 격리(§3.5)가 실질적으로 무력화된다.
- **권장 수정**:
  - 원격 git 명령(`ls-remote`, `clone`, `fetch`, `checkout`/`reset`, `pull`, `push`)에 개별 `subprocess` timeout(예: 기본 300초) 또는 `-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60`을 지정하고, `TimeoutExpired`를 항목 실패로 잡아 롤백 후 다음 항목으로 넘어가도록 §3.2에 확정한다.

---

### [P3-1] §5.2의 `module-map.yaml` 설명 오류 ("구현 때 확인" 코드베이스 실측 결과)

- **위치**: §5.2 `meta/features.yaml`
- **스펙 문구**:
  > `module-map.yaml`의 경로 규칙도 `l1-data/data/l1/**`처럼 이 접두어를 포함해야 한다(경로 매칭이 원본 경로 기준일 때). **구현 때 확인**: `common/meta.py`가 문서 경로에 무엇을 넣어 `match_path_to_module`을 부르는지(코드 경로용인지 문서 경로용인지)는 이 보완 스펙에서 확인하지 못했다.
- **코드베이스 확인 결과**:
  - 전체 저장소에서 `match_path_to_module` 호출처 4곳(`collector/github.py:90`, `collector/perforce.py:74`, `mcp_server/tools.py:217`, `mcp_server/tools.py:275`)은 **모두 코드 경로 전용**이다.
  - `raw-data/` 문서 경로의 모듈·범위 매핑은 `db/search_index.py:92-119`(`source_documents`, `source_module`)와 `wiki_build/clean.py:178-184`(`_range_header`)가 **`meta/features.yaml`의 `docs` 목록**만 사용해 처리한다.
- **권장 수정**:
  - §5.2에서 "`module-map.yaml`의 경로 규칙도 `l1-data/data/l1/**`처럼 이 접두어를 포함해야 한다"는 문장을 제거하고, **`module-map.yaml`은 코드 경로 전용이며 `raw-sync` 문서는 `meta/features.yaml`의 `docs`에만 `<name>/<path>/...`로 등록한다**고 정정한다.

---

### [P3-2] Git 명령 안전성·성능 세부 보강

- **위치**: §2.2, §3.2 1)~2), §3.3
- **세부 항목**:
  1. **옵션 인젝션 방지**: `repo`, `branch`, `paths` 원소가 `-`로 시작하면 git 옵션으로 해석될 수 있다(`--upload-pack=...` 등). 검증 단계에서 `repo`·`branch`의 선두 `-`를 거부하고, 모든 git 호출에서 `git ls-remote --heads -- <repo> ...`, `git clone ... -- <repo> <dir>`, `git sparse-checkout set -- <paths...>`처럼 `--`를 일관되게 사용한다.
  2. **대형 repo 태그 다운로드 및 branch/tag 모호성 방지**: `git clone`과 `git fetch`에 `--no-tags`를 추가하고(기존 `collector/github.py:42`와 동일), fetch는 `git fetch --no-tags origin +refs/heads/<branch>:refs/remotes/origin/<branch>`를 사용해 태그 이름과 branch 이름이 겹칠 때의 모호성과 수천 개 태그 다운로드를 막는다.
  3. **변경 없을 때 worktree 갱신·루트 blob 다운로드 생략**: §3.2 1)에서 `fetch` 직후 `reset --hard`를 먼저 실행하면, `paths`에 변경이 없어도 cone 모드가 체크아웃하는 repo 루트 파일이 바뀌었을 때 불필요한 worktree 갱신과 루트 blob fetch가 일어난다. `fetch` → `ls-tree -d origin/<branch> -- <paths...>`로 tree id를 **먼저** 비교해 건너뜀 조건(§3.2 2))을 만족하면 `sparse-checkout`/`reset --hard` 자체를 생략할 수 있다.
  4. **`pull --rebase` 실패 시 `rebase --abort`**: 네트워크/인증 오류로 rebase가 시작조차 안 된 경우 `git rebase --abort` 자체가 실패한다. `wiki_build/build.py:85`처럼 `check=False`로 호출해 원래 오류 메시지를 덮지 않도록 명시한다.
  5. **commit author email 기본값**: §3.3에 `user.name` 예시(`kb-raw-sync`)만 있고 `user.email` 기본값이 빠져 있다(예: `kb-raw-sync@local`). 전역 git 설정이 없는 서버/컨테이너에서는 `user.email`이 비면 `git commit`이 실패한다.

---

### [P3-3] 경계 조건 및 "구현 때 확인" 항목 보완

- **위치**: §2.2, §3.2, §3.4, §3.5, §5.1
- **세부 항목**:
  1. **NFC 중복 검사 시점**: §3.2 3)의 "정규화한 이름이 서로 같은 파일이 둘 이상이면 항목 실패"가 `include`/`exclude` **적용 후**의 집합에 대해서만 동작함을 명시한다(무시되는 `.png` 등 때문에 `.md` 동기화가 실패하면 안 됨). 또한 NFC 정규화로 디렉토리명과 파일명이 겹치는 경우도 충돌로 처리한다.
  2. **상태 파일(`.raw-sync.json`) 손상 시 동작**: 파일이 존재하지만 JSON 파싱 실패 또는 필수 필드 누락인 경우 "항목 실패"로 볼지 "상태 불일치로 재동기화"할지 명시한다(§3.4 이름 충돌 판단: 파일이 존재하면 raw-sync 소유로 보되 내용이 깨졌으면 어떻게 할지).
  3. **건너뜀 검사(§3.2 2))에서 `.raw-sync.json` 제외 및 심볼릭 링크/빈 폴더**: 2단계의 "`raw-data/<name>/`의 실제 파일 목록" 비교 시 `.raw-sync.json`은 제외하고, 수동으로 들어온 심볼릭 링크·숨김 파일은 불일치로 감지해 복구함을 명시한다.
  4. **설정만 바뀌고 결과 파일 집합이 동일한 경우의 commit**: 예컨대 `include`/`exclude`나 `branch`를 수정했는데 결과 파일이 100% 동일한 경우, `.raw-sync.json`만 갱신해 1회 commit(`추가 0, 변경 0, 삭제 0`)할지 명시한다(갱신하지 않으면 매 30분마다 설정 불일치로 전체 파일 해시를 재계산하게 됨).
  5. **cron 시각 분산 및 `timeout` 일관성 (§5.1)**: `README.md`의 `wiki_build.build`에는 `timeout -k 60 100m`이 붙어 있으나 §5.1 예시에는 빠져 있다. 또한 `*/30`은 `01:00`에 `wiki_build.build`와 동시에 실행되므로, `15,45 * * * *`처럼 비켜 두면 `00:45` 동기화가 `01:00` nightly 빌드 전에 안정적으로 완료되고 push rebase 경합도 줄어든다.
  6. **기존 테스트 영향 범위 실측 결과 (§2.2 "구현 때 확인")**: 현재 `tests/`의 거의 모든 테스트가 `tests/conftest.py:example_config()`를 통해 루트 `config.yaml`을 읽어 사용한다. 따라서 루트 `config.yaml`에 `raw_sync: []`를 추가하면 기존 테스트 대부분은 별도 수정 없이 통과하며, `tests/test_common_config.py`와 `tests/test_config_boundary_accept.py`에만 `raw_sync` 검증·경계 테스트를 추가하면 된다.

---

### [P3-4] §9 시험 계획에 추가 권장되는 시나리오

위 P1~P3 지적에 대응해 `tests/test_raw_sync.py`에 아래 시험을 추가하는 것을 권장한다.

| 추가 영역 | 시험 내용 |
|---|---|
| 첫 동기화 실패 롤백 | `raw-data/<name>`이 `HEAD`에 아직 없는 상태에서 실패해도 `git restore` 오류 없이 다른 항목이 정상 commit됨 (P1-1) |
| partial clone 지연 blob 인증 | `checkout`/`reset --hard`/`sparse-checkout set` 호출 시에도 `GIT_ASKPASS`/`KB_GIT_TOKEN` 환경이 전달됨 (P1-2) |
| glob 경계 | 루트 `draft/a.md`와 중첩 `data/draft/a.md` 모두 `**/draft/**`에 매칭, `data/l1/*.md`의 하위 폴더 매칭 여부 검증 (P1-3) |
| `--check` 정밀성 | 원격에 없는 branch(exit 0 빈 출력)와 접미사만 같은 `feature/main`을 모두 실패로 잡음, `kb-data` detached HEAD 실패 (P1-4, P1-5) |
| `repo`/`branch` 변경 | 기존 `repos/<name>` 캐시가 있는 상태에서 `config.yaml`의 `repo` URL 또는 `branch` 변경, 원본 force-push 반영 (P1-5) |
| 파일↔디렉토리 전환·심볼릭 링크 | `data/a` ↔ `data/a/b.md` 전환 성공, 대상 폴더 내 심볼릭 링크가 있을 때 링크 외부 파일이 덮어쓰이지 않음 (P1-6) |
| `--dry-run` 안전성 | 미푸시 커밋이 남아 있을 때 `--once --dry-run`이 push하지 않고, 잠금이 잡혀 있으면 충돌하지 않음 (P2-1) |
| `paths` 타입·경로 충돌 | 원본에 파일(blob)인 경로 지정 시 실패, `.raw-sync.json` 경로 거부, `-`로 시작하는 `repo`/`branch`/`paths` 처리 (P2-3, P3-2) |
| 불완전 clone 복구 | 반쯤 만들어진 `repos/<name>`(빈 디렉토리/깨진 `.git`)이 있을 때 자동 재clone 후 성공 (P2-4) |
| `.gitattributes` 무변조 | 원본 repo에 `*.md text eol=crlf`가 있어도 git blob 바이트 그대로 복사됨 (P2-5) |
| `--prune` 안전성 | `--prune ../meta` 등 경로 탈출 거부, commit 메시지 형식 검증, `repos/<name>` 캐시 삭제 확인 (P2-6) |
| NFC 필터링 시점 | `include` 밖의 `.png` NFD/NFC 중복은 `.md` 동기화를 막지 않음 (P3-3) |

---

## 3. 스펙 개정 체크리스트 (우선순위 순)

v01 스펙을 보완한 뒤 구현(부록 A)에 들어가기 전 아래 항목을 반영하는 것을 권장한다.

- [ ] **1. [P1-1]** §3.2 실패 롤백을 `HEAD` 존재 확인(`ls-tree`) 후 복원 + `clean -fd`로 수정하고 이름 충돌 시 무변경 명시
- [ ] **2. [P1-2]** §2.4 인증 적용 범위를 partial clone 지연 fetch(`checkout`/`reset`/`sparse-checkout`) 및 `kb-data` `clone`/`pull`까지 확대
- [ ] **3. [P1-3]** §2.2 glob 매칭을 `common/meta.py:_glob` 기반으로 통일(또는 `fnmatch` 제약과 예시 정정)
- [ ] **4. [P1-4]** §4 `--check`를 `refs/heads/<branch>` 정확 일치 검증으로 수정
- [ ] **5. [P1-5]** §3.2·§3.3에 `repo` URL 변경, `kb-data` origin URL/branch 변경, 상대 경로 origin, detached HEAD 처리 추가
- [ ] **6. [P1-6]** §3.2 5) 순서를 **삭제 → 빈 폴더 정리 → 추가/덮어쓰기(심볼릭 링크 선제거)** 로 수정
- [ ] **7. [P2-1]** §4 `--once --dry-run`의 `raw-sync.lock` 획득 및 미푸시 커밋 push 금지 명시
- [ ] **8. [P2-2]** `raw_sync` 최상위 키의 필수 vs 선택(기본 `[]`) 여부 최종 결정 및 Breaking Change 영향 기록
- [ ] **9. [P2-3]** `ls-tree -d` 기반 `tree` 타입 검증, `.raw-sync.json` 경로 충돌 차단, 정규화된 `paths` 저장 명시
- [ ] **10. [P2-4]** 불완전 clone 복구, 미푸시 커밋 push를 §3.5 1회로 통합, rebase 충돌 교착 시 운영 복구 절차 추가
- [ ] **11. [P2-5]** `git cat-file --batch` 기반 바이트 무변조 읽기 및 non-UTF-8 파일명 처리 명시
- [ ] **12. [P2-6]** `--accept-empty <name>` 항목 스코프화, `--prune` 검증/commit 메시지/캐시 정리, CLI 출력·조합·빈 설정 계약 명시
- [ ] **13. [P2-7]** 원격 git 하위 프로세스 타임아웃 정책 확정
- [ ] **14. [P3-1~P3-4]** §5.2 `module-map.yaml` 오류 정정, `--`/`--no-tags`/선행 tree 비교/author email/경계 조건 및 §9 시험 시나리오 추가
