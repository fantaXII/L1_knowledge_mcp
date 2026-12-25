# S/W 지식 베이스 & MCP v1 구현 스펙 (v02)

- 작성일: 2026-12-25
- **[v01](sw-지식베이스-mcp-구현-spec.md)을 대체한다. [plan](sw-지식베이스-mcp-plan.md) 문서와 다르면 이 문서의 부록 A에 적힌 항목만 v02가 우선한다.**
- 설계 근거·주의사항: [sw-지식베이스-mcp-구조-검토.md](sw-지식베이스-mcp-구조-검토.md)
- 적용 범위: modem S/W **L1** 1차 버전 (`kb-server` 구현 + `kb-data` 초기화 스크립트 및 테스트 픽스처)
- 서버는 Linux를 전제한다.
- **Non-Goals (1차 제외)**: 의미 검색(임베딩·벡터 DB), MCP 코드 조회, `codebase-memory-mcp`, branch별 구현 여부 자동 코드 검사, PostgreSQL, 사용자별 rate limit, 사례 공통 교훈 자동 정리

---

## 1. 저장소 및 디렉토리 구조

현재 저장소(`L1_knowledge_mcp`)를 `kb-server`로 사용한다. `kb-data`와 서버 런타임 폴더(`data/`, `mirrors/`, `logs/`, `.env`)는 `kb-server` Git에서 분리한다.

```text
kb-server/                        # 현재 저장소 (L1_knowledge_mcp)
+-- config.yaml                   # 동작 설정 (§2.1)
+-- .env.example                  # 시크릿 키 목록 (§2.3)
+-- AGENTS.md                     # LLM 작업 경계 규칙
+-- package.json                  # llm-wiki-compiler 버전 고정
+-- requirements.txt              # 런타임 Python 패키지 버전 고정 (mcp==2.4.1, PyYAML, requests 등)
+-- requirements-dev.txt          # 개발/테스트 패키지 (pytest, httpx 등)
+-- common/
|   +-- __init__.py
|   +-- config.py                 # config.yaml 엄격 검증 로더
|   +-- env.py                    # .env 시크릿 로더 + 로그/오류 마스킹
|   +-- lock.py                   # fcntl.flock 기반 프로세스 잠금 (§2.6)
|   +-- meta.py                   # kb-data/meta/*.yaml 로더 + branch/module 판정
|   +-- llm.py                    # OpenAI 호환 Chat Completions 얇은 클라이언트
+-- db/
|   +-- __init__.py
|   +-- schema.py                 # cases.db / search.db DDL + WAL 초기화
|   +-- connection.py             # DB 연결 팩토리 + ATTACH 헬퍼
|   +-- search_index.py           # 절 분할, 식별자 추출, 3단계 검색 엔진
|   +-- backup.py                 # sqlite3.backup() + 무결성/건수 검증 + 보관 기간 정리
+-- wiki_build/
|   +-- __init__.py
|   +-- clean.py                  # llm-notes 내보내기, 원본 정리, 장 분할, 머리말 부착
|   +-- diagrams.py               # PlantUML / mermaid -> 풀어 쓴 텍스트 변환
|   +-- compiler.py               # llmwiki compile / lint subprocess wrapper
|   +-- checks.py                 # lint 파싱 + 400줄/잘림/식별자/혼합/중복 검사 + 감소율 안전장치
|   +-- classify.py               # 신규 페이지 모듈/feature LLM 분류
|   +-- index_builder.py          # 3단계 계층 index + feature 매트릭스/diff + 미커버 장 탐지
|   +-- build.py                  # 빌드 파이프라인 CLI (0~6단계)
+-- collector/
|   +-- __init__.py
|   +-- jira.py                   # JIRA filter/키 재조회 (PAT/Basic, 상태 조건 없음)
|   +-- github.py                 # bare mirror fetch, 커밋/파일 수집, revert 계산, PR API
|   +-- perforce.py               # p4 기계용 출력 수집 (enabled 시)
|   +-- linker.py                 # 1-hop JIRA 키 추출 및 issue_links upsert
|   +-- sync.py                   # 수집 CLI + sync_state 갱신
+-- case_builder/
|   +-- __init__.py
|   +-- rules.py                  # reconcile_all(): 저장 상태 → 사례 (순서 독립·멱등)
|   +-- summarizer.py             # LLM 요약 + git diff -U0 보조 함수명 추출
|   +-- store.py                  # cases/case_sources/log_analyses upsert, save 병합
|   +-- run.py                    # 사례 빌더 및 365일 경과 기록 정리 CLI
+-- mcp_server/
|   +-- __init__.py
|   +-- tools.py                  # MCP 도구 7개 순수 로직 (LLM 미사용)
|   +-- server.py                 # MCPServer Streamable HTTP + 동시성/Host/Origin/인증
+-- scripts/
|   +-- init_kb_data.py           # kb-data 초기 골격 생성 스크립트
|   +-- check_connections.py      # JIRA/Git/Perforce/LLM(tool_choice: required) 접속 시험
+-- tests/
    +-- fixtures/kb_data/         # 로컬 독립 테스트용 샘플 kb-data
    +-- test_common_config.py
    +-- test_db_and_backup.py
    +-- test_wiki_build.py
    +-- test_search_index.py
    +-- test_collector.py
    +-- test_case_builder.py
    +-- test_mcp_server.py
```

### `kb-data` 경계 규칙 (`scripts/init_kb_data.py` 생성 대상)

`init_kb_data.py`는 **이미 있는 파일을 덮어쓰지 않는다.**

| 경로 | 관리 주체 | 비고 |
|---|---|---|
| `raw-data/{confluence-data,hld-srs-data,manual-data}/` | 사람 / 내보내기 도구 | 서버는 기존 문서 수정 금지 |
| `raw-data/llm-notes/` | 서버(wiki 빌드만) | `general` 정정 지식 (§4.1) |
| `meta/{taxonomy,module-map,features,page-modules}.yaml`, `meta/feature-checks/` | 사람 (`page-modules.yaml`은 서버가 새 항목만 덧붙임) | Git 관리 |
| `wiki-rules.md` | 사람 | 본문 최대 400줄, 한국어 용어, 범위 혼합 금지 지침 |
| `.gitattributes` | 고정 | `* -text` (줄바꿈 변환으로 인한 해시 변경 방지) |
| `.gitignore` | 고정 | `.llmwiki/lock`, `.llmwiki/last-lint.json`, `log.md` 제외 |
| `.llmwiki/config.json` | 사람 | `{"version": 1, "sources": {"recursive": true, "exclude": []}}` |
| `.llmwiki/state.json` | 서버(자동) | `wiki/`와 **항상 같은 commit**에 포함 |
| `sources/`, `wiki/`, `wiki-index/` | 서버(자동) | 수동 수정 금지 |
| `AGENTS.md` | 고정 | 자동 생성 폴더 편집 금지 및 `llmwiki` 직접 실행 금지 명시 |

- `llm-wiki-compiler`는 포크/수정하지 않고 `package.json`에 버전(1.7.0)을 고정해 CLI로만 호출한다.
- Python `mcp` SDK는 `requirements.txt`에 `mcp==2.4.1`로 고정하고 `from mcp.server.mcpserver import MCPServer`를 사용한다.

---

## 2. 설정, 시크릿, 메타데이터 규칙 (`common/`)

### 2.1 `config.yaml` 전체 스키마

```yaml
paths:
  kb_data: ../kb-data
  data: ../data
  mirrors: ../mirrors

polling:
  overlap_minutes: 10             # 실행 주기는 cron이 유일한 기준 (§9.1)

jira:
  base_url: https://jira.example.com
  api_type: server                # server | cloud
  filter_id: 12345
  since: "2025-01-01"
  project_keys: [PROJ]            # 필수
  resolved_status: [Resolved, Closed]
  exclude_resolution: ["Cannot Reproduce", "Not a Bug"]
  duplicate_resolution: [Duplicate]

git:
  repos:
    modem: https://github.example.com/team/modem.git
  github_api_base: https://github.example.com/api/v3   # repos와 같은 GHES 주소

perforce:
  enabled: false
  port: ssl:p4.example.com:1666
  paths: ["//depot/modem/X/l1/..."]

llm:
  base_url: https://llm.example.com/v1
  model: your-model
  max_output_tokens: 16384
  timeout_seconds: 120
  token_param: max_tokens         # max_tokens | max_completion_tokens

wiki:
  max_lines: 400
  max_page_drop_percent: 20
  split_max_chars: 30000          # 대형 문서 장 분할 임계값

clean:
  internal_ip_ranges: ["10.0.0.0/8"]
  drop_headings: [목차, 결재]

cases:
  delete_uncorrected_after_days: 365
  max_llm_per_run: 50

mcp:
  host: 127.0.0.1
  port: 8000
  max_concurrency: 8
  max_results: 10
  allowed_hosts: []               # 비면 localhost만. 프록시 뒤에서는 공개 호스트명 필수
  allowed_origins: []             # 비면 localhost만
  auth_enabled: false             # 팀 공개 시 true

backup:
  target_dir: /mnt/kb-backup      # 미리 존재해야 함
  keep_days: 30
```

