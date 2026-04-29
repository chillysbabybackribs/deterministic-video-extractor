# Video Extraction Platform Blueprint

## Purpose

This document defines the architecture, product model, and phased development plan for the video extraction platform.

## Core Principle

The system is an extraction platform first.

Input -> Extraction -> Structured Extraction Object -> Actions

All intelligence features (analysis, topic research, account insights) are optional layers built on top of extraction objects.

# Video Extraction Platform Development Blueprint

## 1. Executive Summary

The current app is a local-first YouTube extraction prototype with a React/Vite frontend and FastAPI backend. It can accept a video URL, create a background extraction job, use `yt-dlp` for metadata, extract available captions, parse a transcript, persist extraction-related files to local JSON, render a dossier-style UI, and optionally run OpenAI-based analysis/Q&A.

The product must be treated as a video extraction platform first. The `ExtractionObject` is the product. Metadata files, transcript files, preanalysis files, and analysis files are implementation details that support the object, not the primary product model.

The recommended development direction is:

- Stabilize strict YouTube URL extraction before any platform expansion.
- Introduce a persistent, reusable `ExtractionObject` as the central product asset.
- Make the UI and backend logic center around the object, not individual artifact files.
- Keep intelligence/reporting features as optional actions on extraction objects.
- Add topic and account flows later through an explicit candidate layer: candidates are discovered, reviewed, selected, and then converted into extraction objects.

No partial multi-platform support should be added during YouTube stabilization. YouTube v1 should be honest, narrow, reliable, and inspectable.

## 2. Current Product Surface

The app currently exposes these user-facing features:

- URL/chat input in `src/App.tsx`.
- Initial assistant copy inviting YouTube, TikTok, or Instagram URLs.
- Extraction status panel with progress and steps.
- Job history dropdown.
- Refresh, delete, and clear controls.
- Video summary header with thumbnail, title, platform, duration, upload date, creator, views, likes, and comments.
- Dossier/result views:
  - Overview
  - Transcript
  - Metadata
- Optional LLM analysis action.
- Chat/Q&A over an active extraction.
- Export actions:
  - Markdown report
  - Chaptered transcript markdown
  - Claims CSV
  - Key moments CSV
  - JSON bundle

Core extraction product surface:

- URL input.
- Extraction status/progress.
- Structured object inspection.
- Transcript/caption inspection.
- Metadata inspection.
- Export of extracted data.

Optional intelligence surface:

- LLM analysis.
- Q&A.
- Claims, key moments, takeaways, and generated reports.
- Topic research/reporting.
- Account/creator insights.
- Competitive analysis.

The UI should not frame the product as a competitive analysis app, research app, or social analytics app. Those are later use cases built on extraction objects.

## 3. Current Architecture Map

Frontend entry points:

- `src/main.tsx`
  - Mounts `<App />`.
- `src/App.tsx`
  - Main React component.
  - Holds job state, active job, chat messages, artifact state, analysis state, and UI view state.
  - Contains API calls directly inside component functions.
- `src/App.css`
  - Main app styling.
- `src/index.css`
  - Global styling.

Frontend API/client logic:

- `refreshJobs()` calls `GET /api/jobs`.
- `submitChat()` calls `POST /api/jobs`.
- `askActiveVideo()` calls `POST /api/jobs/{job_id}/ask`.
- `runAnalysis()` calls `POST /api/jobs/{job_id}/analyze`.
- `fetchOptionalArtifact()` calls `GET /api/artifacts/{job_id}/{fileName}`.
- `exportActiveJob()` opens export URLs.

Backend routes in `backend/app.py`:

- `health()`
- `create_job()`
- `list_jobs()`
- `get_job()`
- `delete_job()`
- `clear_jobs()`
- `get_transcript()`
- `get_artifact()`
- `preanalyze_job()`
- `analyze_job()`
- `ask_job()`
- `export_job_json()`
- `export_transcript_text()`
- `export_markdown()`
- `export_chaptered_transcript()`
- `export_claims_csv()`
- `export_key_moments_csv()`

Backend extraction functions in `backend/app.py`:

- `extract_video()`
- `fetch_info()`
- `compact_metadata()`
- `extract_caption_artifact()`
- `choose_caption()`
- `preferred_languages()`
- `parse_vtt()`
- `build_preanalysis()`
- `detect_platform()`
- `format_duration()`

Persistence/storage:

- Root data directory: `data/jobs`.
- Job record: `data/jobs/{job_id}/job.json`.
- Current metadata artifact: `metadata.json`.
- Current transcript artifacts: `transcript.vtt`, `transcript.json`.
- Current deterministic preanalysis artifact: `preanalysis.json`.
- Optional LLM analysis artifact: `analysis.json`.

