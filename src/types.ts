export type ArtifactKind = 'Report' | 'Table' | 'Transcript' | 'JSON'
export type DiscoverySource = 'youtube_search' | 'youtube_account' | 'youtube_account_analysis'

export type AccountSource = {
  account_name: string
  account_url: string
  account_id: string | null
  account_handle?: string | null
}

export type BackendJob = {
  id: string
  url: string
  goal: string
  status: 'queued' | 'fetching' | 'extracting' | 'indexed' | 'partial' | 'failed'
  progress: number
  title: string | null
  creator: string | null
  platform: string | null
  duration: string | null
  error: string | null
  artifacts: Array<{
    title: string
    kind: ArtifactKind
    detail: string
    path: string
  }>
  warnings?: Array<{ code: string; message: string; severity: string }>
  search_session_id?: string | null
  discovery_query?: string | null
  discovery_source?: DiscoverySource | null
  account_source?: AccountSource | null
  selected_job_ids?: string[]
  selected_candidate?: SearchResult | null
  extraction_mode?: ExtractionMode
  evidence_sources?: EvidenceSource[]
}

export type SearchResult = {
  title: string
  url: string
  channel: string
  thumbnail: string
  duration: string
  duration_string: string | null
  platform: 'youtube'
  upload_date: string | null
  timestamp: number | null
  view_count: number | null
}

export type SearchResponse = {
  search_id: string | null
  query: string
  source: 'youtube_search'
  candidates: SearchResult[]
}

export type AccountAnalysisStatus = 'queued' | 'collecting' | 'extracting' | 'analyzing' | 'complete' | 'partial' | 'failed'

export type AccountIdentity = {
  name: string
  url: string
  id: string | null
  handle: string | null
}

export type AccountWarning = {
  code: string
  message: string
  severity: string
}

export type AccountMetricTerm = {
  term: string
  count: number
}

export type AccountMetricLink = {
  url: string
  count: number
}

export type AccountMetrics = {
  video_count?: number
  complete_count?: number
  partial_count?: number
  failed_count?: number
  date_range?: {
    oldest: string | null
    newest: string | null
  }
  duration?: {
    average_seconds: number | null
    shortest_seconds: number | null
    longest_seconds: number | null
    duration_count?: number
  }
  engagement?: {
    average_views: number | null
    highest_views: number | null
    lowest_views: number | null
    view_count_count?: number
  }
  title_patterns?: {
    common_terms: AccountMetricTerm[]
    average_title_length: number
    uses_questions_count: number
    uses_caps_count: number
  }
  content_signals?: {
    common_top_terms: AccountMetricTerm[]
    common_links: AccountMetricLink[]
    videos_with_transcripts: number
  }
  analyzed_videos?: Array<{
    url: string
    status: string
    transcript_available: boolean | null
    warning_count: number
  }>
  warnings_summary?: Array<{ code: string; count: number }>
  provenance_summary?: AccountProvenanceSummary
}

export type ExtractionMode = 'yt_dlp' | 'extension' | 'hybrid'

export type EvidenceSource = {
  source: string
  status?: string
  collected_at?: string | null
  warnings?: AccountWarning[]
}

export type FieldProvenance = Record<string, string>

export type MergeDiscrepancy = {
  field: string
  yt_dlp_value?: unknown
  browser_value?: unknown
  chosen_value?: unknown
  chosen_source?: string
  browser_confidence?: string | null
  reason?: string
}

export type AccountProvenanceSummary = {
  total_videos: number
  videos_with_session_evidence: number
  videos_with_hybrid_result: number
  stale_evidence_count: number
  discrepancy_count: number
}

export type AccountAnalysisSummary = {
  provider: string
  model: string
  summary: string
  patterns: string[]
  opportunities: string[]
  risks_or_limitations: string[]
}

export type AccountVideoCandidate = SearchResult & {
  duration_seconds?: number | null
}

export type AccountAnalysisRecord = {
  id: string
  url: string
  platform: 'youtube'
  status: AccountAnalysisStatus
  created_at: string
  updated_at: string
  account: AccountIdentity
  video_candidates: AccountVideoCandidate[]
  job_ids: string[]
  metrics: AccountMetrics
  llm_summary: AccountAnalysisSummary | null
  warnings: AccountWarning[]
  errors: AccountWarning[]
}

export type JobBatchResponse = {
  job_ids: string[]
}

export type Artifact = BackendJob['artifacts'][number] & {
  jobId: string
  fileName: string
}

