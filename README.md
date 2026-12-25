# kb-server

L1 지식 MCP 서버. 문서·코드·JIRA를 모아 wiki와 결함 사례를 만들고 MCP 도구 7개로 제공한다.
요구사항: `plan/sw-지식베이스-mcp-구현-spec-v02.md`

## 설치

Python 3.12, Git 2.37 이상. 실제 wiki 빌드에는 Node.js 24 이상(시험에는 필요 없다).

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt            # 시험까지 하려면 requirements-dev.txt
npm install                                          # llmwiki와 release 도구(release-it)
```

## release

`release-it`이 버전 bump → `CHANGELOG.md` 갱신 → commit(`chore(release): vX.Y.Z`) → `vX.Y.Z` 태그 → push →
GitHub Release 생성까지 한다. 버전 기준은 `package.json`의 `version`이며 루트 `VERSION` 파일이 함께 올라가고,
서버는 `VERSION`을 읽어 MCP serverInfo.version으로 알린다. release 전에 `.venv/bin/python -m pytest -q`가 돌고,
실패하면 중단한다.

- 사전 조건: `main` branch, 깨끗한 작업 트리, `.venv`(위 설치), `npm install` 완료.
- 토큰은 환경 변수로만 준다(`.env`에 넣지 않는다): `GITHUB_TOKEN=$(gh auth token) npm run release`
- 첫 release: `GITHUB_TOKEN=$(gh auth token) npm run release -- 0.1.0` (그 뒤에는 commit 종류로 다음 버전이 정해진다)
- 미리보기: `npm run release -- --dry-run` (아무것도 바꾸지 않는다)

commit 메시지는 Conventional Commits를 따른다. changelog와 다음 버전이 여기서 정해진다.

| 종류 | 뜻 | 버전 |
|---|---|---|
| `feat:` | 기능 추가 | minor |
| `fix:` | 결함 수정 | patch |
| `docs:` `refactor:` `test:` `chore:` | 문서, 구조 개선, 시험, 기타 | (changelog 제외 또는 버전 변화 없음) |
| `feat!:` 또는 본문에 `BREAKING CHANGE:` | 호환되지 않는 변경 | major |

## 설정

- `config.yaml`: 저장소의 예시를 고친다. 모든 항목이 필요하고(`raw_sync`만 생략 가능) 모르는 키는 거부한다. 상대 경로는 이 파일 기준이다.
  `backup.target_dir`는 미리 만든다.
- `.env`: `.env.example`을 `config.yaml` 옆에 복사해 채운다.
- 팀 공개: HTTPS 리버스 프록시 + `mcp.auth_enabled: true` + `MCP_AUTH_TOKENS`(쉼표로 여러 개) +
  `mcp.allowed_hosts` / `mcp.allowed_origins`(공개 호스트명).

## 실행

모두 저장소 루트에서 `.venv/bin/python -m <모듈> [--config 파일]`.

| 모듈 | 하는 일 |
|---|---|
| `scripts.init_kb_data` | kb-data 골격 생성(있는 파일은 덮어쓰지 않음). 이후 `git init`·첫 commit·remote 연결 |
| `scripts.check_connections` | JIRA·Git·(Perforce)·LLM 접속 확인 |
| `wiki_build.build` | wiki 빌드. `--skip-git`, `--skip-compile`, `--accept-drop`, `--retry-truncated`, `--dry-run` |
| `collector.sync --once` | JIRA·GitHub·Perforce 수집과 사례 정리 |
| `collector.raw_sync` | 원본 repo의 일부 폴더를 `kb-data/raw-data/<name>/`로 동기화. `--check`, `--once [--dry-run] [--accept-empty <name>]`, `--status`, `--prune <name>` |
| `case_builder.run` | 사례 정리만. `--cleanup-only`는 오래된 분석 기록 삭제 |
| `db.backup` | `cases.db` 백업 |
| `mcp_server.server` | MCP 서버(상시 실행, systemd 등). 주소는 `http://<host>:<port>/mcp` |

## raw-sync (원본 repo의 일부 폴더 동기화)

큰 Git repo(예: skill과 data가 함께 있는 repo)에서 data 폴더만 `kb-data/raw-data/<name>/`로 주기적으로 가져온다.
추가·변경·삭제를 반영하고, wiki 변환은 nightly 빌드가 한다(반영은 다음 빌드). 설계: `plan/sw-지식베이스-mcp-raw-sync-spec-v02.md`

```yaml
raw_sync:                           # 생략하면 []
  - name: l1-data                   # raw-data/l1-data/ (예약 이름·중복 불가)
    repo: https://github.example.com/team/l1-skill-and-data.git
    branch: main
    paths: [data/l1]                # 원본 repo 기준 폴더
    include: ["*.md"]               # 생략하면 ["*.md"]
    exclude: ["**/draft/**"]        # 생략하면 []
```

- 처음에는 `--check`로 접속·branch를 확인하고, `--once --dry-run`으로 바뀔 목록을 본다. 항목 추가는 다음 실행부터 반영된다.
- kb-data에는 서버 작업 폴더가 아니라 `<data>/raw-sync/kb-data`(별도 clone)에서 commit·push한다. 원본은 `<data>/raw-sync/repos/<name>/`에
  트리만 받는 부분 clone으로 두고 필요한 파일만 받는다. `raw-data/<name>/`은 직접 고치지 않는다(안에 `.raw-sync.json`이 있다).
