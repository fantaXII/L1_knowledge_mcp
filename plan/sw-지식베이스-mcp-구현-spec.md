# S/W 지식 베이스 & MCP v1 구현 스펙

> **v02로 대체됨:** [sw-지식베이스-mcp-구현-spec-v02.md](sw-지식베이스-mcp-구현-spec-v02.md)

- 작성일: 2026-12-25
- 기준 문서: [sw-지식베이스-mcp-plan.md](sw-지식베이스-mcp-plan.md)(우선 기준), [sw-지식베이스-mcp-구조-검토.md](sw-지식베이스-mcp-구조-검토.md)(설계 근거·주의사항)
- 적용 범위: modem S/W **L1** 1차 버전 (`kb-server` 구현 + `kb-data` 초기화 스크립트 및 테스트 픽스처)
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
+-- requirements.txt              # 런타임 Python 패키지 버전 고정 (mcp, PyYAML, requests 등)
+-- requirements-dev.txt          # 개발/테스트 패키지 (pytest, httpx 등)
+-- common/
|   +-- __init__.py
|   +-- config.py                 # config.yaml 엄격 검증 로더
|   +-- env.py                    # .env 시크릿 로더 + 로그/오류 마스킹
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
|   +-- clean.py                  # 원본 정리, 반복 header/footer 제거, 장 분할, 머리말 부착
|   +-- diagrams.py               # PlantUML / mermaid -> 풀어 쓴 텍스트 변환
|   +-- compiler.py               # llmwiki compile / lint subprocess wrapper
|   +-- checks.py                 # lint + 400줄/잘림/식별자/혼합/중복 검사 + 감소율 안전장치
|   +-- classify.py               # 신규 페이지 모듈/feature LLM 분류
|   +-- index_builder.py          # 3단계 계층 index + feature 매트릭스/diff + 미커버 장 탐지
|   +-- build.py                  # 6단계 파이프라인 CLI (commit/push + search.db 갱신)
+-- collector/
|   +-- __init__.py
|   +-- jira.py                   # JIRA filter/키 재조회 (PAT/Basic, 상태 조건 없음)
|   +-- github.py                 # bare mirror fetch, 커밋/파일 수집, revert 탐지, PR API
|   +-- perforce.py               # p4 changes / p4 describe -s (enabled 시)
|   +-- linker.py                 # 1-hop JIRA 키 추출 및 issue_links upsert
|   +-- sync.py                   # 6단계 수집 CLI + sync_state 갱신
+-- case_builder/
|   +-- __init__.py
|   +-- rules.py                  # 입력별 결정 규칙(순서 독립·멱등 상태 평가)
|   +-- summarizer.py             # LLM 요약 + git diff -U0 보조 함수명 추출
|   +-- store.py                  # cases/case_sources/log_analyses upsert + llm-notes 생성
|   +-- run.py                    # 사례 빌더 및 365일 경과 기록 정리 CLI
+-- mcp_server/
|   +-- __init__.py
|   +-- tools.py                  # MCP 도구 7개 순수 로직 (LLM 미사용)
|   +-- server.py                 # FastMCP Streamable HTTP + 동시성/Origin/인증 미들웨어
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

| 경로 | 관리 주체 | 비고 |
|---|---|---|
| `raw-data/{confluence-data,hld-srs-data,manual-data}/` | 사람 / 내보내기 도구 | 서버는 기존 문서 수정 금지 |
| `raw-data/llm-notes/` | 서버(새 파일/동일 `request_id` 덮어쓰기) | `general` 정정 지식 저장 |
| `meta/{taxonomy,module-map,features,page-modules}.yaml`, `meta/feature-checks/` | 사람 (`page-modules.yaml` 신규만 LLM) | Git 관리 |
| `wiki-rules.md` | 사람 | 본문 최대 400줄, 한국어 용어, 범위 혼합 금지 지침 |
| `.gitattributes` | 고정 | `* -text` (줄바꿈 변환으로 인한 해시 변경 방지) |
| `.gitignore` | 고정 | `.llmwiki/lock` 제외 |
| `.llmwiki/config.json` | 사람 | `{"version": 1, "sources": {"recursive": true, "exclude": []}}` |
| `.llmwiki/state.json` | 서버(자동) | `wiki/`와 **항상 같은 commit**에 포함 |
| `sources/`, `wiki/concepts/`, `wiki-index/` | 서버(자동) | 수동 수정 금지 |
| `AGENTS.md` | 고정 | 자동 생성 폴더 편집 금지 및 `llmwiki` 직접 실행 금지 명시 |

- `llm-wiki-compiler`는 포크/수정하지 않고 `package.json`에 버전을 고정해 CLI로만 호출한다.
- Python `mcp` SDK는 `2.x` 호환성 깨짐을 피하기 위해 `requirements.txt`에 정확한 `==` 버전을 고정한다.

---

## 2. 설정, 시크릿, 메타데이터 규칙 (`common/`)

### 2.1 `config.yaml` 전체 스키마

