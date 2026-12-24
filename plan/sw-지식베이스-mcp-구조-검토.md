# S/W 지식 베이스 및 MCP 구조 검토

> **실제로 만들 설계는 [plan 문서](sw-지식베이스-mcp-plan.md)에 있다.** 이 문서는 그렇게 정한 이유, 비교한 도구, 나중에 추가할 기능을 남긴 참고 자료다. 두 문서가 다르면 plan 문서를 따른다.

- 작성일: 2026-12-20 (수정: 2026-12-24)
- 대상: `s-w-지식-베이스-및-mcp-구축용-오픈소스-분석.md`(기존 조사)에 대한 검토 의견과 대안 구조
- 확인 범위: 공식 README, 공식 문서, 논문 초록과 검색 결과 기준. 검토한 도구를 직접 설치하거나 성능을 측정하지는 않음. Git, SQLite 검색, 다이어그램 변환, 원본 정리, 이슈 테이블, 동시 검색, DB 백업, 로그 분석과 feature 리뷰 흐름, 사례 자동 저장만 작은 예제로 시험함

## 1. 결론

- 기존 조사의 후보 선정은 괜찮지만, 엔진 하나를 골라 포크하는 방향은 추천하지 않는다.
- 예전 LLM wiki에서 원본 변경·삭제 반영이 어려웠던 이유는 엔진보다 "어떤 지식이 어떤 원본에서 나왔는지" 추적이 없어서일 가능성이 크다. 따라서 출처 추적을 구조의 중심에 두고, 오픈소스는 역할별 부품으로 붙인다.
- LLM wiki는 기존 로직을 고치지 않고 **atomicstrata/llm-wiki-compiler로 전환**한다. 출처 추적과 삭제·변경 반영이 이미 구현되어 있다. 소규모 시험을 통과하면 확정한다. (12장)
- branch별 차이는 wiki를 복사하지 않고 **feature 단위의 적용 범위**로 관리한다. raw 문서는 수정하지 않고 별도 파일에 적는다. (13장)
- **MCP는 저장된 정보를 찾아서 주기만 한다.** 판단은 skill이 하고, 코드와 PR도 skill이 git으로 읽는다. MCP는 모듈의 폴더 범위만 알려 준다. (9.5, 14장)
- 리뷰할 feature에는 문서에서 뽑은 **확인 항목**을 둔다. (14장)
- 자료가 늘어나면 index만으로는 부족하다. **키워드 검색은 처음부터**, 의미 검색은 필요할 때 추가한다. (15장)
- 결론이 난 이슈와 사람이 정정한 로그 분석을 **승인 없이 자동으로** SQL DB에 쌓는다. 일반 지식은 wiki로 보낸다. (16장)
- 동작 설정은 `config.yaml`, 접속 정보는 `.env`에 둔다. Perforce에서는 changelist의 설명과 파일 목록만 가져온다. (17장)
- MCP는 **Streamable HTTP**로 제공하고, 저장소는 코드(`kb-server`)와 지식(`kb-data`)으로 나눈다. DB 파일은 Git에 넣지 않는다. (18장)
- 꼭 필요한 것은 **원본 동기화, 관계를 저장하는 DB, 용도별 MCP 서버** 세 가지다.
- PostgreSQL은 필수가 아니며, codebase-memory-mcp는 나중에 붙여도 된다.

## 2. 요구사항 요약

1. 코드 리뷰, 로그 분석, 챗봇에서 MCP로 조회하는 지식 DB
2. 자료를 구분해 저장하고 용도별로 검색
   - 설계 문서(SRS, HLD), feature 설명, test 문서
   - LLM이 자동 축적하는 모듈 지식
   - 전체 및 모듈 아키텍처, 공통 지식, 문제 해결법
   - commit, JIRA 이슈의 연관성과 이력
3. 원본 문서를 보관하고, 원본의 추가·변경·삭제를 DB에 반영
4. LLM이 지식을 자동으로 추가하고, 오래된 이슈는 삭제 추천 또는 자동 삭제

## 3. 기존 조사에서 바로잡을 점

| 항목 | 확인한 내용 |
|---|---|
| Graphiti | 정보가 **바뀌면** 옛 사실을 무효화한다. "1년 경과" 같은 나이 기준 퇴역은 별도 구현으로 봐야 한다. 내장 MCP 서버는 인증이 없고, 공식 문서도 운영 환경에 쓰지 말라고 한다. |
| LightRAG | 문서 삭제와 그래프 재구성을 지원한다. 색인에 32B 이상 LLM을 권장하며, 별도로 쌓은 모듈 wiki까지 정리해 주지는 않는다. |
| Cognee | 원조 Kuzu 저장소는 보관 처리됐고(마지막 push 2025-10), 지금은 Ladybug를 쓴다. 코드 그래프의 C/C++ 지원은 확인하지 못했다. |
| Onyx | 삭제 반영(pruning) 주기는 기본 7일이며 조정할 수 있다. 원본 권한 동기화는 유료판 기능이다. |

벤치마크 논문들에서 단순 사실 검색은 일반 RAG가 GraphRAG와 비슷하거나 더 나았고, 그래프는 여러 단계 추론에서 유리했다. 처음부터 GraphRAG를 중심에 둘 근거는 약하다.

## 4. 추천 구성

| 역할 | 추천 | 비고 |
|---|---|---|
| LLM wiki 생성·동기화 | atomicstrata/llm-wiki-compiler (MIT) | 출처 추적, 삭제·변경 반영. 계층 index는 직접 추가 |
| 원본, LLM wiki 보관 | Git | 이력, 리뷰, 복구 |
| 중심 DB | SQLite | 부족해지면 PostgreSQL + pgvector로 이전 (18.8) |
| 검색 DB 동기화 | 직접 만든 스크립트 | wiki와 원문을 DB에 반영. 규모가 커지면 CocoIndex (Apache 2.0) 검토 |
| 코드 구조 | codebase-memory-mcp (MIT) | C/C++ 지원, 나중에 추가 가능 |
| JIRA/커밋 관계 | 규칙 기반 연결 | LLM 추출 불필요 |
| 접점 | 직접 만든 얇은 MCP 서버 | 조회 도구 7개 (9.5) |

## 5. 전체 구조

> 초기에 그린 전체 그림이다. 1차 버전에서는 (D)와 임베딩을 빼고, (F)의 검토 단계는 16장의 자동 저장으로 바꿨다. 최신 그림은 [plan 문서](sw-지식베이스-mcp-plan.md) 2장에 있다.

```text
+-------------------+ +-------------------+ +-----------------------------+
| Docs              | | JIRA              | | Git repo                    |
| SRS, HLD, manual  | | issue, comment    | | commits       source code   |
+---------+---------+ +---------+---------+ +---+---------------+---------+
          |                     |               |               |
          v                     |               |               |
+-------------------+           |               |               |
| (E) llm-wiki-     |           |               |               |
|     compiler      |           |               |               |
| wiki + sources    |           |               |               |
+---------+---------+           |               |               |
          |                     |               |               |
          v                     v               v               v
+---------------------------------------------------+ +-------------------+
| (A) Sync worker                                   | | (D) codebase-     |
| detect add / change / delete, chunk, embed, link  | |     memory-mcp    |
+-------------------------+-------------------------+ |                   |
                          |                           | parses code into  |
                          v                           | a call graph      |
+---------------------------------------------------+ |                   |
| (B) Main DB                                       | | keeps its own     |
| docs, issues, commits, wiki, modules, glossary    | | SQLite file       |
| + links between them                              | |                   |
+-------------------------+-------------------------+ |                   |
                          |                           |                   |
                          v                           |                   |
+---------------------------------------------------+ |                   |
| (C) Our MCP server                                | | is already an MCP |
| find_similar_issues, get_module_context, ...      | | server by itself  |
+-------------------------+-------------------------+ +---------+---------+
                          |                                     |
                          v                                     v
+-------------------------------------------------------------------------+
| LLM agent:  log analysis  /  code review  /  chatbot                    |
+------------------------------------+------------------------------------+
                                     |
                                     v  propose_knowledge
+-------------------------------------------------------------------------+
| (F) new knowledge:  candidate -> review -> raw-data/llm-notes -> (E)    |
+-------------------------------------------------------------------------+
```

- **왼쪽 (A→B→C):** 문서, 이슈, 커밋처럼 "왜, 무엇을"에 해당하는 지식. 직접 만드는 부분이다.
- **오른쪽 (D):** "코드가 실제로 어떻게 연결되는가". 기존 도구를 그대로 쓴다.
- **wiki 생성 (E):** llm-wiki-compiler가 문서를 wiki로 만들고 출처를 추적한다. 세부 내용 검색을 위해 raw 문서도 (A)가 함께 색인한다.
- **아래 (F):** LLM이 알아낸 지식은 검토를 거쳐 원본 폴더에 저장되고, 다시 (E)를 통해 wiki가 된다. 해결된 이슈의 사례는 wiki가 아니라 (B)에 저장한다. (16장)

## 6. JIRA와 커밋의 연결

아래 이슈 번호와 파일명은 이해를 돕기 위한 가상 예시다.

```text
JIRA ABC-123   <--(1)--  commit 9f3a21           --(2)-->  drv/dma/wait.c
"DMA timeout"            "ABC-123 fix DMA wait"                  |
                                                                (3)
                                                                 v
SRS / HLD      <--(5)--  feature: Suspend        <--(4)--  module: DMA
```

| 연결 | 만드는 방법 |
|---|---|
| (1) 커밋 → 이슈 | 커밋 메시지에서 이슈 키 추출 |
| (2) 커밋 → 파일 | Git의 변경 파일 목록 |
| (3) 파일 → 모듈 | `drv/dma/** = DMA` 같은 경로 규칙표. 커밋 당시의 경로로 판정 (14.3) |
| (4) 모듈 → feature | 사람이 관리하는 표 (LLM이 초안 제안 가능) |
| (5) feature → 문서 | 문서의 feature ID나 태그 |

(1)~(3)은 LLM 없이 자동으로 만들 수 있다. 단, 커밋 메시지에 JIRA 키를 쓰는 규칙이 지켜져야 (1)이 동작한다.

연결된 정보로 문제, 원인, 해결책을 저장하는 방법과 테이블은 16장에서 설명한다.

## 7. codebase-memory-mcp의 역할

소스 코드를 분석해 함수와 호출 관계를 그래프로 저장하고 LLM이 조회하게 해 주는 도구다. 공식 문서에 따르면 로컬에서 동작하고 사용 데이터를 외부로 보내지 않는다.

| 질문 | 답하는 곳 |
|---|---|
| `dma_wait()`를 누가 호출하나? | codebase-memory-mcp |
| 이 diff가 어떤 함수에 영향을 주나? | codebase-memory-mcp |
| 비슷한 timeout 이슈가 있었나? | 우리 MCP |
| 이 모듈의 설계 의도와 약어는? | 우리 MCP |

개인 PC에서 쓸 때는 두 서버를 직접 연동할 필요가 없다. LLM이 양쪽을 호출하고 **파일 경로와 함수명**으로 결과를 잇는다. 이때 양쪽이 같은 branch를 보고 있어야 한다.

1차 버전에는 넣지 않는다. git 검색만으로 분석이 부족할 때 추가한다.

로그에 `dma_wait timeout`이 나온 경우의 흐름:

1. codebase-memory-mcp에서 함수의 파일과 호출 경로를 찾는다.
2. 그 파일 경로로 우리 MCP에서 모듈 지식, 유사 이슈, 당시 수정 커밋을 가져온다.
3. LLM이 둘을 합쳐 root cause 후보를 제시한다.

## 8. DB 선택

필요한 것은 특정 제품이 아니라 **관계 조회, 키워드 검색, 벡터 검색, 일관된 삭제**다.

| 선택 | 적합한 경우 |
|---|---|
| 파일과 grep만 | wiki가 작을 때. JIRA와 커밋까지 연결하기에는 부족 |
| SQLite | 혼자 쓰는 PoC. 서버 없이 파일 하나로 운영 |
| PostgreSQL | 여러 명이 쓰는 챗봇, 동시 쓰기, 상시 동기화 |
| Neo4j 등 Graph DB | 깊은 관계 탐색이 실제로 잦을 때. 처음에는 불필요 |

SQLite로 시작하되, MCP 서버 하나를 통해서만 접속하면 여러 명이 함께 쓸 수 있다. (18.7) PostgreSQL로 옮기는 기준은 18.8에서 설명한다.

## 9. 성패를 가르는 설계

### 9.1 원본 변경과 삭제

- wiki 페이지마다 근거 원본과 해시를 기록한다.
- 원본이 바뀌면 관련 페이지를 **남은 원본으로 다시 생성**한다. 기존 본문에 병합하면 옛 내용이 남는다.
- 근거가 모두 사라진 페이지는 정리한다.
- wiki 쪽은 llm-wiki-compiler가 처리한다. 그 결과를 검색 DB에 반영하는 것은 직접 만든 스크립트가 맡는다.

### 9.2 오래된 이슈

- 1년 경과만으로 자동 삭제하지 않는다. 오래된 이슈가 root cause 분석의 결정적 단서일 수 있다.
- "최근 이슈" 질의에만 시간 감쇠를 적용하고, 유사 이슈 검색에서는 약하게 적용한다.
- 종료됨, 1년 경과, 최근 참조 없음을 모두 만족하면 보관을 추천한다.
- 보관 전에 원인과 해결법을 사례로 저장해 둔다. (16장)
- 정정이 없고 이슈와도 연결되지 않은 로그 분석 기록은 1년 뒤 자동으로 지운다.

### 9.3 LLM 자동 축적

