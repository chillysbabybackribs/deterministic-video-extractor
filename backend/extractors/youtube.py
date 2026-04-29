from __future__ import annotations

import re
import time
import urllib.request
import json
import hashlib
import html
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

from yt_dlp import YoutubeDL

from .base import Extractor


def backend_app():
    from backend import app

    return app


def job_dir(job_id: str):
    return backend_app().job_dir(job_id)


def write_json(path, payload: Any) -> None:
    backend_app().write_json(path, payload)


def read_json(path) -> Any:
    return backend_app().read_json(path)


def load_job(job_id: str):
    return backend_app().load_job(job_id)


def update_job(job_id: str, **changes: Any):
    return backend_app().update_job(job_id, **changes)


def now_iso() -> str:
    return backend_app().now_iso()


def warning_payload(code: str, message: str, severity: str = "warning") -> dict[str, str]:
    return backend_app().warning_payload(code, message, severity)


class YouTubeExtractor(Extractor):
    def can_handle(self, url: str) -> bool:
        return is_supported_youtube_video_url(url)

    def extract(self, job_id: str, url: str) -> None:
        from backend import app as backend_app

        job = backend_app.update_job(job_id, status="fetching", progress=18)
        info = backend_app.fetch_info(url)
        backend_app.write_json(backend_app.job_dir(job_id) / "raw_metadata.json", info)
        platform = backend_app.detect_platform(url)
        duration = backend_app.format_duration(info.get("duration"))
        title = info.get("title") or "Untitled video"
        creator = info.get("uploader") or info.get("channel") or info.get("creator") or "Unknown creator"

        metadata = backend_app.compact_metadata(info, platform)
        backend_app.write_json(backend_app.job_dir(job_id) / "metadata.json", metadata)
        raw_metadata_artifact = {
            "title": "Raw yt-dlp metadata",
            "kind": "JSON",
            "path": f"data/jobs/{job_id}/raw_metadata.json",
            "detail": "Full yt-dlp info dictionary preserved for debugging.",
        }
        backend_app.update_job(
            job_id,
            status="extracting",
            progress=52,
            title=title,
            creator=creator,
            platform=platform,
            duration=duration,
            artifacts=[
                {
                    "title": "Source metadata",
                    "kind": "JSON",
                    "path": f"data/jobs/{job_id}/metadata.json",
                    "detail": "yt-dlp metadata snapshot for the source URL.",
                },
                raw_metadata_artifact,
            ],
        )

        transcript_artifact, warnings = backend_app.extract_caption_artifact(job_id, info)
        artifacts = [
            {
                "title": "Source metadata",
                "kind": "JSON",
                "path": f"data/jobs/{job_id}/metadata.json",
                "detail": "yt-dlp metadata snapshot for the source URL.",
            },
            raw_metadata_artifact,
        ]
        video_artifact, video_warnings = backend_app.download_video_artifact(job_id, info)
        warnings.extend(video_warnings)
        if video_artifact:
            artifacts.append(video_artifact)
        if transcript_artifact:
            artifacts.append(transcript_artifact)
            preanalysis = backend_app.build_preanalysis(metadata, backend_app.read_json(backend_app.job_dir(job_id) / "transcript.json"))
            backend_app.write_json(backend_app.job_dir(job_id) / "preanalysis.json", preanalysis)
            artifacts.append(backend_app.preanalysis_artifact(job_id, preanalysis))

        final_status = "indexed" if transcript_artifact else "partial"
        final_progress = 100 if transcript_artifact else 85
        final_error = None if transcript_artifact else "Metadata extracted; transcript unavailable."
        session_evidence = None
        evidence_sources = [backend_app.yt_dlp_evidence_source(warnings)]
        source_id = str(metadata.get("id") or source_id_from_url(str(metadata.get("webpage_url") or job.url)) or "")
        if source_id:
            session_evidence, session_source = backend_app.attach_session_evidence_to_job(job_id, source_id)
            if session_evidence or job.extraction_mode == "hybrid":
                evidence_sources.append(session_source)
            if session_evidence:
                artifacts.append(backend_app.session_evidence_artifact(job_id))

        result = build_extraction_object(
            job=backend_app.load_job(job_id),
            metadata=metadata,
            raw_metadata=info,
            transcript=backend_app.read_optional_json(job_id, "transcript.json"),
            preanalysis=backend_app.read_optional_json(job_id, "preanalysis.json"),
            artifacts=artifacts,
            warnings=warnings,
            status="complete" if transcript_artifact else "partial",
            session_evidence=session_evidence,
            evidence_sources=evidence_sources,
        )
        if session_evidence:
            regenerated_artifact = regenerate_preanalysis_from_session_merge(job_id, metadata, result)
            if regenerated_artifact:
                artifacts = [item for item in artifacts if not str(item.get("path", "")).endswith("preanalysis.json")]
                artifacts.append(regenerated_artifact)
                result["artifacts"] = normalized_artifact_references([backend_app.result_artifact(job.id), *artifacts])
                result["usable_intelligence"] = backend_app.build_usable_video_intelligence(
                    analysis=backend_app.read_optional_json(job_id, "analysis.json"),
                    preanalysis=backend_app.read_optional_json(job_id, "preanalysis.json"),
                    metadata=metadata,
                    transcript=backend_app.read_optional_json(job_id, "transcript.json"),
                )
        backend_app.write_json(backend_app.job_dir(job_id) / "result.json", result)
        artifacts = [backend_app.result_artifact(job_id), *artifacts]
        backend_app.update_job(
            job_id,
            status=final_status,
            progress=final_progress,
            artifacts=artifacts,
            error=final_error,
            warnings=warnings,
            evidence_sources=evidence_sources,
        )


def is_supported_youtube_video_url(url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]

    if parsed.scheme != "https":
        return False

    if host == "youtu.be":
        video_id = parsed.path.strip("/")
        return bool(video_id and "/" not in video_id and not parse_qs(parsed.query).get("list"))

    if host not in {"youtube.com", "m.youtube.com"}:
        return False

    if parsed.path != "/watch":
        return False

    query = parse_qs(parsed.query)
    return bool(query.get("v", [""])[0] and not query.get("list"))

def fetch_info(url: str) -> dict[str, Any]:
    options = {
        "quiet": True,
        "skip_download": True,
        "no_warnings": True,
        "extract_flat": False,
        "writesubtitles": True,
        "writeautomaticsub": True,
    }
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with YoutubeDL(options) as ydl:
                return ydl.extract_info(url, download=False)
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"yt-dlp metadata extraction failed: {last_error}") from last_error


def compact_metadata(info: dict[str, Any], platform: str) -> dict[str, Any]:
    keys = [
        "id",
        "title",
        "fulltitle",
        "description",
        "uploader",
        "channel",
        "creator",
        "duration",
        "view_count",
        "like_count",
        "comment_count",
        "upload_date",
        "webpage_url",
        "thumbnail",
        "channel_id",
        "channel_url",
        "uploader_id",
        "uploader_url",
        "duration_string",
        "timestamp",
        "release_timestamp",
        "language",
        "age_limit",
        "availability",
        "live_status",
        "is_live",
        "chapters",
        "thumbnails",
        "tags",
        "categories",
    ]
    payload = {key: info.get(key) for key in keys if info.get(key) is not None}
    payload["platform"] = platform
    payload["caption_languages"] = sorted((info.get("subtitles") or {}).keys())
    payload["automatic_caption_languages"] = sorted((info.get("automatic_captions") or {}).keys())
    return payload


