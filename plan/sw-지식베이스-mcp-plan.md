# S/W 지식 베이스와 MCP: 1차 버전 plan

- 작성일: 2026-12-24
- 범위: modem S/W 중 **L1** 지식. 사용자 60~100명
- 검토 과정, 비교한 도구, 나중에 추가할 기능: [sw-지식베이스-mcp-구조-검토.md](sw-지식베이스-mcp-구조-검토.md)
- 상태: 설계 완료, 구현 전. 이름, 경로, 주소는 모두 예시

## 1. 목표

로그 분석 skill, 코드 리뷰 skill, 챗봇이 필요한 지식을 MCP로 가져가게 한다. 지식은 사람이 건마다 개입하지 않아도 쌓인다.

| 담당 | 하는 일 |
|---|---|
| **MCP** | 저장된 정보를 찾아서 그대로 준다. 판단하지 않고 LLM도 부르지 않는다 |
| **skill** | 이슈 분류, 코드와 PR 읽기(git), 비교, 결론 |
| **서버 작업** | 문서 → wiki, JIRA와 PR 수집, 사례 저장. 예약 실행 |
| **사람** | 원본 문서와 `meta/` 관리. 분석이 틀렸을 때 지적 |

## 2. 전체 구조

```text
raw-data --> clean, copy --> llm-wiki-compiler --> wiki, index --+
             (nightly)                                           |
                                                                 +--> search.db --+
JIRA, GitHub, Perforce --> collect (every 30 min) ---------------+                |
                              |                                                   +--> MCP
                              +--> concluded issue --> case ------> cases.db -----+     |
                                                                       ^                v
                              corrected log analysis ------------------+------------  skills
```

| 저장소 | 내용 | Git |
|---|---|---|
| `kb-server` | 프로그램 전부 | O |
| `kb-data` | 원본 문서, `meta/`, 생성된 wiki | O |
| 서버 폴더 | `.env`, DB, 코드 mirror | X |

```text
kb-server/
+-- config.yaml           동작 설정 (9장)
+-- .env.example          필요한 접속 정보의 이름
+-- package.json          llm-wiki-compiler 버전 고정
+-- requirements.txt      Python 패키지 버전 고정
+-- wiki_build/           원본 정리, compile 실행, 검사, index
+-- collector/            JIRA, GitHub, Perforce 수집
+-- case_builder/         사례 저장
+-- mcp_server/           MCP 도구 7개
+-- db/                   테이블 정의, 백업
+-- tests/

kb-data/
+-- raw-data/             원본. 서버는 기존 문서를 고치지 않음
|   +-- confluence-data/  hld-srs-data/  manual-data/
|   +-- llm-notes/        정정에서 얻은 일반 지식. 서버가 새 파일만 추가
+-- meta/                 사람이 관리 (4장)
+-- wiki-rules.md         wiki 작성 지침
+-- .gitattributes        "* -text" (줄바꿈 변환 금지)
+-- .llmwiki/             llm-wiki-compiler 설정과 상태
+-- sources/              자동 생성: 정리한 복사본
+-- wiki/concepts/        자동 생성: wiki 본문
+-- wiki-index/           자동 생성: 계층 index
```

- `kb-data`의 자동 생성 폴더는 서버만 수정한다.
- 두 저장소에 `AGENTS.md`를 두어 LLM이 자동 생성 폴더를 고치거나 `llmwiki`를 직접 실행하지 않게 한다.

## 3. wiki 생성 (매일 밤)

`kb-server/wiki_build/build.py`가 `kb-data`에서 아래 순서로 실행한다. llm-wiki-compiler는 고치지 않고 불러서 쓴다.

| 순서 | 하는 일 | 담당 |
|---|---|---|
| 1. 정리, 복사 | `raw-data/` → `sources/`. 원본에서 지운 문서는 여기서도 지움 | 스크립트 |
| 2. compile | `sources/` → `wiki/concepts/`. 추가, 변경, 삭제 반영 | llm-wiki-compiler |
| 3. 검사 | `lint`, 본문 400줄 초과, 끝이 잘린 페이지 | llm-wiki-compiler + 스크립트 |
| 4. 분류 | 새 페이지에 모듈과 feature를 붙임 | LLM |
| 5. index | 계층 index와 feature 목록 생성 | 스크립트 |
| 6. 저장 | commit, push 후 `search.db` 갱신 | 스크립트 |

