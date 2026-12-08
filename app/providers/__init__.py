from __future__ import annotations

import os
from pathlib import Path

from .base import Completion, Provider, ProviderError, ProviderMiss
from .fake import FakeProvider
from .ollama import OllamaProvider
from .openai_compat import OpenAICompatProvider
from .replay import ReplayProvider

FIXTURE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "fixtures"


def _record_backend() -> Provider:
    """record 模式背后的真实模型。

    优先使用 TRIAGE_BASE_URL 指向的 OpenAI 兼容端点（云端免费额度），
    其次才退回本地 ollama。这样录制不依赖本地权重下载。
    """
    base_url = os.getenv("TRIAGE_BASE_URL", "")
    api_key = os.getenv("TRIAGE_API_KEY", "")
    model = os.getenv("TRIAGE_MODEL", "")
    if base_url and api_key and model:
        return build_openai_compat()
    return OllamaProvider(model=os.getenv("TRIAGE_OLLAMA_MODEL", "qwen2.5:7b"))


def build_openai_compat() -> OpenAICompatProvider:
    base_url = os.getenv("TRIAGE_BASE_URL", "")
    api_key = os.getenv("TRIAGE_API_KEY", "")
    model = os.getenv("TRIAGE_MODEL", "")
    if not (base_url and api_key and model):
        raise ProviderError("openai 模式需要 TRIAGE_BASE_URL / TRIAGE_API_KEY / TRIAGE_MODEL")
    # HTTP 客户端超时必须大于业务层 wait_for，否则业务层拿不到 httpx 的错误语义
    timeout = float(os.getenv("TRIAGE_TIMEOUT", "25"))
    return OpenAICompatProvider(base_url, api_key, model, timeout=timeout + 5)


def build_provider(mode: str | None = None) -> Provider:
    """mode: replay | ollama | openai | record | fake

    record 表示走真实模型并同时录制，供后续回放。
    fake 仅用于链路自测，不产生可引用指标。
    """
    mode = (mode or os.getenv("TRIAGE_PROVIDER", "replay")).lower()

    if mode == "fake":
        return FakeProvider()

    if mode == "ollama":
        return OllamaProvider(model=os.getenv("TRIAGE_OLLAMA_MODEL", "qwen2.5:7b"))

    if mode == "openai":
        return build_openai_compat()

    if mode == "record":
        # 录制后端优先级：openai 兼容端点 > ollama。
        # 端点通常是云端免费额度，结构化输出合规率远高于本地 7B；
        # ollama 只在完全没有端点时兜底，用于离线环境。
        return ReplayProvider(FIXTURE_DIR, fallback=_record_backend())

    return ReplayProvider(FIXTURE_DIR)


__all__ = [
    "Completion",
    "Provider",
    "ProviderError",
    "ProviderMiss",
    "ReplayProvider",
    "OllamaProvider",
    "OpenAICompatProvider",
    "FakeProvider",
    "build_provider",
]
