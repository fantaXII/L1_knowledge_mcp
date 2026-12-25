"""시크릿 로더와 마스킹 (spec §2.3). 값은 config.yaml 옆의 .env에서만 읽는다."""
import logging
from pathlib import Path


def load_env(config_dir, keys) -> dict:
    """.env에서 keys에 있는 것만 돌려준다. 없거나 빈 값은 빠진다.

    JIRA_PAT이 있으면 JIRA_USER/JIRA_PASSWORD는 버린다.
    """
    path = Path(config_dir) / ".env"
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.strip().partition("=")
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if sep and value and key in keys:
                values[key] = value
    if values.get("JIRA_PAT"):
        values.pop("JIRA_USER", None)
        values.pop("JIRA_PASSWORD", None)
    return values


def redact_secrets(text: str, secrets) -> str:
    # 긴 값부터 바꿔야 다른 값을 포함한 시크릿의 나머지가 남지 않는다.
    for secret in sorted((s for s in secrets if s and len(s) >= 4), key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


class RedactingFormatter(logging.Formatter):
    """메시지와 예외 traceback을 포함한 최종 출력 전체를 마스킹한다."""

    def __init__(self, secrets=(), fmt="%(asctime)s %(levelname)s %(name)s: %(message)s"):
        super().__init__(fmt)
        self.secrets = list(secrets)

    def format(self, record):
        return redact_secrets(super().format(record), self.secrets)


def setup_logging(secrets=()):
    """CLI 진입점에서 한 번 부른다."""
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(secrets))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
