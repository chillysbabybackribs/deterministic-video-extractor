from pathlib import Path
from datetime import timedelta

from fastapi.testclient import TestClient

import backend.app as app
from backend.extractors.registry import get_extractor
from backend.extractors.youtube import YouTubeExtractor, normalize_transcript, parse_caption_text
from backend.llm.routing import (
    compact_evidence_packet,
    escalation_route,
    initial_route,
    model_output_cache_key,
    should_escalate,
)


def reset_session_evidence_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "SESSION_EVIDENCE_DIR", tmp_path / "session_evidence")
    app.SESSION_EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    app._session_rate_limit.clear()


def session_evidence_payload(
    *,
    video_id: str = "abc123",
    url: str | None = None,
    collected_at: str | None = None,
    extra: dict | None = None,
) -> dict:
    evidence = {
        "schema_version": 1,
        "source": "browser_extension",
        "platform": "youtube",
        "page_type": "watch",
        "url": url or f"https://www.youtube.com/watch?v={video_id}",
        "canonical_url": f"https://www.youtube.com/watch?v={video_id}",
        "video_id": video_id,
        "collected_at": collected_at or app.now_iso(),
        "extension_version": "0.1.0",
        "capabilities": {
            "can_view_transcript": True,
            "can_expand_description": True,
            "can_view_metadata": True,
            "is_authenticated": True,
        },
        "watch": {
            "title": {"value": "Example video", "confidence": "high"},
            "channel_name": {"value": "Example Channel", "confidence": "high"},
            "description_text": {"value": "Visible description", "confidence": "high"},
            "description_links": [
                {"text": "Example", "url": "https://example.com", "confidence": "high"}
            ],
            "transcript": {
                "language": "en",
                "confidence": "high",
                "segments": [
                    {
                        "start_text": "0:00",
                        "start_seconds": 0,
                        "text": "Hello from the visible transcript.",
                        "confidence": "high",
                    }
                ],
            },
            "chapters": [
                {"title": "Intro", "start_text": "0:00", "start_seconds": 0, "confidence": "high"}
            ],
        },
        "warnings": [],
    }
    if extra:
        evidence.update(extra)
    return {"evidence": evidence}


def test_youtube_url_allowlist_accepts_watch_and_short_urls() -> None:
    assert app.is_supported_youtube_video_url("https://www.youtube.com/watch?v=abc123")
    assert app.is_supported_youtube_video_url("https://youtube.com/watch?v=abc123")
    assert app.is_supported_youtube_video_url("https://m.youtube.com/watch?v=abc123")
    assert app.is_supported_youtube_video_url("https://youtu.be/abc123")


def test_youtube_url_allowlist_rejects_unsupported_urls() -> None:
    rejected = [
        "https://www.tiktok.com/@user/video/123",
        "https://www.instagram.com/reel/abc123/",
        "https://www.reddit.com/r/videos/comments/abc123/example/",
        "https://example.com/watch?v=abc123",
        "https://www.youtube.com/playlist?list=PL123",
        "https://www.youtube.com/watch?v=abc123&list=PL123",
        "https://www.youtube.com/@channel",
        "https://www.youtube.com/channel/UC123",
        "https://www.youtube.com/shorts/abc123",
        "http://www.youtube.com/watch?v=abc123",
    ]
    for url in rejected:
        assert not app.is_supported_youtube_video_url(url)


def test_registry_returns_youtube_extractor_for_valid_url() -> None:
    extractor = get_extractor("https://www.youtube.com/watch?v=abc123")
    assert isinstance(extractor, YouTubeExtractor)


def test_registry_returns_none_for_unsupported_url() -> None:
    assert get_extractor("https://example.com/watch?v=abc123") is None


def test_caption_source_provenance_is_explicit() -> None:
    captions = {"en": [{"ext": "vtt", "url": "https://example.com/native.vtt"}]}
    automatic = {"en": [{"ext": "vtt", "url": "https://example.com/auto.vtt"}]}

    assert app.choose_caption(captions, "native")["source"] == "native"
    assert app.choose_caption(automatic, "automatic")["source"] == "automatic"


def test_supported_non_vtt_tracks_are_selected() -> None:
    captions = {"en": [{"ext": "srv3", "url": "https://example.com/caption.srv3"}]}
    assert app.choose_caption(captions, "native") == {
        "ext": "srv3",
        "language": "en",
        "source": "native",
        "url": "https://example.com/caption.srv3",
    }


def test_unsupported_caption_tracks_return_warning() -> None:
    artifact, warnings = app.extract_caption_artifact(
        "unused",
        {"subtitles": {"en": [{"ext": "unsupported", "url": "https://example.com/caption.bin"}]}},
    )

    assert artifact is None
    assert warnings[0]["code"] == "NO_SUPPORTED_CAPTIONS"


def test_json3_caption_parser_extracts_full_segments() -> None:
    raw = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 1200, "segs": [{"utf8": "Hello "}, {"utf8": "world"}]},
            {"tStartMs": 1200, "dDurationMs": 800, "segs": [{"utf8": "Second segment"}]},
        ]
    }

    segments = parse_caption_text(app.json.dumps(raw), "json3")

    assert segments == [
        {"start": "00:00:00.000", "end": "00:00:01.200", "text": "Hello world"},
        {"start": "00:00:01.200", "end": "00:00:02.000", "text": "Second segment"},
    ]


def test_srv3_caption_parser_extracts_segments() -> None:
    segments = parse_caption_text(
        '<transcript><text start="0" dur="1.5">Hello &amp;amp; welcome</text></transcript>',
        "srv3",
    )

    assert segments == [
        {"start": "00:00:00.000", "end": "00:00:01.500", "text": "Hello & welcome"}
    ]


def test_empty_transcript_is_invalid() -> None:
    warning = app.validate_transcript(app.parse_vtt("WEBVTT\n\n"))
    assert warning is not None
    assert warning["code"] == "EMPTY_TRANSCRIPT"


def test_transcript_normalization_preserves_raw_and_dedupes_adjacent_fragments() -> None:
    raw = [
        {"start": "00:00:00.000", "end": "00:00:01.000", "text": "So um"},
        {"start": "00:00:01.000", "end": "00:00:02.000", "text": "AI agents can reduce repetitive support work"},
        {"start": "00:00:02.000", "end": "00:00:03.000", "text": "AI agents can reduce repetitive support work."},
        {"start": "00:00:03.000", "end": "00:00:04.000", "text": "This matters because teams can answer faster."},
    ]

    normalized = normalize_transcript(raw, caption={"source": "automatic"})

    assert len(raw) == 4
    assert [segment["text"] for segment in normalized["segments"]] == [
        "AI agents can reduce repetitive support work",
        "This matters because teams can answer faster.",
    ]
    quality = normalized["extraction_quality"]
    assert quality["raw_segment_count"] == 4
    assert quality["clean_segment_count"] == 2
    assert quality["deduplicated_segment_count"] == 1
    assert quality["removed_filler_segment_count"] == 1
    assert quality["automatic_captions"] is True


def v2_preanalysis_fixture() -> dict:
    return {
        "evidence": {
            "keyClaims": [
                {"id": "claim-1", "text": "The tool reduces report creation time because it automates formatting.", "start": "00:00:10.000", "end": "00:00:15.000", "strength": 4},
                {"id": "claim-2", "text": "The trace dashboard shows each tool call clearly.", "start": "00:00:30.000", "end": "00:00:35.000", "strength": 4},
                {"id": "claim-3", "text": "The generated report includes comparison tables.", "start": "00:00:45.000", "end": "00:00:50.000", "strength": 3},
            ],
            "keySegments": [
                {"id": "segment-1", "text": "Open the repo and run the demo command.", "start": "00:00:08.000", "end": "00:00:18.000", "score": 6},
                {"id": "segment-2", "text": "The OpenAI traces dashboard shows the tool calls.", "start": "00:00:28.000", "end": "00:00:38.000", "score": 5},
            ],
            "repeatedConcepts": ["report", "traces"],
            "proceduralSteps": ["Open the repo and run the demo command."],
        },
        "high_signal_segments": [
            {"id": "segment-1", "text": "Open the repo and run the demo command.", "start": "00:00:08.000", "end": "00:00:18.000", "score": 6}
        ],
        "cta_segments": [],
    }


def v2_transcript_fixture(confidence: str = "high") -> dict:
    return {
        "confidence": confidence,
        "extraction_quality": {
            "confidence": confidence,
            "automatic_captions": confidence != "high",
        },
    }


def test_v2_validation_marks_invalid_evidence_refs() -> None:
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "Strong evidence.",
            "supportingSignals": [{"type": "claim", "ref": "claim-missing", "reason": "bad ref"}],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert validated["validation"]["valid"] is False
    assert "dangling_supporting_signal_ref:claim-missing" in validated["validation"]["issues"]
    refs = {signal["ref"] for signal in validated["verdict"]["supportingSignals"]}
    assert refs <= {"claim-1", "claim-2", "claim-3", "segment-1", "segment-2"}


def test_model_output_cache_key_changes_with_model_prompt_and_transcript() -> None:
    metadata = {"id": "video-1", "title": "Demo"}
    transcript = {"segments": [{"start": "00:00:01.000", "text": "one"}], "confidence": "high"}
    route = initial_route("standard")

    base_key = model_output_cache_key(metadata=metadata, transcript=transcript, route=route)
    changed_transcript_key = model_output_cache_key(
        metadata=metadata,
        transcript={"segments": [{"start": "00:00:01.000", "text": "two"}], "confidence": "high"},
        route=route,
    )
    changed_route_key = model_output_cache_key(
        metadata=metadata,
        transcript=transcript,
        route=escalation_route("standard"),
    )

    assert base_key != changed_transcript_key
    assert base_key != changed_route_key


