from __future__ import annotations

import os
import pathlib

from .base import LLMProvider, ProviderError, STTProvider
from .gemini import GeminiLLMProvider
from .sarvam import SarvamSTTProvider


def get_stt_provider() -> STTProvider:
    name = os.environ.get("STT_PROVIDER", "sarvam").strip().lower()
    if name == "sarvam":
        return SarvamSTTProvider()
    raise ProviderError(f"Unknown STT_PROVIDER: {name}")


def get_llm_provider() -> LLMProvider:
    name = os.environ.get("LLM_PROVIDER", "gemini").strip().lower()
    if name == "gemini":
        return GeminiLLMProvider()
    raise ProviderError(f"Unknown LLM_PROVIDER: {name}")


def transcribe(path: pathlib.Path, num_speakers: int | None = None, language_hint: str = "auto") -> list[dict]:
    provider = get_stt_provider()
    try:
        return provider.transcribe(path, num_speakers, language_hint=language_hint)
    except TypeError:
        return provider.transcribe(path, num_speakers)


def summarize(
    segments: list[dict],
    names: dict[str, str],
    section: str | None = None,
    style: str = "standard",
) -> dict:
    provider = get_llm_provider()
    try:
        return provider.summarize(segments, names, section=section, style=style)
    except TypeError:
        if section is not None:
            return provider.summarize(segments, names, section=section)
        return provider.summarize(segments, names)


__all__ = [
    "ProviderError",
    "STTProvider",
    "LLMProvider",
    "SarvamSTTProvider",
    "GeminiLLMProvider",
    "get_stt_provider",
    "get_llm_provider",
    "transcribe",
    "summarize",
]