- 최초 clone은 1800초, 그 밖의 원격 git 명령은 300초가 제한이다. 아주 큰 원본은 `<data>/raw-sync/repos/<name>/`을
  `git clone --filter=blob:none --no-checkout --no-tags --single-branch --branch <branch> <repo>`로 미리 만들어 두면 이후에는 fetch만 한다.
- config에서 항목을 지워도 폴더는 남고 경고만 한다. 지우려면 `--prune <name>`. 한꺼번에 많이 지워지면 다음 빌드가 감소율 안전장치로 멈출 수 있다(`--accept-drop`).
- 원본 폴더가 비면 안전장치가 멈춘다. 의도한 것이면 `--once --accept-empty <name>`.
- `meta/features.yaml`의 `docs`에 `<name>/<path>/...`를 적어야 module·branch 범위가 붙는다. 계속 실패하면 `<data>/raw-sync/kb-data`를 지우고 다시 실행한다(원본에서 다시 만들어진다).

## cron

하위 프로세스(git, p4, llmwiki)에는 시간 제한이 없다. 멈춘 작업이 잠금을 계속 잡지 않도록 `timeout`을 씌운다.

```cron
*/30 * * * *  cd /srv/kb/kb-server && timeout -k 60 25m .venv/bin/python -m collector.sync --once
15,45 * * * *  cd /srv/kb/kb-server && timeout -k 60 20m .venv/bin/python -m collector.raw_sync --once
0 1 * * *     cd /srv/kb/kb-server && timeout -k 60 100m .venv/bin/python -m wiki_build.build
50 2 * * *    cd /srv/kb/kb-server && timeout -k 60 5m .venv/bin/python -m case_builder.run --cleanup-only
0 3 * * *     cd /srv/kb/kb-server && timeout -k 60 30m .venv/bin/python -m db.backup
```

시간은 초기 적재 뒤 실제 소요에 맞춰 늘린다. 시간 초과로 끝난 빌드는 다음 빌드의 0단계가 자동 생성 경로를 되돌린다.
초기 적재와 §9.2 확인 전에는 cron을 켜지 않는다.

## 시험

네트워크·실제 LLM·Node 없이 돌고, 파일은 임시 폴더에만 만든다.

```sh
.venv/bin/python -m pytest                              # 전체
.venv/bin/python -m pytest tests/test_mcp_server.py     # 파일 하나
.venv/bin/python -m pytest -k find_cases                # 이름으로
```

| 파일 | 확인하는 것 |
|---|---|
| `test_common_config.py` | 설정 검증, `.env` 읽기와 시크릿 마스킹, 잠금, branch·모듈 판정, LLM 클라이언트 |
| `test_config_boundary_accept.py` | 설정 값의 경계에서 허용되는 값 |
| `test_db_and_backup.py` | DB 스키마, 백업과 검증 |
| `test_search_index.py` | 절 분할, 식별자·한글 검색, 색인 교체 |
| `test_wiki_build.py` | 정리 규칙, llmwiki 호출, 페이지 검사, index, Git 처리, 빌드 실패 복구 |
| `test_collector.py` | JIRA·GitHub·Perforce 수집, 연결, revert, 접속 확인 |
| `test_raw_sync.py` | raw-sync: 첫 동기화·변경·삭제, 건너뜀, 안전장치, 롤백, kb-data clone·push, dry-run, 인증·timeout, 빌드 연동 (로컬 git repo) |
| `test_case_builder.py` | 사례 판정, 도착 순서, 정정 저장, LLM 실패, 기록 정리 |
| `test_mcp_server.py` | 도구 7개, 인증, Host/Origin, 동시성, 경로 탈출, 로그 |
| `test_version.py` | VERSION·package.json·`common.version` 일치, release-it 설정 |
| `test_e2e.py` | 초기화 → 빌드 → 수집 → MCP 호출 → 정정 저장 → 재빌드 검색 |

## 실제 환경에서만 확인할 수 있는 것 (spec §9.2, §10)

- 실제 LLM: 본문 품질, 인용·`## Sources` 준수, `tool_choice: "required"`, 최대 출력 토큰
- 실제 JIRA·GHES·p4 접속. Perforce는 켜기 전 changelist 1,000건으로 한글·경로·JIRA 키 비율 확인
- Node 24 + 실제 llm-wiki-compiler, `--retry-truncated` 재생성
- 실제 사용할 MCP 클라이언트와의 호환, 프록시 뒤의 Host/Origin
- Confluence 내보내기: 삭제 반영, `kb-data`의 별도 clone에서 commit·push
- 백업 파일(`cases-*.db`)로 실제 복구해 사례 수 대조
- 운영 투입 조건: 실제 사내 LLM으로 L1/TX 문서 10~20개 시범(원본 삭제·수정 반영, 범위 혼합)을 통과하기 전에는
  전체 문서를 넣거나 cron을 켜지 않는다.
