from .base import AnalysisProvider, MissingProviderConfig
from .openai_provider import OpenAIAnalysisProvider


def get_analysis_provider(model: str | None = None) -> AnalysisProvider:
    return OpenAIAnalysisProvider(model=model)
