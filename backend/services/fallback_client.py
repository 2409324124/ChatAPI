from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from .turn_protocols import extract_text_content


@dataclass(frozen=True)
class FallbackChatResult:
    text: str
    model: str
    raw: dict[str, Any]


class FallbackChatClient:
    def __init__(
        self,
        *,
        enabled: bool,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        system_prompt: str = "",
    ):
        self.enabled = enabled
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = max(0.001, float(timeout_seconds or 60))
        self.system_prompt = system_prompt.strip()

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "FallbackChatClient":
        return cls(
            enabled=bool(config.get("fallback_enabled")),
            base_url=str(config.get("fallback_base_url") or ""),
            api_key=str(config.get("fallback_api_key") or ""),
            model=str(config.get("fallback_model") or ""),
            timeout_seconds=float(config.get("fallback_timeout_seconds") or 60),
            system_prompt=str(config.get("fallback_system_prompt") or ""),
        )

    def complete(
        self,
        *,
        request_data: dict[str, Any],
        request_format: str,
        input_text: str,
        request_model: str,
    ) -> FallbackChatResult:
        if not self.enabled:
            raise ValueError("fallback is disabled")
        if not self.base_url:
            raise ValueError("fallback_base_url is required")
        payload = {
            "model": self.model or request_model,
            "messages": self._build_messages(request_data, request_format, input_text),
            "stream": False,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urlrequest.Request(
            self._chat_completions_url(),
            data=body,
            headers=headers,
            method="POST",
        )
        try:
            with urlrequest.urlopen(req, timeout=self.timeout_seconds) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"fallback request failed: HTTP {error.code} {detail}") from error
        except (URLError, TimeoutError, json.JSONDecodeError) as error:
            raise RuntimeError(f"fallback request failed: {error}") from error
        return self.parse_chat_completion(raw)

    def _chat_completions_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        if self.base_url.endswith("/v1"):
            return f"{self.base_url}/chat/completions"
        return f"{self.base_url}/v1/chat/completions"

    def _build_messages(
        self,
        request_data: dict[str, Any],
        request_format: str,
        input_text: str,
    ) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        if request_format == "chat_completions" and isinstance(request_data.get("messages"), list):
            for item in request_data["messages"]:
                if isinstance(item, dict):
                    role = str(item.get("role") or "user")
                    content = extract_text_content(item.get("content")) or str(item.get("content") or "")
                    if content:
                        messages.append({"role": role, "content": content})
        elif request_format == "anthropic_messages" and isinstance(request_data.get("messages"), list):
            system = request_data.get("system")
            system_text = extract_text_content(system)
            if system_text:
                messages.append({"role": "system", "content": system_text})
            for item in request_data["messages"]:
                if isinstance(item, dict):
                    content = extract_text_content(item.get("content"))
                    if content:
                        messages.append({"role": str(item.get("role") or "user"), "content": content})
        if not messages or messages[-1].get("content") != input_text:
            messages.append({"role": "user", "content": input_text})
        return messages

    @staticmethod
    def parse_chat_completion(raw: dict[str, Any]) -> FallbackChatResult:
        choices = raw.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("fallback response missing choices")
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = message.get("content")
        if isinstance(content, list):
            text = extract_text_content(content)
        else:
            text = str(content or "")
        return FallbackChatResult(text=text, model=str(raw.get("model") or ""), raw=raw)