```yaml
paths:
  kb_data: ../kb-data
  data: ../data
  mirrors: ../mirrors

polling:
  interval_minutes: 30
  overlap_minutes: 10

jira:
  base_url: https://jira.example.com
  api_type: server                # server | cloud
  filter_id: 12345
  since: "2025-01-01"
  project_key_regex: "[A-Z][A-Z0-9]+-[0-9]+"
  resolved_status: [Resolved, Closed]
  exclude_resolution: ["Cannot Reproduce", "Not a Bug"]
  duplicate_resolution: [Duplicate]

git:
  repos:
    modem: https://github.example.com/team/modem.git
  github_api_base: https://api.github.com   # GHES는 https://github.example.com/api/v3

perforce:
  enabled: false
  port: ssl:p4.example.com:1666
  paths: ["//depot/modem/X/l1/..."]

llm:
  base_url: https://llm.example.com/v1
  model: your-model
  max_output_tokens: 16384
  timeout_seconds: 120
  token_param: max_tokens         # 거부 시 max_completion_tokens 등

wiki:
  build_at: "01:00"
  max_lines: 400
  max_page_drop_percent: 20
  split_max_chars: 30000          # 대형 문서 장 분할 임계값

clean:
  internal_ip_ranges: ["10.0.0.0/8"]
  drop_headings: [목차, 결재]

cases:
  delete_uncorrected_after_days: 365

mcp:
  host: 127.0.0.1
  port: 8000
  max_concurrency: 8
  max_results: 10
  allowed_origins: []             # 비어 있으면 localhost 기본만 허용 또는 검사 생략(운영 시 필수 지정)
  auth_enabled: false             # 팀 공개 시 true

backup:
  at: "03:00"
  target_dir: /mnt/kb-backup
  keep_days: 30
```

### 2.2 엄격 검증 규칙 (`common/config.py`)

- 경로 해석 우선순위: CLI `--config` → 환경 변수 `KB_CONFIG` → `./config.yaml`.
- `paths.*`가 상대 경로면 `config.yaml` 위치 기준으로 절대 경로로 변환한다.
- **알 수 없는 키 거부**: 최상위 및 각 섹션에 정의되지 않은 키가 있으면 `ConfigError`를 발생시키고 즉시 종료한다(오타로 인한 기본값 동작 방지).
- 필수 항목·타입·범위 검증:
  - `polling.interval_minutes >= 5` (정수)
  - `0 <= polling.overlap_minutes < polling.interval_minutes`
  - `jira.api_type in {"server", "cloud"}`, `jira.since`는 `YYYY-MM-DD`, `jira.project_key_regex` 컴파일 가능
  - `llm.max_output_tokens >= 1024`, `llm.timeout_seconds > 0`
  - `wiki.max_lines >= 1`, `0 <= wiki.max_page_drop_percent <= 100`, `wiki.split_max_chars >= 1000`
  - `clean.internal_ip_ranges`: 각 항목 `ipaddress.ip_network(strict=False)` 파싱 검증
  - `cases.delete_uncorrected_after_days >= 1`
  - `mcp.max_concurrency >= 1`, `mcp.max_results >= 1`, `1 <= mcp.port <= 65535`
  - `backup.keep_days >= 1`
  - `perforce.enabled == true`면 `perforce.port` 및 `perforce.paths` 비어 있으면 실패

### 2.3 시크릿 규칙 (`common/env.py`)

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
  - `branch` 지정 시 각 경로 규칙의 `from`/`until`이 `"적용"`인 항목만 후보로 사용한다(`branch=None`이면 범위 무관 매칭).
  - 복수 모듈 매칭 시 가장 긴 구체 패턴(와일드카드 제외 문자 수 기준)을 반환한다.

### 2.5 OpenAI 호환 LLM 클라이언트 (`common/llm.py`)

- `POST {llm.base_url}/chat/completions`, `Authorization: Bearer {LLM_API_KEY}`.
- `token_param` 키로 `max_output_tokens` 전달, `timeout_seconds` 적용.
- 응답 JSON 파싱 실패 또는 일시적 5xx/429 시 최대 2회 재시도(지수 백오프 1s, 3s).
- `check_connections.py` 전용으로 `tool_choice="required"` 지원 여부 프로브 메서드를 포함한다.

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
  ref TEXT PRIMARY KEY,                           -- PROJ-101, pr:modem#55, p4:1234567, log:req-1
  case_id INTEGER NOT NULL REFERENCES cases(id),
  role TEXT NOT NULL CHECK (role IN ('origin','duplicate')),
  symptom TEXT, log_text TEXT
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

`search.db` (6 수집 테이블 + `identifiers` + `sections` FTS5 = 8개):

