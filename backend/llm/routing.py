from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Any, Literal


AnalysisMode = Literal["fast", "standard", "deep"]

SCHEMA_VERSION = "usable-video-intelligence-v1"
PREANALYSIS_VERSION = "preanalysis-v2"
EVIDENCE_PACKET_VERSION = "video-intelligence-evidence-v1"
VALIDATOR_VERSION = "video-intelligence-validator-v2"

PROMPT_VERSIONS: dict[AnalysisMode, str] = {
    "fast": "usable-video-intelligence-v1-fast-1",
    "standard": "usable-video-intelligence-v1-standard-1",
    "deep": "usable-video-intelligence-v1-deep-1",
}

PACKET_CAPS: dict[AnalysisMode, dict[str, int]] = {
    "fast": {"keySegments": 8, "keyClaims": 8, "proceduralSteps": 6, "repeatedConcepts": 8, "resources": 8, "chunks": 0},
    "standard": {"keySegments": 20, "keyClaims": 15, "proceduralSteps": 10, "repeatedConcepts": 12, "resources": 15, "chunks": 0},
    "deep": {"keySegments": 30, "keyClaims": 20, "proceduralSteps": 12, "repeatedConcepts": 16, "resources": 20, "chunks": 12},
}


@dataclass(frozen=True)
class ModelRoute:
    analysis_mode: AnalysisMode
    tier: str
    model: str
    prompt_version: str
    schema_version: str = SCHEMA_VERSION


def normalize_analysis_mode(value: str | None) -> AnalysisMode:
    if value in {"fast", "standard", "deep"}:
        return value  # type: ignore[return-value]
    return "standard"


def configured_model(tier: str) -> str:
    if tier == "cheap":
        return os.getenv("OPENAI_CHEAP_MODEL", "gpt-5.4-mini")
    if tier == "escalation":
        return os.getenv("OPENAI_ESCALATION_MODEL", "gpt-5.5")
    return os.getenv("OPENAI_DEFAULT_ANALYSIS_MODEL") or os.getenv("OPENAI_ANALYSIS_MODEL", "gpt-5.2")


def initial_route(mode: AnalysisMode) -> ModelRoute:
    tier = "cheap" if mode == "fast" else "default"
    return ModelRoute(
        analysis_mode=mode,
        tier="cheap_model" if tier == "cheap" else "default_intelligence",
        model=configured_model(tier),
        prompt_version=PROMPT_VERSIONS[mode],
    )


def escalation_route(mode: AnalysisMode) -> ModelRoute:
    return ModelRoute(
        analysis_mode=mode,
        tier="escalation",
        model=configured_model("escalation"),
        prompt_version=f"{PROMPT_VERSIONS[mode]}-escalation",
    )


def stable_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def transcript_hash(transcript: dict[str, Any]) -> str:
    return stable_hash({
        "source": transcript.get("source"),
        "language": transcript.get("language"),
        "segments": transcript.get("segments") or transcript.get("cleaned") or [],
        "quality": transcript.get("extraction_quality") or {},
    })


def video_identity(metadata: dict[str, Any]) -> str:
    return str(
        metadata.get("id")
        or metadata.get("display_id")
        or metadata.get("webpage_url")
        or metadata.get("url")
        or "unknown"
    )


def model_output_cache_key(
    *,
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    route: ModelRoute,
) -> str:
    parts = {
        "kind": "model_output",
        "video_id": video_identity(metadata),
        "transcript_hash": transcript_hash(transcript),
        "schema_version": route.schema_version,
        "prompt_version": route.prompt_version,
        "model_name": route.model,
        "analysis_mode": route.analysis_mode,
    }
    return stable_hash(parts)


def validation_cache_key(
    *,
    analysis: dict[str, Any],
    route: ModelRoute,
) -> str:
    return stable_hash({
        "kind": "validation",
        "analysis_output_hash": stable_hash(strip_runtime_metadata(analysis)),
        "schema_version": route.schema_version,
        "validator_version": VALIDATOR_VERSION,
    })


def strip_runtime_metadata(analysis: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in analysis.items()
        if key not in {"generated_at", "routing", "validation"}
    }


