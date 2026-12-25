# S/W 지식 베이스 & MCP v1 구현 리뷰 및 검증 보고서 (spec v02 기준)

- 검토일: 2026-12-25
- 기준 문서: `plan/sw-지식베이스-mcp-구현-spec-v02.md`
- 검토 대상 커밋: `727ae11` (`Implement kb-server v1 per the v02 spec`)
- 목적: 스펙 v02 대비 구현 일치 여부 점검, 시뮬레이션/실측 기반 결함 식별, 이후 수정 작업용 체크리스트 제공

---

## 1. 총평 및 검증 범위

전반적으로 `kb-server` 구현은 spec v02의 아키텍처, DDL, 잠금 전략, 멱등성 규칙(24가지 도착 순서 × 2회), 보안 장치(Host/Origin, Bearer 상수 시간 비교, 시크릿 마스킹, 경로 탈출 차단)를 매우 충실하게 반영하고 있다.

다만 정적 코드 리뷰와 별도 시뮬레이션 검증을 통해 **실제 운영 및 스펙 요구사항에서 문제가 되는 결함·누락 15건**(높음 4건, 중간 5건, 낮음 6건)을 확인했다.

### 검증 수행 내역

| 구분 | 내용 | 결과 |
|---|---|---|
| 기존 단위·통합 테스트 | `python3 -m pytest --ignore=tests/test_mcp_server.py --ignore=tests/test_e2e.py` | **294 passed / 0 failed** (126s) |
| MCP 도구 로직 직접 검증 | `mcp_server/tools.py` 7개 도구 계약·경로 탈출·별칭·동시성 시뮬레이션 | 기본 계약 통과 / **결함 2건 확인** |
| 커스텀 시뮬레이션 20종 | 실제 Git/SQLite/정규식/스레드 동시성(8 writer + 3 backup) 기반 재현 | **결함 11건 실측 확인**, 동시성/FTS5 bm25 정상 확인 |
| 미실행 테스트 (환경 미설치) | `tests/test_mcp_server.py`, `tests/test_e2e.py` | 현재 워크스페이스에 `.venv`(`mcp==2.4.1`, `httpx`) 및 `node_modules`(`llm-wiki-compiler`) 미설치로 미실행 (`mcp_server/server.py`는 정적 검토 수행) |

---

## 2. Spec v02 섹션별 준수 현황

| 스펙 섹션 | 모듈 | 상태 | 요약 |
|---|---|---|---|
| §1 저장소·초기화 | `scripts/init_kb_data.py`, 루트 설정 파일 | 통과 (경미 1건) | 디렉토리/파일 골격 및 미덮어쓰기 준수. `server.py` import 경로 미세 차이 |
| §2.1~2.2 설정 검증 | `common/config.py` | 일부 미흡 | 알 수 없는 키·범위 검증 우수. `perforce.port` 타입/공백 및 `timeout_seconds` `.inf` 미검증 |
| §2.3 시크릿·마스킹 | `common/env.py` | **결함** | `JIRA_PAT` 존재 시 무조건 `JIRA_USER`/`JIRA_PASSWORD` 삭제 → `api_type=cloud` 충돌 |
| §2.4 메타데이터 | `common/meta.py` | 일부 미흡 | branch/module 판정 우수. `normalize_path`에 Unicode NFC 정규화 누락 |
| §2.5~2.6 LLM·잠금 | `common/llm.py`, `common/lock.py` | 일부 미흡 | `flock` 잠금 우수. `LLMClient.chat`에서 `http.client.IncompleteRead` 미포착 |
| §3.1~3.2 DB DDL | `db/schema.py`, `db/connection.py` | **통과** | `cases.db`(3), `search.db`(9), PRAGMA(WAL/5000/FK) 스펙과 100% 일치 |
| §3.3 색인·3단계 검색 | `db/search_index.py` | **결함** | 3단계 검색·조사 제거·bm25 가중치 정상. **`source` 타입 `module` 컬럼이 항상 빈 문자열** |
| §3.4 백업 | `db/backup.py` | **통과** | 쓰기 중 백업(8쓰레드 동시성) 검증 완료. `_prune` 잘못된 파일명 예외 방어만 보강 여지 |
| §4 Wiki 빌드 | `wiki_build/*` | **결함/운영 갭** | 0~6단계·복원·감소율 안전장치 우수. **HTTPS `kb-data` Git 인증 누락**, 빈 원문 식별자 환각 미탐, `AP` 분류 페이지 index 누락 |
| §5 수집기·링커 | `collector/*` | **결함** | 1-hop·revert 재계산·오류 격리 우수. **merge commit 파일 누락**, **Perforce ztag 파싱 손상**, JIRA 400 무한 폴백, `updated_since` 경계값 |
| §6 사례 빌더·정정 | `case_builder/*` | 통과 (경미 2건) | 24순서 멱등성·Duplicate·`first_guess`·save 병합 우수. `cleanup` 빈 문자열 처리·C 함수명 추출 경미 이슈 |
| §7 MCP 서버·도구 | `mcp_server/*` | **결함** | 7개 도구·보안 미들웨어·동시성 우수. **`find_cases` camelCase 식별자 매칭 불능**, `get_page(source)` `module` 공백 |
| §9 운영·접속 확인 | `scripts/check_connections.py`, `README.md` | 일부 미흡 | `JIRA_PAT`+cloud 충돌 및 SSH URL `slug()` 오작동 영향 |

