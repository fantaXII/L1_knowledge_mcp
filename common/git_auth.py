"""Git HTTPS 인증 (spec §2.3). 토큰은 임시 GIT_ASKPASS 스크립트와 환경 변수로만 넘긴다."""
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

ASKPASS = '#!/bin/sh\ncase "$1" in\n  Username*) printf \'%s\\n\' "$KB_GIT_USER";;\n  *) printf \'%s\\n\' "$KB_GIT_TOKEN";;\nesac\n'


@contextmanager
def git_auth(secrets):
    """토큰은 환경 변수로만 넘긴다(명령행과 .git/config에 남지 않는다)."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if not secrets.get("GIT_TOKEN"):
        yield env
        return
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "askpass.sh"
        script.write_text(ASKPASS)
        script.chmod(0o700)
        yield {**env, "GIT_ASKPASS": str(script), "KB_GIT_USER": secrets.get("GIT_USER") or "x-access-token",
               "KB_GIT_TOKEN": secrets["GIT_TOKEN"]}