### 2.2 엄격 검증 규칙 (`common/config.py`)

- 경로 해석 우선순위: CLI `--config` → 환경 변수 `KB_CONFIG` → `./config.yaml`.
- `paths.*`가 상대 경로면 `config.yaml` 위치 기준으로 절대 경로로 변환한다.
- **알 수 없는 키 거부**: 최상위 및 각 섹션에 정의되지 않은 키가 있으면 `ConfigError`를 발생시키고 즉시 종료한다(오타로 인한 기본값 동작 방지).
- 필수 항목·타입·범위 검증:
  - `polling.overlap_minutes`: 0 이상 정수
  - `jira.api_type in {"server", "cloud"}`, `jira.since`는 `YYYY-MM-DD`, `jira.project_keys`는 필수이며 비어 있으면 오류
  - `llm.max_output_tokens >= 1024`, `llm.timeout_seconds > 0`, `llm.token_param in {"max_tokens", "max_completion_tokens"}`
  - `wiki.max_lines >= 1`, `0 <= wiki.max_page_drop_percent <= 100`, `wiki.split_max_chars >= 1000`
  - `clean.internal_ip_ranges`: 각 항목 `ipaddress.ip_network(strict=False)` 파싱 검증
  - `cases.delete_uncorrected_after_days >= 1`, `cases.max_llm_per_run >= 1`
  - `mcp.max_concurrency >= 1`, `mcp.max_results >= 1`, `1 <= mcp.port <= 65535`
  - `backup.keep_days >= 1`
  - `perforce.enabled == true`면 `perforce.port` 및 `perforce.paths` 비어 있으면 실패

### 2.3 시크릿 규칙 (`common/env.py`)

`.env`는 `config.yaml`과 같은 폴더에 둔다. 각 프로세스는 **필요한 키만** 읽는다(MCP 서버는 `MCP_AUTH_TOKENS`만).

`.env.example` 키 목록:

```text
JIRA_PAT=
JIRA_USER=
JIRA_PASSWORD=
GIT_USER=
GIT_TOKEN=
P4USER=
P4PASSWD=
LLM_API_KEY=
MCP_AUTH_TOKENS=
```

- `MCP_AUTH_TOKENS`는 쉼표 구분 Bearer 토큰 목록(`mcp.auth_enabled=true`일 때 필수).
- `JIRA_PAT`이 있으면 `JIRA_USER`/`JIRA_PASSWORD`는 무시한다.
- `redact_secrets(text, secrets)`: 등록된 모든 시크릿 값(길이 4자 이상)을 `***`로 치환. 모든 로깅 필터와 예외 출력에 적용한다.
- Git 인증: clone/fetch URL에 토큰을 삽입하지 않고, 임시 `GIT_ASKPASS` 스크립트 또는 `http.extraHeader`로 전달한다.

### 2.4 메타데이터 및 branch/module 판정 (`common/meta.py`)

지원 파일(`kb-data/meta/`):

- **`taxonomy.yaml`**: `CP.overall`, `CP.layers`, `CP.cross-cutting` 리스트(옵션 `AP`).
- **`module-map.yaml`**: 모듈명 → `{paths: [str | {path, from?, until?}], aliases?: [str]}`.
- **`features.yaml`**:
  - `branches.order`: `[X, Y, Z]` 순서 리스트
  - `branches.customer`: `{customer-a-y: Y}` 고객사 → 개발 branch 매핑
  - `features.<name>`: `{from?, until?, replaces?, modules: [], docs: [], jira?: [], functions?: [], nv?: []}`
- **`page-modules.yaml`**: `<page-slug>: {modules: [...], features: [...]}`.
- **`feature-checks/<name>.yaml`**: `[{id, requirement, source, log?, branch?}]`.

핵심 함수 계약:

- `resolve_dev_branch(branch: str | None) -> str | None`: `branches.order`에 있으면 그대로 반환, `branches.customer`에 있으면 매핑 값 반환, 없으면 `None`.
- `check_branch_applicability(target_branch, from_branch, until_branch) -> Literal["적용", "다른 branch", "모름"]`:
  - `target_branch`가 `None`이거나 `resolve_dev_branch` 결과가 `None`이면 `"모름"`.
  - `from_branch`와 `until_branch`가 **모두 비어 있으면 `"모름"`** (전체 branch 적용으로 간주하지 않는다).
  - 인덱스 비교: `from_idx` 이상(없으면 하한 없음)이고 `until_idx` 이하(없으면 상한 없음)면 `"적용"`, 아니면 `"다른 branch"`.
  - `from_branch`/`until_branch` 중 지정된 값이 `branches.order`에 없으면 `"모름"`.