**1번에서 하는 정리**

- 코드 줄 번호, 반복되는 header와 footer, 목차, 결재란을 뺀다. IP는 사내 서버 대역만 뺀다. 버전 번호를 IP로 잘못 지울 수 있기 때문이다.
- PlantUML과 mermaid는 코드를 남기고, `L1 Controller -> TX: TX_CONFIG_REQ`처럼 풀어 쓴 텍스트를 추가한다.
- 큰 문서는 장 단위로 나눈다.
- `features.yaml`에 연결된 문서에는 `적용 범위: X ~ Y / feature-A` 머리말을 붙인다.

**wiki 페이지 기준** (`wiki-rules.md`)

- 주제 하나에 페이지 하나. 본문은 **최대 400줄**이며 머리말(YAML)과 `## Sources`는 빼고 센다. 짧은 주제는 짧게 둔다.
- 절마다 제목을 붙이고, 한 절만 읽어도 뜻이 통하게 쓴다.
- 적용 범위가 다른 내용은 한 페이지에 섞지 않는다.

**무인 실행 규칙**

- 검사에서 걸린 페이지는 검색에서 빼고 목록에 남긴다. 나머지는 그대로 반영한다.
- 페이지 수가 직전보다 20% 넘게 줄면 반영하지 않고 알린다. (20%는 시작값)
- 새 페이지의 분류만 LLM이 붙인다. 이미 있는 분류는 덮어쓰지 않으므로 사람이 고친 내용이 유지된다. 맞는 분류가 없으면 `_unclassified`에 두고, 새 분류는 사람이 `taxonomy.yaml`에 추가한다.

**llm-wiki-compiler 설정**

| 환경 변수 | 값 |
|---|---|
| `LLMWIKI_PROVIDER` | `openai` (사내 LLM의 OpenAI 호환 API) |
| `OPENAI_BASE_URL`, `LLMWIKI_MODEL` | `config.yaml`의 `llm` 값 |
| `OPENAI_API_KEY` | `.env`의 `LLM_API_KEY` |
| `LLMWIKI_MAX_TOKENS` | `config.yaml`의 `llm.max_output_tokens`. 기본값 4,096이면 긴 페이지가 잘릴 수 있음 |
| `LLMWIKI_EMBEDDINGS` | `off` |

실행 명령: `llmwiki compile --lang Korean --instructions ./wiki-rules.md`. 옵션이 바뀌면 페이지가 다시 생성되므로 스크립트에 고정한다.

## 4. 사람이 관리하는 정보 (`kb-data/meta/`)

```yaml
# taxonomy.yaml: index의 뼈대
CP:
  overall: [sw-architecture, abbreviation]
  layers: [HIU, NAS, RRC, L2, L1/TX, L1/RX, L1/front, L1/controller, L1/dual-SIM, Phy, RF]
  cross-cutting: [소모전류, deadlock, crash]
```

```yaml
# module-map.yaml: 모듈의 폴더 범위. 파일 단위로 적지 않음
L1/TX:
  paths:
    - {path: "l1/tx/**", until: Y}
    - {path: "phy_ctrl/tx/**", from: Z}
RF:
  paths:
    - {path: "rf/**"}
```

```yaml
# features.yaml: branch 순서와 feature
branches:
  order: [X, Y, Z]
  customer: {customer-a-y: Y}      # 고객사 branch -> 개발 branch
features:
  feature-A:
    from: X
    until: Y                       # 없으면 계속 지원
    modules: [L1/TX]
    docs: [hld-srs-data/feat-a-hld.md]
    jira: [PROJ-100]
    functions: [feat_a_init]
    nv: [NV_FEAT_A_ENABLE]
  feature-B:
    from: Z
    replaces: feature-A
    modules: [L1/TX]
    docs: [hld-srs-data/feat-b-hld.md]
```