---

## 3. 발견된 문제 상세 (수정 가이드)

심각도 기준:
- **P1 (높음)**: 스펙 기능 누락 또는 실제 운영/검색에서 명확한 오작동 발생
- **P2 (중간)**: 특정 조건(운영 환경·데이터 패턴)에서 데이터 손상, 장애, 성능 저하 발생
- **P3 (낮음)**: 경계값, 방어 로직, 마이너 스펙 불일치

---

### [P1-1] `find_cases`에서 `camelCase` 식별자 매칭이 완전히 동작하지 않음

- **위치**: `mcp_server/tools.py:232-253` (`_match_text`, `_match_case`)
- **스펙 근거**: §3.3 식별자 추출(camelCase), §7.3 `find_cases` 매칭("식별자 1개 이상 일치... 식별자 일치면 최소 0.5")
- **원인**:
  - `_match_case` 248행에서 `lowered = body.lower()`로 소문자화한 뒤 `_match_text(conditions[name], lowered, ...)`에 넘긴다.
  - `_match_text` 236행이 `extract_identifiers(body)`를 소문자화된 `body`에 호출한다.
  - 그러나 `db/search_index.py:12`의 camelCase 정규식(`\b[A-Za-z][A-Za-z0-9]*[a-z][A-Z][A-Za-z0-9]{2,}\b|\b[a-z][A-Z][A-Za-z0-9]{2,}\b`)은 대문자 `[A-Z]`를 필요로 하므로, 소문자 문자열에서는 camelCase 식별자가 **0건** 추출된다.
- **실측 결과**:
  - 사례 본문에 `txPowerCtrl failed after reset`가 있을 때:
    - `find_cases(text="txPowerCtrl alpha bravo charlie delta echo foxtrot")` → **0건 반환** (기대: 1건, score `>= 0.5`)
    - `find_cases(text="txPowerCtrl alpha bravo")` → score `0.3333` 반환 (기대: `0.5`)
    - `extract_identifiers("txpowerctrl failed")` → `[]`
- **권장 수정**:
  - `_match_text(query, body, lowered, is_log)`처럼 원문 `body`와 소문자 `lowered`를 함께 전달(또는 `_match_case`에서 `extract_identifiers(body)`를 원문으로 1회 계산)하여 식별자 추출은 **원문 `body`**로 수행한다.
  - 회귀 테스트 추가: `tests/test_mcp_server.py`에 `txPowerCtrl` 등 camelCase 식별자 단독 일치 및 점수 `>= 0.5` 검증 추가.

---

### [P1-2] `source` 타입 문서의 `module` 메타데이터가 색인과 `get_page`에서 모두 누락됨

- **위치**: `db/search_index.py:88-104` (`_index_sources`), `mcp_server/tools.py:102-110` (`_source_page`)
- **스펙 근거**: §3.3 "메타 연결: `wiki`는 `page-modules.yaml` → `module`(복수 시 첫 모듈 또는 `, ` 구분), `source`는 `features.yaml`의 `docs` 매핑."
- **원인**:
  - `_index_sources`는 `features.yaml`의 `docs` 매핑으로 `documents[raw] = [feature_names]`를 구해 `from_branch`/`until_branch`는 채우면서, `_insert(..., "source", "", ...)`에서 `module`을 빈 문자열 `""`로 하드코딩했다.
  - `mcp_server/tools.py:_source_page`도 `_page(..., title, "", ...)`로 `module`을 빈 문자열로 반환한다.
