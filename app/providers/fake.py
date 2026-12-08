"""测试替身：不调用任何模型，基于规则合成 JSON。

用途只有一个：在没有本地模型或 API 额度时，验证链路（幂等、状态机、
审计、评测脚本）是否跑得通，以及故障注入时降级是否生效。

它产出的数字不能写进简历，也不能当作评测结果。
真实指标必须来自录制回放或实际模型。
"""

from __future__ import annotations

import hashlib
import json

from .. import rules
from .base import Completion, Provider


class FakeProvider:
    name = "fake"
    model = "fake-rules-v0"

    def __init__(self, invalid_rate: float = 0.08):
        self.invalid_rate = invalid_rate

    async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
        digest = hashlib.sha256((key or user).encode("utf-8")).hexdigest()
        bucket = int(digest[:8], 16) / 0xFFFFFFFF

        # 固定比例返回非法 JSON，用来验证"修复重试 + 规则兜底"这条链
        if bucket < self.invalid_rate and not (key or "").endswith("#fix"):
            return Completion(text='{"type": "inquiry", "confidence": "high"', tokens=42, model=self.model)

        subject, body = "", ""
        for line in user.splitlines():
            if line.startswith("主题: "):
                subject = line[4:]
        if "正文:" in user:
            body = user.split("正文:", 1)[1]

        guess = rules.classify(subject, body)
        payload = {
            "type": guess.type,
            "priority": {"complaint": "p1", "chase": "p2", "inquiry": "p2"}.get(guess.type, "p3"),
            "confidence": 0.86 if guess.type != "unknown" else 0.4,
            "product": guess.product,
            "quantity": guess.quantity,
            "delivery_date": guess.delivery_date,
            "country": guess.country,
        }
        return Completion(text=json.dumps(payload, ensure_ascii=False), tokens=180, model=self.model)