- branch마다 wiki를 복사하지 않는다. 차이는 feature의 `from`, `until`로 표시한다.
- `page-modules.yaml`(페이지 → 모듈, feature)은 LLM이 채운다. 틀린 줄만 고치면 된다.
- **feature 확인 항목**(`feature-checks/<이름>.yaml`)은 리뷰할 feature가 정해질 때 그 feature만 만든다. HLD/SRS **원문**에서 LLM이 요구사항을 모두 뽑고 사람이 확인한다.

```yaml
# feature-checks/feature-A.yaml
- id: A-01
  requirement: 온도가 기준을 넘으면 TX power를 제한한다
  source: hld-srs-data/feat-a-hld.md#온도 제한
  log: FEAT_A limit applied        # 있으면 적음
```

## 5. index와 검색

```text
CP index  (overall, HIU ... L1, cross-cutting, features)
  --> L1 index  (TX, RX, front, controller, dual-SIM)
        --> TX index --> page
```

- 검색은 SQLite로 한다. wiki와 원문(`sources/`)을 **절 단위**로 저장한다.
- 찾는 순서: 식별자(NV, 함수명, 에러 코드)가 정확히 맞는 것 → 3글자 단위 전문 검색(trigram)의 점수순. 두 글자 단어는 `LIKE`로 찾는다.
- 못 찾으면 skill이 다른 표현으로 다시 검색한다. (`송신전력` → `TX power`)
- `search`는 맞는 절만 준다. 전체가 필요하면 skill이 `get_page`를 부른다. sub agent마다 상위 5개, 가장 관련 있는 1개만 전체를 읽는 것을 기준으로 한다.

## 6. 자동 수집과 사례 저장

### 6.1 입력별 처리

| 입력 | 처리 |
|---|---|
| JIRA 완료 + merge된 PR | 문제, 원인, 해결책을 요약해 사례로 저장 |
| JIRA 완료 + Duplicate | 원래 사례에 연결하고 증상과 로그를 추가 |
| JIRA 완료, 둘 다 아님 | 저장하지 않음 |
| PR merge, JIRA 없음 | PR 설명에 원인이 적힌 버그 수정만 저장 |
| 로그 분석 + 사람의 정정 | 정정 내용을 저장 (6.4) |
| 로그 분석, 정정 없음 | 기록만 하고 사례로 쓰지 않음. 1년 뒤 삭제 |
| JIRA reopen, PR revert | 사례를 검색에서 뺌. 다시 완료되면 새로 저장 |

- 이미 사람이 결론 낸 내용이므로 승인 절차를 두지 않는다.
- **적혀 있지 않은 원인은 지어내지 않고 비워 둔다.**
- 같은 이슈에서 내용이 다르면 JIRA와 PR을 따른다.
- Perforce는 submit된 changelist를 merge된 PR과 같게 본다.

### 6.2 수집 (30분마다)

```text
1. JIRA      L1 filter AND updated since last run
2. GitHub    git fetch --> new commits, files;  PRs --> state, body
3. Perforce  submitted changelists in L1 paths --> description, files
4. link      JIRA key in commit / PR / changelist --> issue_links
5. check     for each changed issue --> apply 6.1
6. save      sync_state   (only if 1-5 succeeded)
```

- **범위:** L1 JIRA filter에 걸린 이슈와 그 PR, L1 폴더를 고친 commit과 그 이슈. 연결은 한 단계만 따라간다.
- filter에는 상태 조건을 넣지 않는다. 넣으면 reopen된 이슈를 놓친다.
- 직전 조회보다 10분 앞부터 겹쳐 조회하고 같은 키는 덮어쓴다. 순서가 바뀌거나 두 번 들어와도 결과가 같다.
- revert commit에는 원래 JIRA 키가 그대로 있다. `This reverts commit <sha>`를 찾아 원래 commit을 취소된 것으로 표시한다.
- Perforce는 코드를 변환하지 않고 `p4 changes`, `p4 describe -s`로 설명과 파일 목록만 가져온다. 같은 코드가 GitHub에도 있으면 **실제로 개발하는 쪽만** 수집한다.

### 6.3 사례 만들기

JIRA 본문과 댓글, PR 설명, diff를 사내 LLM API에 한 번 보내고 정해진 항목으로 받는다. wiki 생성과 같은 API를 쓴다. 바뀐 파일과 모듈은 LLM 없이 Git에서 채운다.