- 목표는 무인 축적이다. 사람이 건마다 승인하면 지식이 쌓이지 않는다.
- **이미 결론이 난 것만 지식으로 저장한다.** JIRA 완료와 merge된 PR, 사람이 정정한 로그 분석이 해당한다. (16장)
- 정정이 없는 로그 분석은 기록만 한다. LLM의 추측이 다음 답변의 근거가 되는 것을 막는다.
- 정정에서 얻은 일반 지식은 wiki 페이지를 직접 고치지 않고 `raw-data/llm-notes/`에 원본으로 저장한다. (12.6 참고)

### 9.4 키워드 검색과 매핑

- 로그의 에러 코드와 함수명은 벡터보다 정확한 키워드 검색이 중요하다.
- `파일 경로 → 모듈 → feature` 매핑, branch별 feature 적용 범위(13장), 약어 사전은 별도 테이블로 둔다.
- PostgreSQL 기본 검색은 한국어에 약하다. 한국어를 지원하는 pg_search는 AGPL이라 사내 검토가 필요하다.
- 검색 방식과 index 결과를 합치는 기준은 15장에서 설명한다.

### 9.5 MCP 도구

**MCP는 저장된 정보를 찾아서 주기만 한다.** 판단은 skill이 하고, 계산이 필요한 것은 wiki를 만들 때 스크립트로 미리 해 둔다. 처음에는 도구를 23개까지 늘렸지만 skill이 할 일이 섞여 있어 7개로 줄였다.

| 도구 | 하는 일 |
|---|---|
| `search(query, type, module, branch, limit)` | wiki, 원문, 이슈에서 키워드로 찾기 |
| `get_page(id, section)` | wiki나 원문의 전체 또는 한 절 |
| `browse_index(path)` | 계층 index 보기 |
| `get_feature(name, branch)` | feature 정보와 확인 항목 전체, 원문 위치, JIRA 키 |
| `get_module(name 또는 path, branch)` | 모듈의 폴더 범위, 관련 feature와 wiki 목록 |
| `find_cases(text, path, log, function)` | 조건에 맞는 사례의 원인, 해결책, 수정 PR, test |
| `save(kind, id, data)` | 로그 분석 결과와 정정을 저장 |

| 뺀 것 | 대신하는 곳 |
|---|---|
| 코드 검색과 읽기, 버전 → 커밋 | skill이 git으로 처리 |
| 코드 리뷰용 자료 묶기, PR 조회 | skill이 필요한 도구를 골라 호출하고 PR은 git으로 조회 |
| branch 간 feature 비교 | 미리 만든 비교표를 `get_page`로 조회 |

코드 저장소에 접근할 수 없는 사용자가 코드까지 물어봐야 한다면, 그때 코드 조회 도구 하나를 추가한다. (14.2)

## 10. 다른 선택이 나은 경우

- 사내 문서 챗봇이 급할 때: Onyx
- 문서 전체를 아우르는 질문이 많을 때: LightRAG를 보조 색인으로 추가
- 사실의 시점별 이력이 핵심일 때: Graphiti
- 폴더 구조와 의미 검색을 한 도구로 쓰고 싶을 때: OpenViking (서버 AGPL-3.0, 15.7)
- 피할 것: GitNexus는 비상업용 라이선스(PolyForm Noncommercial)라 회사 업무에는 부적합

## 11. 진행 순서

[plan 문서](sw-지식베이스-mcp-plan.md) 11장으로 옮겼다. LLM wiki 전환을 먼저 하고, 검색과 MCP, 사례 저장, skill 연결 순서로 진행한다. GraphRAG는 관계 추론 질문에서 계속 실패할 때만 검토한다.

## 12. LLM wiki 전환 계획 (atomicstrata/llm-wiki-compiler)

