"""OpenAI 兼容端点后端。

base_url 指到任何兼容 /v1/chat/completions 的服务即可，
包括本地网关、各家云厂商的免费额度、以及自建代理。
"""

from __future__ import annotations

import httpx

from .base import Completion, Provider, ProviderError


class OpenAICompatProvider:
    name = "openai_compat"

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"timeout after {self.timeout}s") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"transport error: {exc}") from exc

        if resp.status_code >= 400:
            raise ProviderError(f"http {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"unexpected payload: {str(data)[:300]}") from exc

        tokens = int((data.get("usage") or {}).get("total_tokens", 0))
        return Completion(text=text, tokens=tokens, model=data.get("model", self.model))
