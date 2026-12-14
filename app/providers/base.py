from __future__ import annotations

import pathlib
from abc import ABC, abstractmethod


class ProviderError(Exception):
    pass


class STTProvider(ABC):
    """Speech-to-text provider interface."""

    @abstractmethod
    def transcribe(self, path: pathlib.Path, num_speakers: int | None = None, language_hint: str = "auto") -> list[dict]:
        """Transcribe audio at `path` with expected `num_speakers` and optional `language_hint`."""


class LLMProvider(ABC):
    """LLM summarization provider interface."""

    @abstractmethod
    def summarize(
        self,
        segments: list[dict],
        names: dict[str, str],
        section: str | None = None,
        style: str = "standard",
    ) -> dict:
        """Summarize transcript `segments` with optional speaker `names`, `section`, and `style`."""