```sql
CREATE TABLE IF NOT EXISTS issues (
  key TEXT PRIMARY KEY, title TEXT, description TEXT, comments TEXT,
  status TEXT, resolution TEXT, duplicate_of TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS changes (
  ref TEXT PRIMARY KEY,                           -- pr:modem#55, p4:1234567
  title TEXT, body TEXT, branch TEXT,
  state TEXT NOT NULL CHECK (state IN ('open','merged','closed')),
  updated_at TEXT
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
  source TEXT PRIMARY KEY, last_success_at TEXT, last_error TEXT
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

- Plan §7 스키마 대비 유일한 추가는 `sections`의 `source UNINDEXED` 컬럼 1개(검색 결과의 `source` 경로 반환용)다.
- `identifiers.section_id`는 `sections.rowid`를 참조한다.

### 3.3 검색 색인 및 3단계 조회 (`db/search_index.py`)

**색인 대상과 제외 규칙**

| `type` | 입력 | 제외할 내용 | `page` | `source` |
|---|---|---|---|---|
| `wiki` | `wiki/concepts/*.md` (`excluded_pages` 제외) | YAML frontmatter, `## Sources` 이하 | 파일 slug | frontmatter `sources` 목록(`, ` 연결) 또는 상대 경로 |
| `source` | `sources/**/*.md` | 선두 `> 적용 범위: ...` 머리말, 다이어그램 내 `skinparam`/`style`/`classDef` 줄 | `sources/` 기준 상대 경로 | `raw-data/` 대응 상대 경로 |
| `issue` | `search.db:issues` | 없음 | 이슈 키(`PROJ-101`) | `jira:<KEY>` |

- **절 분할**: `#` / `##` / `###` 마크다운 헤딩 기준(코드 펜스 내부 `#` 무시). 헤딩이 없는 서두 절의 제목은 문서 제목 또는 `(overview)`.
- **메타 연결**: `wiki`는 `page-modules.yaml` → `module`(복수 시 첫 모듈 또는 `, ` 구분)과 연결 feature의 `from`/`until` 범위(`features.yaml`)를 기록. `source`는 `features.yaml`의 `docs` 매핑에서 `from`/`until`을 기록.
- **식별자 추출 정규식** (저장 시 소문자 정규화, 중복 제거):
  - NV: `\bNV_[A-Z0-9_]{2,}\b`
  - 16진 코드: `\b0x[0-9a-fA-F]{2,}\b`
  - 대문자 메시지/매크로: `\b[A-Z][A-Z0-9]*_[A-Z0-9_]{2,}\b`
  - 스네이크케이스 함수명: `\b[a-z][a-z0-9]*_[a-z0-9_]{2,}\b`
- **재구축**: `wiki_build` 완료 시 `type IN ('wiki','source')`만 단일 트랜잭션에서 삭제·재삽입한다. `collector` 완료 시 변경된 `issue` 행의 기존 `sections`/`identifiers`만 교체한다.

**3단계 검색 순서 (`search_sections`)**

1. **식별자 정확 일치**: 쿼리에서 위 정규식으로 추출한 토큰을 소문자로 변환해 `identifiers.value = ?`로 조회. (최우선 순위)
2. **FTS5 trigram (3글자 이상)**: 남은 토큰 중 길이 3 이상인 토큰을 FTS5 phrase 매칭(`"token"` 이스케이프)으로 검색하고 `bm25(sections, 5.0, 1.0)`로 `title` 가중치를 적용한다.
3. **2글자 `LIKE` 폴백**: 길이 2인 토큰(주로 2글자 한글 단어)은 `title LIKE ? OR body LIKE ?`로 조회(제목 일치 우선).
- 중복 `section_id`는 가장 높은 단계·점수 하나만 유지한다.
- `type`과 `module` 파라미터는 SQL `WHERE`로 필터링한다. (`module`은 정확 일치 또는 `, ` 포함 매칭)
- `branch` 파라미터는 **결과를 숨기지 않고** 각 항목에 `branch_status: "적용" | "다른 branch" | "모름"`만 계산해 붙인다.

### 3.4 백업 (`db/backup.py`)

- CLI: `python -m db.backup [--config ...]`
- 대상: `cases.db`만 (`search.db` 제외).
- 절차:
  1. `target_dir` 생성 확인 후 임시 파일 `cases-YYYYMMDD-HHMMSS.db.tmp`로 Python `sqlite3.Connection.backup()` 실행(단순 파일 복사 금지).
  2. 임시 파일을 최종 파일명 `cases-YYYYMMDD-HHMMSS.db`로 원자적 `os.replace`.
  3. 백업본을 읽기 전용으로 열어 `PRAGMA integrity_check` 결과가 `"ok"`인지 확인.
  4. 백업본과 원본의 `SELECT COUNT(*) FROM cases` 및 `SELECT COUNT(*) FROM log_analyses` 비교. 불일치 시 비정상 종료(exit code 1) 및 오류 로그 출력.
  5. `cases-*.db` 중 `keep_days`일 초과 파일 삭제.

---

## 4. Wiki 빌드 파이프라인 (`wiki_build/`)

CLI: `python -m wiki_build.build [--config ...] [--dry-run] [--skip-git] [--skip-compile]`