These files are implementation details. The future persistent product asset should be `ExtractionObject`, stored as a first-class result file such as `result.json` or an equivalent object record.

LLM provider files:

- `backend/llm/base.py`
  - `AnalysisProvider`
  - `MissingProviderConfig`
- `backend/llm/openai_provider.py`
  - `OpenAIAnalysisProvider`
  - `build_analysis_prompt()`
  - `build_question_prompt()`
- `backend/llm/__init__.py`
  - `get_analysis_provider()`

Export logic:

- `export_job_json()`
- `export_transcript_text()`
- `export_markdown()`
- `export_chaptered_transcript()`
- `export_claims_csv()`
- `export_key_moments_csv()`

Config/runtime assumptions:

- Vite dev proxy maps `/api` to `http://localhost:8000` in `vite.config.ts`.
- Frontend dev script: `npm run dev`.
- Backend dev script: `npm run dev:api`, expecting `backend/.venv/bin/uvicorn`.
- Backend dependencies are listed in `backend/requirements.txt`.
- Optional LLM analysis requires `OPENAI_API_KEY`.
- Storage is local filesystem JSON.

## 4. Current Data Flow

Current YouTube URL flow:

1. User enters text in the chat input.
2. `submitChat()` trims the input in `src/App.tsx`.
3. `extractFirstUrl()` extracts the first `http(s)` URL.
4. Frontend sends `POST /api/jobs` with `{ url, goal: text }`.
5. Backend `create_job()` validates `ExtractionRequest.url` as `HttpUrl`, creates a `JobRecord`, writes `job.json`, and schedules `extract_video()`.
6. `extract_video()` updates status to `fetching`, then calls `fetch_info()`.
7. `fetch_info()` calls `YoutubeDL.extract_info(url, download=False)` with `skip_download=True`.
8. `detect_platform()` labels the source as YouTube, TikTok, Instagram, or Web using substring checks.
9. `compact_metadata()` selects a subset of `yt-dlp` fields and writes `metadata.json`.
10. `extract_caption_artifact()` chooses a caption track, downloads it with `urllib.request.urlopen()`, writes `transcript.vtt`, parses text, and writes `transcript.json`.
11. `parse_vtt()` produces timestamped `{ start, end, text }` segments.
12. `build_preanalysis()` creates deterministic transcript-derived signals and writes `preanalysis.json`.
13. `extract_video()` updates the job to `indexed`, with progress `100` if transcript exists or `72` with an error if captions are unavailable.
14. Frontend polling via `refreshJobs()` reloads jobs.
15. Frontend loads metadata, transcript, preanalysis, and analysis files via `fetchOptionalArtifact()`.
16. Frontend renders overview, transcript, chaptered transcript, metadata, analysis, and chat views.
17. Optional LLM analysis:
    - Frontend `runAnalysis()` calls `/api/jobs/{job_id}/analyze`.
    - Backend `analyze_job()` loads metadata/transcript/preanalysis.
    - `OpenAIAnalysisProvider.analyze_video()` sends compact context to OpenAI.
    - Backend writes `analysis.json`.
18. Export routes generate files from saved extraction data.

Target object-first flow:

1. User provides input.
2. System validates the input.
3. System runs extraction.
4. System produces or updates a persistent `ExtractionObject`.
5. Supporting files are attached as implementation artifacts.
6. UI renders the `ExtractionObject`.
7. Actions operate on the `ExtractionObject`.

## 5. Current Capabilities

Extraction capabilities:

- Accepts direct URL input.
- Creates local extraction jobs.
- Uses `yt-dlp` to resolve video metadata.
- Labels source platform with simple URL substring detection.
- Opportunistically attempts non-YouTube URLs through `yt-dlp`, but this should not be treated as supported v1 behavior.

Transcript/caption capabilities:

- Reads `subtitles` and `automatic_captions` from `yt-dlp`.
- Prefers English caption languages.
- Downloads selected caption file.
- Writes original VTT text.
- Parses VTT-like captions into timestamped segments.
- Builds chapter-like chunks from transcript segments.

Metadata capabilities:

- Extracts selected fields:
  - `id`
  - `title`
  - `fulltitle`
  - `description`
  - `uploader`
  - `channel`
  - `creator`
  - `duration`
  - `view_count`
  - `like_count`
  - `comment_count`
  - `upload_date`
  - `webpage_url`
  - `thumbnail`
  - `tags`
  - `categories`
  - caption language lists

