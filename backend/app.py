from __future__ import annotations

import json
import hashlib
import logging
import re
import shutil
import threading
import time
from collections import Counter
from csv import DictWriter
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from yt_dlp import YoutubeDL

from backend.extractors.registry import get_extractor
from backend.extractors.youtube import (
    build_preanalysis,
    build_transcript_sections,
    choose_caption,
    clean_section_title,
    compact_metadata,
    detect_platform,
    disambiguate_section_titles,
    download_caption,
    download_video_artifact,
    extract_caption_artifact,
    fetch_info,
    format_duration,
    has_procedural_language,
    is_supported_youtube_video_url,
    parse_vtt,
    preanalysis_artifact,
    result_artifact,
    sync_preanalysis_artifact,
    transcript_chunks_for_export,
    transcript_section_label,
    validate_transcript,
    write_failed_result,
)
from backend.llm import MissingProviderConfig, get_analysis_provider
from backend.llm.routing import (
    AnalysisMode,
    ModelRoute,
    initial_route,
    model_output_cache_key,
    normalize_analysis_mode,
    should_escalate,
    escalation_route,
    transcript_hash,
    validation_cache_key,
)


ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
JOBS_DIR = DATA_DIR / "jobs"
SEARCHES_DIR = DATA_DIR / "searches"
ACCOUNT_ANALYSES_DIR = DATA_DIR / "account_analyses"
SESSION_EVIDENCE_DIR = DATA_DIR / "session_evidence"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
SEARCHES_DIR.mkdir(parents=True, exist_ok=True)
ACCOUNT_ANALYSES_DIR.mkdir(parents=True, exist_ok=True)
SESSION_EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

JobStatus = Literal["queued", "fetching", "extracting", "indexed", "partial", "failed"]
AccountAnalysisStatus = Literal["queued", "collecting", "extracting", "analyzing", "complete", "partial", "failed"]
ExtractionMode = Literal["yt_dlp", "extension", "hybrid"]
ACCOUNT_ANALYSIS_STALE_SECONDS = 60 * 60
SESSION_EVIDENCE_STALE_SECONDS = 15 * 60
SESSION_EVIDENCE_FUTURE_TOLERANCE_SECONDS = 5 * 60
MAX_SESSION_EVIDENCE_BYTES = 50_000_000
MAX_SESSION_DESCRIPTION_CHARS = 10_000
MAX_SESSION_LINKS = 50
MAX_SESSION_CHAPTERS = 100
MAX_SESSION_STRING_CHARS = 20_000
SESSION_EVIDENCE_RATE_LIMIT = 10
SESSION_EVIDENCE_RATE_WINDOW_SECONDS = 60

logger = logging.getLogger(__name__)
_session_rate_limit: dict[str, list[float]] = {}
_session_rate_limit_lock = threading.Lock()
_session_dedupe_lock = threading.Lock()

app = FastAPI(title="Video Intelligence API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ExtractionRequest(BaseModel):
    url: str | None = None
    urls: list[str] | None = None
    goal: str = Field(default="Extract transcript and useful details", max_length=500)
    extraction_mode: ExtractionMode = "yt_dlp"
    search_session_id: str | None = None
    discovery_query: str | None = None
    discovery_source: Literal["youtube_search", "youtube_account", "youtube_account_analysis"] | None = None
    account_analysis_id: str | None = None
    account_source: "AccountSource | None" = None
    selected_candidate: "SearchResultCandidate | None" = None
    selected_candidates: list["SearchResultCandidate"] | None = None


class SearchRequest(BaseModel):
    query: str = Field(default="", max_length=200)


class AccountSearchRequest(BaseModel):
    url: str = Field(default="", max_length=500)


class AccountAnalysisRequest(BaseModel):
    url: str = Field(default="", max_length=500)
    limit: int = Field(default=10, ge=1, le=10)


class AccountSource(BaseModel):
    account_name: str
    account_url: str
    account_id: str | None = None
    account_handle: str | None = None


class SearchResultCandidate(BaseModel):
    title: str
    url: str
    channel: str
    thumbnail: str
    duration: str
    duration_string: str | None = None
    platform: Literal["youtube"] = "youtube"
    upload_date: str | None = None
    timestamp: int | None = None
    view_count: int | None = None


class SearchSession(BaseModel):
    id: str
    query: str
    source: Literal["youtube_search", "youtube_account"] = "youtube_search"
    created_at: str
    candidates: list[SearchResultCandidate] = Field(default_factory=list)
    selected_candidate_url: str | None = None
    selected_job_id: str | None = None
    selected_job_ids: list[str] = Field(default_factory=list)


class JobBatchResponse(BaseModel):
    job_ids: list[str]


class SearchResponse(BaseModel):
    search_id: str | None
    query: str
    source: Literal["youtube_search"] = "youtube_search"
    candidates: list[SearchResultCandidate] = Field(default_factory=list)


class AccountSearchResponse(BaseModel):
    account_id: str
    account_name: str
    account_url: str
    candidates: list[SearchResultCandidate] = Field(default_factory=list)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class JobRecord(BaseModel):
    id: str
    url: str
    goal: str
    status: JobStatus
    progress: int
    title: str | None = None
    creator: str | None = None
    platform: str | None = None
    duration: str | None = None
    error: str | None = None
    created_at: str
    updated_at: str
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, str]] = Field(default_factory=list)
    search_session_id: str | None = None
    discovery_query: str | None = None
    discovery_source: Literal["youtube_search", "youtube_account", "youtube_account_analysis"] | None = None
    account_analysis_id: str | None = None
    account_source: AccountSource | None = None
    selected_candidate: SearchResultCandidate | None = None
    selected_job_ids: list[str] = Field(default_factory=list)
    extraction_mode: ExtractionMode = "yt_dlp"
    evidence_sources: list[dict[str, Any]] = Field(default_factory=list)


class AccountIdentity(BaseModel):
    name: str
    url: str
    id: str | None = None
    handle: str | None = None


class AccountAnalysisRecord(BaseModel):
    id: str
    url: str
    platform: Literal["youtube"] = "youtube"
    status: AccountAnalysisStatus
    created_at: str
    updated_at: str
    account: AccountIdentity
    video_candidates: list[dict[str, Any]] = Field(default_factory=list)
    job_ids: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    llm_summary: dict[str, Any] | None = None
    warnings: list[dict[str, str]] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


Confidence = Literal["high", "medium", "low"]
WarningSeverity = Literal["info", "warning", "error"]


class SessionEvidenceWarning(StrictModel):
    code: str = Field(min_length=1, max_length=80)
    message: str = Field(min_length=1, max_length=500)
    severity: WarningSeverity


class SessionEvidenceValue(StrictModel):
    value: str = Field(min_length=1, max_length=MAX_SESSION_STRING_CHARS)
    confidence: Confidence


class SessionEvidenceCapabilities(StrictModel):
    can_view_transcript: bool
    can_expand_description: bool
    can_view_metadata: bool
    is_authenticated: bool | None


class SessionEvidenceLink(StrictModel):
    text: str | None = Field(default=None, max_length=500)
    url: str = Field(min_length=1, max_length=2000)
    confidence: Confidence


class SessionEvidenceChapter(StrictModel):
    title: str = Field(min_length=1, max_length=500)
    start_text: str = Field(min_length=1, max_length=80)
    start_seconds: float | None = None
    confidence: Confidence


class SessionEvidenceTranscriptSegment(StrictModel):
    start_text: str = Field(min_length=1, max_length=80)
    start_seconds: float | None = None
    text: str = Field(min_length=1)
    confidence: Confidence


class SessionEvidenceTranscript(StrictModel):
    language: str | None = Field(default=None, max_length=80)
    confidence: Confidence
    segments: list[SessionEvidenceTranscriptSegment] = Field(default_factory=list)


class SessionEvidenceWatch(StrictModel):
    title: SessionEvidenceValue | None = None
    channel_name: SessionEvidenceValue | None = None
    channel_url: SessionEvidenceValue | None = None
    view_count_text: SessionEvidenceValue | None = None
    published_date_text: SessionEvidenceValue | None = None
    duration_text: SessionEvidenceValue | None = None
    description_text: SessionEvidenceValue | None = None
    description_links: list[SessionEvidenceLink] = Field(default_factory=list, max_length=MAX_SESSION_LINKS)
    chapters: list[SessionEvidenceChapter] = Field(default_factory=list, max_length=MAX_SESSION_CHAPTERS)
    transcript: SessionEvidenceTranscript | None = None


class SessionEvidenceInput(StrictModel):
    schema_version: Literal[1]
    source: Literal["browser_extension"]
    platform: Literal["youtube"]
    page_type: Literal["watch", "channel"]
    evidence_scope: Literal["single_page"] | None = None
    url: str = Field(min_length=1, max_length=2000)
    canonical_url: str | None = Field(default=None, max_length=2000)
    video_id: str | None = Field(default=None, max_length=64)
    channel_id: str | None = Field(default=None, max_length=128)
    collected_at: str = Field(min_length=1, max_length=80)
    extension_version: str = Field(min_length=1, max_length=80)
    capabilities: SessionEvidenceCapabilities
    watch: SessionEvidenceWatch | None = None
    warnings: list[SessionEvidenceWarning] = Field(default_factory=list, max_length=50)


class SessionEvidenceIngestRequest(StrictModel):
    evidence: SessionEvidenceInput


class SessionEvidenceFreshness(StrictModel):
    evidence_age_seconds: int = Field(ge=0)
    is_stale: bool
    stale_after_seconds: int = Field(ge=0)


class StoredSessionEvidence(SessionEvidenceInput):
    page_type: Literal["watch"]
    evidence_scope: Literal["single_page"]
    canonical_url: str = Field(min_length=1, max_length=2000)
    video_id: str = Field(min_length=1, max_length=64)
    evidence_id: str = Field(min_length=1, max_length=128)
    received_at: str = Field(min_length=1, max_length=80)
    freshness: SessionEvidenceFreshness
    integrity: Literal["validated", "degraded"]
    dedupe_key: str = Field(min_length=1, max_length=128)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def job_file(job_id: str) -> Path:
    return job_dir(job_id) / "job.json"


def search_dir(search_id: str) -> Path:
    return SEARCHES_DIR / search_id


def search_file(search_id: str) -> Path:
    return search_dir(search_id) / "search.json"


def account_analysis_dir(analysis_id: str) -> Path:
    return ACCOUNT_ANALYSES_DIR / analysis_id


def account_analysis_file(analysis_id: str) -> Path:
    return account_analysis_dir(analysis_id) / "analysis.json"


def session_evidence_dir(evidence_id: str) -> Path:
    return SESSION_EVIDENCE_DIR / evidence_id


def session_evidence_file(evidence_id: str) -> Path:
    return session_evidence_dir(evidence_id) / "session_evidence.json"


def session_evidence_index_file() -> Path:
    return SESSION_EVIDENCE_DIR / "index.json"


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(make_json_safe(payload), indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_optional_json(job_id: str, filename: str) -> Any | None:
    path = job_dir(job_id) / filename
    if not path.exists():
        return None
    return read_json(path)


def make_json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        pass

    if isinstance(value, dict):
        return {str(key): make_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [make_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return str(value)


def warning_payload(code: str, message: str, severity: str = "warning") -> dict[str, str]:
    return {"code": code, "message": message, "severity": severity}


FORBIDDEN_SESSION_EVIDENCE_KEYS = {
    "cookie",
    "cookies",
    "authorization",
    "auth",
    "token",
    "access_token",
    "refresh_token",
    "session",
    "sid",
    "csrf",
    "credential",
    "credentials",
    "password",
    "email",
    "header",
    "headers",
    "request",
    "request_body",
    "body",
    "localstorage",
    "sessionstorage",
    "dom",
    "html",
    "sapisid",
    "ssid",
    "hsid",
    "login_info",
}


def session_evidence_error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": code, "message": message, "integrity": "rejected"},
    )


def rate_limit_error() -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "error": "RATE_LIMIT_EXCEEDED",
            "message": "Too many session evidence submissions. Please try again shortly.",
        },
    )


def check_session_evidence_rate_limit(request: Request) -> bool:
    client_key = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _session_rate_limit_lock:
        recent = [
            timestamp
            for timestamp in _session_rate_limit.get(client_key, [])
            if now - timestamp < SESSION_EVIDENCE_RATE_WINDOW_SECONDS
        ]
        if len(recent) >= SESSION_EVIDENCE_RATE_LIMIT:
            _session_rate_limit[client_key] = recent
            return False
        recent.append(now)
        _session_rate_limit[client_key] = recent
        return True