| 단계 | 모듈 | 입력 → 출력 | 실패/무인 정책 |
|---|---|---|---|
| 1. 정리·복사 | `clean.py`, `diagrams.py` | `raw-data/**/*.md` → `sources/**/*.md`, 제거 로그 | 원본 삭제분 `sources/`에서 동기 삭제 |
| 2. 컴파일·lint | `compiler.py` | `sources/` → `wiki/concepts/`, lint 결과 | 실패 문서 로그 남기고 계속 |
| 3. 품질·안전 검사 | `checks.py` | `wiki/concepts/`, `sources/` → `excluded_pages`, 경고 | 유효 페이지 `> 20%` 감소 시 **6단계 중단** |
| 4. 신규 분류 | `classify.py` | 신규 페이지 → `meta/page-modules.yaml` | 기존 항목 덮어쓰기 금지 |
| 5. 계층 index | `index_builder.py` | `wiki/` + `meta/` → `wiki-index/`, `_report.json` | 매 실행 전체 재생성 |
| 6. 저장·색인 | `build.py` | `kb-data` git commit/push → `search.db` 갱신 | `--skip-git` 시 commit/push 생략 |

### 4.1 정리·복사 (`clean.py`, `diagrams.py`)

- **실제 복사본**만 사용한다(심볼릭 링크 금지).
- 정리 순서 (각 제거 내역은 `removal_log`에 `{source, rule, count, sample}` 기록):
  1. 코드 줄 번호 제거: `(\b[\w./-]+\.(?:c|h|cpp|hpp|cc|py)):(\d+)\b` → `\1` (시각 `12:34`, URL `http://...:8080` 보호).
  2. 반복 header/footer 제거: 전체 문서 중 30% 이상 문서의 선두/후미 3줄 내에 동일하게 등장하는 줄(빈 줄/헤딩 제외)을 제거.
  3. IP 마스킹: IPv4 패턴 후보 중 `clean.internal_ip_ranges` CIDR에 **실제 포함되는 주소만** `<IP>`로 치환(`1.2.3.4` 같은 버전 번호 보호).
  4. `clean.drop_headings`: 해당 제목(공백 무시 일치)을 가진 섹션(같은 레벨 이상 다음 헤딩 직전까지) 제거.
  5. **다이어그램 변환 (`diagrams.py`)**: ` ```plantuml ` / ` ```mermaid ` 블록은 원본 코드를 **유지**하고 바로 아래에 `<!-- diagram-text -->` 텍스트 블록을 추가한다.
     - `participant "L1 Controller" as C` 같은 별칭을 해석해 `1. L1 Controller -> TX: TX_CONFIG_REQ` 형태로 출력.
     - `alt`/`else`/`opt`/`loop`/`end` 및 상태 전이(`A --> B : event`) 지원.
     - `skinparam`, `style`, `classDef` 줄은 텍스트 변환에서 제외.
     - 파싱 실패 블록은 원본 코드만 유지하고 `unconverted_diagrams` 목록에 기록.
  6. **대형 문서 장 분할**: 정리 후 길이가 `wiki.split_max_chars` 초과면 `##` 헤딩 기준으로 분할. 코드/다이어그램 펜스 내부에서는 절대 분할하지 않는다. 파일명은 `<stem>--<sanitized-heading>.md`. 분할 전 원본이 변경/삭제되면 이전 분할 파일도 모두 삭제한다.
  7. **적용 범위 머리말**: `features.yaml`의 `docs`에 원본 경로가 매핑된 경우 문서 최상단에 `> 적용 범위: <from> ~ <until> / 관련 feature: <names>` 1줄 추가.
- `raw-data/`에서 삭제된 문서에 대응하는 `sources/` 파일(분할본 포함)은 삭제한다.

### 4.2 컴파일 래퍼 (`compiler.py`)

- `cwd=kb_data`로 실행:
  - `llmwiki compile --lang Korean --instructions ./wiki-rules.md`
  - `llmwiki lint`
- 주입 환경 변수:
  - `LLMWIKI_PROVIDER=openai`
  - `OPENAI_BASE_URL={config.llm.base_url}`
  - `LLMWIKI_MODEL={config.llm.model}`
  - `OPENAI_API_KEY={env.LLM_API_KEY}`
  - `LLMWIKI_MAX_TOKENS={config.llm.max_output_tokens}`
  - `LLMWIKI_EMBEDDINGS=off`
  - `LLMWIKI_OPENAI_TOKEN_PARAM={config.llm.token_param}` (설정 시)
- `runner` 콜러블을 주입 가능하게 설계해 테스트에서는 mock `llmwiki`로 검증한다.

### 4.3 품질·안전 검사 (`checks.py`)