- **실측 결과**:
  - fixture(`feat-a-hld.md` → `feature-A` → `modules: [L1/TX]`) 기준:
    - `search_sections(conn, "THERMAL_LIMIT_IND", type="source")` → 1건 (`module=''`)
    - `search_sections(conn, "THERMAL_LIMIT_IND", type="source", module="L1/TX")` → **0건** (모듈 필터 지정 시 원문 전체가 검색에서 누락됨)
    - `tools.get_page(cfg, "hld-srs-data/feat-a-hld.md")["module"]` → `""`
- **권장 수정**:
  - `documents.get(nfc(raw), [])`에 연결된 feature들의 `modules`를 중복 제거해 `", ".join(...)`으로 채운다(`_index_sources` 및 `_source_page` 공통 헬퍼화 권장).
  - 회귀 테스트 추가: `tests/test_search_index.py`, `tests/test_mcp_server.py`에 `type="source", module="L1/TX"` 검색 및 `get_page`의 `module` 값 검증 추가.

---

### [P1-3] `jira.api_type: cloud`와 `.env`의 `JIRA_PAT`이 함께 있으면 빈 Basic 인증이 전송됨

- **위치**: `common/env.py:21-23`, `collector/jira.py:21-25`
- **스펙 근거**: §2.3 "`JIRA_PAT`이 있으면 `JIRA_USER`/`JIRA_PASSWORD`는 무시한다", §5.1 "`api_type=server`에서 `JIRA_PAT`이 있으면 Bearer, 없으면 Basic. `api_type=cloud`는 Basic(`JIRA_USER`/`JIRA_PASSWORD`)"
- **원인**:
  - `common/env.py:load_env`가 `api_type`과 무관하게 `JIRA_PAT`이 있으면 `JIRA_USER`/`JIRA_PASSWORD`를 무조건 `pop`한다.
  - 이후 `collector/jira.py:Jira.__init__`는 `api_type == "cloud"`일 때 `JIRA_PAT`을 무시하고 `HTTPBasicAuth(secrets.get("JIRA_USER", ""), secrets.get("JIRA_PASSWORD", ""))`를 생성하므로, 아이디/비밀번호가 빈 문자열(`Authorization: Basic Og==`)로 전송된다.
  - 기존 `tests/test_collector.py`의 cloud 테스트는 `Authorization` 헤더가 `Basic`으로 시작하는지만 확인하고 디코딩된 자격증명을 확인하지 않아 이를 놓쳤다.
- **실측 결과**:
  - `.env`에 `JIRA_PAT`, `JIRA_USER`, `JIRA_PASSWORD`가 모두 있을 때 `api_type=cloud` 요청 헤더: `Authorization: Basic Og==` (디코딩 결과 `":"`).
- **권장 수정**:
  - `load_env`에서 `JIRA_USER`/`JIRA_PASSWORD`를 미리 지우지 말고(또는 `server`일 때만 `JIRA_PAT`을 요청 키에 포함), 인증 선택 책임을 `Jira.__init__`로 일원화한다. 단, `server` + `JIRA_PAT` 사용 시 `JIRA_USER`/`JIRA_PASSWORD`를 쓰지 않는다는 테스트(`test_env_reads_only_requested_keys_and_pat_wins`)의 기대 계약을 함께 맞춘다.
  - 회귀 테스트 추가: `api_type="cloud"` + `JIRA_PAT` 동시 설정 시 실제 `JIRA_USER:JIRA_PASSWORD`가 Basic 헤더에 담기는지 검증.

---

### [P1-4] Git merge commit의 변경 파일이 `commit_files`에 전혀 저장되지 않음

- **위치**: `collector/github.py:70-78` (`new_commits`)
- **스펙 근거**: §5.2 "새 commit과 변경 파일은 전부 저장한다", §5.4 1-hop 수집 경계, §6.1 JIRA 없는 PR 판정
- **원인**:
  - `git log --branches ... -z --name-only --no-renames`는 Git 기본 동작상 **부모가 2개 이상인 merge commit에 대해 변경 파일 목록을 출력하지 않는다.**
  - `case_builder/rules.py:117`은 이미 `git show -U0 --diff-merges=first-parent`로 merge commit diff를 읽고 있으나, 수집 단계(`collector/github.py`)에는 `--diff-merges=first-parent`가 빠져 있다.
