"""LLM-клиент (OpenAI-совместимый): стриминговые ответы чата и учёт токенов.

Обобщение прежнего RAG-клиента: не знает про домен, работает только
с конфигом AIConfig. usage приходит в последнем чанке стрима и сохраняется
в self.last_usage для записи в хранилище.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx

from docapp.ai.config import AIConfig


class LLMClient:
    """Клиент к OpenAI-совместимому API (RouterAI) для стримингового чата.

    Только стриминг: POST {base_url}/chat/completions с stream=True.
    transport передаётся для тестов (httpx.MockTransport).
    """

    def __init__(
        self, config: AIConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.config = config
        self.transport = transport
        self.last_usage: dict[str, int] | None = None
        # Полный usage последнего нестримингового ответа: RouterAI кладёт туда
        # стоимость, а она нужна критерию цены ответа в «Приказах».
        self.last_raw_usage: dict | None = None

    async def stream_chat(
        self, messages: list[dict], temperature: float = 0.1
    ) -> AsyncIterator[str]:
        """Отправить messages в /chat/completions и отдавать токены ответа.

        Перед каждым вызовом self.last_usage сбрасывается в None. OpenAI-
        совместимые API шлют usage в последнем чанке ({"usage": {...}}) —
        если такой чанк встретился, usage сохраняется в self.last_usage,
        иначе остаётся None.
        """
        self.last_usage = None
        url = f"{self.config.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        payload = {
            "model": self.config.llm_model,
            "messages": messages,
            "stream": True,
            "temperature": temperature,
        }
        async with httpx.AsyncClient(timeout=120.0, transport=self.transport) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    raise RuntimeError(
                        f"LLM API ошибка {resp.status_code}: {body[:200]}"
                    )
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    if line == "data: [DONE]":
                        break
                    if line.startswith("data: "):
                        line = line[6:]
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    usage = chunk.get("usage")
                    if usage:
                        self.last_usage = {
                            "prompt_tokens": usage["prompt_tokens"],
                            "completion_tokens": usage["completion_tokens"],
                        }
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    content = delta.get("content")
                    if content:
                        yield content

    async def complete_chat(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        reasoning_enabled: bool | None = None,
        timeout: float = 120.0,
        provider: str | None = None,
    ) -> str:
        """Один нестриминговый ответ; для «Приказов» — строгий JSON.

        `reasoning_enabled=False` добавляет RouterAI поле
        `reasoning: {"enabled": false}`. Стриминговый `stream_chat` остаётся
        прежним и этот параметр не посылает.
        """
        self.last_usage = None
        self.last_raw_usage = None
        url = f"{self.config.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        payload: dict = {
            "model": self.config.llm_model,
            "messages": messages,
            "stream": False,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if reasoning_enabled is not None:
            payload["reasoning"] = {"enabled": bool(reasoning_enabled)}
        if provider:
            # Для RouterAI это жёсткий whitelist: fallback на другого провайдера
            # (в частности, BytePlus) не произойдёт.
            payload["provider"] = {"only": [provider]}
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                body = resp.text
                raise RuntimeError(
                    f"LLM API ошибка {resp.status_code}: {body[:200]}"
                )
            try:
                data = resp.json()
            except ValueError as exc:
                raise RuntimeError("LLM API вернул ответ не в JSON") from exc
        usage = data.get("usage")
        if isinstance(usage, dict):
            self.last_raw_usage = usage
            self.last_usage = {
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
            }
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("LLM API вернул ответ без choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            return "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        return str(content or "")