def test_compact_evidence_packet_caps_default_prompt_input() -> None:
    preanalysis = v2_preanalysis_fixture()
    preanalysis["evidence"]["keySegments"] = [
        {"id": f"segment-{index}", "text": f"Segment {index}", "start": "00:00:01.000", "end": "00:00:02.000", "score": 5}
        for index in range(30)
    ]
    preanalysis["chunks"] = [{"title": "chunk", "text": "full transcript chunk"}]

    packet = compact_evidence_packet(
        {"id": "video-1", "title": "Demo"},
        v2_transcript_fixture(),
        preanalysis,
        "standard",
    )

    assert packet["packet_version"] == "video-intelligence-evidence-v1"
    assert len(packet["evidence"]["keySegments"]) == 20
    assert "targetedTranscriptChunks" not in packet


def test_escalation_denied_for_poor_transcript_even_when_deep_requested() -> None:
    analysis = {"validation": {"valid": False, "issues": ["dangling_supporting_signal_ref:missing"]}}

    escalate, reason = should_escalate(
        mode="deep",
        analysis=analysis,
        transcript=v2_transcript_fixture(confidence="low"),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert escalate is False
    assert reason is None


def test_escalation_allowed_for_invalid_refs_with_strong_evidence() -> None:
    analysis = {"validation": {"valid": False, "issues": ["dangling_supporting_signal_ref:missing"]}}

    escalate, reason = should_escalate(
        mode="standard",
        analysis=analysis,
        transcript=v2_transcript_fixture(confidence="high"),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert escalate is True
    assert reason == "validation_invalid"


def test_v2_low_evidence_forces_low_confidence_and_conservative_verdict() -> None:
    preanalysis = {
        "evidence": {
            "keyClaims": [{"id": "claim-1", "text": "A weak claim exists.", "start": "00:00:01.000", "end": "00:00:02.000", "strength": 1}],
            "keySegments": [{"id": "segment-1", "text": "Some context.", "start": "00:00:01.000", "end": "00:00:04.000", "score": 2}],
            "repeatedConcepts": ["context"],
            "proceduralSteps": [],
        }
    }
    analysis = {
        "verdict": {"shouldWatch": True, "reason": "Watch it.", "supportingSignals": [{"ref": "segment-1"}], "confidence": "high", "signalQuality": "high"},
        "learningValue": {"whatYouGet": ["A broad overview."]},
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert validated["verdict"]["shouldWatch"] is False
    assert validated["verdict"]["confidence"] == "low"
    assert validated["verdict"]["signalQuality"] == "low"
    assert validated["learningValue"]["confidence"] == "low"


def test_v2_replication_steps_never_appear_without_procedural_evidence() -> None:
    preanalysis = v2_preanalysis_fixture()
    preanalysis["evidence"]["proceduralSteps"] = []
    analysis = {
        "verdict": {"supportingSignals": [{"ref": "claim-1"}]},
        "replication": {"steps": ["Invent a setup step."], "confidence": "high"},
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert validated["replication"]["steps"] == []
    assert validated["replication"]["confidence"] == "low"


def test_v2_time_segments_must_align_with_evidence() -> None:
    analysis = {
        "verdict": {"supportingSignals": [{"ref": "claim-1"}]},
        "timeBreakdown": {
            "mustWatch": [
                {"start": "00:00:09.000", "end": "00:00:12.000", "reason": "overlaps evidence"},
                {"start": "00:05:00.000", "end": "00:05:10.000", "reason": "not grounded"},
            ],
            "skippable": [{"start": "00:00:29.000", "end": "00:00:31.000", "reason": "overlaps claim"}],
        },
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert validated["timeBreakdown"]["mustWatch"] == [
        {"start": "00:00:09.000", "end": "00:00:12.000", "reason": "overlaps evidence"}
    ]
    assert len(validated["timeBreakdown"]["skippable"]) == 1
    assert any(issue.startswith("mustWatch_range_not_grounded") for issue in validated["validation"]["issues"])


def test_v2_output_caps_and_cross_section_deduplication() -> None:
    repeated = "The trace dashboard shows each tool call clearly."
    analysis = {
        "verdict": {
            "reason": repeated,
            "supportingSignals": [
                {"ref": "claim-1"}, {"ref": "claim-2"}, {"ref": "claim-3"},
                {"ref": "segment-1"}, {"ref": "segment-2"}, {"ref": "segment-1"},
            ],
        },
        "learningValue": {"whatYouGet": [repeated, "Unique learning", "Unique learning", "A", "B", "C", "D"]},
        "replication": {"steps": ["Open the repo and run the demo command.", "Open the repo and run the demo command."]},
        "credibility": {
            "claimsToTrust": [repeated, "Trust one", "Trust one", "Trust two", "Trust three", "Trust four", "Trust five", "Trust six"],
            "claimsToBeCarefulWith": ["Careful"] * 8,
        },
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert len(validated["verdict"]["supportingSignals"]) <= 5
    assert len(validated["learningValue"]["whatYouGet"]) <= 6
    assert repeated not in validated["learningValue"]["whatYouGet"]
    assert len(validated["replication"]["steps"]) == 1
    assert len(validated["credibility"]["claimsToTrust"]) <= 6
    assert len(validated["credibility"]["claimsToBeCarefulWith"]) <= 6


def test_v2_validation_catches_invalid_claim_outputs() -> None:
    analysis = {
        "verdict": {"supportingSignals": [{"ref": "claim-1"}]},
        "claims": [
            {"claim": "Valid", "evidence": "claim-1"},
            {"claim": "Invalid", "evidence": "claim-404"},
        ],
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert validated["claims"] == [{"claim": "Valid", "evidence": "claim-1"}]
    assert "claim_output_unresolved_evidence:claim-404" in validated["validation"]["issues"]


def test_v2_verdict_reason_must_tie_to_supporting_evidence() -> None:
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "Strong evidence.",
            "supportingSignals": [{"ref": "claim-1", "reason": "The tool reduces report creation time."}],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert "verdict_reason_not_tied_to_evidence" in validated["validation"]["issues"]
    assert validated["verdict"]["confidence"] == "low"
    assert validated["verdict"]["reason"].startswith("Watch for ")
    assert "report creation" in validated["verdict"]["reason"]


def test_v2_low_evidence_coverage_reduces_confidence() -> None:
    preanalysis = v2_preanalysis_fixture()
    preanalysis["evidence"]["keyClaims"].extend([
        {"id": "claim-4", "text": "Reports include benchmark context.", "start": "00:01:00.000", "end": "00:01:05.000", "strength": 3},
        {"id": "claim-5", "text": "Reports include source citations.", "start": "00:01:10.000", "end": "00:01:15.000", "strength": 3},
        {"id": "claim-6", "text": "Reports include risk notes.", "start": "00:01:20.000", "end": "00:01:25.000", "strength": 3},
    ])
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "The tool reduces report creation time because it automates formatting.",
            "supportingSignals": [{"ref": "claim-1"}],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert validated["validation"]["evidenceCoverage"]["coverage"] < 0.25
    assert "limited_evidence_coverage" in validated["validation"]["issues"]
    assert validated["verdict"]["confidence"] in {"low", "medium"}
    assert "limited evidence coverage" in validated["uncertainty"]["reasons"]


def test_v2_broad_video_selected_top_refs_avoid_coverage_downgrade() -> None:
    key_claims = [
        {
            "id": f"claim-{index}",
            "text": f"The report workflow improves analyst output {index} because it keeps supporting detail.",
            "start": f"00:00:{index:02d}.000",
            "end": f"00:00:{index + 1:02d}.000",
            "strength": 5 if index <= 6 else 2,
        }
        for index in range(1, 16)
    ]
    key_segments = [
        {
            "id": f"segment-{index}",
            "text": f"High value report workflow segment {index}.",
            "start": f"00:01:{index:02d}.000",
            "end": f"00:01:{index + 1:02d}.000",
            "score": 5 if index <= 6 else 2,
        }
        for index in range(1, 16)
    ]
    preanalysis = {
        "evidence": {
            "keyClaims": key_claims,
            "keySegments": key_segments,
            "repeatedConcepts": ["report", "workflow"],
            "proceduralSteps": [],
        }
    }
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "The report workflow improves analyst output because it keeps supporting detail.",
            "supportingSignals": [
                {"ref": "claim-1"},
                {"ref": "claim-2"},
                {"ref": "claim-3"},
                {"ref": "segment-1"},
                {"ref": "segment-2"},
                {"ref": "segment-3"},
            ],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Broad Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert len(validated["verdict"]["supportingSignals"]) == 5
    assert validated["validation"]["evidenceCoverage"]["totalAvailableSignals"] == 10
    assert validated["validation"]["evidenceCoverage"]["coverage"] >= 0.25
    assert "limited_evidence_coverage" not in validated["validation"]["issues"]
    assert validated["verdict"]["confidence"] == "high"


def test_v2_verdict_reason_uses_decision_format() -> None:
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "The tool reduces report creation time because it automates formatting.",
            "supportingSignals": [{"ref": "claim-1"}, {"ref": "segment-1"}],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    reason = validated["verdict"]["reason"]
    assert reason.startswith(("Watch for ", "Skip if ", "Watch only for "))
    assert "Skip if" in reason
    assert len(reason.split(".")) <= 3


def test_v2_broad_signal_quality_replaces_low_for_many_broad_signals() -> None:
    preanalysis = v2_preanalysis_fixture()
    preanalysis["evidence"]["keyClaims"] = [
        {
            "id": f"claim-{index}",
            "text": f"The workflow improves report quality {index}.",
            "start": f"00:00:{index:02d}.000",
            "end": f"00:00:{index + 1:02d}.000",
            "strength": 4,
        }
        for index in range(1, 8)
    ]
    preanalysis["evidence"]["keySegments"] = [
        {
            "id": f"segment-{index}",
            "text": f"Broad report workflow discussion {index}.",
            "start": f"00:01:{index:02d}.000",
            "end": f"00:01:{index + 1:02d}.000",
            "score": 5,
        }
        for index in range(1, 24)
    ]
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "The workflow improves report quality.",
            "supportingSignals": [{"ref": "claim-1"}],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Broad Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert "limited_evidence_coverage" in validated["validation"]["issues"]
    assert validated["verdict"]["signalQuality"] == "broad"


def test_v2_sparse_procedural_steps_are_retained_with_low_confidence() -> None:
    preanalysis = v2_preanalysis_fixture()
    preanalysis["evidence"]["proceduralSteps"] = ["Open the repo and run the demo command."]
    analysis = {
        "verdict": {"supportingSignals": [{"ref": "claim-1"}]},
        "replication": {"steps": ["Open the repo and run the demo command."], "confidence": "high"},
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert validated["replication"]["steps"] == ["Open the repo and run the demo command."]
    assert validated["replication"]["confidence"] == "low"
    assert validated["replication"]["difficulty"] == "partial"


def test_v2_claim_contradictions_trigger_downgrade() -> None:
    preanalysis = v2_preanalysis_fixture()
    preanalysis["evidence"]["keyClaims"] = [
        {"id": "claim-1", "text": "The report tool can improve forecast accuracy.", "start": "00:00:10.000", "end": "00:00:15.000", "strength": 4},
        {"id": "claim-2", "text": "The report tool cannot improve forecast accuracy.", "start": "00:00:20.000", "end": "00:00:25.000", "strength": 4},
        {"id": "claim-3", "text": "The trace dashboard shows each tool call clearly.", "start": "00:00:30.000", "end": "00:00:35.000", "strength": 4},
    ]
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "The report tool can improve forecast accuracy.",
            "supportingSignals": [{"ref": "claim-1"}, {"ref": "claim-2"}, {"ref": "claim-3"}],
            "confidence": "high",
            "signalQuality": "high",
        }
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    assert "claim_contradiction_detected" in validated["validation"]["issues"]
    assert validated["verdict"]["confidence"] == "low"
    assert any("Potential contradiction" in item for item in validated["credibility"]["claimsToBeCarefulWith"])
    assert validated["uncertainty"]["severity"] == "high"


def test_v2_high_confidence_requires_sufficient_claims_and_segments() -> None:
    analysis = {
        "verdict": {
            "shouldWatch": True,
            "reason": "The tool reduces report creation time because it automates formatting.",
            "supportingSignals": [{"ref": "claim-1"}, {"ref": "segment-1"}],
            "confidence": "high",
            "signalQuality": "high",
        },
        "learningValue": {"confidence": "high"},
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert validated["verdict"]["confidence"] == "medium"
    assert validated["verdict"]["signalQuality"] == "medium"
    assert validated["learningValue"]["confidence"] == "medium"


def test_v2_uncertainty_severity_uses_issue_weight() -> None:
    validated = app.validate_video_intelligence_v2(
        {"verdict": {"supportingSignals": [{"ref": "claim-1"}]}},
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture("medium"),
        preanalysis=v2_preanalysis_fixture(),
    )

    assert validated["uncertainty"]["severity"] == "medium"

    low_evidence = {
        "evidence": {
            "keyClaims": [],
            "keySegments": [],
            "repeatedConcepts": [],
            "proceduralSteps": [],
        }
    }
    weak = app.validate_video_intelligence_v2(
        {"verdict": {"supportingSignals": []}},
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=low_evidence,
    )

    assert weak["uncertainty"]["severity"] == "high"


def test_v2_negative_decision_gaps_are_specific_and_grounded() -> None:
    preanalysis = {
        "evidence": {
            "keyClaims": [{"id": "claim-1", "text": "A weak claim exists.", "start": "00:00:01.000", "end": "00:00:02.000", "strength": 1}],
            "keySegments": [{"id": "segment-1", "text": "Some context.", "start": "00:00:01.000", "end": "00:00:04.000", "score": 2}],
            "repeatedConcepts": ["context"],
            "proceduralSteps": [],
        }
    }
    analysis = {
        "verdict": {"shouldWatch": False, "reason": "No.", "supportingSignals": [{"ref": "segment-1"}]},
        "learningValue": {"whatYouDontGet": ["Limited"]},
    }

    validated = app.validate_video_intelligence_v2(
        analysis,
        metadata={"title": "Demo"},
        transcript=v2_transcript_fixture(),
        preanalysis=preanalysis,
    )

    gaps = validated["learningValue"]["whatYouDontGet"]
    assert all(len(app.meaningful_terms(gap)) >= 3 for gap in gaps)
    assert any("Only 1 timestamped claims" in gap for gap in gaps)
    assert any("No transcript-grounded procedural steps" in gap for gap in gaps)


def test_extract_video_writes_raw_metadata(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "uploader": "Creator",
            "duration": 12,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {"en": [{"ext": "vtt", "url": "https://example.com/caption.vtt"}]},
            "automatic_captions": {},
            "non_json_value": {1, 2},
        },
    )
    monkeypatch.setattr(
        app,
        "download_caption",
        lambda _url: "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello useful transcript\n",
    )

    job = app.JobRecord(
        id="job-1",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    raw_path = tmp_path / job.id / "raw_metadata.json"
    assert raw_path.exists()
    assert sorted(app.read_json(raw_path)["non_json_value"]) == [1, 2]
    saved = app.load_job(job.id)
    assert saved.status == "indexed"
    assert any(item["path"].endswith("raw_metadata.json") for item in saved.artifacts)


def test_extract_video_writes_result_json_for_complete_extraction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path)
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "description": "A useful example. https://example.com",
            "uploader": "Uploader",
            "channel": "Channel",
            "channel_id": "UC123",
            "channel_url": "https://www.youtube.com/channel/UC123",
            "uploader_id": "@uploader",
            "uploader_url": "https://www.youtube.com/@uploader",
            "duration": 12,
            "view_count": 1000,
            "like_count": 25,
            "comment_count": 3,
            "upload_date": "20260116",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "thumbnail": "https://example.com/fallback.jpg",
            "thumbnails": [
                {"url": "https://example.com/low.jpg", "width": 120, "height": 90},
                {"url": "https://example.com/high.jpg", "width": 1280, "height": 720},
                {"url": "https://example.com/mid.jpg", "width": 640, "height": 360},
            ],
            "tags": ["demo"],
            "categories": ["Education"],
            "chapters": [{"start_time": 0, "end_time": 12, "title": "Intro"}],
            "subtitles": {"en": [{"ext": "vtt", "url": "https://example.com/caption.vtt"}]},
            "automatic_captions": {},
        },
    )
    monkeypatch.setattr(
        app,
        "download_caption",
        lambda _url: "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello useful transcript\n",
    )

    job = app.JobRecord(
        id="job-complete",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(tmp_path / job.id / "result.json")
    saved = app.load_job(job.id)
    assert result["status"] == "complete"
    assert result["search_session_id"] is None
    assert result["discovery_query"] is None
    assert result["discovery_source"] is None
    assert result["selected_candidate"] is None
    assert result["platform"] == "youtube"
    assert result["source_type"] == "video"
    assert result["source_id"] == "abc123"
    assert result["author"]["name"] == "Uploader"
    assert result["author"]["channel_id"] == "UC123"
    assert result["thumbnails"][0]["url"] == "https://example.com/high.jpg"
    assert result["engagement"] == {"views": 1000, "likes": 25, "comments": 3}
    assert result["transcript"]["available"] is True
    assert result["transcript"]["segment_count"] == 1
    assert result["sections"][0]["source"] == "youtube_chapters"
    assert result["signals"]["top_terms"]
    assert result["signals"]["candidate_claims"] == []
    assert result["signals"]["links"] == ["https://example.com"]
    assert all(warning["severity"] != "error" for warning in result["warnings"])
    assert {"name": "result.json", "kind": "object"} in result["artifacts"]
    assert any(item["path"].endswith("result.json") for item in saved.artifacts)
    assert (app.job_dir(job.id) / "analysis.json").exists()
    analysis = app.read_json(app.job_dir(job.id) / "analysis.json")
    assert analysis["routing"]["analysis_mode"] == "standard"
    assert any(item["path"].endswith("analysis.json") for item in app.load_job(job.id).artifacts)


def test_extract_video_writes_result_json_for_partial_extraction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path)
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "uploader": "Creator",
            "duration": 12,
            "view_count": 10,
            "like_count": 1,
            "comment_count": 0,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )

    job = app.JobRecord(
        id="job-partial",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(tmp_path / job.id / "result.json")
    saved = app.load_job(job.id)
    assert saved.status == "partial"
    assert result["status"] == "partial"
    assert result["source_id"] == "abc123"
    assert result["author"]["name"] == "Creator"
    assert result["engagement"] == {"views": 10, "likes": 1, "comments": 0}
    assert result["transcript"]["available"] is False
    assert result["transcript"]["segment_count"] == 0
    assert result["sections"] == []
    assert result["signals"]["stats"] == {}
    assert result["extraction_mode"] == "yt_dlp"
    assert len(result["evidence_sources"]) == 1
    assert result["evidence_sources"][0]["source"] == "yt_dlp"
    assert result["evidence_sources"][0]["status"] == "partial"
    assert result["field_provenance"]["title"] == "yt_dlp"
    assert result["merge_discrepancies"] == []
    assert result["warnings"][0]["code"] == "NO_CAPTIONS"
    assert {"name": "metadata.json", "kind": "metadata"} in result["artifacts"]
    assert not (app.job_dir(job.id) / "session_evidence.json").exists()
    assert any(item["path"].endswith("result.json") for item in saved.artifacts)
    assert not (app.job_dir(job.id) / "analysis.json").exists()


def test_extraction_attaches_matching_session_evidence_and_preserves_yt_dlp_fields(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "yt-dlp title",
            "description": "yt-dlp description",
            "uploader": "yt-dlp channel",
            "duration": 12,
            "duration_string": "0:12",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    payload = session_evidence_payload()
    payload["evidence"]["watch"]["title"]["value"] = "browser title"
    payload["evidence"]["watch"]["description_text"]["value"] = "browser description"
    client = TestClient(app.app)
    evidence_response = client.post("/api/session-evidence", json=payload)
    assert evidence_response.status_code == 200
    job = app.JobRecord(
        id="job-session-evidence",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    saved = app.load_job(job.id)
    assert (app.job_dir(job.id) / "session_evidence.json").exists()
    assert result["extraction_mode"] == "hybrid"
    assert result["title"] == "yt-dlp title"
    assert result["description"] == "yt-dlp description"
    assert result["field_provenance"]["title"] == "yt_dlp"
    assert result["merge_discrepancies"][0]["field"] == "title"
    assert result["merge_discrepancies"][0]["browser_value"] == "browser title"
    assert {"name": "session_evidence.json", "kind": "evidence"} in result["artifacts"]
    assert any(item["path"].endswith("session_evidence.json") for item in saved.artifacts)
    assert saved.evidence_sources[0]["source"] == "yt_dlp"
    assert saved.evidence_sources[1]["source"] == "browser_extension"


def test_extraction_fills_missing_fields_from_fresh_session_evidence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "",
            "duration": 12,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    payload = session_evidence_payload()
    payload["evidence"]["watch"]["title"]["value"] = "browser title"
    payload["evidence"]["watch"]["description_text"]["value"] = "browser description"
    payload["evidence"]["watch"]["channel_name"]["value"] = "browser channel"
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=payload).status_code == 200
    job = app.JobRecord(
        id="job-fill",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert result["title"] == "browser title"
    assert result["description"] == "browser description"
    assert result["author"]["name"] == "browser channel"
    assert result["field_provenance"]["title"] == "browser_extension"
    assert result["field_provenance"]["description"] == "browser_extension"
    assert result["merge_discrepancies"] == []


def test_extraction_does_not_fill_from_stale_session_evidence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "",
            "duration": 12,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    stale_at = (
        app.datetime.now(app.timezone.utc)
        - timedelta(seconds=app.SESSION_EVIDENCE_STALE_SECONDS + 10)
    ).isoformat()
    payload = session_evidence_payload(collected_at=stale_at)
    payload["evidence"]["watch"]["title"]["value"] = "stale browser title"
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=payload).status_code == 200
    job = app.JobRecord(
        id="job-stale-session",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert result["title"] == "Untitled video"
    assert result["field_provenance"]["title"] == "yt_dlp"
    assert any(warning["code"] == "SESSION_EVIDENCE_STALE" for warning in result["warnings"])


def test_extraction_ignores_session_evidence_for_different_video(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=session_evidence_payload(video_id="def456")).status_code == 200
    job = app.JobRecord(
        id="job-session-mismatch",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    saved = app.load_job(job.id)
    assert result["extraction_mode"] == "yt_dlp"
    assert len(result["evidence_sources"]) == 1
    assert result["evidence_sources"][0]["source"] == "yt_dlp"
    assert not (app.job_dir(job.id) / "session_evidence.json").exists()
    assert not any(item["path"].endswith("session_evidence.json") for item in saved.artifacts)


def test_extraction_fills_links_transcript_and_chapters_from_session_evidence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    payload = session_evidence_payload()
    payload["evidence"]["watch"]["transcript"]["segments"].append({
        "start_text": "0:05",
        "start_seconds": 5,
        "text": "Second visible transcript line.",
        "confidence": "high",
    })
    payload["evidence"]["watch"]["chapters"].append({
        "title": "Details",
        "start_text": "0:05",
        "start_seconds": 5,
        "confidence": "high",
    })
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=payload).status_code == 200
    job = app.JobRecord(
        id="job-session-rich",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert result["extraction_mode"] == "hybrid"
    assert result["signals"]["links"] == ["https://example.com"]
    assert result["transcript"]["available"] is True
    assert result["transcript"]["format"] == "session_evidence"
    assert result["transcript"]["segment_count"] == 2
    assert result["sections"][0]["source"] == "session_evidence_chapters"
    assert result["field_provenance"]["signals.links"] == "browser_extension"
    assert result["field_provenance"]["transcript.segments"] == "browser_extension"
    assert result["field_provenance"]["sections"] == "browser_extension"


def test_stale_session_evidence_is_attached_but_not_used_for_views(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "view_count": 10,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    stale_at = (
        app.datetime.now(app.timezone.utc)
        - timedelta(seconds=app.SESSION_EVIDENCE_STALE_SECONDS + 10)
    ).isoformat()
    payload = session_evidence_payload(collected_at=stale_at)
    payload["evidence"]["watch"]["view_count_text"] = {"value": "999 views", "confidence": "medium"}
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=payload).status_code == 200
    job = app.JobRecord(
        id="job-stale-views",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert (app.job_dir(job.id) / "session_evidence.json").exists()
    assert result["extraction_mode"] == "hybrid"
    assert result["engagement"]["views"] == 10
    assert result["field_provenance"]["engagement.views"] == "yt_dlp"
    assert any(warning["code"] == "SESSION_EVIDENCE_STALE" for warning in result["warnings"])


def test_session_evidence_job_artifact_contains_only_sanitized_evidence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=session_evidence_payload()).status_code == 200
    job = app.JobRecord(
        id="job-session-artifact-safety",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    attached = app.read_json(app.job_dir(job.id) / "session_evidence.json")
    app.assert_no_forbidden_session_evidence_keys(attached)
    serialized = app.json.dumps(attached).lower()
    assert "cookie" not in serialized
    assert "authorization" not in serialized


def test_unsafe_stored_session_evidence_is_not_attached_to_job(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    unsafe_evidence = session_evidence_payload()["evidence"]
    unsafe_evidence.update({
        "integrity": "validated",
        "freshness": {"evidence_age_seconds": 1, "is_stale": False, "stale_after_seconds": 900},
        "cookies": "secret",
    })
    app.write_json(app.session_evidence_file("unsafe-evidence"), unsafe_evidence)
    job = app.JobRecord(
        id="job-unsafe-session-artifact",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert result["extraction_mode"] == "yt_dlp"
    assert not (app.job_dir(job.id) / "session_evidence.json").exists()
    assert len(result["evidence_sources"]) == 1
    assert result["evidence_sources"][0]["source"] == "yt_dlp"


def test_invalid_stored_session_evidence_schema_is_not_attached_to_job(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    invalid_evidence = session_evidence_payload()["evidence"]
    invalid_evidence.update({
        "integrity": "validated",
        "freshness": {"evidence_age_seconds": 1, "is_stale": False, "stale_after_seconds": 900},
        "dedupe_key": "dedupe",
    })
    invalid_evidence.pop("capabilities")
    app.write_json(app.session_evidence_file("invalid-schema"), invalid_evidence)
    job = app.JobRecord(
        id="job-invalid-session-schema",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert result["extraction_mode"] == "yt_dlp"
    assert not (app.job_dir(job.id) / "session_evidence.json").exists()
    assert result["evidence_sources"][0]["source"] == "yt_dlp"


def test_malformed_stored_session_evidence_file_is_skipped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    malformed_path = app.session_evidence_file("malformed")
    malformed_path.parent.mkdir(parents=True, exist_ok=True)
    malformed_path.write_text("{not-json", encoding="utf-8")
    job = app.JobRecord(
        id="job-malformed-session",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    assert result["extraction_mode"] == "yt_dlp"
    assert not (app.job_dir(job.id) / "session_evidence.json").exists()


def test_artifact_route_serves_result_and_existing_artifacts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path)
    job = app.JobRecord(
        id="job-artifacts",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="indexed",
        progress=100,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)
    app.write_json(tmp_path / job.id / "metadata.json", {"id": "abc123"})
    app.write_json(tmp_path / job.id / "result.json", {"id": "extraction:job-artifacts"})

    client = TestClient(app.app)

    assert client.get(f"/api/artifacts/{job.id}/result.json").json()["id"] == "extraction:job-artifacts"
    assert client.get(f"/api/artifacts/{job.id}/metadata.json").json()["id"] == "abc123"


def test_search_videos_returns_minimal_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "SEARCHES_DIR", tmp_path)
    monkeypatch.setattr(
        app,
        "search_youtube",
        lambda query: {
            "entries": [
                {
                    "id": "abc123",
                    "title": f"{query} overview",
                    "url": "abc123",
                    "channel": "Example Channel",
                    "thumbnail": "https://example.com/thumb.jpg",
                    "duration": 125.0,
                    "duration_string": "2:05",
                    "upload_date": "20260425",
                    "timestamp": 1777075200,
                    "view_count": 31000,
                }
            ]
        },
    )
    client = TestClient(app.app)

    response = client.post("/api/search", json={"query": "AI agents 2026"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["search_id"]
    assert payload["query"] == "AI agents 2026"
    assert payload["source"] == "youtube_search"
    assert payload["candidates"] == [
        {
            "title": "AI agents 2026 overview",
            "url": "https://www.youtube.com/watch?v=abc123",
            "channel": "Example Channel",
            "thumbnail": "https://example.com/thumb.jpg",
            "duration": "2:05",
            "duration_string": "2:05",
            "platform": "youtube",
            "upload_date": "20260425",
            "timestamp": 1777075200,
            "view_count": 31000,
        }
    ]
    saved = app.read_json(tmp_path / payload["search_id"] / "search.json")
    assert saved["query"] == "AI agents 2026"
    assert saved["source"] == "youtube_search"
    assert saved["candidates"] == payload["candidates"]
    assert saved["selected_candidate_url"] is None
    assert saved["selected_job_id"] is None
    assert saved["selected_job_ids"] == []


def test_search_videos_sorts_newest_results_first(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "SEARCHES_DIR", tmp_path)
    monkeypatch.setattr(
        app,
        "search_youtube",
        lambda _query: {
            "entries": [
                {
                    "id": "older",
                    "title": "Older result",
                    "url": "older",
                    "channel": "Example Channel",
                    "timestamp": 1753747200,
                },
                {
                    "id": "undated",
                    "title": "Undated result",
                    "url": "undated",
                    "channel": "Example Channel",
                },
                {
                    "id": "newer",
                    "title": "Newer result",
                    "url": "newer",
                    "channel": "Example Channel",
                    "timestamp": 1774742400,
                },
            ]
        },
    )
    client = TestClient(app.app)

    response = client.post("/api/search", json={"query": "AI agents 2026"})

    assert response.status_code == 200
    assert [item["title"] for item in response.json()["candidates"]] == [
        "Newer result",
        "Older result",
        "Undated result",
    ]


def test_search_videos_empty_query_returns_empty_list() -> None:
    client = TestClient(app.app)

    response = client.post("/api/search", json={"query": "   "})

    assert response.status_code == 200
    assert response.json() == {
        "search_id": None,
        "query": "",
        "source": "youtube_search",
        "candidates": [],
    }


def test_search_videos_returns_structured_error_on_failure(monkeypatch) -> None:
    def fail_search(_query: str) -> dict:
        raise RuntimeError("network unavailable")

    monkeypatch.setattr(app, "search_youtube", fail_search)
    client = TestClient(app.app)

    response = client.post("/api/search", json={"query": "AI agents 2026"})

    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "SEARCH_FAILED"
    assert response.json()["detail"]["message"] == "yt-dlp search failed"


def test_account_search_returns_account_candidates(monkeypatch) -> None:
    fetched_urls = []

    def fake_fetch(url: str) -> dict:
        fetched_urls.append(url)
        return {
            "id": "UC123",
            "channel": "Example Channel",
            "channel_id": "UC123",
            "webpage_url": url,
            "entries": [
                {
                    "id": "abc123",
                    "title": "Recent upload",
                    "url": "abc123",
                    "channel": "Example Channel",
                    "thumbnail": "https://example.com/thumb.jpg",
                    "duration": 125,
                    "upload_date": "20260425",
                    "timestamp": 1777075200,
                    "view_count": 31000,
                },
                {
                    "title": "Example Channel - Shorts",
                    "url": "https://www.youtube.com/@example/shorts",
                },
            ],
        }

    monkeypatch.setattr(
        app,
        "fetch_youtube_account",
        fake_fetch,
    )
    client = TestClient(app.app)

    response = client.post("/api/account-search", json={"url": "youtube.com/@example"})

    assert response.status_code == 200
    payload = response.json()
    assert fetched_urls == ["https://youtube.com/@example/videos"]
    assert payload["account_id"] == "UC123"
    assert payload["account_name"] == "Example Channel"
    assert payload["account_url"] == "https://youtube.com/@example"
    assert payload["candidates"] == [
        {
            "title": "Recent upload",
            "url": "https://www.youtube.com/watch?v=abc123",
            "channel": "Example Channel",
            "thumbnail": "https://example.com/thumb.jpg",
            "duration": "2:05",
            "duration_string": "2:05",
            "platform": "youtube",
            "upload_date": "20260425",
            "timestamp": 1777075200,
            "view_count": 31000,
        }
    ]


def test_account_search_invalid_url_fails_cleanly() -> None:
    client = TestClient(app.app)

    response = client.post("/api/account-search", json={"url": "https://example.com/@channel"})

    assert response.status_code == 400
    assert response.json()["detail"] == "A public YouTube account URL is required."


def test_account_analysis_valid_url_creates_file(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "run_account_analysis", lambda _analysis_id, _limit: None)
    client = TestClient(app.app)

    response = client.post("/api/account-analysis", json={"url": "youtube.com/@example", "limit": 3})

    assert response.status_code == 200
    payload = response.json()
    assert payload["url"] == "https://youtube.com/@example"
    assert payload["platform"] == "youtube"
    assert payload["status"] == "queued"
    saved = app.read_json(tmp_path / "account_analyses" / payload["id"] / "analysis.json")
    assert saved["id"] == payload["id"]
    assert saved["account"]["handle"] == "@example"


def test_account_analysis_invalid_url_rejected() -> None:
    client = TestClient(app.app)

    response = client.post("/api/account-analysis", json={"url": "https://example.com/@channel"})

    assert response.status_code == 400
    assert response.json()["detail"] == "A public YouTube account URL is required."


def test_account_analysis_limit_max_ten_enforced() -> None:
    client = TestClient(app.app)

    response = client.post("/api/account-analysis", json={"url": "youtube.com/@example", "limit": 11})

    assert response.status_code == 422


def test_collect_account_candidates_stores_expected_fields() -> None:
    info = {
        "entries": [
            {
                "id": "abc123",
                "title": "Recent upload",
                "url": "abc123",
                "channel": "Example Channel",
                "thumbnail": "https://example.com/thumb.jpg",
                "duration": 125,
                "duration_string": "2:05",
                "upload_date": "20260425",
                "timestamp": 1777075200,
                "view_count": 31000,
            },
            {
                "id": "def456",
                "title": "Second upload",
                "url": "def456",
                "duration": 60,
            },
        ]
    }

    candidates = app.collect_account_candidates(info, 1, "Example Channel")

    assert candidates == [
        {
            "title": "Recent upload",
            "url": "https://www.youtube.com/watch?v=abc123",
            "channel": "Example Channel",
            "thumbnail": "https://example.com/thumb.jpg",
            "duration": "2:05",
            "duration_string": "2:05",
            "platform": "youtube",
            "upload_date": "20260425",
            "timestamp": 1777075200,
            "view_count": 31000,
            "duration_seconds": 125,
        }
    ]


def test_collect_account_candidates_preserves_missing_view_count() -> None:
    info = {
        "entries": [
            {
                "id": "def456",
                "title": "Second upload",
                "url": "def456",
                "duration": 60,
            },
        ]
    }

    candidates = app.collect_account_candidates(info, 1, "Example Channel")

    assert candidates[0]["view_count"] is None


def test_account_analysis_jobs_receive_context(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(
        app,
        "fetch_youtube_account",
        lambda _url: {
            "channel": "Example Channel",
            "channel_id": "UC123",
            "webpage_url": "https://www.youtube.com/@example/videos",
            "entries": [
                {
                    "id": "abc123",
                    "title": "Recent upload",
                    "url": "abc123",
                    "channel": "Example Channel",
                    "duration": 125,
                }
            ],
        },
    )

    def fake_extract(job_id: str) -> None:
        app.update_job(job_id, status="indexed", progress=100)
        app.write_json(
            app.job_dir(job_id) / "result.json",
            {
                "title": "Recent upload",
                "status": "complete",
                "timestamps": {"uploaded_at": "2026-04-25"},
                "duration": {"seconds": 125},
                "engagement": {"views": 100},
                "transcript": {"available": True},
                "signals": {"top_terms": [{"term": "demo", "count": 2}], "links": []},
                "warnings": [],
            },
        )

    monkeypatch.setattr(app, "extract_video", fake_extract)
    monkeypatch.setattr(app, "get_analysis_provider", lambda: (_ for _ in ()).throw(app.MissingProviderConfig("missing")))
    analysis = app.AccountAnalysisRecord(
        id="analysis-1",
        url="https://www.youtube.com/@example",
        status="queued",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example Channel", url="https://www.youtube.com/@example", handle="@example"),
    )
    app.save_account_analysis(analysis)

    app.run_account_analysis(analysis.id, 1)

    saved = app.load_account_analysis(analysis.id)
    job = app.load_job(saved.job_ids[0])
    assert job.account_analysis_id == analysis.id
    assert job.discovery_source == "youtube_account_analysis"
    assert job.account_source == app.AccountSource(
        account_name="Example Channel",
        account_url="https://www.youtube.com/@example",
        account_id="UC123",
        account_handle="@example",
    )
    assert job.selected_candidate.title == "Recent upload"
    assert saved.status == "complete"
    assert saved.warnings[0]["code"] == "LLM_NOT_CONFIGURED"


def test_account_metrics_compute_from_mocked_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    analysis = app.AccountAnalysisRecord(
        id="analysis-metrics",
        url="https://www.youtube.com/@example",
        status="analyzing",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
        video_candidates=[{"url": "one"}, {"url": "two"}, {"url": "three"}],
        job_ids=["job-one", "job-two", "job-three"],
    )
    app.save_account_analysis(analysis)
    for job_id, status in [("job-one", "indexed"), ("job-two", "partial"), ("job-three", "failed")]:
        app.save_job(
            app.JobRecord(
                id=job_id,
                url="https://www.youtube.com/watch?v=abc123",
                goal="test",
                status=status,
                progress=100,
                created_at=app.now_iso(),
                updated_at=app.now_iso(),
            )
        )
    app.write_json(
        app.job_dir("job-one") / "result.json",
        {
            "title": "How AI Works?",
            "status": "complete",
            "timestamps": {"uploaded_at": "2026-01-01"},
            "duration": {"seconds": 100},
            "engagement": {"views": 1000},
            "transcript": {"available": True},
            "signals": {"top_terms": [{"term": "agent", "count": 3}], "links": ["https://example.com"]},
            "warnings": [],
        },
    )
    app.write_json(
        app.job_dir("job-two") / "result.json",
        {
            "title": "AI TOOLS Overview",
            "status": "partial",
            "timestamps": {"uploaded_at": "2026-02-01"},
            "duration": {"seconds": 200},
            "engagement": {"views": 3000},
            "transcript": {"available": False},
            "signals": {"top_terms": [{"term": "agent", "count": 2}], "links": ["https://example.com"]},
            "warnings": [{"code": "NO_CAPTIONS"}],
        },
    )

    metrics = app.compute_account_metrics(analysis.id)

    assert metrics["video_count"] == 3
    assert metrics["complete_count"] == 1
    assert metrics["partial_count"] == 1
    assert metrics["failed_count"] == 1
    assert metrics["date_range"] == {"oldest": "2026-01-01", "newest": "2026-02-01"}
    assert metrics["duration"] == {
        "average_seconds": 150.0,
        "shortest_seconds": 100,
        "longest_seconds": 200,
        "duration_count": 2,
    }
    assert metrics["engagement"] == {"average_views": 2000.0, "highest_views": 3000, "lowest_views": 1000, "view_count_count": 2}
    assert metrics["title_patterns"]["uses_questions_count"] == 1
    assert metrics["title_patterns"]["uses_caps_count"] == 1
    assert metrics["content_signals"]["videos_with_transcripts"] == 1
    assert metrics["content_signals"]["common_top_terms"] == [{"term": "agent", "count": 5}]
    assert metrics["content_signals"]["common_links"] == [{"url": "https://example.com", "count": 2}]
    assert metrics["analyzed_videos"] == [
        {"url": "one", "status": "complete", "transcript_available": True, "warning_count": 0},
        {"url": "two", "status": "partial", "transcript_available": False, "warning_count": 1},
        {"url": "three", "status": "failed", "transcript_available": None, "warning_count": 0},
    ]
    assert metrics["provenance_summary"] == {
        "total_videos": 3,
        "videos_with_session_evidence": 0,
        "videos_with_hybrid_result": 0,
        "stale_evidence_count": 0,
        "discrepancy_count": 0,
    }
    assert metrics["warnings_summary"] == [{"code": "NO_CAPTIONS", "count": 1}]


def account_discovery_info() -> dict:
    return {
        "channel": "Example Channel",
        "webpage_url": "https://www.youtube.com/@example/videos",
        "channel_id": "UC123",
        "entries": [
            {
                "id": "abc123",
                "title": "First upload",
                "url": "https://www.youtube.com/watch?v=abc123",
                "duration": 12,
                "channel": "Example Channel",
            },
            {
                "id": "def456",
                "title": "Second upload",
                "url": "https://www.youtube.com/watch?v=def456",
                "duration": 20,
                "channel": "Example Channel",
            },
        ],
    }


def install_account_hybrid_test_stubs(monkeypatch) -> None:
    monkeypatch.setattr(app, "fetch_youtube_account", lambda _url: account_discovery_info())

    def fake_fetch_info(url: str) -> dict:
        video_id = "abc123" if "abc123" in url else "def456"
        if video_id == "abc123":
            return {
                "id": "abc123",
                "title": "",
                "description": "",
                "duration": 12,
                "view_count": 10,
                "webpage_url": "https://www.youtube.com/watch?v=abc123",
                "subtitles": {},
                "automatic_captions": {},
            }
        return {
            "id": "def456",
            "title": "Second yt-dlp title",
            "description": "yt-dlp description https://yt.example/link",
            "duration": 20,
            "view_count": 20,
            "webpage_url": "https://www.youtube.com/watch?v=def456",
            "subtitles": {},
            "automatic_captions": {},
        }

    monkeypatch.setattr(app, "fetch_info", fake_fetch_info)
    monkeypatch.setattr(app, "get_analysis_provider", lambda: (_ for _ in ()).throw(app.MissingProviderConfig("missing")))


def test_account_audit_without_session_evidence_remains_yt_dlp(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    install_account_hybrid_test_stubs(monkeypatch)
    analysis = app.AccountAnalysisRecord(
        id="analysis-no-session",
        url="https://www.youtube.com/@example",
        status="queued",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
    )
    app.save_account_analysis(analysis)

    app.run_account_analysis(analysis.id, 2)

    saved = app.load_account_analysis(analysis.id)
    assert saved.status == "partial"
    assert saved.metrics["provenance_summary"] == {
        "total_videos": 2,
        "videos_with_session_evidence": 0,
        "videos_with_hybrid_result": 0,
        "stale_evidence_count": 0,
        "discrepancy_count": 0,
    }
    assert not any(warning["code"].startswith("SESSION_EVIDENCE") for warning in saved.warnings)
    for job_id in saved.job_ids:
        result = app.read_json(app.job_dir(job_id) / "result.json")
        assert result["extraction_mode"] == "yt_dlp"


def test_account_audit_with_matching_session_evidence_produces_hybrid_job_and_metrics(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    install_account_hybrid_test_stubs(monkeypatch)
    payload = session_evidence_payload(video_id="abc123")
    payload["evidence"]["watch"]["title"]["value"] = "Browser filled title"
    payload["evidence"]["watch"]["description_text"]["value"] = "Browser description https://browser.example/link"
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=payload).status_code == 200
    analysis = app.AccountAnalysisRecord(
        id="analysis-session",
        url="https://www.youtube.com/@example",
        status="queued",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
    )
    app.save_account_analysis(analysis)

    app.run_account_analysis(analysis.id, 2)

    saved = app.load_account_analysis(analysis.id)
    results = [app.read_json(app.job_dir(job_id) / "result.json") for job_id in saved.job_ids]
    hybrid_results = [result for result in results if result["extraction_mode"] == "hybrid"]
    assert len(hybrid_results) == 1
    assert hybrid_results[0]["source_id"] == "abc123"
    assert hybrid_results[0]["title"] == "Browser filled title"
    assert hybrid_results[0]["transcript"]["available"] is True
    assert saved.metrics["content_signals"]["videos_with_transcripts"] == 1
    assert saved.metrics["content_signals"]["common_links"] == [
        {"url": "https://browser.example/link", "count": 1},
        {"url": "https://example.com", "count": 1},
    ]
    assert saved.metrics["provenance_summary"]["total_videos"] == 2
    assert saved.metrics["provenance_summary"]["videos_with_session_evidence"] == 1
    assert saved.metrics["provenance_summary"]["videos_with_hybrid_result"] == 1
    assert any(warning["code"] == "SESSION_EVIDENCE_PARTIAL" for warning in saved.warnings)


def test_account_audit_stale_session_evidence_does_not_affect_views(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    install_account_hybrid_test_stubs(monkeypatch)
    stale_at = (
        app.datetime.now(app.timezone.utc)
        - timedelta(seconds=app.SESSION_EVIDENCE_STALE_SECONDS + 10)
    ).isoformat()
    payload = session_evidence_payload(video_id="abc123", collected_at=stale_at)
    payload["evidence"]["watch"]["view_count_text"] = {"value": "999 views", "confidence": "medium"}
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=payload).status_code == 200
    analysis = app.AccountAnalysisRecord(
        id="analysis-stale-session",
        url="https://www.youtube.com/@example",
        status="queued",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
    )
    app.save_account_analysis(analysis)

    app.run_account_analysis(analysis.id, 2)

    saved = app.load_account_analysis(analysis.id)
    hybrid_result = next(
        app.read_json(app.job_dir(job_id) / "result.json")
        for job_id in saved.job_ids
        if app.read_json(app.job_dir(job_id) / "result.json")["source_id"] == "abc123"
    )
    assert hybrid_result["engagement"]["views"] == 10
    assert saved.metrics["engagement"]["average_views"] == 15.0
    assert saved.metrics["provenance_summary"]["stale_evidence_count"] == 1
    assert any(warning["code"] == "SESSION_EVIDENCE_STALE" for warning in saved.warnings)


def test_account_audit_completes_when_matching_session_evidence_is_invalid(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    install_account_hybrid_test_stubs(monkeypatch)
    invalid_evidence = session_evidence_payload(video_id="abc123")["evidence"]
    invalid_evidence.update({
        "integrity": "validated",
        "freshness": {"evidence_age_seconds": 1, "is_stale": False, "stale_after_seconds": 900},
        "dedupe_key": "dedupe",
        "evidence_id": "invalid-account-evidence",
    })
    invalid_evidence["watch"]["transcript"]["segments"][0]["text"] = ""
    app.write_json(app.session_evidence_file("invalid-account-evidence"), invalid_evidence)
    analysis = app.AccountAnalysisRecord(
        id="analysis-invalid-session",
        url="https://www.youtube.com/@example",
        status="queued",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
    )
    app.save_account_analysis(analysis)

    app.run_account_analysis(analysis.id, 2)

    saved = app.load_account_analysis(analysis.id)
    assert saved.status == "partial"
    assert saved.metrics["provenance_summary"] == {
        "total_videos": 2,
        "videos_with_session_evidence": 0,
        "videos_with_hybrid_result": 0,
        "stale_evidence_count": 0,
        "discrepancy_count": 0,
    }
    assert not any(warning["code"].startswith("SESSION_EVIDENCE") for warning in saved.warnings)
    for job_id in saved.job_ids:
        result = app.read_json(app.job_dir(job_id) / "result.json")
        assert result["extraction_mode"] == "yt_dlp"


def test_invalid_newest_session_evidence_falls_back_to_older_valid_evidence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    reset_session_evidence_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "",
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    valid_at = (app.datetime.now(app.timezone.utc) - timedelta(minutes=2)).isoformat()
    invalid_at = (app.datetime.now(app.timezone.utc) - timedelta(minutes=1)).isoformat()
    valid_payload = session_evidence_payload(video_id="abc123", collected_at=valid_at)
    valid_payload["evidence"]["watch"]["title"]["value"] = "Older valid title"
    client = TestClient(app.app)
    assert client.post("/api/session-evidence", json=valid_payload).status_code == 200
    invalid_evidence = session_evidence_payload(video_id="abc123", collected_at=invalid_at)["evidence"]
    invalid_evidence.update({
        "integrity": "validated",
        "freshness": {"evidence_age_seconds": 60, "is_stale": False, "stale_after_seconds": 900},
        "cookies": "secret",
    })
    app.write_json(app.session_evidence_file("newer-invalid"), invalid_evidence)
    job = app.JobRecord(
        id="job-fallback-valid-session",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(app.job_dir(job.id) / "result.json")
    attached = app.read_json(app.job_dir(job.id) / "session_evidence.json")
    assert result["extraction_mode"] == "hybrid"
    assert result["title"] == "Older valid title"
    assert attached["watch"]["title"]["value"] == "Older valid title"


def test_account_analysis_read_endpoint_returns_analysis_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    analysis = app.AccountAnalysisRecord(
        id="analysis-read",
        url="https://www.youtube.com/@example",
        status="complete",
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
        metrics={"video_count": 0},
    )
    app.save_account_analysis(analysis)
    client = TestClient(app.app)

    response = client.get(f"/api/account-analysis/{analysis.id}")

    assert response.status_code == 200
    assert response.json()["id"] == analysis.id
    assert response.json()["metrics"] == {"video_count": 0}


def test_stale_account_analysis_read_finalizes_from_available_results(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "ACCOUNT_ANALYSES_DIR", tmp_path / "account_analyses")
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    analysis = app.AccountAnalysisRecord(
        id="analysis-stale",
        url="https://www.youtube.com/@example",
        status="extracting",
        created_at=app.now_iso(),
        updated_at=(app.datetime.now(app.timezone.utc) - timedelta(seconds=app.ACCOUNT_ANALYSIS_STALE_SECONDS + 1)).isoformat(),
        account=app.AccountIdentity(name="Example", url="https://www.youtube.com/@example"),
        video_candidates=[{"url": "one"}],
        job_ids=["job-one"],
    )
    app.save_account_analysis(analysis)
    app.save_job(
        app.JobRecord(
            id="job-one",
            url="https://www.youtube.com/watch?v=abc123",
            goal="test",
            status="indexed",
            progress=100,
            created_at=app.now_iso(),
            updated_at=app.now_iso(),
        )
    )
    app.write_json(
        app.job_dir("job-one") / "result.json",
        {
            "title": "Recovered result",
            "status": "complete",
            "duration": {"seconds": 100},
            "engagement": {"views": 1000},
            "transcript": {"available": True},
            "signals": {"top_terms": [], "links": []},
            "warnings": [],
        },
    )
    client = TestClient(app.app)

    response = client.get(f"/api/account-analysis/{analysis.id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "complete"
    assert payload["errors"][0]["code"] == "ACCOUNT_ANALYSIS_STALE"
    assert payload["metrics"]["video_count"] == 1


def test_session_evidence_accepts_and_stores_sanitized_watch_evidence(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    client = TestClient(app.app)

    response = client.post("/api/session-evidence", json=session_evidence_payload())

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "accepted"
    assert payload["video_id"] == "abc123"
    assert payload["integrity"] == "validated"
    assert payload["deduplicated"] is False
    saved = app.read_json(app.session_evidence_file(payload["evidence_id"]))
    assert saved["source"] == "browser_extension"
    assert saved["canonical_url"] == "https://www.youtube.com/watch?v=abc123"
    assert saved["evidence_scope"] == "single_page"
    assert saved["integrity"] == "validated"
    assert saved["freshness"]["is_stale"] is False
    assert "dedupe_key" in saved


def test_session_evidence_marks_stale_evidence_degraded(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    stale_at = (
        app.datetime.now(app.timezone.utc)
        - timedelta(seconds=app.SESSION_EVIDENCE_STALE_SECONDS + 10)
    ).isoformat()
    client = TestClient(app.app)

    response = client.post("/api/session-evidence", json=session_evidence_payload(collected_at=stale_at))

    assert response.status_code == 200
    payload = response.json()
    assert payload["is_stale"] is True
    assert payload["integrity"] == "degraded"
    assert payload["warnings"][0]["code"] == "SESSION_EVIDENCE_STALE"


def test_session_evidence_deduplicates_same_minute_payload(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    collected_at = app.now_iso()
    client = TestClient(app.app)

    first = client.post("/api/session-evidence", json=session_evidence_payload(collected_at=collected_at))
    second = client.post("/api/session-evidence", json=session_evidence_payload(collected_at=collected_at))

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["deduplicated"] is True
    assert second.json()["evidence_id"] == first.json()["evidence_id"]
    index = app.read_json(app.session_evidence_index_file())
    entry = next(iter(index["dedupe_keys"].values()))
    assert entry["evidence_id"] == first.json()["evidence_id"]
    assert entry["video_id"] == "abc123"
    assert entry["collected_at"] == collected_at


def test_session_evidence_rate_limits_per_client(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    client = TestClient(app.app)

    responses = [
        client.post("/api/session-evidence", json=session_evidence_payload(collected_at=app.now_iso()))
        for _ in range(app.SESSION_EVIDENCE_RATE_LIMIT + 1)
    ]

    assert responses[-1].status_code == 429
    assert responses[-1].json() == {
        "error": "RATE_LIMIT_EXCEEDED",
        "message": "Too many session evidence submissions. Please try again shortly.",
    }


def test_session_evidence_rejects_oversized_payload(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    client = TestClient(app.app)

    response = client.post(
        "/api/session-evidence",
        content=b'{"evidence":"' + b"a" * app.MAX_SESSION_EVIDENCE_BYTES + b'"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 413
    assert response.json()["error"] == "SESSION_EVIDENCE_TOO_LARGE"
    assert not any(app.SESSION_EVIDENCE_DIR.glob("*/session_evidence.json"))


def test_session_evidence_rejects_unknown_keys(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    client = TestClient(app.app)

    response = client.post(
        "/api/session-evidence",
        json=session_evidence_payload(extra={"unexpected": "value"}),
    )

    assert response.status_code == 422
    assert response.json()["error"] == "SESSION_EVIDENCE_INVALID"
    assert response.json()["integrity"] == "rejected"


def test_session_evidence_rejects_forbidden_keys_recursively(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    payload = session_evidence_payload()
    payload["evidence"]["watch"]["cookies"] = [{"name": "secret"}]
    client = TestClient(app.app)

    response = client.post("/api/session-evidence", json=payload)

    assert response.status_code == 422
    assert response.json()["error"] == "SESSION_EVIDENCE_FORBIDDEN_KEY"
    assert not any(app.SESSION_EVIDENCE_DIR.glob("*/session_evidence.json"))


def test_session_evidence_rejects_video_id_url_mismatch(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    client = TestClient(app.app)

    response = client.post(
        "/api/session-evidence",
        json=session_evidence_payload(video_id="abc123", url="https://www.youtube.com/watch?v=def456"),
    )

    assert response.status_code == 422
    assert response.json()["error"] == "SESSION_EVIDENCE_PAGE_MISMATCH"


def test_session_evidence_rejects_missing_or_unparseable_collected_at(tmp_path: Path, monkeypatch) -> None:
    reset_session_evidence_state(tmp_path, monkeypatch)
    client = TestClient(app.app)

    response = client.post(
        "/api/session-evidence",
        json=session_evidence_payload(collected_at="not-a-date"),
    )

    assert response.status_code == 422
    assert response.json()["error"] == "SESSION_EVIDENCE_INVALID"


def test_create_job_accepts_discovery_context_and_updates_search_session(tmp_path: Path, monkeypatch) -> None:
    jobs_dir = tmp_path / "jobs"
    searches_dir = tmp_path / "searches"
    monkeypatch.setattr(app, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(app, "SEARCHES_DIR", searches_dir)
    monkeypatch.setattr(app, "extract_video", lambda _job_id: None)
    candidate = app.SearchResultCandidate(
        title="Candidate",
        url="https://www.youtube.com/watch?v=abc123",
        channel="Channel",
        thumbnail="https://example.com/thumb.jpg",
        duration="12:34",
        duration_string="12:34",
        upload_date="20260412",
        timestamp=1775952000,
        view_count=31000,
    )
    session = app.SearchSession(
        id="search-1",
        query="ai browser automation",
        created_at=app.now_iso(),
        candidates=[candidate],
    )
    app.save_search_session(session)
    client = TestClient(app.app)

    response = client.post(
        "/api/jobs",
        json={
            "url": candidate.url,
            "goal": "Extract structured data from this video.",
            "search_session_id": "search-1",
            "discovery_query": "ai browser automation",
            "discovery_source": "youtube_search",
            "selected_candidate": candidate.model_dump(),
        },
    )

    assert response.status_code == 200
    job = app.load_job(response.json()["id"])
    assert job.search_session_id == "search-1"
    assert job.discovery_query == "ai browser automation"
    assert job.discovery_source == "youtube_search"
    assert job.selected_candidate == candidate
    saved_session = app.read_json(searches_dir / "search-1" / "search.json")
    assert saved_session["selected_candidate_url"] == candidate.url
    assert saved_session["selected_job_id"] == job.id
    assert saved_session["selected_job_ids"] == [job.id]


def test_create_jobs_accepts_multiple_urls_and_context(tmp_path: Path, monkeypatch) -> None:
    jobs_dir = tmp_path / "jobs"
    searches_dir = tmp_path / "searches"
    monkeypatch.setattr(app, "JOBS_DIR", jobs_dir)
    monkeypatch.setattr(app, "SEARCHES_DIR", searches_dir)
    monkeypatch.setattr(app, "extract_video", lambda _job_id: None)
    candidates = [
        app.SearchResultCandidate(
            title=f"Candidate {index}",
            url=f"https://www.youtube.com/watch?v=abc12{index}",
            channel="Channel",
            thumbnail="https://example.com/thumb.jpg",
            duration="12:34",
            duration_string="12:34",
            upload_date="20260412",
            timestamp=1775952000 + index,
            view_count=31000 + index,
        )
        for index in range(2)
    ]
    session = app.SearchSession(
        id="search-1",
        query="ai browser automation",
        created_at=app.now_iso(),
        candidates=candidates,
    )
    app.save_search_session(session)
    client = TestClient(app.app)

    response = client.post(
        "/api/jobs",
        json={
            "urls": [candidate.url for candidate in candidates],
            "goal": "Extract structured data from these videos.",
            "search_session_id": "search-1",
            "discovery_query": "ai browser automation",
            "discovery_source": "youtube_search",
            "selected_candidates": [candidate.model_dump() for candidate in candidates],
        },
    )

    assert response.status_code == 200
    job_ids = response.json()["job_ids"]
    assert len(job_ids) == 2
    for index, job_id in enumerate(job_ids):
        job = app.load_job(job_id)
        assert job.url == candidates[index].url
        assert job.search_session_id == "search-1"
        assert job.discovery_query == "ai browser automation"
        assert job.discovery_source == "youtube_search"
        assert job.selected_candidate == candidates[index]
        assert job.selected_job_ids == job_ids
    saved_session = app.read_json(searches_dir / "search-1" / "search.json")
    assert saved_session["selected_candidate_url"] == candidates[0].url
    assert saved_session["selected_job_id"] == job_ids[0]
    assert saved_session["selected_job_ids"] == job_ids


def test_create_jobs_accepts_youtube_account_context(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(app, "extract_video", lambda _job_id: None)
    candidate = app.SearchResultCandidate(
        title="Candidate",
        url="https://www.youtube.com/watch?v=abc123",
        channel="Channel",
        thumbnail="https://example.com/thumb.jpg",
        duration="12:34",
    )
    account_source = {
        "account_name": "Example Channel",
        "account_url": "https://www.youtube.com/@example",
        "account_id": "UC123",
    }
    client = TestClient(app.app)

    response = client.post(
        "/api/jobs",
        json={
            "urls": [candidate.url],
            "discovery_query": "Example Channel",
            "discovery_source": "youtube_account",
            "account_source": account_source,
            "selected_candidates": [candidate.model_dump()],
        },
    )

    assert response.status_code == 200
    job = app.load_job(response.json()["job_ids"][0])
    assert job.discovery_source == "youtube_account"
    assert job.account_source == app.AccountSource(**account_source)
    assert job.selected_candidate == candidate


def test_create_jobs_rejects_more_than_five_urls(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path / "jobs")
    client = TestClient(app.app)

    response = client.post(
        "/api/jobs",
        json={
            "urls": [
                f"https://www.youtube.com/watch?v=abc12{index}"
                for index in range(6)
            ],
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Select up to 5 videos."


def test_result_json_includes_discovery_context(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "uploader": "Creator",
            "duration": 12,
            "view_count": 10,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    candidate = app.SearchResultCandidate(
        title="Candidate",
        url="https://www.youtube.com/watch?v=abc123",
        channel="Channel",
        thumbnail="https://example.com/thumb.jpg",
        duration="12:34",
        duration_string="12:34",
        upload_date="20260412",
        timestamp=1775952000,
        view_count=31000,
    )
    job = app.JobRecord(
        id="job-discovery",
        url=candidate.url,
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        search_session_id="search-1",
        discovery_query="ai browser automation",
        discovery_source="youtube_search",
        selected_candidate=candidate,
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(tmp_path / job.id / "result.json")
    assert result["search_session_id"] == "search-1"
    assert result["discovery_query"] == "ai browser automation"
    assert result["discovery_source"] == "youtube_search"
    assert result["selected_candidate"] == candidate.model_dump()


def test_result_json_includes_account_source(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(
        app,
        "fetch_info",
        lambda _url: {
            "id": "abc123",
            "title": "Example",
            "uploader": "Creator",
            "duration": 12,
            "webpage_url": "https://www.youtube.com/watch?v=abc123",
            "subtitles": {},
            "automatic_captions": {},
        },
    )
    account_source = app.AccountSource(
        account_name="Example Channel",
        account_url="https://www.youtube.com/@example",
        account_id="UC123",
    )
    job = app.JobRecord(
        id="job-account",
        url="https://www.youtube.com/watch?v=abc123",
        goal="test",
        status="queued",
        progress=5,
        created_at=app.now_iso(),
        updated_at=app.now_iso(),
        discovery_query="Example Channel",
        discovery_source="youtube_account",
        account_source=account_source,
    )
    app.save_job(job)

    app.extract_video(job.id)

    result = app.read_json(tmp_path / job.id / "result.json")
    assert result["discovery_source"] == "youtube_account"
    assert result["account_source"] == {
        "account_name": "Example Channel",
        "account_url": "https://www.youtube.com/@example",
        "account_id": "UC123",
    }


def test_youtube_chapters_are_used_as_primary_sections() -> None:
    segments = [
        {"start": "00:00:00.000", "end": "00:00:05.000", "text": "Welcome to the demo."},
        {"start": "00:00:12.000", "end": "00:00:18.000", "text": "Here is the setup."},
        {"start": "00:00:32.000", "end": "00:00:40.000", "text": "Now we build the workflow."},
    ]
    info = {
        "chapters": [
            {"start_time": 0, "end_time": 30, "title": "Intro"},
            {"start_time": 30, "end_time": 45, "title": "Workflow Build"},
        ],
    }

    sections = app.build_transcript_sections(segments, info)

    assert [section["title"] for section in sections] == ["Intro", "Workflow Build"]
    assert all(section["source"] == "youtube_chapters" for section in sections)
    assert sections[0]["segments"] == segments[:2]


def test_semantic_sections_split_on_sentence_boundary_after_pause() -> None:
    segments = [
        {"start": "00:00:00.000", "end": "00:00:10.000", "text": "First we explain the problem."},
        {"start": "00:00:10.000", "end": "00:00:22.000", "text": "Then we show why it matters."},
        {"start": "00:00:31.000", "end": "00:00:43.000", "text": "Next we walk through the solution."},
        {"start": "00:00:43.000", "end": "00:00:56.000", "text": "The result is easier to follow."},
    ]

    sections = app.build_transcript_sections(segments, {})

    assert len(sections) == 2
    assert sections[0]["end"] == "00:00:22.000"
    assert sections[1]["start"] == "00:00:31.000"
    assert sections[0]["title"] == "Problem importance overview"
    assert all(section["source"] == "generated" for section in sections)


def test_semantic_sections_do_not_split_continued_sentence_after_pause() -> None:
    segments = [
        {"start": "00:00:00.000", "end": "00:00:18.000", "text": "This chapter starts by explaining the important setup"},
        {"start": "00:00:29.000", "end": "00:00:42.000", "text": "and continues the same idea before it finishes."},
        {"start": "00:00:45.000", "end": "00:00:56.000", "text": "Next we move into the separate example."},
    ]

    sections = app.build_transcript_sections(segments, {})

    assert len(sections) == 1
    assert sections[0]["segments"] == segments


def test_section_titles_are_short_meaningful_labels() -> None:
    examples = [
        ("You ever get that feeling you're talking to an AI with a 5-second memory?", "AI short-term memory problem"),
        ("It's not just the memory that's fast. The whole thing is incredibly responsive.", "Speed vs accuracy tradeoff"),
        ("So what does this mean for the future of AI?", "Future implications for AI"),
        ("Unbelievable introducing state-of-the-art image model", "Image model introduction"),
        ("Eyeball front impressive image consistency seems", "Image consistency improvements"),
        ("Zoom on damage reactions create entire scene", "Action and animation capabilities"),
    ]

    for source, expected in examples:
        assert app.clean_section_title(source, 0) == expected


def test_section_titles_reject_weak_overview_fallbacks() -> None:
    assert app.clean_section_title("See how this works.", 0) != "See overview"
    assert app.clean_section_title("Highly detailed image accuracy test.", 0) == "Visual accuracy testing"


def test_adjacent_duplicate_generated_titles_are_disambiguated() -> None:
    sections = [
        {
            "title": "Image consistency improvements",
            "source": "generated",
            "segments": [{"text": "Image consistency is much better across prompts."}],
        },
        {
            "title": "Image consistency improvements",
            "source": "generated",
            "segments": [{"text": "Image consistency testing checks visual accuracy and details."}],
        },
    ]

    updated = app.disambiguate_section_titles(sections)

    assert updated[0]["title"] == "Image consistency improvements"
    assert updated[1]["title"] == "Visual accuracy testing"