원인이 자주 비어 있으면 PR 양식에 `문제 / 원인 / 해결` 칸을 추가하고, PR을 만드는 skill이 채우게 한다.

### 6.4 로그 분석의 정정

분석이 끝나면 skill이 결과를 저장하고, 사람이 틀린 점을 지적하면 같은 번호로 한 번 더 저장한다. 종류는 skill이 정한다.

| 종류 | 예 | 저장 위치 |
|---|---|---|
| `case` | "원인은 A가 아니라 B" | `cases`. 처음 추정도 함께 남김 |
| `general` | "이 로그는 정상일 때도 나온다" | `raw-data/llm-notes/` → 다음 wiki 생성에 반영 |
| `method` | "NV부터 확인해야 한다" | 목록으로만 모아 skill 개선에 사용 |

## 7. DB

| 파일 | 테이블 | 백업 |
|---|---|---|
| `cases.db` | `cases`, `case_sources`, `log_analyses` | **매일** |
| `search.db` | 수집한 JIRA와 PR 정보 6개, 검색 색인 2개 | 불필요. 다시 만들 수 있음 |

```sql
-- cases.db
CREATE TABLE cases (
  id INTEGER PRIMARY KEY,
  origin TEXT NOT NULL CHECK (origin IN ('jira','pr','log')),
  title TEXT NOT NULL,
  problem TEXT, root_cause TEXT, solution TEXT,   -- empty if not written in the source
  first_guess TEXT,                               -- wrong first analysis, if corrected
  fix_ref TEXT, module TEXT, feature TEXT,
  files TEXT, functions TEXT, log_text TEXT, test_case TEXT,
  input_hash TEXT,                                -- rewrite only when the source changed
  active INTEGER NOT NULL DEFAULT 1,              -- 0: reopened or reverted
  updated_at TEXT
);
CREATE TABLE case_sources (
  ref TEXT PRIMARY KEY,                           -- PROJ-101, pr:modem#55, log:12
  case_id INTEGER NOT NULL REFERENCES cases(id),
  role TEXT NOT NULL CHECK (role IN ('origin','duplicate')),
  symptom TEXT, log_text TEXT
);
CREATE TABLE log_analyses (
  id INTEGER PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,                -- same request twice -> one row
  issue_key TEXT, build TEXT,
  symptom TEXT, suspected_cause TEXT, files TEXT, log_text TEXT,
  correction TEXT,
  correction_type TEXT CHECK (correction_type IN ('case','general','method')),
  created_at TEXT
);

-- search.db
CREATE TABLE issues (
  key TEXT PRIMARY KEY, title TEXT, description TEXT, comments TEXT,
  status TEXT, resolution TEXT, duplicate_of TEXT, updated_at TEXT
);
CREATE TABLE changes (                            -- PR or Perforce changelist
  ref TEXT PRIMARY KEY,                           -- pr:modem#55, p4:1234567
  title TEXT, body TEXT, branch TEXT,
  state TEXT NOT NULL CHECK (state IN ('open','merged','closed')),
  updated_at TEXT
);
CREATE TABLE commits (
  sha TEXT PRIMARY KEY, change_ref TEXT, message TEXT, committed_at TEXT,
  reverted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE commit_files (
  sha TEXT, path TEXT, module TEXT, PRIMARY KEY (sha, path)
);
CREATE TABLE issue_links (
  issue_key TEXT, change_ref TEXT, PRIMARY KEY (issue_key, change_ref)
);
CREATE TABLE sync_state (
  source TEXT PRIMARY KEY, last_success_at TEXT, last_error TEXT
);
CREATE TABLE identifiers (value TEXT, section_id INTEGER);
CREATE INDEX idx_identifier ON identifiers(value);
CREATE VIRTUAL TABLE sections USING fts5(
  title, body, page UNINDEXED, type UNINDEXED, module UNINDEXED,
  from_branch UNINDEXED, until_branch UNINDEXED, tokenize = 'trigram'
);
```

- DB 파일은 Git에 넣지 않고 서버의 로컬 디스크에 둔다. 모두 MCP를 통해서만 접속한다.
- WAL 모드로 쓴다. 실행 중인 파일을 그냥 복사하면 최근 내용이 빠지므로 백업은 Python `sqlite3`의 `backup()`으로 한다.
- 백업한 뒤 사례 수를 원본과 비교한다.