Analysis capabilities:

- Deterministic preanalysis:
  - word count
  - segment count
  - read time
  - top terms
  - repeated phrases
  - links
  - money/percentage mentions
  - questions
  - CTA segments
  - candidate claims
  - high-signal segments
  - chunks
- Optional OpenAI analysis:
  - summary
  - takeaways
  - key moments
  - claims
  - entities
  - resources
  - content structure
  - recommended questions
- Optional Q&A over the selected extraction.

Export capabilities:

- JSON bundle.
- Transcript text.
- Markdown report.
- Chaptered transcript markdown.
- Claims CSV.
- Key moments CSV.

UI capabilities:

- Chat-like input.
- Job history.
- Active job switching.
- Progress/status display.
- Video summary.
- Overview cards.
- Transcript view.
- Chaptered transcript view.
- Metadata table.
- LLM analysis view.
- Q&A messages with citations/followups.
- Delete and clear history.

Persistence capabilities:

- Local JSON job persistence.
- Local extraction-related file persistence.
- Jobs survive frontend reload and backend restart if files remain.
- No database or durable task queue.

## 6. Gaps and Fragile Areas

| Issue | Severity | Why it matters | Recommended fix direction | Blocks next phase? |
|---|---:|---|---|---|
| UI and backend currently center on jobs/artifacts instead of `ExtractionObject` | Critical | The product asset is unclear and hard to reuse or compose | Introduce persistent object-first model; treat artifacts as supporting files | Blocks Phase 2 |
| `backend/app.py` centralizes routes, persistence, extraction, parsing, preanalysis, and exports | High | Hard to evolve without regressions | Stabilize first, then split into small extraction/storage/schema modules | Blocks clean multi-platform work |
| UI claims YouTube/TikTok/Instagram support | High | Overpromises platform coverage | Change v1 copy to strict YouTube support | Blocks trustworthy v1 |
| Platform detection is substring-based | Medium | Misclassification and no real adapter behavior | Use URL host parsing; later use a minimal extractor registry | Blocks multi-platform |
| Arbitrary `HttpUrl` accepted | High | SSRF and unsupported URL behavior risk | Add YouTube allowlist for Phase 1; later add private IP and redirect checks | Blocks safe generic URL support |
| `yt-dlp` raw metadata is not saved | Medium | Debugging extraction failures is harder | Save `raw_metadata.json`; keep normalized object separate | Blocks schema work |
| Caption provenance bug/ambiguity | High | Automatic captions can be mislabeled as native | Pass source type explicitly into caption selection | Blocks reliable transcript claims |
| Non-VTT caption formats are selected but parsed as VTT | High | `srv3`, `ttml`, and `json3` may parse incorrectly | Only select VTT initially or add format-specific parsers | Blocks transcript reliability |
| Custom VTT parser is basic | Medium | May mishandle cue settings, duplication, entities, and multiline captions | Add fixtures and parser tests before expanding | Blocks high-confidence v1 |
| Job state uses local JSON writes without atomicity | Medium | Concurrent writes/delete can corrupt or race | Use atomic writes and modest locking; keep JSON storage | Does not block Phase 1 |
| FastAPI `BackgroundTasks` are not durable | Medium | In-flight jobs are lost on server restart | Accept for local v1; add clear failed/retry behavior before longer jobs | Does not block Phase 1 |
| Job marked `indexed` even with no transcript | Medium | Partial success is ambiguous | Replace with object lifecycle states: `queued`, `extracting`, `partial`, `complete`, `enriched` | Blocks clean UX |
| Error handling stores raw exception strings | Medium | Poor UX and diagnosis | Add structured error codes/categories | Blocks stable v1 |
| No tests | Critical | Refactors and platform expansion will be risky | Add focused backend unit/API tests and minimal frontend tests | Blocks expansion |
| Topic search is not implemented | Medium | Future product mode absent | Add later as candidate discovery that creates extraction objects only after selection | Does not block YouTube v1 |
| Account/account-set extraction is not implemented | Medium | Future product mode absent | Add later as bounded candidate discovery and selected extraction object creation | Does not block YouTube v1 |
| LLM analysis is directly tied to transcript/preanalysis files | Low | Fine as optional layer, but should operate on the object | Keep as action over `ExtractionObject` | Does not block |
| Frontend types duplicate backend shape manually | Medium | Schema drift risk | Align frontend around normalized object schema later | Blocks long-term maintainability |

## 7. Correct Product Model

Core hierarchy:

Input -> Extraction -> Structured Extraction Object -> Actions