export type ArtifactPayload =
  | {
      type: 'transcript'
      language: string
      source: string
      format: string
      segments: Array<{ start: string; end: string; text: string }>
      sections?: TranscriptSection[]
    }
  | {
      type: 'metadata'
      data: Record<string, unknown>
    }

export type ChatMessage = {
  role: 'user' | 'assistant'
  text: string
  pending?: boolean
  citations?: Array<{ start?: string; end?: string; note?: string }>
  followups?: string[]
}

export type AskResponse = {
  answer?: string
  citations?: Array<{ start?: string; end?: string; note?: string }>
  followups?: string[]
}

export type ArtifactView = 'guide' | 'chat' | 'transcript' | 'metadata'

export type UiState = 'landing' | 'extracting' | 'collection' | 'result' | 'account-analysis'

export type Preanalysis = {
  stats?: {
    word_count?: number
    segment_count?: number
    estimated_read_minutes?: number
    caption_source?: string
    caption_language?: string
  }
  extraction_quality?: ExtractionQuality
  top_terms?: Array<{ term: string; count: number }>
  important_terms?: Array<{ term: string; count: number }>
  frequent_filler?: Array<{ term: string; count: number }>
  repeated_phrases?: Array<{ phrase: string; count: number }>
  links?: string[]
  candidate_claims?: Array<{ start: string; end: string; text: string }>
  evidence?: {
    keyClaims?: Array<{ id: string; text: string; start: string; end: string; strength: number }>
    keySegments?: Array<{ id: string; text: string; start: string; end: string; score: number }>
    repeatedConcepts?: string[]
    proceduralSteps?: string[]
  }
  signalScoring?: Record<string, unknown>
  timeROIHeuristics?: Record<string, unknown>
  cta_segments?: Array<{ start: string; end: string; text: string }>
  question_segments?: Array<{ start: string; end: string; text: string }>
  high_signal_segments?: Array<{ start: string; end: string; text: string; score?: string }>
  chunks?: Array<{ start: string; end: string; text: string }>
}

export type ExtractionQuality = {
  transcript_source?: string
  caption_kind?: string
  native_captions?: boolean
  automatic_captions?: boolean
  confidence?: string
  raw_segment_count?: number
  clean_segment_count?: number
  deduplicated_segment_count?: number
  removed_filler_segment_count?: number
  detected_issues?: Array<{ code?: string; message?: string; severity?: string }>
}

export type Analysis = {
  usable_intelligence?: UsableVideoIntelligence
  verdict?: {
    shouldWatch?: boolean
    reason?: string
    supportingSignals?: Array<{ type?: 'claim' | 'segment' | 'pattern'; ref?: string; reason?: string }>
    timeToValue?: string
    depth?: 'introductory' | 'intermediate' | 'advanced'
    signalQuality?: 'high' | 'medium' | 'low' | 'broad'
    confidence?: 'high' | 'medium' | 'low'
  }
  learningValue?: {
    whatYouGet?: string[]
    whatYouDontGet?: string[]
    whoItsFor?: string
    prerequisites?: string[]
    confidence?: 'high' | 'medium' | 'low'
  }
  timeBreakdown?: {
    mustWatch?: Array<{ start?: string; end?: string; reason?: string }>
    skippable?: Array<{ start?: string; end?: string; reason?: string }>
    why?: string
    confidence?: 'high' | 'medium' | 'low'
  }
  replication?: {
    steps?: string[]
    tools?: string[]
    difficulty?: string
    riskLevel?: string
    confidence?: 'high' | 'medium' | 'low'
  }
  credibility?: {
    claimsToTrust?: string[]
    claimsToBeCarefulWith?: string[]
    overall?: string
    confidence?: 'high' | 'medium' | 'low'
  }
  creatorStrategy?: {
    hook?: string
    retention?: string
    monetization?: string
    pattern?: string
  }
  contentType?: 'tutorial' | 'review' | 'opinion' | 'news' | 'entertainment'
  uncertainty?: {
    reasons?: string[]
  }
  summary?: string
  videoProfile?: {
    contentType?: string
    audienceLevel?: string
    learningValue?: string
    primaryIntent?: string
    safetySensitivity?: string
  }
  learningAssessment?: {
    usableForLearning?: boolean
    why?: string
    limitations?: string[]
    prerequisites?: string[]
    suggestedFollowups?: string[]
  }
  contentStrategy?: {
    hookType?: string
    retentionDevices?: string[]
    sponsorPlacement?: string
    CTAStyle?: string
    creatorPlaybook?: string[]
  }
  takeaways?: Array<{ title?: string; detail?: string }>
  key_moments?: Array<{ start?: string; end?: string; title?: string; detail?: string }>
  claims?: Array<{ start?: string; claim?: string; evidence?: string; confidence?: string }>
  entities?: Array<{ name?: string; type?: string; context?: string }>
  resources?: Array<{ label?: string; url?: string; context?: string }>
  content_structure?: Array<{ section?: string; purpose?: string; timestamps?: string }>
  recommended_questions?: string[]
  provider?: string
  model?: string
  generated_at?: string
}