- **영향 및 실측 결과**:
  - 실제 Git 저장소에서 `2024-12-20`에 `l1/tx/a.c`를 수정한 feature branch를 `2025-01-05`에 `--no-ff` merge 후 `full_since="2025-01-01"`로 수집한 결과:
    - 수집된 commit: `[('2fc72ace', [])]` → **변경 파일 0건** (`l1/tx/a.c` 누락).
  - 이로 인해 ① `since` 이전 작성 후 `since` 이후 merge된 PR, ② 커밋 250건 초과 PR(GitHub `/pulls/{n}/commits` 250건 상한), ③ merge 충돌 해결 파일이 있는 PR에서 `commit_files`가 비어 **1-hop JIRA 조회 누락, JIRA 없는 PR 사례 누락, 사례의 `files`/`module` 공백**이 발생한다.
- **권장 수정**:
  - `collector/github.py:new_commits`의 `git log` 인자에 `--diff-merges=first-parent`(Git 2.31+, 스펙 요구 Git 2.37+에서 지원)를 추가해 merge commit의 first-parent 기준 변경 파일이 `commit_files`에 저장되도록 한다.
  - 회귀 테스트 추가: `since` 이전 branch commit을 `since` 이후 `--no-ff` merge했을 때 `commit_files`에 해당 파일과 `module`이 저장되는지 검증.

---

### [P2-1] `wiki_build.build`의 Git `pull`/`push`에 HTTPS 인증(`GIT_TOKEN`/`GIT_ASKPASS`)이 없음

- **위치**: `wiki_build/build.py:41-47`, `253-258` (`Git.run`, `run_build`)
- **스펙 근거**: §2.3 "Git 인증: clone/fetch URL에 토큰을 삽입하지 않고, 임시 `GIT_ASKPASS` 스크립트 또는 `http.extraHeader`로 전달한다", §4.6 push
- **원인**:
  - `collector/github.py`는 `git_auth(secrets)`로 임시 `GIT_ASKPASS`를 구성해 `GIT_USER`/`GIT_TOKEN`을 전달한다.
  - 반면 `wiki_build/build.py`는 `.env`에서 `LLM_API_KEY`만 읽고, `Git.run`은 `GIT_TERMINAL_PROMPT=0`만 설정한 채 `pull`/`push`를 실행한다.
- **영향**:
  - `kb-data`의 `origin` remote가 SSH가 아닌 사내 GHES HTTPS URL인 경우, `wiki_build.build`의 0단계 `pull`과 6단계 `push`가 인증 실패로 항상 중단된다.
- **권장 수정**:
  - `wiki_build/build.py`에서도 `GIT_USER`, `GIT_TOKEN`을 로드(및 로그 마스킹 대상에 포함)하고, `pull`/`push` 실행 시 `collector.github.git_auth`(또는 `common`으로 이동한 공용 헬퍼)를 적용한다. (토큰이 비어 있으면 기존 SSH/로컬 동작 그대로 유지.)

---

### [P2-2] Perforce `-ztag` 파서가 미등록 필드와 빈 줄을 이전 필드에 이어 붙여 경로·설명을 손상시킴

- **위치**: `collector/perforce.py:7-8`, `36-49` (`FIELD`, `records`)
- **스펙 근거**: §5.3 "`p4 -ztag` 같은 기계용 출력으로 실행한다"
- **원인**:
  - `FIELD` 정규식이 특정 필드명 목록만 허용하고, 목록에 없는 줄은 `elif found and name: found[-1][name] += f"\n{line}"`로 직전 필드에 이어 붙인다.
  - 실제 `p4 -ztag describe -s` 출력에는 `... stream`, `... movedFile0`, `... job0`, `... jobstat0`, `... shelved` 등 추가 필드와 레코드 구분용 빈 줄(`""`)이 포함된다.
- **실측 결과**:
  - `... stream //depot/main`, `... movedFile0 //depot/l1/tx/old.c`, 레코드 끝 빈 줄 입력 시:
    - `desc` → `'PROJ-5 fix\n... stream //depot/main'` (오염)
    - `depotFile0` → `'//depot/l1/tx/a.c\n... movedFile0 //depot/l1/tx/old.c'` (파일 경로 파괴 → `module` 매칭 실패)
    - `depotFile1` → `'//depot/l1/tx/b.c\n'` (줄바꿈 잔존 → 경로/모듈 불일치)
  - 추가로 `perforce.py:60`의 `records(runner(["-ztag", "describe", ...]))[0]`는 빈 출력 시 `IndexError`를 발생시킨다.
- **권장 수정**:
  - `FIELD = re.compile(r"\.\.\. ([A-Za-z0-9_]+)(?: (.*))?")`로 모든 `... <key>` 필드를 일반 파싱한다.
  - 빈 줄(`line == ""`)은 멀티라인 `desc` 내부에서만 유지하고 레코드 종료 시점(또는 `desc` 외 필드)에는 이어 붙이지 않도록 수정(모든 non-`desc` 필드는 단일 행 취급 또는 `strip()`).
  - `details` 생성 시 `records(...)`가 비어 있으면 건너뛰도록 방어한다.

---

### [P2-3] JIRA 삭제/권한 없음(404/403) 이슈가 `issues`에 남아 매 30분마다 100건 개별 API 폴백 반복

- **위치**: `collector/jira.py:99-109` (`collect`)
- **스펙 근거**: §5.1 "저장된 이슈 중 이번 결과에 없는 키는 `key in (...) AND updated >= ...`로 100개씩 재조회한다. 400이면 키별 조회로 대체하고 404는 건너뛴다."
- **원인**:
  - 한 번 삭제되거나 권한이 박탈된 이슈 키(예: `PROJ-404`)가 `search.db:issues`에 영구히 남는다.
  - 이후 매 30분 실행마다 `PROJ-404`가 속한 100개 키 묶음의 `key in (...)` JQL이 항상 HTTP 400으로 실패한다.
  - 그 결과 해당 묶음의 **변경되지 않은 99개 이슈까지** 매번 `GET /rest/api/2/issue/<key>`로 개별 재조회하고 `issues` 저장 + `sections` FTS5 재색인을 무한 반복한다.
- **영향**:
  - 운영 기간이 길어져 삭제/이동 이슈가 10개만 쌓여도 매 30분마다 최대 1,000건의 불필요한 개별 JIRA API 호출과 FTS 재색인이 발생해 rate limit 및 동기화 지연을 유발한다.
- **권장 수정**:
  - 개별 조회(`get_issue`)에서 404/403이 확정된 키를 별도 표시(예: `issues` 조회 대상에서 제외하거나 `sync_state`/보조 컬럼 또는 주기적 재확인)하거나, 적어도 개별 폴백으로 받아온 이슈 중 기존 `updated_at`과 같은 행은 `save_issues`/`reindex_issues`에서 제외한다.

---

### [P2-4] `checks.py`에서 원문에 식별자가 0개일 때 LLM이 지어낸 식별자 경고를 놓침

- **위치**: `wiki_build/checks.py:48-61` (`_source_warnings`)
- **스펙 근거**: §4.3 "식별자 diff: 연결된 `sources/` 대비 누락된 식별자 및 원문에 없는 신규 식별자"
- **원인**:
  - 53행 조건이 `if original:`(원문에서 추출된 식별자 리스트가 비어 있지 않을 때)로 되어 있다.
  - 원문 마크다운에 식별자가 하나도 없는데 wiki 페이지에 LLM이 `NV_HALLUCINATED_ID` 같은 없는 식별자를 만들어 넣은 경우 `original`이 `[]`이므로 비교 자체가 건너뛰어진다.
- **실측 결과**:
  - 식별자 없는 `sources/plain.md`에서 `NV_HALLUCINATED_ID`를 포함한 `wiki/concepts/plain.md` 검사 시 `warnings == []`.
- **권장 수정**:
  - `has_source = False` 플래그를 두고 실제 `sources/<name>` 파일을 1개 이상 읽었을 때 `if has_source:` 조건으로 `missing`/`added`를 모두 계산한다.

---

### [P2-5] `taxonomy.yaml`에 옵션 `AP`가 정의되면 `AP` 분류 페이지가 `wiki-index/` 전체에서 사라짐

- **위치**: `wiki_build/index_builder.py:51-57`, `69-105` (`build_index`)
- **스펙 근거**: §2.4 "`taxonomy.yaml`: `CP.overall`, `CP.layers`, `CP.cross-cutting` 리스트(옵션 `AP`)", §4.5
- **원인**:
  - `taxonomy_names(meta.taxonomy)`는 `CP`와 `AP`를 모두 수집해 `known`에 넣는다.
  - 따라서 `AP` 하위 모듈(예: `RIL`)로 분류된 페이지는 `known`에 포함되므로 `_unclassified`로 가지 않는다.
  - 그런데 `build_index` 69행은 `CP`만 순회하고 `AP` 트리를 생성하지 않으므로, `AP` 모듈 페이지가 `wiki-index/` 어디에도 링크되지 않고 완전히 증발한다.
- **실측 결과**:
  - `taxonomy`에 `AP: {layers: [RIL]}`, `page-modules`에 `ap-page: {modules: [RIL]}` 설정 시: `ap_files=[]`, `ap_page_indexed=False` (`CP/index.md`의 `_unclassified`에도 없음).
