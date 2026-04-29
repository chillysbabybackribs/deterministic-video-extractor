from __future__ import annotations

import json
import os
from typing import Any

from .base import AnalysisProvider, MissingProviderConfig
from .routing import AnalysisMode, compact_evidence_packet, estimated_cost_usd, normalize_analysis_mode, token_usage_dict


class OpenAIAnalysisProvider(AnalysisProvider):
    def __init__(self, model: str | None = None) -> None:
        try:
            from openai import OpenAI
        except ModuleNotFoundError as exc:
            raise MissingProviderConfig("The openai package is required for LLM analysis") from exc

        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise MissingProviderConfig("OPENAI_API_KEY is required for LLM analysis")
        self.client = OpenAI(api_key=api_key)
        self.model = model or os.getenv("OPENAI_ANALYSIS_MODEL", "gpt-5.2")

    def analyze_video(
        self,
        *,
        metadata: dict[str, Any],
        transcript: dict[str, Any],
        preanalysis: dict[str, Any],
        analysis_mode: str = "standard",
        prompt_version: str | None = None,
    ) -> dict[str, Any]:
        prompt = build_analysis_prompt(metadata, transcript, preanalysis, analysis_mode=analysis_mode)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You produce evidence-grounded, decision-grade intelligence for one video. "
                        "Return only valid JSON matching the requested schema. "
                        "Use only the structured evidence, cleaned transcript packet, and deterministic signals supplied. "
                        "Do not use raw transcript text. Do not invent procedural steps, claims, or unsupported conclusions. "
                        "Every decision must point back to evidence ids or timestamps."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
        )
        content = response.choices[0].message.content or "{}"
        parsed = json.loads(content)
        parsed["model"] = self.model
        parsed["provider"] = "openai"
        usage = token_usage_dict(response)
        parsed["_routing_usage"] = {
            **usage,
            "estimated_cost_usd": estimated_cost_usd(self.model, usage),
            "prompt_version": prompt_version,
        }
        return parsed

    def answer_question(
        self,
        *,
        question: str,
        metadata: dict[str, Any],
        analysis: dict[str, Any] | None,
        preanalysis: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = build_question_prompt(question, metadata, analysis, preanalysis)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You answer questions about a single video using provided analysis and transcript-derived context. "
                        "Return only valid JSON. Do not invent timestamps or facts not supported by context."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
        )
        content = response.choices[0].message.content or "{}"
        parsed = json.loads(content)
        parsed["model"] = self.model
        parsed["provider"] = "openai"
        return parsed


