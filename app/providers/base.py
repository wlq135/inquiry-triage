"""模型调用的统一抽象。

三种后端共用一套接口：
  - ollama        本地跑，零成本，离线
  - openai_compat 任意 OpenAI 兼容端点（含各家免费额度）
  - replay        读录制文件，不联网、不花钱、结果可复现

这样评测、演示、回归测试用的是同一份真实调用记录，
而不是每次重新请求模型导致数字漂移。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class ProviderError(RuntimeError):
    pass


class ProviderMiss(ProviderError):
    """回放模式下没有对应录制文件。"""


@dataclass
class Completion:
    text: str
    tokens: int
    model: str


class Provider(Protocol):
    name: str
    model: str

    async def complete(self, system: str, user: str, key: str | None = None) -> Completion: ...
