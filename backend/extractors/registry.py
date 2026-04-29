from __future__ import annotations

from .base import Extractor
from .youtube import YouTubeExtractor


EXTRACTORS: list[Extractor] = [
    YouTubeExtractor(),
]


def get_extractor(url: str) -> Extractor | None:
    for extractor in EXTRACTORS:
        if extractor.can_handle(url):
            return extractor
    return None