def assert_no_forbidden_session_evidence_keys(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9_]", "", str(key).lower())
            if normalized in FORBIDDEN_SESSION_EVIDENCE_KEYS:
                raise ValueError(f"Forbidden session evidence key at {path}.{key}")
            assert_no_forbidden_session_evidence_keys(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            assert_no_forbidden_session_evidence_keys(item, f"{path}[{index}]")


def validate_session_evidence_limits(evidence: SessionEvidenceInput) -> None:
    if evidence.evidence_scope and evidence.evidence_scope != "single_page":
        raise ValueError("Only single_page session evidence is supported.")
    if evidence.page_type != "watch":
        raise ValueError("Only YouTube watch-page session evidence is supported in this phase.")
    if not evidence.watch:
        raise ValueError("watch evidence is required for YouTube watch pages.")
    if (
        evidence.watch.description_text
        and len(evidence.watch.description_text.value) > MAX_SESSION_DESCRIPTION_CHARS
    ):
        raise ValueError("description_text exceeds the maximum allowed length.")


def parse_session_collected_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("collected_at must be a valid ISO timestamp.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def youtube_video_id_from_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(value)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        video_id = parsed.path.strip("/")
        return video_id if video_id and "/" not in video_id else None
    if host not in {"youtube.com", "m.youtube.com"}:
        return None
    if parsed.path != "/watch":
        return None
    return parse_qs(parsed.query).get("v", [None])[0]


def validate_session_evidence_identity(evidence: SessionEvidenceInput) -> str:
    if evidence.platform != "youtube":
        raise ValueError("Only YouTube session evidence is supported.")
    if evidence.page_type != "watch" or not evidence.video_id:
        raise ValueError("YouTube watch-page evidence requires video_id.")
    url_video_id = youtube_video_id_from_url(evidence.url)
    canonical_video_id = youtube_video_id_from_url(evidence.canonical_url) if evidence.canonical_url else None
    if not url_video_id or url_video_id != evidence.video_id:
        raise ValueError("Evidence video_id does not match the submitted page URL.")
    if canonical_video_id and canonical_video_id != evidence.video_id:
        raise ValueError("Evidence video_id does not match canonical_url.")
    return evidence.video_id


def canonical_youtube_watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def stable_json_hash(payload: Any) -> str:
    text = json.dumps(make_json_safe(payload), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def session_dedupe_key(video_id: str, collected_at: datetime, extension_version: str) -> str:
    minute_epoch = int(collected_at.timestamp() // 60) * 60
    raw = f"youtube:{video_id}:{minute_epoch}:{extension_version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_session_evidence_index() -> dict[str, Any]:
    path = session_evidence_index_file()
    if not path.exists():
        return {"dedupe_keys": {}}
    try:
        payload = read_json(path)
    except json.JSONDecodeError:
        return {"dedupe_keys": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("dedupe_keys"), dict):
        return {"dedupe_keys": {}}
    return payload


def save_session_evidence_index(index: dict[str, Any]) -> None:
    write_json(session_evidence_index_file(), index)


def session_evidence_artifact(job_id: str) -> dict[str, str]:
    return {
        "title": "Sanitized session evidence",
        "kind": "JSON",
        "path": f"data/jobs/{job_id}/session_evidence.json",
        "detail": "User-session evidence sanitized and validated by the backend.",
    }


def latest_session_evidence_for_video(video_id: str) -> dict[str, Any] | None:
    matches: list[tuple[str, dict[str, Any]]] = []
    for path in SESSION_EVIDENCE_DIR.glob("*/session_evidence.json"):
        try:
            evidence = read_json(path)
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(evidence, dict) or evidence.get("video_id") != video_id:
            continue
        collected_at = str(evidence.get("collected_at") or "")
        matches.append((collected_at, evidence))
    for _collected_at, evidence in sorted(matches, key=lambda item: item[0], reverse=True):
        validated = validate_stored_session_evidence_for_attachment(evidence)
        if validated is not None:
            return validated
    return None


def session_evidence_is_attachable(evidence: dict[str, Any]) -> bool:
    return validate_stored_session_evidence_for_attachment(evidence) is not None


def validate_stored_session_evidence_for_attachment(evidence: Any) -> dict[str, Any] | None:
    if not isinstance(evidence, dict):
        return None
    try:
        assert_no_forbidden_session_evidence_keys(evidence)
        stored = StoredSessionEvidence.model_validate(evidence)
        validate_session_evidence_limits(stored)
        validate_session_evidence_identity(stored)
        parse_session_collected_at(stored.collected_at)
        parse_session_collected_at(stored.received_at)
    except (ValidationError, ValueError):
        return None
    return stored.model_dump(mode="json", exclude_none=True)


def attach_session_evidence_to_job(job_id: str, source_id: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    empty_source = {
        "source": "browser_extension",
        "status": "skipped",
        "collected_at": None,
        "warnings": [],
    }
    evidence = latest_session_evidence_for_video(source_id)
    if not evidence:
        return None, empty_source
    if not session_evidence_is_attachable(evidence):
        return None, empty_source
    write_json(job_dir(job_id) / "session_evidence.json", evidence)
    warnings = evidence.get("warnings") if isinstance(evidence.get("warnings"), list) else []
    status = "partial" if evidence.get("integrity") == "degraded" else "complete"
    return evidence, {
        "source": "browser_extension",
        "status": status,
        "collected_at": evidence.get("collected_at"),
        "warnings": warnings,
    }


def yt_dlp_evidence_source(warnings: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "source": "yt_dlp",
        "status": "partial" if warnings else "complete",
        "collected_at": now_iso(),
        "warnings": warnings,
    }


def save_job(job: JobRecord) -> None:
    write_json(job_file(job.id), job.model_dump())


def load_job(job_id: str) -> JobRecord:
    path = job_file(job_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Job not found")
    return JobRecord.model_validate(read_json(path))


def save_account_analysis(analysis: AccountAnalysisRecord) -> None:
    write_json(account_analysis_file(analysis.id), analysis.model_dump())


def load_account_analysis(analysis_id: str) -> AccountAnalysisRecord:
    path = account_analysis_file(analysis_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Account analysis not found")
    return AccountAnalysisRecord.model_validate(read_json(path))


def update_account_analysis(analysis_id: str, **changes: Any) -> AccountAnalysisRecord:
    analysis = load_account_analysis(analysis_id)
    payload = analysis.model_dump()
    payload.update(changes)
    payload["updated_at"] = now_iso()
    next_analysis = AccountAnalysisRecord.model_validate(payload)
    save_account_analysis(next_analysis)
    return next_analysis


def update_job(job_id: str, **changes: Any) -> JobRecord:
    job = load_job(job_id)
    payload = job.model_dump()
    payload.update(changes)
    payload["updated_at"] = now_iso()
    next_job = JobRecord.model_validate(payload)
    save_job(next_job)
    return next_job


def save_search_session(session: SearchSession) -> None:
    write_json(search_file(session.id), session.model_dump())


def load_search_session(search_id: str) -> SearchSession:
    path = search_file(search_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Search session not found")
    return SearchSession.model_validate(read_json(path))


def update_search_session_selection(
    search_id: str,
    candidate_url: str | None,
    job_id: str | None = None,
    job_ids: list[str] | None = None,
) -> None:
    session = load_search_session(search_id)
    payload = session.model_dump()
    payload["selected_candidate_url"] = candidate_url
    if job_id is not None:
        payload["selected_job_id"] = job_id
    if job_ids is not None:
        payload["selected_job_ids"] = job_ids
        if job_id is None:
            payload["selected_job_id"] = job_ids[0] if job_ids else None
    save_search_session(SearchSession.model_validate(payload))


def create_job_record(
    *,
    url: str,
    goal: str,
    search_session_id: str | None,
    discovery_query: str | None,
    discovery_source: Literal["youtube_search", "youtube_account", "youtube_account_analysis"] | None,
    account_analysis_id: str | None = None,
    account_source: AccountSource | None,
    selected_candidate: SearchResultCandidate | None,
    extraction_mode: ExtractionMode = "yt_dlp",
    selected_job_ids: list[str] | None = None,
) -> JobRecord:
    if not get_extractor(url):
        raise HTTPException(status_code=400, detail="Only YouTube video URLs are supported in this version.")
    job = JobRecord(
        id=str(uuid4()),
        url=url,
        goal=goal,
        status="queued",
        progress=5,
        created_at=now_iso(),
        updated_at=now_iso(),
        search_session_id=search_session_id,
        discovery_query=discovery_query,
        discovery_source=discovery_source,
        account_analysis_id=account_analysis_id,
        account_source=account_source,
        selected_candidate=selected_candidate,
        selected_job_ids=selected_job_ids or [],
        extraction_mode=extraction_mode,
    )
    save_job(job)
    return job


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/jobs", response_model=JobRecord | JobBatchResponse)
def create_job(request: ExtractionRequest, background_tasks: BackgroundTasks) -> JobRecord | JobBatchResponse:
    if request.search_session_id:
        load_search_session(request.search_session_id)

    if request.urls is not None:
        urls = [str(url) for url in request.urls]
        if not urls:
            raise HTTPException(status_code=400, detail="At least one URL is required.")
        if len(urls) > 5:
            raise HTTPException(status_code=400, detail="Select up to 5 videos.")
        selected_candidates = request.selected_candidates or []
        if selected_candidates and len(selected_candidates) != len(urls):
            raise HTTPException(status_code=400, detail="selected_candidates must match urls.")

        jobs = [
            create_job_record(
                url=url,
                goal=request.goal,
                search_session_id=request.search_session_id,
                discovery_query=request.discovery_query,
                discovery_source=request.discovery_source,
                account_analysis_id=request.account_analysis_id,
                account_source=request.account_source,
                selected_candidate=selected_candidates[index] if index < len(selected_candidates) else None,
                extraction_mode=request.extraction_mode,
            )
            for index, url in enumerate(urls)
        ]
        job_ids = [job.id for job in jobs]
        for job in jobs:
            update_job(job.id, selected_job_ids=job_ids)
        if request.search_session_id:
            update_search_session_selection(
                request.search_session_id,
                selected_candidates[0].url if selected_candidates else urls[0],
                job_ids=job_ids,
            )
        for job in jobs:
            background_tasks.add_task(extract_video, job.id)
        return JobBatchResponse(job_ids=job_ids)

    if request.url is None:
        raise HTTPException(status_code=400, detail="A URL is required.")

    url = str(request.url)
    job = create_job_record(
        url=url,
        goal=request.goal,
        search_session_id=request.search_session_id,
        discovery_query=request.discovery_query,
        discovery_source=request.discovery_source,
        account_analysis_id=request.account_analysis_id,
        account_source=request.account_source,
        selected_candidate=request.selected_candidate,
        extraction_mode=request.extraction_mode,
        selected_job_ids=[],
    )
    if request.search_session_id:
        update_search_session_selection(
            request.search_session_id,
            request.selected_candidate.url if request.selected_candidate else url,
            job_id=job.id,
            job_ids=[job.id],
        )
    background_tasks.add_task(extract_video, job.id)
    return job


@app.post("/api/search", response_model=SearchResponse)
def search_videos(request: SearchRequest) -> SearchResponse:
    query = request.query.strip()
    if not query:
        return SearchResponse(search_id=None, query="", candidates=[])

    try:
        info = search_youtube(query)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "SEARCH_FAILED",
                "message": "yt-dlp search failed",
                "error": str(exc),
            },
        ) from exc

    entries = info.get("entries") or []
    results = [normalize_search_result(entry) for entry in entries[:10] if isinstance(entry, dict)]
    candidates = sorted(
        [result for result in results if result is not None],
        key=search_result_sort_key,
        reverse=True,
    )
    session = SearchSession(
        id=str(uuid4()),
        query=query,
        created_at=now_iso(),
        candidates=candidates,
    )
    save_search_session(session)
    return SearchResponse(search_id=session.id, query=query, candidates=candidates)


@app.post("/api/account-search", response_model=AccountSearchResponse)
def account_search(request: AccountSearchRequest) -> AccountSearchResponse:
    url = normalize_youtube_account_url(request.url)
    if not url:
        raise HTTPException(status_code=400, detail="A public YouTube account URL is required.")

    try:
        info = fetch_youtube_account(youtube_account_videos_url(url))
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "ACCOUNT_SEARCH_FAILED",
                "message": "yt-dlp account discovery failed",
                "error": str(exc),
            },
        ) from exc

    entries = info.get("entries") or []
    candidates = [
        result
        for result in (normalize_search_result(entry) for entry in entries[:20] if isinstance(entry, dict))
        if result is not None
    ]
    account_name = str(
        info.get("channel")
        or info.get("uploader")
        or info.get("title")
        or info.get("id")
        or "YouTube account"
    )
    account_url = str(info.get("webpage_url") or info.get("channel_url") or url)
    if account_url.endswith("/videos"):
        account_url = account_url.removesuffix("/videos")
    account_id = str(info.get("channel_id") or info.get("uploader_id") or info.get("id") or account_url)
    candidates = [
        candidate.model_copy(update={"channel": candidate.channel or account_name})
        for candidate in candidates
        if is_supported_youtube_video_url(candidate.url)
    ]
    return AccountSearchResponse(
        account_id=account_id,
        account_name=account_name,
        account_url=account_url,
        candidates=candidates,
    )


@app.post("/api/account-analysis", response_model=AccountAnalysisRecord)
def create_account_analysis(request: AccountAnalysisRequest, background_tasks: BackgroundTasks) -> AccountAnalysisRecord:
    url = normalize_youtube_account_url(request.url)
    if not url:
        raise HTTPException(status_code=400, detail="A public YouTube account URL is required.")

    analysis = AccountAnalysisRecord(
        id=str(uuid4()),
        url=url,
        status="queued",
        created_at=now_iso(),
        updated_at=now_iso(),
        account=AccountIdentity(
            name="YouTube account",
            url=url,
            id=None,
            handle=youtube_account_handle(url),
        ),
    )
    save_account_analysis(analysis)
    background_tasks.add_task(run_account_analysis, analysis.id, request.limit)
    return analysis


@app.get("/api/account-analysis/{analysis_id}", response_model=AccountAnalysisRecord)
def get_account_analysis(analysis_id: str) -> AccountAnalysisRecord:
    analysis = load_account_analysis(analysis_id)
    if account_analysis_is_stale(analysis):
        return finalize_account_analysis_failure(
            analysis_id,
            warning_payload(
                "ACCOUNT_ANALYSIS_STALE",
                "Account analysis was left in progress for too long and was finalized from available results.",
                "error",
            ),
        )
    return analysis


@app.post("/api/session-evidence")
async def ingest_session_evidence(request: Request) -> JSONResponse:
    if not check_session_evidence_rate_limit(request):
        return rate_limit_error()

    body = await request.body()
    if len(body) > MAX_SESSION_EVIDENCE_BYTES:
        return session_evidence_error(
            413,
            "SESSION_EVIDENCE_TOO_LARGE",
            "Session evidence payload exceeds the maximum allowed size.",
        )

    try:
        raw_payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return session_evidence_error(
            400,
            "SESSION_EVIDENCE_INVALID_JSON",
            "Session evidence payload must be valid JSON.",
        )

    try:
        assert_no_forbidden_session_evidence_keys(raw_payload)
        request_payload = SessionEvidenceIngestRequest.model_validate(raw_payload)
        evidence = request_payload.evidence
        validate_session_evidence_limits(evidence)
        video_id = validate_session_evidence_identity(evidence)
        collected_at = parse_session_collected_at(evidence.collected_at)
    except ValidationError as exc:
        return session_evidence_error(
            422,
            "SESSION_EVIDENCE_INVALID",
            str(exc.errors()[0].get("msg") if exc.errors() else "Session evidence failed validation."),
        )
    except ValueError as exc:
        code = "SESSION_EVIDENCE_INVALID"
        message = str(exc)
        if "Forbidden session evidence key" in message:
            code = "SESSION_EVIDENCE_FORBIDDEN_KEY"
        elif "video_id does not match" in message:
            code = "SESSION_EVIDENCE_PAGE_MISMATCH"
        return session_evidence_error(422, code, message)

    received_at = datetime.now(timezone.utc)
    age_seconds = int((received_at - collected_at).total_seconds())
    if age_seconds < -SESSION_EVIDENCE_FUTURE_TOLERANCE_SECONDS:
        return session_evidence_error(
            422,
            "SESSION_EVIDENCE_FUTURE_TIMESTAMP",
            "collected_at cannot be more than five minutes in the future.",
        )

    is_stale = age_seconds > SESSION_EVIDENCE_STALE_SECONDS
    warnings = [warning.model_dump() for warning in evidence.warnings]
    if is_stale:
        warnings.append(
            warning_payload(
                "SESSION_EVIDENCE_STALE",
                "Session evidence was older than the allowed freshness window.",
                "warning",
            )
        )
    integrity = "degraded" if warnings or is_stale else "validated"
    dedupe_key = session_dedupe_key(video_id, collected_at, evidence.extension_version)

    sanitized = evidence.model_dump(mode="json", exclude_none=True)
    sanitized["evidence_scope"] = "single_page"
    sanitized["canonical_url"] = canonical_youtube_watch_url(video_id)
    sanitized["warnings"] = warnings
    payload_hash = stable_json_hash(sanitized)
    response_payload = {
        "status": "accepted",
        "evidence_id": "",
        "video_id": video_id,
        "is_stale": is_stale,
        "evidence_age_seconds": max(age_seconds, 0),
        "integrity": integrity,
        "deduplicated": False,
        "warnings": warnings,
    }

    with _session_dedupe_lock:
        index = load_session_evidence_index()
        existing = index["dedupe_keys"].get(dedupe_key)
        if isinstance(existing, dict) and existing.get("evidence_id"):
            if existing.get("payload_hash") and existing.get("payload_hash") != payload_hash:
                logger.warning(
                    "DEDUPE_COLLISION_VARIANT evidence_id=%s video_id=%s dedupe_key_prefix=%s collected_at=%s",
                    existing.get("evidence_id"),
                    video_id,
                    dedupe_key[:12],
                    evidence.collected_at,
                )
            response_payload["evidence_id"] = existing["evidence_id"]
            response_payload["deduplicated"] = True
            return JSONResponse(content=response_payload)

        evidence_id = str(uuid4())
        stored = {
            **sanitized,
            "evidence_id": evidence_id,
            "received_at": received_at.isoformat(),
            "freshness": {
                "evidence_age_seconds": max(age_seconds, 0),
                "is_stale": is_stale,
                "stale_after_seconds": SESSION_EVIDENCE_STALE_SECONDS,
            },
            "integrity": integrity,
            "dedupe_key": dedupe_key,
        }
        assert_no_forbidden_session_evidence_keys(stored)
        write_json(session_evidence_file(evidence_id), stored)
        index["dedupe_keys"][dedupe_key] = {
            "evidence_id": evidence_id,
            "video_id": video_id,
            "collected_at": evidence.collected_at,
            "payload_hash": payload_hash,
        }
        save_session_evidence_index(index)

    response_payload["evidence_id"] = evidence_id
    return JSONResponse(content=response_payload)


@app.get("/api/jobs", response_model=list[JobRecord])
def list_jobs() -> list[JobRecord]:
    jobs = []
    for path in sorted(JOBS_DIR.glob("*/job.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        jobs.append(JobRecord.model_validate(read_json(path)))
    return jobs


@app.get("/api/jobs/{job_id}", response_model=JobRecord)
def get_job(job_id: str) -> JobRecord:
    return load_job(job_id)


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, str]:
    load_job(job_id)
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
    return {"status": "deleted", "id": job_id}


@app.delete("/api/jobs")
def clear_jobs() -> dict[str, int]:
    count = 0
    for path in JOBS_DIR.glob("*"):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            count += 1
    return {"deleted": count}


@app.get("/api/jobs/{job_id}/transcript")
def get_transcript(job_id: str) -> dict[str, Any]:
    path = job_dir(job_id) / "transcript.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Transcript artifact not found")
    return read_json(path)


@app.get("/api/artifacts/{job_id}/{artifact_name}")
def get_artifact(job_id: str, artifact_name: str) -> dict[str, Any]:
    allowed = {
        "result.json": job_dir(job_id) / "result.json",
        "metadata.json": job_dir(job_id) / "metadata.json",
        "raw_metadata.json": job_dir(job_id) / "raw_metadata.json",
        "transcript.json": job_dir(job_id) / "transcript.json",
        "preanalysis.json": job_dir(job_id) / "preanalysis.json",
        "analysis.json": job_dir(job_id) / "analysis.json",
        "session_evidence.json": job_dir(job_id) / "session_evidence.json",
    }
    path = allowed.get(artifact_name)
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return read_json(path)


@app.get("/api/artifact-files/{job_id}/{artifact_name}")
def get_artifact_file(job_id: str, artifact_name: str) -> FileResponse:
    load_job(job_id)
    if "/" in artifact_name or "\\" in artifact_name or not artifact_name.startswith("source_video."):
        raise HTTPException(status_code=404, detail="Artifact file not found")
    path = job_dir(job_id) / artifact_name
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact file not found")
    media_type = "video/mp4" if path.suffix.lower() == ".mp4" else "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=artifact_name)


@app.post("/api/jobs/{job_id}/preanalyze")
def preanalyze_job(job_id: str) -> dict[str, Any]:
    load_job(job_id)
    metadata_path = job_dir(job_id) / "metadata.json"
    transcript_path = job_dir(job_id) / "transcript.json"
    if not metadata_path.exists() or not transcript_path.exists():
        raise HTTPException(status_code=409, detail="Metadata and transcript are required for preanalysis")
    metadata = read_json(metadata_path)
    transcript = read_json(transcript_path)
    preanalysis = build_preanalysis(metadata, transcript)
    write_json(job_dir(job_id) / "preanalysis.json", preanalysis)
    sync_preanalysis_artifact(job_id)
    return preanalysis


@app.post("/api/jobs/{job_id}/analyze")
def analyze_job(job_id: str, analysis_mode: str = "standard") -> dict[str, Any]:
    load_job(job_id)
    metadata_path = job_dir(job_id) / "metadata.json"
    transcript_path = job_dir(job_id) / "transcript.json"
    preanalysis_path = job_dir(job_id) / "preanalysis.json"
    if not metadata_path.exists() or not transcript_path.exists():
        raise HTTPException(status_code=409, detail="Metadata and transcript are required for analysis")
    if not preanalysis_path.exists():
        preanalysis = build_preanalysis(read_json(metadata_path), read_json(transcript_path))
        write_json(preanalysis_path, preanalysis)
        sync_preanalysis_artifact(job_id)

    metadata = read_json(metadata_path)
    transcript = read_json(transcript_path)
    preanalysis = read_json(preanalysis_path)
    mode = normalize_analysis_mode(analysis_mode)
    route = initial_route(mode)
    analysis, attempt_metadata = run_analysis_attempt(
        job_id=job_id,
        route=route,
        metadata=metadata,
        transcript=transcript,
        preanalysis=preanalysis,
    )

    analysis = validate_cached_or_fresh(
        job_id=job_id,
        route=route,
        analysis=analysis,
        metadata=metadata,
        transcript=transcript,
        preanalysis=preanalysis,
    )
    attempts = [attempt_metadata]
    escalate, escalation_reason = should_escalate(
        mode=mode,
        analysis=analysis,
        transcript=transcript,
        preanalysis=preanalysis,
    )
    if escalate:
        next_route = escalation_route(mode)
        escalated, escalated_attempt = run_analysis_attempt(
            job_id=job_id,
            route=next_route,
            metadata=metadata,
            transcript=transcript,
            preanalysis=preanalysis,
            escalation_reason=escalation_reason,
            from_model=route.model,
        )
        escalated = validate_cached_or_fresh(
            job_id=job_id,
            route=next_route,
            analysis=escalated,
            metadata=metadata,
            transcript=transcript,
            preanalysis=preanalysis,
        )
        attempts.append(escalated_attempt)
        if use_escalated_analysis(analysis, escalated):
            analysis = escalated

    analysis["routing"] = build_final_routing_metadata(
        mode=mode,
        final_analysis=analysis,
        attempts=attempts,
        transcript=transcript,
    )
    analysis["generated_at"] = now_iso()
    analysis["usable_intelligence"] = build_usable_video_intelligence(
        analysis=analysis,
        preanalysis=preanalysis,
        metadata=metadata,
        transcript=transcript,
    )
    write_json(job_dir(job_id) / "analysis.json", analysis)
    sync_result_usable_intelligence(job_id, metadata=metadata, transcript=transcript, preanalysis=preanalysis, analysis=analysis)
    sync_analysis_artifact(job_id)
    return analysis


def run_analysis_attempt(
    *,
    job_id: str,
    route: ModelRoute,
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
    escalation_reason: str | None = None,
    from_model: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    cache_key = model_output_cache_key(metadata=metadata, transcript=transcript, route=route)
    cached = read_model_output_cache(job_id, cache_key)
    attempt = {
        "analysis_mode": route.analysis_mode,
        "tier": route.tier,
        "model": route.model,
        "provider": "openai",
        "prompt_version": route.prompt_version,
        "schema_version": route.schema_version,
        "cache": {"hit": bool(cached), "key": cache_key},
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "estimated_cost_usd": 0.0},
        "escalation": {
            "attempted": route.tier == "escalation",
            "reason": escalation_reason,
            "from_model": from_model,
        },
    }
    if cached is not None:
        cached_analysis = dict(cached)
        attempt["provider"] = str(cached_analysis.get("provider") or attempt["provider"])
        attempt["usage"] = cached_analysis.pop("_routing_usage", None) or attempt["usage"]
        return cached_analysis, attempt

    try:
        provider = get_analysis_provider(model=route.model)
        analysis = provider.analyze_video(
            metadata=metadata,
            transcript=transcript,
            preanalysis=preanalysis,
            analysis_mode=route.analysis_mode,
            prompt_version=route.prompt_version,
        )
        attempt["provider"] = str(analysis.get("provider") or "openai")
        attempt["usage"] = analysis.pop("_routing_usage", attempt["usage"])
    except MissingProviderConfig as exc:
        analysis = build_deterministic_video_intelligence(
            metadata=metadata,
            transcript=transcript,
            preanalysis=preanalysis,
            provider_error=str(exc),
        )
        attempt.update({
            "tier": "deterministic",
            "model": "rule-based-v2",
            "provider": "deterministic",
            "cache": {"hit": False, "key": cache_key},
        })
    cache_payload = dict(analysis)
    cache_payload["_routing_usage"] = attempt["usage"]
    write_model_output_cache(job_id, cache_key, cache_payload)
    return analysis, attempt


def use_escalated_analysis(initial: dict[str, Any], escalated: dict[str, Any]) -> bool:
    initial_validation = initial.get("validation") if isinstance(initial.get("validation"), dict) else {}
    escalated_validation = escalated.get("validation") if isinstance(escalated.get("validation"), dict) else {}
    if escalated_validation.get("valid") is True and initial_validation.get("valid") is False:
        return True
    if escalated_validation.get("valid") is True and not escalated_validation.get("degraded"):
        return True
    return initial_validation.get("valid") is False


def build_final_routing_metadata(
    *,
    mode: AnalysisMode,
    final_analysis: dict[str, Any],
    attempts: list[dict[str, Any]],
    transcript: dict[str, Any],
) -> dict[str, Any]:
    analysis_model = str(final_analysis.get("model") or "")
    final_attempt = next(
        (attempt for attempt in reversed(attempts) if analysis_model and attempt.get("model") == analysis_model),
        attempts[-1],
    )
    final_model = str(final_analysis.get("model") or final_attempt.get("model"))
    total_usage = {
        "input_tokens": sum(coerce_int((attempt.get("usage") or {}).get("input_tokens")) for attempt in attempts),
        "output_tokens": sum(coerce_int((attempt.get("usage") or {}).get("output_tokens")) for attempt in attempts),
        "total_tokens": sum(coerce_int((attempt.get("usage") or {}).get("total_tokens")) for attempt in attempts),
        "estimated_cost_usd": round(
            sum(float((attempt.get("usage") or {}).get("estimated_cost_usd") or 0.0) for attempt in attempts),
            6,
        ),
    }
    return {
        "analysis_mode": mode,
        "model": final_model,
        "provider": final_analysis.get("provider") or final_attempt.get("provider"),
        "tier": final_attempt.get("tier"),
        "schema_version": final_attempt.get("schema_version"),
        "prompt_version": final_attempt.get("prompt_version"),
        "transcript_hash": transcript_hash(transcript),
        "cache": final_attempt.get("cache"),
        "usage": total_usage,
        "escalation": final_attempt.get("escalation"),
        "attempts": attempts,
    }


def model_cache_dir(job_id: str) -> Path:
    path = job_dir(job_id) / "cache" / "model_outputs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def validation_cache_dir(job_id: str) -> Path:
    path = job_dir(job_id) / "cache" / "validation"
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_model_output_cache(job_id: str, cache_key: str) -> dict[str, Any] | None:
    path = model_cache_dir(job_id) / f"{cache_key}.json"
    return read_json(path) if path.exists() else None


def write_model_output_cache(job_id: str, cache_key: str, analysis: dict[str, Any]) -> None:
    write_json(model_cache_dir(job_id) / f"{cache_key}.json", analysis)


def validate_cached_or_fresh(
    job_id: str,
    route: ModelRoute,
    analysis: dict[str, Any],
    *,
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
) -> dict[str, Any]:
    cache_key = validation_cache_key(analysis=analysis, route=route)
    path = validation_cache_dir(job_id) / f"{cache_key}.json"
    if path.exists():
        return read_json(path)
    validated = validate_video_intelligence_v2(
        analysis,
        metadata=metadata,
        transcript=transcript,
        preanalysis=preanalysis,
    )
    write_json(path, validated)
    return validated


def build_deterministic_video_intelligence(
    *,
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
    provider_error: str | None = None,
) -> dict[str, Any]:
    evidence = preanalysis.get("evidence") if isinstance(preanalysis.get("evidence"), dict) else {}
    key_claims = evidence.get("keyClaims") if isinstance(evidence.get("keyClaims"), list) else []
    key_segments = evidence.get("keySegments") if isinstance(evidence.get("keySegments"), list) else []
    repeated_concepts = evidence.get("repeatedConcepts") if isinstance(evidence.get("repeatedConcepts"), list) else []
    procedural_steps = evidence.get("proceduralSteps") if isinstance(evidence.get("proceduralSteps"), list) else []
    quality = transcript.get("extraction_quality") if isinstance(transcript.get("extraction_quality"), dict) else {}
    transcript_confidence = str(transcript.get("confidence") or quality.get("confidence") or "low")
    strong_claims = [claim for claim in key_claims if coerce_int(claim.get("strength")) >= 4]
    high_segments = [segment for segment in key_segments if coerce_int(segment.get("score")) >= 5]
    signal_quality = confidence_from_counts(len(strong_claims), len(high_segments), transcript_confidence)
    verdict_confidence = signal_quality
    should_watch = bool(high_segments or strong_claims or procedural_steps)
    first_value = first_timestamp(high_segments or key_segments or key_claims)
    depth = infer_depth(repeated_concepts, procedural_steps, key_claims)
    content_type = infer_content_type(metadata, key_claims, procedural_steps, preanalysis)
    uncertainty_reasons = uncertainty_reasons_for(transcript_confidence, quality, key_claims, key_segments, procedural_steps, provider_error)

    if not key_claims and len(key_segments) < 2:
        verdict_confidence = "low"

    analysis = {
        "provider": "deterministic",
        "model": "rule-based-v2",
        "verdict": {
            "shouldWatch": should_watch,
            "reason": verdict_reason(should_watch, strong_claims, high_segments, procedural_steps, repeated_concepts),
            "supportingSignals": supporting_signals(strong_claims, high_segments, repeated_concepts),
            "timeToValue": first_value or "unknown from evidence",
            "depth": depth,
            "signalQuality": signal_quality,
            "confidence": verdict_confidence,
        },
        "learningValue": {
            "whatYouGet": learning_gets(key_claims, key_segments, repeated_concepts),
            "whatYouDontGet": learning_gaps(procedural_steps, key_claims, transcript_confidence),
            "whoItsFor": audience_for(depth, content_type),
            "prerequisites": infer_prerequisites(repeated_concepts, depth),
            "confidence": signal_quality,
        },
        "timeBreakdown": build_time_breakdown(key_segments, strong_claims, preanalysis),
        "replication": {
            "steps": [str(step) for step in procedural_steps[:8]],
            "tools": infer_tools_from_steps(procedural_steps, repeated_concepts),
            "difficulty": replication_difficulty(procedural_steps),
            "riskLevel": "low" if procedural_steps else "unknown",
            "confidence": "medium" if procedural_steps and transcript_confidence != "low" else "low",
        },
        "credibility": build_credibility(key_claims, preanalysis, transcript_confidence),
        "creatorStrategy": build_creator_strategy(preanalysis),
        "contentType": content_type,
        "uncertainty": {"reasons": uncertainty_reasons},
        "summary": deterministic_summary(metadata, key_claims, key_segments, procedural_steps),
        "claims": [
            {
                "start": claim.get("start"),
                "end": claim.get("end"),
                "claim": claim.get("text"),
                "evidence": claim.get("id"),
                "confidence": strength_confidence(coerce_int(claim.get("strength"))),
            }
            for claim in key_claims[:8]
        ],
        "entities": [],
        "resources": [{"label": link, "url": link, "context": "Detected in video metadata or transcript"} for link in (preanalysis.get("links") or [])[:8]],
        "recommended_questions": recommended_questions(content_type, bool(procedural_steps)),
    }
    validated = validate_video_intelligence_v2(analysis, metadata=metadata, transcript=transcript, preanalysis=preanalysis)
    validated["usable_intelligence"] = build_usable_video_intelligence(
        analysis=validated,
        preanalysis=preanalysis,
        metadata=metadata,
        transcript=transcript,
    )
    return validated


def sync_result_usable_intelligence(
    job_id: str,
    *,
    metadata: dict[str, Any],
    transcript: dict[str, Any] | None,
    preanalysis: dict[str, Any] | None,
    analysis: dict[str, Any] | None,
) -> None:
    path = job_dir(job_id) / "result.json"
    if not path.exists():
        return
    result = read_json(path)
    if not isinstance(result, dict):
        return
    result["usable_intelligence"] = build_usable_video_intelligence(
        analysis=analysis,
        preanalysis=preanalysis,
        metadata=metadata,
        transcript=transcript,
    )
    result["updated_at"] = now_iso()
    write_json(path, result)


def build_usable_video_intelligence(
    *,
    analysis: dict[str, Any] | None,
    preanalysis: dict[str, Any] | None,
    metadata: dict[str, Any] | None,
    transcript: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the product-facing report from validated LLM output or deterministic evidence."""
    analysis = analysis if isinstance(analysis, dict) else {}
    preanalysis = preanalysis if isinstance(preanalysis, dict) else {}
    metadata = metadata if isinstance(metadata, dict) else {}
    transcript = transcript if isinstance(transcript, dict) else {}
    evidence = preanalysis.get("evidence") if isinstance(preanalysis.get("evidence"), dict) else {}
    key_claims = evidence.get("keyClaims") if isinstance(evidence.get("keyClaims"), list) else []
    key_segments = evidence.get("keySegments") if isinstance(evidence.get("keySegments"), list) else []
    procedural_steps = [str(step) for step in (evidence.get("proceduralSteps") if isinstance(evidence.get("proceduralSteps"), list) else [])]
    repeated_concepts = [str(item) for item in (evidence.get("repeatedConcepts") if isinstance(evidence.get("repeatedConcepts"), list) else [])]
    cta_segments = preanalysis.get("cta_segments") if isinstance(preanalysis.get("cta_segments"), list) else []
    transcript_segments = transcript.get("segments") if isinstance(transcript.get("segments"), list) else []
    evidence_index = usable_evidence_index(key_claims, key_segments)

    candidate = analysis.get("usable_intelligence") if isinstance(analysis.get("usable_intelligence"), dict) else {}
    if candidate:
        normalized = normalize_llm_usable_intelligence(
            candidate,
            analysis=analysis,
            key_claims=key_claims,
            key_segments=key_segments,
            procedural_steps=procedural_steps,
            transcript_segments=transcript_segments,
            cta_segments=cta_segments,
            evidence_index=evidence_index,
        )
    else:
        normalized = empty_usable_intelligence()

    fallback = deterministic_usable_intelligence(
        analysis=analysis,
        metadata=metadata,
        key_claims=key_claims,
        key_segments=key_segments,
        procedural_steps=procedural_steps,
        repeated_concepts=repeated_concepts,
        cta_segments=cta_segments,
        transcript_segments=transcript_segments,
        evidence_index=evidence_index,
    )
    return merge_usable_with_fallback(normalized, fallback)


def empty_usable_intelligence() -> dict[str, Any]:
    return {
        "decision": {},
        "extractedKnowledge": [],
        "actionableSteps": [],
        "reusableIdeas": [],
        "keyMoments": [],
        "buildFromThis": [],
        "limitations": [],
    }


def normalize_llm_usable_intelligence(
    candidate: dict[str, Any],
    *,
    analysis: dict[str, Any],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
    transcript_segments: list[dict[str, Any]],
    cta_segments: list[dict[str, Any]],
    evidence_index: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    normalized = empty_usable_intelligence()
    decision = ensure_dict(candidate.get("decision"))
    label = str(decision.get("label") or "")
    if label not in {"watch", "skip", "reference_only"}:
        label = usable_decision_label(analysis, key_claims, key_segments, procedural_steps)
    normalized["decision"] = {
        "label": label,
        "headline": clean_usable_text(decision.get("headline")) or usable_decision_headline(label, key_claims, key_segments, procedural_steps),
        "reason": clean_usable_text(decision.get("reason")) or usable_decision_reason(label, key_claims, key_segments, procedural_steps),
        "bestUseCase": clean_usable_text(decision.get("bestUseCase")) or usable_best_use_case(key_claims, key_segments, procedural_steps),
    }

    normalized["extractedKnowledge"] = [
        item for item in (
            normalize_usable_card(item, evidence_index, key_claims, key_segments, transcript_segments, title_key="title", body_key="explanation")
            for item in ensure_list(candidate.get("extractedKnowledge"))
        )
        if item
    ][:6]
    normalized["actionableSteps"] = [
        item for item in (
            normalize_actionable_step(item, evidence_index, procedural_steps, transcript_segments)
            for item in ensure_list(candidate.get("actionableSteps"))
        )
        if item
    ][:6]
    normalized["reusableIdeas"] = [
        item for item in (
            normalize_reusable_idea(item, evidence_index, key_claims, key_segments, transcript_segments)
            for item in ensure_list(candidate.get("reusableIdeas"))
        )
        if item
    ][:6]
    normalized["keyMoments"] = [
        item for item in (
            normalize_usable_moment(item, evidence_index, key_claims, key_segments, cta_segments)
            for item in ensure_list(candidate.get("keyMoments"))
        )
        if item
    ][:6]
    normalized["buildFromThis"] = [
        item for item in (
            normalize_build_item(item, evidence_index, procedural_steps, key_claims, key_segments)
            for item in ensure_list(candidate.get("buildFromThis"))
        )
        if item
    ][:6]
    normalized["limitations"] = clean_usable_list(candidate.get("limitations"))[:6]
    return normalized


def deterministic_usable_intelligence(
    *,
    analysis: dict[str, Any],
    metadata: dict[str, Any],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
    repeated_concepts: list[str],
    cta_segments: list[dict[str, Any]],
    transcript_segments: list[dict[str, Any]],
    evidence_index: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    label = usable_decision_label(analysis, key_claims, key_segments, procedural_steps)
    knowledge = []
    for item in sorted([*key_claims, *key_segments], key=evidence_item_weight, reverse=True)[:6]:
        text = str(item.get("text") or "")
        if not text:
            continue
        ref = str(item.get("id") or "")
        knowledge.append({
            "title": natural_short_phrase(text).capitalize() or "Extracted point",
            "explanation": text,
            "evidence": usable_evidence_payload(item, ref),
        })

    steps = []
    for step in procedural_steps[:6]:
        evidence = find_step_evidence(step, transcript_segments, evidence_index)
        steps.append({
            "step": step,
            "detail": "Use this only as far as the transcript states it; no extra implementation detail was inferred.",
            **({"evidence": evidence} if evidence else {}),
        })

    ideas = []
    for item in sorted([*key_claims, *key_segments], key=evidence_item_weight, reverse=True)[:4]:
        text = str(item.get("text") or "")
        if not text:
            continue
        ref = str(item.get("id") or "")
        ideas.append({
            "title": natural_short_phrase(text).capitalize() or "Reusable angle",
            "angle": text,
            "whyItWorks": "It is grounded in a timestamped claim or high-signal segment from the video.",
            "evidence": usable_evidence_payload(item, ref),
        })
    if not ideas and repeated_concepts:
        ideas.append({
            "title": "Recurring concept cluster",
            "angle": ", ".join(repeated_concepts[:5]),
            "whyItWorks": "These concepts repeat in the transcript and can guide follow-up research.",
        })

    moments = []
    for item in sorted(key_segments, key=evidence_item_weight, reverse=True)[:5]:
        start = str(item.get("start") or "")
        if not start:
            continue
        text = str(item.get("text") or "")
        moments.append({
            "start": start,
            "end": str(item.get("end") or ""),
            "title": natural_short_phrase(text).capitalize() or "High-value moment",
            "value": text or "High-signal transcript segment.",
            "type": "actionable_step" if has_procedural_language(text.lower()) else "core_concept",
        })
    for item in cta_segments[:2]:
        start = str(item.get("start") or "")
        if start:
            moments.append({
                "start": start,
                "end": str(item.get("end") or ""),
                "title": "Promotional or CTA segment",
                "value": str(item.get("text") or "Likely lower-value promotional section."),
                "type": "skippable",
            })
    moments = dedupe_usable_moments(moments)[:6]

    build_items = []
    if procedural_steps:
        build_items.append({
            "title": "Implementation checklist",
            "description": "Turn the transcript-grounded steps into a checklist or SOP.",
            "difficulty": usable_difficulty_from_steps(procedural_steps),
            "sourceBasis": "proceduralSteps",
        })
    if key_claims:
        build_items.append({
            "title": "Evidence-backed brief",
            "description": "Use the timestamped claims as the basis for a research note, comparison, or rebuttal.",
            "difficulty": "easy",
            "sourceBasis": str(key_claims[0].get("id") or "keyClaims"),
        })
    if key_segments:
        build_items.append({
            "title": "Short-form content outline",
            "description": "Convert the highest-value moments into a clipped outline or original response piece.",
            "difficulty": "medium",
            "sourceBasis": str(key_segments[0].get("id") or "keySegments"),
        })

    limitations = usable_limitations(analysis, metadata, key_claims, key_segments, procedural_steps)
    return {
        "decision": {
            "label": label,
            "headline": usable_decision_headline(label, key_claims, key_segments, procedural_steps),
            "reason": usable_decision_reason(label, key_claims, key_segments, procedural_steps),
            "bestUseCase": usable_best_use_case(key_claims, key_segments, procedural_steps),
        },
        "extractedKnowledge": knowledge[:6],
        "actionableSteps": steps[:6],
        "reusableIdeas": ideas[:6],
        "keyMoments": moments[:6],
        "buildFromThis": build_items[:6],
        "limitations": limitations[:6],
    }


def merge_usable_with_fallback(primary: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    merged = empty_usable_intelligence()
    decision = primary.get("decision") if isinstance(primary.get("decision"), dict) else {}
    merged["decision"] = {
        "label": decision.get("label") or fallback["decision"]["label"],
        "headline": decision.get("headline") or fallback["decision"]["headline"],
        "reason": decision.get("reason") or fallback["decision"]["reason"],
        "bestUseCase": decision.get("bestUseCase") or fallback["decision"]["bestUseCase"],
    }
    for key in ("extractedKnowledge", "actionableSteps", "reusableIdeas", "keyMoments", "buildFromThis", "limitations"):
        items = primary.get(key) if isinstance(primary.get(key), list) else []
        merged[key] = dedupe_usable_items([*items, *fallback.get(key, [])])[:6]
    return merged


def usable_evidence_index(key_claims: list[dict[str, Any]], key_segments: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(item.get("id")): item for item in [*key_claims, *key_segments] if item.get("id")}


def usable_decision_label(
    analysis: dict[str, Any],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
) -> str:
    verdict = analysis.get("verdict") if isinstance(analysis.get("verdict"), dict) else {}
    if verdict.get("shouldWatch") is True:
        return "watch"
    if procedural_steps or key_claims or key_segments:
        return "reference_only"
    return "skip"


def usable_decision_headline(
    label: str,
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
) -> str:
    if label == "watch":
        if procedural_steps:
            return "Use this for transcript-grounded steps."
        return "Watch the timestamped high-value moments."
    if label == "reference_only":
        return "Use this as a reference, not a complete playbook."
    return "Limited usable intelligence detected."


def usable_decision_reason(
    label: str,
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
) -> str:
    if label == "skip":
        return "The transcript did not provide enough claims, steps, or high-signal moments to extract reliable leverage."
    parts = []
    if procedural_steps:
        parts.append(f"{len(procedural_steps)} transcript-grounded step{'s' if len(procedural_steps) != 1 else ''}")
    if key_claims:
        parts.append(f"{len(key_claims)} timestamped claim{'s' if len(key_claims) != 1 else ''}")
    if key_segments:
        parts.append(f"{len(key_segments)} high-signal moment{'s' if len(key_segments) != 1 else ''}")
    return f"Grounded in {', '.join(parts)}." if parts else "Only sparse transcript evidence was available."


def usable_best_use_case(
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
) -> str:
    if procedural_steps:
        return "Turn the grounded steps into a checklist, SOP, or implementation prompt."
    if key_claims:
        return "Use the claims for research, comparison, or an evidence-backed content angle."
    if key_segments:
        return "Jump directly to the useful moments and ignore the rest."
    return "Skim metadata or transcript only if you already need this exact source."


def normalize_usable_card(
    item: Any,
    evidence_index: dict[str, dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    transcript_segments: list[dict[str, Any]],
    *,
    title_key: str,
    body_key: str,
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    title = clean_usable_text(item.get(title_key))
    body = clean_usable_text(item.get(body_key))
    if not title or not body:
        return None
    evidence = normalize_usable_evidence(item.get("evidence"), evidence_index, key_claims, key_segments, transcript_segments)
    return {
        title_key: title,
        body_key: body,
        **({"evidence": evidence} if evidence else {}),
    }


def normalize_actionable_step(
    item: Any,
    evidence_index: dict[str, dict[str, Any]],
    procedural_steps: list[str],
    transcript_segments: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    step = clean_usable_text(item.get("step"))
    detail = clean_usable_text(item.get("detail"))
    if not step or not detail:
        return None
    if not step_supported_by_procedure(step, procedural_steps):
        evidence = normalize_usable_evidence(item.get("evidence"), evidence_index, [], [], transcript_segments)
        if not evidence:
            return None
    else:
        evidence = normalize_usable_evidence(item.get("evidence"), evidence_index, [], [], transcript_segments) or find_step_evidence(step, transcript_segments, evidence_index)
    return {"step": step, "detail": detail, **({"evidence": evidence} if evidence else {})}


def normalize_reusable_idea(
    item: Any,
    evidence_index: dict[str, dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    transcript_segments: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    title = clean_usable_text(item.get("title"))
    angle = clean_usable_text(item.get("angle"))
    if not title or not angle:
        return None
    evidence = normalize_usable_evidence(item.get("evidence"), evidence_index, key_claims, key_segments, transcript_segments)
    output = {"title": title, "angle": angle}
    why = clean_usable_text(item.get("whyItWorks"))
    if why:
        output["whyItWorks"] = why
    if evidence:
        output["evidence"] = evidence
    return output


def normalize_usable_moment(
    item: Any,
    evidence_index: dict[str, dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    cta_segments: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    start = str(item.get("start") or "")
    end = str(item.get("end") or "")
    if not start or not timestamp_grounded(start, end or start, key_claims, key_segments, cta_segments):
        return None
    moment_type = str(item.get("type") or "core_concept")
    if moment_type not in {"core_concept", "actionable_step", "example", "skippable", "summary"}:
        moment_type = "core_concept"
    title = clean_usable_text(item.get("title")) or "Key moment"
    value = clean_usable_text(item.get("value")) or "Timestamped value from the transcript."
    return {"start": start, "end": end, "title": title, "value": value, "type": moment_type}


def normalize_build_item(
    item: Any,
    evidence_index: dict[str, dict[str, Any]],
    procedural_steps: list[str],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    title = clean_usable_text(item.get("title"))
    description = clean_usable_text(item.get("description"))
    if not title or not description:
        return None
    basis = clean_usable_text(item.get("sourceBasis"))
    if basis and basis not in evidence_index and basis != "proceduralSteps":
        if not any(normalize_idea(step) == normalize_idea(basis) for step in procedural_steps):
            if not key_claims and not key_segments:
                return None
    difficulty = str(item.get("difficulty") or "")
    output = {"title": title, "description": description}
    if difficulty in {"easy", "medium", "hard"}:
        output["difficulty"] = difficulty
    if basis:
        output["sourceBasis"] = basis
    return output


def normalize_usable_evidence(
    evidence: Any,
    evidence_index: dict[str, dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    transcript_segments: list[dict[str, Any]],
) -> dict[str, str] | None:
    if not isinstance(evidence, dict):
        return None
    ref = str(evidence.get("ref") or "")
    if ref and ref in evidence_index:
        return usable_evidence_payload(evidence_index[ref], ref)
    start = str(evidence.get("start") or "")
    end = str(evidence.get("end") or "")
    if start and (timestamp_grounded(start, end or start, key_claims, key_segments, transcript_segments)):
        payload = {"start": start}
        if end:
            payload["end"] = end
        return payload
    return None


def usable_evidence_payload(item: dict[str, Any], ref: str | None = None) -> dict[str, str]:
    payload: dict[str, str] = {}
    if item.get("start"):
        payload["start"] = str(item.get("start"))
    if item.get("end"):
        payload["end"] = str(item.get("end"))
    if ref:
        payload["ref"] = ref
    return payload


def timestamp_grounded(
    start: str,
    end: str,
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    extra_segments: list[dict[str, Any]],
) -> bool:
    if not start:
        return False
    return time_range_grounded(start, end or start, key_claims, key_segments) or any(
        time_ranges_overlap(start, end or start, str(item.get("start") or ""), str(item.get("end") or item.get("start") or ""))
        for item in extra_segments
    )


def time_ranges_overlap(left_start: str, left_end: str, right_start: str, right_end: str) -> bool:
    if not left_start or not right_start:
        return False
    a = parse_timestamp_sort_key(left_start)
    b = parse_timestamp_sort_key(left_end or left_start)
    c = parse_timestamp_sort_key(right_start)
    d = parse_timestamp_sort_key(right_end or right_start)
    if b < a:
        a, b = b, a
    if d < c:
        c, d = d, c
    return max(a, c) <= min(b, d)


def find_step_evidence(
    step: str,
    transcript_segments: list[dict[str, Any]],
    evidence_index: dict[str, dict[str, Any]],
) -> dict[str, str] | None:
    step_key = normalize_idea(step)
    for ref, item in evidence_index.items():
        if normalize_idea(str(item.get("text") or "")) == step_key:
            return usable_evidence_payload(item, ref)
    for segment in transcript_segments:
        if normalize_idea(str(segment.get("text") or "")) == step_key:
            return usable_evidence_payload(segment)
    return None


def step_supported_by_procedure(step: str, procedural_steps: list[str]) -> bool:
    step_key = normalize_idea(step)
    return any(normalize_idea(item) == step_key for item in procedural_steps)


def clean_usable_text(value: Any, limit: int = 320) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    blocked = ("confidence", "signal quality", "routing", "provider", "prompt version", "validation")
    if any(term in text.lower() for term in blocked) and len(meaningful_terms(text)) < 8:
        return ""
    return text[:limit]


def clean_usable_list(value: Any) -> list[str]:
    return dedupe_strings([clean_usable_text(item) for item in ensure_list(value) if clean_usable_text(item)])


def dedupe_usable_items(items: list[Any]) -> list[Any]:
    deduped = []
    seen: set[str] = set()
    for item in items:
        key = normalize_idea(json.dumps(item, sort_keys=True) if isinstance(item, dict) else str(item))
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def dedupe_usable_moments(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped = []
    seen: set[str] = set()
    for item in items:
        key = f"{item.get('start')}:{normalize_idea(str(item.get('title') or item.get('value') or ''))}"
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def usable_difficulty_from_steps(steps: list[str]) -> str:
    if len(steps) <= 2:
        return "easy"
    if len(steps) <= 6:
        return "medium"
    return "hard"


def usable_limitations(
    analysis: dict[str, Any],
    metadata: dict[str, Any],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
) -> list[str]:
    uncertainty = analysis.get("uncertainty") if isinstance(analysis.get("uncertainty"), dict) else {}
    learning = analysis.get("learningValue") if isinstance(analysis.get("learningValue"), dict) else {}
    limitations = [
        *ensure_string_list(uncertainty.get("reasons")),
        *ensure_string_list(learning.get("whatYouDontGet")),
    ]
    if not procedural_steps:
        limitations.append("No transcript-grounded step-by-step procedure was detected.")
    if len(key_claims) < 2:
        limitations.append("Few timestamped claims were available, so claims should be checked against the source.")
    if len(key_segments) < 2:
        limitations.append("Only a small number of high-value moments were detected.")
    if not metadata.get("duration"):
        limitations.append("Duration metadata was unavailable, so timeline context may be incomplete.")
    return dedupe_strings([user_facing_limitation(item) for item in limitations])[:6]


def user_facing_limitation(text: str) -> str:
    lower = text.lower()
    if "confidence" in lower or "auto captions" in lower or "caption" in lower:
        return "Caption quality may limit timestamp precision; verify important details in the video."
    if "few strong claims" in lower or "few timestamped claims" in lower or "limited claim" in lower:
        return "Only a few timestamped claims were detected, so the video may not support a broad conclusion."
    if "few high-signal" in lower or "small number of high-value" in lower:
        return "Only a small number of high-value moments were detected."
    if "no procedural" in lower or "step-by-step" in lower:
        return "No transcript-grounded step-by-step procedure was detected."
    if "llm unavailable" in lower or "rule-based" in lower:
        return "This report uses deterministic transcript evidence only."
    return text


OUTPUT_CAPS = {
    "supportingSignals": 5,
    "whatYouGet": 6,
    "mustWatch": 5,
    "replicationSteps": 10,
    "claimsToTrust": 6,
    "claimsToBeCarefulWith": 6,
}


def validate_video_intelligence_v2(
    analysis: dict[str, Any],
    *,
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
) -> dict[str, Any]:
    """Sanitize schema v2 output so UI/export data cannot outgrow its evidence."""
    output = dict(analysis or {})
    issues: list[str] = []
    evidence = preanalysis.get("evidence") if isinstance(preanalysis.get("evidence"), dict) else {}
    key_claims = evidence.get("keyClaims") if isinstance(evidence.get("keyClaims"), list) else []
    key_segments = evidence.get("keySegments") if isinstance(evidence.get("keySegments"), list) else []
    procedural_steps = [str(step) for step in (evidence.get("proceduralSteps") if isinstance(evidence.get("proceduralSteps"), list) else [])]
    repeated_concepts = evidence.get("repeatedConcepts") if isinstance(evidence.get("repeatedConcepts"), list) else []
    quality = transcript.get("extraction_quality") if isinstance(transcript.get("extraction_quality"), dict) else {}
    transcript_confidence = str(transcript.get("confidence") or quality.get("confidence") or "low")
    allowed_refs = {str(item.get("id")) for item in key_claims + key_segments if item.get("id")}
    video_id = str(metadata.get("id") or metadata.get("display_id") or metadata.get("webpage_url") or "unknown")

    verdict = ensure_dict(output.get("verdict"))
    learning = ensure_dict(output.get("learningValue"))
    time_breakdown = ensure_dict(output.get("timeBreakdown"))
    replication = ensure_dict(output.get("replication"))
    credibility = ensure_dict(output.get("credibility"))
    uncertainty = ensure_dict(output.get("uncertainty"))

    output["contentType"] = deterministic_content_type(metadata, key_claims, procedural_steps, preanalysis)
    if not output["contentType"]:
        output["contentType"] = "opinion"
        issues.append("content_type_unclear")

    supporting_signals = ensure_list(verdict.get("supportingSignals"))[: OUTPUT_CAPS["supportingSignals"]]
    resolved_signals = []
    for signal in supporting_signals:
        if not isinstance(signal, dict):
            issues.append("invalid_supporting_signal_shape")
            continue
        ref = str(signal.get("ref") or "")
        if ref not in allowed_refs:
            issues.append(f"dangling_supporting_signal_ref:{ref or 'missing'}")
            continue
        resolved_signals.append({
            "type": "claim" if ref.startswith("claim-") else "segment",
            "ref": ref,
            "reason": str(signal.get("reason") or evidence_text_for_ref(ref, key_claims, key_segments))[:240],
        })
    verdict["supportingSignals"] = resolved_signals

    evidence_confidence = aligned_confidence(key_claims, key_segments, procedural_steps, transcript_confidence)
    broad_signals = broad_signal_set(key_claims, key_segments, procedural_steps)
    low_evidence = len(key_claims) < 3 and not procedural_steps
    if low_evidence:
        issues.append("minimum_evidence_threshold_not_met")
        verdict["confidence"] = "low"
        verdict["signalQuality"] = "low"
        verdict["shouldWatch"] = False
        verdict["reason"] = "Not enough claim or procedural evidence for a strong watch recommendation."
        learning["whatYouGet"] = minimal_learning_value(key_claims, key_segments, repeated_concepts)
        learning["whatYouDontGet"] = dedupe_strings([
            *(ensure_string_list(learning.get("whatYouDontGet"))),
            "No transcript-grounded step-by-step procedure.",
            "Limited claim-level evidence.",
        ])[:6]
        learning["confidence"] = "low"

    verdict["signalQuality"] = min_signal_quality(str(verdict.get("signalQuality") or evidence_confidence), evidence_confidence, broad=broad_signals)
    verdict["confidence"] = min_confidence(str(verdict.get("confidence") or evidence_confidence), evidence_confidence)
    if verdict["signalQuality"] == "low" or verdict["confidence"] == "low":
        if verdict.get("shouldWatch") is True:
            issues.append("watch_recommendation_downgraded_for_low_confidence")
        verdict["shouldWatch"] = False
        if "low" not in str(verdict.get("reason", "")).lower() and "not enough" not in str(verdict.get("reason", "")).lower():
            verdict["reason"] = f"{verdict.get('reason', 'Evidence is limited')} Confidence is low, so this is not a strong watch recommendation."

    if not verdict.get("supportingSignals") and allowed_refs:
        verdict["supportingSignals"] = fallback_supporting_signals(key_claims, key_segments)[: OUTPUT_CAPS["supportingSignals"]]
        issues.append("supporting_signals_rebuilt_from_evidence")

    coverage = evidence_coverage(verdict.get("supportingSignals") or [], key_claims, key_segments)
    if coverage["coverage"] < 0.25 and coverage["totalAvailableSignals"] >= 6:
        issues.append("limited_evidence_coverage")
        verdict["confidence"] = downgrade_confidence(str(verdict.get("confidence") or evidence_confidence))
        verdict["signalQuality"] = "broad" if broad_signals else downgrade_confidence(str(verdict.get("signalQuality") or evidence_confidence))

    if not verdict_reason_tied_to_evidence(str(verdict.get("reason") or ""), verdict.get("supportingSignals") or [], key_claims, key_segments):
        issues.append("verdict_reason_not_tied_to_evidence")
        verdict["confidence"] = downgrade_confidence(str(verdict.get("confidence") or evidence_confidence))
        verdict["reason"] = grounded_verdict_reason(verdict.get("supportingSignals") or [], key_claims, key_segments)

    contradictions = detect_claim_contradictions(key_claims)
    if contradictions:
        issues.append("claim_contradiction_detected")
        verdict["confidence"] = downgrade_confidence(str(verdict.get("confidence") or evidence_confidence))
        verdict["signalQuality"] = min_signal_quality(str(verdict.get("signalQuality") or evidence_confidence), "medium", broad=broad_signals)

    verdict["reason"] = decision_verdict_reason(
        should_watch=bool(verdict.get("shouldWatch")),
        supporting_signals=verdict.get("supportingSignals") or [],
        key_claims=key_claims,
        key_segments=key_segments,
        procedural_steps=procedural_steps,
        confidence=str(verdict.get("confidence") or evidence_confidence),
    )

    output["verdict"] = {
        "shouldWatch": bool(verdict.get("shouldWatch")),
        "reason": str(verdict.get("reason") or "Evidence was insufficient for a strong recommendation."),
        "supportingSignals": verdict.get("supportingSignals") or [],
        "timeToValue": str(verdict.get("timeToValue") or first_timestamp(key_segments or key_claims) or "unknown from evidence"),
        "depth": verdict.get("depth") if verdict.get("depth") in {"introductory", "intermediate", "advanced"} else infer_depth(repeated_concepts, procedural_steps, key_claims),
        "signalQuality": verdict.get("signalQuality") if verdict.get("signalQuality") in {"high", "medium", "low", "broad"} else ("broad" if broad_signals else evidence_confidence),
        "confidence": verdict.get("confidence") if verdict.get("confidence") in {"high", "medium", "low"} else evidence_confidence,
    }

    learning["whatYouGet"] = dedupe_strings(ensure_string_list(learning.get("whatYouGet")))[: OUTPUT_CAPS["whatYouGet"]]
    if not learning["whatYouGet"]:
        learning["whatYouGet"] = minimal_learning_value(key_claims, key_segments, repeated_concepts)
    learning["whatYouDontGet"] = dedupe_strings(ensure_string_list(learning.get("whatYouDontGet")))[:6]
    learning["prerequisites"] = dedupe_strings(ensure_string_list(learning.get("prerequisites")))[:6]
    learning["whoItsFor"] = str(learning.get("whoItsFor") or audience_for(output["verdict"]["depth"], output["contentType"]))
    learning["confidence"] = min_confidence(str(learning.get("confidence") or evidence_confidence), evidence_confidence)
    output["learningValue"] = learning

    time_breakdown["mustWatch"] = validate_time_ranges(
        ensure_list(time_breakdown.get("mustWatch")),
        key_claims=key_claims,
        key_segments=key_segments,
        cap=OUTPUT_CAPS["mustWatch"],
        issues=issues,
        label="mustWatch",
    )
    time_breakdown["skippable"] = validate_time_ranges(
        ensure_list(time_breakdown.get("skippable")),
        key_claims=key_claims,
        key_segments=key_segments,
        cap=OUTPUT_CAPS["mustWatch"],
        issues=issues,
        label="skippable",
    )
    time_breakdown["why"] = str(time_breakdown.get("why") or "Ranges are retained only when they overlap timestamped claims or scored evidence segments.")
    time_breakdown["confidence"] = min_confidence(str(time_breakdown.get("confidence") or evidence_confidence), evidence_confidence)
    output["timeBreakdown"] = time_breakdown

    replication_steps = validate_replication_steps(ensure_string_list(replication.get("steps")), procedural_steps, issues)
    replication["steps"] = replication_steps[: OUTPUT_CAPS["replicationSteps"]]
    if not procedural_steps:
        replication["steps"] = []
        replication["confidence"] = "low"
        issues.append("replication_steps_empty_without_procedural_evidence")
    elif len(procedural_steps) <= 2:
        replication["confidence"] = "low"
        replication["difficulty"] = "partial"
        issues.append("replication_steps_sparse")
    else:
        replication["confidence"] = min_confidence(str(replication.get("confidence") or evidence_confidence), evidence_confidence)
    replication["tools"] = dedupe_strings(ensure_string_list(replication.get("tools")))[:8]
    replication["difficulty"] = str(replication.get("difficulty") or replication_difficulty(procedural_steps))
    replication["riskLevel"] = str(replication.get("riskLevel") or ("low" if procedural_steps else "unknown"))
    output["replication"] = replication

    credibility["claimsToTrust"] = dedupe_strings(ensure_string_list(credibility.get("claimsToTrust")))[: OUTPUT_CAPS["claimsToTrust"]]
    credibility["claimsToBeCarefulWith"] = dedupe_strings(ensure_string_list(credibility.get("claimsToBeCarefulWith")))[: OUTPUT_CAPS["claimsToBeCarefulWith"]]
    if contradictions:
        credibility["claimsToBeCarefulWith"] = dedupe_strings([
            *credibility["claimsToBeCarefulWith"],
            *[f"Potential contradiction: {item}" for item in contradictions],
        ])[: OUTPUT_CAPS["claimsToBeCarefulWith"]]
    credibility["overall"] = str(credibility.get("overall") or "Trust claims with specific evidence; treat vague or promotional language carefully.")
    credibility["confidence"] = min_confidence(str(credibility.get("confidence") or evidence_confidence), evidence_confidence)
    output["credibility"] = credibility

    output["learningValue"], output["credibility"], output["replication"] = dedupe_across_sections(
        output["verdict"],
        output["learningValue"],
        output["credibility"],
        output["replication"],
    )
    if not output["verdict"]["shouldWatch"]:
        output["learningValue"]["whatYouDontGet"] = negative_decision_gaps(
            output["learningValue"].get("whatYouDontGet") or [],
            key_claims=key_claims,
            key_segments=key_segments,
            procedural_steps=procedural_steps,
            issues=issues,
        )
    output["claims"] = validate_claim_outputs(ensure_list(output.get("claims")), key_claims, issues)
    uncertainty["reasons"] = dedupe_strings([
        *ensure_string_list(uncertainty.get("reasons")),
        *validation_uncertainties(issues),
    ])[:10]
    uncertainty["severity"] = uncertainty_severity(issues, quality, key_claims, key_segments, procedural_steps, output["contentType"])
    output["uncertainty"] = uncertainty
    output["validation"] = {
        "valid": not any(issue.startswith("dangling_supporting_signal_ref") for issue in issues),
        "degraded": bool(issues),
        "issues": dedupe_strings(issues),
        "evidenceCoverage": coverage,
    }
    log_validation_result(video_id, output["validation"])
    return output


def ensure_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def ensure_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def ensure_string_list(value: Any) -> list[str]:
    return [str(item) for item in ensure_list(value) if str(item).strip()]


def dedupe_strings(items: list[str]) -> list[str]:
    deduped = []
    seen: set[str] = set()
    for item in items:
        text = re.sub(r"\s+", " ", str(item)).strip()
        key = normalize_idea(text)
        if not text or key in seen:
            continue
        seen.add(key)
        deduped.append(text)
    return deduped


def normalize_idea(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return " ".join(words[:14])


def min_confidence(value: str, ceiling: str) -> str:
    rank = {"low": 0, "medium": 1, "high": 2}
    reverse = {0: "low", 1: "medium", 2: "high"}
    return reverse[min(rank.get(value, 0), rank.get(ceiling, 0))]


def min_signal_quality(value: str, ceiling: str, *, broad: bool) -> str:
    if broad and value in {"low", "medium", "broad"} and ceiling != "high":
        return "broad"
    if value == "broad":
        return "broad" if broad else ceiling
    return min_confidence(value, ceiling)


def broad_signal_set(
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
) -> bool:
    total = len(key_claims) + len(key_segments)
    high_value = sum(1 for item in key_claims if coerce_int(item.get("strength")) >= 4)
    high_value += sum(1 for item in key_segments if coerce_int(item.get("score")) >= 5)
    return total >= 20 and high_value >= 4 and (len(key_claims) >= 3 or bool(procedural_steps))


def aligned_confidence(
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
    transcript_confidence: str,
) -> str:
    strong_claims = [claim for claim in key_claims if coerce_int(claim.get("strength")) >= 4]
    high_segments = [segment for segment in key_segments if coerce_int(segment.get("score")) >= 5]
    if transcript_confidence == "low":
        return "low"
    if transcript_confidence == "high" and len(strong_claims) >= 3 and len(high_segments) >= 3 and (procedural_steps or len(key_claims) >= 5):
        return "high"
    if len(strong_claims) >= 2 or len(high_segments) >= 2 or procedural_steps:
        return "medium"
    return "low"


def evidence_text_for_ref(ref: str, key_claims: list[dict[str, Any]], key_segments: list[dict[str, Any]]) -> str:
    for item in key_claims + key_segments:
        if str(item.get("id")) == ref:
            return str(item.get("text") or "")
    return ""


def fallback_supporting_signals(
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> list[dict[str, str]]:
    signals = [
        {"type": "claim", "ref": str(claim.get("id")), "reason": str(claim.get("text", ""))[:240]}
        for claim in key_claims
        if claim.get("id")
    ]
    signals.extend(
        {"type": "segment", "ref": str(segment.get("id")), "reason": str(segment.get("text", ""))[:240]}
        for segment in key_segments
        if segment.get("id")
    )
    return signals


def minimal_learning_value(
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    repeated_concepts: list[Any],
) -> list[str]:
    items = learning_gets(key_claims[:2], key_segments[:2], repeated_concepts)[:3]
    return items or ["Limited learning value detected from structured evidence."]


def validate_time_ranges(
    ranges: list[Any],
    *,
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    cap: int,
    issues: list[str],
    label: str,
) -> list[dict[str, str]]:
    grounded = []
    for item in ranges:
        if not isinstance(item, dict):
            issues.append(f"{label}_invalid_range_shape")
            continue
        start = str(item.get("start") or "")
        end = str(item.get("end") or start)
        if not time_range_grounded(start, end, key_claims, key_segments):
            issues.append(f"{label}_range_not_grounded:{start}-{end}")
            continue
        grounded.append({
            "start": start,
            "end": end,
            "reason": str(item.get("reason") or "Grounded in timestamped evidence.")[:260],
        })
    return grounded[:cap]


def time_range_grounded(
    start: str,
    end: str,
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> bool:
    start_seconds = parse_timestamp_sort_key(start)
    end_seconds = parse_timestamp_sort_key(end) if end else start_seconds
    if end_seconds < start_seconds:
        start_seconds, end_seconds = end_seconds, start_seconds
    for item in key_segments + key_claims:
        item_start = parse_timestamp_sort_key(str(item.get("start") or ""))
        item_end = parse_timestamp_sort_key(str(item.get("end") or item.get("start") or ""))
        if item_end < item_start:
            item_start, item_end = item_end, item_start
        if max(start_seconds, item_start) <= min(end_seconds, item_end):
            return True
    return False


def validate_replication_steps(
    steps: list[str],
    procedural_steps: list[str],
    issues: list[str],
) -> list[str]:
    allowed = {normalize_idea(step) for step in procedural_steps}
    valid = []
    for step in steps:
        if normalize_idea(step) not in allowed:
            issues.append("replication_step_not_in_evidence")
            continue
        valid.append(step)
    return dedupe_strings(valid)


def deterministic_content_type(
    metadata: dict[str, Any],
    key_claims: list[dict[str, Any]],
    procedural_steps: list[str],
    preanalysis: dict[str, Any],
) -> str:
    title = str(metadata.get("title") or "").lower()
    all_claim_text = " ".join(str(claim.get("text") or "").lower() for claim in key_claims)
    if procedural_steps:
        return "tutorial"
    if re.search(r"\b(news|announced|launch|update|breaking|today|yesterday|this week|reported)\b", f"{title} {all_claim_text}"):
        return "news"
    if evaluative_claims_present(key_claims) or re.search(r"\b(review|tested|vs|versus|best|worst)\b", title):
        return "review"
    if subjective_language_count(all_claim_text) >= max(1, len(key_claims) // 3):
        return "opinion"
    high_segments = preanalysis.get("high_signal_segments") if isinstance(preanalysis.get("high_signal_segments"), list) else []
    if len(key_claims) < 2 and len(high_segments) < 3:
        return "entertainment"
    return "opinion"


def evaluative_claims_present(key_claims: list[dict[str, Any]]) -> bool:
    return any(re.search(
        r"\b(best|worst|better|worse|faster|slower|cheaper|expensive|outperforms|review|tested|compared)\b",
        str(claim.get("text") or "").lower(),
    ) for claim in key_claims)


def subjective_language_count(text: str) -> int:
    return len(re.findall(r"\b(i think|i believe|in my opinion|feels|seems|probably|maybe)\b", text))


def dedupe_across_sections(
    verdict: dict[str, Any],
    learning: dict[str, Any],
    credibility: dict[str, Any],
    replication: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    seen = {normalize_idea(str(verdict.get("reason") or ""))}
    for signal in ensure_list(verdict.get("supportingSignals")):
        if isinstance(signal, dict):
            seen.add(normalize_idea(str(signal.get("reason") or "")))
    for key in ("whatYouGet", "whatYouDontGet", "prerequisites"):
        learning[key] = unique_against_seen(ensure_string_list(learning.get(key)), seen)
    for key in ("claimsToTrust", "claimsToBeCarefulWith"):
        credibility[key] = unique_against_seen(ensure_string_list(credibility.get(key)), seen)
    replication["steps"] = dedupe_strings(ensure_string_list(replication.get("steps")))
    return learning, credibility, replication


def unique_against_seen(items: list[str], seen: set[str]) -> list[str]:
    unique = []
    for item in items:
        key = normalize_idea(item)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def validate_claim_outputs(
    claims: list[Any],
    key_claims: list[dict[str, Any]],
    issues: list[str],
) -> list[dict[str, Any]]:
    allowed = {str(claim.get("id")) for claim in key_claims if claim.get("id")}
    valid = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        evidence_ref = str(claim.get("evidence") or "")
        if evidence_ref and evidence_ref not in allowed:
            issues.append(f"claim_output_unresolved_evidence:{evidence_ref}")
            continue
        valid.append(claim)
    return valid[:10]


def validation_uncertainties(issues: list[str]) -> list[str]:
    reasons = []
    if any(issue.startswith("dangling_supporting_signal_ref") for issue in issues):
        reasons.append("some supporting evidence references were invalid and removed")
    if "minimum_evidence_threshold_not_met" in issues:
        reasons.append("minimum evidence threshold not met")
    if any("range_not_grounded" in issue for issue in issues):
        reasons.append("some time ROI ranges were not grounded and removed")
    if "replication_step_not_in_evidence" in issues or "replication_steps_empty_without_procedural_evidence" in issues:
        reasons.append("replication was restricted to transcript-grounded procedural steps")
    if "watch_recommendation_downgraded_for_low_confidence" in issues:
        reasons.append("watch verdict downgraded because signal quality or confidence is low")
    if "limited_evidence_coverage" in issues:
        reasons.append("limited evidence coverage")
    if "verdict_reason_not_tied_to_evidence" in issues:
        reasons.append("verdict reason was rebuilt from cited evidence")
    if "claim_contradiction_detected" in issues:
        reasons.append("potential contradiction between timestamped claims")
    if "negative_decision_gaps_rebuilt" in issues:
        reasons.append("negative decision rationale was rebuilt from evidence gaps")
    return reasons


def evidence_coverage(
    supporting_signals: list[dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> dict[str, Any]:
    top_available = sorted(
        [*key_claims, *key_segments],
        key=evidence_item_weight,
        reverse=True,
    )[:10]
    top_refs = {str(item.get("id")) for item in top_available if item.get("id")}
    used_refs = {
        str(signal.get("ref"))
        for signal in supporting_signals
        if isinstance(signal, dict) and signal.get("ref")
    }
    used_top_refs = used_refs & top_refs
    total_weight = sum(evidence_item_weight(item) for item in top_available)
    used_weight = sum(evidence_item_weight(item) for item in top_available if str(item.get("id")) in used_top_refs)
    return {
        "usedSupportingSignals": len(used_top_refs),
        "totalAvailableSignals": len(top_available),
        "coverage": round(used_weight / total_weight, 3) if total_weight else 0,
    }


def evidence_item_weight(item: dict[str, Any]) -> int:
    return max(coerce_int(item.get("strength")), coerce_int(item.get("score")), 1)


def downgrade_confidence(value: str) -> str:
    if value == "high":
        return "medium"
    if value == "medium":
        return "low"
    return "low"


def verdict_reason_tied_to_evidence(
    reason: str,
    supporting_signals: list[dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> bool:
    reason_terms = meaningful_terms(reason)
    if len(reason_terms) < 3:
        return False
    if re.search(r"\b(good|useful|interesting|worth watching|great video|strong evidence)\b", reason.lower()) and len(reason_terms) < 6:
        return False
    evidence_terms: set[str] = set()
    for signal in supporting_signals:
        if not isinstance(signal, dict):
            continue
        ref = str(signal.get("ref") or "")
        evidence_terms.update(meaningful_terms(str(signal.get("reason") or "")))
        evidence_terms.update(meaningful_terms(evidence_text_for_ref(ref, key_claims, key_segments)))
    return len(reason_terms & evidence_terms) >= 2


def grounded_verdict_reason(
    supporting_signals: list[dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> str:
    first = supporting_signals[0] if supporting_signals else {}
    ref = str(first.get("ref") or "")
    text = evidence_text_for_ref(ref, key_claims, key_segments)
    if ref and text:
        return f"Recommendation is based on {ref}: {text[:180]}"
    return "Recommendation is limited because the supporting evidence is sparse or unclear."


def decision_verdict_reason(
    *,
    should_watch: bool,
    supporting_signals: list[dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
    confidence: str,
) -> str:
    value = concise_value_phrase(supporting_signals, key_claims, key_segments)
    if procedural_steps:
        skip = "you need a complete step-by-step recipe" if len(procedural_steps) <= 2 else "you need only a quick summary"
    else:
        skip = "you need repeatable steps"
    if confidence == "low":
        skip = f"{skip} or high-confidence evidence"
    if should_watch:
        return f"Watch for {value}. Skip if {skip}."
    return f"Skip if {skip}. Watch only for {value}."


def concise_value_phrase(
    supporting_signals: list[dict[str, Any]],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
) -> str:
    first = supporting_signals[0] if supporting_signals else {}
    ref = str(first.get("ref") or "")
    text = str(first.get("reason") or evidence_text_for_ref(ref, key_claims, key_segments))
    phrase = natural_short_phrase(text)
    if phrase:
        return phrase
    return "the cited high-signal moments"


def natural_short_phrase(text: str) -> str:
    text = re.sub(r"^Segment score \d+:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        return ""
    words = re.findall(r"[A-Za-z0-9']+", text)
    if not words:
        return ""
    phrase = " ".join(words[:9]).strip()
    return phrase[:90]


def meaningful_terms(text: str) -> set[str]:
    stop = {
        "this", "that", "with", "from", "into", "video", "watch", "worth", "because",
        "evidence", "strong", "useful", "good", "great", "recommendation", "based",
        "contains", "claim", "segment", "signal", "signals", "confidence",
    }
    return {
        word
        for word in re.findall(r"[a-z][a-z0-9]{2,}", text.lower())
        if word not in stop
    }


def meaningful_terms_ordered(text: str) -> list[str]:
    ordered = []
    seen: set[str] = set()
    for word in re.findall(r"[a-z][a-z0-9]{2,}", text.lower()):
        if word in seen or word not in meaningful_terms(text):
            continue
        seen.add(word)
        ordered.append(word)
    return ordered


def detect_claim_contradictions(key_claims: list[dict[str, Any]]) -> list[str]:
    contradictions = []
    for index, left in enumerate(key_claims):
        for right in key_claims[index + 1:]:
            if not claims_contradict(str(left.get("text") or ""), str(right.get("text") or "")):
                continue
            contradictions.append(f"{left.get('id')} conflicts with {right.get('id')}")
    return contradictions[:3]


def claims_contradict(left: str, right: str) -> bool:
    left_terms = claim_topic_terms(left)
    right_terms = claim_topic_terms(right)
    if len(left_terms & right_terms) < 2:
        return False
    left_polarity = claim_polarity(left)
    right_polarity = claim_polarity(right)
    return left_polarity * right_polarity == -1


def claim_topic_terms(text: str) -> set[str]:
    polarity_words = {
        "increase", "increases", "increased", "reduce", "reduces", "reduced", "better", "worse",
        "faster", "slower", "can", "cannot", "will", "wont", "won", "not", "never", "always",
        "more", "less", "accurate", "inaccurate", "works", "fails", "safe", "unsafe",
    }
    return {term for term in meaningful_terms(text) if term not in polarity_words}


def claim_polarity(text: str) -> int:
    lower = text.lower()
    negative = len(re.findall(r"\b(cannot|can't|won't|not|never|fails|failed|worse|slower|reduces|reduced|unsafe|inaccurate|less)\b", lower))
    positive = len(re.findall(r"\b(can|will|works|worked|better|faster|increases|increased|safe|accurate|more|improves|improved)\b", lower))
    if positive > negative:
        return 1
    if negative > positive:
        return -1
    return 0


def negative_decision_gaps(
    gaps: list[str],
    *,
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
    issues: list[str],
) -> list[str]:
    specific = [
        gap for gap in dedupe_strings(gaps)
        if not vague_negative_gap(gap)
    ]
    if len(key_claims) < 3:
        specific.append(f"Only {len(key_claims)} timestamped claims were detected, below the decision threshold of 3.")
    if not procedural_steps:
        specific.append("No transcript-grounded procedural steps were detected, so there is nothing reliable to replicate.")
    if len(key_segments) < 3:
        specific.append(f"Only {len(key_segments)} scored evidence segments were available for time ROI.")
    rebuilt = dedupe_strings(specific)[:6]
    if rebuilt != dedupe_strings(gaps):
        issues.append("negative_decision_gaps_rebuilt")
    return rebuilt or ["Evidence is too sparse to identify a concrete learning outcome."]


def vague_negative_gap(text: str) -> bool:
    lower = text.lower().strip()
    vague = {
        "not much", "unclear", "limited", "not enough", "nothing", "n/a",
        "no major gaps detected from deterministic evidence",
    }
    return lower in vague or len(meaningful_terms(text)) < 3


def uncertainty_severity(
    issues: list[str],
    quality: dict[str, Any],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[str],
    content_type: str,
) -> str:
    if "minimum_evidence_threshold_not_met" in issues or (len(key_claims) < 2 and len(key_segments) < 2):
        return "high"
    if "claim_contradiction_detected" in issues:
        return "high"
    if quality.get("detected_issues") or quality.get("automatic_captions") or quality.get("confidence") == "medium":
        return "medium"
    if not procedural_steps and content_type == "tutorial":
        return "high"
    if not procedural_steps and content_type in {"review", "opinion"}:
        return "medium"
    if issues:
        return "medium"
    return "low"


def log_validation_result(video_id: str, validation: dict[str, Any]) -> None:
    issues = validation.get("issues") if isinstance(validation.get("issues"), list) else []
    coverage = validation.get("evidenceCoverage") if isinstance(validation.get("evidenceCoverage"), dict) else {}
    if validation.get("degraded") or coverage.get("coverage", 1) < 0.25:
        logger.warning(
            "video_intelligence_v2_validation video_id=%s degraded=%s valid=%s coverage=%s issues=%s",
            video_id,
            validation.get("degraded"),
            validation.get("valid"),
            coverage.get("coverage"),
            ",".join(str(issue) for issue in issues),
        )


def coerce_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def confidence_from_counts(strong_claim_count: int, high_segment_count: int, transcript_confidence: str) -> str:
    if transcript_confidence == "low":
        return "low"
    if strong_claim_count >= 3 and high_segment_count >= 3:
        return "high"
    if strong_claim_count or high_segment_count >= 2:
        return "medium"
    return "low"


def first_timestamp(items: list[dict[str, Any]]) -> str | None:
    starts = [str(item.get("start") or "") for item in items if item.get("start")]
    return min(starts, key=parse_timestamp_sort_key) if starts else None


def parse_timestamp_sort_key(timestamp: str) -> float:
    parts = [float(part) for part in re.findall(r"\d+(?:\.\d+)?", timestamp)]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0] if parts else 0


def infer_depth(repeated_concepts: list[Any], procedural_steps: list[Any], key_claims: list[Any]) -> str:
    concept_text = " ".join(str(item).lower() for item in repeated_concepts)
    if re.search(r"\b(api|model|architecture|optimization|benchmark|implementation|deployment|advanced)\b", concept_text):
        return "advanced"
    if procedural_steps or len(key_claims) >= 4:
        return "intermediate"
    return "introductory"


def infer_content_type(
    metadata: dict[str, Any],
    key_claims: list[Any],
    procedural_steps: list[Any],
    preanalysis: dict[str, Any],
) -> str:
    title = str(metadata.get("title") or "").lower()
    if procedural_steps or re.search(r"\b(how to|tutorial|guide|build|create|setup)\b", title):
        return "tutorial"
    if re.search(r"\b(review|tested|vs|versus|best|worst)\b", title):
        return "review"
    if re.search(r"\b(news|announced|launch|update|breaking)\b", title):
        return "news"
    if key_claims:
        return "opinion"
    ctas = preanalysis.get("cta_segments") if isinstance(preanalysis.get("cta_segments"), list) else []
    return "entertainment" if ctas else "opinion"


def uncertainty_reasons_for(
    transcript_confidence: str,
    quality: dict[str, Any],
    key_claims: list[Any],
    key_segments: list[Any],
    procedural_steps: list[Any],
    provider_error: str | None,
) -> list[str]:
    reasons = []
    if transcript_confidence != "high":
        reasons.append("auto captions noisy" if quality.get("automatic_captions") else "transcript confidence below high")
    if len(key_claims) < 2:
        reasons.append("few strong claims detected")
    if len(key_segments) < 2:
        reasons.append("few high-signal segments detected")
    if not procedural_steps:
        reasons.append("no procedural content")
    if provider_error:
        reasons.append("LLM unavailable; rule-based intelligence generated")
    return reasons or ["none detected"]


def verdict_reason(
    should_watch: bool,
    strong_claims: list[dict[str, Any]],
    high_segments: list[dict[str, Any]],
    procedural_steps: list[Any],
    repeated_concepts: list[Any],
) -> str:
    if not should_watch:
        return "Not enough timestamped claims, procedural steps, or high-scoring segments were detected."
    if procedural_steps:
        return f"Useful procedural content is present, with {len(procedural_steps)} transcript-grounded steps."
    if strong_claims:
        return f"Contains {len(strong_claims)} strong timestamped claims around {', '.join(map(str, repeated_concepts[:3]))}."
    return f"Contains {len(high_segments)} high-scoring segments that concentrate the main value."


def supporting_signals(
    strong_claims: list[dict[str, Any]],
    high_segments: list[dict[str, Any]],
    repeated_concepts: list[Any],
) -> list[dict[str, str]]:
    signals = [
        {"type": "claim", "ref": str(claim.get("id")), "reason": str(claim.get("text", ""))[:180]}
        for claim in strong_claims[:2]
    ]
    signals.extend(
        {"type": "segment", "ref": str(segment.get("id")), "reason": f"Segment score {segment.get('score')}: {str(segment.get('text', ''))[:160]}"}
        for segment in high_segments[:2]
    )
    return signals[:5]


def learning_gets(key_claims: list[dict[str, Any]], key_segments: list[dict[str, Any]], repeated_concepts: list[Any]) -> list[str]:
    items = [str(claim.get("text")) for claim in key_claims[:3] if claim.get("text")]
    if len(items) < 3:
        items.extend(str(segment.get("text")) for segment in key_segments[: 3 - len(items)] if segment.get("text"))
    if not items and repeated_concepts:
        items.append(f"Main concepts: {', '.join(map(str, repeated_concepts[:5]))}")
    return items[:4]


def learning_gaps(procedural_steps: list[Any], key_claims: list[Any], transcript_confidence: str) -> list[str]:
    gaps = []
    if not procedural_steps:
        gaps.append("No transcript-grounded step-by-step procedure.")
    if len(key_claims) < 2:
        gaps.append("Limited claim-level evidence.")
    if transcript_confidence != "high":
        gaps.append("Transcript quality limits precision.")
    return gaps or ["No major gaps detected from deterministic evidence."]


def audience_for(depth: str, content_type: str) -> str:
    if content_type == "tutorial":
        return f"{depth} viewers who want usable steps from the video."
    return f"{depth} viewers deciding whether the video has enough evidence to watch."


def infer_prerequisites(repeated_concepts: list[Any], depth: str) -> list[str]:
    if depth == "introductory":
        return []
    return [f"Basic familiarity with {concept}" for concept in repeated_concepts[:2]]


def build_time_breakdown(
    key_segments: list[dict[str, Any]],
    strong_claims: list[dict[str, Any]],
    preanalysis: dict[str, Any],
) -> dict[str, Any]:
    must_watch_source = key_segments[:4] or strong_claims[:4]
    must_watch = [
        {
            "start": str(item.get("start", "")),
            "end": str(item.get("end", "")),
            "reason": f"High signal evidence ({item.get('id', 'claim')}) with score/strength {item.get('score', item.get('strength'))}.",
        }
        for item in must_watch_source
    ]
    skippable = [
        {
            "start": str(item.get("start", "")),
            "end": str(item.get("end", "")),
            "reason": "Sponsor, CTA, or promotional language detected.",
        }
        for item in (preanalysis.get("cta_segments") or [])[:3]
    ]
    return {
        "mustWatch": must_watch,
        "skippable": skippable,
        "why": "Selections use deterministic segment scores, claim strength, procedural language, and CTA detection rather than chapter titles.",
        "confidence": "medium" if must_watch else "low",
    }


def infer_tools_from_steps(procedural_steps: list[Any], repeated_concepts: list[Any]) -> list[str]:
    text = " ".join(str(step) for step in procedural_steps).lower()
    tools = []
    for concept in repeated_concepts:
        concept_text = str(concept)
        if len(concept_text) > 2 and concept_text.lower() in text:
            tools.append(concept_text)
    return tools[:8]


def replication_difficulty(procedural_steps: list[Any]) -> str:
    if not procedural_steps:
        return "not applicable"
    if len(procedural_steps) <= 3:
        return "low"
    if len(procedural_steps) <= 8:
        return "medium"
    return "high"


def strength_confidence(strength: int) -> str:
    if strength >= 4:
        return "high"
    if strength >= 2:
        return "medium"
    return "low"


def build_credibility(key_claims: list[dict[str, Any]], preanalysis: dict[str, Any], transcript_confidence: str) -> dict[str, Any]:
    trusted = [
        str(claim.get("text"))
        for claim in key_claims
        if coerce_int(claim.get("strength")) >= 4
    ][:5]
    careful = [
        str(claim.get("text"))
        for claim in key_claims
        if coerce_int(claim.get("strength")) <= 2
    ][:5]
    if preanalysis.get("cta_segments"):
        careful.append("Promotional or CTA language appears in the transcript.")
    confidence = "high" if trusted and transcript_confidence == "high" else "medium" if trusted else "low"
    return {
        "claimsToTrust": trusted,
        "claimsToBeCarefulWith": careful,
        "overall": "Trust claims with numbers, process explanations, or repeated support; treat vague or promotional claims carefully.",
        "confidence": confidence,
    }


def build_creator_strategy(preanalysis: dict[str, Any]) -> dict[str, str]:
    question_segments = preanalysis.get("question_segments") or []
    cta_segments = preanalysis.get("cta_segments") or []
    high_segments = preanalysis.get("high_signal_segments") or []
    return {
        "hook": "Question-based hook" if question_segments else "Opening hook not strongly detected",
        "retention": "Uses recurring high-signal explanation segments" if len(high_segments) >= 3 else "Limited retention pattern detected",
        "monetization": "CTA or sponsor language detected" if cta_segments else "No explicit monetization language detected",
        "pattern": "challenge/tutorial pattern" if (preanalysis.get("evidence") or {}).get("proceduralSteps") else "claim-led commentary pattern",
    }


def deterministic_summary(
    metadata: dict[str, Any],
    key_claims: list[dict[str, Any]],
    key_segments: list[dict[str, Any]],
    procedural_steps: list[Any],
) -> str:
    title = str(metadata.get("title") or "This video")
    if procedural_steps:
        return f"{title} contains transcript-grounded procedural content with {len(procedural_steps)} detected steps. The most valuable sections are the high-scoring timestamped segments."
    if key_claims:
        return f"{title} is driven by timestamped claims rather than step-by-step instruction. Use the claims and must-watch segments to decide whether the evidence is strong enough."
    if key_segments:
        return f"{title} has a few high-signal moments, but limited claim-level evidence. Confidence is reduced because the useful material is sparse."
    return f"{title} has insufficient structured evidence for decision-grade analysis."


def recommended_questions(content_type: str, has_steps: bool) -> list[str]:
    questions = ["Which timestamps are worth watching first?", "Which claims have the strongest evidence?"]
    if has_steps or content_type == "tutorial":
        questions.append("What steps can I replicate from the transcript?")
    return questions


@app.post("/api/jobs/{job_id}/ask")
def ask_job(job_id: str, request: AskRequest) -> dict[str, Any]:
    load_job(job_id)
    metadata_path = job_dir(job_id) / "metadata.json"
    transcript_path = job_dir(job_id) / "transcript.json"
    preanalysis_path = job_dir(job_id) / "preanalysis.json"
    analysis_path = job_dir(job_id) / "analysis.json"
    if not metadata_path.exists() or not transcript_path.exists():
        raise HTTPException(status_code=409, detail="Metadata and transcript are required for video Q&A")
    if not preanalysis_path.exists():
        preanalysis = build_preanalysis(read_json(metadata_path), read_json(transcript_path))
        write_json(preanalysis_path, preanalysis)
        sync_preanalysis_artifact(job_id)

    try:
        provider = get_analysis_provider()
        answer = provider.answer_question(
            question=request.question,
            metadata=read_json(metadata_path),
            analysis=read_json(analysis_path) if analysis_path.exists() else None,
            preanalysis=read_json(preanalysis_path),
        )
    except MissingProviderConfig as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    answer["generated_at"] = now_iso()
    return answer


@app.get("/api/jobs/{job_id}/export/json")
def export_job_json(job_id: str) -> dict[str, Any]:
    load_job(job_id)
    return {
        "job": read_json(job_file(job_id)),
        "result": read_optional_json(job_id, "result.json"),
        "metadata": read_optional_json(job_id, "metadata.json"),
        "raw_metadata": read_optional_json(job_id, "raw_metadata.json"),
        "transcript": read_optional_json(job_id, "transcript.json"),
        "preanalysis": read_optional_json(job_id, "preanalysis.json"),
        "analysis": read_optional_json(job_id, "analysis.json"),
    }


@app.get("/api/jobs/{job_id}/export/transcript.txt")
def export_transcript_text(job_id: str) -> Response:
    load_job(job_id)
    transcript = read_optional_json(job_id, "transcript.json")
    if not transcript:
        raise HTTPException(status_code=404, detail="Transcript not found")
    lines = [
        f"[{segment.get('start', '')} - {segment.get('end', '')}] {segment.get('text', '')}"
        for segment in transcript.get("segments", [])
    ]
    return text_download("\n".join(lines), export_filename(job_id, "transcript", "txt"), "text/plain")


@app.get("/api/jobs/{job_id}/export/markdown")
def export_markdown(job_id: str) -> Response:
    load_job(job_id)
    metadata = read_optional_json(job_id, "metadata.json") or {}
    transcript = read_optional_json(job_id, "transcript.json")
    preanalysis = read_optional_json(job_id, "preanalysis.json")
    analysis = read_optional_json(job_id, "analysis.json")
    markdown = build_markdown_export(metadata, transcript, preanalysis, analysis)
    return text_download(markdown, export_filename(job_id, "report", "md"), "text/markdown")


@app.get("/api/jobs/{job_id}/export/transcript_chapters.md")
def export_chaptered_transcript(job_id: str) -> Response:
    load_job(job_id)
    transcript = read_optional_json(job_id, "transcript.json")
    preanalysis = read_optional_json(job_id, "preanalysis.json")
    if not transcript:
        raise HTTPException(status_code=404, detail="Transcript not found")
    markdown = build_chaptered_transcript_markdown(transcript, preanalysis)
    return text_download(markdown, export_filename(job_id, "chapters", "md"), "text/markdown")


@app.get("/api/jobs/{job_id}/export/claims.csv")
def export_claims_csv(job_id: str) -> Response:
    load_job(job_id)
    analysis = read_optional_json(job_id, "analysis.json")
    preanalysis = read_optional_json(job_id, "preanalysis.json")
    rows = analysis.get("claims") if analysis else None
    if not rows:
        rows = preanalysis.get("candidate_claims") if preanalysis else []
    csv_text = rows_to_csv(rows or [], ["start", "end", "claim", "text", "evidence", "confidence"])
    return text_download(csv_text, export_filename(job_id, "claims", "csv"), "text/csv")


@app.get("/api/jobs/{job_id}/export/key_moments.csv")
def export_key_moments_csv(job_id: str) -> Response:
    load_job(job_id)
    analysis = read_optional_json(job_id, "analysis.json")
    rows = analysis.get("key_moments") if analysis else []
    csv_text = rows_to_csv(rows or [], ["start", "end", "title", "detail"])
    return text_download(csv_text, export_filename(job_id, "key-moments", "csv"), "text/csv")


def extract_video(job_id: str) -> None:
    lock_path = job_dir(job_id) / ".lock"
    if lock_path.exists():
        return
    lock_path.write_text(str(threading.get_ident()), encoding="utf-8")

    try:
        job = load_job(job_id)
        extractor = get_extractor(job.url)
        if not extractor:
            raise RuntimeError("unsupported URL")
        extractor.extract(job.id, job.url)
        auto_analyze_extracted_video(job.id)
    except Exception as exc:
        failed_job = update_job(
            job_id,
            status="failed",
            progress=100,
            error=str(exc),
            warnings=[warning_payload("METADATA_EXTRACTION_FAILED", str(exc), "error")],
        )
        write_failed_result(job_id, failed_job)
    finally:
        lock_path.unlink(missing_ok=True)


def auto_analyze_extracted_video(job_id: str) -> None:
    if (job_dir(job_id) / "analysis.json").exists():
        return
    if not (job_dir(job_id) / "metadata.json").exists() or not (job_dir(job_id) / "transcript.json").exists():
        return

    try:
        analyze_job(job_id)
    except HTTPException as exc:
        record_auto_analysis_warning(job_id, str(exc.detail))
    except Exception as exc:
        logger.exception("AUTO_ANALYSIS_FAILED job_id=%s", job_id)
        record_auto_analysis_warning(job_id, str(exc))


def record_auto_analysis_warning(job_id: str, message: str) -> None:
    try:
        job = load_job(job_id)
    except HTTPException:
        return
    warnings = [
        warning
        for warning in job.warnings
        if warning.get("code") != "AUTO_ANALYSIS_FAILED"
    ]
    warnings.append(warning_payload(
        "AUTO_ANALYSIS_FAILED",
        f"Extraction completed, but default analysis could not run: {message}",
        "warning",
    ))
    update_job(job_id, warnings=warnings)


def search_youtube(query: str) -> dict[str, Any]:
    options = {
        "quiet": True,
        "skip_download": True,
        "no_warnings": True,
        "extract_flat": True,
        "extractor_args": {"youtubetab": {"approximate_date": [""]}},
    }
    with YoutubeDL(options) as ydl:
        return ydl.extract_info(f"ytsearch10:{query}", download=False)


def fetch_youtube_account(url: str) -> dict[str, Any]:
    options = {
        "quiet": True,
        "skip_download": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": 20,
        "extractor_args": {"youtubetab": {"approximate_date": [""]}},
    }
    with YoutubeDL(options) as ydl:
        return ydl.extract_info(url, download=False)


def run_account_analysis(analysis_id: str, limit: int) -> None:
    try:
        analysis = update_account_analysis(analysis_id, status="collecting")
        info = fetch_youtube_account(youtube_account_videos_url(analysis.url))
        account = account_identity_from_info(info, analysis.url)
        candidates = collect_account_candidates(info, limit, account.name)
        if not candidates:
            update_account_analysis(
                analysis_id,
                status="failed",
                account=account,
                errors=[
                    warning_payload(
                        "NO_ACCOUNT_VIDEOS",
                        "No supported YouTube videos were discovered for this account.",
                        "error",
                    )
                ],
            )
            return

        analysis = update_account_analysis(
            analysis_id,
            status="extracting",
            account=account,
            video_candidates=candidates,
        )
        account_source = AccountSource(
            account_name=account.name,
            account_url=account.url,
            account_id=account.id,
            account_handle=account.handle,
        )
        jobs = [
            create_job_record(
                url=str(candidate["url"]),
                goal="Extract transcript and useful details",
                search_session_id=None,
                discovery_query=account.name,
                discovery_source="youtube_account_analysis",
                account_analysis_id=analysis_id,
                account_source=account_source,
                selected_candidate=search_candidate_from_account_candidate(candidate),
                extraction_mode="yt_dlp",
            )
            for candidate in candidates
        ]
        job_ids = [job.id for job in jobs]
        for job in jobs:
            update_job(job.id, selected_job_ids=job_ids)
        update_account_analysis(analysis_id, job_ids=job_ids)

        for job in jobs:
            extract_video(job.id)

        update_account_analysis(analysis_id, status="analyzing")
        metrics = compute_account_metrics(analysis_id)
        warnings = load_account_analysis(analysis_id).warnings
        llm_failed = False
        try:
            llm_summary = generate_account_llm_summary(analysis_id, metrics)
        except Exception as exc:
            llm_summary = None
            llm_failed = True
            warnings = append_unique_warning(
                warnings,
                warning_payload(
                    "LLM_SUMMARY_FAILED",
                    f"LLM summary was skipped because synthesis failed: {exc}",
                    "warning",
                ),
            )
        if llm_summary is None and not llm_failed:
            warnings = append_unique_warning(
                warnings,
                warning_payload(
                    "LLM_NOT_CONFIGURED",
                    "LLM summary was skipped because no provider is configured.",
                    "info",
                ),
            )
        warnings = append_account_session_evidence_warnings(warnings, metrics)

        final_status = account_analysis_final_status(job_ids)
        update_account_analysis(
            analysis_id,
            status=final_status,
            metrics=metrics,
            llm_summary=llm_summary,
            warnings=warnings,
        )
    except Exception as exc:
        finalize_account_analysis_failure(
            analysis_id,
            warning_payload(
                "ACCOUNT_ANALYSIS_FAILED",
                str(exc),
                "error",
            ),
        )


def account_analysis_is_stale(analysis: AccountAnalysisRecord) -> bool:
    if analysis.status not in {"collecting", "extracting", "analyzing"}:
        return False
    try:
        updated_at = datetime.fromisoformat(analysis.updated_at)
    except ValueError:
        return True
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - updated_at).total_seconds() > ACCOUNT_ANALYSIS_STALE_SECONDS


def finalize_account_analysis_failure(analysis_id: str, error: dict[str, str]) -> AccountAnalysisRecord:
    try:
        analysis = load_account_analysis(analysis_id)
        metrics = compute_account_metrics(analysis_id) if analysis.job_ids else analysis.metrics
        final_status = account_analysis_final_status(analysis.job_ids) if analysis.job_ids else "failed"
        errors = append_unique_warning(analysis.errors, error)
        return update_account_analysis(
            analysis_id,
            status=final_status,
            metrics=metrics,
            errors=errors,
        )
    except Exception:
        return update_account_analysis(
            analysis_id,
            status="failed",
            errors=[error],
        )


def account_identity_from_info(info: dict[str, Any], fallback_url: str) -> AccountIdentity:
    account_url = str(info.get("webpage_url") or info.get("channel_url") or fallback_url)
    if account_url.endswith("/videos"):
        account_url = account_url.removesuffix("/videos")
    account_id = info.get("channel_id") or info.get("uploader_id") or info.get("id")
    return AccountIdentity(
        name=str(info.get("channel") or info.get("uploader") or info.get("title") or account_id or "YouTube account"),
        url=account_url,
        id=str(account_id) if account_id else None,
        handle=youtube_account_handle(account_url) or youtube_account_handle(fallback_url),
    )


def collect_account_candidates(info: dict[str, Any], limit: int, account_name: str) -> list[dict[str, Any]]:
    candidates = []
    for entry in (info.get("entries") or []):
        if not isinstance(entry, dict):
            continue
        result = normalize_search_result(entry)
        if not result or not is_supported_youtube_video_url(result.url):
            continue
        candidate = result.model_dump()
        duration_seconds = entry.get("duration")
        candidate["duration_seconds"] = int(duration_seconds) if isinstance(duration_seconds, (int, float)) else 0
        candidate["channel"] = candidate["channel"] or account_name
        candidates.append(candidate)
        if len(candidates) >= min(limit, 10):
            break
    return candidates


def search_candidate_from_account_candidate(candidate: dict[str, Any]) -> SearchResultCandidate:
    return SearchResultCandidate(
        title=str(candidate.get("title") or ""),
        url=str(candidate.get("url") or ""),
        channel=str(candidate.get("channel") or ""),
        thumbnail=str(candidate.get("thumbnail") or ""),
        duration=str(candidate.get("duration") or ""),
        duration_string=str(candidate.get("duration_string") or candidate.get("duration") or "") or None,
        upload_date=str(candidate.get("upload_date")) if candidate.get("upload_date") else None,
        timestamp=candidate.get("timestamp") if isinstance(candidate.get("timestamp"), int) else None,
        view_count=candidate.get("view_count") if isinstance(candidate.get("view_count"), int) else None,
    )


def account_analysis_final_status(job_ids: list[str]) -> AccountAnalysisStatus:
    if not job_ids:
        return "failed"
    jobs = [load_job(job_id) for job_id in job_ids]
    if all(job.status == "indexed" for job in jobs):
        return "complete"
    if any(job.status in {"indexed", "partial"} and (job_dir(job.id) / "result.json").exists() for job in jobs):
        return "partial"
    return "failed"


def append_unique_warning(warnings: list[dict[str, str]], warning: dict[str, str]) -> list[dict[str, str]]:
    if any(item.get("code") == warning.get("code") for item in warnings):
        return warnings
    return [*warnings, warning]


def append_account_session_evidence_warnings(
    warnings: list[dict[str, str]],
    metrics: dict[str, Any],
) -> list[dict[str, str]]:
    provenance = metrics.get("provenance_summary") if isinstance(metrics.get("provenance_summary"), dict) else {}
    total_videos = int(provenance.get("total_videos") or 0)
    videos_with_session = int(provenance.get("videos_with_session_evidence") or 0)
    stale_count = int(provenance.get("stale_evidence_count") or 0)
    discrepancy_count = int(provenance.get("discrepancy_count") or 0)
    if 0 < videos_with_session < total_videos:
        warnings = append_unique_warning(
            warnings,
            warning_payload(
                "SESSION_EVIDENCE_PARTIAL",
                "Session evidence was available for only some analyzed videos.",
                "info",
            ),
        )
    if stale_count:
        warnings = append_unique_warning(
            warnings,
            warning_payload(
                "SESSION_EVIDENCE_STALE",
                "Some attached session evidence was stale and was not used for freshness-sensitive fields.",
                "warning",
            ),
        )
    if discrepancy_count:
        warnings = append_unique_warning(
            warnings,
            warning_payload(
                "SESSION_EVIDENCE_DISCREPANCIES",
                "Some session evidence differed from yt-dlp fields; yt-dlp values were preserved.",
                "info",
            ),
        )
    return warnings


def compute_account_metrics(analysis_id: str) -> dict[str, Any]:
    analysis = load_account_analysis(analysis_id)
    results = []
    jobs = [load_job(job_id) for job_id in analysis.job_ids]
    for job in jobs:
        result_path = job_dir(job.id) / "result.json"
        if result_path.exists():
            results.append(read_json(result_path))

    complete_count = sum(1 for result in results if result.get("status") == "complete")
    partial_count = sum(1 for result in results if result.get("status") == "partial")
    failed_count = len(analysis.job_ids) - len(results) + sum(1 for result in results if result.get("status") == "failed")

    uploaded_dates = sorted(
        date
        for date in (nested_get(result, ["timestamps", "uploaded_at"]) for result in results)
        if isinstance(date, str) and date
    )
    durations = [
        int(seconds)
        for seconds in (nested_get(result, ["duration", "seconds"]) for result in results)
        if isinstance(seconds, (int, float))
    ]
    views = [
        int(count)
        for count in (nested_get(result, ["engagement", "views"]) for result in results)
        if isinstance(count, (int, float))
    ]
    titles = [str(result.get("title") or "") for result in results if result.get("title")]
    all_terms = Counter(term for title in titles for term in tokenize_metric_terms(title))

    signal_terms: Counter[str] = Counter()
    links: Counter[str] = Counter()
    videos_with_transcripts = 0
    warning_codes: Counter[str] = Counter()
    analyzed_videos: list[dict[str, Any]] = []
    videos_with_session_evidence = 0
    videos_with_hybrid_result = 0
    stale_evidence_count = 0
    discrepancy_count = 0
    for result in results:
        evidence_sources = result.get("evidence_sources") if isinstance(result.get("evidence_sources"), list) else []
        if any(isinstance(source, dict) and source.get("source") == "browser_extension" and source.get("status") != "skipped" for source in evidence_sources):
            videos_with_session_evidence += 1
        if result.get("extraction_mode") == "hybrid":
            videos_with_hybrid_result += 1
        discrepancies = result.get("merge_discrepancies") if isinstance(result.get("merge_discrepancies"), list) else []
        discrepancy_count += len(discrepancies)
        if nested_get(result, ["transcript", "available"]):
            videos_with_transcripts += 1
        for item in nested_get(result, ["signals", "top_terms"]) or []:
            if isinstance(item, dict) and item.get("term"):
                signal_terms[str(item["term"])] += int(item.get("count") or 1)
        for link in nested_get(result, ["signals", "links"]) or []:
            links[str(link)] += 1
        for warning in result.get("warnings") or []:
            if isinstance(warning, dict) and warning.get("code"):
                warning_codes[str(warning["code"])] += 1
                if warning.get("code") == "SESSION_EVIDENCE_STALE":
                    stale_evidence_count += 1

    for job_id, candidate in zip(analysis.job_ids, analysis.video_candidates):
        try:
            job = load_job(job_id)
        except HTTPException:
            job = None
        result_path = job_dir(job_id) / "result.json"
        result = read_json(result_path) if result_path.exists() else {}
        result_warnings = result.get("warnings") if isinstance(result, dict) else []
        analyzed_videos.append(
            {
                "url": str(candidate.get("url") or ""),
                "status": str(result.get("status") or (job.status if job else "failed")),
                "transcript_available": nested_get(result, ["transcript", "available"])
                if isinstance(nested_get(result, ["transcript", "available"]), bool)
                else None,
                "warning_count": len(result_warnings) if isinstance(result_warnings, list) else 0,
            }
        )

    return {
        "video_count": len(analysis.video_candidates),
        "complete_count": complete_count,
        "partial_count": partial_count,
        "failed_count": failed_count,
        "date_range": {
            "oldest": uploaded_dates[0] if uploaded_dates else None,
            "newest": uploaded_dates[-1] if uploaded_dates else None,
        },
        "duration": {
            "average_seconds": round(sum(durations) / len(durations), 2) if durations else None,
            "shortest_seconds": min(durations) if durations else None,
            "longest_seconds": max(durations) if durations else None,
            "duration_count": len(durations),
        },
        "engagement": {
            "average_views": round(sum(views) / len(views), 2) if views else None,
            "highest_views": max(views) if views else None,
            "lowest_views": min(views) if views else None,
            "view_count_count": len(views),
        },
        "title_patterns": {
            "common_terms": [{"term": term, "count": count} for term, count in all_terms.most_common(10)],
            "average_title_length": round(sum(len(title) for title in titles) / len(titles), 2) if titles else 0,
            "uses_questions_count": sum(1 for title in titles if "?" in title),
            "uses_caps_count": sum(1 for title in titles if title_has_caps_emphasis(title)),
        },
        "content_signals": {
            "common_top_terms": [{"term": term, "count": count} for term, count in signal_terms.most_common(10)],
            "common_links": [{"url": url, "count": count} for url, count in links.most_common(10)],
            "videos_with_transcripts": videos_with_transcripts,
        },
        "analyzed_videos": analyzed_videos,
        "provenance_summary": {
            "total_videos": len(analysis.job_ids),
            "videos_with_session_evidence": videos_with_session_evidence,
            "videos_with_hybrid_result": videos_with_hybrid_result,
            "stale_evidence_count": stale_evidence_count,
            "discrepancy_count": discrepancy_count,
        },
        "warnings_summary": [{"code": code, "count": count} for code, count in warning_codes.most_common()],
    }


def generate_account_llm_summary(analysis_id: str, metrics: dict[str, Any]) -> dict[str, Any] | None:
    try:
        provider = get_analysis_provider()
    except MissingProviderConfig:
        return None

    analysis = load_account_analysis(analysis_id)
    packet = build_account_llm_packet(analysis, metrics)
    prompt = (
        "Analyze this YouTube account from structured extraction data only.\n"
        "Return JSON with exactly these keys: summary, patterns, opportunities, risks_or_limitations.\n"
        "Keep the summary concise and do not invent missing facts.\n\n"
        f"PACKET:\n{json.dumps(packet, ensure_ascii=False)[:60000]}"
    )
    response = provider.client.chat.completions.create(
        model=provider.model,
        messages=[
            {
                "role": "system",
                "content": "You synthesize account-level video patterns from structured data. Return only valid JSON.",
            },
            {"role": "user", "content": prompt},
        ],
        response_format={"type": "json_object"},
    )
    content = response.choices[0].message.content or "{}"
    parsed = json.loads(content)
    return {
        "provider": "openai",
        "model": provider.model,
        "summary": str(parsed.get("summary") or ""),
        "patterns": parsed.get("patterns") if isinstance(parsed.get("patterns"), list) else [],
        "opportunities": parsed.get("opportunities") if isinstance(parsed.get("opportunities"), list) else [],
        "risks_or_limitations": (
            parsed.get("risks_or_limitations") if isinstance(parsed.get("risks_or_limitations"), list) else []
        ),
    }


def build_account_llm_packet(analysis: AccountAnalysisRecord, metrics: dict[str, Any]) -> dict[str, Any]:
    videos = []
    warnings = []
    for job_id in analysis.job_ids:
        result = read_optional_json(job_id, "result.json")
        if not result:
            continue
        videos.append({
            "title": result.get("title"),
            "upload_date": nested_get(result, ["timestamps", "uploaded_at"]),
            "views": nested_get(result, ["engagement", "views"]),
            "duration_seconds": nested_get(result, ["duration", "seconds"]),
            "status": result.get("status"),
            "top_terms": nested_get(result, ["signals", "top_terms"]) or [],
            "links": nested_get(result, ["signals", "links"]) or [],
            "transcript_available": nested_get(result, ["transcript", "available"]),
        })
        warnings.extend(result.get("warnings") or [])
    return {
        "account": analysis.account.model_dump(),
        "metrics": metrics,
        "video_candidates": analysis.video_candidates,
        "videos": videos,
        "warnings": warnings,
    }


def nested_get(payload: dict[str, Any], path: list[str]) -> Any:
    value: Any = payload
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def tokenize_metric_terms(text: str) -> list[str]:
    stopwords = {"the", "and", "for", "with", "from", "this", "that", "you", "your", "how", "why", "what"}
    return [
        word
        for word in re.findall(r"[A-Za-z][A-Za-z0-9']{2,}", text.lower())
        if word not in stopwords
    ]


def title_has_caps_emphasis(title: str) -> bool:
    words = re.findall(r"[A-Z]{2,}", title)
    return any(len(word) >= 3 for word in words)


def youtube_account_handle(url: str) -> str | None:
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if parts and parts[0].startswith("@"):
        return parts[0]
    return None


def normalize_youtube_account_url(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in {"youtube.com", "m.youtube.com"}:
        return ""
    path = parsed.path.rstrip("/")
    account_prefixes = ("/@", "/c/", "/channel/", "/user/")
    if not any(path.startswith(prefix) and len(path) > len(prefix) for prefix in account_prefixes):
        return ""
    parts = [part for part in path.split("/") if part]
    if not parts:
        return ""
    if parts[0].startswith("@"):
        root_path = f"/{parts[0]}"
    elif len(parts) >= 2 and parts[0] in {"c", "channel", "user"}:
        root_path = f"/{parts[0]}/{parts[1]}"
    else:
        return ""
    return parsed._replace(path=root_path, params="", query="", fragment="").geturl()


def youtube_account_videos_url(url: str) -> str:
    return f"{url.rstrip('/')}/videos"


def normalize_search_result(entry: dict[str, Any]) -> SearchResultCandidate | None:
    url = entry.get("webpage_url") or entry.get("url")
    video_id = entry.get("id")
    if isinstance(url, str) and not url.startswith("http") and video_id:
        url = f"https://www.youtube.com/watch?v={video_id}"
    if not isinstance(url, str) or not url:
        return None

    thumbnail = entry.get("thumbnail")
    if not thumbnail and isinstance(entry.get("thumbnails"), list):
        thumbnails = [item for item in entry["thumbnails"] if isinstance(item, dict) and item.get("url")]
        if thumbnails:
            thumbnail = thumbnails[-1]["url"]

    duration = entry.get("duration_string") or format_search_duration(entry.get("duration")) or ""
    view_count = entry.get("view_count")
    return SearchResultCandidate(
        title=str(entry.get("title") or "Untitled video"),
        url=url,
        channel=str(entry.get("channel") or entry.get("uploader") or ""),
        thumbnail=str(thumbnail or ""),
        duration=str(duration),
        duration_string=str(entry.get("duration_string") or duration) if duration else None,
        platform="youtube",
        upload_date=str(entry["upload_date"]) if entry.get("upload_date") else None,
        timestamp=entry.get("timestamp") if isinstance(entry.get("timestamp"), int) else None,
        view_count=view_count if isinstance(view_count, int) else None,
    )


def format_search_duration(duration: Any) -> str | None:
    if isinstance(duration, (int, float)):
        return format_duration(int(duration))
    return None


def search_result_sort_key(result: SearchResultCandidate) -> int:
    if result.timestamp:
        return result.timestamp
    if result.upload_date:
        try:
            return int(result.upload_date)
        except ValueError:
            return 0
    return 0


def analysis_artifact(job_id: str, analysis: dict[str, Any]) -> dict[str, Any]:
    usable = analysis.get("usable_intelligence") if isinstance(analysis.get("usable_intelligence"), dict) else {}
    return {
        "title": "LLM analysis",
        "kind": "JSON",
        "path": f"data/jobs/{job_id}/analysis.json",
        "detail": (
            f"{len(usable.get('extractedKnowledge') or [])} extracted knowledge, "
            f"{len(usable.get('actionableSteps') or [])} steps, "
            f"{len(usable.get('keyMoments') or analysis.get('key_moments') or [])} key moments."
        ),
    }


def sync_analysis_artifact(job_id: str) -> None:
    job = load_job(job_id)
    path = job_dir(job_id) / "analysis.json"
    if not path.exists():
        return
    artifact = analysis_artifact(job_id, read_json(path))
    artifacts = [item for item in job.artifacts if not str(item.get("path", "")).endswith("analysis.json")]
    artifacts.append(artifact)
    update_job(job_id, artifacts=artifacts)


def build_markdown_export(
    metadata: dict[str, Any],
    transcript: dict[str, Any] | None,
    preanalysis: dict[str, Any] | None,
    analysis: dict[str, Any] | None,
) -> str:
    title = metadata.get("title") or "Video report"
    lines = [
        f"# {title}",
        "",
        f"**Channel:** {metadata.get('channel') or metadata.get('uploader') or 'Unknown'}",
        f"**URL:** {metadata.get('webpage_url') or ''}",
        f"**Duration:** {format_duration(metadata.get('duration')) or metadata.get('duration') or ''}",
        "",
    ]
    if analysis:
        lines.extend(["## Summary", "", str(analysis.get("summary") or ""), ""])
        append_markdown_items(lines, "Key Takeaways", analysis.get("takeaways") or [], "title", "detail")
        append_markdown_moments(lines, analysis.get("key_moments") or [])
        append_markdown_claims(lines, analysis.get("claims") or [])
        append_markdown_entities(lines, analysis.get("entities") or [])
        append_markdown_resources(lines, analysis.get("resources") or [])
    if preanalysis:
        terms = ", ".join(item.get("term", "") for item in (preanalysis.get("top_terms") or [])[:15])
        lines.extend(["## Deterministic Signals", "", f"**Top terms:** {terms}", ""])
    if transcript:
        section_label = transcript_section_label(transcript)
        lines.extend([f"## {section_label} Transcript", ""])
        for chunk in transcript_chunks_for_export(transcript, preanalysis):
            lines.extend([
                f"### {chunk.get('title') or ''} ({chunk.get('start', '')} - {chunk.get('end', '')})",
                "",
                str(chunk.get("text", "")),
                "",
            ])
    return "\n".join(lines)


def append_markdown_items(lines: list[str], title: str, items: list[dict[str, Any]], title_key: str, detail_key: str) -> None:
    if not items:
        return
    lines.extend([f"## {title}", ""])
    for item in items:
        lines.append(f"- **{item.get(title_key, 'Item')}**: {item.get(detail_key, '')}")
    lines.append("")


def append_markdown_moments(lines: list[str], moments: list[dict[str, Any]]) -> None:
    if not moments:
        return
    lines.extend(["## Key Moments", ""])
    for item in moments:
        time_range = " - ".join(part for part in [item.get("start"), item.get("end")] if part)
        lines.append(f"- `{time_range}` **{item.get('title', 'Moment')}**: {item.get('detail', '')}")
    lines.append("")


def append_markdown_claims(lines: list[str], claims: list[dict[str, Any]]) -> None:
    if not claims:
        return
    lines.extend(["## Claims", ""])
    for item in claims:
        lines.append(f"- `{item.get('start', '')}` {item.get('claim', '')} ({item.get('confidence', 'unknown')})")
    lines.append("")


def append_markdown_entities(lines: list[str], entities: list[dict[str, Any]]) -> None:
    if not entities:
        return
    lines.extend(["## Entities", ""])
    for item in entities:
        lines.append(f"- **{item.get('name', 'Entity')}** ({item.get('type', 'other')}): {item.get('context', '')}")
    lines.append("")


def append_markdown_resources(lines: list[str], resources: list[dict[str, Any]]) -> None:
    if not resources:
        return
    lines.extend(["## Resources", ""])
    for item in resources:
        url = item.get("url", "")
        label = item.get("label") or url or "Resource"
        context = item.get("context", "")
        lines.append(f"- [{label}]({url}) — {context}" if url else f"- **{label}** — {context}")
    lines.append("")


def build_chaptered_transcript_markdown(transcript: dict[str, Any], preanalysis: dict[str, Any] | None) -> str:
    section_label = transcript_section_label(transcript)
    lines = [f"# {section_label} Transcript", ""]
    for index, chunk in enumerate(transcript_chunks_for_export(transcript, preanalysis), start=1):
        lines.extend([
            f"## {section_label[:-1]} {index}: {chunk.get('title') or ''} ({chunk.get('start', '')} - {chunk.get('end', '')})",
            "",
            str(chunk.get("text", "")),
            "",
        ])
    return "\n".join(lines)


def rows_to_csv(rows: list[dict[str, Any]], fieldnames: list[str]) -> str:
    buffer = StringIO()
    writer = DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        normalized = {field: row.get(field, "") for field in fieldnames}
        writer.writerow(normalized)
    return buffer.getvalue()


def text_download(content: str, filename: str, media_type: str) -> Response:
    return Response(
        content=content,
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def export_filename(job_id: str, label: str, extension: str) -> str:
    return f"video-{job_id[:8]}-{label}.{extension}"