- **검색 제외(`excluded_pages`) 판정 조건**:
  - `llmwiki lint` 오류 페이지(빈 페이지, 깨진 출처/링크 등)
  - 본문(YAML frontmatter 및 `## Sources` 섹션 제외) 줄 수 `> wiki.max_lines` (400줄)
  - 끝이 잘린 페이지: 코드 펜스(```` ``` ````) 미닫힘 또는 마지막 비어있지 않은 줄이 미완성 구문(예: `|`, `-`, `:`으로 끝나거나 괄호 미닫힘)
- **경고 리포트(`warnings`, 제외하지 않음)**:
  - 적용 범위 혼합: frontmatter `sources`에 연결된 문서들의 `features.yaml` 범위가 2종 이상 서로 다른 경우
  - 식별자 diff: 연결된 `sources/` 대비 누락된 식별자 목록 및 원문에 없는 신규 식별자 목록
  - 정규화 제목 중복: 공백/대소문자/기본 동의어 정규화 후 제목이 동일한 페이지 쌍
- **감소율 안전장치**: 직전 리포트(`wiki-index/_report.json` 또는 직전 git 커밋 기준)의 유효 페이지 수 대비 감소율이 `wiki.max_page_drop_percent`(20%)를 초과하면 `aborted=True`를 반환하고 6단계(commit/push 및 `search.db` 갱신)를 중단한다.

### 4.4 신규 페이지 분류 (`classify.py`)

- `wiki/concepts/*.md`의 slug 목록과 `meta/page-modules.yaml` 비교.
- **이미 존재하는 키는 절대 덮어쓰지 않는다.**
- 삭제된 페이지의 키는 정리한다.
- 신규 페이지에 대해서만 `taxonomy.yaml`과 `features.yaml` 이름 목록, 페이지 제목/본문 앞부분을 LLM에 보내 `{modules: [...], features: [...]}` JSON을 받는다.
- 허용된 분류 목록에 없는 모듈명은 버리고, 결과 `modules`가 비면 `["_unclassified"]`로 저장한다.

### 4.5 3단계 계층 index & feature 목록 (`index_builder.py`)

`wiki-index/` 전체를 매 실행 재생성한다(최대 **3단계**: `layers`를 별도 index 페이지로 두지 않는다).

```text
wiki-index/
+-- _report.json                    # 제외/경고/미변환 다이어그램/제거 로그/유효 페이지 수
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

- `feature` 페이지 생성 시 `meta/feature-checks/<name>.yaml`이 존재하면 `features.yaml`의 `docs` 원문 장(`##` 헤딩)과 `source`의 `#장제목`을 대조해 확인 항목이 0개인 장(`uncovered_chapters`)을 기록한다.
- 한 index의 항목이 50개를 초과하면 리포트 경고에 표시한다.

### 4.6 저장 및 색인 갱신 (`build.py`)

- `--dry-run`: 1~5단계 검사·리포트만 수행, git commit/push 및 DB 갱신 생략.
- 안전장치 미발동 및 `--skip-git` 미지정 시 `kb-data`에서 아래 경로를 **한 커밋**으로 묶어 commit:
  - `sources/`, `wiki/`, `wiki-index/`, `meta/page-modules.yaml`, `.llmwiki/state.json`
  - 커밋 메시지: `chore(wiki): nightly build [kb-server:<short-sha>]`
  - 변경 사항이 없으면 commit을 건너뛴다.
- 이후 `search_index.rebuild_wiki_and_sources()`로 단일 트랜잭션에서 `search.db` 갱신.

---

## 5. 자동 수집기 (`collector/`)

CLI: `python -m collector.sync [--config ...] [--once]` (30분 주기 실행)

| 단계 | 모듈 | 동작 |
|---|---|---|
| 1. JIRA | `jira.py` | `last_success_at - overlap_minutes`(최초 `jira.since`) 기준 `filter = <id> AND updated >= "<ts>"` 조회(**상태 조건 금지**). 기존 DB에 저장된 미완결/추적 이슈 키도 별도 재조회. `issues` upsert. |
| 2. GitHub | `github.py` | `<mirrors>/<repo>.git` bare mirror `git fetch --prune` → 기간 내 커밋·변경 파일(`git log --name-only`) 수집 → 메시지 내 `This reverts commit ([0-9a-f]{7,40})` 탐색해 원 commit `reverted=1` 마킹 → `module-map.yaml`로 `commit_files.module` 판정 → REST API로 PR `state`/`body`/`branch` 및 PR 커밋 매핑 수집. |
| 3. Perforce | `perforce.py` | `perforce.enabled=true`일 때만 `p4 changes -s submitted -l` + `p4 describe -s <cl>` 실행. `changes(ref="p4:<cl>", state="merged")`, `commits(sha="p4:<cl>")`, `commit_files` 저장. |
| 4. 1-hop 링크 | `linker.py` | commit 메시지, PR 제목/본문, CL 설명에서 `jira.project_key_regex` 추출 → `issue_links` upsert. |
| 5. 후처리 | `sync.py` | 변경된 이슈/PR에 대해 `case_builder` 실행(LLM 오류 격리: 로그만 남기고 계속) + 변경 `issues`를 `search.db` 색인 반영. |
| 6. 상태 저장 | `sync.py` | 해당 소스의 1~4단계가 예외 없이 성공한 경우에만 `sync_state.last_success_at` 갱신(실패 시 `last_error`만 기록). |

### 세부 규칙

- **JIRA 인증**: `api_type=server`에서 `JIRA_PAT`이 있으면 `Authorization: Bearer`, 없으면 Basic(`JIRA_USER`/`JIRA_PASSWORD`). `api_type=cloud`는 Basic(`JIRA_USER`/`JIRA_PASSWORD`) 사용.
- **1-hop 수집 경계**:
  - 시작점 A: L1 JIRA filter에 걸린 이슈 → 그 이슈의 PR/commit(L1 경로 밖 파일 포함) 수집.
  - 시작점 B: `module-map.yaml`의 L1 경로를 수정한 commit → 추출된 JIRA 키의 이슈를 **1단계만** 직접 조회하고 중단(그 이슈의 다른 PR을 다시 따라가며 무한 확장하지 않음).
- **Perforce**: 실제 개발이 Perforce에서 이뤄지는 경로만 `perforce.paths`에 설정(GitHub 중복 수집 방지).
- **오류 격리**: JIRA, GitHub, Perforce 중 한 소스 실패가 다른 소스를 막지 않는다. `case_builder` LLM 실패도 `sync_state` 저장을 막지 않는다.

---

## 6. 사례 빌더 및 정정 처리 (`case_builder/`)

CLI: `python -m case_builder.run [--config ...] [--cleanup-only]`

### 6.1 입력별 결정 규칙 (`rules.py`) — 순서 독립·멱등 상태 평가

어떤 순서(JIRA/PR/Duplicate/reopen/revert/정정)로 데이터가 도착하거나 두 번 재실행돼도 최종 `cases.db` 상태가 동일하도록, 매 평가 시 이슈 단위 현재 DB 상태를 기준으로 결정한다.

| 조건 | 결과 |
|---|---|
| JIRA 완료(`status ∈ resolved_status`, `resolution ∉ exclude_resolution`, `resolution ∉ duplicate_resolution`) + 유효 merged PR/CL 존재(연결된 `open` PR 없음, 모든 연결 commit이 `reverted=1`이 아님) | `input_hash`(이슈 제목/본문/댓글 + PR 설명/diff 해시) 변경 시에만 LLM 요약 → `cases(origin='jira', active=1)` + `case_sources(ref=<KEY>, role='origin')` upsert |
| JIRA 완료 + `resolution ∈ duplicate_resolution` + `duplicate_of` 존재 | 원본 이슈 사례 `case_id`에 `case_sources(ref=<KEY>, role='duplicate', symptom, log_text)` upsert. 원본 사례가 아직 없으면 건너뛰고 다음 주기에 재평가 |
| JIRA reopen(`status ∉ resolved_status`) / 연결 PR 중 `open` 존재 / 모든 연결 commit이 `reverted=1` | 해당 `case_sources`에 연결된 사례 `active = 0` 처리. 이후 다시 완료 조건 충족 시 `active = 1` 복원 또는 해시 변경 시 재요약 |
| JIRA 완료, PR도 Duplicate도 아님 | 사례로 저장하지 않음 |
| JIRA 링크 없는 `merged` PR/CL | revert되지 않았고, PR/CL 설명에 **원인이 적힌 버그 수정**으로 판정될 때만 `cases(origin='pr', active=1)` + `case_sources(ref=<change_ref>, role='origin')`. revert 시 `active = 0` |
| 동일 이슈에 `log` 정정 사례와 JIRA/PR 사례가 공존 | JIRA/PR 내용을 우선해 `cases`를 갱신하되, 기존 `first_guess`가 있으면 유지한다 |

- **LLM 요약 원칙 (`summarizer.py`)**: 원문에 적혀 있지 않은 `problem`/`root_cause`/`solution`은 **지어내지 않고 빈 문자열(`""`)**로 둔다.
- `files`, `module`은 LLM이 아니라 `commit_files`에서 결정적으로 채운다. `functions`는 `git diff -U0` hunk 헤더(`@@ ... @@ <func>`)에서 보조 추출해 JSON 배열로 저장한다.

### 6.2 로그 분석 저장/정정 (`store.py`)

`save_log_analysis(request_id, data)`:

1. `log_analyses`에 `request_id` UNIQUE 기준으로 upsert(동일 `request_id` 재호출 시 덮어씀).
2. `correction`이 비어 있으면 여기서 종료(`cases` 미생성).
3. `correction_type == 'case'`:
   - `case_sources(ref='log:<request_id>')`로 기존 사례 조회, 없으면 생성.
   - `cases(origin='log', first_guess=suspected_cause, root_cause=correction, active=1)` upsert.
   - 같은 `issue_key`의 활성 JIRA/PR 사례가 이미 있으면 `first_guess`만 보강하고 JIRA/PR 본문을 덮어쓰지 않는다.
4. `correction_type == 'general'`:
   - `<kb_data>/raw-data/llm-notes/note-<sanitized-request_id>.md` 파일 생성/덮어쓰기(다른 원본 무수정). 다음 nightly `wiki_build`에서 wiki에 반영된다.
5. `correction_type == 'method'`:
   - `log_analyses`에만 남긴다(skill 개선 참고 목록).

### 6.3 경과 기록 정리

- `--cleanup-only` 실행 시: `correction IS NULL AND issue_key IS NULL`이고 `created_at < now - delete_uncorrected_after_days(365일)`인 `log_analyses` 행을 삭제한다. (이슈와 연결되었거나 정정이 있는 기록, `cases`는 자동 삭제하지 않는다.)

---

## 7. MCP 서버 (`mcp_server/`)

실행: `python -m mcp_server.server [--config ...]`

- 구현: Python `mcp` SDK `FastMCP`, **Streamable HTTP**, **`stateless_http=True`**.
- **MCP 서버는 LLM을 절대 호출하지 않는다.**

### 7.1 미들웨어 및 안전장치

- **동시성 제한**: 전역 `asyncio.Semaphore(config.mcp.max_concurrency)`(기본 8)로 모든 도구 실행을 감싼다.
- **응답 시간 로깅**: 도구명, 소요 시간(ms), 결과 건수, 오류 여부를 구조화 로그로 기록한다(시크릿 마스킹 적용).
- **Origin 검사**: `config.mcp.allowed_origins`가 비어 있지 않으면 요청 `Origin` 헤더를 검사하고 불일치 시 `403 Forbidden`. (Origin 헤더가 없는 비-브라우저 CLI 요청 처리 정책을 옵션에 맞춰 명시적으로 적용)
- **인증**: `config.mcp.auth_enabled=true`이면 `Authorization: Bearer <token>`을 `env.MCP_AUTH_TOKENS`와 상수 시간 비교(`hmac.compare_digest`), 실패 시 `401 Unauthorized`.
- **경로 순회 차단**: `browse_index(path)`는 `wiki-index/` 밖(`..`, 절대 경로, 심볼릭 링크 탈출)을 거부한다.

### 7.2 도구 7개 시그니처 및 반환 계약 (`mcp_server/tools.py`)

| 도구 | 시그니처 | 반환 JSON 핵심 필드 |
|---|---|---|
| `search` | `search(query: str, type: str \| None = None, module: str \| None = None, branch: str \| None = None, limit: int = 5)` | `{query, total, results: [{page, section, type, module, branch_status, source, snippet, match_kind, score}]}` (`limit` 상한 `mcp.max_results`, `type`은 `wiki`/`source`/`issue`) |
| `get_page` | `get_page(id: str, section: str \| None = None)` | `{id, type, title, module, source, sections: [{heading, content}], found}` (`id`는 wiki slug 또는 `sources/` 상대 경로. `section` 지정 시 해당 절만 반환) |
| `browse_index` | `browse_index(path: str = "CP")` | `{path, content, children: [str], found}` (`wiki-index/<path>/index.md` 또는 파일 반환) |
| `get_feature` | `get_feature(name: str, branch: str \| None = None)` | `{name, branch_status, from, until, replaces, modules, jira, functions, nv, docs: [{path, chapters: [str]}], checks: [...], uncovered_chapters: [str], found}` (**`checks` 개수 제한 없음**) |
| `get_module` | `get_module(name: str \| None = None, path: str \| None = None, branch: str \| None = None)` | `{module, paths: [{path, from, until, branch_status}], aliases, features: [str], wiki_pages: [str], found}` (`name` 또는 `path` 중 하나 필수) |
| `find_cases` | `find_cases(text: str \| None = None, path: str \| None = None, log: str \| None = None, function: str \| None = None, limit: int = 5)` | `{results: [{id, origin, title, problem, root_cause, solution, first_guess, fix_ref, module, feature, files, functions, log_text, test_case, duplicate_symptoms: [{ref, symptom, log_text}], matched_on: [str], score}]}` |
| `save` | `save(kind: str, id: str, data: dict)` | `{ok, kind, id, action, note_path?}` (`kind`: `"log_analysis"` 지원. 같은 `id`는 멱등 덮어쓰기) |

**`find_cases` 매칭·정렬 규칙**

- `active = 1`인 사례만 조회한다.
- 전달된 조건(`text`, `path`, `log`, `function`) 중 **하나라도 일치하면 후보(OR)**로 포함한다.
- `path`는 `module-map.yaml`로 모듈을 판정하고, **모듈 일치 OR 파일 basename 일치**로 비교한다(branch 간 디렉토리 이동 대응).
- `text`/`log`는 `cases` 본문 및 연결된 `case_sources(role='duplicate')`의 `symptom`, `log_text`까지 함께 검색한다.
- **정렬**: 일치한 조건 수(`len(matched_on)`) 내림차순 → `updated_at` 내림차순.

---

## 8. 커밋 단위 구현 계획 (6개 커밋)

한 번에 순서대로 적용하되, 리뷰·롤백이 쉽도록 6개 커밋으로 나눈다.

| 커밋 | 포함 파일 | 핵심 내용 | 검증 명령 / 통과 기준 |
|---|---|---|---|
| **Commit 1**<br>골격·설정·DB·초기화 | `config.yaml`, `.env.example`, `AGENTS.md`, `package.json`, `requirements*.txt`, `common/*`, `db/{schema,connection,backup}.py`, `scripts/init_kb_data.py`, `tests/fixtures/kb_data/*`, `tests/test_common_config.py`, `tests/test_db_and_backup.py` | 설정 엄격 검증, 시크릿 마스킹, `meta/*.yaml` 및 `branch`/`module` 판정, DB DDL/WAL/ATTACH, `sqlite3.backup()` + 건수 검증, `kb-data` 초기화 | `pytest tests/test_common_config.py tests/test_db_and_backup.py` — 알 수 없는 키 거부, CIDR 오류 거부, `unknown ≠ 전체 적용`, WAL 활성 상태 백업 건수 일치 |
| **Commit 2**<br>원본 정리·다이어그램·wiki 빌드 | `wiki_build/*`, `tests/test_wiki_build.py` | 정리/IP CIDR 마스킹/장 분할/머리말/삭제 동기화, PlantUML·mermaid 변환, `llmwiki` wrapper, 400줄·잘림·식별자·감소율 20% 검사, 신규 분류, 3단계 계층 index/feature 목록 | `pytest tests/test_wiki_build.py` — 버전 번호 `1.2.3.4` 미치환, 사내 IP 치환, 별칭 치환 시퀀스 출력, mock `llmwiki` 기준 삭제/400줄 초과 제외/20% 감소 중단/기존 분류 유지 확인 |
| **Commit 3**<br>절 단위 색인·3단계 검색 | `db/search_index.py`, `wiki_build/build.py`(색인 연동), `tests/test_search_index.py` | 절 분할, 식별자 추출, `identifiers` → FTS5 trigram(`bm25` 제목 가중) → 2글자 `LIKE`, `branch` 미숨김 주석, `wiki`/`source` 트랜잭션 재구축 | `pytest tests/test_search_index.py` — NV/에러코드/함수명 1순위 일치, 3글자 한글(`소모전류`) trigram 일치, 2글자 한글(`전류`) LIKE 일치, 제외 페이지 검색 미노출, 다른 branch 주석 표시 |
| **Commit 4**<br>수집기·1-hop 링커·접속 시험 | `collector/*`, `scripts/check_connections.py`, `tests/test_collector.py` | JIRA(PAT/Basic, overlap, 상태 조건 없음), GitHub(로컬 bare mirror + revert 탐지 + mock PR API), Perforce(mock `p4`), 1-hop 링크, `sync_state` 성공 시만 갱신 | `pytest tests/test_collector.py` — 로컬 temp git repo에서 revert 탐지, 1-hop 경계 준수, 부분 실패 시 실패 소스 `last_success_at` 미갱신, 접속 시험 출력 내 토큰 마스킹 |
| **Commit 5**<br>사례 빌더·정정·정리 | `case_builder/*`, `collector/sync.py`(호출 연동), `tests/test_case_builder.py` | 7가지 입력 규칙 상태 평가, LLM 요약(원인 미지어냄), `git diff -U0` 함수 추출, `log_analyses` 3종 정정(`case`/`general`/`method`), 365일 경과 삭제 | `pytest tests/test_case_builder.py` — **JIRA/PR/정정/Duplicate 도착 순서 24가지 × 2회 반복 멱등성**, reopen/revert 시 `active=0`, `general` 정정 `llm-notes` 생성, 365일 정리(정정/이슈 연결분 보존) |
| **Commit 6**<br>MCP 서버 & E2E | `mcp_server/*`, `tests/test_mcp_server.py` | FastMCP Streamable HTTP(`stateless_http=True`), 도구 7개, `Semaphore(8)`, Origin/Bearer 인증, 경로 순회 차단, 응답시간 로깅 | `pytest tests/test_mcp_server.py` + `pytest` 전체 통과 — 7개 도구 계약, `get_feature` 전체 체크항목+미커버 장, `find_cases` OR/다중일치 정렬, `save` 멱등 덮어쓰기, 동시성/Origin/인증 동작 확인 |

---

## 9. 운영 스케줄 및 사전 확인 체크리스트

### 9.1 서버 실행 스케줄 (cron 예시)

```cron
*/30 * * * *  python -m collector.sync --config /srv/kb/kb-server/config.yaml --once
0 1 * * *     python -m wiki_build.build --config /srv/kb/kb-server/config.yaml
0 3 * * *     python -m case_builder.run --config /srv/kb/kb-server/config.yaml --cleanup-only && python -m db.backup --config /srv/kb/kb-server/config.yaml
```

- `mcp_server.server`는 systemd 또는 프로세스 매니저로 상시 실행한다.
- 팀 공개 시 앞단 리버스 프록시(HTTPS) + `mcp.auth_enabled: true` + `mcp.allowed_origins` 설정을 활성화한다.

### 9.2 시작 전 확인 (plan §12 연계)

- **런타임**: `llm-wiki-compiler` 실제 실행에는 **Node.js 24 이상**이 필요하다(단위/통합 테스트는 mock runner로 Node 버전과 무관하게 통과 가능).
- **접속 검증**: `python -m scripts.check_connections --config config.yaml`로 JIRA, Git, (옵션)Perforce, LLM 연결 및 **`tool_choice: "required"`** 지원 여부, 최대 출력 토큰(`max_output_tokens`)을 실운영 전 확인한다.
- **Perforce**: `enabled: true` 전환 전 최근 changelist 1,000건으로 한글 인코딩, 경로, JIRA 키 포함 비율을 먼저 확인한다.
- **Confluence 삭제 감지**: 내보내기가 삭제된 페이지를 `raw-data/`에서도 제거하는지 확인한다.
- **복구 훈련**: 팀 공개 전 백업 파일(`cases-*.db`)로 실제 복구해 사례 수를 대조한다.