## 8. MCP

Python `mcp` 패키지로 만들고 **Streamable HTTP**로 제공한다. 요청마다 독립적으로 처리하므로 연결이 끊겨도 다시 요청하면 된다. (`stateless_http=True`)

| 도구 | 돌려주는 것 |
|---|---|
| `search(query, type, module, branch, limit)` | 맞는 절의 본문, 페이지 이름, 모듈, 해당 branch 적용 여부. `type`은 wiki, source, issue |
| `get_page(id, section)` | wiki나 원문의 전체 또는 한 절 |
| `browse_index(path)` | 해당 단계의 index |
| `get_feature(name, branch)` | feature 정보, 지원 여부, 확인 항목 **전체**, 원문 문서와 장 목록, JIRA 키 |
| `get_module(name 또는 path, branch)` | 모듈의 폴더 범위, 관련 feature와 wiki 목록 |
| `find_cases(text, path, log, function)` | 맞는 사례의 문제, 원인, 해결책, 수정 PR, test case |
| `save(kind, id, data)` | 로그 분석 결과 또는 정정을 저장. 같은 `id`는 덮어씀 |

- `branch` 적용 여부는 `적용`, `다른 branch`, `모름`으로 표시만 하고 결과를 숨기지 않는다.
- `find_cases`는 준 조건 중 하나라도 맞으면 찾고, 여러 개 맞은 것을 먼저 준다. 경로는 모듈과 파일 이름으로 비교한다.
- `get_feature`의 확인 항목에는 개수 제한을 두지 않는다. 확인 항목이 없는 장은 wiki 생성 때 미리 찾아 표시해 둔다.
- 서버 전체의 동시 실행은 8건으로 제한한다. 팀에 공개할 때는 사용자 인증과 HTTPS를 적용하고 `Origin`을 검사한다.

### skill에서 쓰는 순서

| skill | 순서 |
|---|---|
| 로그 분석 | `search`, `get_page`로 시나리오와 단계별 지식 → `get_module`로 폴더 확인 → **코드는 git** → `find_cases`로 유사 이슈 비교 → 결론 → `save` |
| feature 리뷰 | `get_feature`로 요구사항 전체 → `get_page`로 원문 → **PR과 최종 코드는 git** → 빠진 구현 정리 |

- 유사 이슈는 로그와 코드를 분석한 뒤에 찾고, 추정 원인과 파일을 함께 보낸다.
- feature 리뷰는 PR별 확인과 최종 코드 확인을 둘 다 한다. 뒤의 PR이 앞의 구현을 지울 수 있다.

## 9. 설정

```yaml
# config.yaml
paths:
  kb_data: ../kb-data
  data: ../data
  mirrors: ../mirrors

polling:
  interval_minutes: 30
  overlap_minutes: 10

jira:
  base_url: https://jira.example.com
  filter_id: 12345
  since: 2025-01-01
  resolved_status: [Resolved, Closed]
  exclude_resolution: ["Cannot Reproduce", "Not a Bug"]
  duplicate_resolution: [Duplicate]

git:
  repos:
    modem: https://github.example.com/team/modem.git

perforce:
  enabled: false
  port: ssl:p4.example.com:1666
  paths: ["//depot/modem/X/l1/..."]

llm:
  base_url: https://llm.example.com/v1
  model: your-model
  max_output_tokens: 16384

wiki:
  build_at: "01:00"
  max_lines: 400
  max_page_drop_percent: 20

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

backup:
  at: "03:00"
  target_dir: /mnt/kb-backup
  keep_days: 30
```

```text
# .env.example   (.env는 Git에 넣지 않고, LLM과 MCP가 읽지 못하게 한다)
JIRA_PAT=
JIRA_USER=
JIRA_PASSWORD=
GIT_USER=
GIT_TOKEN=
P4USER=
P4PASSWD=
LLM_API_KEY=
```

JIRA는 PAT이 있으면 ID와 비밀번호를 비워 둔다. 모두 읽기 전용 서비스 계정을 쓴다.

## 10. 설치할 것

