"""本地 Ollama 后端。零成本、离线，适合反复跑评测。"""

from __future__ import annotations

import httpx

from .base import Completion, Provider, ProviderError


class OllamaProvider:
    name = "ollama"

    def __init__(self, model: str = "qwen2.5:7b", host: str = "http://127.0.0.1:11434", timeout: float = 60.0):
        self.model = model
        self.host = host.rstrip("/")
        self.timeout = timeout

    async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.host}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"timeout after {self.timeout}s") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"transport error: {exc}") from exc

        if resp.status_code >= 400:
            raise ProviderError(f"http {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        text = (data.get("message") or {}).get("content")
        if not text:
            raise ProviderError(f"empty content: {str(data)[:300]}")

        tokens = int(data.get("eval_count", 0)) + int(data.get("prompt_eval_count", 0))
        return Completion(text=text, tokens=tokens, model=self.model)