def compact_evidence_packet(
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
    mode: AnalysisMode,
) -> dict[str, Any]:
    packet = preanalysis.get("llm_packet") if isinstance(preanalysis.get("llm_packet"), dict) else {}
    evidence = packet.get("evidence") or preanalysis.get("evidence") or {}
    caps = PACKET_CAPS[mode]
    key_claims = list(evidence.get("keyClaims") or [])[: caps["keyClaims"]]
    key_segments = list(evidence.get("keySegments") or [])[: caps["keySegments"]]
    procedural_steps = list(evidence.get("proceduralSteps") or [])[: caps["proceduralSteps"]]
    repeated_concepts = list(evidence.get("repeatedConcepts") or [])[: caps["repeatedConcepts"]]
    quality = transcript.get("extraction_quality") if isinstance(transcript.get("extraction_quality"), dict) else {}
    strong_claims = [claim for claim in key_claims if _coerce_int(claim.get("strength")) >= 4]
    high_segments = [segment for segment in key_segments if _coerce_int(segment.get("score")) >= 5]
    word_count = ((preanalysis.get("stats") or {}).get("word_count")) if isinstance(preanalysis.get("stats"), dict) else None

    compact = {
        "packet_version": EVIDENCE_PACKET_VERSION,
        "metadata": packet.get("metadata")
        or {
            "video_id": video_identity(metadata),
            "title": metadata.get("title"),
            "channel": metadata.get("channel") or metadata.get("uploader"),
            "duration": metadata.get("duration"),
            "url": metadata.get("webpage_url"),
            "published_at": metadata.get("upload_date") or metadata.get("timestamp"),
            "view_count": metadata.get("view_count"),
        },
        "transcript": {
            "hash": transcript_hash(transcript),
            "source": transcript.get("source"),
            "language": transcript.get("language"),
            "segment_count": len(transcript.get("segments") or []),
            "word_count": word_count,
            "confidence": transcript.get("confidence") or quality.get("confidence"),
            "issues": transcript.get("issues") or quality.get("detected_issues") or [],
            "extraction_quality": quality,
        },
        "evidence": {
            "keyClaims": key_claims,
            "keySegments": key_segments,
            "repeatedConcepts": repeated_concepts,
            "proceduralSteps": procedural_steps,
            "sponsorOrCtaSegments": (preanalysis.get("cta_segments") or [])[:8],
            "resources": (packet.get("resources") or preanalysis.get("links") or [])[: caps["resources"]],
        },
        "scores": {
            "evidenceCoverage": None,
            "strongClaimCount": len(strong_claims),
            "highSignalSegmentCount": len(high_segments),
            "proceduralStepCount": len(procedural_steps),
            "fillerCount": len(preanalysis.get("frequent_filler") or []),
            "estimatedDecisionValue": estimated_decision_value(strong_claims, high_segments, procedural_steps, transcript, preanalysis),
        },
        "uncertainty": {
            "transcriptQuality": transcript.get("issues") or quality.get("detected_issues") or [],
            "sparseEvidence": len(key_claims) < 3 and not procedural_steps,
            "contradictionsDetected": False,
            "missingProceduralContent": not bool(procedural_steps),
        },
        "fallbacks": packet.get("fallbacks") or preanalysis.get("fallbacks") or {},
    }
    if caps["chunks"]:
        compact["targetedTranscriptChunks"] = (packet.get("chunks") or preanalysis.get("chunks") or [])[: caps["chunks"]]
    return compact


