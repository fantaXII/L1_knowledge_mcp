# kb-server 작업 규칙 (LLM 에이전트용)

- 요구사항: `plan/sw-지식베이스-mcp-구현-spec-v02.md`
- `kb-data`의 `sources/`, `wiki/`, `wiki-index/`, `.llmwiki/state.json`은 서버가 생성한다. 직접 고치지 않는다.
- `llmwiki`를 직접 실행하지 않는다. `python -m wiki_build.build`로만 실행한다.
- `.env`를 읽거나 출력하지 않는다.
- 시험: `.venv/bin/python -m pytest` (네트워크·실제 LLM 없이 통과해야 한다). 파일 하나는 `... pytest tests/<파일>`, 이름으로는 `... pytest -k <이름>`