export type UsableEvidence = {
  start?: string
  end?: string
  ref?: string
}

export type UsableVideoIntelligence = {
  decision: {
    label: 'watch' | 'skip' | 'reference_only'
    headline: string
    reason: string
    bestUseCase: string
  }
  extractedKnowledge: Array<{
    title: string
    explanation: string
    evidence?: UsableEvidence
  }>
  actionableSteps: Array<{
    step: string
    detail: string
    evidence?: UsableEvidence
  }>
  reusableIdeas: Array<{
    title: string
    angle: string
    whyItWorks?: string
    evidence?: UsableEvidence
  }>
  keyMoments: Array<{
    start: string
    end?: string
    title: string
    value: string
    type: 'core_concept' | 'actionable_step' | 'example' | 'skippable' | 'summary'
  }>
  buildFromThis: Array<{
    title: string
    description: string
    difficulty?: 'easy' | 'medium' | 'hard'
    sourceBasis?: string
  }>
  limitations: string[]
}

export type ExtractionObject = {
  id: string
  job_id: string
  extraction_mode?: ExtractionMode
  evidence_sources?: EvidenceSource[]
  field_provenance?: FieldProvenance
  merge_discrepancies?: MergeDiscrepancy[]
  search_session_id: string | null
  discovery_query: string | null
  discovery_source: DiscoverySource | null
  account_source: AccountSource | null
  selected_candidate: SearchResult | null
  input_url: string
  canonical_url: string
  platform: 'youtube'
  source_type: 'video'
  source_id: string
  title: string | null
  description: string | null
  author: {
    name: string | null
    channel: string | null
    channel_id: string | null
    channel_url: string | null
    uploader_id: string | null
    uploader_url: string | null
  }
  timestamps: {
    uploaded_at: string | null
    published_at: string | null
    extracted_at: string | null
  }
  duration: {
    seconds: number | null
    display: string | null
  }
  thumbnails: Array<{ url: string; width: number | null; height: number | null }>
  engagement: {
    views: number | null
    likes: number | null
    comments: number | null
  }
  transcript: {
    available: boolean
    language: string | null
    source: 'native' | 'automatic' | 'unknown'
    format: string | null
    segment_count: number
    raw_segment_count?: number
    raw_segments?: Array<{ start: string; end: string; text: string }>
    segments: Array<{ start: string; end: string; text: string }>
    clean_segments?: Array<{ start: string; end: string; text: string }>
    extraction_quality?: ExtractionQuality
  }
  sections: TranscriptSection[]
  signals: {
    stats?: Preanalysis['stats']
    top_terms?: Preanalysis['top_terms']
    important_terms?: Preanalysis['important_terms']
    frequent_filler?: Preanalysis['frequent_filler']
    candidate_claims?: Preanalysis['candidate_claims']
    evidence?: Preanalysis['evidence']
    signalScoring?: Preanalysis['signalScoring']
    timeROIHeuristics?: Preanalysis['timeROIHeuristics']
    links?: string[]
    classification?: {
      tags?: string[]
      categories?: string[]
      caption_languages?: string[]
      automatic_caption_languages?: string[]
    }
  }
  artifacts: Array<{ name: string; kind: string }>
  warnings: Array<{ code: string; message: string; severity: string }>
  usable_intelligence?: UsableVideoIntelligence
  status: 'complete' | 'partial' | 'failed'
  created_at: string
  updated_at: string
}

export type TranscriptChapter = {
  index: number
  title: string
  start: string
  end: string
  text: string
  segments: Array<{ start: string; end: string; text: string }>
  source: 'youtube_chapters' | 'generated'
}

export type TranscriptSection = {
  start: string
  end: string
  title: string
  segments: Array<{ start: string; end: string; text: string }>
  source: 'youtube_chapters' | 'generated'
}

export type ExtractionStep = {
  key: string
  label: string
  state: 'done' | 'active' | 'pending' | 'failed'
}

export type CollectionArtifactState = {
  result?: ExtractionObject
  metadata?: Record<string, unknown>
}