def estimated_decision_value(
    strong_claims: list[Any],
    high_segments: list[Any],
    procedural_steps: list[Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
) -> str:
    confidence = str(transcript.get("confidence") or ((transcript.get("extraction_quality") or {}).get("confidence")) or "low")
    if confidence == "low":
        return "low"
    if len(strong_claims) >= 3 and len(high_segments) >= 3 and (procedural_steps or len(strong_claims) >= 5):
        return "high"
    if strong_claims or high_segments or procedural_steps:
        return "medium"
    return "low"


def should_escalate(
    *,
    mode: AnalysisMode,
    analysis: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
    paid_tier_allows: bool = True,
) -> tuple[bool, str | None]:
    if not paid_tier_allows:
        return False, None
    deny_reason = escalation_deny_reason(transcript=transcript, preanalysis=preanalysis)
    if deny_reason:
        return False, None
    validation = analysis.get("validation") if isinstance(analysis.get("validation"), dict) else {}
    issues = validation.get("issues") if isinstance(validation.get("issues"), list) else []
    if validation.get("valid") is False:
        return True, "validation_invalid"
    if any(str(issue).startswith("dangling_supporting_signal_ref") for issue in issues):
        return True, "evidence_refs_failed"
    if "claim_contradiction_detected" in issues:
        return True, "contradiction_handling_failed"
    verdict = analysis.get("verdict") if isinstance(analysis.get("verdict"), dict) else {}
    if verdict.get("confidence") == "low" and strong_deterministic_evidence(preanalysis):
        return True, "low_confidence_with_strong_evidence"
    if mode == "deep":
        return True, "user_requested_deep_analysis"
    return False, None


def escalation_deny_reason(*, transcript: dict[str, Any], preanalysis: dict[str, Any]) -> str | None:
    quality = transcript.get("extraction_quality") if isinstance(transcript.get("extraction_quality"), dict) else {}
    transcript_confidence = str(transcript.get("confidence") or quality.get("confidence") or "low")
    evidence = preanalysis.get("evidence") if isinstance(preanalysis.get("evidence"), dict) else {}
    key_claims = evidence.get("keyClaims") if isinstance(evidence.get("keyClaims"), list) else []
    key_segments = evidence.get("keySegments") if isinstance(evidence.get("keySegments"), list) else []
    procedural_steps = evidence.get("proceduralSteps") if isinstance(evidence.get("proceduralSteps"), list) else []
    if transcript_confidence == "low":
        return "poor_transcript_quality"
    if len(key_claims) < 2 and len(key_segments) < 2:
        return "sparse_evidence"
    if estimated_decision_value(
        [claim for claim in key_claims if _coerce_int(claim.get("strength")) >= 4],
        [segment for segment in key_segments if _coerce_int(segment.get("score")) >= 5],
        procedural_steps,
        transcript,
        preanalysis,
    ) == "low":
        return "low_value_video"
    return None


def strong_deterministic_evidence(preanalysis: dict[str, Any]) -> bool:
    evidence = preanalysis.get("evidence") if isinstance(preanalysis.get("evidence"), dict) else {}
    key_claims = evidence.get("keyClaims") if isinstance(evidence.get("keyClaims"), list) else []
    key_segments = evidence.get("keySegments") if isinstance(evidence.get("keySegments"), list) else []
    procedural_steps = evidence.get("proceduralSteps") if isinstance(evidence.get("proceduralSteps"), list) else []
    strong_claim_count = sum(1 for claim in key_claims if _coerce_int(claim.get("strength")) >= 4)
    high_segment_count = sum(1 for segment in key_segments if _coerce_int(segment.get("score")) >= 5)
    return strong_claim_count >= 3 and high_segment_count >= 2 and bool(procedural_steps or strong_claim_count >= 5)


def token_usage_dict(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    input_tokens = int(getattr(usage, "prompt_tokens", None) or getattr(usage, "input_tokens", None) or 0)
    output_tokens = int(getattr(usage, "completion_tokens", None) or getattr(usage, "output_tokens", None) or 0)
    total_tokens = int(getattr(usage, "total_tokens", None) or input_tokens + output_tokens)
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": total_tokens}


def estimated_cost_usd(model: str, usage: dict[str, int]) -> float:
    prices = configured_prices()
    price = prices.get(model) or prices.get(model.lower()) or {"input": 0.0, "output": 0.0}
    cost = (usage.get("input_tokens", 0) / 1_000_000) * price["input"]
    cost += (usage.get("output_tokens", 0) / 1_000_000) * price["output"]
    return round(cost, 6)


def configured_prices() -> dict[str, dict[str, float]]:
    raw = os.getenv("OPENAI_MODEL_PRICES_JSON")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {
                    str(model): {
                        "input": float((price or {}).get("input", 0)),
                        "output": float((price or {}).get("output", 0)),
                    }
                    for model, price in parsed.items()
                    if isinstance(price, dict)
                }
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return {
        "gpt-5.4-mini": {"input": 0.0, "output": 0.0},
        "gpt-5.2": {"input": 0.0, "output": 0.0},
        "gpt-5.5": {"input": 0.0, "output": 0.0},
    }


def _coerce_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
