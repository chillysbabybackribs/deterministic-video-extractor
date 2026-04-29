from __future__ import annotations


class Extractor:
    def can_handle(self, url: str) -> bool:
        raise NotImplementedError

    def extract(self, job_id: str, url: str) -> None:
        raise NotImplementedError