- **권장 수정**:
  - `meta.taxonomy`의 최상위 그룹(`CP`, 옵션 `AP`)별로 루프를 돌려 `<group>/index.md` 이하를 생성하거나, 1차에서 `CP`만 지원할 것이라면 `known`도 `CP` 기준으로만 계산해 `AP` 페이지가 `_unclassified`로 누락 없이 노출되게 한다.

---

### [P3-1] `common/llm.py`에서 `http.client.IncompleteRead` 미포착 시 wiki 빌드 중단 가능

- **위치**: `common/llm.py:30-38`, `wiki_build/classify.py:45`
- **스펙 근거**: §2.5, §4.4 "LLM 실패 시 그 페이지는 기록하지 않고 다음 빌드에서 재시도한다. 빌드는 계속한다."
- **원인**:
  - `LLMClient.chat`은 `(HTTPError, ValueError, OSError)`만 잡는다.
  - Python 3.12 실측 결과 `http.client.IncompleteRead`는 `OSError`도 `ValueError`도 아니다(`http.client.HTTPException` 하위).
  - 서버가 응답 본문 전송 도중 연결을 끊으면 `IncompleteRead`가 `LLMError`로 변환되지 않고 그대로 전파되어, `classify_new_pages`의 `except (LLMError, ...)`를 통과해 **빌드 전체를 중단**시킨다.
- **권장 수정**:
  - `common/llm.py`에서 `http.client.HTTPException`도 포착해 재시도(`retry=True`) 후 `LLMError`로 변환한다.

---

### [P3-2] `common/config.py`의 `perforce.port` 및 `llm.timeout_seconds` 경계 검증 미흡

- **위치**: `common/config.py:30-33`, `94`, `151-152`
- **스펙 근거**: §2.2 필수 항목·타입·범위 검증
- **실측 결과**:
  - `perforce.enabled: true`일 때 `port: "   "`(공백 문자열) 또는 `port: 1666`(정수)이 통과함.
  - `llm.timeout_seconds: .inf`(YAML 무한대)가 통과함.
- **권장 수정**:
  - `_positive_number`에 `math.isfinite(v)` 추가.
  - `perforce.port`는 `None` 또는 `str`만 허용하고, `perforce.enabled`가 `True`이면 `_str(perforce.port)`(비공백 문자열) 및 비어 있지 않은 `paths`를 요구하도록 수정.

---

### [P3-3] `collector/jira.py:updated_since`의 `overlap_minutes=0` / 시계 역행 경계값

- **위치**: `collector/jira.py:88-92`
- **스펙 근거**: §2.2 `polling.overlap_minutes >= 0`, §5.1 상대 시간 조회
- **실측 결과**:
  - `overlap_minutes=0`이고 `now == last_success_at`이면 `"-0m"` 생성.
  - NTP 보정 등으로 `now < last_success_at`(예: 5분 역행)이면 `"--5m"`(잘못된 JQL 문법) 생성.
- **권장 수정**:
  - `minutes = max(1, max(0, math.ceil((now - last_success_at).total_seconds() / 60)) + overlap_minutes)`로 하한을 보장한다.

---

### [P3-4] `common/meta.py:normalize_path`의 Unicode NFC 정규화 누락

- **위치**: `common/meta.py:17-21`
- **스펙 근거**: §2.4 경로 정규화, 부록 A NFD 파일명 처리
- **실측 결과**:
  - `module-map.yaml`이 NFC(`l1/한글 폴더/**`)일 때 macOS 등에서 커밋된 NFD 경로 입력 시 `match_path_to_module`이 `None` 반환.
- **권장 수정**:
  - `normalize_path`에 `unicodedata.normalize("NFC", path)`를 추가한다.

---

### [P3-5] `collector/github.py:slug`가 SCP 형식 SSH URL을 잘못 파싱함

- **위치**: `collector/github.py:28-30`
- **스펙 근거**: §2.1, §5.2 GitHub API 호출
- **실측 결과**:
  - `slug("git@github.example.com:team/modem.git")` → `"git@github.example.com:team/modem"` (기대: `"team/modem"`).
- **권장 수정**:
  - `url`에 `://`가 없고 `:`가 있으면 `url.split(":", 1)[1]` 경로를 사용하도록 보강(HTTPS URL은 기존과 동일).

---

### [P3-6] 기타 경미 개선 사항