| 프로그램 | 용도 |
|---|---|
| Node.js 24 이상, llm-wiki-compiler (npm) | wiki 생성 |
| Python 3, `mcp`, PyYAML, requests | 스크립트, MCP 서버 |
| Git | 저장소, 코드 mirror |
| `p4` | Perforce를 수집할 때만 |

SQLite는 Python에 들어 있다. 버전은 모두 고정한다.

## 11. 진행 순서

| 단계 | 할 일 | 통과 기준 |
|---|---|---|
| **0. 준비** | 12장의 "시작 전" 항목 확인 | 모두 확인됨 |
| **1. wiki 시험** | L1/TX 문서 복사본 10~20개로 3장 실행 | 아래 목록 |
| **2. 검색과 MCP** | index, 검색, 조회 도구 5개 | L1 질문 30개의 정답이 상위 5개 안에 들어오는 비율을 재고 목표를 정함 |
| **3. 사례 저장** | 이미 해결된 이슈 30~50건으로 6장 실행 | 요약이 JIRA, PR 내용과 맞음. 일부 이슈의 로그로 맞는 사례를 찾음 |
| **4. skill 연결** | 로그 분석과 feature 리뷰 skill, `save` | 실제 이슈와 feature 1~2건을 끝까지 처리 |
| **5. L1 전체와 팀 공개** | 문서를 100개 → 전체로 확대, 인증, HTTPS, 백업 | 백업에서 복구해 봄 |

1단계 통과 기준:

- 두 문서가 합쳐진 페이지에서 원본 하나를 지우면 그 내용이 사라진다.
- 문서 하나를 고치면 관련 페이지만 바뀐다.
- 적용 범위가 다른 문서의 동작이 한 페이지에 섞이지 않는다.
- 본문이 400줄 이하이고 끝이 잘리지 않는다. 한국어 용어가 정확하다.

앞의 두 개가 실패하면 llm-wiki-compiler 선택부터 다시 검토한다.

이전 wiki에서는 raw 문서와 분류 체계만 옮긴다. raw 없이 직접 쓴 페이지는 `manual-data`로 옮기고, 기존 로직과 wiki 페이지는 옮기지 않는다.

## 12. 확인할 것

**시작 전**

- [ ] 사내 LLM이 `tool_choice: "required"`를 지원하는지, 최대 출력 토큰은 얼마인지
- [ ] 사내에서 npm과 Python 패키지를 받을 수 있는지
- [ ] 원본 문서에 PlantUML, mermaid 코드가 남아 있는지
- [ ] Confluence에서 지운 페이지를 내보내기 결과에서도 알 수 있는지

**3단계 전**

- [ ] L1 전용 JIRA filter와 읽기 전용 계정 (JIRA, GitHub, Perforce)
- [ ] PR과 commit에 JIRA 키가 있는 비율. 낮으면 이슈와 코드를 연결하는 방법부터 다시 정함
- [ ] branch별로 실제 개발하는 곳이 GitHub인지 Perforce인지
- [ ] JIRA가 Cloud인지 사내 설치형인지, 조회 시간대는 무엇인지
- [ ] 기존 시스템이 이미 저장하는 로그 분석 항목

**팀 공개 전**

- [ ] 사내 LLM의 분당 요청 한도 (60~100명 기준)
- [ ] 백업할 다른 서버나 저장소

## 13. 1차 버전에 넣지 않는 것

| 기능 | 추가할 때 |
|---|---|
| 의미 검색 | 표현이 달라 못 찾는 질문이 쌓일 때 |
| MCP의 코드 조회 | 코드 저장소에 접근할 수 없는 사용자가 필요로 할 때 |
| 함수 호출 관계 (codebase-memory-mcp) | git 검색만으로 분석이 부족할 때 |
| branch별 구현 여부 자동 검사 | feature가 많아 `from`, `until`을 직접 관리하기 어려울 때 |
| PostgreSQL | 저장 대기가 자주 1초를 넘거나 MCP 서버를 늘릴 때 |
| 사용자별 요청 제한 | 한 사람의 요청 때문에 전체가 느려질 때 |
| 사례의 공통 교훈 자동 정리 | 같은 원인의 사례가 충분히 쌓일 때 |