The `ExtractionObject` is the product. It is not merely a job result and not a wrapper around artifact files. It is a persistent, reusable, referenceable, composable asset that represents extracted online video/social content.

Artifacts such as `metadata.json`, `transcript.json`, `preanalysis.json`, `analysis.json`, and raw metadata files are implementation details. They may support debugging, export, enrichment, or provenance, but UI and product logic should center on the `ExtractionObject`.

Input types:

- URL
  - User provides one direct video/post/page URL.
  - System creates one extraction.
  - Output is one persistent extraction object.
- Topic
  - User provides a subject.
  - System performs discovery.
  - Output is a list of candidates.
  - User selects candidates.
  - Selected candidates become extraction objects.
  - Optional synthesis/reporting can run after extraction.
- Account/account set
  - User provides one creator/channel/profile or a bounded set.
  - System discovers candidate videos/posts.
  - User selects or confirms a bounded set.
  - Selected candidates become extraction objects.
  - Optional aggregate insights can run after extraction.

Actions:

- View structured data.
- View transcript/captions.
- View raw/supporting data.
- Ask questions.
- Run analysis.
- Export.
- Add to report.
- Compare/combine later.

Topic research, account analysis, competitive analysis, and cross-source synthesis are optional workflows built on top of extraction objects. They are not the core product identity.

### Extraction Object Lifecycle

Extraction objects should use explicit lifecycle states:

- `queued`
  - Input has been accepted and an extraction object placeholder may exist.
  - No extraction result is available yet.
- `extracting`
  - Source validation and extraction are in progress.
  - Metadata, transcript, and supporting files may be created incrementally.
- `partial`
  - Some structured data was extracted, but important expected data is missing.
  - Example: YouTube metadata exists but captions/transcript are unavailable.
  - Partial objects are still persistent and inspectable.
- `complete`
  - Core extraction for the source type completed successfully.
  - The object is ready for normal viewing, export, and downstream actions.
- `enriched`
  - Optional enrichment has been added.
  - Examples: LLM analysis, Q&A-derived notes, human annotations, report membership, or aggregate workflow outputs.

The lifecycle should describe the `ExtractionObject`, not just the background job. Jobs are execution mechanics; extraction objects are product assets.

### Candidate Layer Model

Topic and account flows must use a candidate layer:

Discovery -> Candidates -> Selection -> ExtractionObjects

Candidates are lightweight references to possible sources. They are not extraction objects until the user selects or confirms them for extraction.

Candidate fields should remain minimal:

- `id`
- `platform`
- `source_type`
- `title`
- `url`
- `author`
- `thumbnail`
- `published_at`
- `reason`
- `discovery_source`

Candidate rules:

- Do not auto-extract every candidate.
- Keep candidate lists bounded.
- Let the user review candidates before extraction.
- Convert only selected candidates into extraction objects.
- Store candidate provenance when useful, but do not build a large ranking engine early.

This keeps topic and account workflows simple, local, inspectable, and aligned with the object-first architecture.

## 8. Proposed Extraction Object Schema

The v1 schema should be practical and small. It should normalize the extracted source into a durable object while allowing references to supporting artifacts.

```ts
type ExtractionObject = {
  id: string
  job_id?: string

  input_url: string
  canonical_url?: string
  platform: 'youtube' | 'reddit' | 'tiktok' | 'instagram' | 'web' | 'unknown'
  source_type: 'video' | 'post' | 'channel' | 'profile' | 'playlist' | 'webpage'
  source_id?: string

  lifecycle_state: 'queued' | 'extracting' | 'partial' | 'complete' | 'enriched'

  title?: string
  description?: string

  author?: {
    name?: string
    handle?: string
    id?: string
    url?: string
    avatar_url?: string
  }

  timestamps?: {
    published_at?: string
    uploaded_at?: string
    extracted_at: string
  }

  duration_seconds?: number
  duration_display?: string

  thumbnails?: Array<{
    url: string
    width?: number
    height?: number
    preference?: number
  }>

  engagement?: {
    view_count?: number
    like_count?: number
    comment_count?: number
    share_count?: number
    save_count?: number
    score?: number
  }

  transcript?: {
    available: boolean
    language?: string
    source?: 'native' | 'automatic' | 'audio_transcription' | 'unknown'
    format?: string
    segments?: Array<{
      start: string
      end: string
      text: string
    }>
  }

  captions?: {
    native_languages?: string[]
    automatic_languages?: string[]
    selected_language?: string
    selected_format?: string
  }

  content?: {
    body_text?: string
    tags?: string[]
    categories?: string[]
    links?: string[]
  }

  comments?: {
    available?: boolean
    count?: number
    summary?: string
    artifact_ref?: string
  }

  media_variants?: {
    available?: boolean
    artifact_ref?: string
  }

  supporting_artifacts: Array<{
    name: string
    kind: 'metadata' | 'raw_metadata' | 'transcript' | 'analysis' | 'export' | 'other'
    path: string
  }>

  raw_metadata_ref?: string

  warnings: Array<{
    code: string
    message: string
    severity: 'info' | 'warning' | 'error'
  }>

  created_at: string
  updated_at: string
}
```

