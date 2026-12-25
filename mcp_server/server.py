"""MCP 서버 (spec §7.1): 도구 등록, 인증, Host/Origin 검사, 동시성 제한, 로깅.

실행: python -m mcp_server.server [--config ...]
"""
import argparse
import hmac
import json
import logging
import sys
import threading
import time

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from common.config import ConfigError, load_config
from common.env import load_env, setup_logging
from common.version import __version__
from mcp_server import tools

log = logging.getLogger("mcp_server")

LOCAL_NAMES = ("127.0.0.1", "::1", "localhost")
LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
LOCAL_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]


class StartupError(Exception):
    pass


def check_startup(config, tokens: list):
    if config.mcp.host not in LOCAL_NAMES and not config.mcp.auth_enabled:
        raise StartupError("외부에 여는 host(mcp.host)는 mcp.auth_enabled: true가 필요함")
    if config.mcp.auth_enabled and not tokens:
        raise StartupError("mcp.auth_enabled인데 .env의 MCP_AUTH_TOKENS가 비어 있음")


def read_tokens(config) -> list:
    value = load_env(config.config_dir, ["MCP_AUTH_TOKENS"]).get("MCP_AUTH_TOKENS", "")
    return [t.strip() for t in value.split(",") if t.strip()]


def transport_security(mcp_config) -> TransportSecuritySettings:
    hosts = [*mcp_config.allowed_hosts, *LOCAL_HOSTS] if mcp_config.allowed_hosts else LOCAL_HOSTS
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts,
                                     allowed_origins=mcp_config.allowed_origins or LOCAL_ORIGINS)


class BearerAuth:
    """Authorization: Bearer <token> 검사."""

    def __init__(self, app, tokens):
        self.app = app
        self.expected = [t.encode() for t in tokens]

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        scheme, _, given = dict(scope.get("headers") or []).get(b"authorization", b"").partition(b" ")
        # scheme은 대소문자를 가리지 않는다(RFC 9110). 어느 토큰과 맞았는지가 시간으로 드러나지 않게 모두 비교한다.
        matches = sum(hmac.compare_digest(given, expected) for expected in self.expected)
        if scheme.lower() == b"bearer" and matches:
            return await self.app(scope, receive, send)
        body = b'{"error": "unauthorized"}'
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b"Bearer")]})
        await send({"type": "http.response.body", "body": body})


def _count(result: dict) -> int:
    if "results" in result:
        return len(result["results"])
    return int(result.get("found", result.get("ok", False)))


def create_server(config) -> MCPServer:
    """도구는 동기 함수라 SDK가 스레드에서 실행한다."""
    server = MCPServer("l1-knowledge", version=__version__, log_level="WARNING")
    slots = threading.BoundedSemaphore(config.mcp.max_concurrency)

    def run(name, function, *args):
        with slots:
            started, count, failed = time.monotonic(), 0, True
            try:
                result = function(config, *args)
                count, failed = _count(result), False
                return result
            except tools.InputError as error:
                raise ToolError(str(error)) from None
            finally:
                log.info(json.dumps({"tool": name, "ms": round((time.monotonic() - started) * 1000, 1),
                                     "count": count, "error": failed}))

    @server.tool()
    def search(query: str, type: str | None = None, module: str | None = None, branch: str | None = None,
               limit: int = 5) -> dict:
        """wiki·원문·JIRA 이슈에서 절 단위로 검색한다. type은 wiki|source|issue. 잘린 본문은 get_page로 읽는다."""
        return run("search", tools.search, query, type, module, branch, limit)

    @server.tool()
    def get_page(id: str, section: str | None = None) -> dict:
        """search 결과의 page를 전체로 읽는다. wiki slug, 원문 경로(.md), JIRA 키를 받는다. section으로 한 절만."""
        return run("get_page", tools.get_page, id, section)

    @server.tool()
    def browse_index(path: str = "CP") -> dict:
        """모듈·계층별 wiki 목차를 따라 내려간다. 처음은 CP, 다음은 children의 값을 path로 준다."""
        return run("browse_index", tools.browse_index, path)

    @server.tool()
    def get_feature(name: str, branch: str | None = None) -> dict:
        """feature의 적용 branch, 관련 문서·장, 확인 항목 전체, 확인 항목이 없는 장을 돌려준다."""
        return run("get_feature", tools.get_feature, name, branch)

    @server.tool()
    def get_module(name: str | None = None, path: str | None = None, branch: str | None = None) -> dict:
        """모듈 이름이나 소스 파일 경로로 그 모듈의 폴더, feature, wiki 페이지를 찾는다."""
        return run("get_module", tools.get_module, name, path, branch)

    @server.tool()
    def find_cases(text: str | None = None, path: str | None = None, log: str | None = None,
                   function: str | None = None, limit: int = 5) -> dict:
        """비슷한 과거 결함 사례를 찾는다. 증상(text), 파일 경로, 로그, 함수 이름 중 하나 이상을 준다."""
        return run("find_cases", tools.find_cases, text, path, log, function, limit)

    @server.tool()
    def save(kind: str, id: str, data: dict) -> dict:
        """로그 분석과 사람의 정정을 저장한다. kind=log_analysis, id는 분석 번호(같은 id면 보낸 항목만 갱신).
        data: issue_key, build, symptom, suspected_cause, files(목록), log_text, correction,
        correction_type(case: 이 건의 원인 정정 | general: 일반 지식 | method: 분석 방법)."""
        return run("save", tools.save, kind, id, data)

    return server


def build_app(config, tokens: list):
    app = create_server(config).streamable_http_app(
        stateless_http=True, transport_security=transport_security(config.mcp), host=config.mcp.host)
    return BearerAuth(app, tokens) if config.mcp.auth_enabled else app


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mcp_server.server", description="L1 지식 MCP 서버")
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_config(args.config)
        tokens = read_tokens(config)
        check_startup(config, tokens)
    except (ConfigError, StartupError, OSError) as error:
        log.error("시작하지 않음: %s", error)
        return 1
    app = build_app(config, tokens)
    setup_logging(tokens)  # SDK가 바꾼 로깅 설정 위에 마스킹 handler를 다시 건다
    uvicorn.run(app, host=config.mcp.host, port=config.mcp.port, log_config=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
