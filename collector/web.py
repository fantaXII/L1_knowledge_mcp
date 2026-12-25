"""JIRA·GitHub REST 호출 공통부: 짧은 재시도, 본문·헤더를 담지 않는 오류."""
import time
from urllib.parse import urlsplit

import requests

from common.llm import BACKOFF_SECONDS

TIMEOUT_SECONDS = 60


class HttpError(Exception):
    """메시지에는 상태와 주소만 담는다(응답 본문·헤더에 인증 정보가 섞일 수 있다)."""

    def __init__(self, status, url, reason=""):
        parts = urlsplit(url)
        super().__init__(f"HTTP {status or reason} {parts.hostname}{parts.path}")
        self.status = status


class Bearer(requests.auth.AuthBase):
    """세션 auth로 두면 다른 host로 redirect될 때 requests가 헤더를 지운다."""

    def __init__(self, token):
        self.token = token

    def __call__(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        return request


def make_session(auth=None) -> requests.Session:
    session = requests.Session()
    session.auth = auth
    return session


def get_json(session, url, params=None, sleep=time.sleep):
    """5xx/429는 최대 2회 재시도한다."""
    for delay in (*BACKOFF_SECONDS, None):
        try:
            response = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as error:
            raise HttpError(None, url, type(error).__name__) from None
        status = response.status_code
        if status < 300:
            try:
                return response.json()
            except ValueError:
                raise HttpError(None, url, "응답이 JSON이 아님") from None
        if not (status == 429 or status >= 500) or delay is None:
            raise HttpError(status, url)
        sleep(delay)