Required now:

- `id`
- `input_url`
- `platform`
- `source_type`
- `lifecycle_state`
- `transcript.available`
- `supporting_artifacts`
- `warnings`
- `created_at`
- `updated_at`

Required when available from YouTube extraction:

- `canonical_url`
- `source_id`
- `title`
- `description`
- `author.name`
- `duration_seconds`
- `duration_display`
- `thumbnails`
- `engagement.view_count`
- `engagement.like_count`
- `engagement.comment_count`
- `timestamps.published_at`
- `captions.native_languages`
- `captions.automatic_languages`
- `content.tags`
- `content.categories`

Optional now:

- `job_id`
- `raw_metadata_ref`
- `content.links`
- `transcript.segments`
- `author.url`
- `author.id`

Reserved for later platforms:

- `comments`
- `media_variants`
- `author.handle`
- `author.avatar_url`
- `engagement.share_count`
- `engagement.save_count`
- `engagement.score`
- `source_type: post`
- `source_type: profile`
- `source_type: channel`
- `source_type: playlist`
- `source_type: webpage`

Schema guardrails:

- Do not model every possible platform field in v1.
- Do not make artifacts the primary UI contract.
- Do not block object creation when optional fields are missing.
- Store warnings instead of hiding partial extraction details.
- Keep raw metadata as a referenced support artifact, not the object itself.

## 9. UI/UX Blueprint

Core principle:

The user should understand:

Input -> Extraction -> Object -> Actions

Landing/input experience:

- Primary input should clearly support YouTube URL extraction for v1.
- UI copy must not promise TikTok, Instagram, Reddit, or generic webpage support until those platforms have explicit adapters and tests.
- Suggested v1 copy: "Paste a YouTube video URL to create an extraction object."
- Topic and account modes may be shown as future modes only if clearly disabled or labeled as not yet available.

URL flow:

- User submits a YouTube URL.
- System validates that it is supported.
- System creates or queues an extraction object.
- System runs extraction.
- UI shows lifecycle state: `queued`, `extracting`, `partial`, `complete`, or `enriched`.
- Unsupported URLs fail early with clear messaging.

Extraction progress view:

- Progress should describe object creation:
  - Validate source
  - Fetch source metadata
  - Extract captions/transcript
  - Build structured object
  - Save supporting data
- Warnings should be visible and separate from fatal errors.
- Partial extraction should be normal and understandable.

Result/object view:

- The main view should present the `ExtractionObject`, not a list of files.
- Top-level object fields should be prominent:
  - title
  - platform
  - source URL
  - source type
  - author/channel/profile
  - duration
  - publish/upload date
  - engagement
  - transcript status
  - lifecycle state
  - warnings
- Supporting artifacts should be accessible but secondary.

Artifact/data views:

- Tabs should align with object-first structure:
  - Object
  - Transcript
  - Source Metadata
  - Raw
  - Analysis
- "Raw" and individual JSON files are for inspection/debugging, not the primary product surface.

Optional analysis actions:

- "Run Analysis," "Ask Questions," and "Export Report" should be actions on the extraction object.
- Analysis should move the object lifecycle to `enriched` or add enrichment metadata.
- Analysis should not be required for extraction completion.
- If no transcript exists, analysis actions should disclose limited context.

Topic search placeholder/future flow:

- Topic mode should be framed as discovery:
  - User enters topic.
  - App discovers candidates.
  - User reviews candidates.
  - User selects candidates.
  - Selected candidates become extraction objects.
  - Optional synthesis happens later.
- Do not auto-extract all topic candidates.

Account analysis placeholder/future flow:

- Account mode should be framed as collection:
  - User enters channel/profile/account.
  - App discovers bounded candidate posts/videos.
  - User reviews or confirms selection.
  - Selected items become extraction objects.
  - Optional aggregate insights happen later.
- Do not frame this as competitive analysis by default.

Copy changes needed:

- Replace overbroad platform copy with strict YouTube v1 copy.
- Replace or clarify "Video Intelligence" language where it makes analysis feel like the core product.
- Clarify that local extraction writes local files.
- Clarify that LLM analysis may call an external provider when configured.