def build_analysis_prompt(
    metadata: dict[str, Any],
    transcript: dict[str, Any],
    preanalysis: dict[str, Any],
    analysis_mode: str = "standard",
) -> str:
    mode: AnalysisMode = normalize_analysis_mode(analysis_mode)
    compact = compact_evidence_packet(metadata, transcript, preanalysis, mode)
    return (
        "Convert this video into usable intelligence using only the compact evidence packet below.\n\n"
        "Return JSON with exactly these top-level keys:\n"
        "{\n"
        '  "usable_intelligence": {\n'
        '    "decision": {"label": "watch|skip|reference_only", "headline": "...", "reason": "...", "bestUseCase": "..."},\n'
        '    "extractedKnowledge": [{"title": "...", "explanation": "...", "evidence": {"start": "MM:SS", "end": "MM:SS", "ref": "claim-1|segment-2"}}],\n'
        '    "actionableSteps": [{"step": "...", "detail": "...", "evidence": {"start": "MM:SS", "end": "MM:SS", "ref": "segment-2"}}],\n'
        '    "reusableIdeas": [{"title": "...", "angle": "...", "whyItWorks": "...", "evidence": {"start": "MM:SS", "end": "MM:SS", "ref": "claim-1|segment-2"}}],\n'
        '    "keyMoments": [{"start": "MM:SS", "end": "MM:SS", "title": "...", "value": "...", "type": "core_concept|actionable_step|example|skippable|summary"}],\n'
        '    "buildFromThis": [{"title": "...", "description": "...", "difficulty": "easy|medium|hard", "sourceBasis": "claim-1|segment-2|procedural step"}],\n'
        '    "limitations": ["..."]\n'
        '  },\n'
        '  "verdict": {"shouldWatch": true, "reason": "Watch for X. Skip if Y.", "supportingSignals": [{"type": "claim|segment", "ref": "claim-1|segment-2", "reason": "..."}], "timeToValue": "MM:SS or concrete range", "depth": "introductory|intermediate|advanced", "signalQuality": "high|medium|low|broad", "confidence": "high|medium|low"},\n'
        '  "learningValue": {"whatYouGet": ["..."], "whatYouDontGet": ["..."], "whoItsFor": "...", "prerequisites": ["..."], "confidence": "high|medium|low"},\n'
        '  "timeBreakdown": {"mustWatch": [{"start": "MM:SS", "end": "MM:SS", "reason": "..."}], "skippable": [{"start": "MM:SS", "end": "MM:SS", "reason": "..."}], "why": "...", "confidence": "high|medium|low"},\n'
        '  "replication": {"steps": ["..."], "tools": ["..."], "difficulty": "...", "riskLevel": "...", "confidence": "high|medium|low"},\n'
        '  "credibility": {"claimsToTrust": ["..."], "claimsToBeCarefulWith": ["..."], "overall": "...", "confidence": "high|medium|low"},\n'
        '  "creatorStrategy": {"hook": "...", "retention": "...", "monetization": "...", "pattern": "..."},\n'
        '  "contentType": "tutorial|review|opinion|news|entertainment",\n'
        '  "uncertainty": {"reasons": ["..."]},\n'
        '  "summary": "3 sentence maximum evidence-grounded summary",\n'
        '  "claims": [{"start": "MM:SS", "end": "MM:SS", "claim": "...", "evidence": "claim id or segment id", "confidence": "low|medium|high"}],\n'
        '  "entities": [{"name": "...", "type": "person|company|product|tool|model|place|other", "context": "..."}],\n'
        '  "resources": [{"label": "...", "url": "...", "context": "..."}],\n'
        '  "recommended_questions": ["..."]\n'
        "}\n\n"
        "Rules: usable_intelligence is the product-facing output. It must explain what the user can take, apply, reuse, build, and jump to. "
        "Use only provided evidence. Prefer concrete steps over generic summaries. Do not include unsupported implementation advice. "
        "Do not expose internal confidence, routing, provider, model, prompt, validation, or scoring details inside usable_intelligence. "
        "If the video lacks actionable content, say so clearly in limitations and decision. "
        "Every actionableSteps item must come from evidence.proceduralSteps or a timestamped segment. "
        "Every keyMoments item must include grounded timestamps when possible. "
        "verdict.supportingSignals must reference evidence ids or repeated concept refs. "
        "replication.steps must be copied or tightly paraphrased only from evidence.proceduralSteps; use [] when none exist. "
        "timeBreakdown must be based on keySegments scores, keyClaims strengths, proceduralSteps, repetition, or sponsor/CTA evidence. "
        "Downgrade confidence for automatic/noisy captions, few keyClaims, few keySegments, or no procedural evidence. "
        "Do not describe the video generically; answer what the user can do with it.\n\n"
        f"PACKET:\n{json.dumps(compact, ensure_ascii=False)[:120000]}"
    )


def build_question_prompt(
    question: str,
    metadata: dict[str, Any],
    analysis: dict[str, Any] | None,
    preanalysis: dict[str, Any],
) -> str:
    packet = preanalysis.get("llm_packet") or {}
    compact = {
        "metadata": {
            "title": metadata.get("title"),
            "channel": metadata.get("channel") or metadata.get("uploader"),
            "duration": metadata.get("duration"),
            "url": metadata.get("webpage_url"),
        },
        "analysis": {
            "summary": (analysis or {}).get("summary"),
            "takeaways": (analysis or {}).get("takeaways", [])[:8],
            "key_moments": (analysis or {}).get("key_moments", [])[:8],
            "claims": (analysis or {}).get("claims", [])[:10],
            "entities": (analysis or {}).get("entities", [])[:15],
        },
        "preanalysis": {
            "important_terms": (preanalysis.get("important_terms") or preanalysis.get("top_terms", []))[:20],
            "frequent_filler": preanalysis.get("frequent_filler", [])[:12],
            "candidate_claims": preanalysis.get("candidate_claims", [])[:20],
            "resources": preanalysis.get("links", [])[:20],
            "high_signal_segments": preanalysis.get("high_signal_segments", [])[:25],
            "chunks": (packet.get("chunks") or preanalysis.get("chunks", []))[:12],
        },
    }
    return (
        f"Question: {question}\n\n"
        "Answer the question about this video.\n"
        "Return JSON with exactly these keys:\n"
        "{\n"
        '  "answer": "concise answer",\n'
        '  "citations": [{"start": "MM:SS", "end": "MM:SS", "note": "why this supports the answer"}],\n'
        '  "followups": ["useful next question"]\n'
        "}\n\n"
        "Use the context below. If the answer is not supported, say so in the answer.\n\n"
        f"CONTEXT:\n{json.dumps(compact, ensure_ascii=False)[:100000]}"
    )
