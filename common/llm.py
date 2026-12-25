"""OpenAI 호환 Chat Completions 얇은 클라이언트 (spec §2.5)."""
import http.client
import json
import time
import urllib.error
import urllib.request

BACKOFF_SECONDS = (1, 3)


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, llm_config, api_key: str, sleep=time.sleep):
        self.config = llm_config
        self.api_key = api_key
        self.sleep = sleep

    def chat(self, messages, **extra) -> dict:
        """응답 JSON을 돌려준다. JSON 파싱 실패와 5xx/429는 최대 2회 재시도한다."""
        body = {"model": self.config.model, "messages": messages,
                self.config.token_param: self.config.max_output_tokens, **extra}
        request = urllib.request.Request(
            self.config.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
        )
        for delay in (*BACKOFF_SECONDS, None):
            try:
                with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as error:
                retry = error.code == 429 or error.code >= 500
                failure = f"HTTP {error.code}"
            except ValueError as error:
                retry, failure = True, f"응답 JSON 파싱 실패: {error}"
            except http.client.HTTPException as error:  # 응답 도중 연결이 끊김(IncompleteRead 등)
                retry, failure = True, f"응답 수신 실패: {error!r}"
            except OSError as error:  # 연결 실패, timeout
                retry, failure = False, str(error)
            if not retry or delay is None:
                raise LLMError(f"LLM 요청 실패: {failure}")
            self.sleep(delay)

    def probe_tool_choice_required(self) -> bool:
        """check_connections용: tool_choice="required"를 주면 도구 호출이 돌아오는가."""
        tool = {"type": "function", "function": {
            "name": "ping", "description": "Reply by calling this tool.",
            "parameters": {"type": "object", "properties": {}}}}
        response = self.chat([{"role": "user", "content": "ping"}], tools=[tool], tool_choice="required")
        try:
            return bool(response["choices"][0]["message"].get("tool_calls"))
        except (KeyError, IndexError, TypeError, AttributeError):
            return False