## 10. Development Phases

### Phase 1 — Stabilize YouTube URL Extraction

Objective:

- Make current YouTube URL extraction reliable, honest, inspectable, and testable.

Scope:

- YouTube only.
- Strictly reject unsupported platforms.
- No partial TikTok, Instagram, Reddit, or generic webpage support.
- Keep architecture mostly intact.
- Do not add new product modes.

Files/modules likely involved:

- `backend/app.py`
- `src/App.tsx`
- `backend/requirements.txt`
- New backend tests later.

Concrete tasks:

- Limit v1 input to supported YouTube URL hosts.
- Add stronger URL host validation.
- Remove or disable UI copy that implies TikTok/Instagram support.
- Save raw `yt-dlp` metadata as a supporting artifact.
- Fix caption source provenance.
- Only parse supported caption formats or explicitly reject unsupported caption formats with warnings.
- Add extraction warnings.
- Replace ambiguous indexed/no-transcript behavior with object lifecycle semantics.
- Improve user-facing errors.
- Add basic tests.

Manual validation checklist:

- YouTube video with native captions.
- YouTube video with automatic captions only.
- YouTube video with no captions.
- Invalid URL.
- Non-YouTube URL.
- Private/deleted/unavailable YouTube URL.
- Run without `OPENAI_API_KEY`.
- Run with `OPENAI_API_KEY`.

Automated test checklist:

- YouTube URL allowlist validation.
- Unsupported URL rejection.
- Mocked `yt-dlp` happy path.
- Mocked no-caption path.
- Caption selection provenance.
- VTT parsing fixture.
- Supporting artifact creation.
- Partial lifecycle behavior.

Exit criteria:

- YouTube URL extraction produces predictable structured data and supporting files.
- Unsupported URLs fail clearly.
- No-caption videos are represented as `partial`.
- Basic tests cover the extraction path.
- No non-YouTube platform is presented as supported.

### Phase 2 — Introduce Structured Extraction Object

Objective:

- Add the persistent `ExtractionObject` as the central product asset without breaking current behavior.

Scope:

- Add normalized schema.
- Produce a first-class result object.
- Treat current metadata/transcript/preanalysis files as supporting artifacts.
- Preserve current UI behavior where practical.

Files/modules likely involved:

- `backend/app.py`
- New `backend/schemas.py` or `backend/models.py`
- New normalization module if needed.
- `src/App.tsx`

Concrete tasks:

- Define extraction object schema.
- Transform YouTube `yt-dlp` output into normalized object fields.
- Store raw metadata separately.
- Store normalized object as the primary result.
- Add supporting artifact references.
- Update frontend to prefer the object for overview fields.
- Keep transcript and raw metadata available as object-linked supporting data.

Manual validation checklist:

- Existing extraction still renders.
- Object contains title, URL, platform, source id, author, duration, engagement, transcript status, lifecycle state, and warnings.
- Raw metadata remains inspectable.
- Existing exports still work.

Automated test checklist:

- Schema validation.
- YouTube raw-to-object transform.
- Missing optional fields.
- Raw metadata reference.
- Partial object behavior.

Exit criteria:

- The app has a reusable persistent extraction object.
- Frontend and backend can reason about the object without depending primarily on scattered artifact files.

### Phase 3 — Modularize Extraction Internals

Objective:

- Move platform-specific extraction out of `backend/app.py` while keeping behavior identical.

Scope:

- Keep extractor interface minimal.
- Do not introduce a plugin framework.
- Do not add new platforms in this phase.

Files/modules likely involved:

- `backend/app.py`
- New `backend/extractors/base.py`
- New `backend/extractors/youtube.py`
- New `backend/extractors/registry.py`

Concrete tasks:

- Define a minimal extractor interface:
  - `can_handle(url)`
  - `extract(url)`
- Move YouTube `yt-dlp`, metadata normalization, caption selection, and transcript logic into a YouTube extractor.
- Add a small adapter registry.
- Keep storage local.
- Keep API routes thin.
- Preserve current behavior.

Manual validation checklist:

- Same YouTube cases from Phase 1.
- Existing supporting artifacts still generated.
- Extraction object still produced.
- Existing UI behavior unchanged.

Automated test checklist:

- Registry selects YouTube extractor.
- Unsupported URL returns structured error.
- YouTube extractor unit tests.
- API route uses extractor without behavior regression.

Exit criteria:

- `backend/app.py` is mostly routes and orchestration.
- YouTube extraction is isolated.
- The extractor abstraction remains minimal and understandable.