1. **`case_builder/store.py:155-161` (`cleanup`) 및 공백 정정**:
   - `save("log_analysis", id, {"issue_key": "", "correction": ""})`처럼 빈 문자열이 저장된 행은 `correction IS NULL AND issue_key IS NULL`에 걸리지 않아 365일 정리에서 영원히 제외됨(실측 확인: `deleted=0`). `COALESCE(correction, '') = '' AND COALESCE(issue_key, '') = ''`로 조건을 맞추고, `correction` 판정도 `.strip()` 기준으로 일관화 권장.
2. **`wiki_build/index_builder.py:25-41` (`uncovered_chapters`)**:
   - `meta/feature-checks/<name>.yaml`의 `source`가 문서 경로 없이 `#온도 제한`만 적힌 경우 매칭되지 않아 미커버 장으로 오탐(실측 확인). 문서가 1개인 경우 또는 `#장제목` 접미사 보조 매칭 여부 검토 권장.
3. **`wiki_build/diagrams.py` 및 `db/search_index.py:clean_source`**:
   - PlantUML `return`, `hnote`/`rnote`, 따옴표 없는 하이픈 이름(`L1-TX -> RF-CTRL`)은 미변환(`unconverted`)으로 빠짐.
   - `clean_source`는 한 줄짜리 `skinparam`만 제거하고 여러 줄 블록(`skinparam sequence { ... }`)의 내부 줄은 남김(실측 확인).