def extract_caption_artifact(job_id: str, info: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    warnings: list[dict[str, str]] = []
    subtitles = info.get("subtitles") or {}
    automatic_captions = info.get("automatic_captions") or {}
    caption = choose_caption(subtitles, "native")
    if not caption:
        caption = choose_caption(automatic_captions, "automatic")
    if caption and caption["source"] == "automatic":
        warnings.append(warning_payload(
            "AUTOMATIC_CAPTIONS_USED",
            "Native VTT captions were unavailable; automatic VTT captions were used.",
        ))
    if not caption:
        if subtitles or automatic_captions:
            warnings.append(warning_payload(
                "NO_SUPPORTED_CAPTIONS",
                "Caption tracks were present, but none used a supported transcript format.",
            ))
        else:
            warnings.append(warning_payload(
                "NO_CAPTIONS",
                "No caption tracks were available for this video.",
            ))
        return None, warnings

    try:
        raw_text = backend_app().download_caption(caption["url"])
    except Exception as exc:
        warnings.append(warning_payload(
            "CAPTION_DOWNLOAD_FAILED",
            f"Caption download failed after retries: {exc}",
        ))
        return None, warnings

    vtt_path = job_dir(job_id) / "transcript.vtt"
    vtt_path.write_text(raw_text, encoding="utf-8")

    raw_transcript = parse_caption_text(raw_text, caption["ext"])
    validation_warning = validate_transcript(raw_transcript)
    if validation_warning:
        warnings.append(validation_warning)
        vtt_path.unlink(missing_ok=True)
        return None, warnings
    normalized = normalize_transcript(raw_transcript, caption=caption)
    transcript = normalized["segments"]
    quality = normalized["extraction_quality"]
    existing_warning_codes = {warning.get("code") for warning in warnings}
    for issue in quality.get("detected_issues", []):
        if issue.get("severity") == "warning" and issue.get("code") not in existing_warning_codes:
            warnings.append(warning_payload(issue["code"], issue["message"], "warning"))

    write_json(
        job_dir(job_id) / "transcript.json",
        {
            "language": caption["language"],
            "source": caption["source"],
            "format": caption["ext"],
            "raw": raw_transcript,
            "cleaned": transcript,
            "confidence": quality["confidence"],
            "issues": quality["detected_issues"],
            "raw_segments": raw_transcript,
            "segments": transcript,
            "extraction_quality": quality,
            "sections": build_transcript_sections(transcript, info),
        },
    )
    return {
        "title": "Timestamped transcript",
        "kind": "Transcript",
        "path": f"data/jobs/{job_id}/transcript.json",
        "detail": f"{caption['source']} captions in {caption['language']} with {len(transcript)} clean segments.",
    }, warnings


SUPPORTED_CAPTION_EXTENSIONS = {"json3", "vtt", "srv3", "ttml", "srt"}
CAPTION_EXTENSION_PRIORITY = ("json3", "vtt", "srv3", "ttml", "srt")


def download_video_artifact(job_id: str, info: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    if not info.get("formats"):
        return None, []
    source_url = info.get("webpage_url") or info.get("original_url") or info.get("url")
    if not source_url:
        return None, [warning_payload("VIDEO_DOWNLOAD_URL_MISSING", "Video formats were present, but no source URL was available for download.")]

    output_template = str(job_dir(job_id) / "source_video.%(ext)s")
    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "outtmpl": output_template,
        "format": (
            "bv*[ext=mp4][height<=1080]+ba[ext=m4a]/"
            "b[ext=mp4][height<=1080]/"
            "bv*[height<=1080]+ba/"
            "b[height<=1080]/best"
        ),
        "merge_output_format": "mp4",
        "overwrites": True,
    }
    before = set(job_dir(job_id).glob("source_video.*"))
    try:
        with YoutubeDL(options) as ydl:
            ydl.download([str(source_url)])
    except Exception as exc:
        return None, [warning_payload(
            "VIDEO_DOWNLOAD_FAILED",
            f"Video download failed: {exc}",
        )]

    candidates = [path for path in job_dir(job_id).glob("source_video.*") if path not in before or path.exists()]
    video_path = max(candidates, key=lambda path: path.stat().st_size, default=None)
    if not video_path or not video_path.exists():
        return None, [warning_payload("VIDEO_DOWNLOAD_MISSING", "Video download completed but no video file was found.")]

    return {
        "title": "Downloaded source video",
        "kind": "Video",
        "path": f"data/jobs/{job_id}/{video_path.name}",
        "detail": f"Downloaded video file for local playback and downstream processing ({video_path.suffix.lstrip('.')}).",
    }, []


def download_caption(url: str) -> str:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(str(last_error)) from last_error


def choose_caption(caption_map: dict[str, list[dict[str, Any]]], source: Literal["native", "automatic"]) -> dict[str, str] | None:
    for language in preferred_languages(caption_map):
        tracks = caption_map.get(language) or []
        for extension in CAPTION_EXTENSION_PRIORITY:
            for track in tracks:
                if track.get("url") and track.get("ext") == extension:
                    return {
                        "url": track["url"],
                        "language": language,
                        "ext": extension,
                        "source": source,
                    }
        for track in tracks:
            if track.get("url") and track.get("ext") in SUPPORTED_CAPTION_EXTENSIONS:
                return {
                    "url": track["url"],
                    "language": language,
                    "ext": track["ext"],
                    "source": source,
                }
    return None


def preferred_languages(caption_map: dict[str, list[dict[str, Any]]]) -> list[str]:
    languages = list(caption_map.keys())
    preferred = [language for language in ("en", "en-US", "en-GB") if language in caption_map]
    return preferred + [language for language in languages if language not in preferred]


def parse_vtt(raw_text: str) -> list[dict[str, str]]:
    segments = []
    current_time: tuple[str, str] | None = None
    current_lines: list[str] = []

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if "-->" in line:
            if current_time and current_lines:
                segments.append(segment_payload(current_time, current_lines))
            parts = [part.strip().split(" ")[0] for part in line.split("-->", 1)]
            if len(parts) != 2:
                current_time = None
                current_lines = []
                continue
            start, end = parts
            current_time = (start, end)
            current_lines = []
            continue
        if not line or line == "WEBVTT" or line.startswith(("Kind:", "Language:", "NOTE")):
            continue
        if current_time and not line.isdigit():
            current_lines.append(clean_caption_text(line))

    if current_time and current_lines:
        segments.append(segment_payload(current_time, current_lines))

    return dedupe_segments(segments)


def parse_caption_text(raw_text: str, extension: str) -> list[dict[str, str]]:
    if extension == "json3":
        return parse_json3(raw_text)
    if extension == "srt":
        return parse_srt(raw_text)
    if extension in {"srv3", "ttml"}:
        return parse_xml_caption(raw_text, extension)
    return parse_vtt(raw_text)


def parse_json3(raw_text: str) -> list[dict[str, str]]:
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError:
        return []
    segments = []
    for event in payload.get("events") or []:
        if not isinstance(event, dict):
            continue
        text = "".join(str(segment.get("utf8") or "") for segment in event.get("segs") or [])
        text = clean_caption_text(text)
        if not text:
            continue
        start_seconds = float(event.get("tStartMs") or 0) / 1000
        duration_seconds = float(event.get("dDurationMs") or 0) / 1000
        end_seconds = start_seconds + duration_seconds if duration_seconds > 0 else start_seconds
        segments.append({
            "start": seconds_to_timestamp(start_seconds),
            "end": seconds_to_timestamp(end_seconds),
            "text": text,
        })
    return dedupe_segments(segments)


def parse_srt(raw_text: str) -> list[dict[str, str]]:
    segments = []
    for block in re.split(r"\n\s*\n", raw_text.strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        time_index = next((index for index, line in enumerate(lines) if "-->" in line), -1)
        if time_index < 0:
            continue
        start, end = [part.strip().replace(",", ".") for part in lines[time_index].split("-->", 1)]
        text = clean_caption_text(" ".join(lines[time_index + 1:]))
        if text:
            segments.append({"start": start, "end": end, "text": text})
    return dedupe_segments(segments)


def parse_xml_caption(raw_text: str, extension: str) -> list[dict[str, str]]:
    try:
        root = ET.fromstring(raw_text)
    except ET.ParseError:
        return []
    segments = []
    if extension == "srv3":
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1] != "text":
                continue
            text = clean_caption_text(html.unescape("".join(node.itertext())))
            if not text:
                continue
            start_seconds = float(node.attrib.get("start") or 0)
            duration_seconds = float(node.attrib.get("dur") or 0)
            segments.append({
                "start": seconds_to_timestamp(start_seconds),
                "end": seconds_to_timestamp(start_seconds + duration_seconds),
                "text": text,
            })
        return dedupe_segments(segments)

    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "p":
            continue
        text = clean_caption_text(html.unescape("".join(node.itertext())))
        if not text:
            continue
        start = node.attrib.get("begin") or node.attrib.get("start")
        end = node.attrib.get("end")
        if not start:
            continue
        start_seconds = parse_ttml_time(start)
        end_seconds = parse_ttml_time(end) if end else None
        if start_seconds is None:
            continue
        segments.append({
            "start": seconds_to_timestamp(start_seconds),
            "end": seconds_to_timestamp(end_seconds if end_seconds is not None else start_seconds),
            "text": text,
        })
    return dedupe_segments(segments)


def parse_ttml_time(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("ms"):
        try:
            return float(text[:-2]) / 1000
        except ValueError:
            return None
    if text.endswith("s"):
        try:
            return float(text[:-1])
        except ValueError:
            return None
    return parse_caption_timestamp(text)


def segment_payload(time_range: tuple[str, str], lines: list[str]) -> dict[str, str]:
    return {"start": time_range[0], "end": time_range[1], "text": " ".join(lines).strip()}


def clean_caption_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&nbsp;", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def dedupe_segments(segments: list[dict[str, str]]) -> list[dict[str, str]]:
    deduped = []
    previous = ""
    for segment in segments:
        if segment["text"] and segment["text"] != previous:
            deduped.append(segment)
            previous = segment["text"]
    return deduped


def normalize_transcript(
    segments: list[dict[str, str]],
    *,
    caption: dict[str, str] | None = None,
) -> dict[str, Any]:
    cleaned: list[dict[str, str]] = []
    previous_text = ""
    dropped_duplicates = 0
    dropped_filler = 0
    automatic = (caption or {}).get("source") == "automatic"

    for segment in segments:
        text = normalize_segment_text(str(segment.get("text", "")))
        if not text:
            continue
        if is_filler_only_segment(text):
            dropped_filler += 1
            continue
        if previous_text and near_duplicate_caption(previous_text, text):
            dropped_duplicates += 1
            continue
        cleaned.append({**segment, "text": text})
        previous_text = text

    issues: list[dict[str, str]] = []
    if dropped_duplicates:
        issues.append({
            "code": "DUPLICATED_CAPTION_FRAGMENTS",
            "message": f"Removed {dropped_duplicates} near-duplicate adjacent caption fragments.",
            "severity": "info",
        })
    if dropped_filler:
        issues.append({
            "code": "FILLER_ONLY_SEGMENTS_REMOVED",
            "message": f"Removed {dropped_filler} low-value filler-only caption segments.",
            "severity": "info",
        })
    if automatic:
        issues.append({
            "code": "AUTOMATIC_CAPTIONS_USED",
            "message": "Transcript is based on automatic captions and may contain recognition errors.",
            "severity": "warning",
        })

    confidence = "high"
    if automatic:
        confidence = "medium"
    if len(cleaned) < max(3, len(segments) * 0.25):
        confidence = "low"
        issues.append({
            "code": "LOW_CLEAN_TRANSCRIPT_COVERAGE",
            "message": "Clean transcript is much shorter than the raw captions.",
            "severity": "warning",
        })

    return {
        "segments": cleaned,
        "extraction_quality": {
            "transcript_source": (caption or {}).get("source") or "unknown",
            "caption_kind": "automatic" if automatic else "native",
            "native_captions": not automatic,
            "automatic_captions": automatic,
            "confidence": confidence,
            "raw_segment_count": len(segments),
            "clean_segment_count": len(cleaned),
            "deduplicated_segment_count": dropped_duplicates,
            "removed_filler_segment_count": dropped_filler,
            "detected_issues": issues,
        },
    }


def normalize_segment_text(text: str) -> str:
    text = clean_caption_text(text)
    text = re.sub(r"^\s*(speaker|host|interviewer|interviewee)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\b([A-Za-z][A-Za-z'-]*)(?:\s+\1\b)+", r"\1", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def near_duplicate_caption(previous: str, current: str) -> bool:
    previous_tokens = normalized_caption_tokens(previous)
    current_tokens = normalized_caption_tokens(current)
    if not previous_tokens or not current_tokens:
        return False
    if previous_tokens == current_tokens:
        return True
    previous_text = " ".join(previous_tokens)
    current_text = " ".join(current_tokens)
    if previous_text in current_text or current_text in previous_text:
        shorter = min(len(previous_tokens), len(current_tokens))
        longer = max(len(previous_tokens), len(current_tokens))
        return shorter >= 3 and shorter / longer >= 0.6
    overlap = len(set(previous_tokens) & set(current_tokens))
    return overlap / max(len(set(previous_tokens) | set(current_tokens)), 1) >= 0.86


def normalized_caption_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def is_filler_only_segment(text: str) -> bool:
    tokens = normalized_caption_tokens(text)
    if not tokens:
        return True
    filler = {
        "um", "uh", "erm", "ah", "oh", "hmm", "mm", "yeah", "yep", "nope", "okay", "ok",
        "right", "like", "you", "know", "so", "well", "basically", "actually",
    }
    return len(tokens) <= 5 and all(token in filler for token in tokens)


def validate_transcript(segments: list[dict[str, str]]) -> dict[str, str] | None:
    if not segments:
        return warning_payload("EMPTY_TRANSCRIPT", "Caption parsing produced no transcript segments.")

    meaningful_text = " ".join(segment.get("text", "").strip() for segment in segments).strip()
    if len(meaningful_text) < 10:
        return warning_payload("EMPTY_TRANSCRIPT", "Caption parsing produced no meaningful transcript text.")

    previous_start = -1.0
    for segment in segments:
        start = parse_caption_timestamp(segment.get("start", ""))
        end = parse_caption_timestamp(segment.get("end", ""))
        if start is None or end is None or end < start:
            return warning_payload("INVALID_TRANSCRIPT", "Caption parsing produced malformed timestamps.")
        if start < previous_start:
            return warning_payload("INVALID_TRANSCRIPT", "Caption parsing produced non-monotonic timestamps.")
        previous_start = start
    return None


def parse_caption_timestamp(timestamp: str) -> float | None:
    if not timestamp:
        return None
    parts = timestamp.split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        if len(parts) == 1:
            return float(parts[0])
    except ValueError:
        return None
    return None


def preanalysis_artifact(job_id: str, preanalysis: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": "Deterministic preanalysis",
        "kind": "JSON",
        "path": f"data/jobs/{job_id}/preanalysis.json",
        "detail": (
            f"{preanalysis['stats']['word_count']} words, "
            f"{len(preanalysis['links'])} links, "
            f"{len(preanalysis['candidate_claims'])} candidate claims."
        ),
    }


def result_artifact(job_id: str) -> dict[str, Any]:
    return {
        "title": "Structured extraction object",
        "kind": "JSON",
        "path": f"data/jobs/{job_id}/result.json",
        "detail": "Normalized ExtractionObject used as the primary result payload.",
    }


def build_extraction_object(
    *,
    job: JobRecord,
    metadata: dict[str, Any],
    raw_metadata: dict[str, Any] | None,
    transcript: dict[str, Any] | None,
    preanalysis: dict[str, Any] | None,
    artifacts: list[dict[str, Any]],
    warnings: list[dict[str, str]],
    status: Literal["complete", "partial", "failed"],
    session_evidence: dict[str, Any] | None = None,
    evidence_sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    created_at = job.created_at
    updated_at = now_iso()
    canonical_url = str(metadata.get("webpage_url") or job.url)
    source_id = str(metadata.get("id") or source_id_from_url(canonical_url) or "")
    transcript_segments = transcript.get("segments") if transcript else []
    raw_transcript_segments = transcript.get("raw_segments") if transcript else []
    sections = transcript.get("sections") if transcript else []
    caption_source = str(transcript.get("source") or "unknown") if transcript else "unknown"

    result = {
        "id": f"extraction:{job.id}",
        "job_id": job.id,
        "extraction_mode": "hybrid" if session_evidence else job.extraction_mode,
        "evidence_sources": evidence_sources or [],
        "field_provenance": initial_field_provenance(transcript_available=bool(transcript_segments)),
        "merge_discrepancies": [],
        "search_session_id": job.search_session_id,
        "discovery_query": job.discovery_query,
        "discovery_source": job.discovery_source,
        "account_source": legacy_account_source_payload(job.account_source),
        "selected_candidate": job.selected_candidate.model_dump() if job.selected_candidate else None,
        "input_url": job.url,
        "canonical_url": canonical_url,
        "platform": "youtube",
        "source_type": "video",
        "source_id": source_id,
        "title": metadata.get("title") or job.title,
        "description": metadata.get("description"),
        "author": {
            "name": metadata.get("uploader") or metadata.get("channel") or metadata.get("creator") or job.creator,
            "channel": metadata.get("channel"),
            "channel_id": metadata.get("channel_id"),
            "channel_url": metadata.get("channel_url"),
            "uploader_id": metadata.get("uploader_id"),
            "uploader_url": metadata.get("uploader_url"),
        },
        "timestamps": {
            "uploaded_at": normalize_upload_date(metadata.get("upload_date")),
            "published_at": timestamp_iso(metadata.get("timestamp") or metadata.get("release_timestamp")),
            "extracted_at": updated_at,
        },
        "duration": {
            "seconds": metadata.get("duration"),
            "display": metadata.get("duration_string") or format_duration(metadata.get("duration")),
        },
        "thumbnails": normalize_thumbnails(metadata, raw_metadata),
        "engagement": {
            "views": metadata.get("view_count"),
            "likes": metadata.get("like_count"),
            "comments": metadata.get("comment_count"),
        },
        "transcript": {
            "available": bool(transcript_segments),
            "language": transcript.get("language") if transcript else None,
            "source": caption_source if caption_source in {"native", "automatic"} else "unknown",
            "format": transcript.get("format") if transcript else "vtt",
            "raw": raw_transcript_segments or transcript_segments or [],
            "cleaned": transcript_segments or [],
            "confidence": (transcript.get("confidence") if transcript else None)
            or ((transcript.get("extraction_quality") if transcript else {}) or {}).get("confidence"),
            "issues": (transcript.get("issues") if transcript else None)
            or (((transcript.get("extraction_quality") if transcript else {}) or {}).get("detected_issues") or []),
            "segment_count": len(transcript_segments or []),
            "raw_segment_count": len(raw_transcript_segments or transcript_segments or []),
            "raw_segments": raw_transcript_segments or transcript_segments or [],
            "segments": transcript_segments or [],
            "clean_segments": transcript_segments or [],
            "extraction_quality": transcript.get("extraction_quality") if transcript else {},
        },
        "sections": sections or [],
        "signals": {
            "stats": (preanalysis or {}).get("stats") or {},
            "top_terms": (preanalysis or {}).get("top_terms") or [],
            "important_terms": (preanalysis or {}).get("important_terms") or (preanalysis or {}).get("top_terms") or [],
            "frequent_filler": (preanalysis or {}).get("frequent_filler") or [],
            "candidate_claims": (preanalysis or {}).get("candidate_claims") or [],
            "evidence": (preanalysis or {}).get("evidence") or {},
            "signalScoring": (preanalysis or {}).get("signalScoring") or {},
            "timeROIHeuristics": (preanalysis or {}).get("timeROIHeuristics") or {},
            "links": (preanalysis or {}).get("links") or [],
            "classification": {
                "tags": metadata.get("tags") or [],
                "categories": metadata.get("categories") or [],
                "caption_languages": metadata.get("caption_languages") or [],
                "automatic_caption_languages": metadata.get("automatic_caption_languages") or [],
            },
        },
        "artifacts": normalized_artifact_references([result_artifact(job.id), *artifacts]),
        "warnings": warnings or [],
        "status": status,
        "created_at": created_at,
        "updated_at": updated_at,
    }
    result["usable_intelligence"] = backend_app().build_usable_video_intelligence(
        analysis=backend_app().read_optional_json(job.id, "analysis.json"),
        preanalysis=preanalysis,
        metadata=metadata,
        transcript=transcript,
    )
    if session_evidence:
        merge_session_evidence(result, session_evidence)
    return result


def initial_field_provenance(*, transcript_available: bool) -> dict[str, str]:
    provenance = {
        "title": "yt_dlp",
        "description": "yt_dlp",
        "author.name": "yt_dlp",
        "author.channel": "yt_dlp",
        "author.channel_url": "yt_dlp",
        "duration.display": "yt_dlp",
        "engagement.views": "yt_dlp",
    }
    if transcript_available:
        provenance["transcript.segments"] = "yt_dlp"
    return provenance


def evidence_value(evidence: dict[str, Any], key: str) -> Any | None:
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else {}
    item = watch.get(key) if isinstance(watch, dict) else None
    if isinstance(item, dict):
        value = item.get("value")
        return value if value not in {"", None} else None
    return None


def evidence_confidence(evidence: dict[str, Any], key: str) -> str | None:
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else {}
    item = watch.get(key) if isinstance(watch, dict) else None
    return str(item.get("confidence")) if isinstance(item, dict) and item.get("confidence") else None


def merge_session_evidence(result: dict[str, Any], evidence: dict[str, Any]) -> None:
    freshness = evidence.get("freshness") if isinstance(evidence.get("freshness"), dict) else {}
    is_stale = bool(freshness.get("is_stale"))
    if evidence.get("warnings"):
        result["warnings"] = [*result.get("warnings", []), *evidence.get("warnings", [])]
    result.setdefault("field_provenance", {})
    result.setdefault("merge_discrepancies", [])

    merge_text_field(result, evidence, "title", ["title"], "title", allow_stale=False)
    merge_text_field(result, evidence, "description_text", ["description"], "description", allow_stale=False)
    merge_text_field(result, evidence, "channel_name", ["author", "name"], "author.name", allow_stale=False)
    merge_text_field(result, evidence, "channel_name", ["author", "channel"], "author.channel", allow_stale=False)
    merge_text_field(result, evidence, "channel_url", ["author", "channel_url"], "author.channel_url", allow_stale=False)
    merge_text_field(result, evidence, "duration_text", ["duration", "display"], "duration.display", allow_stale=False)
    merge_description_links(result, evidence, allow_stale=False)

    if is_stale:
        return

    merge_transcript_segments(result, evidence)
    merge_chapters(result, evidence)


def regenerate_preanalysis_from_session_merge(
    job_id: str,
    metadata: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any] | None:
    provenance = result.get("field_provenance") if isinstance(result.get("field_provenance"), dict) else {}
    if not (
        provenance.get("description") == "browser_extension"
        or provenance.get("transcript.segments") == "browser_extension"
    ):
        return None
    transcript = result.get("transcript") if isinstance(result.get("transcript"), dict) else {}
    preanalysis_metadata = dict(metadata)
    preanalysis_metadata["title"] = result.get("title")
    preanalysis_metadata["description"] = result.get("description")
    preanalysis_metadata["duration"] = nested_result_get(result, ["duration", "seconds"])
    preanalysis_metadata["webpage_url"] = result.get("canonical_url")
    author = result.get("author") if isinstance(result.get("author"), dict) else {}
    preanalysis_metadata["channel"] = author.get("channel")
    preanalysis_metadata["uploader"] = author.get("name")
    transcript_payload = {
        "language": transcript.get("language"),
        "source": transcript.get("source"),
        "format": transcript.get("format"),
        "segments": transcript.get("segments") if isinstance(transcript.get("segments"), list) else [],
        "raw_segments": transcript.get("raw_segments") if isinstance(transcript.get("raw_segments"), list) else [],
        "extraction_quality": transcript.get("extraction_quality") if isinstance(transcript.get("extraction_quality"), dict) else {},
        "sections": result.get("sections") if isinstance(result.get("sections"), list) else [],
    }
    existing_links = result.get("signals", {}).get("links") if isinstance(result.get("signals"), dict) else []
    preanalysis = backend_app().build_preanalysis(preanalysis_metadata, transcript_payload)
    preanalysis["links"] = merge_link_lists(
        preanalysis.get("links") or [],
        existing_links if isinstance(existing_links, list) else [],
    )
    if isinstance(preanalysis.get("llm_packet"), dict):
        preanalysis["llm_packet"]["resources"] = preanalysis["links"][:20]
    backend_app().write_json(backend_app().job_dir(job_id) / "preanalysis.json", preanalysis)
    signals = result.setdefault("signals", {})
    signals["stats"] = preanalysis.get("stats") or {}
    signals["top_terms"] = preanalysis.get("top_terms") or []
    signals["important_terms"] = preanalysis.get("important_terms") or []
    signals["frequent_filler"] = preanalysis.get("frequent_filler") or []
    signals["candidate_claims"] = preanalysis.get("candidate_claims") or []
    signals["links"] = preanalysis.get("links") or []
    return backend_app().preanalysis_artifact(job_id, preanalysis)


def merge_link_lists(primary: list[Any], secondary: list[Any]) -> list[str]:
    merged = []
    seen = set()
    for link in [*primary, *secondary]:
        if not isinstance(link, str) or not link.strip():
            continue
        normalized = link.strip()
        if normalized in seen:
            continue
        seen.add(normalized)
        merged.append(normalized)
    return merged[:50]


def merge_text_field(
    result: dict[str, Any],
    evidence: dict[str, Any],
    evidence_key: str,
    result_path: list[str],
    field_name: str,
    *,
    allow_stale: bool,
) -> None:
    freshness = evidence.get("freshness") if isinstance(evidence.get("freshness"), dict) else {}
    if freshness.get("is_stale") and not allow_stale:
        return
    browser_value = evidence_value(evidence, evidence_key)
    if not isinstance(browser_value, str) or not browser_value.strip():
        return
    browser_value = browser_value.strip()
    current = nested_result_get(result, result_path)
    if is_missing_result_value(field_name, current):
        nested_result_set(result, result_path, browser_value)
        result["field_provenance"][field_name] = "browser_extension"
        return
    if str(current).strip() != browser_value:
        result["merge_discrepancies"].append({
            "field": field_name,
            "yt_dlp_value": current,
            "browser_value": browser_value,
            "chosen_value": current,
            "chosen_source": "yt_dlp",
            "browser_confidence": evidence_confidence(evidence, evidence_key),
            "reason": "yt-dlp value preserved because browser evidence does not overwrite populated canonical fields.",
        })


def merge_description_links(result: dict[str, Any], evidence: dict[str, Any], *, allow_stale: bool) -> None:
    freshness = evidence.get("freshness") if isinstance(evidence.get("freshness"), dict) else {}
    if freshness.get("is_stale") and not allow_stale:
        return
    browser_links = evidence_description_links(evidence)
    if not browser_links:
        return
    signals = result.setdefault("signals", {})
    current = signals.get("links")
    if not current:
        signals["links"] = browser_links
        result["field_provenance"]["signals.links"] = "browser_extension"
        return
    if sorted(str(link) for link in current) != sorted(browser_links):
        result["merge_discrepancies"].append({
            "field": "signals.links",
            "yt_dlp_value": current,
            "browser_value": browser_links,
            "chosen_value": current,
            "chosen_source": "yt_dlp",
            "browser_confidence": "high",
            "reason": "yt-dlp/preanalysis links preserved because browser evidence does not overwrite populated canonical fields.",
        })


def evidence_description_links(evidence: dict[str, Any]) -> list[str]:
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else {}
    links = watch.get("description_links") if isinstance(watch, dict) else []
    if not isinstance(links, list):
        return []
    normalized = []
    seen = set()
    for link in links:
        if not isinstance(link, dict):
            continue
        url = link.get("url")
        if not isinstance(url, str) or not url.strip() or url in seen:
            continue
        seen.add(url)
        normalized.append(url.strip())
    return normalized


def merge_transcript_segments(result: dict[str, Any], evidence: dict[str, Any]) -> None:
    transcript = result.setdefault("transcript", {})
    if transcript.get("available") or transcript.get("segments"):
        browser_segments = session_transcript_segments(evidence)
        if browser_segments:
            result["merge_discrepancies"].append({
                "field": "transcript.segments",
                "yt_dlp_value": {"segment_count": transcript.get("segment_count")},
                "browser_value": {"segment_count": len(browser_segments)},
                "chosen_value": {"segment_count": transcript.get("segment_count")},
                "chosen_source": "yt_dlp",
                "browser_confidence": session_transcript_confidence(evidence),
                "reason": "yt-dlp transcript preserved because browser evidence does not overwrite populated canonical fields.",
            })
        return
    browser_segments = session_transcript_segments(evidence)
    if not browser_segments:
        return
    transcript_evidence = session_transcript_evidence(evidence)
    normalized = normalize_transcript(browser_segments, caption={"source": "unknown"})
    clean_segments = normalized["segments"]
    transcript.update({
        "available": True,
        "language": transcript_evidence.get("language"),
        "source": "unknown",
        "format": "session_evidence",
        "raw": browser_segments,
        "cleaned": clean_segments,
        "confidence": normalized["extraction_quality"]["confidence"],
        "issues": normalized["extraction_quality"]["detected_issues"],
        "segment_count": len(clean_segments),
        "raw_segment_count": len(browser_segments),
        "raw_segments": browser_segments,
        "segments": clean_segments,
        "clean_segments": clean_segments,
        "extraction_quality": normalized["extraction_quality"],
    })
    result["field_provenance"]["transcript.segments"] = "browser_extension"


def session_transcript_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else {}
    transcript = watch.get("transcript") if isinstance(watch, dict) else {}
    return transcript if isinstance(transcript, dict) else {}


def session_transcript_confidence(evidence: dict[str, Any]) -> str | None:
    transcript = session_transcript_evidence(evidence)
    confidence = transcript.get("confidence")
    return str(confidence) if confidence else None


def session_transcript_segments(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    transcript = session_transcript_evidence(evidence)
    raw_segments = transcript.get("segments") if isinstance(transcript.get("segments"), list) else []
    normalized = []
    for index, segment in enumerate(raw_segments):
        if not isinstance(segment, dict):
            continue
        text = segment.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        start_seconds = segment.get("start_seconds")
        next_start_seconds = None
        if index + 1 < len(raw_segments) and isinstance(raw_segments[index + 1], dict):
            next_start_seconds = raw_segments[index + 1].get("start_seconds")
        start = session_segment_time(segment.get("start_text"), start_seconds)
        end = session_segment_time(None, next_start_seconds) if isinstance(next_start_seconds, (int, float)) else start
        normalized.append({
            "start": start,
            "end": end,
            "text": text.strip(),
        })
    return normalized


def session_segment_time(start_text: Any, seconds: Any) -> str:
    if isinstance(seconds, (int, float)):
        return seconds_to_timestamp(float(seconds))
    if isinstance(start_text, str) and start_text.strip():
        return start_text.strip()
    return "00:00:00.000"


def merge_chapters(result: dict[str, Any], evidence: dict[str, Any]) -> None:
    if result.get("sections"):
        browser_chapters = session_chapter_sections(evidence, result.get("transcript", {}).get("segments") or [])
        if browser_chapters:
            result["merge_discrepancies"].append({
                "field": "sections",
                "yt_dlp_value": {"section_count": len(result.get("sections") or [])},
                "browser_value": {"section_count": len(browser_chapters)},
                "chosen_value": {"section_count": len(result.get("sections") or [])},
                "chosen_source": "yt_dlp",
                "browser_confidence": "high",
                "reason": "yt-dlp chapters/sections preserved because browser evidence does not overwrite populated canonical fields.",
            })
        return
    browser_chapters = session_chapter_sections(evidence, result.get("transcript", {}).get("segments") or [])
    if not browser_chapters:
        return
    result["sections"] = browser_chapters
    result["field_provenance"]["sections"] = "browser_extension"


def session_chapter_sections(evidence: dict[str, Any], transcript_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    watch = evidence.get("watch") if isinstance(evidence.get("watch"), dict) else {}
    chapters = watch.get("chapters") if isinstance(watch, dict) else []
    if not isinstance(chapters, list):
        return []
    parsed = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            continue
        title = chapter.get("title")
        start_seconds = chapter.get("start_seconds")
        if not isinstance(title, str) or not title.strip() or not isinstance(start_seconds, (int, float)):
            continue
        parsed.append({"title": title.strip(), "start_seconds": float(start_seconds)})
    parsed.sort(key=lambda item: item["start_seconds"])
    sections = []
    for index, chapter in enumerate(parsed):
        start_seconds = chapter["start_seconds"]
        end_seconds = parsed[index + 1]["start_seconds"] if index + 1 < len(parsed) else None
        sections.append({
            "title": chapter["title"],
            "start": seconds_to_timestamp(start_seconds),
            "end": seconds_to_timestamp(end_seconds) if end_seconds is not None else None,
            "source": "session_evidence_chapters",
            "segments": transcript_segments_in_range(transcript_segments, start_seconds, end_seconds),
        })
    return sections


def transcript_segments_in_range(
    transcript_segments: list[dict[str, Any]],
    start_seconds: float,
    end_seconds: float | None,
) -> list[dict[str, Any]]:
    selected = []
    for segment in transcript_segments:
        if not isinstance(segment, dict):
            continue
        seconds = timestamp_to_seconds(segment.get("start"))
        if seconds is None or seconds < start_seconds:
            continue
        if end_seconds is not None and seconds >= end_seconds:
            continue
        selected.append(segment)
    return selected


def timestamp_to_seconds(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    parts = value.split(":")
    try:
        if len(parts) == 3:
            hours, minutes, seconds = parts
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        if len(parts) == 2:
            minutes, seconds = parts
            return int(minutes) * 60 + float(seconds)
    except ValueError:
        return None
    return None


def is_missing_result_value(field_name: str, value: Any) -> bool:
    if value in {"", None}:
        return True
    if field_name == "title" and value == "Untitled video":
        return True
    if field_name in {"author.name", "author.channel"} and value == "Unknown creator":
        return True
    return False


def nested_result_get(payload: dict[str, Any], path: list[str]) -> Any:
    value: Any = payload
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def nested_result_set(payload: dict[str, Any], path: list[str], value: Any) -> None:
    current = payload
    for key in path[:-1]:
        next_value = current.get(key)
        if not isinstance(next_value, dict):
            next_value = {}
            current[key] = next_value
        current = next_value
    current[path[-1]] = value


def normalized_artifact_references(artifacts: list[dict[str, Any]]) -> list[dict[str, str | None]]:
    references = []
    seen = set()
    for artifact in artifacts:
        path = str(artifact.get("path") or "")
        name = path.split("/")[-1] if path else str(artifact.get("title") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        references.append({"name": name, "kind": artifact_kind_name(name, artifact)})
    return references


def legacy_account_source_payload(account_source: Any | None) -> dict[str, Any] | None:
    if not account_source:
        return None
    return {
        "account_name": account_source.account_name,
        "account_url": account_source.account_url,
        "account_id": account_source.account_id,
    }


def artifact_kind_name(name: str, artifact: dict[str, Any]) -> str:
    if name == "result.json":
        return "object"
    if name in {"metadata.json", "raw_metadata.json"}:
        return "metadata"
    if name.startswith("transcript"):
        return "transcript"
    if name.startswith("source_video."):
        return "video"
    if name == "preanalysis.json":
        return "signals"
    if name == "analysis.json":
        return "analysis"
    if name == "session_evidence.json":
        return "evidence"
    return str(artifact.get("kind") or "artifact").lower()


def normalize_thumbnails(metadata: dict[str, Any], raw_metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    thumbnails = metadata.get("thumbnails") or (raw_metadata or {}).get("thumbnails") or []
    normalized = []
    for thumbnail in thumbnails:
        if not isinstance(thumbnail, dict) or not thumbnail.get("url"):
            continue
        normalized.append({
            "url": thumbnail.get("url"),
            "width": thumbnail.get("width"),
            "height": thumbnail.get("height"),
        })
    normalized.sort(key=thumbnail_quality_score, reverse=True)
    if not normalized and metadata.get("thumbnail"):
        normalized.append({"url": metadata.get("thumbnail"), "width": None, "height": None})
    return normalized


def thumbnail_quality_score(thumbnail: dict[str, Any]) -> int:
    width = thumbnail.get("width")
    height = thumbnail.get("height")
    if isinstance(width, int) and isinstance(height, int):
        return width * height
    if isinstance(width, int):
        return width
    if isinstance(height, int):
        return height
    return 0


def normalize_upload_date(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"\d{8}", value):
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    return str(value) if value else None


def timestamp_iso(value: Any) -> str | None:
    if not isinstance(value, (int, float)):
        return None
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def source_id_from_url(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.netloc.lower().replace("www.", "") == "youtu.be":
        return parsed.path.strip("/") or None
    return parse_qs(parsed.query).get("v", [None])[0]


def sync_preanalysis_artifact(job_id: str) -> None:
    job = load_job(job_id)
    path = job_dir(job_id) / "preanalysis.json"
    if not path.exists():
        return
    artifact = preanalysis_artifact(job_id, read_json(path))
    artifacts = [item for item in job.artifacts if not str(item.get("path", "")).endswith("preanalysis.json")]
    artifacts.append(artifact)
    update_job(job_id, artifacts=artifacts)


def build_preanalysis(metadata: dict[str, Any], transcript: dict[str, Any]) -> dict[str, Any]:
    segments = transcript.get("segments") or []
    texts = [str(segment.get("text", "")) for segment in segments]
    full_text = " ".join(texts)
    words = tokenize_words(full_text)
    links = extract_links(metadata, full_text)
    money_mentions = extract_pattern_segments(segments, r"[$€£]\s?\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?\s?(?:dollars|bucks|usd)\b")
    percentage_mentions = extract_pattern_segments(segments, r"\b\d+(?:\.\d+)?\s?%|\b\d+(?:\.\d+)?\s?percent\b")
    question_segments = [segment_pick(segment) for segment in segments if "?" in str(segment.get("text", ""))][:25]
    cta_segments = extract_cta_segments(segments)
    candidate_claims = extract_candidate_claims(segments)
    repeated_phrases = extract_repeated_phrases(words)
    top_terms = top_keywords(words)
    frequent_filler = frequent_filler_terms(full_text)
    chunks = [section_export_payload(section) for section in (transcript.get("sections") or [])] or chunk_segments(segments)
    evidence = build_evidence_layer(segments, candidate_claims, top_terms)
    high_signal_segments = evidence["keySegments"]
    transcript_fingerprint = deterministic_json_hash({
        "source": transcript.get("source"),
        "language": transcript.get("language"),
        "segments": segments,
        "quality": transcript.get("extraction_quality") or {},
    })

    return {
        "generated_at": now_iso(),
        "preanalysis_version": "preanalysis-v2",
        "evidence_packet_version": "video-intelligence-evidence-v1",
        "transcript_hash": transcript_fingerprint,
        "pipelineStages": [
            "raw extraction",
            "transcript cleaning",
            "evidence extraction",
            "signal scoring",
            "LLM intelligence",
        ],
        "stats": {
            "segment_count": len(segments),
            "word_count": len(words),
            "estimated_read_minutes": round(len(words) / 220, 1) if words else 0,
            "duration": metadata.get("duration"),
            "caption_source": transcript.get("source"),
            "caption_language": transcript.get("language"),
            "raw_segment_count": (transcript.get("extraction_quality") or {}).get("raw_segment_count"),
            "clean_segment_count": (transcript.get("extraction_quality") or {}).get("clean_segment_count"),
        },
        "extraction_quality": transcript.get("extraction_quality") or {},
        "top_terms": top_terms,
        "important_terms": top_terms,
        "frequent_filler": frequent_filler,
        "repeated_phrases": repeated_phrases,
        "links": links,
        "money_mentions": money_mentions[:25],
        "percentage_mentions": percentage_mentions[:25],
        "question_segments": question_segments,
        "cta_segments": cta_segments,
        "candidate_claims": candidate_claims,
        "high_signal_segments": high_signal_segments[:30],
        "evidence": evidence,
        "signalScoring": {
            "segmentScoreFactors": [
                "keyword density",
                "procedural language",
                "claim presence",
                "position in video",
            ],
            "claimStrengthFactors": [
                "specificity",
                "numbers",
                "process explanation",
                "repetition",
            ],
        },
        "timeROIHeuristics": {
            "mustWatch": [
                "high segmentScore",
                "contains proceduralSteps",
                "strong claims",
            ],
            "skippable": [
                "low density",
                "repetition",
                "sponsor language",
            ],
        },
        "fallbacks": {
            "lowTranscriptQuality": "reduce confidence + restrict outputs",
            "noProceduralContent": "replication.steps = []",
            "weakEvidence": "verdict.confidence = low",
        },
        "chunks": chunks,
        "llm_packet": {
            "packet_version": "video-intelligence-evidence-v1",
            "transcript_hash": transcript_fingerprint,
            "metadata": {
                "title": metadata.get("title"),
                "channel": metadata.get("channel") or metadata.get("uploader"),
                "duration": metadata.get("duration"),
                "url": metadata.get("webpage_url"),
            },
            "top_terms": top_terms[:20],
            "important_terms": top_terms[:20],
            "evidence": evidence,
            "signalScoring": {
                "segmentScoreFactors": [
                    "keyword density",
                    "procedural language",
                    "claim presence",
                    "position in video",
                ],
                "claimStrengthFactors": [
                    "specificity",
                    "numbers",
                    "process explanation",
                    "repetition",
                ],
            },
            "timeROIHeuristics": {
                "mustWatch": ["high segmentScore", "contains proceduralSteps", "strong claims"],
                "skippable": ["low density", "repetition", "sponsor language"],
            },
            "fallbacks": {
                "lowTranscriptQuality": "reduce confidence + restrict outputs",
                "noProceduralContent": "replication.steps = []",
                "weakEvidence": "verdict.confidence = low",
            },
            "candidate_claims": evidence["keyClaims"][:20],
            "resources": links[:20],
            "high_signal_segments": high_signal_segments[:20],
            "chunks": chunks,
        },
    }


def build_evidence_layer(
    segments: list[dict[str, Any]],
    candidate_claims: list[dict[str, Any]],
    top_terms: list[dict[str, Any]],
) -> dict[str, Any]:
    claim_texts = {str(claim.get("text", "")) for claim in candidate_claims}
    repeated_concepts = [str(item.get("term")) for item in top_terms[:12] if item.get("term")]
    procedural_steps = extract_procedural_steps(segments)
    key_claims = []
    for index, claim in enumerate(candidate_claims[:30], start=1):
        text = str(claim.get("text", "")).strip()
        strength = claim_strength(text, repeated_concepts)
        key_claims.append({
            "id": f"claim-{index}",
            "text": text,
            "start": str(claim.get("start", "")),
            "end": str(claim.get("end", "")),
            "strength": strength,
        })

    scored_segments = []
    for index, segment in enumerate(segments):
        text = str(segment.get("text", "")).strip()
        score = segment_signal_score(segment, index, max(len(segments), 1), claim_texts, repeated_concepts)
        if score < 2:
            continue
        scored_segments.append({
            "id": f"segment-{index + 1}",
            "text": text,
            "start": str(segment.get("start", "")),
            "end": str(segment.get("end", "")),
            "score": score,
        })

    return {
        "keyClaims": dedupe_evidence_items(key_claims, "text")[:20],
        "keySegments": sorted(dedupe_evidence_items(scored_segments, "text"), key=lambda item: item["score"], reverse=True)[:30],
        "repeatedConcepts": repeated_concepts,
        "proceduralSteps": procedural_steps,
    }


def deterministic_json_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def claim_strength(text: str, repeated_concepts: list[str]) -> int:
    lower = text.lower()
    score = 1
    if len(text.split()) >= 12:
        score += 1
    if re.search(r"\b\d+(?:\.\d+)?\b|[$€£]\s?\d", lower):
        score += 2
    if re.search(r"\b(because|therefore|as a result|this means|the reason|process|step)\b", lower):
        score += 2
    if any(concept in lower for concept in repeated_concepts[:8]):
        score += 1
    return min(score, 5)


def segment_signal_score(
    segment: dict[str, Any],
    index: int,
    total_segments: int,
    claim_texts: set[str],
    repeated_concepts: list[str],
) -> int:
    text = str(segment.get("text", ""))
    lower = text.lower()
    words = tokenize_words(text)
    score = 0
    score += min(sum(1 for word in words if word in repeated_concepts), 3)
    if has_procedural_language(lower):
        score += 3
    if text in claim_texts or is_declarative_claim_text(text):
        score += 2
    if index < max(total_segments * 0.15, 3):
        score += 1
    if re.search(r"\b(example|because|important|problem|solution|result|means)\b", lower):
        score += 1
    if is_sponsor_or_cta_text(lower):
        score -= 3
    return max(score, 0)


def extract_procedural_steps(segments: list[dict[str, Any]]) -> list[str]:
    steps = []
    seen = set()
    for segment in segments:
        text = str(segment.get("text", "")).strip()
        lower = text.lower()
        if not is_explicit_procedural_step(text):
            continue
        if is_sponsor_or_cta_text(lower):
            continue
        normalized = " ".join(normalized_caption_tokens(text))
        if normalized in seen:
            continue
        seen.add(normalized)
        steps.append(text)
    return steps[:12]


def has_procedural_language(lower_text: str) -> bool:
    return bool(re.search(
        r"\b(first|next|then|after that|finally|step|click|open|install|copy|paste|run|create|select|add|remove|configure|save|upload|download)\b",
        lower_text,
    ))


def is_explicit_procedural_step(text: str) -> bool:
    lower = text.lower().strip()
    if len(text.split()) < 5 or starts_with_continuation(text) or ends_with_continuation(text):
        return False
    if re.search(r"\b(i think|i believe|in my opinion|maybe|probably)\b", lower):
        return False
    return bool(re.match(
        r"^(first|next|then|after that|finally|step \d+|"
        r"click|open|install|copy|paste|run|create|select|add|remove|configure|save|upload|download|choose|type|"
        r"you can|you could|you need to|let's|lets)\b",
        lower,
    ))


def is_sponsor_or_cta_text(lower_text: str) -> bool:
    return bool(re.search(
        r"\b(sponsor|sponsored|subscribe|like this video|comment below|link below|check out|use my code|affiliate)\b",
        lower_text,
    ))


def dedupe_evidence_items(items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    deduped = []
    seen: set[str] = set()
    for item in items:
        normalized = " ".join(normalized_caption_tokens(str(item.get(key, ""))))
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(item)
    return deduped


def tokenize_words(text: str) -> list[str]:
    stopwords = {
        "about", "after", "again", "also", "because", "been", "being", "could", "does", "doing",
        "from", "have", "into", "just", "like", "more", "most", "that", "this", "those", "through",
        "very", "what", "when", "where", "which", "with", "would", "your", "youre", "they", "them",
        "then", "than", "there", "their", "these", "will", "were", "was", "and", "the", "for", "you", "are",
        "but", "not", "can", "all", "has", "had", "our", "out", "get", "got", "its", "it's",
        "yeah", "yep", "okay", "ok", "um", "uh", "erm", "hmm", "ah", "oh", "right", "well",
        "so", "really", "actually", "basically", "kind", "sort", "gonna", "wanna", "thing",
        "things", "stuff", "video", "watch", "subscribe", "comment", "below", "speaker",
    }
    words = [word.lower().strip("'") for word in re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", text)]
    return [word for word in words if word not in stopwords]


def frequent_filler_terms(text: str) -> list[dict[str, Any]]:
    filler = {
        "yeah", "okay", "ok", "um", "uh", "like", "right", "well", "so", "actually",
        "basically", "really", "kind", "sort", "you know",
    }
    lowered = text.lower()
    counts: Counter[str] = Counter()
    for phrase in filler:
        if " " in phrase:
            counts[phrase] = len(re.findall(rf"\b{re.escape(phrase)}\b", lowered))
    for word in re.findall(r"[a-z']+", lowered):
        if word in filler:
            counts[word] += 1
    return [{"term": term, "count": count} for term, count in counts.most_common(15) if count >= 2]


def extract_links(metadata: dict[str, Any], full_text: str) -> list[str]:
    description = str(metadata.get("description") or "")
    candidates = re.findall(r"https?://[^\s)>\]]+", f"{description} {full_text}")
    deduped = []
    seen = set()
    for link in candidates:
        normalized = link.rstrip(".,")
        if normalized not in seen:
            deduped.append(normalized)
            seen.add(normalized)
    return deduped[:50]


def extract_pattern_segments(segments: list[dict[str, Any]], pattern: str) -> list[dict[str, str]]:
    regex = re.compile(pattern, re.IGNORECASE)
    matches = []
    for segment in segments:
        text = str(segment.get("text", ""))
        found = regex.findall(text)
        if found:
            payload = segment_pick(segment)
            payload["matches"] = ", ".join(found[:5]) if isinstance(found[0], str) else str(found[:5])
            matches.append(payload)
    return matches


def extract_cta_segments(segments: list[dict[str, Any]]) -> list[dict[str, str]]:
    terms = ("subscribe", "like this video", "link below", "comment below", "follow", "download", "sign up", "check out")
    return [segment_pick(segment) for segment in segments if any(term in str(segment.get("text", "")).lower() for term in terms)][:25]


def extract_candidate_claims(segments: list[dict[str, Any]]) -> list[dict[str, str]]:
    markers = (
        "i think", "i believe", "the reason", "this means", "this is why", "because",
        "will", "won't", "never", "always", "best", "worst", "better", "faster", "slower",
        "more expensive", "cheaper", "more accurate", "less accurate", "outperforms",
        "causes", "leads to", "results in", "requires", "prevents", "reduces", "increases",
    )
    claims = []
    seen = set()
    for segment in segments:
        text = str(segment.get("text", ""))
        lower = text.lower()
        if not is_declarative_claim_text(text):
            continue
        if len(text.split()) >= 8 and any(marker in lower for marker in markers):
            normalized = " ".join(normalized_caption_tokens(text))
            if normalized in seen:
                continue
            seen.add(normalized)
            claims.append(segment_pick(segment))
    return claims[:40]


def is_declarative_claim_text(text: str) -> bool:
    stripped = text.strip()
    if not stripped or "?" in stripped:
        return False
    words = stripped.split()
    if len(words) < 8 or len(words) > 45:
        return False
    if is_filler_only_segment(stripped):
        return False
    if starts_with_continuation(stripped) or ends_with_continuation(stripped):
        return False
    lower = stripped.lower()
    if re.search(r"\b(like|subscribe|comment below|link below|check out)\b", lower):
        return False
    declarative_patterns = (
        r"\b(is|are|was|were|means|shows|creates|causes|requires|prevents|reduces|increases)\b",
        r"\b(will|won't|can|cannot|should|must)\b",
        r"\b(because|therefore|so that|as a result)\b",
    )
    return any(re.search(pattern, lower) for pattern in declarative_patterns)


def extract_repeated_phrases(words: list[str]) -> list[dict[str, Any]]:
    phrase_counts: Counter[str] = Counter()
    for size in (2, 3):
        for index in range(0, max(len(words) - size + 1, 0)):
            phrase = " ".join(words[index:index + size])
            phrase_counts[phrase] += 1
    return [
        {"phrase": phrase, "count": count}
        for phrase, count in phrase_counts.most_common(20)
        if count >= 2
    ]


def top_keywords(words: list[str]) -> list[dict[str, Any]]:
    return [{"term": term, "count": count} for term, count in Counter(words).most_common(30)]


def rank_high_signal_segments(segments: list[dict[str, Any]]) -> list[dict[str, str]]:
    scored = []
    signal_terms = ("because", "important", "means", "reason", "problem", "solution", "best", "actually", "example", "should")
    for segment in segments:
        text = str(segment.get("text", ""))
        score = sum(1 for term in signal_terms if term in text.lower())
        score += min(len(text.split()) // 12, 3)
        if score:
            payload = segment_pick(segment)
            payload["score"] = str(score)
            scored.append(payload)
    return sorted(scored, key=lambda item: int(item["score"]), reverse=True)


def build_transcript_sections(segments: list[dict[str, Any]], info: dict[str, Any]) -> list[dict[str, Any]]:
    youtube_sections = sections_from_youtube_chapters(segments, info)
    if youtube_sections:
        return youtube_sections
    generated_sections = semantic_sections(segments)
    if generated_sections:
        return disambiguate_section_titles(generated_sections)
    return disambiguate_section_titles(fallback_sections(segments))


def sections_from_youtube_chapters(segments: list[dict[str, Any]], info: dict[str, Any]) -> list[dict[str, Any]]:
    chapters = [chapter for chapter in (info.get("chapters") or []) if chapter.get("title")]
    if not chapters:
        return []

    sections = []
    last_transcript_end = parse_caption_timestamp(str(segments[-1].get("end", ""))) if segments else None
    for index, chapter in enumerate(chapters):
        start_seconds = coerce_seconds(chapter.get("start_time"))
        if start_seconds is None:
            continue
        end_seconds = coerce_seconds(chapter.get("end_time"))
        if end_seconds is None and index + 1 < len(chapters):
            end_seconds = coerce_seconds(chapters[index + 1].get("start_time"))
        if end_seconds is None:
            end_seconds = last_transcript_end or start_seconds
        section_segments = segments_for_time_range(segments, start_seconds, end_seconds)
        sections.append({
            "start": seconds_to_timestamp(start_seconds),
            "end": seconds_to_timestamp(end_seconds),
            "title": str(chapter.get("title", "")).strip(),
            "segments": [segment_pick(segment) for segment in section_segments],
            "source": "youtube_chapters",
        })
    return sections


def semantic_sections(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not segments:
        return []

    sections = []
    current: list[dict[str, Any]] = []
    previous_segment: dict[str, Any] | None = None

    for segment in segments:
        text = str(segment.get("text", "")).strip()
        if not text:
            continue

        if current and should_start_new_section(current, previous_segment, segment):
            sections.append(section_payload(current, "generated", len(sections)))
            current = []

        current.append(segment)
        previous_segment = segment

    if current:
        sections.append(section_payload(current, "generated", len(sections)))

    return sections if len(sections) > 1 else []


def should_start_new_section(
    current: list[dict[str, Any]],
    previous_segment: dict[str, Any] | None,
    next_segment: dict[str, Any],
) -> bool:
    if not previous_segment:
        return False

    duration = section_duration_seconds(current)
    segment_count = len(current)
    gap = timestamp_gap_seconds(previous_segment, next_segment)
    previous_text = str(previous_segment.get("text", "")).strip()
    next_text = str(next_segment.get("text", "")).strip()

    boundary_is_clean = is_clean_section_boundary(previous_text, next_text, duration)
    if not boundary_is_clean:
        return False
    if gap is not None and gap > 8 and duration >= 20:
        return True
    if duration >= 75:
        return True
    if duration >= 35 and segment_count >= 25:
        return True
    return False


def section_payload(segments: list[dict[str, Any]], source: str, index: int) -> dict[str, Any]:
    title = clean_section_title(first_sentences(" ".join(str(segment.get("text", "")) for segment in segments), 3), index)
    if index > 0 and starts_mid_phrase(str(segments[0].get("text", ""))):
        title = f"Continued: {title}"
    return {
        "start": str(segments[0].get("start", "")),
        "end": str(segments[-1].get("end", "")),
        "title": title,
        "segments": [segment_pick(segment) for segment in segments],
        "source": source,
    }


def fallback_sections(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sections = []
    for index in range(0, len(segments), 90):
        section_segments = [segment for segment in segments[index:index + 90] if str(segment.get("text", "")).strip()]
        if section_segments:
            sections.append(section_payload(section_segments, "generated", len(sections)))
    return sections


def chunk_segments(segments: list[dict[str, Any]], target_words: int = 650) -> list[dict[str, Any]]:
    sections = disambiguate_section_titles(semantic_sections(segments) or fallback_sections(segments))
    chunks = []
    for section in sections:
        text = " ".join(str(segment.get("text", "")).strip() for segment in section.get("segments", [])).strip()
        chunks.append({
            "start": section.get("start", ""),
            "end": section.get("end", ""),
            "title": section.get("title", ""),
            "text": text,
            "segments": section.get("segments", []),
            "source": section.get("source", "generated"),
        })
    return chunks


def section_export_payload(section: dict[str, Any]) -> dict[str, str]:
    segments = section.get("segments") or []
    text = " ".join(str(segment.get("text", "")).strip() for segment in segments).strip()
    return {
        "start": str(section.get("start", "")),
        "end": str(section.get("end", "")),
        "title": str(section.get("title", "")),
        "text": text,
    }


def transcript_chunks_for_export(transcript: dict[str, Any], preanalysis: dict[str, Any] | None) -> list[dict[str, str]]:
    sections = transcript.get("sections") or []
    if sections:
        return [section_export_payload(section) for section in sections]
    chunks = (preanalysis or {}).get("chunks") or []
    if chunks:
        return chunks
    return chunk_segments(transcript.get("segments") or [], target_words=650)


def transcript_section_label(transcript: dict[str, Any]) -> str:
    sections = transcript.get("sections") or []
    if sections and all(section.get("source") == "youtube_chapters" for section in sections):
        return "Chapters"
    return "Sections"


def write_failed_result(job_id: str, failed_job: Any) -> None:
    app = backend_app()
    metadata = app.read_optional_json(job_id, "metadata.json") or {}
    if not metadata:
        return
    artifacts = failed_job.artifacts
    result = build_extraction_object(
        job=failed_job,
        metadata=metadata,
        raw_metadata=app.read_optional_json(job_id, "raw_metadata.json"),
        transcript=app.read_optional_json(job_id, "transcript.json"),
        preanalysis=app.read_optional_json(job_id, "preanalysis.json"),
        artifacts=artifacts,
        warnings=failed_job.warnings,
        status="failed",
    )
    app.write_json(app.job_dir(job_id) / "result.json", result)
    app.update_job(job_id, artifacts=[result_artifact(job_id), *artifacts])


def first_sentences(text: str, limit: int) -> str:
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text.replace("\n", " ")) if part.strip()]
    return " ".join(parts[:limit]) if parts else text.strip()


def clean_section_title(text: str, index: int) -> str:
    cleaned = clean_title_source(text)
    pattern_title = title_from_known_pattern(cleaned)
    if pattern_title:
        return pattern_title

    words = title_candidate_words(cleaned)
    title = reconstruct_concept_title(cleaned, words)
    if title:
        return title
    return fallback_concept_title(words, index)


def clean_title_source(text: str) -> str:
    text = text.lower()
    filler_phrases = (
        "in this video", "we're going to", "were going to", "we are going to",
        "you know", "okay", "ok", "so", "now", "well", "and", "like", "let's", "lets",
        "unbelievable", "impressive", "really", "very", "nice", "look", "seems",
        "basically", "kind of", "sort of",
    )
    for phrase in filler_phrases:
        text = re.sub(rf"\b{re.escape(phrase)}\b", " ", text)
    text = re.sub(r"\b(\w+)(?:\s+\1\b)+", r"\1", text)
    text = re.sub(r"[^a-z0-9\s-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def title_from_known_pattern(text: str) -> str | None:
    if "future" in text and "ai" in text:
        return "Future implications for AI"
    if "ai" in text and "memory" in text and ("5 second" in text or "5-second" in text or "short term" in text or "short-term" in text):
        return "AI short-term memory problem"
    if ("fast" in text or "speed" in text or "responsive" in text) and ("memory" in text or "accuracy" in text):
        return "Speed vs accuracy tradeoff"
    if "problem" in text and "matters" in text:
        return "Problem importance overview"
    if "image" in text and "model" in text and re.search(r"\b(introduc\w*|new|state-of-the-art)\b", text):
        return "Image model introduction"
    if "image" in text and "consistency" in text:
        return "Image consistency improvements"
    if "image" in text and ("accuracy" in text or "accurate" in text or "testing" in text or "test" in text):
        return "Visual accuracy testing"
    if "image" in text and ("artifact" in text or "artifacts" in text):
        return "Generated image artifacts"
    if "image" in text and ("detail" in text or "details" in text or "evaluate" in text or "evaluation" in text):
        return "Image detail evaluation"
    if ("action" in text or "animation" in text or ("damage" in text and "reaction" in text)) and re.search(r"\b(create|generate|capabilit\w*|entire)\b", text):
        return "Action and animation capabilities"
    return None


def title_candidate_words(text: str) -> list[str]:
    stopwords = {
        "the", "a", "an", "and", "or", "but", "to", "of", "for", "with", "that", "this",
        "these", "those", "it", "its", "is", "are", "was", "were", "be", "been", "being",
        "i", "me", "my", "mine", "we", "us", "our", "ours", "you", "your", "yours", "they",
        "them", "their", "he", "him", "his", "she", "her", "what", "when", "where", "why",
        "how", "does", "do", "did", "not", "just", "very", "really", "actually", "basically",
        "going", "gonna", "wanna", "get", "got", "feeling", "talking", "thing", "whole",
        "first", "second", "third", "then", "next", "show", "result",
        "unbelievable", "impressive", "really", "very", "nice", "look", "seems",
        "basically", "kind", "sort", "complex", "immediately", "front", "eyeball",
        "state-of-the-art", "state", "art", "produce", "see", "highly",
    }
    raw_words = [word for word in re.findall(r"[a-z0-9][a-z0-9-]*", text) if word not in stopwords]
    words: list[str] = []
    previous = ""
    for word in raw_words:
        if word == previous:
            continue
        words.append(word)
        previous = word

    counts = Counter(words)
    scored = sorted(
        set(words),
        key=lambda word: (counts[word] * 4 + min(len(word), 10) + concept_bonus(word), -words.index(word)),
        reverse=True,
    )
    selected = set(scored[:8])
    ordered = [format_title_word(word) for word in words if word in selected]
    deduped = []
    seen = set()
    for word in ordered:
        normalized = word.lower()
        if normalized in seen:
            continue
        deduped.append(word)
        seen.add(normalized)
        if len(deduped) == 6:
            break
    return deduped


def concept_bonus(word: str) -> int:
    if word in {
        "ai", "memory", "problem", "future", "speed", "accuracy", "workflow", "responsive", "tradeoff",
        "image", "model", "consistency", "animation", "action", "performance", "capabilities", "damage", "reactions",
    }:
        return 6
    if len(word) >= 7:
        return 2
    return 0


def format_title_word(word: str) -> str:
    if word == "ai":
        return "AI"
    return word


def reconstruct_concept_title(text: str, words: list[str]) -> str | None:
    concept = primary_concept(words, text)
    label = concept_label(text, concept)
    if not concept or not label:
        return None
    return reject_noisy_title(f"{concept} {label}")


def primary_concept(words: list[str], text: str) -> str | None:
    lowered = {word.lower() for word in words}
    if "image" in lowered and "model" in lowered:
        return "Image model"
    if "image" in lowered and "consistency" in lowered:
        return "Image consistency"
    if "ai" in lowered and "memory" in lowered:
        return "AI memory"
    if "action" in lowered and "animation" in lowered:
        return "Action and animation"
    if "animation" in lowered:
        return "Animation"
    if "performance" in lowered:
        return "Performance"
    if "workflow" in lowered:
        return "Workflow"
    if "memory" in lowered:
        return "Memory"
    if "image" in lowered:
        return "Image"
    if "damage" in lowered and ("reaction" in text or "reactions" in lowered or "create" in text):
        return "Action and animation"
    return format_title_word(words[0]) if words else None


def concept_label(text: str, concept: str | None) -> str | None:
    if not concept:
        return None
    if re.search(r"\b(introduc\w*|new|state-of-the-art)\b", text):
        return "introduction"
    if "artifact" in text or "artifacts" in text:
        return "artifacts"
    if re.search(r"\b(accuracy|accurate|testing|test)\b", text):
        return "accuracy testing"
    if re.search(r"\b(detail|details|evaluate|evaluation)\b", text):
        return "detail evaluation"
    if re.search(r"\b(improv\w*|consistency|responsive|quality|better|accurate)\b", text):
        return "improvements"
    if re.search(r"\b(capabilit\w*|can|create|generate|animation|action|reaction|damage)\b", text):
        return "capabilities"
    if re.search(r"\b(demo\w*|example|showcase|walkthrough)\b", text):
        return "demonstration"
    if re.search(r"\b(problem|limit\w*|memory)\b", text):
        return "limitations"
    if re.search(r"\b(mean|why|how|because|explain\w*)\b", text):
        return "explanation"
    return "overview"


def fallback_concept_title(words: list[str], index: int) -> str:
    if not words:
        return f"Section {index + 1}"
    primary = first_strong_keyword(words)
    if not primary:
        return f"Section {index + 1}"
    primary = format_title_word(primary)
    fallback_labels = {
        "Image": "demonstration",
        "memory": "limitations",
        "Memory": "limitations",
        "performance": "improvements",
        "Performance": "improvements",
        "AI": "capabilities",
        "model": "introduction",
        "Model": "introduction",
        "consistency": "improvements",
        "Consistency": "improvements",
        "accuracy": "testing",
        "Accuracy": "testing",
        "detail": "evaluation",
        "Detail": "evaluation",
        "artifacts": "evaluation",
        "Artifacts": "evaluation",
    }
    title = f"{primary} {fallback_labels.get(primary, 'demonstration')}"
    return reject_noisy_title(title) or f"Section {index + 1}"


def first_strong_keyword(words: list[str]) -> str | None:
    weak = {"see", "highly", "thing", "stuff", "part", "way", "use", "make"}
    return next((word for word in words if word.lower() not in weak and len(word) >= 4), None)


def disambiguate_section_titles(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    previous_title = ""
    for section in sections:
        if section.get("source") != "generated":
            previous_title = str(section.get("title", ""))
            continue
        title = str(section.get("title", ""))
        if title == previous_title:
            section["title"] = alternate_section_title(section, title)
        previous_title = str(section.get("title", ""))
    return sections


def alternate_section_title(section: dict[str, Any], current_title: str) -> str:
    text = " ".join(str(segment.get("text", "")) for segment in section.get("segments", []))
    cleaned = clean_title_source(first_sentences(text, 3))
    candidates = [
        title_from_known_pattern(cleaned),
        image_specific_title(cleaned),
        reconstruct_concept_title(cleaned, title_candidate_words(cleaned)),
        fallback_concept_title(title_candidate_words(cleaned)[1:], 0),
    ]
    for candidate in candidates:
        if candidate and candidate != current_title and not is_weak_title(candidate):
            return candidate
    return current_title


def image_specific_title(text: str) -> str | None:
    if "image" not in text and "visual" not in text:
        return None
    if re.search(r"\b(accuracy|accurate|test|testing)\b", text):
        return "Visual accuracy testing"
    if "artifact" in text or "artifacts" in text:
        return "Generated image artifacts"
    if re.search(r"\b(detail|details|evaluate|evaluation)\b", text):
        return "Image detail evaluation"
    if "consistency" in text:
        return "Image model consistency"
    return None


def reject_noisy_title(title: str) -> str | None:
    words = title.split()
    noisy = {
        "you", "we", "okay", "so", "now", "well", "like", "lets", "let's",
        "unbelievable", "impressive", "really", "very", "nice", "look", "seems",
        "basically", "kind", "sort",
    }
    if len(words) < 2 or len(words) > 8:
        return None
    if any(word.lower() in noisy for word in words):
        return None
    if is_weak_title(title):
        return None
    cleaned = re.sub(r"[^A-Za-z0-9 -]", "", title).strip()
    return cleaned[:1].upper() + cleaned[1:] if cleaned and not cleaned.startswith("AI ") else cleaned


def is_weak_title(title: str) -> bool:
    words = [word.lower() for word in title.split()]
    weak_primary = {"see", "highly", "thing", "stuff", "part", "way", "use", "make"}
    return len(words) == 2 and words[1] == "overview" and words[0] in weak_primary


def starts_mid_phrase(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped) and (stripped[0].islower() or starts_with_continuation(stripped))


def ends_strong_sentence(text: str) -> bool:
    return bool(re.search(r"[.!?][\"')\]]*$", text.strip()))


def is_clean_section_boundary(previous_text: str, next_text: str, duration: float) -> bool:
    if not previous_text or not next_text:
        return False
    if ends_with_continuation(previous_text) or starts_mid_phrase(next_text):
        return False
    if ends_strong_sentence(previous_text):
        return True
    return duration >= 45 and starts_with_transition(next_text)


def starts_with_transition(text: str) -> bool:
    normalized = normalize_boundary_text(text)
    transitions = (
        "okay so", "ok so", "all right", "alright", "now", "next", "then", "so now",
        "let's", "lets", "moving on", "another", "finally", "first", "second", "third",
        "here", "what i want", "the next", "but now",
    )
    return any(normalized == transition or normalized.startswith(f"{transition} ") for transition in transitions)


def starts_with_continuation(text: str) -> bool:
    normalized = normalize_boundary_text(text)
    continuations = (
        "and", "but", "or", "so", "because", "which", "that", "this", "these", "those",
        "to", "of", "for", "with", "from", "in", "on", "at", "as", "than", "then the",
    )
    return any(normalized == word or normalized.startswith(f"{word} ") for word in continuations)


def ends_with_continuation(text: str) -> bool:
    words = normalize_boundary_text(text).split()
    if not words:
        return False
    continuation_endings = {
        "and", "but", "or", "so", "because", "that", "which", "to", "of", "for",
        "with", "from", "in", "on", "at", "as", "than", "the", "a", "an",
    }
    return words[-1] in continuation_endings


def normalize_boundary_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9'\s]", " ", text.lower())).strip()


def section_duration_seconds(segments: list[dict[str, Any]]) -> float:
    if not segments:
        return 0
    start = parse_caption_timestamp(str(segments[0].get("start", "")))
    end = parse_caption_timestamp(str(segments[-1].get("end", "")))
    if start is None or end is None:
        return 0
    return max(0, end - start)


def timestamp_gap_seconds(previous_segment: dict[str, Any], next_segment: dict[str, Any]) -> float | None:
    previous_end = parse_caption_timestamp(str(previous_segment.get("end", "")))
    next_start = parse_caption_timestamp(str(next_segment.get("start", "")))
    if previous_end is None or next_start is None:
        return None
    return max(0, next_start - previous_end)


def segments_for_time_range(segments: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    matched = []
    for segment in segments:
        segment_start = parse_caption_timestamp(str(segment.get("start", "")))
        segment_end = parse_caption_timestamp(str(segment.get("end", "")))
        if segment_start is None or segment_end is None:
            continue
        if segment_end >= start and segment_start < end:
            matched.append(segment)
    return matched


def coerce_seconds(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    return parse_caption_timestamp(str(value)) if value is not None else None


def seconds_to_timestamp(seconds: float) -> str:
    whole = max(0, int(seconds))
    millis = int(round((seconds - int(seconds)) * 1000))
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"
    return f"00:{minutes:02d}:{secs:02d}.{millis:03d}"


def segment_pick(segment: dict[str, Any]) -> dict[str, str]:
    return {
        "start": str(segment.get("start", "")),
        "end": str(segment.get("end", "")),
        "text": str(segment.get("text", "")),
    }


def detect_platform(url: str) -> str:
    host = url.lower()
    if "youtube." in host or "youtu.be" in host:
        return "YouTube"
    if "tiktok." in host:
        return "TikTok"
    if "instagram." in host:
        return "Instagram"
    return "Web"


def format_duration(duration: Any) -> str | None:
    if not isinstance(duration, int):
        return None
    minutes, seconds = divmod(duration, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"
