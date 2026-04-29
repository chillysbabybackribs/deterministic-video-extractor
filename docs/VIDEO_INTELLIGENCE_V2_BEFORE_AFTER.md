# Video Intelligence v2 Before/After

Fixture: `data/jobs/0f204dbe-476b-4d13-9b0c-b191b224f6a6`

Video: `Create stock market reports with OpenAI GPT-5.2 & Massive's MCP server in under 200 lines of code`

## Before

The previous analysis led with a descriptive summary:

> The video demonstrates creating stock market reports using OpenAI's GPT-5 ... combined with Massive's MCP server in under 200 lines of code.

It produced summary-style sections:

- `summary`
- `takeaways`
- `key_moments`
- `claims`
- `entities`
- `resources`
- `content_structure`
- `recommended_questions`

Representative takeaways were:

- End-to-end demo with few lines of code
- Agent SDK automates complex behaviors
- Observability via traces

Decision gap: this tells what the video contains, but not whether the user should watch, what exact value appears at which timestamp, whether the evidence is strong, or whether any steps are safe to replicate.

## After

The v2 pipeline first creates deterministic evidence:

- `keyClaims`: 0
- `keySegments`: 17
- `proceduralSteps`: 0

Schema v2 then produces a decision-first output:

```json
{
  "verdict": {
    "shouldWatch": true,
    "reason": "Contains 3 high-scoring segments that concentrate the main value.",
    "timeToValue": "00:00:03.560",
    "depth": "introductory",
    "signalQuality": "low",
    "confidence": "low"
  },
  "learningValue": {
    "whatYouGet": [
      "Meta over the last year and save",
      "You can even view the traces in the OpenAI traces dashboard.",
      "Clone the repo, run the demo and talk to the market."
    ],
    "whatYouDontGet": [
      "No transcript-grounded step-by-step procedure.",
      "Limited claim-level evidence."
    ]
  },
  "replication": {
    "steps": [],
    "difficulty": "not applicable",
    "riskLevel": "unknown",
    "confidence": "low"
  }
}
```

The important behavior is the downgrade: even though the video looks useful, v2 marks confidence low because the fixture has few strong claims and no explicit procedural steps. It does not invent a workflow.