4. **`wiki_build/clean.py:55` (`llm_note_changes`)**:
   - `log_text` 안에 ```` ``` ````가 포함된 경우 마크다운 코드 펜스가 깨짐(4개 이상 백틱 또는 동적 펜스 길이 사용 권장).
5. **`mcp_server/server.py:15` & `BearerAuth`**:
   - 스펙 §1은 `from mcp.server.mcpserver import MCPServer`를 명시하나 코드는 `from mcp.server import MCPServer` 사용(`mcp==2.4.1`에서 재노출되면 동작하지만 스펙 문구와 맞추면 더 안전).
   - `BearerAuth`는 `Bearer ` 접두사를 대소문자 구분 비교함(RFC 9110상 scheme은 대소문자 무관).
6. **`case_builder/rules.py:19,26-28` (`functions_in`)**:
   - `git diff -U0` hunk 헤더에서 첫 `ident(`를 추출하므로, C 매크로(`__attribute__((...))`)나 제어문(`if (x)`)이 hunk 헤더에 잡히면 함수명으로 오추출될 수 있음(예약어 `if`/`for`/`while`/`switch`/`__attribute__` 제외 권장).

---

## 4. 시뮬레이션·실측 검증 결과표

| # | 검증 항목 | 방법 | 결과 |
|---|---|---|---|
| 1 | 전체 pytest (`test_mcp_server`/`test_e2e` 제외) | `python3 -m pytest` | **294 passed** (0 failed, 126s) |
| 2 | `find_cases` camelCase 식별자 매칭 | `tools.find_cases(text="txPowerCtrl ...")` | **결함 확인** (P1-1: 0건 / score 0.333) |
| 3 | `source` 타입 `module` 필터 검색 및 `get_page` | `search_sections(..., type="source", module="L1/TX")` | **결함 확인** (P1-2: 0건, `module=""`) |
| 4 | `JIRA_PAT` + `api_type=cloud` 인증 헤더 | `load_env` → `Jira` 요청 헤더 디코딩 | **결함 확인** (P1-3: `Basic Og==`) |
| 5 | Git merge commit `commit_files` 수집 | 실제 bare mirror + `--no-ff` merge + `full_since` | **결함 확인** (P1-4: 파일 0건) |
| 6 | Perforce `-ztag` 추가 필드(`stream`, `movedFile0`)·빈 줄 | `perforce.records()` 실행 | **결함 확인** (P2-2: `desc`/`depotFile` 오염) |
| 7 | `github.slug` SCP SSH URL | `github.slug("git@github.example.com:team/modem.git")` | **결함 확인** (P3-5) |
| 8 | `config.py` 경계값(`perforce.port`, `.inf`) | `load_config` 실행 | **결함 확인** (P3-2) |
| 9 | 빈 원문 대비 wiki 환각 식별자 경고 | `checks.check_pages` 실행 | **결함 확인** (P2-4: 경고 누락) |
| 10 | `jira.updated_since` `overlap=0` / 시계 역행 | `jira.updated_since` 실행 | **결함 확인** (P3-3: `"-0m"`, `"--5m"`) |
| 11 | `meta.match_path_to_module` NFD 한글 경로 | NFD 문자열 입력 | **결함 확인** (P3-4: `None`) |
| 12 | `store.cleanup` 빈 문자열 `issue_key`/`correction` | `save_log_analysis` → `cleanup` | **결함 확인** (P3-6: `deleted=0`) |
| 13 | 동시 쓰기(8 스레드 `tools.save`) + `run_backup` 3회 | `ThreadPoolExecutor(9)` 동시 실행 | **정상** (120/120건, 오류 0건) |
| 14 | FTS5 `bm25(sections, 5.0, 1.0)` 제목 가중치 | 12건 코퍼스 실측 | **정상** (`title-hit: 2.5052` > `body-hit: 1.2549`) |
| 15 | FTS5 특수문자 쿼리(`"test"`, `OR AND NOT`, `(((` 등) | `search_sections` 실행 | **정상** (예외 0건) |
| 16 | `mcp_server/tools.py` 7개 도구 계약·경로 탈출·별칭 | 직접 호출 검증 | **정상** (P1-1, P1-2 외 모두 통과) |
| 17 | `taxonomy.yaml` `AP` 섹션 포함 시 `build_index` | `index_builder.build_index` 실행 | **결함 확인** (P2-5: `AP` 페이지 누락) |
| 18 | `wiki_build/build.py` HTTPS Git 인증 지원 여부 | `Git.run` 검사 | **운영 갭 확인** (P2-1: `GIT_ASKPASS` 미사용) |

---

## 5. 수정 작업 체크리스트 (권장 순서)

이후 수정 시 아래 순서대로 코드 수정 + 회귀 테스트 추가를 진행하면 된다.

- [ ] **1. [P1-1] `mcp_server/tools.py`**: `_match_text`에서 식별자 추출을 소문자 전 원문 `body`로 수행하도록 수정 + `camelCase` 회귀 테스트 추가
- [ ] **2. [P1-2] `db/search_index.py`, `mcp_server/tools.py`**: `source` 색인 및 `_source_page`에서 `features.yaml`의 `docs` → `modules`를 `module` 컬럼에 반영 + 회귀 테스트 추가
- [ ] **3. [P1-3] `common/env.py`, `collector/jira.py`**: `api_type=cloud`일 때 `JIRA_PAT`이 `JIRA_USER`/`JIRA_PASSWORD`를 지우지 않도록 수정 + cloud Basic 디코딩 테스트 추가
- [ ] **4. [P1-4] `collector/github.py`**: `new_commits`의 `git log`에 `--diff-merges=first-parent` 추가 + `since` 이전 branch commit merge 회귀 테스트 추가
- [ ] **5. [P2-1] `wiki_build/build.py`**: `GIT_USER`/`GIT_TOKEN` 로드·마스킹 및 `pull`/`push`에 `git_auth` 적용 + 인증 필요 HTTP remote push/pull 테스트 추가
- [ ] **6. [P2-2] `collector/perforce.py`**: `-ztag` 일반 필드 파싱 및 빈 줄/빈 describe 방어 + `stream`/`movedFile0` 포함 회귀 테스트 추가
- [ ] **7. [P2-3] `collector/jira.py`**: 404/403 키로 인한 100건 배치 반복 400 폴백 방지(예: 404/403 제외 또는 `updated_at` 무변경 행 재저장·재색인 스킵)
- [ ] **8. [P2-4] `wiki_build/checks.py`**: 원문 파일이 존재하면 `original`이 비어 있어도 `원문에 없는 식별자` 경고 생성 + 테스트 추가
- [ ] **9. [P2-5] `wiki_build/index_builder.py`**: `taxonomy.yaml`에 `AP`가 있을 때 처리(`AP/` 트리 생성 또는 `CP` 외 `_unclassified` 유지) + 테스트 추가
- [ ] **10. [P3-1~P3-6]**: `IncompleteRead` 포착(`common/llm.py`), `perforce.port`/`.inf` 검증(`common/config.py`), `updated_since` 하한(`collector/jira.py`), `normalize_path` NFC(`common/meta.py`), SSH `slug`(`collector/github.py`), `cleanup` 빈 문자열(`case_builder/store.py`) 정리
- [ ] **11. 환경 구성 및 전체 테스트 재실행**:
  - `.venv` 생성 후 `requirements-dev.txt` 설치 → `.venv/bin/python -m pytest`로 `test_mcp_server.py`, `test_e2e.py` 포함 전체 통과 확인
  - `npm install` (Node 24+) 후 spec 부록 B 미검증 항목(`--retry-truncated` 실제 `llm-wiki-compiler 1.7.0` 동작, 실제 사내 LLM `tool_choice: required` 및 L1/TX 문서 10~20개 시범) 검증