### Phase 4 — Improve Dossier UX Around Object + Actions

Objective:

- Make the extraction object the center of the UI and make optional actions clearly secondary.

Scope:

- UI information architecture only.
- Preserve analysis, chat, and export capabilities as actions.

Files/modules likely involved:

- `src/App.tsx`
- `src/App.css`

Concrete tasks:

- Present the extraction object as the primary result.
- Separate core extracted data from optional intelligence actions.
- Show lifecycle state and warnings clearly.
- Add raw/supporting artifact access as secondary inspection.
- Adjust copy away from overbroad platform claims.

Manual validation checklist:

- User understands extraction completion without running analysis.
- Partial extraction is clear.
- Analysis is obviously optional.
- Exports remain available.
- Supporting files do not dominate the product model.

Automated test checklist:

- Frontend renders extraction object.
- Buttons are enabled/disabled based on object state.
- Error/warning states render.
- Optional analysis actions do not block object completion.

Exit criteria:

- UI supports object-first product flow: input, extraction, object, actions.

### Phase 5 — Add Topic Discovery Prototype

Objective:

- Add topic input as discovery that produces candidates, then selected extraction objects.

Scope:

- Bounded prototype.
- Candidate review before extraction.
- Minimal synthesis/reporting.

Files/modules likely involved:

- New `backend/search/base.py`
- New `backend/search/youtube.py`
- `backend/app.py`
- `src/App.tsx`

Concrete tasks:

- Add topic search request model.
- Add discovery endpoint or search job.
- Return bounded candidate list.
- Let user select candidates.
- Convert selected candidates into extraction objects.
- Keep synthesis/reporting optional and minimal.

Manual validation checklist:

- Enter topic.
- See candidate videos.
- Select one candidate.
- Selected candidate becomes extraction object.
- Handle no results.
- Confirm candidates are not auto-extracted.

Automated test checklist:

- Search request validation.
- Mock search adapter.
- Candidate normalization.
- Candidate-to-extraction handoff.
- Bounded candidate behavior.

Exit criteria:

- Topic mode follows `Candidates -> Selection -> ExtractionObjects`.
- Topic mode does not become a report-first feature.

### Phase 6 — Add Account/Creator Collection Prototype

Objective:

- Support bounded collection extraction from a creator/channel/account.

Scope:

- Start with YouTube channel/account if feasible.
- Keep bounds small.
- Use candidate selection or confirmation.

Files/modules likely involved:

- YouTube extractor/search modules.
- New collection models if needed.
- `src/App.tsx`

Concrete tasks:

- Accept channel/account URL.
- Discover bounded recent/top videos.
- Show candidates.
- Let user select or confirm a bounded set.
- Convert selected items into extraction objects.
- Add optional aggregate summary later.

Manual validation checklist:

- YouTube channel URL.
- Bounded list of videos.
- Select/extract multiple.
- Collection view shows extraction object list.
- Aggregate summary is optional.

Automated test checklist:

- Channel URL parsing.
- Mock channel candidate discovery.
- Collection job state.
- Multiple extraction object references.
- Candidate selection behavior.

Exit criteria:

- Account mode is a collection of extraction objects.
- Account mode is not framed as competitive analysis by default.

### Phase 7 — Add Second Platform

Objective:

- Prove the schema and minimal extractor model beyond YouTube.

Scope:

- Choose the lowest-risk second platform.
- Reddit is likely a better second platform than TikTok/Instagram if auth and anti-bot complexity remain high.
- Do not add broad multi-platform support all at once.

Files/modules likely involved:

- `backend/extractors/base.py`
- `backend/extractors/registry.py`
- New platform extractor such as `backend/extractors/reddit.py`
- Frontend result rendering updates if needed.

Concrete tasks:

- Add platform URL detection through the extractor registry.
- Normalize second-platform fields into `ExtractionObject`.
- Handle platform-specific missing data through warnings.
- Keep comments optional.
- Keep media variants as reserved/supporting data.

Manual validation checklist:

- Supported second-platform URL.
- URL with unavailable or missing media.
- URL with missing transcript.
- Unsupported/private/deleted case.
- Result object renders consistently.

Automated test checklist:

- URL parsing.
- Extractor selection.
- Mock platform extraction.
- Object normalization.
- Unsupported source shape warnings.

Exit criteria:

- A second platform uses the same extraction object model without special-casing the entire UI.

## 11. Testing Blueprint

Smallest useful test strategy:

Backend unit tests:

