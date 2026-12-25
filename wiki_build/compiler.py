"""llmwiki compile / lint 하위 프로세스 래퍼 (spec §4.2)."""
import os
import re
import subprocess
from pathlib import Path

# package.json으로 설치한 llmwiki
NODE_BIN = Path(__file__).resolve().parent.parent / "node_modules" / ".bin"
COMPILE = ["llmwiki", "compile", "--lang", "Korean", "--instructions", "./wiki-rules.md"]
LINT = ["llmwiki", "lint"]
ANSI = re.compile(r"\x1b\[[0-9;]*m")
FINDING = re.compile(r"\b(error|warning)\s+(/.*?\.md)(?::(\d+))?\s+(\S.*)")


class CompileError(Exception):
    pass


def build_env(config, api_key: str) -> dict:
    """PATH, HOME과 llmwiki에 필요한 변수만. 다른 API 키는 넘기지 않는다."""
    return {
        "PATH": f"{NODE_BIN}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
        "HOME": os.environ.get("HOME", "/"),
        "LLMWIKI_PROVIDER": "openai",
        "OPENAI_BASE_URL": config.llm.base_url,
        "LLMWIKI_MODEL": config.llm.model,
        "OPENAI_API_KEY": api_key,
        "LLMWIKI_MAX_TOKENS": str(config.llm.max_output_tokens),
        "LLMWIKI_EMBEDDINGS": "off",
        "LLMWIKI_OPENAI_TOKEN_PARAM": config.llm.token_param,
    }


def run_process(args, cwd, env):
    """기본 runner. (exit code, stdout+stderr)."""
    done = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, errors="replace")
    return done.returncode, done.stdout + done.stderr


def _run(runner, args, kb_data, env):
    try:
        code, output = runner(args, kb_data, env)
    except OSError as error:
        raise CompileError(f"{args[0]} 실행 실패: {error}") from error
    return code, ANSI.sub("", output)


def compile_wiki(kb_data, env, runner=run_process) -> list:
    """실패하면 CompileError. exit 0이어도 `will retry`, `Frozen` 줄은 경고로 돌려준다."""
    code, output = _run(runner, COMPILE, kb_data, env)
    if code != 0:
        raise CompileError(f"llmwiki compile exit {code}: {output.strip()[-2000:]}")
    return [line.strip() for line in output.splitlines() if "will retry" in line or "Frozen" in line]


def lint_wiki(kb_data, env, runner=run_process) -> list:
    """[{severity, path, line, message}]. lint 오류가 있으면 exit 1이 정상이다."""
    code, output = _run(runner, LINT, kb_data, env)
    findings = [{"severity": m[1], "path": m[2], "line": int(m[3]) if m[3] else None, "message": m[4].strip()}
                for m in map(FINDING.search, output.splitlines()) if m]
    if code != 0 and not findings:
        raise CompileError(f"llmwiki lint exit {code}: {output.strip()[-2000:]}")
    return findings