**방향:** wiki 생성과 동기화는 [atomicstrata/llm-wiki-compiler](https://github.com/atomicstrata/llm-wiki-compiler)(이하 llmwiki)로 전환한다. 부족한 계층 index와 module map만 바깥에 얇은 스크립트로 붙이고, 포크는 하지 않는다.

> 공식 문서와 코드 일부를 읽고 정한 방향이며, 아직 실행해 보지 않았다. 12.7의 시험을 통과하면 전환을 확정한다.

### 12.1 현재 상태

- raw data 폴더의 문서를 ingest해 200~400줄 정도의 wiki 페이지로 변환한다.
- 기반은 nashsu/llm_wiki로 추정된다. (사용자 기억 기준, 버전 미확인)
- 추가는 잘 되지만, 출처 기록이 없어 원본의 삭제·변경은 잘 반영되지 않는다.
- 단계별 index가 따로 있는 3단계 계층 구조다. 하위 index는 해당 단계로 내려가야 볼 수 있다.

```text
raw-data/
  confluence-data/
  hld-srs-data/
  manual-data/          (사람이 수동으로 작성)
  기타 md 문서

sw-wiki/
  AP/
  CP/
    overall/            sw-architecture, abbreviation
    layers/             HIU, NAS, RRC, L2, L1 (TX, RX, dual-SIM), Phy, RF
    cross-cutting/      소모전류, deadlock, crash
```

### 12.2 전환하는 이유

핵심 차이는 **여러 원본이 합쳐진 공유 페이지**의 처리다. `L1/TX`나 `소모전류` 같은 주제는 HLD, Confluence, 수동 문서가 한 페이지로 합쳐지는 경우가 많다.

| 상황 | nashsu/llm_wiki (현재 버전) | llmwiki (atomicstrata) |
|---|---|---|
| 단독 페이지, 원본 변경 | 본문 교체 | 다시 생성 |
| 단독 페이지, 원본 삭제 | 페이지, index, 링크 정리 | 고아 페이지로 표시하고 정리 |
| 공유 페이지, 원본 변경 | 기존 본문과 병합해 **옛 내용이 남기 쉬움** | 관련 원본으로 다시 생성 |
| 공유 페이지, 원본 삭제 | 출처 목록에서 이름만 제거, **본문은 그대로** | **남은 원본으로 다시 생성** |
| 라이선스 | GPL-3.0 | MIT |
| 형태 | 데스크톱 앱 | 명령줄 도구 + MCP 서버 |

함께 검토한 다른 후보:

- **Astro-Han/karpathy-llm-wiki:** 해시 추적과 원본 철회 기능을 의도적으로 제외해 맞지 않는다.
- **xoai/sage-wiki:** 출처 조회, 그래프, MCP를 지원하는 차선책이다. 삭제 처리는 확인하지 못했다.

### 12.3 요구사항 충족 여부

| 요구사항 | 지원 | 내용 |
|---|---|---|
| 페이지별 출처 | O | 페이지에 `sources` 목록, `.llmwiki/state.json`에 원본 해시 |
| 원본 추가·변경·삭제 | O | 바뀐 원본과 관련된 페이지만 처리 |
| raw 하위 폴더 | O | 설정 필요 (`.md`만 읽음) |
| LLM 결과 검토 | O | 후보로 보류한 뒤 승인. 무인 실행을 위해 쓰지 않음 |
| 변환 결과 검증 | △ | 링크, 출처, 최신 여부는 lint로 확인. 내용 누락과 오병합은 **직접 개발** (12.9) |
| 불필요한 내용 제거 | X | **직접 개발** (12.8) |
| MCP 서버 | O | 검색, 페이지 읽기, 상태 확인. 단, 키워드 점수 계산이 한글을 무시함 (15.2) |
| 사내 LLM | O | OpenAI 호환 서버, Ollama |
| 페이지 본문 최대 400줄 | △ | 지침 파일로 요청. 강제는 아님. 출력 한도도 늘려야 함 (12.6) |
| 3단계 계층 index | X | **직접 개발.** 기본은 `wiki/concepts/` 한 폴더와 index 하나 |
| module map, JIRA, 커밋 | X | **직접 개발** |
| branch별 적용 범위, feature 목록 | X | **직접 개발** (13장) |
| 코드 제공, feature 리뷰, 로그 확인 | X | **직접 개발** (14장) |

### 12.4 전환 후 구조

#### 전체 흐름

```text
+-----------------------------+     +-----------------------------+
| raw-data/  (never edited)   |     | meta/  (human-managed)      |
| confluence, hld-srs, manual |     | taxonomy, page-modules,     |
| llm-notes                   |     | features, branches, ...     |
+--------------+--------------+     +------+---------------+------+
               |                           |               |
               |  (1) clean, copy, header  |               |
               +<--------------------------+               |
               v                                           |
+-----------------------------+                            |
| sources/  (generated copy)  |                            |
+--------------+--------------+                            |
               |                                           |
               |  (2) llmwiki compile                      |
               v                                           |
+-----------------------------+                            |
| wiki/concepts/ (flat pages) |                            |
+--------------+--------------+                            |
               |                                           |
               |  (3) index script                         |
               +<------------------------------------------+
               v
+-----------------------------------------------------------------+
| wiki-index/   CP: overall, layers, cross-cutting, features      |
| 3-level index, feature list per branch, links to pages          |
+--------------+--------------------------------------------------+
               |
               |  (4) load, together with raw, JIRA, commit
               v
+-----------------------------------------------------------------+
| Search DB  (wiki + raw + features + JIRA + commit)              |
+--------------+--------------------------------------------------+
               |
               v
+-----------------------------------------------------------------+
| MCP server  -->  log analysis / code review / chatbot           |
+--------------+--------------------------------------------------+
               |
               |  (5) new knowledge, after human review
               v
        raw-data/llm-notes/   (back to the top)
```

(1)의 정리는 12.8, 머리말은 13.7, 이때 함께 넣는 다이어그램 텍스트는 15.6, (3)의 index는 12.5와 13.6, 검색은 15장에서 설명한다.

#### 폴더 구조

지식 저장소(`kb-data`)의 구조다. 프로그램과 `config.yaml`은 별도 저장소(`kb-server`)에 둔다. (18.6)

```text
kb-data/
|
+-- raw-data/                 원본. 시스템은 기존 문서를 수정하지 않음
|   +-- confluence-data/
|   +-- hld-srs-data/
|   +-- manual-data/          사람이 작성
|   +-- llm-notes/            로그 분석의 정정에서 얻은 일반 지식 (16.5)
|
+-- meta/                     사람이 관리하는 정보 (13.1)
|   +-- taxonomy.yaml         wiki 뼈대 (분류 체계)
|   +-- page-modules.yaml     페이지 -> 모듈, feature (LLM이 채움)
|   +-- module-map.yaml       소스 경로 -> 모듈
|   +-- features.yaml         branch 순서, feature별 적용 범위와 문서
|   +-- feature-checks/       feature별 확인 항목 (14.5)
|
+-- wiki-rules.md             컴파일 지침 (12.6)
+-- AGENTS.md                 LLM이 지킬 작업 규칙 (18.6)
+-- .gitattributes            줄바꿈 변환 금지 (18.6)
+-- .llmwiki/
|   +-- config.json           llmwiki 설정
|   +-- state.json            자동 생성: 원본 해시
|
+-- sources/                  자동 생성: 정리한 raw 복사본 + 머리말 + 다이어그램 텍스트
|
+-- wiki/concepts/            자동 생성: 실제 wiki 본문
|   +-- tx-power-control.md
|   +-- tx-current-consumption.md
|   +-- feature-a.md
|
+-- wiki-index/               자동 생성: 찾아가는 길
    +-- AP/
    +-- CP/
        +-- index.md
        +-- overall/          sw-architecture, abbreviation
        +-- layers/           HIU, NAS, RRC, L2, L1, Phy, RF
        |   +-- L1/
        |       +-- index.md
        |       +-- TX/index.md
        |       +-- RX/index.md
        |       +-- front/index.md
        |       +-- controller/index.md
        |       +-- dual-SIM/index.md
        +-- cross-cutting/    소모전류, deadlock, crash
        +-- features/         branch별 feature 목록, feature별 페이지
```

| 폴더 | 누가 수정하나 |
|---|---|
| `raw-data/` | 문서 작성자, 내보내기 도구. `llm-notes/`에는 서버가 새 파일만 추가 |
| `meta/` | 사람이 관리. `page-modules.yaml`만 LLM이 채우고 사람은 틀린 것만 고침 |
| `sources/`, `wiki/`, `wiki-index/` | **직접 수정하지 않음.** 다음 실행 때 다시 생성됨 |

본문과 index가 분리되어 있어 페이지 하나가 여러 index에 나타날 수 있다.

```text
layers/L1/TX/index.md ------------+
                                  +--> wiki/concepts/tx-current-consumption.md
cross-cutting/소모전류/index.md --+
```

#### 역할 분담과 설정

| 구분 | 담당 |
|---|---|
| 개념 추출, 페이지 생성, 해시 비교, 공유 페이지 재생성, 검토 | llmwiki |
| raw-data → `sources/` 정리와 복사, 머리말과 다이어그램 텍스트 추가, 모듈 분류, 계층 index, module map, feature 목록, 내용 검사 | 직접 만든 스크립트 (`kb-server/wiki_build/`, 18.6) |
| JIRA와 커밋 연결, 통합 검색 DB, 용도별 MCP | 직접 만든 시스템 (4~9장, 15장) |

- **페이지는 옮기지 않는다.** 계층 index가 평평한 페이지를 링크한다.
- **모듈 분류는 페이지 밖에 둔다.** 페이지는 다시 생성될 수 있으므로 `page-modules.yaml`에 따로 보관한다.
- **심볼릭 링크는 쓸 수 없다.** llmwiki가 따라가지 않으므로 `sources/`는 실제 복사본이어야 한다. raw에서 지운 파일은 복사본에서도 지워야 삭제가 반영된다.

`.llmwiki/config.json`:

```json
{
  "version": 1,
  "sources": { "recursive": true, "exclude": [] }
}
```

`page-modules.yaml` (페이지 이름은 예시):

```yaml
tx-power-control:
  modules: [L1/TX, RF]
  features: [uplink-power-control]
tx-current-consumption:
  modules: [L1/TX, cross-cutting/소모전류]
```

새 페이지의 분류는 원본 폴더와 본문을 보고 LLM이 붙인다. 이미 있는 분류는 덮어쓰지 않으므로 사람이 고친 내용이 유지된다. 여러 모듈을 지정하면 본문은 한 곳에 두고 관련된 모든 index에 표시된다.

### 12.5 계층 index와 module map

| | 계층 index (현재 방식 유지) | module map (추가) |
|---|---|---|
| 답하는 질문 | "L1/TX에 어떤 문서가 있나?" | "`l1/tx/pwr.c`는 어느 모듈인가?" |
| 찾는 방향 | 위에서 아래로 | 코드, 로그, 커밋에서 바로 모듈로 |
| 주 사용처 | 챗봇, 전체 구조 파악 | 로그 분석, 코드 리뷰, 커밋 연결 |

- 계층 index는 LLM이 직접 고치지 않고, 컴파일이 끝날 때마다 스크립트로 전부 다시 생성한다. 삭제된 페이지는 목록에서 자동으로 사라진다.
- 상위 index의 짧은 모듈 설명은 사람이 관리하거나, 하위가 크게 바뀔 때만 LLM이 갱신한다.
- `features/`는 여러 레이어에 걸친 기능의 시나리오를 찾는 축이다. feature 리뷰와 로그 분석의 출발점으로 쓴다. (14장)

`module-map.yaml` (경로는 예시):

```yaml
L1/TX:
  paths: ["l1/tx/**"]
  aliases: ["TX", "uplink power"]
NAS:
  paths: ["nas/**"]
```

branch에 따라 모듈 폴더가 바뀐 경우의 표기는 14.4에서 설명한다.

조회 경로는 두 가지를 함께 제공한다. MCP에는 `browse_index`와 `search`를 둘 다 둔다. 두 결과를 합치는 기준은 15.4에서 설명한다.

```text
Broad question:   "L1 TX 구조 알려줘"
   CP index --> L1 index --> TX index --> page

Specific clue:    log keyword, function name, file path
   search / module map --> page --> raw, JIRA, commit
```

### 12.6 운영 방법과 주의할 점

일상 운영 흐름:

1. raw-data를 정리해 `sources/`에 미러링한다. (12.8) 이때 `meta/`의 적용 범위를 머리말로 붙이고, 다이어그램을 풀어 쓴 텍스트를 추가한다.
2. 컴파일한다. 추가, 변경, 삭제가 함께 처리된다.
3. lint와 추가 검사를 실행한다. (12.9) 걸린 페이지는 검색에서 빼고 목록에 남긴다.
4. 새 페이지의 모듈을 분류하고, 계층 index와 feature 목록을 다시 생성한다.

| 명령 | 용도 |
|---|---|
| `llmwiki compile --lang Korean --instructions ./wiki-rules.md` | 일반 컴파일. `wiki-rules.md`에 본문 최대 400줄, 용어 규칙, 적용 범위가 다르면 페이지를 나누라는 규칙을 적음 |
| `llmwiki refresh --stale --dry-run` | 변경·삭제의 영향만 미리 확인 |
| `llmwiki rm <source> --dry-run` | 특정 원본을 지울 때의 영향 확인 |
| `llmwiki lint`, `llmwiki status` | 오래된 페이지, 고아 페이지, 깨진 링크 점검 |
| `llmwiki eval` | 품질 점수와 이전 실행과의 차이 확인 |

주의할 점:

- **본문은 최대 400줄로 하되, 줄 수가 아니라 주제로 나눈다.** 맨 위의 머리말(YAML)과 맨 끝의 `## Sources` 목록은 빼고 센다. 검색 결과 상위 5개를 읽어도 context가 너무 커지지 않게 하기 위해서다. 짧은 주제는 짧게 두고 200줄을 억지로 채우지 않는다. 400줄을 넘으면 하위 주제로 나누고 서로 링크한다. 여러 원본이 한 페이지로 합쳐지면서 길어질 수 있으므로 검사로 찾는다. (12.9)
- **출력 한도를 늘린다.** llmwiki의 기본 출력 한도는 4,096토큰이라 200~400줄 페이지는 끝이 잘릴 수 있다. 코드에서 잘림을 알려 주는 처리는 찾지 못했다. `LLMWIKI_MAX_TOKENS`를 사내 LLM이 허용하는 범위에서 늘리고, 잘림 검사를 추가한다. (12.9)
- **절마다 제목을 붙인다.** 한 절을 따로 읽어도 뜻이 통하게 쓴다. 검색이 절 단위로 결과를 주기 때문이다. (15.5)
- **옵션을 매번 같게 쓴다.** `--lang`이나 `--instructions`가 바뀌거나 빠지면 관련 페이지가 다시 생성되어 LLM 비용이 든다. 스크립트로 고정한다.
- **LLM이 알아낸 지식은 원본으로 넣는다.** wiki 페이지를 직접 고치면 다음 생성 때 사라질 수 있다. `raw-data/llm-notes/`에 저장한 뒤 컴파일한다.
- **`query --save` 페이지는 정식 지식으로 쓰지 않는다.** 원본이 바뀌어도 오래된 페이지로 표시되지 않는다.
- **사용자 정의 페이지 유형(profile)은 쓰지 않는다.** 원본과 연결되지 않아 삭제가 반영되지 않는다.
- **원본 ID는 파일 경로다.** 이름이나 폴더를 바꾸면 새 문서로 처리될 수 있으므로, Confluence 문서는 페이지 ID를 파일명에 쓴다.
- **Confluence 삭제:** 내보내기가 파일을 추가만 한다면 삭제를 감지할 수 없다. 전체 페이지 ID 목록과 비교해 raw에서도 지워야 한다.
- **wiki의 한계:** 원본을 정리하면서 에러 코드, 파라미터, 예외 조건이 빠질 수 있으므로 원문도 검색 대상에 포함한다. (15.3)
- **사내 문서 보안:** 원문이 LLM으로 전송되므로 승인된 모델에만 연결한다.
- **설치 조건:** Node.js 24 이상이 필요하다. 전체 설치 목록은 18.1, LLM 연결은 18.3에 있다.

### 12.7 전환 순서

**1단계: 시험.** `L1/TX` raw 문서의 복사본 10~20개로 확인한다. 기존 wiki는 건드리지 않는다.

| 시험 | 통과 기준 | 실패하면 |
|---|---|---|
| 두 문서가 합쳐진 페이지에서 원본 하나 삭제 | 삭제한 문서의 내용이 본문에서 사라짐 | 전환 재검토 |
| 문서 하나 수정 | 관련 페이지만 바뀌고 옛 내용이 남지 않음 | 전환 재검토 |
| 같은 기능의 Y용, Z용 문서를 함께 컴파일 | 서로 다른 동작이 한 페이지에 섞이지 않음 | 별도 프로젝트로 분리 (13.8) |
| 한국어 품질과 분량 | 본문 400줄 이하, 끝이 잘리지 않음, 용어가 정확함 | `wiki-rules.md`와 출력 한도 조정 |
| 원본 정리 규칙 적용 | 필요한 내용이 제거 기록에 없음 | 규칙 수정 (12.8) |
| 다이어그램이 있는 문서 컴파일 | 메시지의 방향과 순서가 원본과 같음 | 변환 스크립트 보완 (15.6) |
| 사내 LLM 연결 | 추출 오류 없이 완료 | 모델 변경 검토 |

**2단계: 계층 index, feature 목록, 키워드 검색.**

- `taxonomy.yaml`, `page-modules.yaml`과 index 생성 스크립트를 만들고, 추가·수정·삭제 후 3단계 index가 모두 맞는지 확인한다.
- `L1/TX`의 주요 feature 10개 정도로 `features.yaml`을 만들고, 코드 검사와 branch별 목록이 맞는지 확인한다.
- SQLite로 키워드 검색을 붙이고, L1 질문 30개로 index와 함께 썼을 때의 결과를 측정한다. (15.8)

**3단계: 전체 전환.** raw 전체를 새로 컴파일한다. 100개로 먼저 확인한 뒤 전체로 넓힌다. (12.9)

이전 wiki는 저장소 하나에 로직과 문서가 함께 있다. 새 구조에서는 프로그램을 `kb-server`에, 데이터를 `kb-data`에 나눠 두므로 (18.6) 아래처럼 옮긴다.

| 이전 저장소의 내용 | 처리 |
|---|---|
| raw 문서 | `kb-data/raw-data/`로 복사 |
| 분류 체계 (HIU, NAS, L1 등) | `kb-data/meta/taxonomy.yaml`로 정리 |
| 프롬프트, 작성 규칙 | 쓸 만한 것만 `kb-data/wiki-rules.md`로 옮김 |
| raw 없이 직접 쓴 페이지 | 먼저 골라 `kb-data/raw-data/manual-data/`로 옮김 |
| wiki 로직 (ingest, lint 등) | **옮기지 않음.** llm-wiki-compiler와 `kb-server/wiki_build/`가 대신함 |
| 직접 추가한 기능 중 계속 필요한 것 | 그 부분만 `kb-server/wiki_build/`로 옮김 |
| 기존 wiki 페이지 | **옮기지 않음.** 출처를 추측해 붙이지 않고 raw에서 새로 만듦 |

이전 저장소는 새 wiki 검증이 끝날 때까지 읽기 전용으로 보관한다.

**4단계: 확장.** MCP, JIRA와 PR 수집, 사례 저장, skill 연결을 추가한다. 순서와 통과 기준은 [plan 문서](sw-지식베이스-mcp-plan.md) 11장에 있다.

1~3단계에는 별도 DB 서버가 필요 없다. 키워드 검색은 SQLite 파일 하나로 충분하다.

### 12.8 원본 정리 (컴파일 전)

raw는 그대로 두고, `sources/`로 복사할 때 wiki에 필요 없는 내용을 스크립트로 뺀다.

```text
raw-data --> clean --> scope header, diagram text --> sources/ --> compile
               |
               +--> removal log (what was removed, from where)
```

| 대상 | 처리 |
|---|---|
| 코드 줄 번호 (`pwr.c:120`) | 번호만 빼고 **파일명과 함수명은 유지** |
| header, footer, 페이지 번호 | 여러 문서의 앞뒤에 반복되는 줄을 찾아 제거 |
| 서버 등의 IP 주소 | `<IP>`로 바꿈 |
| 목차, 결재란, 변경 이력 표 | 제목 기준으로 제거. 변경 이력은 JIRA나 branch 단서만 남김 |

- **확실한 것만 규칙으로 뺀다.** 작은 예제로 시험했을 때 버전 번호 `1.2.3.4`까지 IP로 잘못 바꿨다. IP는 사내 서버 대역만 지정하고, 프로토콜 예제의 IP나 로그 속 숫자는 남긴다.
- **제거 기록을 남긴다.** 처음 20개 문서는 직접 보고 규칙을 고친다. 규칙은 `config.yaml`의 `clean`에 둔다.
- **애매한 것은 LLM 지침으로 처리한다.** `wiki-rules.md`에 "담당자, 서버 주소, 일정은 wiki에 쓰지 말 것"처럼 적는다. 강제는 아니다.
- **해시는 정리한 뒤의 내용으로 비교한다.** 같은 예제에서 줄 번호, IP, 페이지 번호만 바뀐 문서는 정리 후 해시가 같았다. 의미 없는 수정 때문에 다시 컴파일하거나 재확인하는 일이 줄어든다.
- **정리 규칙을 바꾸면** 영향을 받는 문서가 다시 컴파일된다. 규칙은 전체 변환 전에 확정한다.
- **큰 HLD는 복사할 때 장별로 나눈다.** 기본 설정은 문서 하나에서 개념을 3~8개 정도만 뽑도록 요청하므로, 큰 문서는 내용이 많이 빠질 수 있다. 파일명에는 장 번호 대신 제목을 쓰고, 원본이 삭제되면 나눈 파일을 모두 지운다.

### 12.9 변환 결과 검증

llmwiki의 검증 기능은 **형식과 출처 오류**를 잡는 데 쓸 만하다. 내용이 빠졌거나 잘못 합쳐졌는지는 직접 만든 검사로 보완한다. 아래는 문서와 코드로 확인한 내용이며 실행해 보지는 않았다.

| 기능 | 확인하는 것 | LLM 비용 |
|---|---|---|
| `lint` | 깨진 링크와 출처, 빈 페이지, 원본이 바뀌었거나 사라진 페이지, 같은 제목의 중복 | 없음 |
| `eval` | 품질 점수, 출처가 있는 문단 비율, 인용된 원본 비율, 이전 실행과의 차이 | 없음 |
| `eval --suite full` | 표본을 뽑아 원문이 내용을 뒷받침하는지 LLM이 0~2점으로 평가 | 있음 |
| `compile --review` | 바로 반영하지 않고 후보로 보류 | 컴파일 비용 |

`.llmwiki/eval/thresholds.yaml`에 기준을 정하면 `eval`이 기준 미달을 실패로 처리한다.

직접 추가할 검사:

| 잡지 못하는 문제 | 추가할 검사 |
|---|---|
| 원문의 중요한 내용이 빠짐 | 원문의 NV, 함수명, 메시지 이름 중 wiki에 없는 것을 목록으로 표시 |
| 원문에 없는 이름을 지어냄 | wiki의 식별자가 원문에 있는지 확인 |
| Y와 Z의 동작이 한 페이지에 섞임 | 적용 범위가 다른 원본을 함께 쓴 페이지 표시 |
| 제목만 다른 중복 (`TX 전력`, `TX power`) | 용어 사전으로 바꾼 뒤 비교 |
| 본문이 400줄을 넘거나 끝이 잘림 | 머리말과 `## Sources`를 뺀 줄 수를 세고, 마지막 문장과 코드 블록이 닫혔는지 확인 |

- 식별자 검사는 검색용 식별자 표(15.3)를 그대로 쓴다. wiki는 요약이므로 빠진 이름이 모두 오류는 아니다. 많이 빠진 페이지부터 확인한다.
- 출처의 줄 번호는 raw가 아니라 정리된 `sources/` 기준이다. 사람에게는 raw 문서 링크와 장 제목을 보여 준다.

문서가 많을 때의 순서:

1. **20개:** 정리 규칙을 고치고, 결과 페이지를 모두 직접 읽는다.
2. **100개:** lint와 추가 검사를 돌리고, 문제 페이지와 무작위 20개를 읽는다.
3. **전체:** 문제가 표시된 페이지와 소량의 표본만 읽는다.

실패한 문서는 다음 실행 때 다시 시도하고, 성공한 문서는 건너뛴다. 문서가 아주 많으면 100개 단위로 나눠 이어서 실행하는 기능(batch compile)도 있다.

## 13. 분류 체계와 branch, feature 관리

이 장의 기능은 llm-wiki-compiler에 없으므로 직접 만든 스크립트가 맡는다. feature, 파일, NV 이름은 모두 예시다.

### 13.1 원칙

- **raw 문서는 수정하지 않는다.** 사람이 추가하는 정보는 `meta/` 폴더의 별도 파일에 적고 Git으로 관리한다.
- **branch마다 wiki를 복사하지 않는다.** 공통 페이지에 적용 범위를 연결한다.
- **적용 범위의 기준은 `features.yaml`이다.** LLM이 쓴 본문을 기준으로 삼지 않는다.
- **branch별 feature 목록은 자동 생성한다.** 사람이 branch마다 따로 작성하지 않는다.
- **모르는 것은 `unknown`으로 둔다.** "전체 branch 적용"으로 간주하지 않는다.

| 파일 (`meta/`) | 내용 | 관리 |
|---|---|---|
| `taxonomy.yaml` | index의 분류 체계 (wiki 뼈대) | LLM 제안, 사람 승인 |
| `page-modules.yaml` | 페이지 → 모듈, feature | LLM. 사람은 틀린 것만 고침 |
| `module-map.yaml` | 소스 경로 → 모듈 | 사람 |
| `features.yaml` | 개발 branch 순서, 고객사 branch 대응, feature별 적용 범위, 문서, 대체 관계, 대표 함수, NV | LLM 초안, 사람 확정 |
| `feature-checks/*.yaml` | 리뷰할 feature의 요구사항 (14.5) | LLM 초안, 사람 확인 |

### 13.2 새 분류(폴더) 추가

wiki 페이지는 한 폴더에 평평하게 있고, 기존 뼈대는 index의 분류 체계로 쓴다. 분류를 추가하거나 이름을 바꿔도 페이지를 옮기지 않고 index만 다시 생성한다.

```yaml
# taxonomy.yaml
CP:
  overall: [sw-architecture, abbreviation]
  layers: [HIU, NAS, RRC, L2, L1/TX, L1/RX, L1/front, L1/controller, L1/dual-SIM, Phy, RF]
  cross-cutting: [소모전류, deadlock, crash]
  features: []
```

```text
new page --> fits existing category? --yes--> assign
                     |
                     no
                     v
               _unclassified --> LLM proposes category --> human approves
                                                                |
                                          taxonomy.yaml + rebuild index
```

- 기존 분류를 우선 사용하고, 맞지 않으면 `_unclassified`에 둔다.
- 비슷한 페이지가 3개 이상 모이면 새 분류를 제안한다.
- LLM이 거치는 index는 3단계를 유지한다. (15.1)
- LLM이 승인 없이 분류를 만들지 않는다. `power`, `소모전류`처럼 같은 뜻의 분류가 늘어나기 때문이다.

### 13.3 branch 전제

- 개발 branch는 X → Y → Z처럼 순서대로 이어진다. 보통 branch 하나가 chipset 하나에 해당하고, 그 branch에서 여러 고객사 branch가 나온다.
- 기능은 개발 branch에 먼저 적용되고, 고객사 branch에서는 NV 등으로 켜고 끈다.
- 따라서 wiki에서는 **개발 branch에 해당 feature의 코드가 구현되어 있는지**까지만 관리한다. 고객사 branch별 기능 차이는 다루지 않는다. 단, 로그 분석에서 코드를 볼 때는 실제 빌드된 고객사 커밋을 사용한다. (14.7)

```yaml
# features.yaml
branches:
  order: [X, Y, Z]
  customer: {customer-a-y: Y}     # 고객사 branch -> 개발 branch
```

### 13.4 feature 적용 범위

```yaml
# features.yaml
features:
  feature-A:
    from: X
    until: Y                    # Y까지 포함
    modules: [L1/TX]
    docs: [hld-srs-data/feat-a-hld.md]
    functions: [feat_a_init]    # 대표 함수. 파일 경로는 적지 않음 (14.3)
    nv: [NV_FEAT_A_ENABLE]
  feature-B:
    from: Z                     # until이 없으면 계속 지원
    replaces: feature-A
    modules: [L1/TX]
    functions: [feat_b_init]
    nv: [NV_FEAT_B_ENABLE]
```

```text
branch      X ------------ Y ------------ Z ------>
feature-A   [==============]
                           \--replaced by--+
feature-B                                  [======>
```

| 상황 | 기록 방법 | wiki 페이지 |
|---|---|---|
| 기능이 없어짐 | `until`만 기록 | 유지하고 "Y까지 지원" 표시 |
| 다른 기능으로 바뀜 (A → B) | A에 `until`, B에 `replaces` | 각각 두고 서로 링크 |
| 내부 refactoring, 동작은 같음 | 같은 feature. 함수 이름이 바뀌면 `functions`에 추가 (14.4) | 한 페이지 유지 |
| refactoring하면서 동작도 바뀜 | 새 feature로 나누고 `replaces` 연결 | 별도 페이지 |

- 나누는 기준은 **시나리오나 동작 설명이 달라지는가**이다.
- 없어진 기능의 페이지도 삭제하지 않는다. 이전 branch를 쓰는 고객사의 이슈 분석에 필요하다.
- feature의 단위는 HLD나 JIRA에서 이름을 붙여 부르는 기능 정도로 잡는다.

### 13.5 구현 여부 자동 확인

> 1차 버전에는 넣지 않는다. feature가 많아져 `from`, `until`을 직접 관리하기 어려울 때 추가한다.

스크립트가 `functions`에 적힌 함수를 각 개발 branch에서 찾아 기록과 비교한다. 이름이 여러 개면 하나라도 있으면 구현된 것으로 본다.

| 결과 | 처리 |
|---|---|
| 기록과 코드가 일치 | 통과 |
| 지원으로 기록됐지만 코드가 없음 | 제거 또는 이동 가능성, 사람이 확인 |
| `until` 이후에도 코드가 남아 있음 | 안 쓰는 잔여 코드인지 사람이 확인 |

새 개발 branch가 생기면 `branches.order`에 추가하고 이 검사를 실행해 사라지거나 옮겨진 기능의 후보를 찾는다. 새로 생긴 기능은 이 검사로 알 수 없으므로 HLD나 JIRA에서 찾아 등록한다.

컴파일 옵션으로 빌드에서 빠진 코드는 이 검사로 구분할 수 없다. 이런 feature는 해당 branch의 빌드 설정도 확인한다.

### 13.6 branch별 feature 목록 (자동 생성)

```text
features.yaml  (the only file people edit)
      |
      |  script
      v
 +-- feature matrix          all branches at a glance
 +-- feature list per branch
 +-- diff between branches   what changed from Y to Z
```

| Feature | 모듈 | X | Y | Z | 비고 |
|---|---|---|---|---|---|
| feature-A | L1/TX | O | O | - | feature-B로 대체 |
| feature-B | L1/TX | - | - | O | feature-A를 대체 |
| feature-C | RRC | O | O | O | |
| feature-D | NAS | O | ? | ? | 코드 확인 필요 |

- 전체 표는 `CP/features/index.md`에 스크립트로 생성한다.
- branch 간 차이 목록은 새 chipset에서 생긴 문제를 분석할 때 "이전 branch와 무엇이 달라졌나"의 출발점이 된다.

처음 목록을 만드는 순서:

1. HLD와 SRS 제목, JIRA의 Epic이나 feature 항목, 코드의 feature용 NV와 컴파일 옵션에서 후보를 모은다. 사내에 chipset별 feature 목록이나 release note가 있으면 먼저 쓴다.
2. LLM이 같은 기능의 다른 이름을 묶고, 모듈과 대표 함수의 초안을 만든다.
3. 코드 검사로 branch별 지원 여부를 채운다.
4. 사람이 이름, 대체 관계, `?` 항목을 확인한다.

`L1/TX`의 주요 feature 10개 정도로 시작해 결과를 확인한 뒤 넓힌다.

### 13.7 raw를 바꾸지 않고 적용 범위 추가

대부분의 문서에는 branch 정보가 없다. 사람이 나중에 추가할 때는 `meta/`에 적고, raw를 `sources/`로 복사하는 스크립트가 머리말을 붙인다.

```text
raw-data/            meta/  (human-edited, in Git)
 (never edited)       features.yaml (docs)
      |                     |
      +----------+----------+
                 v
        copy script: cleans, adds a scope header
                 v
        sources/  (generated copy, never edited by hand)
                 v
        llmwiki compile
```

`sources/`의 복사본에 붙는 머리말 예시:

```text
> 적용 범위: branch X ~ Y / 관련 feature: feature-A
(이하 정리한 raw 본문. 다이어그램이 있으면 풀어 쓴 텍스트를 뒤에 추가)
```

- branch 정보는 문서보다 **feature에 한 번만** 적는다. `features.yaml`의 `docs`에 문서를 연결하면 그 feature의 범위가 머리말에 들어간다.
- 연결된 문서가 삭제되면 목록으로 알린다.
- `manual-data`는 사람이 직접 쓰는 문서이므로 문서 안에 바로 적어도 된다.
- 머리말이 바뀌면 관련 페이지가 다시 생성된다. 머리말에는 적용 범위와 feature 이름만 넣는다.

사람이 처음부터 채우지 않도록 LLM과 스크립트가 초안을 만든다.

| 단서 | 신뢰도 | 활용 |
|---|---|---|
| 문서에 나온 함수나 파일이 있는 branch | 높음 | 자동 제안 |
| 연결된 JIRA 이슈의 수정 버전, 커밋 | 높음 | 자동 제안 |
| Confluence 라벨, 상위 페이지 이름 | 중간 | 자동 제안 |
| 문서 작성일 | 낮음 | 참고만 |

모든 문서를 채우려 하지 말고, branch마다 동작이 다른 feature부터 채운다.

### 13.8 같은 페이지로 섞이는 문제

Y용 HLD와 Z용 HLD를 함께 넣으면 llm-wiki-compiler가 서로 다른 동작을 한 페이지로 합칠 수 있다.

1. 13.7의 머리말로 적용 범위를 알려 준다.
2. `wiki-rules.md`에 "적용 범위가 다른 내용은 합치지 말고 페이지를 나눌 것"을 넣는다.
3. 지침은 강제가 아니므로 12.7의 1단계에서 시험한다. 계속 섞이면 branch별로 다른 문서만 별도 프로젝트로 나눠 컴파일한다.

같은 기능의 동작이 branch마다 다르면 공통 페이지에 **차이만 적은 페이지**를 더한다. (예: `TX power control - Z 이후`)

### 13.9 조회와 로그 분석

```text
customer log --> base branch = Y --> feature-A implemented (NV_FEAT_A_ENABLE)
                                             |
                                             v
                          check NV value in log --> off: feature not active
                                             |
                                             v
                          similar issues: feature-A first,
                          feature-B shown as "replacement, code differs"
```

- **구현됨과 켜져 있음을 구분한다.** wiki에는 NV 이름까지만 기록하고, 고객사별 설정값은 로그나 설정 파일에서 확인한다.
- **유사 이슈 검색에서는 다른 branch의 결과를 숨기지 않고 표시만 한다.** "Z에서는 수정됐지만 Y에는 반영되지 않음"이 root cause의 단서일 수 있다.
- 해당 빌드에 수정이 들어 있는지는 skill이 코드로 확인한다. cherry-pick하면 커밋 해시가 달라진다.
- `replaces`로 연결된 이전 feature의 이슈도 참고 자료로 함께 찾는다.
- 로그에서 feature가 정상 동작했는지 판정하는 방법은 14.7에서 설명한다.

## 14. 코드 연결과 feature 리뷰

완성된 feature가 문서대로 구현됐는지 리뷰하고, 로그에서 정상 동작했는지 확인하기 위한 설계다. feature, 파일, 로그 이름은 모두 예시다.

### 14.1 feature를 두는 위치

`features/`를 `layers/`와 같은 단계에 별도로 두고, layer 쪽에는 태그(`page-modules.yaml`)로 연결한다.

| 방법 | 판단 |
|---|---|
| layer 안에 태그만 | 부족함. 여러 layer에 걸친 feature의 문서, PR, 로그 기준을 모아 둘 곳이 없음 |
| `overall` 안 | 맞지 않음. `overall`은 잘 바뀌지 않는 전체 구조용인데, feature는 수가 많고 branch마다 달라짐 |
| **별도 `features/` + 태그** | **채택** |

```text
CP/
+-- overall/
+-- layers/L1/TX/  <---- link ----+
+-- layers/RRC/    <---- link ----+
+-- cross-cutting/                |
+-- features/                     |
    +-- feature-A  ---------------+
```

- feature는 모듈별로 쪼개지 않고 하나로 둔다. feature 페이지에서 관련 모듈 페이지를 링크한다.
- feature 페이지는 `features.yaml`과 확인 항목(14.5)으로 자동 생성하고, 설명 본문은 wiki 페이지를 링크한다.

### 14.2 MCP로 코드를 제공하는 경우

> **1차 버전에는 넣지 않는다.** 로그 분석과 리뷰 skill은 git으로 코드를 직접 읽고, MCP는 `get_module`로 모듈의 폴더 범위만 알려 준다. 아래는 코드 저장소에 접근할 수 없는 사용자에게 제공해야 할 때의 설계다.

사용자에게는 서버의 폴더 위치가 아니라 **저장소, 커밋, 상대 경로**로 답한다.

```text
user / LLM
    |   log text + build version or branch
    v
MCP server ----------------------------------------+
    |  1. version --> commit                       |
    |  2. find the code in that commit             |
    |     (server-side Git mirror, code index)     |
    +----------------------------------------------+
    |
    v
repo + commit + relative path + line + code snippet + GitHub link
```

| 구성 | 역할 |
|---|---|
| 서버의 Git 복제본 (mirror) | 모든 branch의 코드 검색과 읽기. `git grep <문자열> <커밋>`, `git show <커밋>:<경로>`를 쓰므로 worktree가 필요 없음 |
| 서버의 worktree | 호출 관계가 필요할 때만 사용. codebase-memory-mcp가 폴더를 index하므로 branch별 폴더가 있어야 함 |
| GitHub | 원본과 링크. 코드 검색은 기본 branch만 지원해 X, Y, Z를 모두 검색할 수 없음 |
| Perforce | L1 코드의 일부가 있음. `git p4`로 서버의 Git 저장소로 변환하면 같은 방법으로 조회할 수 있음 |

- **지식은 한 벌, 코드는 branch마다 따로** 본다. wiki는 복사하지 않고, 코드는 해당 커밋에서 찾는다.
- codebase-memory-mcp는 로컬 실행(stdio) 방식이다. 팀에 제공하려면 우리 MCP가 서버 안에서 호출해 결과를 전달한다. 문서상 worktree는 기본적으로 각각 별도 프로젝트로 index된다.
- 기준 branch를 알 수 없으면 추측하지 않고 사용자에게 묻는다.
- 사용자별 코드 접근 권한이 다르면, MCP가 권한 없는 코드를 보여 주지 않도록 막는다.

### 14.3 경로 관리

**잘 바뀌지 않는 것만 적고, 정확한 경로는 조회할 때 찾는다.** 경로의 버전별 이력은 Git에 이미 있으므로 따로 관리하지 않는다.

| 정보 | 관리 방법 |
|---|---|
| 모듈의 폴더 범위 (`l1/tx/**`) | `module-map.yaml`에 기록 |
| feature의 대표 함수, NV 이름 | `features.yaml`에 기록 |
| 파일 경로, 줄 번호 | 기록하지 않음. 해당 커밋에서 검색 |
| 과거 경로 | 기록하지 않음. Git에서 조회 |

- 같은 이름의 함수가 여러 곳에 있으면 feature의 모듈 폴더로 범위를 좁힌다.
- 과거 JIRA와 커밋은 **그 커밋 당시의 경로로 모듈을 판정해 모듈 이름으로 저장**한다. 경로가 바뀐 뒤에도 같은 모듈의 옛 이슈를 찾을 수 있다.

### 14.4 refactoring 대응

| 변경 | 처리 |
|---|---|
| 모듈 폴더 안에서 파일 이동 | 할 일 없음 |
| 모듈 폴더 자체가 변경 | `module-map.yaml`에 새 경로 추가 |
| 함수 이름 변경 | `features.yaml`의 `functions`에 새 이름 추가 |
| 동작까지 변경 | 새 feature로 나눔 (13.4) |

모듈 폴더가 바뀐 경우에만 적용 범위를 적는다.

```yaml
# module-map.yaml
L1/TX:
  paths:
    - {path: "l1/tx/**", until: Y}
    - {path: "phy_ctrl/tx/**", from: Z}
```

스크립트가 branch마다 **어느 모듈에도 속하지 않는 파일**과 **찾을 수 없는 함수**를 알려 주고, 사람은 그 목록만 고친다.

### 14.5 feature별 확인 항목

wiki는 여러 원본을 정리한 것이라 요구사항이 빠지거나 바뀔 수 있으므로, wiki만으로 문서대로 구현됐는지 판단하지 않는다. HLD/SRS **원문**에서 LLM이 확인 항목을 뽑고 사람이 승인한다. 이 항목을 리뷰와 로그 분석에 함께 쓴다. 모든 feature에 만들지 않고 리뷰할 feature가 정해질 때 그 feature만 만든다.

```yaml
# meta/feature-checks/feature-A.yaml
- id: A-01
  requirement: 온도가 기준을 넘으면 TX power를 제한한다
  source: hld-srs-data/feat-a-hld.md#온도 제한
  log: FEAT_A limit applied        # 있으면 적음
```

```text
HLD / SRS --> check items (human approved)
                   |
        +----------+-----------+
        v                      v
 feature review           log analysis
 docs vs code             expected vs actual log
```

- branch마다 요구사항이나 로그 문구가 다르면 항목을 나누고 해당 branch를 적는다.
- 문서에 시퀀스 다이어그램이 있으면 메시지 순서를 기대 로그의 초안으로 쓴다. (15.6)

### 14.6 feature 리뷰

리뷰 skill이 따로 있고, **PR과 코드는 skill이 git으로** 본다. MCP는 feature 지식만 준다.

1. `get_feature`로 확인 항목 전체를 받고, `get_page`로 HLD/SRS 원문을 읽는다.
2. PR마다 관련 시나리오와 맞는지 본다.
3. 항목마다 **해당 branch의 최종 코드**와 대조한다. 결과를 `구현됨 / 일부 / 없음 / 판단 불가`로 나누고 코드 위치를 근거로 붙인다.
4. 반대로 **PR에는 있지만 문서에 없는 동작**도 찾는다.

가상의 요구사항 8개와 PR 10개로 시험했을 때, PR만 보면 7개가 구현된 것처럼 보였지만 최종 코드에는 3개만 있었다. 뒤의 PR이 앞의 구현을 지우거나, merge되지 않은 PR이 있었기 때문이다. 그래서 2와 3을 모두 한다.

- **요구사항은 검색으로 가져오지 않는다.** 상위 몇 개만 보면 빠진 구현을 찾을 수 없으므로 전체를 준다.
- 확인 항목에서 빠진 요구사항이 있을 수 있으므로 원문을 함께 읽는다. 확인 항목이 하나도 없는 장은 wiki 생성 때 미리 찾아 표시한다.
- 목록에 없는 PR은 feature의 JIRA 키로 git에서 찾는다.
- 문서와 코드가 다르다고 모두 코드 문제는 아니다. 문서가 오래됐을 수도 있으므로 최종 판단은 사람이 한다.

### 14.7 로그로 feature 동작 확인

이 순서는 이슈 분석 skill이 실행한다. (14.8)

1. 로그의 빌드 버전으로 커밋을 찾는다. 모르면 개발 branch를 기준으로 하고, 정확한 버전이 아니라고 표시한다.
2. 그 커밋에서 로그 문구를 검색해 파일과 줄을 찾는다.
3. `module-map.yaml`로 모듈을 찾고 관련 feature, wiki, 과거 사례(16장)를 가져온다.
4. 확인 항목과 로그를 아래 순서로 비교한다.

```text
implemented in branch? --> NV on? --> trigger seen? --> pass / fail log?
```

| 결과 | 의미 |
|---|---|
| 정상 | 시작 조건과 성공 로그가 모두 있음 |
| 이상 | 실패 로그가 있거나, 시작 후 성공 로그가 없음 |
| 실행 안 됨 | NV가 꺼져 있거나 시작 조건이 발생하지 않음 |
| 판단 불가 | 로그 레벨이 낮거나 해당 구간의 로그가 없음 |

- **로그가 없는 것을 곧바로 실패로 판정하지 않는다.**
- 고객사 branch의 로그는 개발 branch가 아니라 **실제 빌드된 고객사 커밋의 코드**로 분석한다. feature 목록만 개발 branch 기준으로 본다.

### 14.8 이슈 분석 skill과 MCP의 역할

이슈 분석 skill은 별도로 있고, 필요한 지식을 MCP에서 가져온다.

```text
issue analysis skill                      MCP
--------------------                      ---
classify issue
find scenario in log      <-- search ---  wiki, sequence text
analyze each step         <-- search ---  up to 5 pages per sub agent
analyze code (git)        <-- module ---  folder range of the module
draft conclusion
check similar issues      <-- cases ----  cause, solution, fix PR
final conclusion          --- save ---->  log_analyses
person corrects           --- save ---->  same id, with correction (16.5)
```

- 로그의 `22 ms`와 코드의 `%d ms`는 그대로 찾으면 맞지 않는다. skill이 변하는 값을 빼고 찾는다.
- 유사 이슈는 로그와 코드를 분석한 뒤, 결론을 내기 전에 찾는다. (16.4)
- **수정이 들어간 빌드인지는 skill이 코드로 확인한다.** 수정이 들어 있는데 같은 증상이면 재발이나 다른 원인이다.
- 로그 파일은 MCP로 보내지 않는다. skill이 필요한 줄만 골라 검색어로 보낸다.
- 단계별 로그를 자주 못 찾으면 시나리오 파일을 추가한다. 처음에는 wiki와 시퀀스 다이어그램 텍스트(15.6)를 쓴다.

### 14.9 시작 방법

최근 완료된 feature 1~2개로 먼저 해 본다. 문서, PR, 정상 로그가 남아 있어 결과를 검증하기 쉽다. 모든 feature에 확인 항목을 한꺼번에 만들지 않는다.

## 15. 검색 설계

자료가 늘어도 필요한 페이지를 찾기 위한 index 깊이, 키워드 검색, 결과를 합치는 기준, 다이어그램 처리 방법이다.

### 15.1 index 깊이

문제는 폴더 깊이보다 **LLM이 index를 읽고 갈 곳을 고르는 횟수**다. 예를 들어 한 번에 90%씩 맞게 고른다면 4번 뒤에는 약 66%만 맞는다. 중간 단계를 합치고, 한 index에 더 많은 항목을 보여 준다.

```text
before (4 steps): CP --> layers --> L1 --> TX --> page

after (3 steps):  CP index  (overall, HIU, NAS ... L1, cross-cutting, features)
                    --> L1 index  (TX, RX, front, controller ...)
                          --> TX index --> page
```

- `layers`는 따로 여는 index로 두지 않고 CP index 안의 제목으로만 둔다. 폴더 구조는 그대로 두어도 된다.
- L1 질문임을 알면 L1 index에서 시작한다. L1만 다루는 동안에는 2단계다.
- index마다 30개씩이면 3단계로 27,000페이지까지 담을 수 있다.
- 한 index의 페이지가 많아지면 먼저 소제목으로 묶고, 50개를 넘을 때쯤 나눈다. (50개는 임의로 정한 시작값)

### 15.2 index와 검색의 역할

LLM wiki를 제안한 Karpathy의 글은 index 방식이 원본 약 100개, 페이지 수백 개 정도까지 잘 되고, 더 커지면 검색이 필요하다고 설명한다. 로그 분석에서는 에러 코드나 함수명이 요약에서 빠지기 쉬우므로 규모가 작아도 검색이 필요하다.

| 방법 | 잘하는 것 | 시점 |
|---|---|---|
| index | 전체 구조 파악, 검색 범위 좁히기 | 처음부터 |
| 키워드 검색 (wiki + 원문) | 에러 코드, 함수명, NV, 약어 | **처음부터** |
| 의미 검색 | "전류가 많이 나와요" → 소모전류 문서 | 표현이 달라 못 찾는 질문이 쌓이면 |

llmwiki의 자체 검색에는 기대지 않는다. 코드를 보면 질의용 키워드 점수 계산이 영문과 숫자만 인식해 한글을 무시한다.

### 15.3 키워드 검색 방식

SQLite 전문 검색(FTS5)을 작은 예제로 시험한 결과:

| 검색어 | 기본 방식 (unicode61) | 3글자 단위 (trigram) |
|---|---|---|
| `NV_FEAT_A_ENABLE`, `0x1A03` | 찾음 | 찾음 |
| `소모전류` (본문은 "소모전류가") | **못 찾음** | 찾음 |
| `전류` (두 글자) | 일부만 찾음 | **못 찾음** |
| `송신전력` (본문은 "송신 전력") | 못 찾음 | 못 찾음 |

하나로는 부족하므로 세 가지를 함께 쓴다.

```text
question or log
   |
   +-- (1) identifiers: NV, function, error code --> exact match table
   +-- (2) other words, 3+ chars ----------------> trigram search
   +-- (3) 2-char Korean words ------------------> LIKE search
   |
   +-- before (2), (3): the skill tries other wordings (송신전력 = 송신 전력 = TX power)
```

- **식별자 표:** 문서를 저장할 때 NV, 함수명, 에러 코드를 정규식으로 뽑아 둔다. 로그 분석에서 가장 중요하고, 본문 검색보다 훨씬 빠르다. (18.8)
- **본문 검색:** wiki와 원문을 모두 찾고, 제목에 있는 단어에 더 높은 점수를 준다.
- **원문 검색 대상은 `sources/`의 복사본**이다. raw에서 불필요한 내용을 빼고(12.8) 다이어그램 변환 텍스트(15.6)를 더한 것이다. raw와 중복해서 색인하지 않고, 적용 범위 머리말은 제외한다.
- **다른 표현:** 약어와 띄어쓰기 차이는 skill이 `abbreviation` 문서를 참고해 표현을 바꿔 다시 검색한다. 용어 사전은 못 찾는 질문이 쌓이면 추가한다.

### 15.4 index와 키워드 결과의 순서

MCP는 두 결과를 합쳐 판단하지 않는다. `browse_index`와 `search`를 따로 제공하고, skill이 필요한 것을 고른다.

`search`의 순서는 단순하게 정한다.

1. 식별자(NV, 함수명, 에러 코드)가 정확히 맞는 것
2. 나머지는 검색 점수순

`module`을 지정하면 그 모듈만 찾는다. 결과가 적거나 원인이 다른 모듈일 수 있으면 skill이 모듈 없이 다시 찾는다. index가 고른 범위만 찾으면 index가 틀렸을 때 알 수 없기 때문이다.

처음에는 index 범위 안팎을 5단계로 나눠 합치는 방식을 검토했지만, MCP가 복잡해져서 넣지 않았다.

### 15.5 답에 쓰기 전 확인

판단은 skill이 하고, MCP는 판단에 필요한 정보를 함께 준다.

```yaml
page: tx-power-control
section: 온도 제한
module: L1/TX
branch: 적용            # 적용 / 다른 branch / 모름
source: hld-srs-data/feat-a-hld.md
```

- 기준 branch에 적용되지 않는 결과도 숨기지 않고 표시만 한다.
- wiki와 원문이 다르면 **원문을 따른다.** 원문끼리 다르면 둘 다 보여 준다.
- 질문에 답이 되는 내용이 없으면 "찾지 못함"으로 답한다.

#### 결과를 주는 양

페이지는 본문이 최대 400줄이다. (12.6) `search`는 맞는 절만 주고, 전체는 skill이 `get_page`로 요청한다. 로그 분석에서는 sub agent마다 context가 따로 있으므로 **agent 하나가 읽는 양**으로 계산한다.

| 방식 | agent 하나가 읽는 본문 |
|---|---|
| **1위는 전체, 2~5위는 맞는 절만 (skill의 기본)** | 최대 약 640줄 |
| 상위 5개를 통째로 | 최대 2,000줄 |

- 640줄은 절 하나를 30줄, 페이지당 2개로 가정한 값이다.
- 머리말(YAML)은 그대로 주지 않고 위의 항목만 준다.
- sub agent는 읽은 내용을 그대로 넘기지 않고 결론, 근거 로그, 코드 위치, 참고한 페이지 이름만 main agent에 전달한다.

### 15.6 다이어그램 코드 처리 (PlantUML, mermaid)

메시지 이름은 코드 그대로도 검색된다. 하지만 `participant "L1 Controller" as C`처럼 별칭을 쓰면 "누가 누구에게 보냈는지"는 찾지 못한다. raw는 그대로 두고, `sources/`로 복사할 때 **풀어 쓴 텍스트를 함께 넣는다.**

```text
raw-data (unchanged)
     |
     |  copy script: find diagram block --> convert to text
     v
sources/ = cleaned text + diagram code + converted text
     |
     +--> llmwiki compile
     +--> keyword search
```

간단한 PlantUML 시퀀스를 변환한 예시:

```text
1. L1 Controller -> TX: TX_CONFIG_REQ
2. TX -> RF: RF_ON_REQ
3. RF -> TX: RF_ON_CNF
[alt] PA not ready
4. TX -> L1 Controller: TX_CONFIG_REJ (cause=PA)
[else]
5. TX -> L1 Controller: TX_CONFIG_CNF
[end]
```

| 문제 | 처리 |
|---|---|
| 별칭 때문에 모듈 이름으로 못 찾음 | 실제 이름으로 바꾼 텍스트를 추가 |
| 문서를 나눌 때 다이어그램 중간이 잘림 | 통째로 유지. 길면 `alt`, `group` 단위로 나누고 이름 선언을 반복 |
| 색상, 정렬 같은 꾸밈 코드가 검색에 걸림 | `skinparam`, `style` 등은 검색 대상에서 제외 |
| wiki로 정리하면서 순서와 예외 경로가 빠짐 | 핵심 흐름만 적고 원본 다이어그램을 링크 |

- 시퀀스와 상태 다이어그램은 LLM 없이 스크립트로 변환한다. 순서나 이름을 지어낼 위험이 없다. 시험한 것은 간단한 시퀀스뿐이므로 실제 문서의 문법에 맞춰 보완한다.
- 변환하지 못한 다이어그램은 코드를 그대로 두고 목록으로 남긴다. 필요한 것만 LLM이 설명을 만들고 사람이 확인한다.
- 다이어그램의 제목과 앞뒤 설명을 함께 저장한다. 어떤 상황의 흐름인지 알려 주는 단서다.
- draw.io 같은 그림은 검색되지 않으므로 별도로 설명을 만든다.

프로토콜 시퀀스는 정상일 때 나와야 할 메시지 순서이므로, 14.5의 확인 항목 초안으로도 쓴다. 메시지 이름과 로그 문구가 다르면 둘을 연결하는 표가 필요하다.

```text
expected:  TX_CONFIG_REQ --> RF_ON_REQ --> RF_ON_CNF --> TX_CONFIG_CNF
log:       TX_CONFIG_REQ --> RF_ON_REQ --> (no RF_ON_CNF)
                                             ^ check here first
```

### 15.7 OpenViking 검토

폴더 구조, 단계별 요약, 검색을 합친 도구다. 공식 문서만 확인했고 실행해 보지는 않았다.

| 항목 | 확인한 내용 (2026-12-24) |
|---|---|
| 규모 | GitHub star 약 4.4만, 2026년 1월 시작, 개발 활발 |
| 장점 | 폴더별 자동 요약, 폴더 범위 안에서 의미 검색, 정규식 검색, 접근 권한 |
| 라이선스 | 서버는 AGPL-3.0. 사내 검토 필요 |
| 키워드 순위 검색 (BM25) | VikingDB(Volcengine/BytePlus)를 써야 가능. 로컬에서는 정규식 검색으로 대신함 |
| wiki 생성 | 가능. 삭제 반영이 LLM 지침에 의존하며, 공유 페이지에서 원본 하나만 지운 경우의 규칙은 찾지 못함 |

- **지금 구조를 대체하지 않는다.** branch, feature, JIRA 연결은 어차피 직접 만들어야 하고, 삭제 반영은 llmwiki 쪽이 더 명확하다.
- AGPL이 허용되면 의미 검색을 붙일 때 후보로 비교한다.
- OpenViking도 폴더를 단계별로 내려가며 찾는 방식을 더 이상 쓰지 않고, 경로로 범위를 제한해 한 번에 검색한다. 15.4의 방향과 같다.

### 15.8 검증

실제 L1 질문 30개와 정답 페이지를 준비해 **index만, 키워드만, 둘을 합친 것**을 비교한다. 합쳤을 때 정답이 상위 5개에 더 자주 들어오는지 확인하고 순위 기준을 조정한다. 정답이 있어도 맞는 절이 결과에 빠졌는지 함께 본다. 표현이 달라서 못 찾는 질문이 많으면 의미 검색을 추가한다.

## 16. 이슈 지식 저장 (JIRA, PR, 로그 분석)

이미 결론이 난 이슈를 문제, 원인, 해결책으로 정리해 SQL DB에 저장하는 설계다. **사람의 승인 없이** 쌓는다. 테이블 정의는 [plan 문서](sw-지식베이스-mcp-plan.md) 7장에 있다.

### 16.1 저장 위치

| 내용 | 위치 | 이유 |
|---|---|---|
| 개별 사례 | SQL DB (`cases`) | 건수가 많고 모듈, 파일, 로그 문구로 찾아야 함 |
| 일반 지식 | `raw-data/llm-notes/` → wiki | 다른 이슈에서도 읽고 찾아야 함 |

### 16.2 입력별 처리

| 입력 | 처리 |
|---|---|
| JIRA 완료 + merge된 PR | 사례로 저장 |
| JIRA 완료 + Duplicate | 원래 사례에 연결하고 증상과 로그를 추가. 같은 원인의 다른 증상이 쌓여 더 잘 찾게 됨 |
| JIRA 완료, 둘 다 아님 | 저장하지 않음. PR 없이 NV나 설정만 바꿔 해결한 이슈도 여기에 해당 |
| PR merge, JIRA 없음 | PR 설명에 원인이 적힌 버그 수정만 저장 |
| 로그 분석 + 사람의 정정 | 정정 내용을 저장 (16.5) |
| 로그 분석, 정정 없음 | 기록만 함 |
| JIRA reopen, PR revert | 사례를 검색에서 뺌. 다시 완료되면 새로 저장 |

- JIRA와 PR은 사람이 이미 완결한 내용이므로 다시 확인받지 않는다.
- **적혀 있지 않은 원인은 지어내지 않고 비워 둔다.** diff는 무엇을 바꿨는지만 보여 주고 왜 바꿨는지는 알려 주지 않는다.
- 같은 이슈에서 내용이 다르면 JIRA와 PR을 따른다.
- 고친 뒤 같은 문제가 다시 생긴 이슈는 Duplicate로 닫히지 않으므로 새 사례가 된다.

어떤 입력이 먼저 와도 사실만 저장한 뒤 이슈 단위로 다시 확인한다. 가상 데이터로 JIRA, PR, 정정, Duplicate의 도착 순서 24가지를 각각 두 번씩 넣어 시험했고, 모두 같은 결과가 나왔다. reopen과 revert도 기대대로 동작했다.

### 16.3 테이블을 줄인 이유

처음에는 16개 테이블로 설계했다. signature 후보와 확정 여부, branch별 수정 상태, test 결과, 승인 상태를 각각 테이블로 두었지만 대부분 사람이 채우거나 확인해야 했다. 무인으로 쌓을 수 있도록 9개로 줄였다. 검색 색인 2개는 따로 있다.

| 뺀 것 | 대신하는 방법 |
|---|---|
| 승인 상태, 필수 항목 조건 | 결론이 난 입력만 저장 |
| signature 선택과 확정 | 로그 문구를 그대로 저장하고 검색 |
| branch별 수정 여부 | skill이 해당 빌드의 코드로 확인. 개발 branch 단위로 기록하면 cherry-pick된 고객사 빌드를 잘못 판단할 수 있음 |
| test case 테이블 | `cases`의 칸 하나 |

### 16.4 유사 사례 검색

skill은 분석에서 나온 것 중 **있는 것만** 보낸다. 증상만 보내지 않고 추정 원인과 파일을 함께 보내야 결과가 좋다.

```text
suspected cause, symptom --> text search in cases --+
file path --> module + file name -------------------+--> candidates
log text, function --> text search in cases --------+
```

- 여러 조건이 맞는 사례를 먼저 준다. 같은 이슈인지는 skill이 원인을 비교해 판단한다.
- branch마다 폴더가 다를 수 있으므로 모듈과 파일 이름으로 비교한다.
- 바뀐 파일과 모듈은 Git에서 자동으로 채운다. 함수명은 `git diff -U0`에서 뽑되 보조 정보로만 쓴다. 함수 선언 줄을 고치거나 새 파일을 만든 경우에는 틀리거나 나오지 않았다.
- 함수명과 로그 문구가 없어도 원인과 파일로 맞는 사례를 찾는 것을 가상 데이터로 확인했다.

### 16.5 로그 분석의 정정

JIRA에 남지 않는 "왜 처음 분석이 틀렸는지"가 들어 있어 가장 가치 있는 입력이다.

| 종류 | 예 | 저장 위치 |
|---|---|---|
| 이 이슈의 원인 | "원인은 A가 아니라 B" | `cases`. 처음 추정도 함께 남김 |
| 일반적인 사실 | "이 로그는 정상일 때도 나온다" | `raw-data/llm-notes/` → wiki |
| 분석 방법 | "NV부터 확인해야 한다" | 목록으로만 모아 skill 개선에 사용 |

종류는 skill의 LLM이 정한다. 분석이 끝난 뒤 정정이 나오면 skill이 같은 번호로 `save`를 한 번 더 호출한다.

### 16.6 수집 범위 (L1만)

```text
start 1:  JIRA filter (L1) ----------> issue --> its PRs --> all commits, all files
start 2:  commits touching L1 paths -> JIRA key --> that issue

follow links one step only, then stop
```

- **연결은 한 단계만 따라간다.** 계속 따라가면 다른 모듈의 이슈로 번진다.
- filter에 걸린 이슈의 PR과 commit은 L1 폴더 밖이라도 가져온다.
- 개발자 목록은 수집 기준으로 쓰지 않는다. 다른 팀이 L1 코드를 고친 경우나 담당자가 바뀐 경우를 놓친다.
- **전용 filter를 만들고 수정 권한을 제한한다.** 조건이 바뀌면 수집 범위가 조용히 달라진다.
- **상태 조건은 넣지 않는다.** "Resolved만"으로 만들면 reopen된 이슈를 놓친다.
- filter에서 빠져나간 미완결 이슈는 키로 직접 조회한다.

### 16.7 수집 방법 (30분 polling)

| 방법 | 판단 |
|---|---|
| **polling** (바뀐 것만 주기적으로 조회) | **채택.** 외부 요청을 받을 서버가 필요 없고, 놓친 변경도 다음 실행에서 가져옴 |
| webhook | 즉시 반영이 필요할 때 추가. GitHub는 실패한 전달을 자동으로 다시 보내지 않으므로 polling도 남겨 둠 |
| CI (PR merge 때 실행) | JIRA 완료를 알 수 없어 단독으로는 부족 |

- 직전 조회보다 조금 앞에서부터 겹쳐 가져오고 같은 키는 덮어쓴다.
- 수집과 사례 작성은 분리한다. LLM이 실패해도 수집은 계속된다.
- **revert commit에도 원래 JIRA 키가 그대로 들어 있다.** `This reverts commit <sha>` 문구를 확인해 원래 commit을 취소된 것으로 표시한다.
- 연결된 PR이 하나라도 열려 있으면 아직 완결로 보지 않는다.

### 16.8 정확도를 높이는 방법

- 가장 큰 문제는 **JIRA와 PR에 원인이 적혀 있지 않은 경우**다. PR 양식에 `문제 / 원인 / 해결` 칸을 두고 PR을 만드는 skill이 채우게 하면 사람의 일이 늘지 않는다.
- 자동 저장을 켜기 전에 이미 해결된 이슈 30~50건으로 한 번 확인한다. 건마다 승인하는 절차가 아니라 시작 전 점검이다.

## 17. 설정, 접속 정보, Perforce 연동

### 17.1 파일 구분

사람이 바꾸는 설정과 비밀번호를 섞지 않는다.

| 파일 | 내용 | Git에 저장 |
|---|---|---|
| `config.yaml` | 주기, 주소, 수집 범위, 모델 등 동작 설정. `kb-server`에 둠 | O |
| `.env` | PAT, 비밀번호 | **X** (`.gitignore`에 등록) |
| `.env.example` | 필요한 항목 이름만 있고 값은 비어 있음 | O |
| `meta/` | 모듈, feature, branch 등 지식 정보. `kb-data`에 둠 | O |

llmwiki의 자체 설정은 `.llmwiki/config.json`에 그대로 둔다. 같은 값을 두 곳에 적으면 서로 어긋나기 쉽다.

### 17.2 `config.yaml`

전체 내용은 [plan 문서](sw-지식베이스-mcp-plan.md) 9장에 있다. 설정을 두 문서에 적으면 어긋나기 쉬워 한 곳에만 둔다.

### 17.3 `.env.example`

[plan 문서](sw-지식베이스-mcp-plan.md) 9장에 있다.

### 17.4 접속 방법

| 대상 | 추천 | 참고 |
|---|---|---|
| JIRA | PAT | PAT이 있으면 ID/비밀번호는 비워 둠. Cloud는 이메일과 API 토큰을 사용 |
| Git | 읽기 전용 토큰 또는 SSH 키 | github.com은 Git 접속에 계정 비밀번호를 받지 않음 |
| Perforce | 로그인 ticket | 서버 보안 설정에 따라 비밀번호를 직접 쓰지 못할 수 있고, ticket은 만료될 수 있음 |

읽기 전용 서비스 계정을 쓴다. PAT은 유출됐을 때 그 토큰만 폐기할 수 있어 비밀번호보다 낫다.

### 17.5 안전장치

- **시작할 때 설정을 검사한다.** 모르는 항목, 잘못된 값, 너무 짧은 주기를 알려 주고 멈춘다. 오타 때문에 기본값으로 조용히 동작하는 일을 막는다.
- **접속 시험 명령을 둔다.** JIRA, Git, Perforce, LLM의 연결 여부만 보여 주고 토큰 값은 출력하지 않는다.
- 로그와 오류 메시지에서 토큰을 가린다. 저장소 주소에 토큰을 넣지 않는다.
- `.env`는 실행 계정만 읽게 하고, **LLM과 MCP에는 읽을 권한을 주지 않는다.**
- 팀 서버로 옮길 때는 `.env` 대신 사내 비밀 관리 도구를 쓴다.

### 17.6 Perforce 연동

L1 코드는 GitHub와 Perforce 양쪽에 있다. 코드를 읽는 것은 skill이 맡으므로, 서버는 **changelist의 설명과 파일 목록만** `p4 changes`와 `p4 describe -s`로 가져온다.

처음에는 `git p4`로 코드를 Git 저장소로 변환하는 방식을 골랐다. MCP가 코드를 검색해 줘야 했기 때문이다. 코드 조회를 MCP에서 빼면서 변환할 이유가 없어졌다. 나중에 MCP로 Perforce 코드를 제공해야 하면 다시 검토한다.

- submit된 changelist를 merge된 PR과 같게 본다.
- JIRA와는 changelist 설명의 JIRA 키로 연결한다. Perforce job을 쓴다면 그것도 확인한다.
- **branch마다 실제로 개발하는 쪽만 수집한다.** 같은 코드가 양쪽에 복제되어 있으면 수정 하나가 두 번 저장된다.
- 다른 branch로 integrate한 changelist에는 JIRA 키가 없을 수 있다.
- 한글 설명이 깨지지 않는지 첫 수집 때 확인한다.

### 17.7 Perforce 시작 순서

실제 Perforce 서버에는 연결해 보지 않았다.

1. branch 하나의 L1 경로에서 최근 changelist 1,000개만 가져온다.
2. 한글 설명, 파일 경로, 걸린 시간을 확인한다.
3. 설명에 JIRA 키가 들어 있는 비율을 센다. 낮으면 이슈 연결 방법부터 다시 정한다.

## 18. 설치와 배포 구성

### 18.1 설치 목록

외부 저장소를 복제하거나 포크하지 않고 패키지로 설치한다. llm-wiki-compiler의 코드는 고치지 않는다. (18.6)

| 처음부터 필요 | 용도 |
|---|---|
| Node.js 24 이상 | llm-wiki-compiler 실행 |
| llm-wiki-compiler (npm) | wiki 생성 |
| Python 3 | 정리, 수집, index 스크립트, MCP 서버 |
| `mcp` (Python, MIT) | MCP 서버 |
| PyYAML, requests | 설정 읽기, JIRA/GitHub 조회 |
| SQLite | DB와 키워드 검색. Python에 포함되어 있어 별도 설치 불필요 |
| Git | 저장소, 코드 조회 |

| 나중에 필요 | 시점 |
|---|---|
| `p4` | Perforce 수집을 시작할 때 (17.6) |
| codebase-memory-mcp | 함수 호출 관계가 필요할 때 |
| 임베딩 모델 | 의미 검색을 추가할 때 |
| PostgreSQL + pgvector | 저장 대기가 길어지거나 MCP 서버를 늘릴 때 (18.8) |

- PlantUML이나 mermaid 프로그램은 필요 없다. 코드를 텍스트로 바꾸기만 한다. (15.6)
- **버전을 고정한다.** 특히 `mcp`는 2.x에서 이름과 사용법이 바뀌어 예전 예제가 맞지 않을 수 있다.

### 18.2 LLM이 필요한 곳

```text
[build]   raw-data --> llm-wiki-compiler --> wiki        LLM needed
          resolved issue --> summary --> cases.db        LLM needed

[serve]   MCP server: search wiki, SQLite, code          no LLM

[use]     log analysis / code review / chatbot --> MCP   user's LLM
```

LLM 연결이 끊겨도 이미 만든 wiki와 사례는 MCP로 계속 검색할 수 있고, 새 문서와 사례의 반영만 멈춘다.

### 18.3 LLM 연결

사내 LLM은 OpenAI 호환 API와 tool calling을 지원한다. (사용자 확인) 같은 API를 아래처럼 나눠 쓴다.

```text
company LLM API  (one API key)
    |
    +--> llm-wiki-compiler --------------------> wiki        direct API
    |
    +--> case builder -------------------------> cases.db    direct API
    |
    +--> opencode (interactive) ---> our MCP --> log analysis, code review
```

wiki 생성과 사례 저장에는 opencode를 쓰지 않는다. (18.4) llm-wiki-compiler에 opencode 연결 기능이 없고, 정해진 형식의 답을 수백 번 받아야 해서 중간 단계가 늘면 느려지고 오류를 찾기 어렵다.

실행 스크립트가 `config.yaml`과 `.env`의 값을 아래 환경 변수로 넘긴다. 같은 값을 두 번 적지 않는다.

| llm-wiki-compiler 환경 변수 | 값 |
|---|---|
| `LLMWIKI_PROVIDER` | `openai` (고정) |
| `OPENAI_BASE_URL` | `config.yaml`의 `llm.base_url` |
| `LLMWIKI_MODEL` | `config.yaml`의 `llm.model` |
| `OPENAI_API_KEY` | `.env`의 `LLM_API_KEY` |
| `LLMWIKI_EMBEDDINGS` | `off` (고정). 검색은 직접 만들기 때문 |
| `LLMWIKI_MAX_TOKENS` | `config.yaml`의 `llm.max_output_tokens`. 기본값 4,096은 부족함 (12.6) |

**연결 전에 확인할 것:** llm-wiki-compiler는 도구 호출을 강제하는 `tool_choice: "required"`를 보낸다. tool calling을 지원해도 이 옵션은 거부하거나 무시하는 서버가 있다. 코드에 고정되어 있으므로, 거부되면 서버 설정이나 모델을 바꿔야 한다. `max_tokens`가 거부되면 `LLMWIKI_OPENAI_TOKEN_PARAM`으로 바꾼다.

### 18.4 사례 작성에 opencode를 쓰지 않는 이유

처음에는 `opencode run`으로 무인 실행하려 했다. 하지만 사례 작성은 준비된 JIRA와 PR 내용을 한 번 보내고 정해진 항목으로 받는 일이라 **사내 LLM API를 직접 부르는 것이 더 단순하다.** agent의 셸, 파일 권한을 막을 필요도 없다. opencode는 사람이 skill을 쓸 때 사용한다.

### 18.5 MCP 접속: Streamable HTTP

- MCP의 2026-07-28 규격에서는 session이 없어졌다. 요청마다 독립적으로 처리되므로 서버를 재시작해도 다음 요청부터 그대로 동작한다. 이전 규격의 클라이언트를 위해 `stateless_http=True`로 설정한다.
- opencode는 Streamable HTTP 방식의 MCP 서버에 연결할 수 있다.
- **응답을 받는 중에 끊기면 이어받을 수 없고 다시 요청해야 한다.** 그래서 저장하는 도구는 두 번 호출돼도 결과가 같아야 한다. `save`는 같은 번호로 다시 오면 덮어쓴다.
- 사용자 인증과 HTTPS를 적용하고, 요청의 `Origin`을 검사한다. 혼자 쓰는 동안에는 `localhost`에서만 접속되게 한다.

### 18.6 저장소 구성

Git 저장소는 프로그램용 `kb-server`와 지식용 `kb-data` 두 개다. DB, 비밀번호, 코드 복제본은 Git에 넣지 않고 서버에만 둔다.

```text
kb-server/                [Git 1] 프로그램
+-- config.yaml           주기, 주소, 수집 범위 (17.2)
+-- .env.example          필요한 항목 이름만 (17.3)
+-- AGENTS.md             LLM이 지킬 작업 규칙
+-- package.json          llm-wiki-compiler 버전 고정
+-- requirements.txt      mcp 등 Python 패키지 버전 고정
+-- mcp_server/           조회 도구 7개 (9.5)
+-- collector/            JIRA, GitHub, Perforce 수집 (30분)
+-- wiki_build/           원본 정리, llmwiki 실행, index, 추가 검사
+-- case_builder/         결론이 난 이슈를 사례로 저장 (16장)
+-- db/                   테이블 정의, DB 접근 코드, 백업
+-- tests/

kb-data/                  [Git 2] 지식 (자세한 구조는 12.4)
+-- raw-data/             원본 문서                     사람
+-- meta/                 모듈, feature, branch 정보    사람
+-- wiki-rules.md         컴파일 지침                   사람
+-- AGENTS.md             LLM이 지킬 작업 규칙          사람
+-- .llmwiki/             설정은 사람, 상태는 자동
+-- sources/              정리된 복사본                 자동
+-- wiki/, wiki-index/    wiki 본문과 index             자동

/srv/kb/                  서버
+-- kb-server/            Git 1을 받은 폴더. .env는 여기에 두고 Git에서 제외
+-- kb-data/              Git 2를 받은 폴더
+-- data/                 cases.db, search.db (18.7)
+-- mirrors/              GitHub 저장소 복제본. commit과 바뀐 파일을 찾는 데 사용
+-- logs/
```

| 대상 | 결정 | 이유 |
|---|---|---|
| MCP와 데이터 | **분리** | 바뀌는 이유와 사람이 다름. 이력이 섞이지 않고 접근 권한도 따로 줄 수 있음 |
| MCP, 수집 프로그램, DB 구조 | **같은 저장소** | 같은 테이블을 쓰므로 함께 바뀌어야 함 |
| SQLite 파일 | **Git에서 제외** | 바이너리라 변경 내용을 비교하거나 합칠 수 없고, 바뀔 때마다 용량이 늘어남 |
| wiki 결과 | **Git에 저장** | 다시 만들면 LLM 비용이 들고 내용이 매번 조금씩 달라짐. 어떤 원본으로 만든 wiki인지도 commit 하나로 확인됨 |

#### llmwiki와 직접 만든 스크립트의 역할

llmwiki의 기능을 다시 만들지 않는다. `wiki_build/`는 llmwiki를 **불러서 실행하는 wrapper**이고, llmwiki에 없는 앞뒤 단계만 더한다. llmwiki는 실행한 폴더의 `sources/`를 읽고 `wiki/`에 쓰므로, `build.py`가 `kb-data`를 실행 폴더로 지정해 llmwiki를 부르면 된다.

```text
kb-server/wiki_build/build.py                works on kb-data/
  |
  +-- 1. clean, copy     our script          raw-data/ --> sources/
  +-- 2. compile         calls llmwiki       sources/  --> wiki/concepts/
  +-- 3. lint, eval      calls llmwiki       wiki/ form and citations
  +-- 4. extra checks    our script          wiki/ vs sources/ content
  +-- 5. build index     our script          wiki/ + meta/ --> wiki-index/
```

| 단계 | llmwiki 기능 | 우리가 쓰는 방법 |
|---|---|---|
| 원본 넣기 | `ingest`: 파일 하나를 `sources/`로 복사. `.md`는 내용을 그대로 두고, 10만 자가 넘으면 뒤를 자름 | **쓰지 않음.** 정리, 머리말, 다이어그램 변환, 삭제 반영이 필요해 직접 만든 복사로 대신함 |
| wiki 생성 | `compile` | **그대로 사용** |
| 형식 검사 | `lint`, `eval` | **그대로 사용** |
| 내용 검사 | 없음 | 직접 만듦 (12.9) |
| 계층 index, feature 목록 | 없음 | 직접 만듦 (12.5, 13.6) |
| 검색, MCP | `query`, `serve` | **쓰지 않음.** 한글 키워드 검색이 안 되고 JIRA, 코드, 사례를 함께 다루지 못함 |

wrapper를 `kb-data`에 두지 않는 이유는 문서를 고치는 사람과 프로그램을 고치는 사람이 다르고, `kb-data`를 고칠 수 있는 사람이 서버에서 실행되는 코드까지 바꾸지 못하게 하기 위해서다.

사내에서 npm을 쓸 수 없으면 GitHub 코드를 사내로 가져와 설치한다. 이때도 코드는 고치지 않는다.

#### 실행과 저장 위치

두 저장소는 서버의 디스크에 나란히 받아 둔 폴더다. `kb-server`의 프로그램이 옆의 `kb-data` 폴더에서 파일을 읽고 쓰며, 결과는 **`kb-data`에만 commit**한다.

```text
person:  edit raw-data / meta --> PR --> merge
                                           |
server:  pull --> build.py --> checks --> commit, push --> update search.db --> MCP
```

처음에는 생성된 wiki를 검토용 branch에 올려 사람이 merge하게 했다. 무인으로 쌓기 위해 **검사를 통과하면 바로 저장**하도록 바꿨다. 이력이 Git에 남으므로 잘못되면 되돌릴 수 있다.

- 검사에서 걸린 페이지는 검색에서 빼고 목록에 남긴다. 페이지 수가 크게 줄면 반영하지 않고 알린다.
- 자동으로 만드는 폴더는 서버 계정만 수정한다. 컴파일도 서버 한 곳에서만 실행한다.
- `wiki/`와 `.llmwiki/state.json`은 항상 같은 commit에 넣는다. 어긋나면 바뀐 원본을 잘못 판단한다. `.llmwiki/lock`은 Git에서 제외한다.
- commit 메시지에 `kb-server`의 commit을 적어 어떤 프로그램으로 만든 wiki인지 남긴다.
- **줄바꿈을 바꾸지 않게 한다.** Git이 Windows에서 줄바꿈을 바꾸면 내용이 같아도 해시가 달라져 전체가 다시 컴파일될 수 있다. `kb-data/.gitattributes`에 `* -text`를 적는다.
- 일반 사용자는 저장소를 받지 않고 MCP 주소만 등록한다.
- 30분 수집, 야간 wiki 생성, 매일 백업은 Windows 작업 스케줄러나 Linux cron으로 실행한다.

#### 두 저장소를 함께 다룰 때

ingest에 해당하는 작업은 `kb-server`의 `build.py` 하나뿐이다. `kb-data`에는 실행할 프로그램이 없다. 사람과 LLM이 헷갈리지 않도록 저장소마다 `AGENTS.md`를 둔다. opencode가 자동으로 읽는다.

`kb-data/AGENTS.md`:

```text
- 이 저장소는 지식 데이터다. 프로그램을 추가하지 않는다.
- 문서 추가와 수정은 raw-data/ 와 meta/ 에서만 한다.
- raw-data/ 의 기존 문서는 사용자가 요청할 때만 수정한다.
- sources/, wiki/, wiki-index/ 는 자동 생성된다. 직접 수정하지 않는다.
- wiki 갱신은 ../kb-server/wiki_build/build.py 로만 한다.
- llmwiki ingest, llmwiki compile 을 직접 실행하지 않는다.
```

`kb-server/AGENTS.md`:

```text
- 이 저장소는 프로그램이다. 문서와 wiki 결과를 저장하지 않는다.
- build.py 의 결과는 kb-data 에 생기며, kb-data 저장소에 commit 한다.
- 두 저장소의 변경은 저장소별로 따로 commit 한다.
- commit 전에 git -C <저장소> status 로 어느 저장소인지 확인한다.
```

LLM이 규칙을 놓칠 수 있으므로 중요한 것은 장치로 막는다.

| 실수 | 막는 방법 |
|---|---|
| 자동 생성 폴더를 직접 수정 | opencode 권한에서 편집을 `deny`로 설정. 셸 명령으로는 우회할 수 있으므로 아래 PR 검사도 필요 |
| 자동 생성 폴더를 PR에 포함 | 서버 계정이 아니면 `kb-data`의 PR 검사에서 거부 |
| main에 바로 push | Git 서버에서 두 저장소의 main 보호. `kb-data`에 결과를 저장하는 서버 계정만 예외 |
| 엉뚱한 폴더에서 실행 | `build.py`가 `config.yaml`의 `paths.kb_data`를 읽음. 어디서 실행해도 결과가 같음 |

`kb-data`를 열었을 때의 opencode 설정 예 (V2 문서 기준. V1은 항목 이름이 다름):

```json
{
  "permissions": [
    { "action": "edit", "resource": "sources/*", "effect": "deny" },
    { "action": "edit", "resource": "wiki/*", "effect": "deny" },
    { "action": "edit", "resource": "wiki-index/*", "effect": "deny" }
  ]
}
```

| 하는 일 | 여는 폴더 |
|---|---|
| 문서, 모듈 정보 수정 | `kb-data`만 |
| 프로그램 개발 | `kb-server`와 시험용 `kb-data`. VS Code의 소스 제어에는 저장소가 따로 표시되고 commit도 따로 함 |
| wiki 생성 | 열 필요 없음. 서버가 자동 실행 |

개발할 때는 서버의 `/srv/kb/`를 직접 열지 않고 본인 PC에 따로 받아 작업한다.

### 18.7 SQLite 파일 구성과 백업

| 파일 | 내용 | 백업 |
|---|---|---|
| `cases.db` | 로그 분석, 사례 | **매일 필수** |
| `search.db` | 검색 색인, 식별자 표, JIRA/PR/commit 복사본, 수집 상태 | 불필요. 지우고 다시 만들 수 있음 |

- 검색 방식을 바꿀 때 `search.db`만 새로 만들면 되고, 사람이 확인한 사례를 실수로 지울 위험이 줄어든다.
- 두 파일을 함께 조회할 때는 SQLite의 `ATTACH`를 쓴다. 두 파일 사이에는 외래 키를 걸 수 없으므로 연결은 JIRA 키와 sha로 한다. 가상 데이터로 조회가 되는 것을 확인했다.
- `search.db`를 지우면 수집 시점도 함께 지워져 처음부터 다시 수집한다. 이미 사례가 있는 이슈는 `cases.db`에서 확인되므로 중복으로 생기지 않는다.
- SQLite 파일은 네트워크 공유 폴더가 아니라 MCP 서버의 로컬 디스크에 둔다. 여러 PC가 파일을 직접 열지 않고 모두 MCP로 접속한다.

#### 백업

| 대상 | 방법 | 주기 |
|---|---|---|
| `cases.db` | 파일째 **다른 서버나 사내 백업 저장소**에 복사 | 매일, 30일 보관 |
| `search.db` | 백업하지 않음 | - |
| `.env` | 사내 비밀번호 관리 도구 등에 별도 보관 | 바뀔 때 |

- **실행 중인 DB 파일을 그냥 복사하지 않는다.** 시험에서 사용 중인 DB를 파일로 복사했더니 테이블이 없는 빈 DB가 됐고, 무결성 검사는 정상으로 나왔다. 최근 내용이 별도의 WAL 파일에 있기 때문이다. Python `sqlite3`의 `backup()`으로 만든 사본에는 500건이 모두 들어 있었다.
- 백업 직후 사본을 열어 **사례 수를 원본과 비교**한다. 한 달에 한 번은 실제로 복구해 본다.
- 백업 위치, 시각, 보관 기간은 `config.yaml`의 `backup`에 둔다. (17.2)

### 18.8 동시 사용 (60~100명)

검색에는 별도의 대기열이 필요 없다. **서버 전체의 동시 실행 수만 8건으로 제한**하고 나머지는 잠시 기다리게 한다.

문단 5만 개(114MB)를 넣은 SQLite로 시험한 결과다. 4코어 PC에서 HTTP와 인증을 빼고 DB 속도만 쟀으며, 시간은 중간값이다.

| 작업 | 동시 8건 | 동시 100건 |
|---|---|---|
| NV, 함수명 검색 (식별자 표) | 0.4ms | 4ms |
| 일반 단어 본문 검색 | 67ms | 0.4초 |
| 긴 식별자를 본문 검색으로 찾기 | 0.2초 | 2.8초 |
| 쓰기 300건 | - | 전체 3.5초, 실패 없음 |

- 식별자를 본문 검색으로 찾으면 수백 배 느리다. 반드시 식별자 표에서 먼저 찾는다. (15.3)
- 본문 검색은 동시 실행을 8건에서 100건으로 늘려도 초당 처리 건수가 비슷했다.
- 읽기와 쓰기를 동시에 할 수 있도록 WAL 모드로 설정한다.
- 수집과 wiki 생성은 MCP 서버와 다른 프로세스로 실행한다.
- 도구별 응답 시간을 기록한다. 한 사람의 요청 때문에 전체가 느려지면 사용자별 제한을 추가한다.

MCP보다 **사내 LLM 서버가 먼저 막힐 수 있다.** 분당 요청 한도와 동시 사용 한도를 확인한다.

PostgreSQL로 옮기는 시점은 사용자 수가 아니라 측정값으로 정한다. 저장 대기가 자주 1초를 넘거나 MCP 서버를 두 대 이상으로 늘려야 할 때 옮긴다.

### 18.9 시작 순서

1. 저장소 두 개를 만들고 프로그램을 설치한다.
2. `LLMWIKI_PROVIDER=offline`으로 설치와 폴더 구성을 확인한다. LLM 없이 실행되지만 실제 wiki 내용은 만들지 못한다.
3. 사내 LLM에서 `tool_choice: "required"`가 되는지 확인하고, L1 문서 1~2개를 컴파일한다.
4. 12.7의 1단계 시험을 진행한다.
5. 이후 순서는 [plan 문서](sw-지식베이스-mcp-plan.md) 11장을 따른다.

## 19. 미결정 및 확인 필요 사항

1차 버전을 시작하기 위해 확인할 것은 [plan 문서](sw-지식베이스-mcp-plan.md) 12장에 있다. 아래는 나중에 기능을 추가할 때 확인할 것이다.

- [ ] 다이어그램의 메시지 이름과 실제 로그 문구가 같은지
- [ ] chipset별 feature 목록이나 release note가 사내에 있는지
- [ ] MCP로 코드를 제공할 때: 사용자별 코드 접근 권한, 빌드 버전으로 커밋을 찾는 방법
- [ ] 이전 wiki 로직에 직접 추가한 기능 중 계속 필요한 것 (12.7)
- [ ] Perforce job, Swarm 사용 여부
- [ ] 사내 opencode의 버전과 권한 설정 형식 (18.6)
- [ ] pg_search, OpenViking 등 AGPL 소프트웨어 사용 가능 여부

## 20. 출처

- [atomicstrata/llm-wiki-compiler](https://github.com/atomicstrata/llm-wiki-compiler), [컴파일 문서](https://github.com/atomicstrata/llm-wiki-compiler/blob/HEAD/docs/cli/compile.mdx), [원본 삭제 문서](https://github.com/atomicstrata/llm-wiki-compiler/blob/HEAD/docs/cli/rm.mdx), [lint와 eval 문서](https://github.com/atomicstrata/llm-wiki-compiler/blob/HEAD/docs/cli/lint-eval.mdx)
- [llm-wiki-compiler 키워드 점수 계산 코드](https://github.com/atomicstrata/llm-wiki-compiler/blob/HEAD/src/utils/retrieval.ts)
- [Karpathy의 LLM wiki 글](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- [OpenViking](https://github.com/volcengine/OpenViking), [검색 구조](https://github.com/volcengine/OpenViking/blob/main/docs/en/concepts/retrieval.md), [키워드 검색](https://github.com/volcengine/OpenViking/blob/main/docs/en/features/keyword-and-pattern-search.md)
- [nashsu/llm_wiki](https://github.com/nashsu/llm_wiki)
- [Astro-Han/karpathy-llm-wiki](https://github.com/Astro-Han/karpathy-llm-wiki)
- [xoai/sage-wiki](https://github.com/xoai/sage-wiki)
- [LightRAG](https://github.com/HKUDS/LightRAG)
- [Graphiti](https://github.com/getzep/graphiti)
- [Cognee MCP](https://raw.githubusercontent.com/topoteretes/cognee/main/cognee-mcp/README.md)
- [Kuzu](https://github.com/kuzudb/kuzu)
- [Onyx 커넥터](https://docs.onyx.app/admins/connectors/overview)
- [Onyx 유료판](https://docs.onyx.app/admins/getting_started/enterprise_edition)
- [CocoIndex](https://github.com/cocoindex-io/cocoindex), [동작 방식](https://cocoindex.io/blogs/how-cocoindex-works/)
- [codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp)
- [GitHub 코드 검색 제한](https://docs.github.com/en/search-github/github-code-search/about-github-code-search)
- [GitHub webhook 전달 실패 처리](https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries)
- [JIRA Server/Data Center webhook](https://developer.atlassian.com/server/jira/platform/webhooks/)
- [git p4](https://git-scm.com/docs/git-p4), [p4 grep](https://help.perforce.com/helix-core/server-apps/cmdref/current/Content/CmdRef/p4_grep.html)
- [MCP Streamable HTTP 규격](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [opencode CLI](https://opencode.ai/docs/cli/)
- [GitNexus](https://github.com/abhigyanpatwari/GitNexus)
- [pg_search 한국어 토크나이저](https://docs.paradedb.com/documentation/tokenizers/available-tokenizers/lindera), [라이선스](https://github.com/paradedb/paradedb)
- [When to use Graphs in RAG](https://arxiv.org/abs/2506.05690)
- [RAG vs. GraphRAG](https://arxiv.org/abs/2502.11371)