- URL validation.
- Platform/host detection.
- YouTube metadata normalization.
- Caption selection.
- VTT parsing.
- Preanalysis.
- Export builders.
- Extraction object lifecycle transitions.

Backend API tests:

- `POST /api/jobs`.
- `GET /api/jobs`.
- `GET /api/jobs/{job_id}`.
- `GET /api/artifacts/{job_id}/{artifact_name}`.
- No-caption partial behavior.
- Unsupported URL rejection.
- Missing `OPENAI_API_KEY` for analysis.

Mocked `yt-dlp` tests:

- Public YouTube metadata with native captions.
- Automatic captions only.
- No captions.
- `yt-dlp` failure.
- Missing metadata fields.

VTT/caption fixtures:

- Basic VTT.
- Multiline cue.
- Duplicate YouTube caption segments.
- HTML tags/entities.
- Unsupported non-VTT format behavior.

Extraction object schema tests:

- Required fields.
- Optional missing fields.
- Raw metadata reference.
- Supporting artifact references.
- Warnings.
- Lifecycle state transitions.
- YouTube raw-to-object transform.

Frontend interaction tests:

- URL submit calls job creation.
- Non-URL with no active object shows URL prompt.
- Active object question calls ask endpoint.
- Object overview renders normalized fields.
- Transcript tab renders segments.
- Analysis button disabled without adequate context.
- Warnings/errors render.

Manual smoke tests:

- Known short YouTube video with captions.
- Known YouTube video with automatic captions.
- Known no-caption YouTube video.
- Invalid URL.
- Unsupported non-YouTube URL.
- Optional OpenAI analysis run, if configured.

Priority before multi-platform expansion:

1. YouTube URL validation.
2. Mocked YouTube extraction.
3. Caption parsing/provenance.
4. Extraction object schema.
5. Lifecycle behavior.
6. API result/artifact behavior.

## 12. Security and Platform Risk Blueprint

SSRF risk:

- Current backend accepts arbitrary `HttpUrl` and passes it to `yt-dlp`.
- Phase 1 should allow only YouTube hosts.
- Later generic URL support should block localhost, private IPs, link-local IPs, metadata service IPs, and suspicious redirects.

Private IP / localhost blocking:

- Required before generic webpage extraction.
- Validate both original host and final redirect target.
- Avoid resolving or fetching arbitrary internal URLs.

Redirects:

- `yt-dlp` and caption downloads may follow URLs.
- Add explicit policy before broad web support.
- Store final canonical URL.

`job_id` / path safety:

- Current artifact route allowlists artifact names, which is good.
- `job_id` should be validated as UUID.
- Avoid accepting path-like values in job IDs.

CORS assumptions:

- Current CORS allows local Vite origins only.
- Good for local dev.
- Production would need explicit origin config.

Authenticated sessions/cookies:

- Do not add account login/session UI yet.
- For future platforms, cookie/session handling should be explicit, local, and platform-scoped.
- Avoid silently encouraging users to bypass platform restrictions.

Platform terms/rate-limit/anti-bot risks:

- `yt-dlp` behavior can break as platforms change.
- TikTok/Instagram may require auth or face anti-bot controls.
- Add platform capability flags later:
  - URL supported
  - search supported
  - comments supported
  - auth required
  - transcript supported
- Add rate limits/backoff only when expansion requires them.

Practical recommendations:

- YouTube allowlist now.
- Structured warnings/errors now.
- Raw metadata support artifact now.
- No proxy/browser automation yet.
- Document platform support honestly.

## 13. What Not To Build Yet

Defer:

- Database migration.
- Distributed queue.
- Plugin marketplace.
- Proxy rotation.
- Large scraping infrastructure.
- Full browser automation.
- Account login/session UI.
- TikTok/Instagram expansion before YouTube extraction object is stable.
- Partial multi-platform support during Phase 1.
- Large competitive analytics dashboard.
- Automatic extraction of hundreds of results.
- Complex ranking engine.
- Cross-source synthesis engine.
- Multi-user auth.
- Billing.
- Report builder.
- Large-scale comment harvesting.
- Creator/account intelligence dashboard as the default product identity.

## 14. Recommended Next Step

The single most practical next implementation phase is Phase 1: Stabilize YouTube URL Extraction.

This phase should make YouTube support strict and reliable, remove overbroad platform promises, strengthen URL validation, preserve raw metadata as a supporting artifact, fix transcript/caption reliability, introduce clear partial extraction semantics, and add the smallest useful test coverage.

Phase 1 is the foundation for the object-first architecture. No platform expansion should happen until YouTube extraction can reliably produce an inspectable, persistent extraction object.
