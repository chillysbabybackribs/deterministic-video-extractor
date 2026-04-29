from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class MissingProviderConfig(RuntimeError):
    pass


class AnalysisProvider(ABC):
    @abstractmethod
    def analyze_video(
        self,
        *,
        metadata: dict[str, Any],
        transcript: dict[str, Any],
        preanalysis: dict[str, Any],
        analysis_mode: str = "standard",
        prompt_version: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def answer_question(
        self,
        *,
        question: str,
        metadata: dict[str, Any],
        analysis: dict[str, Any] | None,
        preanalysis: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError
