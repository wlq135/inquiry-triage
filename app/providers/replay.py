"""录制回放后端。

演示和评测都跑这个模式：调用历史被固化成文件，
同一份输入永远得到同一份输出，指标不会因为模型抽样而抖动。
"""

from __future__ import annotations

import json
from pathlib import Path

from .base import Completion, Provider, ProviderMiss


class ReplayProvider:
    name = "replay"

    def __init__(self, fixture_dir: Path, model: str = "recorded", fallback: Provider | None = None):
        self.dir = Path(fixture_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.fallback = fallback

    def _path(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
        if key is None:
            raise ProviderMiss("replay 模式必须提供 key（通常是邮件内容哈希）")

        path = self._path(key)
        if path.exists():
            payload = json.loads(path.read_text(encoding="utf-8"))
            return Completion(payload["text"], int(payload.get("tokens", 0)), payload.get("model", self.model))

        if self.fallback is None:
            raise ProviderMiss(f"没有录制文件: {path.name}")

        result = await self.fallback.complete(system, user, key=key)
        self.record(key, result)
        return result

    def record(self, key: str, result: Completion) -> None:
        self._path(key).write_text(
            json.dumps(
                {"text": result.text, "tokens": result.tokens, "model": result.model},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