- `match_path_to_module(path: str, branch: str | None = None) -> str | None`:
  - 경로 정규화(`./`, 선행 `/`, `\` → `/` 통일) 후 `fnmatch` / glob(`**`) 매칭.
  - `branch` 지정 시 판정이 `"다른 branch"`인 경로 규칙만 제외한다. `from`/`until`이 없는 규칙은 모든 branch에 적용하고, `"모름"`이면 후보로 둔다(`branch=None`이면 범위 무관 매칭). feature의 "범위 없음=모름" 규칙과는 다르다.
  - 복수 모듈 매칭 시 가장 긴 구체 패턴(와일드카드 제외 문자 수 기준)을 반환한다.
- **페이지/문서의 적용 범위**: 연결된 feature들의 `(from, until)`이 **모두 같을 때만** 그 범위를 기록하고, 다르면 비운다(=모름).

### 2.5 OpenAI 호환 LLM 클라이언트 (`common/llm.py`)

- `POST {llm.base_url}/chat/completions`, `Authorization: Bearer {LLM_API_KEY}`.
- `token_param` 키로 `max_output_tokens` 전달, `timeout_seconds` 적용.
- 응답 JSON 파싱 실패 또는 일시적 5xx/429 시 최대 2회 재시도(지수 백오프 1s, 3s).
- `check_connections.py` 전용으로 `tool_choice="required"` 지원 여부 프로브 메서드를 포함한다.

### 2.6 프로세스 잠금 (`common/lock.py`)

`fcntl.flock` 기반이다.

| 잠금 파일 | 용도 | 못 얻었을 때 |
|---|---|---|
| `<data>/build.lock` | wiki 빌드 중복 실행 방지 | 빌드를 시작하지 않음 |
| `<data>/index.lock` | `search.db`에 쓰는 작업 전체 | `collector.sync`, `case_builder.run` CLI: 로그를 남기고 **exit 0**(다음 주기에 따라잡음). `wiki_build.build`: 6단계의 `search.db` 갱신 때만 잡으며 **최대 30분 대기**, 넘으면 exit 1(commit은 남고 다음 빌드에서 색인·push) |

- 잠금은 CLI 진입점에서 한 번만 잡는다. `collector.sync`가 안에서 부르는 `reconcile_all()`은 다시 잡지 않는다.

---

## 3. DB 스키마, 색인, 백업 (`db/`)

### 3.1 공통 규칙

- DB 파일 위치: `<paths.data>/cases.db` (매일 백업), `<paths.data>/search.db` (재생성 가능).
- 모든 연결 PRAGMA (`db/connection.py`):
  - `PRAGMA journal_mode=WAL;`
  - `PRAGMA busy_timeout=5000;`
  - `PRAGMA foreign_keys=ON;`
- 두 DB 동시 조회가 필요할 때만 `ATTACH DATABASE ? AS cases_db` (또는 `search_db`)를 사용한다.
- 리스트형 TEXT 컬럼(`files`, `functions`, `comments`)은 항상 **JSON 배열 문자열**(`json.dumps(..., ensure_ascii=False)`)로 저장하고 빈 값은 `"[]"`.

### 3.2 DDL (`db/schema.py`)

`cases.db` (3 테이블):

```sql
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL CHECK (origin IN ('jira','pr','log')),
  title TEXT NOT NULL,
  problem TEXT, root_cause TEXT, solution TEXT,
  first_guess TEXT,
  fix_ref TEXT, module TEXT, feature TEXT,
  files TEXT, functions TEXT, log_text TEXT, test_case TEXT,
  input_hash TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS case_sources (
  ref TEXT NOT NULL,                              -- PROJ-101, pr:modem#55, p4:1234567, log:req-1
  case_id INTEGER NOT NULL REFERENCES cases(id),
  role TEXT NOT NULL CHECK (role IN ('origin','duplicate')),
  symptom TEXT, log_text TEXT,
  PRIMARY KEY (ref, role)                         -- 한 ref: 자기 사례(origin) 1행 + 원본 연결(duplicate) 1행
);
CREATE TABLE IF NOT EXISTS log_analyses (
  id INTEGER PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  issue_key TEXT, build TEXT,
  symptom TEXT, suspected_cause TEXT, files TEXT, log_text TEXT,
  correction TEXT,
  correction_type TEXT CHECK (correction_type IN ('case','general','method')),
  created_at TEXT
);
```

`search.db` (6 수집 테이블 + `case_checks` + `identifiers` + `sections` FTS5 = 9개):

```sql
CREATE TABLE IF NOT EXISTS issues (
  key TEXT PRIMARY KEY, title TEXT, description TEXT, comments TEXT,
  status TEXT, resolution TEXT, duplicate_of TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS changes (
  ref TEXT PRIMARY KEY,                           -- pr:modem#55, p4:1234567
  title TEXT, body TEXT, branch TEXT,
  state TEXT NOT NULL CHECK (state IN ('open','merged','closed')),
  updated_at TEXT,
  merge_sha TEXT,
  is_revert INTEGER NOT NULL DEFAULT 0,
  reverted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS commits (
  sha TEXT PRIMARY KEY, change_ref TEXT, message TEXT, committed_at TEXT,
  reverted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS commit_files (
  sha TEXT, path TEXT, module TEXT, PRIMARY KEY (sha, path)
);
CREATE TABLE IF NOT EXISTS issue_links (
  issue_key TEXT, change_ref TEXT, PRIMARY KEY (issue_key, change_ref)
);
CREATE TABLE IF NOT EXISTS sync_state (
  source TEXT PRIMARY KEY,                        -- jira, github:<repo>, perforce
  last_success_at TEXT, last_error TEXT
);
CREATE TABLE IF NOT EXISTS case_checks (
  ref TEXT PRIMARY KEY,                           -- "사례 아님"으로 판정한 JIRA 없는 PR
  input_hash TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS identifiers (
  value TEXT, section_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_identifier ON identifiers(value);
CREATE VIRTUAL TABLE IF NOT EXISTS sections USING fts5(
  title, body, page UNINDEXED, type UNINDEXED, module UNINDEXED,
  from_branch UNINDEXED, until_branch UNINDEXED, source UNINDEXED,
  tokenize = 'trigram'
);
```

- `case_checks`는 같은 PR에 매번 LLM을 부르지 않기 위한 기억이다.
- `identifiers.section_id`는 `sections.rowid`를 참조한다.

### 3.3 검색 색인 및 3단계 조회 (`db/search_index.py`)

**색인 대상과 제외 규칙**

| `type` | 입력 | 제외할 내용 | `page` | `source` |
|---|---|---|---|---|
| `wiki` | `wiki/concepts/*.md` 중 유효 페이지(§4.3) | YAML frontmatter, `## Sources` 이하 | 파일 slug | frontmatter `sources` 목록(`, ` 연결) 또는 상대 경로 |
| `source` | `sources/**/*.md` | 선두 `> 적용 범위: ...` 머리말, 다이어그램 내 `skinparam`/`style`/`classDef` 줄 | `sources/` 기준 상대 경로 | `raw-data/` 대응 상대 경로 |
| `issue` | `search.db:issues` | 없음 | 이슈 키(`PROJ-101`) | `jira:<KEY>` |

- **절 분할**: `#` / `##` / `###` 마크다운 헤딩 기준(코드 펜스 내부 `#` 무시). 헤딩이 없는 서두 절의 제목은 문서 제목 또는 `(overview)`.
- **메타 연결**: `wiki`는 `page-modules.yaml` → `module`(복수 시 첫 모듈 또는 `, ` 구분), `source`는 `features.yaml`의 `docs` 매핑. `from`/`until`은 §2.4의 범위 규칙을 따른다.
- **식별자 추출 정규식** (모두 `re.ASCII`로 컴파일, 저장 시 소문자 정규화·중복 제거). `re.ASCII`가 없으면 한글 조사가 붙은 식별자(`TX_CONFIG_REQ가`)를 놓친다.
  - 16진 코드: `\b0x[0-9a-fA-F]{2,}\b`
  - NV·매크로·snake·`L1_TxConfig`: `\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]{2,}\b`
  - camelCase: `\b[A-Za-z][A-Za-z0-9]*[a-z][A-Z][A-Za-z0-9]{2,}\b|\b[a-z][A-Z][A-Za-z0-9]{2,}\b`
- **재구축**: `wiki_build`는 `type IN ('wiki','source')` 전체를 **한 트랜잭션에서 교체**한다(단순함 우선, 쓰기 충돌은 `index.lock`으로 방지). `collector`는 변경된 `issue` 행의 `sections`/`identifiers`만 교체한다.

**검색 토큰**

- 한글 토큰은 원형과, 끝 조사(`에서`/`으로`/`을`/`를`/`이`/`가`/`은`/`는`/`에`/`의`/`로`/`와`/`과`/`도`, 긴 것부터 **1회**)를 뗀 형태(남은 길이 2 이상)를 함께 쓴다. 예: `소모전류를` → `소모전류를`, `소모전류`.

**3단계 검색 순서 (`search_sections`)**

1. **식별자 정확 일치**: 쿼리에서 위 정규식으로 추출한 토큰을 소문자로 변환해 `identifiers.value = ?`로 조회. (최우선 순위)
2. **FTS5 trigram**: 3글자 이상 토큰을 각각 이스케이프한 phrase로 만들어 **OR**로 묶고 `bm25(sections, 5.0, 1.0)`로 `title` 가중치를 적용한다. 2글자 토큰은 FTS에 넣지 않는다.
3. **2글자 `LIKE` 폴백**: 1·2단계 결과가 `limit`보다 적을 때만 2글자 토큰을 `title LIKE ? OR body LIKE ?`로 조회한다. `%`, `_`, `\`는 이스케이프(`ESCAPE '\'`)한다. 정렬은 일치 토큰 수, 제목 일치 순.

- 중복 `section_id`는 가장 높은 단계·점수 하나만 유지한다.
- `snippet`은 절 본문의 앞 4000자다. 넘으면 자르고 `truncated: true`, 아니면 `false`. 전체는 `get_page`로 읽는다.
- `type`과 `module` 파라미터는 SQL `WHERE`로 필터링한다. (`module`은 정확 일치 또는 `, ` 포함 매칭)
- `branch` 파라미터는 **결과를 숨기지 않고** 각 항목에 `branch_status: "적용" | "다른 branch" | "모름"`만 계산해 붙인다.

### 3.4 백업 (`db/backup.py`)

- CLI: `python -m db.backup [--config ...]`
- 대상: `cases.db`만 (`search.db` 제외).
- 절차:
  1. `target_dir`이 없으면 **만들지 말고 실패**한다(마운트 누락 시 로컬 디스크에 쌓이는 것 방지).
  2. 원본의 `cases`, `log_analyses` 건수(백업 전)를 읽고, 임시 파일 `cases-YYYYMMDD-HHMMSS.db.tmp`로 `sqlite3.Connection.backup()`을 실행한다(단순 파일 복사 금지). 이어서 원본 건수(백업 후)를 읽는다.
  3. 임시 파일에서 `PRAGMA journal_mode=DELETE` → `PRAGMA integrity_check`가 `"ok"` → 두 테이블 각각 `백업 전 원본 ≤ 사본 ≤ 백업 후 원본`을 확인한다.
  4. 통과한 뒤에만 `cases-YYYYMMDD-HHMMSS.db`로 `os.replace`한다.
  5. `cases-*.db` 중 `keep_days`일 초과 파일을 삭제한다. 방금 만든 백업은 남긴다.
- 실패 시: 임시 파일 삭제, exit 1, **오래된 백업 정리도 하지 않는다.**

---

## 4. Wiki 빌드 파이프라인 (`wiki_build/`)

CLI: `python -m wiki_build.build [--config ...] [--dry-run] [--skip-git] [--skip-compile] [--accept-drop] [--retry-truncated]`

| 단계 | 모듈 | 입력 → 출력 | 실패/무인 정책 |
|---|---|---|---|
| 0. 준비 | `build.py` | `build.lock`, Git 작업 폴더 정리·pull | 사람 경로에 미커밋 변경 또는 rebase 충돌이면 실패 |
| 1. 정리·복사 | `clean.py`, `diagrams.py` | `cases.db` → `raw-data/llm-notes/`, `raw-data/**/*.md` → `sources/**/*.md` | 원본 삭제분 `sources/`에서 동기 삭제 |
| 2. 컴파일·lint | `compiler.py` | `sources/` → `wiki/concepts/`, lint 결과 | compile 실패 시 **빌드 전체 중단** |
| 3. 품질·안전 검사 | `checks.py` | `wiki/concepts/`, `sources/` → 제외 페이지, 경고 | 유효 페이지 `> 20%` 감소 시 **4~6단계 생략·복원** |
| 4. 신규 분류 | `classify.py` | 신규 페이지 → `meta/page-modules.yaml` | 끝에 덧붙이기만 함 |
| 5. 계층 index | `index_builder.py` | `wiki/` + `meta/` → `wiki-index/`, `_report.json` | 매 실행 전체 재생성 |
| 6. 저장·색인 | `build.py` | commit → `search.db` 갱신 → push | `--skip-git` 시 commit/push 생략 |

**0단계 (준비)**

1. `build.lock`을 잡는다.
2. git을 사용할 때(`--skip-git`, `--dry-run`이 아닐 때):
   - 자동 생성 경로 상수: `sources/`, `wiki/`, `wiki-index/`, `.llmwiki/state.json`. 남은 변경은 **이 경로만** HEAD로 되돌린다(restore/clean). `raw-data/`, `meta/`는 절대 되돌리지 않는다.
   - 서버가 쓰는 `raw-data/llm-notes/`, `meta/page-modules.yaml`에 남은 변경이 있으면 **먼저 commit**한다.
   - 그 밖의 사람 경로에 미커밋 변경이 있으면 중단한다.
   - `git pull --rebase`. 충돌이면 `git rebase --abort` 후 실패한다.

아래에서 "**복원**"은 자동 생성 경로를 HEAD로 되돌리는 것이다. `--skip-git`이면 복원하지 않는다.

**보고서**

- 상세 보고서(제거 로그 포함)는 `--dry-run`을 제외한 모든 실행(중단 포함)마다 `<data>/reports/build-<시각>.json`에 저장하고 최근 30개를 남긴다.
- `wiki-index/_report.json`에는 실행 시각처럼 매번 바뀌는 값을 넣지 않는다(입력이 같으면 commit이 생기지 않는다).

### 4.1 정리·복사 (`clean.py`, `diagrams.py`)

**llm-notes 내보내기** (정리보다 먼저)

- `cases.db`의 `correction_type='general'` 행을 `raw-data/llm-notes/note-<정리한 request_id>-<sha256(request_id) 앞 8자>.md`로 쓴다.
- 그 행의 종류가 바뀌었으면 해당 파일만 삭제한다. **DB에 행이 없다는 이유로는 삭제하지 않는다.**
- MCP 서버는 파일을 쓰지 않는다.

**정리**

- **실제 복사본**만 사용한다(심볼릭 링크 금지). **파일명과 본문을 NFC로 정규화**한다.
- IP 후보, 시각 등 `\b`를 쓰는 다른 정규식도 모두 `re.ASCII`로 컴파일한다(`10.0.0.1에서`도 잡아야 한다). §7.3의 `log` 시각 제거도 같다.
- 정리 순서 (각 제거 내역은 `removal_log`에 `{source, rule, count, sample}` 기록):
  1. 코드 줄 번호 제거: `(?<![A-Za-z0-9_./:-])([A-Za-z0-9_./-]+\.(?:c|h|cpp|hpp|cc|py)):[0-9]+(?![0-9/])` → `\1`
  2. 반복 header/footer 제거: 문서가 **5개 이상**일 때만. 선두/후미 3줄 안에 같은 줄이 30% 이상이면서 **최소 3개** 문서에 나오면 제거한다(빈 줄, 헤딩, 표, 코드 펜스, 수평선 줄은 제외).
  3. IP 마스킹: IPv4 패턴 후보 중 `clean.internal_ip_ranges` CIDR에 **실제 포함되는 주소만** `<IP>`로 치환(`1.2.3.4` 같은 버전 번호 보호).
  4. `clean.drop_headings`: 해당 제목(공백 무시 일치)을 가진 섹션(같은 레벨 이상 다음 헤딩 직전까지) 제거.
  5. **다이어그램 변환 (`diagrams.py`)**: ` ```plantuml ` / ` ```mermaid ` 블록은 원본 코드를 **유지**하고 바로 아래에 `<!-- diagram-text -->` 텍스트 블록을 추가한다.
     - `participant "L1 Controller" as C` 같은 별칭을 해석해 `1. L1 Controller -> TX: TX_CONFIG_REQ` 형태로 출력.
     - `alt`/`else`/`opt`/`loop`/`end` 및 상태 전이(`A --> B : event`) 지원.
     - `skinparam`, `style`, `classDef` 줄은 텍스트 변환에서 제외.
     - 파싱 실패 블록은 원본 코드만 유지하고 `unconverted_diagrams` 목록에 기록.
  6. **대형 문서 장 분할**: 정리 후 길이가 `wiki.split_max_chars` 초과면 `##` 헤딩 기준으로 분할한다. 코드/다이어그램 펜스 내부에서는 분할하지 않는다. 파일명은 `<stem>--<sanitized-heading>.md`이고 겹치면 `-2`, `-3`을 붙인다. `##`가 없는 큰 문서는 나누지 않고 경고한다. 분할 전 원본이 변경/삭제되면 이전 분할 파일도 모두 삭제한다.
  7. **적용 범위 머리말**: `features.yaml`의 `docs`에 원본 경로가 매핑된 경우 문서 최상단에 `> 적용 범위: <from> ~ <until> / 관련 feature: <names>` 1줄 추가. 연결 feature의 범위가 서로 다르면 범위 자리는 `모름`.
- `raw-data/`에서 삭제된 문서에 대응하는 `sources/` 파일(분할본 포함)은 삭제한다.

### 4.2 컴파일 래퍼 (`compiler.py`)

- `cwd=kb_data`로 실행:
  - `llmwiki compile --lang Korean --instructions ./wiki-rules.md` (옵션을 빼거나 `wiki-rules.md`를 고치면 전체가 재생성된다)
  - `llmwiki lint`
- 하위 프로세스 환경은 **새로 구성**한다: `PATH`, `HOME`과 아래 변수만. 다른 API 키를 넘기지 않는다.
  - `LLMWIKI_PROVIDER=openai`
  - `OPENAI_BASE_URL={config.llm.base_url}`
  - `LLMWIKI_MODEL={config.llm.model}`
  - `OPENAI_API_KEY={env.LLM_API_KEY}`
  - `LLMWIKI_MAX_TOKENS={config.llm.max_output_tokens}`
  - `LLMWIKI_EMBEDDINGS=off`
  - `LLMWIKI_OPENAI_TOKEN_PARAM={config.llm.token_param}`
- **compile 실패**: 문서 하나의 5xx나 slug를 만들 수 없는 제목만으로도 llmwiki 전체가 exit 1이 되고 아무것도 반영되지 않는다. exit≠0이면 빌드 중단 → 복원 → exit 1. 다음 날 자동 재시도한다.
- stdout의 `will retry`, `Frozen`은 exit 0이어도 경고로 수집한다.
- **lint**: 오류가 있으면 exit 1이 정상이다. ANSI 색상 코드를 제거한 뒤 `error|warning <절대경로>[:줄] 메시지` 줄을 파싱한다. 파싱 결과가 0건인데 exit≠0이면 빌드 실패.
- `runner` 콜러블을 주입 가능하게 설계해 테스트에서는 mock `llmwiki`로 검증한다.

### 4.3 품질·안전 검사 (`checks.py`)

**유효 페이지** = 아래 어느 것에도 걸리지 않은 페이지. 유효 페이지만 index·분류·검색 대상이다.

- `orphaned: true` (원본이 지워진 페이지. 파일은 둔다)
- lint의 빈 페이지 **경고**
- lint의 `Broken citation` 오류, 그 밖의 lint **오류**. 단 **깨진 wikilink는 경고만** 한다(내용은 멀쩡함)
- 본문(YAML frontmatter 및 `## Sources` 섹션 제외) 줄 수 `> wiki.max_lines`
- 잘림. 아래 중 하나:
  - 코드 펜스(```` ``` ````) 미닫힘
  - 마지막 비어 있지 않은 줄이 `|`로 시작하지만 `|`로 끝나지 않음
  - 그 줄의 `(`가 `)`보다 많음
  - 그 줄이 내용 없는 목록 기호(`-`, `*`, `1.`)뿐

  `|`, `:`, `---`로 끝나는 정상 줄은 잘림이 아니다.

`## Sources` 절은 없을 수 있다. 출처는 frontmatter `sources`(`sources/` 기준 상대 경로)를 기준으로 한다.

**잘린 페이지 재생성**: llmwiki는 잘린 페이지를 exit 0으로 저장하고 다시 만들지 않는다. 사람이 토큰 한도를 올린 뒤 `--retry-truncated`로 실행하면, 잘린 페이지의 `sources`에 해당하는 항목을 `state.json`에서 지우고 compile한다. 이 방법은 구현 때 실제 llmwiki + mock LLM으로 확인한다.

**경고 (제외하지 않음)**

- 적용 범위 혼합: frontmatter `sources`에 연결된 문서들의 `features.yaml` 범위가 2종 이상
- 식별자 diff: 연결된 `sources/` 대비 누락된 식별자 및 원문에 없는 신규 식별자
- 정규화 제목 중복: 공백·대소문자·기호를 정규화한 제목이 같은 페이지 쌍

**감소율 안전장치**

- 기준: **HEAD에 commit된** `wiki-index/_report.json`의 유효 페이지 수(`--skip-git`이면 덮어쓰기 전 디스크 파일). 기준 파일이 없으면 첫 실행으로 보고 통과한다.
- 감소율이 `wiki.max_page_drop_percent`를 초과하면 4~6단계를 하지 않고 복원 후 exit 1.
- 의도한 삭제면 `--accept-drop`으로 실행한다.

### 4.4 신규 페이지 분류 (`classify.py`)

- 유효 페이지의 slug 목록과 `meta/page-modules.yaml`을 비교한다.
- 신규 페이지에 대해서만 `taxonomy.yaml`과 `features.yaml` 이름 목록, 페이지 제목/본문 앞부분을 LLM에 보내 `{modules: [...], features: [...]}` JSON을 받는다.
- 허용된 분류 목록에 없는 모듈명은 버리고, 결과 `modules`가 비면 `["_unclassified"]`.
- 새 항목을 파일 **끝에 덧붙이기만** 한다(사람 주석 보존). 기존 키는 덮어쓰지도 삭제하지도 않는다.
- LLM 실패 시 그 페이지는 기록하지 않고 다음 빌드에서 재시도한다. 빌드는 계속한다.

### 4.5 3단계 계층 index & feature 목록 (`index_builder.py`)

`wiki-index/` 전체를 매 실행 재생성한다(최대 **3단계**: `layers`를 별도 index 페이지로 두지 않는다). **유효 페이지만** 넣는다.

```text
wiki-index/
+-- _report.json                    # 제외(이유 포함)/경고/미변환 다이어그램/제거 로그/미커버 장/유효 페이지 수
+-- CP/
    +-- index.md                    # 1단계: overall, layers(인라인 섹션), cross-cutting, features 링크
    +-- overall/index.md            # 2단계
    +-- cross-cutting/<name>/index.md
    +-- layers/<layer>/index.md     # 2단계 (예: L1/index.md, RF/index.md)
    |   +-- <sublayer>/index.md     # 3단계 (예: L1/TX/index.md)
    +-- features/
        +-- index.md                # branch × feature 매트릭스(O / - / ?) + 인접 branch 간 diff
        +-- <feature-name>.md       # 메타 정보, wiki 링크, 확인 항목 링크, 미커버 원문 장 경고
```

- `meta/feature-checks/<name>.yaml`이 있으면 `features.yaml`의 `docs` 원문 장(`##` 헤딩)과 `source`의 `#장제목`을 대조해 확인 항목이 0개인 장(`uncovered_chapters`)을 `_report.json`과 feature 페이지에 기록한다.
- 한 index의 항목이 50개를 초과하면 리포트 경고에 표시한다.

### 4.6 저장 및 색인 갱신 (`build.py`)

순서: **commit → `search.db` 갱신 → push**.

- commit: `sources/`, `wiki/`, `wiki-index/`, `meta/page-modules.yaml`, `raw-data/llm-notes/`, `.llmwiki/state.json`을 **한 커밋**으로. 메시지 `chore(wiki): nightly build [kb-server:<short-sha>]`. 변경이 없으면 건너뛴다.
- `search.db`: `index.lock`을 잡고 `search_index.rebuild_wiki_and_sources()`.
- push: 거절되면 `git pull --rebase` 후 1회 재시도, 그래도 실패하면 exit 1(다음 실행에서 push).

**`--dry-run`**: 정리 결과를 임시 폴더에 만들어 변경 목록과 현재 wiki의 검사 결과만 출력한다. LLM 호출, `kb-data`·`data`의 파일 변경, DB 변경이 없다.

**`--skip-compile`**: compile만 생략한다. `search.db`를 다시 만든 뒤 wiki·source 색인을 채울 때도 쓴다.

---

## 5. 자동 수집기 (`collector/`)

CLI: `python -m collector.sync [--config ...] [--once]` (주기는 cron)

| 단계 | 모듈 | 동작 |
|---|---|---|
| 1. JIRA | `jira.py` | filter 증분 조회 + 저장 이슈 재조회 → `issues` upsert |
| 2. GitHub | `github.py` | fetch → 새 commit·파일, PR 수집 → revert 재계산 |
| 3. Perforce | `perforce.py` | `perforce.enabled=true`일 때만 |
| 4. 1-hop 링크 | `linker.py` | commit 메시지, PR 제목/본문, CL 설명에서 키 추출 → `issue_links` upsert. L1 키 중 `issues`에 없는 것은 직접 조회 |
| 5. 후처리 | `sync.py` | `reconcile_all()`(§6) + 변경 `issues`를 `search.db` 색인에 반영 |
| 6. 상태 저장 | `sync.py` | 소스별로 성공한 경우에만 `sync_state.last_success_at` 갱신, 실패 시 `last_error` |

- `sync_state.source`: `jira`, `github:<repo>`, `perforce`. `last_success_at`에는 **실행 시작 시각(UTC)**을 저장한다.
- **오류 격리**: 한 소스의 실패는 다른 소스를 막지 않는다. 연결·사례·색인은 저장된 데이터로 계속한다. 하나라도 실패하면 최종 exit 1. 사례 LLM 실패는 `sync_state` 저장을 막지 않는다.

### 5.1 JIRA

- 인증: `api_type=server`에서 `JIRA_PAT`이 있으면 `Authorization: Bearer`, 없으면 Basic. `api_type=cloud`는 Basic(`JIRA_USER`/`JIRA_PASSWORD`).
- 조회에 **상태 조건을 넣지 않는다.**
- 최초: `filter = <id> AND updated >= "<since>"`. 이후: `filter = <id> AND updated >= "-<분>m"`, `<분>` = 올림(now − `last_success_at`) + `overlap_minutes`. 절대 시각은 서비스 계정 시간대로 해석되므로 쓰지 않는다.
- 페이지 끝까지 조회한다. server는 `/rest/api/2/search`(`startAt`), cloud는 `/rest/api/2/search/jql`(`nextPageToken`).
- 저장된 이슈 중 이번 결과에 없는 키는 `key in (...) AND updated >= ...`로 100개씩 재조회한다. 400이면 키별 조회로 대체하고 404는 건너뛴다.
- `duplicate_of`: issuelinks 중 `type.name == "Duplicate"`의 `outwardIssue`.

### 5.2 GitHub

**commit**

- `<mirrors>/<repo>.git` bare 저장소. fetch refspec은 `+refs/heads/*:refs/heads/*`만 둔다. `git fetch --prune`.
- 새 commit = `git rev-list --branches --not --glob=refs/kb/collected/*`. **DB 저장이 성공한 뒤** `refs/kb/collected/*`를 현재 heads와 같게 갱신한다.
- `sync_state`에 그 repo의 성공 기록이 없으면(`search.db` 재생성 포함) 표식을 무시하고 `--since-as-filter=<since>`로 전체 수집한다. **`--since`는 쓰지 않는다**(14일 전 commit을 오늘 merge하면 누락).
- 새 commit과 변경 파일은 **전부 저장**한다(도착 순서와 무관하게 연결하기 위함). `commit_files.module`은 `module-map.yaml`로 판정한다.

**PR**

- `pulls?state=all&sort=updated&direction=desc`를 기준 시각보다 오래된 항목이 나올 때까지 읽는다.
- PR commit 목록과 `merge_commit_sha`(merged일 때만, `changes.merge_sha`)를 `commits.change_ref`에 연결한다. git log 수집과 어느 순서로 실행돼도 **서로의 값을 지우지 않는다.** `commits.message`는 git log 수집만 채운다.

**revert (매 실행 DB 전체에서 다시 계산, 증분 표시 금지)**

- commit r의 메시지에 있는 모든 `This reverts commit <sha>`(축약 sha는 앞부분 일치)가 `r → 대상` 간선이다.
- "r이 취소되지 않았으면 대상은 취소됨"을 재귀 적용해 `commits.reverted`를 정한다. revert의 revert가 있으면 원 commit은 다시 유효하다.
- PR은 다음 중 하나면 `changes.reverted=1`:
  - `merge_sha`가 취소됨
  - 본문에 `Reverts [owner/repo]#N`이 있는 **유효한 merged PR**이 가리킴
  - DB에 메시지가 있는 연결 commit이 1개 이상이고 모두 취소됨
- 제목이 `Revert`/`Reapply`로 시작하거나 본문에 `Reverts ...#N`이 있으면 `is_revert=1`이며 **수정으로 치지 않는다**(revert PR에도 원래 JIRA 키가 있다).

### 5.3 Perforce (기본 off)

- `p4 changes -s submitted -l`, `p4 describe -s <cl>`를 `p4 -ztag` / `-F` 같은 기계용 출력으로 실행한다.
- `changes(ref="p4:<cl>", state="merged")`, `commits(sha="p4:<cl>")`, `commit_files`에 저장한다.
- 실제 개발이 Perforce에서 이뤄지는 경로만 `perforce.paths`에 둔다(GitHub 중복 수집 방지).
- 시험은 mock `p4`로만 한다.

### 5.4 1-hop 수집 경계

- 시작점 A: L1 JIRA filter에 걸린 이슈 → 그 이슈의 PR/commit(L1 경로 밖 파일 포함).
- 시작점 B: `module-map.yaml`의 L1 경로를 건드린 commit/PR → 추출한 키의 이슈를 **1단계만** 직접 조회하고 중단한다. L1 경로를 건드리지 않은 commit/PR의 키로는 JIRA를 조회하지 않는다.
- 키 추출: `(?<![A-Za-z0-9_])(?:PROJ|...)-[0-9]+(?![0-9])` (`jira.project_keys`로 조립). 임의의 대문자-숫자 패턴은 `UTF-8`, `SHA-256`, `CAT-4`를 키로 잡는다.

---

## 6. 사례 빌더 및 정정 처리 (`case_builder/`)

CLI: `python -m case_builder.run [--config ...] [--cleanup-only]`

### 6.1 `reconcile_all()` (`rules.py`)

- 바뀐 이슈만이 아니라 **저장된 모든 이슈와 JIRA 없는 PR**을 매번 평가한다. 결과는 저장된 상태의 순수 함수다(도착 순서·재실행과 무관). 단, 정정이 Duplicate 이슈에 있으면 도착 순서에 따라 그 이슈의 비활성 자기 사례가 남을 수 있다(활성 사례와 연결은 같다).
- LLM은 `input_hash`(이슈 제목/본문/댓글 + PR 설명/diff 해시)가 다를 때만 부른다. **요약에 성공한 뒤에만** hash를 저장하므로, LLM 실패나 늦게 온 원본(Duplicate)은 다음 주기에 자동 재시도된다.
- 실행당 LLM 호출은 `cases.max_llm_per_run`까지. 연속 3회 실패하면 그 실행의 LLM 단계를 중단한다.
- LLM 호출 중에는 DB 쓰기 트랜잭션을 잡지 않는다.

**용어**

- JIRA 완료: `status ∈ resolved_status`이고 `resolution`이 `exclude_resolution`, `duplicate_resolution`에 없음.
- 유효한 수정 PR(CL 포함): `merged`, `reverted=0`, `is_revert=0`.

**기준 ref** — 이슈당 사례 1개. 사례의 기준 ref(`case_sources.role='origin'`)는 이슈 키, 이슈가 없는 정정은 `log:<request_id>`, JIRA 없는 PR은 change_ref.

**이슈의 사례** (위에서부터 첫 번째로 맞는 것)

| 조건 | 결과 |
|---|---|
| 1. JIRA 결론 유효: 완료 + 유효한 수정 PR 1개 이상 + 열린 PR 없음 | JIRA/PR 내용, `origin='jira'`, `active=1` |
| 2. 그 외에 `case` 정정이 있음 | 최신 `case` 정정 내용, `origin='log'`, `active=1` (`input_hash`는 비움) |
| 3. 그 외 | 사례가 있으면 `active=0` |

**`first_guess`** (`reconcile_all()`과 `save`가 같은 규칙, LLM·`input_hash`와 무관)

- 그 이슈 자신의 최신 `case` 정정의 `suspected_cause`.
- 자신의 `case` 정정이 없으면, 그 이슈를 원본으로 하는 Duplicate 이슈들의 최신 `case` 정정의 `suspected_cause`.
- "최신"은 `created_at`, 같으면 `id` 순.
- Duplicate 이슈의 정정은 원본 사례의 `first_guess` 말고 다른 칸을 바꾸지 않는다.

**Duplicate** (완료 상태 + `resolution ∈ duplicate_resolution` + `duplicate_of`)

- 사슬을 끝까지 따라가 원본을 찾는다(순환 방지). 원본 사례에 `case_sources(ref=<KEY>, role='duplicate', symptom, log_text)`를 둔다. 원본 사례가 아직 없으면 다음 주기에 다시 평가한다.
- 자기 사례가 있던 이슈가 Duplicate가 되면 `origin` 행은 자기 사례(`active=0`)에 그대로 두고, 원본 사례에 `duplicate` 행을 추가한다. 위 표보다 이 규칙이 우선한다.
- Duplicate가 풀리면(reopen 포함) **`duplicate` 행만 지우고 원본 사례는 그대로 둔다.** 자기 사례는 위 표로 다시 평가해 재사용한다(새로 만들지 않는다).

**JIRA 없는 PR**

- module-map 경로를 건드린 PR(연결 commit 또는 `merge_sha`의 `commit_files.module`이 하나라도 있음)만 LLM으로 판정한다. 그 밖의 PR은 사례로 만들지 않는다.
- 유효한 수정 PR이고 설명에 **원인이 적힌 버그 수정**으로 판정될 때만 `cases(origin='pr', active=1)`. revert되면 `active=0`.
- "사례 아님" 판정은 `search.db:case_checks`에 `input_hash`와 함께 기억한다.
- PR의 이슈 키가 나중에 생기면 PR 기준 사례는 `active=0`.

**보호 규칙**: `search.db`에 없는 이슈의 사례는 건드리지 않는다(`search.db` 재생성 직후 대량 비활성 방지).

**요약 원칙 (`summarizer.py`)**

- 원문에 없는 `problem`/`root_cause`/`solution`은 **지어내지 않고 빈 문자열(`""`)**로 둔다.
- `files`, `module`은 `commit_files`에서 결정적으로 채운다. `functions`는 `git diff -U0` hunk 헤더(`@@ ... @@ <func>`)에서 보조 추출한다.

### 6.2 로그 분석 저장/정정 (`store.py`)

`save_log_analysis(request_id, data)` — **`cases.db`만 쓴다.** LLM 호출, 파일 쓰기, `search.db` 접근이 없다.

1. `log_analyses`에 `request_id` 기준 upsert. **보내지 않은(또는 `null`) 항목은 기존 값을 유지**하고 보낸 값만 덮어쓴다.
2. 병합 결과의 `correction_type == 'case'`이고 `correction`이 있으면:
   - `issue_key`에 `role='duplicate'` 행이 있으면, 연결된 원본 사례의 `first_guess`만 §6.1 규칙으로 다시 계산하고 끝낸다(자기 사례는 활성화하지 않는다).
   - 기준 ref(`issue_key` 또는 `log:<request_id>`)의 `role='origin'` 사례를 찾고, 없으면 만든다.
   - 활성 `origin='jira'` 사례가 있으면 `first_guess`만 갱신한다.
   - 아니면 `origin='log'`, `root_cause`는 최신 `case` 정정의 `correction`, `first_guess`는 §6.1 규칙, `active=1`.
3. 종류가 `case`에서 다른 것으로 바뀌거나 `issue_key`가 바뀌면, **옛 기준 ref**를 남은 `case` 정정으로 다시 판단한다. 남은 것이 없으면 `origin='log'` 사례를 `active=0`. 옛 사례(옛 이슈가 Duplicate면 원본 사례)의 `first_guess`도 §6.1 규칙으로 다시 계산한다.
4. `general`: 다음 wiki 빌드가 `llm-notes`로 내보낸다(§4.1).
5. `method`: `log_analyses`에만 남긴다(skill 개선 참고 목록).

### 6.3 경과 기록 정리

- `--cleanup-only` 실행 시: `correction IS NULL AND issue_key IS NULL`이고 `created_at < now - delete_uncorrected_after_days`인 `log_analyses` 행을 삭제한다. 이슈와 연결되었거나 정정이 있는 기록, `cases`는 자동 삭제하지 않는다.

---

## 7. MCP 서버 (`mcp_server/`)

실행: `python -m mcp_server.server [--config ...]`

- 구현: `MCPServer` + `streamable_http_app(stateless_http=True, transport_security=TransportSecuritySettings(...))`.
- **MCP 서버는 LLM을 절대 호출하지 않고 파일을 쓰지 않는다.**

### 7.1 미들웨어 및 안전장치

- **Host/Origin 검사**(SDK 기능): `transport_security`는 항상 명시해 넘긴다.
  - `allowed_hosts`/`allowed_origins`가 비어 있으면 SDK 기본과 같은 localhost 목록만 허용.
  - 지정하면 그 목록을 쓰고, Host에는 localhost(`127.0.0.1:*`, `localhost:*`, `[::1]:*`)를 더한다.
  - `Origin`이 없는 요청은 통과한다. 불일치는 Host 421, Origin 403.
  - 역방향 프록시 뒤에서는 `allowed_hosts`에 공개 호스트명이 없으면 421이 된다.
- **인증**: `auth_enabled=true`이면 `Authorization: Bearer <token>`을 `MCP_AUTH_TOKENS`와 상수 시간 비교(`hmac.compare_digest`)하는 ASGI 미들웨어. 실패 시 401(`content-length` 포함).
- **시작 거부**: `host`가 `127.0.0.1`/`::1`/`localhost`가 아닌데 `auth_enabled=false`, 또는 `auth_enabled=true`인데 토큰이 없음.
- **실행 방식**: 도구는 **동기 함수**로 작성한다(2.x는 스레드에서 실행). SQLite 연결은 호출마다 열고 닫는다. 모든 도구 실행을 전역 제한(`max_concurrency`, 기본 8, `threading.BoundedSemaphore`)으로 감싼다.
- **응답 시간 로깅**: 도구명, 소요 시간(ms), 결과 건수, 오류 여부를 구조화 로그로 기록한다(시크릿 마스킹 적용).
- **경로 순회 차단**: `browse_index(path)`와 `get_page(id)`는 허용 폴더 밖(`..`, 절대 경로, 심볼릭 링크 탈출)을 거부한다.

### 7.2 도구 7개 시그니처 및 반환 계약 (`mcp_server/tools.py`)

| 도구 | 시그니처 | 반환 JSON 핵심 필드 |
|---|---|---|
| `search` | `search(query: str, type: str \| None = None, module: str \| None = None, branch: str \| None = None, limit: int = 5)` | `{query, total, results: [{page, section, type, module, branch_status, source, snippet, truncated, match_kind, score}]}` (`type`은 `wiki`/`source`/`issue`) |
| `get_page` | `get_page(id: str, section: str \| None = None)` | `{id, type, title, module, source, sections: [{heading, content}], found, excluded?, excluded_reason?}` |
| `browse_index` | `browse_index(path: str = "CP")` | `{path, content, children: [str], found}` (`wiki-index/<path>/index.md` 또는 파일 반환) |
| `get_feature` | `get_feature(name: str, branch: str \| None = None)` | `{name, branch_status, from, until, replaces, modules, jira, functions, nv, docs: [{path, chapters: [str]}], checks: [...], uncovered_chapters: [str], found}` (**`checks` 개수 제한 없음**) |
| `get_module` | `get_module(name: str \| None = None, path: str \| None = None, branch: str \| None = None)` | `{module, paths: [{path, from, until, branch_status}], aliases, features: [str], wiki_pages: [str], found}` (`name` 또는 `path` 중 하나 필수) |
| `find_cases` | `find_cases(text: str \| None = None, path: str \| None = None, log: str \| None = None, function: str \| None = None, limit: int = 5)` | `{results: [{id, origin, title, problem, root_cause, solution, first_guess, fix_ref, module, feature, files, functions, log_text, test_case, duplicate_symptoms: [{ref, symptom, log_text}], matched_on: [str], score}]}` |
| `save` | `save(kind: str, id: str, data: dict)` | `{ok, kind, id, action}` (`action`: `created` \| `updated`) |

- `limit`은 1 ~ `mcp.max_results`로 제한한다.
- `get_page`의 `id`: `.md`로 끝나면 `sources/` 상대 경로, `<프로젝트키>-숫자`면 이슈(`search`가 issue를 돌려주므로), 그 외는 wiki slug. `section` 지정 시 해당 절만. 제외된 wiki 페이지는 `excluded: true`와 이유(`_report.json`)를 함께 반환한다.
- `uncovered_chapters`는 `_report.json`에서 읽는다.
- `save`: `kind`는 `log_analysis`만. `id`(`request_id`)는 1~200자, 빈 값 거부. 병합 규칙은 §6.2.

### 7.3 `find_cases` 매칭·정렬

`active=1` 사례를 읽어 Python에서 계산한다. 조건이 하나도 없으면 오류. 전달된 조건 중 **하나라도 일치하면 후보(OR)**다.

| 조건 | 일치와 점수 |
|---|---|
| `text`, `log` | 식별자(§3.3)와 검색 토큰(2글자 이상, 조사 뗀 형태 포함)을 뽑는다. 식별자 1개 이상 일치하거나 토큰의 30% 이상이 사례 본문(중복 증상·로그 포함)에 있으면 일치. 점수는 일치 비율(식별자 일치면 최소 0.5). `log`는 숫자만으로 된 토큰과 시각을 버린다 |
| `path` | 파일 이름 일치 1.0, 모듈만 일치(`module-map.yaml`) 0.3 |
| `function` | `functions` 정확 일치 1.0, 본문에 있으면 0.5 |

정렬: 일치한 조건 수(`len(matched_on)`) → 점수 합 → `updated_at` (모두 내림차순).

---

## 8. 구현 단계 6개

순서대로 구현한다. 각 단계의 시험이 통과한 뒤 다음으로 넘어간다.

| 단계 | 포함 파일 | 핵심 내용 | 검증 명령 / 통과 기준 |
|---|---|---|---|
| **1**<br>골격·설정·DB·초기화 | `config.yaml`, `.env.example`, `AGENTS.md`, `package.json`, `requirements*.txt`, `common/*`, `db/{schema,connection,backup}.py`, `scripts/init_kb_data.py`, `tests/fixtures/kb_data/*`, `tests/test_common_config.py`, `tests/test_db_and_backup.py` | 설정 검증, 마스킹, 잠금, meta 판정, DDL, 백업, 초기화 | `pytest tests/test_common_config.py tests/test_db_and_backup.py` — 알 수 없는 키·CIDR 오류·빈 `project_keys` 거부, `unknown ≠ 전체 적용`, **쓰기 중 백업** 성공, `target_dir` 없으면 실패, 기존 파일 미덮어쓰기 |
| **2**<br>정리·다이어그램·wiki 빌드 | `wiki_build/*`, `tests/test_wiki_build.py` | 0~5단계, llm-notes 내보내기, lint 파싱, 검사, 분류, index | `pytest tests/test_wiki_build.py` — `1.2.3.4`·URL 포트 보존, 조사 붙은 줄 번호 제거, 사내 IP 치환(`10.0.0.1에서` 포함), 별칭 시퀀스 출력, mock `llmwiki`로 삭제·고아·400줄 제외, compile 실패 시 복원, **감소율 중단 후 다음 실행도 중단**, **표로 끝나는 페이지**는 유효, 기존 분류 유지 |
| **3**<br>색인·검색 | `db/search_index.py`, `wiki_build/build.py`(색인·잠금 연동), `tests/test_search_index.py` | 절 분할, 식별자, 3단계 검색, 재구축 | `pytest tests/test_search_index.py` — NV/에러코드/함수명/camelCase 1순위, **조사 붙은 식별자**, `소모전류를` → `소모전류` 일치, 2글자 `전류` LIKE, 제외 페이지 미노출, 다른 branch 주석 |
| **4**<br>수집기·링커·접속 시험 | `collector/*`, `scripts/check_connections.py`, `tests/test_collector.py` | JIRA, GitHub(로컬 bare mirror + mock PR API), Perforce(mock), 1-hop, `sync_state` | `pytest tests/test_collector.py` — **오래된 commit의 늦은 merge** 수집, **revert의 revert**, **revert PR의 JIRA 키**가 수정으로 안 잡힘, `UTF-8` 미추출, 1-hop 경계, 부분 실패 시 `last_success_at` 미갱신, 토큰 마스킹 |
| **5**<br>사례·정정·정리 | `case_builder/*`, `collector/sync.py`(호출 연동), `tests/test_case_builder.py` | `reconcile_all()`, 요약, 함수 추출, 정정 3종, 365일 정리 | `pytest tests/test_case_builder.py` — **JIRA/PR/정정/Duplicate 도착 순서 24가지 × 2회 멱등성**, reopen/revert 시 비활성, **Duplicate reopen** 시 원본 유지·자기 사례 재사용, `first_guess` 우선순위(`reconcile`·`save` 동일), `issue_key` 변경, **LLM 실패 후 재시도**, **save 부분 갱신**, 365일 정리 |
| **6**<br>MCP 서버 & E2E | `mcp_server/*`, `tests/test_mcp_server.py` | 도구 7개, Host/Origin/인증, 동시성, 로깅 | `pytest tests/test_mcp_server.py` + `pytest` 전체 — 7개 도구 계약, `get_feature` 전체 항목+미커버 장, `find_cases` 점수·정렬, 이슈 `get_page`, 경로 탈출 차단, **프록시 Host** 허용/421, 시작 거부 조건 |

---

## 9. 운영 스케줄 및 사전 확인 체크리스트

### 9.1 서버 실행 스케줄 (cron 예시)

```cron
*/30 * * * *  cd /srv/kb/kb-server && .venv/bin/python -m collector.sync --once
0 1 * * *     cd /srv/kb/kb-server && .venv/bin/python -m wiki_build.build
50 2 * * *    cd /srv/kb/kb-server && .venv/bin/python -m case_builder.run --cleanup-only
0 3 * * *     cd /srv/kb/kb-server && .venv/bin/python -m db.backup
```

- 정리와 백업은 다른 줄이다. 정리가 실패해도 백업은 실행된다.
- `mcp_server.server`는 systemd 또는 프로세스 매니저로 상시 실행한다.
- 팀 공개 시 리버스 프록시(HTTPS) + `mcp.auth_enabled: true` + `mcp.allowed_hosts` / `mcp.allowed_origins`를 설정한다.

### 9.2 시작 전 확인 (plan §12 연계)

- **런타임**: `llm-wiki-compiler` 실제 실행에는 **Node.js 24 이상**이 필요하다(테스트는 mock runner로 Node 버전과 무관). `--since-as-filter`는 Git 2.37 이상이 필요하다.
- **접속 검증**: `python -m scripts.check_connections --config config.yaml`로 JIRA, Git, (옵션)Perforce, LLM 연결, **`tool_choice: "required"`** 지원 여부, 최대 출력 토큰을 확인한다.
- **Perforce**: `enabled: true` 전환 전 최근 changelist 1,000건으로 한글 인코딩, 경로, JIRA 키 포함 비율을 확인한다.
- **Confluence 삭제 감지**: 내보내기가 삭제된 페이지를 `raw-data/`에서도 제거하는지 확인한다.
- **Confluence 내보내기 위치**: 내보내기는 `kb-data`의 **별도 clone**에서 commit·push까지 한다(서버 작업 폴더에 미커밋 `raw-data/`가 있으면 빌드가 중단된다).
- **초기 적재**: cron을 끄고 `collector`를 수동으로 반복 실행한다.
- **복구 훈련**: 팀 공개 전 백업 파일(`cases-*.db`)로 실제 복구해 사례 수를 대조한다.

---

## 10. 운영 투입 조건

코드는 mock으로 모두 구현할 수 있다. 다만 [plan §11](sw-지식베이스-mcp-plan.md)의 0·1단계(실제 사내 LLM으로 L1/TX 문서 10~20개, 원본 삭제·수정 반영, 범위 혼합)를 **통과하기 전에는 전체 문서를 넣거나 cron을 켜지 않는다.** 실패하면 바꿀 곳은 `wiki_build/compiler.py`와 `checks.py`다.

---

## 부록 A. v01 대비 변경 요약

"실측"은 llm-wiki-compiler 1.7.0, `mcp` SDK, SQLite, Git을 로컬에서 돌린 결과(LLM은 mock)다.

| 문제 | 근거 | v02 결정 |
|---|---|---|
| 동시에 도는 프로세스가 `search.db`를 함께 씀 | 실측: 5만 절 재구축 103초, busy_timeout 5초면 `database is locked` | `build.lock`, `index.lock` (§2.6) |
| 아무 데서도 읽지 않는 설정 | 문서 검토 | `polling.interval_minutes`, `wiki.build_at`, `backup.at` 삭제. 주기는 cron |
| JIRA 키 정규식 오탐 | 실측: `UTF-8`, `SHA-256`, `CAT-4`를 키로 잡음 | `jira.project_keys` + 고정 패턴 |
| 프록시 요청 거부, 옵션 부족 | 실측: 기본값은 `Host: kb.example.com`을 421 | `mcp.allowed_hosts` 추가, `transport_security` 명시 |
| 설정·시크릿 범위 | 실측·문서 검토 | `token_param` 두 값만, `max_llm_per_run`, GHES API 주소, `.env` 위치·최소 읽기, init 미덮어쓰기 |
| SDK 버전 | 실측: 2.x에 `FastMCP` 없음. 동기 도구 4건이 1.x는 4.03초, 2.4.1은 1.02초 | `mcp==2.4.1`, `MCPServer`, 동기 도구 |
| llmwiki 부산물이 Git에 섞임 | 실측: `log.md`, `last-lint.json` 생성 | kb-data `.gitignore` |
| 섞인 적용 범위 | 문서 검토 | 모든 feature 범위가 같을 때만 기록 |
| revert·판정 상태를 담을 곳 없음 | 문서 검토 | `changes.merge_sha/is_revert/reverted`, `case_checks` (plan §7에 추가. v01의 `sections.source`도 유지) |
| 식별자 누락 | 실측: 조사 붙은 식별자 4개, camelCase 누락 | `re.ASCII`(`\b`를 쓰는 다른 정규식 포함), 패턴 3개 |
| 검색 누락 | 실측: `소모전류를`이 `소모전류` 문서를 못 찾음, 2글자는 FTS에서 동작 안 함 | OR 결합, 조사 제거, 조건부 LIKE |
| 백업 오판 | 실측: 쓰기 중 단순 건수 비교 20/20 불일치 | 범위 비교, 검증 후 교체, `target_dir` 자동 생성 금지 (plan §7의 "원본과 비교"를 대체) |
| llm-notes 유실·pull 충돌 | 문서 검토: commit 목록 누락, MCP가 Git 작업 폴더 수정 | 빌드가 DB에서 내보냄. 종류가 바뀌면 그 파일 삭제 (plan §2 "새 파일만 추가", §6.4 대체) |
| 정리 규칙 오작동 | 실측: URL 포트 삭제, 조사 붙은 줄 번호 잔존, NFD 파일 중복 | 새 줄 번호 정규식, NFC, header/footer 최소 조건, 분할 이름 충돌 처리 |
| 문서 하나 실패가 빌드 전체 실패 | 실측: LLM 500이나 빈·긴 slug(한글 80자 실패)로 llmwiki 전체 exit 1, 반영 0건 | 중단·복원·다음 날 재시도 (plan §3 "나머지는 반영"은 검사 제외 페이지에만 적용) |
| lint 해석 | 실측: 빈 페이지는 warning, JSON 출력 없음, 색상 코드 포함 | 텍스트 파싱, 제외 조건 재정의 |
| 고아 페이지 잔존 | 실측: `orphaned: true`로 남고 lint 오류 | 파일은 두고 모든 대상에서 제외 |
| 잘림 오판·미탐 | 실측: 표·수평선·콜론 끝을 잘림으로, 잘린 표는 놓침. llmwiki는 잘린 페이지를 저장하고 재시도 없음 | 새 판정 규칙, `--retry-truncated` |
| 감소율 안전장치 우회 | 문서 검토: 중단한 날의 보고서를 먼저 덮어써 다음 날 통과 | HEAD 기준, 복원, `--accept-drop`, 상세 보고서 분리 |
| Git 작업 폴더 상태·push 순서 | 문서 검토 | 0단계 추가, commit → `search.db` → push (plan §3의 6번 순서 대체) |
| 분류 파일의 사람 주석·키 삭제 | 문서 검토 | 끝에 덧붙이기만 |
| JIRA 시간대·페이지·API | 문서 검토 | 상대 시간 조회, 끝까지 조회, cloud 전용 endpoint |
| 늦은 merge 누락 | 실측: 14일 전 commit은 `--since`에서 누락 | 표식 ref 차집합, `--since-as-filter` |
| revert 계산 오류 | 실측: revert의 revert 후에도 `reverted=1`. merge revert는 merge commit만 표시 | 전체 재계산, PR 단위 판정, `is_revert` 제외 |
| 소스 일부 실패 | 문서 검토 | 소스별 `sync_state`, 하나라도 실패하면 exit 1 (plan §6.2의 "모두 성공 시 저장" 대체) |
| LLM 실패·늦은 원본이 재시도되지 않음 | 문서 검토 | `reconcile_all()`, 성공 후 hash 저장 |
| Duplicate reopen이 원본 사례를 비활성화 | 문서 검토 | `duplicate` 행만 삭제 |
| ref 하나가 한 사례에만 속해 Duplicate 전환 시 자기 사례를 잃음 | 문서 검토 | `case_sources` 기본 키 `(ref, role)`, 자기 사례 재사용 (plan §7의 `ref TEXT PRIMARY KEY` 대체) |
| Duplicate 이슈의 정정이 검색에 안 보임, `first_guess` 선택 기준 없음 | 문서 검토 | 자신의 최신 `case` 정정 우선, 없으면 Duplicate 이슈들의 것 |
| reopen/revert된 이슈에 정정이 있는 경우 | 문서 검토 | `case` 정정 사례는 활성 (plan §6.1 "reopen이면 검색에서 뺌"보다 우선) |
| `save` 덮어쓰기가 증상·로그를 지움 | 문서 검토 | 보낸 값만 갱신, `cases.db`만 씀, `note_path` 삭제 (plan §8 "같은 `id`는 덮어씀" 대체) |
| 이슈 검색 결과를 못 읽음, 점수 정의 없음 | 문서 검토 | `get_page` 이슈 지원, `find_cases` 점수, `limit` 제한 |
| 무인증 외부 노출 | 문서 검토 | 시작 거부 조건, 401 `content-length`, `MCP_AUTH_TOKENS` (v01부터 plan §9에 추가) |
| cron이 HOME에서 실행돼 실패, 정리 실패 시 백업 생략 | 실측 | `cd` 추가, 줄 분리 |
| 커밋 단위 계획 | 문서 검토 | 구현 단계 6개 + 회귀 시험 |
| 실환경 미검증 상태의 운영 | 문서 검토 | 운영 투입 조건 (§10) |
| 범위 없는 module-map 경로 규칙이 branch 지정 시 모두 빠짐 | 구현 검토 | 범위 없는 규칙은 모든 branch에 적용, "다른 branch"일 때만 제외 (§2.4) |
| 도착 순서 무관 요구와 `save`의 자기 사례 생성이 충돌 | 구현 검토 | 활성 사례와 연결만 순서와 무관. Duplicate 이슈의 비활성 자기 사례는 남을 수 있음 (§6.1) |
| L1과 무관한 PR도 사례가 됨 | 구현 검토 | JIRA 없는 PR은 module-map 경로를 건드린 것만 판정 (§6.1) |
| 검색 결과가 절 전체를 담아 커짐 | 구현 검토 | `snippet` 최대 4000자 + `truncated` (§3.3, §7.2) |

## 부록 B. 아직 확인 못 한 것과 알려진 한계

**한계**

- PR 없이 직접 push한 commit은 사례가 되지 않는다.
- 같은 sha가 여러 branch에 있을 때, 한 branch의 revert도 전체 취소로 본다.
- Perforce revert는 탐지하지 않는다.
- 버려진 open PR이 있으면 사례가 생기지 않는다(PR을 닫아야 한다).
- 정정 지식은 승인 없이 wiki에 들어가므로 팀 공개 시 인증이 필요하다.
- 개념 제목이 비거나 너무 긴 경우 원본이나 지침을 고치기 전까지 빌드가 매일 실패한다. 대소문자·기호만 다른 제목은 한 페이지로 합쳐진다.
- 붙여 쓴 `송신전력`은 본문의 `송신 전력`을 찾지 못한다(skill이 다른 표현으로 다시 검색).

**미검증**

- 실제 LLM(본문 품질, 인용·`## Sources` 준수, `tool_choice: required`), 실제 JIRA·GHES·p4.
- `--retry-truncated`의 `state.json` 항목 삭제로 재생성되는지.
- `mcp` 2.4.1과 실제 사용할 MCP 클라이언트의 호환.
