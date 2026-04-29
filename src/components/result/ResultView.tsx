import {
  ArrowRight,
  CircleAlert,
  CircleDot,
  Database,
  FileJson,
  FileText,
  Loader2,
  MessageSquare,
  RefreshCw,
  Send,
  Sparkles,
  Video,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { isRecord } from '../../artifacts'
import {
  formatCount,
  formatUploadDate,
  getMetadataNumber,
  getMetadataString,
} from '../../metadataFormat'
import type {
  Analysis,
  Artifact,
  ArtifactPayload,
  ArtifactView,
  BackendJob,
  ChatMessage,
  ExtractionObject,
  TranscriptChapter,
  TranscriptSection,
  UsableVideoIntelligence,
} from '../../types'
import type { VideoNavigationState } from '../../videoNavigation'

function truncate(value: string, max: number) {
  if (value.length <= max) return value
  return `${value.slice(0, max - 1)}…`
}

// ---------------- Guided Watch UI ----------------

type YouTubePlayerHandle = {
  seekTo: (seconds: number) => void
  getCurrentTime: () => number
}

type YouTubeIframePlayer = {
  seekTo: (seconds: number, allowSeekAhead: boolean) => void
  getCurrentTime: () => number
  playVideo: () => void
  destroy: () => void
}

declare global {
  interface Window {
    YT?: {
      Player: new (
        el: HTMLElement | string,
        options: Record<string, unknown>,
      ) => YouTubeIframePlayer
    }
    onYouTubeIframeAPIReady?: () => void
    __ytApiPromise?: Promise<void>
  }
}

function loadYouTubeApi(): Promise<void> {
  if (typeof window === 'undefined') return Promise.resolve()
  if (window.__ytApiPromise) return window.__ytApiPromise
  window.__ytApiPromise = new Promise<void>((resolve) => {
    if (window.YT && window.YT.Player) {
      resolve()
      return
    }
    const previous = window.onYouTubeIframeAPIReady
    window.onYouTubeIframeAPIReady = () => {
      previous?.()
      resolve()
    }
    if (!document.querySelector('script[data-youtube-iframe-api]')) {
      const script = document.createElement('script')
      script.src = 'https://www.youtube.com/iframe_api'
      script.async = true
      script.defer = true
      script.dataset.youtubeIframeApi = 'true'
      document.head.appendChild(script)
    }
  })
  return window.__ytApiPromise
}

function YouTubePlayer({
  videoId,
  onReadyHandle,
  onTimeUpdate,
}: {
  videoId: string
  onReadyHandle: (handle: YouTubePlayerHandle) => void
  onTimeUpdate?: (seconds: number) => void
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const playerRef = useRef<YouTubeIframePlayer | null>(null)
  const onReadyHandleRef = useRef(onReadyHandle)
  const onTimeUpdateRef = useRef(onTimeUpdate)

  useEffect(() => {
    onReadyHandleRef.current = onReadyHandle
  }, [onReadyHandle])

  useEffect(() => {
    onTimeUpdateRef.current = onTimeUpdate
  }, [onTimeUpdate])

  useEffect(() => {
    let cancelled = false
    let interval: number | null = null
    const target = containerRef.current
    if (!target || !videoId) return

    target.innerHTML = ''
    const host = document.createElement('div')
    target.appendChild(host)

    void loadYouTubeApi().then(() => {
      if (cancelled || !window.YT) return
      const player = new window.YT.Player(host, {
        videoId,
        playerVars: {
          rel: 0,
          modestbranding: 1,
          playsinline: 1,
        },
        events: {
          onReady: () => {
            if (cancelled) return
            playerRef.current = player
            const handle: YouTubePlayerHandle = {
              seekTo: (seconds: number) => {
                try {
                  player.seekTo(Math.max(0, seconds), true)
                  player.playVideo()
                } catch {
                  /* noop */
                }
              },
              getCurrentTime: () => {
                try {
                  return player.getCurrentTime() ?? 0
                } catch {
                  return 0
                }
              },
            }
            onReadyHandleRef.current(handle)
            interval = window.setInterval(() => {
              try {
                const t = player.getCurrentTime() ?? 0
                onTimeUpdateRef.current?.(t)
              } catch {
                /* noop */
              }
            }, 750)
          },
        },
      })
    })

    return () => {
      cancelled = true
      if (interval !== null) window.clearInterval(interval)
      try {
        playerRef.current?.destroy()
      } catch {
        /* noop */
      }
      playerRef.current = null
      if (target) target.innerHTML = ''
    }
  }, [videoId])

  return <div className="gw-player-frame" ref={containerRef} aria-label="YouTube player" />
}

function decisionVerdict(analysis: Analysis | null): {
  tone: 'watch' | 'skip' | 'caution' | 'pending'
  label: string
  confidence: 'high' | 'medium' | 'low' | null
  reason: string | null
} {
  const verdict = analysis?.verdict
  if (!analysis) return { tone: 'pending', label: 'No analysis yet', confidence: null, reason: null }
  if (!verdict) return { tone: 'pending', label: 'Analysis incomplete', confidence: null, reason: null }
  const confidence = verdict.confidence ?? null
  if (confidence === 'low') {
    return {
      tone: 'caution',
      label: verdict.shouldWatch ? 'Watch with caution' : 'Likely skip',
      confidence,
      reason: verdict.reason ?? null,
    }
  }
  return {
    tone: verdict.shouldWatch ? 'watch' : 'skip',
    label: verdict.shouldWatch ? 'Watch' : 'Skip',
    confidence,
    reason: verdict.reason ?? null,
  }
}

function usableDecision(intelligence: UsableVideoIntelligence): {
  tone: 'watch' | 'skip' | 'caution' | 'pending'
  label: string
  confidence: null
  reason: string | null
} {
  if (intelligence.decision.label === 'watch') {
    return { tone: 'watch', label: 'Watch', confidence: null, reason: intelligence.decision.reason }
  }
  if (intelligence.decision.label === 'reference_only') {
    return { tone: 'caution', label: 'Reference only', confidence: null, reason: intelligence.decision.reason }
  }
  return { tone: 'skip', label: 'Skip', confidence: null, reason: intelligence.decision.reason }
}

function ResultView({
  job,
  metadata,
  extractionObject,
  transcript,
  analysis,
  analysisError,
  isAnalyzing,
  activeView,
  setActiveView,
  activeArtifacts,
  selectedArtifact,
  artifactPayload,
  artifactError,
  onAnalyze,
  messages,
  chatInput,
  setChatInput,
  onSubmitChat,
  isAsking,
  setIsChatOpen,
  onJumpToTranscript,
  transcriptJumpStart,
  transcriptHighlightTerm,
  transcriptJumpToken,
  videoNavigation,
  onNavigate,
  onBack,
}: {
  job: BackendJob
  metadata: Record<string, unknown> | null
  extractionObject: ExtractionObject | null
  transcript: Extract<ArtifactPayload, { type: 'transcript' }> | null
  analysis: Analysis | null
  analysisError: string
  isAnalyzing: boolean
  activeView: ArtifactView
  setActiveView: (view: ArtifactView) => void
  activeArtifacts: Artifact[]
  selectedArtifact: Artifact | null
  artifactPayload: ArtifactPayload | null
  artifactError: string
  onAnalyze: () => void
  messages: ChatMessage[]
  chatInput: string
  setChatInput: (value: string) => void
  onSubmitChat: (event: FormEvent) => Promise<void>
  isAsking: boolean
  setIsChatOpen: (open: boolean) => void
  onJumpToTranscript: (options: { start?: string; term?: string }) => void
  transcriptJumpStart: string | null
  transcriptHighlightTerm: string | null
  transcriptJumpToken: number
  videoNavigation: VideoNavigationState | null
  onNavigate: (jobId: string) => Promise<void>
  onBack: () => void
}) {
  const hasTranscript = Boolean(transcript) || activeArtifacts.some((artifact) => artifact.kind === 'Transcript')
  const hasMetadata = activeArtifacts.some((artifact) => artifact.fileName === 'metadata.json')
  const thumbnailUrl = extractionObject?.thumbnails[0]?.url ?? getMetadataString(metadata, 'thumbnail')
  const uploadedAt = extractionObject?.timestamps.uploaded_at ?? getMetadataString(metadata, 'upload_date')
  const sourceTitle = extractionObject?.title ?? job.title ?? getMetadataString(metadata, 'title') ?? job.url
  const sourceAuthor = extractionObject?.author.name ?? job.creator ?? getMetadataString(metadata, 'channel') ?? 'Unknown creator'
  const sourceUrl = extractionObject?.canonical_url ?? job.url
  const sourceId = extractionObject?.source_id ?? getMetadataString(metadata, 'id')
  const platform = extractionObject?.platform ?? job.platform
  const duration = extractionObject?.duration.display ?? job.duration ?? '—'
  const views = extractionObject?.engagement.views ?? getMetadataNumber(metadata, 'view_count')

  const videoId = platform === 'youtube' && sourceId ? sourceId : null
  const playerRef = useRef<YouTubePlayerHandle | null>(null)
  const [currentTime, setCurrentTime] = useState(0)
  const durationSeconds = extractionObject?.duration.seconds ?? null
  const usableIntelligence = analysis?.usable_intelligence ?? extractionObject?.usable_intelligence ?? null

  const seekVideo = useCallback((seconds: number) => {
    playerRef.current?.seekTo(seconds)
  }, [])

  const handleJump = useCallback(
    (options: { start?: string; term?: string }) => {
      const seconds = parseTimestampSeconds(options.start ?? '')
      if (seconds !== null && playerRef.current) {
        playerRef.current.seekTo(seconds)
      }
      onJumpToTranscript(options)
    },
    [onJumpToTranscript],
  )

  useEffect(() => {
    setIsChatOpen(activeView === 'chat')
  }, [activeView, setIsChatOpen])

  const allWarnings = useMemo(() => {
    const list: Array<{ code: string; message: string; severity: string }> = []
    if (job.status === 'partial') {
      list.push({ code: 'PARTIAL', message: 'Metadata extracted; transcript unavailable.', severity: 'warning' })
    }
    const sourceWarnings = extractionObject?.warnings ?? job.warnings ?? []
    list.push(...sourceWarnings)
    if (analysisError) {
      list.push({ code: 'ANALYSIS_ERROR', message: analysisError, severity: 'error' })
    }
    return list
  }, [extractionObject, job.warnings, analysisError, job.status])

  const platformLabel = platform ? (platform === 'youtube' ? 'YouTube' : platform) : null

  return (
    <section className="result guided-watch">
      {videoNavigation && videoNavigation.total > 1 && (
        <ResultBreadcrumb
          title={sourceTitle}
          navigation={videoNavigation}
          onNavigate={onNavigate}
          onBack={onBack}
        />
      )}

      <div className="gw-body">
          <div className="gw-left">
            <div className="gw-player-wrap">
              {videoId ? (
                <YouTubePlayer
                  videoId={videoId}
                  onReadyHandle={(handle) => { playerRef.current = handle }}
                  onTimeUpdate={setCurrentTime}
                />
              ) : thumbnailUrl ? (
                <a
                  className="gw-player-fallback"
                  href={sourceUrl}
                  target="_blank"
                  rel="noreferrer"
                  aria-label={`Open ${sourceTitle} on YouTube`}
                >
                  <img src={thumbnailUrl} alt="" />
                  <span>Open on YouTube</span>
                </a>
              ) : (
                <div className="gw-player-fallback placeholder">
                  <Video size={22} />
                  <span>Video preview unavailable</span>
                </div>
              )}
            </div>

            <Timeline
              durationSeconds={durationSeconds}
              mustWatch={usableIntelligence?.keyMoments.filter((moment) => moment.type !== 'skippable') ?? analysis?.timeBreakdown?.mustWatch ?? []}
              skippable={usableIntelligence?.keyMoments.filter((moment) => moment.type === 'skippable') ?? analysis?.timeBreakdown?.skippable ?? []}
              keyMoments={usableIntelligence?.keyMoments ?? analysis?.key_moments ?? []}
              currentTime={currentTime}
              onSeek={seekVideo}
            />

            <div className="gw-meta-line" aria-label="Video metadata">
              <p className="gw-compact-meta">
                <span>{sourceAuthor}</span>
                <span aria-hidden="true">·</span>
                <span>{duration}</span>
                <span aria-hidden="true">·</span>
                <span>{formatCount(views)} views</span>
                {uploadedAt ? (
                  <>
                    <span aria-hidden="true">·</span>
                    <span>{formatUploadDate(uploadedAt)}</span>
                  </>
                ) : null}
                {platformLabel ? (
                  <>
                    <span aria-hidden="true">·</span>
                    <span>{platformLabel}</span>
                  </>
                ) : null}
              </p>
              {allWarnings.length > 0 && <WarningChip warnings={allWarnings} />}
            </div>

            <QuickReferenceCard
              intelligence={usableIntelligence}
              analysis={analysis}
              isAnalyzing={isAnalyzing}
              hasTranscript={hasTranscript}
              jobStatus={job.status}
              onSeek={seekVideo}
              onJump={handleJump}
              onShowGuide={() => setActiveView('guide')}
              onAnalyze={onAnalyze}
            />

            <CreateFromVideoButton />
          </div>

          <div className="gw-right">
            <div className="tabs-row">
              <div className="tabs">
                <button
                  className={activeView === 'guide' ? 'active' : ''}
                  type="button"
                  onClick={() => setActiveView('guide')}
                >
                  <Sparkles size={15} />
                  Guide
                </button>
                <button
                  className={activeView === 'chat' ? 'active' : ''}
                  type="button"
                  onClick={() => setActiveView('chat')}
                  disabled={!hasTranscript}
                >
                  <MessageSquare size={15} />
                  Chat
                </button>
                <button
                  className={activeView === 'transcript' ? 'active' : ''}
                  type="button"
                  onClick={() => setActiveView('transcript')}
                  disabled={!hasTranscript}
                >
                  <FileText size={15} />
                  Transcript
                </button>
                <button
                  className={activeView === 'metadata' ? 'active' : ''}
                  type="button"
                  onClick={() => setActiveView('metadata')}
                  disabled={!hasMetadata}
                >
                  <FileJson size={15} />
                  Metadata
                </button>
              </div>
            </div>

            <div className="tab-panel gw-tab-panel">
              {activeView === 'guide' ? (
                <GuideTab
                  intelligence={usableIntelligence}
                  analysis={analysis}
                  currentTime={currentTime}
                  isAnalyzing={isAnalyzing}
                  hasTranscript={hasTranscript}
                  onSeek={seekVideo}
                  onJump={handleJump}
                  onAnalyze={onAnalyze}
                />
              ) : activeView === 'chat' ? (
                <EmbeddedChat
                  messages={messages}
                  chatInput={chatInput}
                  setChatInput={setChatInput}
                  onSubmitChat={onSubmitChat}
                  isAsking={isAsking}
                  hasTranscript={hasTranscript}
                />
              ) : activeView === 'transcript' && transcript ? (
                <ChapterTranscriptView
                  transcript={transcript}
                  jumpStart={transcriptJumpStart}
                  highlightTerm={transcriptHighlightTerm}
                  jumpToken={transcriptJumpToken}
                />
              ) : (
                <ArtifactContent artifact={selectedArtifact} error={artifactError} payload={artifactPayload} />
              )}
            </div>
          </div>
        </div>

    </section>
  )
}

function ChatConversation({ messages }: { messages: ChatMessage[] }) {
  const feedRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    const el = feedRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [messages])

  return (
    <section className="chat-conversation" aria-label="Video conversation">
      <div className="chat-conversation-feed" ref={feedRef}>
        {messages.length === 0 ? (
          <div className="chat-empty">
            <span className="chat-empty-icon">
              <MessageSquare size={20} />
            </span>
            <h3>Extract something specific from this video</h3>
            <p>Answers cite transcript timestamps.</p>
            <div className="chat-empty-examples">
              <span>Turn this into implementation steps</span>
              <span>Find the reusable content angles</span>
              <span>Show only the highest-value moments</span>
              <span>What could I build from this?</span>
            </div>
          </div>
        ) : (
          messages.map((message, index) => (
            <div className={`chat-row ${message.role}`} key={`${message.role}-${index}`}>
              <span className="chat-avatar">
                {message.role === 'assistant' ? <Database size={14} /> : <Video size={14} />}
              </span>
              <ChatBubble message={message} />
            </div>
          ))
        )}
      </div>
    </section>
  )
}

function ChatBubble({ message }: { message: ChatMessage }) {
  if (message.pending) {
    return <div className="pending-answer">{message.text}</div>
  }

  if (message.role === 'user') {
    return <div className="chat-bubble">{message.text}</div>
  }

  return (
    <div className="chat-bubble answer-bubble">
      <p>{message.text}</p>
      {Boolean(message.citations?.length) && (
        <div className="answer-section">
          <strong>Sources</strong>
          {message.citations?.slice(0, 5).map((citation, index) => (
            <article key={`${citation.start}-${index}`}>
              <span>{[citation.start, citation.end].filter(Boolean).join(' - ') || 'Source'}</span>
              <p>{citation.note ?? 'Supporting moment'}</p>
            </article>
          ))}
        </div>
      )}
      {Boolean(message.followups?.length) && (
        <div className="answer-section followups">
          <strong>Follow-ups</strong>
          {message.followups?.slice(0, 3).map((followup) => (
            <p key={followup}>{followup}</p>
          ))}
        </div>
      )}
    </div>
  )
}

function ArtifactContent({
  artifact,
  error,
  payload,
}: {
  artifact: Artifact | null
  error: string
  payload: ArtifactPayload | null
}) {
  if (!artifact) return null

  if (error) {
    return (
      <div className="inline-alert">
        <CircleAlert size={16} />
        {error}
      </div>
    )
  }

  if (!payload) {
    return (
      <div className="empty-artifact">
        <CircleDot size={18} />
        Loading artifact data...
      </div>
    )
  }

  if (payload.type === 'transcript') {
    return <TranscriptView payload={payload} />
  }

  return <MetadataView data={payload.data} />
}

function TranscriptView({ payload }: { payload: Extract<ArtifactPayload, { type: 'transcript' }> }) {
  return (
    <div className="transcript-view">
      <div className="artifact-summary">
        <span>{payload.language}</span>
        <span>{payload.source}</span>
        <span>{payload.segments.length} segments</span>
      </div>
      <div className="transcript-list">
        {payload.segments.map((segment, index) => (
          <article className="transcript-segment" key={`${segment.start}-${index}`}>
            <button type="button">{segment.start}</button>
            <p>{segment.text}</p>
          </article>
        ))}
      </div>
    </div>
  )
}

function ChapterTranscriptView({
  transcript,
  jumpStart,
  highlightTerm,
  jumpToken,
}: {
  transcript: Extract<ArtifactPayload, { type: 'transcript' }>
  jumpStart: string | null
  highlightTerm: string | null
  jumpToken: number
}) {
  const chapters = useMemo(() => buildTranscriptChapters(transcript), [transcript])
  const [activeChapterIndex, setActiveChapterIndex] = useState(0)
  const activeChapter = chapters[Math.min(activeChapterIndex, chapters.length - 1)]
  const sectionLabel = chapters.length && chapters.every((chapter) => chapter.source === 'youtube_chapters')
    ? 'Chapters'
    : 'Sections'
  const readerRef = useRef<HTMLElement | null>(null)
  const activeChapterButtonRef = useRef<HTMLButtonElement | null>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setActiveChapterIndex(0)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [transcript])

  useEffect(() => {
    if (!jumpStart || !chapters.length) return
    const timer = window.setTimeout(() => {
      const target = findChapterIndexForTimestamp(chapters, jumpStart)
      if (target !== -1) {
        setActiveChapterIndex(target)
      }
    }, 0)
    return () => window.clearTimeout(timer)
  }, [jumpStart, jumpToken, chapters])

  useEffect(() => {
    if (readerRef.current) {
      readerRef.current.scrollTop = 0
    }
    if (activeChapterButtonRef.current) {
      activeChapterButtonRef.current.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    }
  }, [activeChapterIndex, jumpToken])

  if (!activeChapter) {
    return <TranscriptView payload={transcript} />
  }

  return (
    <div className="chapter-transcript">
      <aside className="chapter-list" aria-label={`Transcript ${sectionLabel.toLowerCase()}`}>
        {chapters.map((chapter) => {
          const isActive = chapter.index === activeChapter.index
          return (
            <button
              className={isActive ? 'active' : ''}
              key={`${chapter.start}-${chapter.index}`}
              type="button"
              ref={isActive ? activeChapterButtonRef : null}
              onClick={() => setActiveChapterIndex(chapter.index)}
              aria-current={isActive ? 'true' : undefined}
            >
              <span>{chapter.start}</span>
              <strong>{chapter.title}</strong>
              <small>{chapter.end}</small>
            </button>
          )
        })}
        </aside>
        <article className="chapter-reader" ref={readerRef}>
          <div className="chapter-reader-header">
            <h3>{activeChapter.title}</h3>
            <span>{activeChapter.start} - {activeChapter.end}</span>
          </div>
        <p>{renderHighlightedText(activeChapter.text, highlightTerm)}</p>
      </article>
    </div>
  )
}

function findChapterIndexForTimestamp(
  chapters: TranscriptChapter[],
  timestamp: string,
): number {
  const target = parseTimestampSeconds(timestamp)
  if (target === null) return -1
  for (const chapter of chapters) {
    const start = parseTimestampSeconds(chapter.start)
    const end = parseTimestampSeconds(chapter.end)
    if (start === null || end === null) continue
    if (target >= start && target <= end) return chapter.index
  }
  let closest = 0
  let closestDelta = Number.POSITIVE_INFINITY
  for (const chapter of chapters) {
    const start = parseTimestampSeconds(chapter.start)
    if (start === null) continue
    const delta = Math.abs(target - start)
    if (delta < closestDelta) {
      closestDelta = delta
      closest = chapter.index
    }
  }
  return closest
}

function parseTimestampSeconds(timestamp: string): number | null {
  if (!timestamp) return null
  const parts = timestamp.split(':').map((part) => parseFloat(part))
  if (parts.some((part) => Number.isNaN(part))) return null
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2]
  if (parts.length === 2) return parts[0] * 60 + parts[1]
  if (parts.length === 1) return parts[0]
  return null
}

function renderHighlightedText(text: string, term: string | null) {
  if (!term || !term.trim()) return text
  const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const regex = new RegExp(`(${escaped})`, 'gi')
  const parts = text.split(regex)
  const lowered = term.toLowerCase()
  return parts.map((part, index) =>
    part.toLowerCase() === lowered ? (
      <mark className="transcript-highlight" key={index}>{part}</mark>
    ) : (
      <span key={index}>{part}</span>
    ),
  )
}

function buildTranscriptChapters(
  transcript: Extract<ArtifactPayload, { type: 'transcript' }>,
): TranscriptChapter[] {
  const chunks = transcript.sections?.length
    ? transcript.sections
    : buildSemanticTranscriptSections(transcript.segments)

  return disambiguateTranscriptTitles(chunks.map((chunk, index) => ({
    index,
    title: chunk.source === 'youtube_chapters' && chunk.title
      ? chunk.title
      : inferChapterTitle(sectionText(chunk), index),
    start: trimTimestamp(chunk.start),
    end: trimTimestamp(chunk.end),
    text: cleanupChapterText(sectionText(chunk)),
    segments: chunk.segments?.length ? chunk.segments : segmentsInRange(transcript.segments, chunk.start, chunk.end),
    source: chunk.source ?? 'generated',
  })))
}

function buildSemanticTranscriptSections(segments: Array<{ start: string; end: string; text: string }>) {
  const sections: TranscriptSection[] = []
  let current: Array<{ start: string; end: string; text: string }> = []
  let previous: { start: string; end: string; text: string } | null = null

  for (const segment of segments) {
    if (!segment.text.trim()) continue
    if (current.length && shouldStartClientSection(current, previous, segment)) {
      sections.push(clientSectionPayload(current, sections.length))
      current = []
    }
    current.push(segment)
    previous = segment
  }

  if (current.length) {
    sections.push(clientSectionPayload(current, sections.length))
  }

  return sections.length > 1 ? sections : fallbackTranscriptSections(segments)
}

function shouldStartClientSection(
  current: Array<{ start: string; end: string; text: string }>,
  previous: { start: string; end: string; text: string } | null,
  next: { start: string; end: string; text: string },
) {
  if (!previous) return false
  const duration = sectionDuration(current)
  const gap = timestampGap(previous, next)
  if (!isCleanClientBoundary(previous.text, next.text, duration)) return false
  if (gap !== null && gap > 8 && duration >= 20) return true
  if (duration >= 75) return true
  return duration >= 35 && current.length >= 25
}

function clientSectionPayload(segments: Array<{ start: string; end: string; text: string }>, index: number): TranscriptSection {
  const text = mergeSegmentTexts(segments)
  return {
    start: segments[0].start,
    end: segments[segments.length - 1].end,
    title: inferChapterTitle(text, index),
    segments,
    source: 'generated',
  }
}

function fallbackTranscriptSections(segments: Array<{ start: string; end: string; text: string }>) {
  const sections: TranscriptSection[] = []
  for (let index = 0; index < segments.length; index += 90) {
    const slice = segments.slice(index, index + 90).filter((segment) => segment.text.trim())
    if (!slice.length) continue
    sections.push(clientSectionPayload(slice, sections.length))
  }
  return sections
}

function inferChapterTitle(text: string, index: number) {
  const cleaned = cleanTitleSource(firstSentences(text, 3))
  const patternTitle = titleFromKnownPattern(cleaned)
  if (patternTitle) return patternTitle

  const words = titleCandidateWords(cleaned)
  return reconstructConceptTitle(cleaned, words) ?? fallbackConceptTitle(words, index)
}

function cleanTitleSource(text: string) {
  const fillerPhrases = [
    'in this video', "we're going to", 'were going to', 'we are going to',
    'you know', 'okay', 'ok', 'so', 'now', 'well', 'and', 'like', "let's", 'lets',
    'unbelievable', 'impressive', 'really', 'very', 'nice', 'look', 'seems',
    'basically', 'kind of', 'sort of',
  ]
  let cleaned = text.toLowerCase()
  for (const phrase of fillerPhrases) {
    cleaned = cleaned.replace(new RegExp(`\\b${escapeRegExp(phrase)}\\b`, 'g'), ' ')
  }
  return cleaned
    .replace(/\b(\w+)(?:\s+\1\b)+/g, '$1')
    .replace(/[^a-z0-9\s-]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function titleFromKnownPattern(text: string) {
  if (text.includes('future') && text.includes('ai')) return 'Future implications for AI'
  if (
    text.includes('ai') &&
    text.includes('memory') &&
    (text.includes('5 second') || text.includes('5-second') || text.includes('short term') || text.includes('short-term'))
  ) {
    return 'AI short-term memory problem'
  }
  if ((text.includes('fast') || text.includes('speed') || text.includes('responsive')) && (text.includes('memory') || text.includes('accuracy'))) {
    return 'Speed vs accuracy tradeoff'
  }
  if (text.includes('problem') && text.includes('matters')) return 'Problem importance overview'
  if (text.includes('image') && text.includes('model') && /\b(introduc\w*|new|state-of-the-art)\b/.test(text)) {
    return 'Image model introduction'
  }
  if (text.includes('image') && text.includes('consistency')) return 'Image consistency improvements'
  if (text.includes('image') && (text.includes('accuracy') || text.includes('accurate') || text.includes('testing') || text.includes('test'))) {
    return 'Visual accuracy testing'
  }
  if (text.includes('image') && (text.includes('artifact') || text.includes('artifacts'))) return 'Generated image artifacts'
  if (text.includes('image') && (text.includes('detail') || text.includes('details') || text.includes('evaluate') || text.includes('evaluation'))) {
    return 'Image detail evaluation'
  }
  if ((text.includes('action') || text.includes('animation') || (text.includes('damage') && text.includes('reaction'))) && /\b(create|generate|capabilit\w*|entire)\b/.test(text)) {
    return 'Action and animation capabilities'
  }
  return null
}

function titleCandidateWords(text: string) {
  const stopwords = new Set([
    'the', 'a', 'an', 'and', 'or', 'but', 'to', 'of', 'for', 'with', 'that', 'this',
    'these', 'those', 'it', 'its', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'i', 'me', 'my', 'mine', 'we', 'us', 'our', 'ours', 'you', 'your', 'yours', 'they',
    'them', 'their', 'he', 'him', 'his', 'she', 'her', 'what', 'when', 'where', 'why',
    'how', 'does', 'do', 'did', 'not', 'just', 'very', 'really', 'actually', 'basically',
    'going', 'gonna', 'wanna', 'get', 'got', 'feeling', 'talking', 'thing', 'whole',
    'first', 'second', 'third', 'then', 'next', 'show', 'result',
    'unbelievable', 'impressive', 'really', 'very', 'nice', 'look', 'seems',
    'basically', 'kind', 'sort', 'complex', 'immediately', 'front', 'eyeball',
    'state-of-the-art', 'state', 'art', 'produce', 'see', 'highly',
  ])
  const rawWords = Array.from(text.matchAll(/[a-z0-9][a-z0-9-]*/g), (match) => match[0])
    .filter((word) => !stopwords.has(word))
  const words: string[] = []
  let previous = ''
  for (const word of rawWords) {
    if (word === previous) continue
    words.push(word)
    previous = word
  }

  const counts = new Map<string, number>()
  words.forEach((word) => counts.set(word, (counts.get(word) ?? 0) + 1))
  const scored = Array.from(new Set(words)).sort((a, b) => {
    const scoreA = (counts.get(a) ?? 0) * 4 + Math.min(a.length, 10) + conceptBonus(a)
    const scoreB = (counts.get(b) ?? 0) * 4 + Math.min(b.length, 10) + conceptBonus(b)
    return scoreB - scoreA || words.indexOf(a) - words.indexOf(b)
  })
  const selected = new Set(scored.slice(0, 8))
  const result: string[] = []
  const seen = new Set<string>()
  for (const word of words) {
    if (!selected.has(word) || seen.has(word)) continue
    result.push(formatTitleWord(word))
    seen.add(word)
    if (result.length === 6) break
  }
  return result
}

function conceptBonus(word: string) {
  if ([
    'ai', 'memory', 'problem', 'future', 'speed', 'accuracy', 'workflow', 'responsive', 'tradeoff',
    'image', 'model', 'consistency', 'animation', 'action', 'performance', 'capabilities', 'damage', 'reactions',
  ].includes(word)) return 6
  return word.length >= 7 ? 2 : 0
}

function formatTitleWord(word: string) {
  return word === 'ai' ? 'AI' : word
}

function reconstructConceptTitle(text: string, words: string[]) {
  const concept = primaryConcept(words, text)
  const label = conceptLabel(text, concept)
  if (!concept || !label) return null
  return rejectNoisyTitle(`${concept} ${label}`)
}

function primaryConcept(words: string[], text: string) {
  const lowered = new Set(words.map((word) => word.toLowerCase()))
  if (lowered.has('image') && lowered.has('model')) return 'Image model'
  if (lowered.has('image') && lowered.has('consistency')) return 'Image consistency'
  if (lowered.has('ai') && lowered.has('memory')) return 'AI memory'
  if (lowered.has('action') && lowered.has('animation')) return 'Action and animation'
  if (lowered.has('animation')) return 'Animation'
  if (lowered.has('performance')) return 'Performance'
  if (lowered.has('workflow')) return 'Workflow'
  if (lowered.has('memory')) return 'Memory'
  if (lowered.has('image')) return 'Image'
  if (lowered.has('damage') && (text.includes('reaction') || lowered.has('reactions') || text.includes('create'))) {
    return 'Action and animation'
  }
  return words.length ? formatTitleWord(words[0]) : null
}

function conceptLabel(text: string, concept: string | null) {
  if (!concept) return null
  if (/\b(introduc\w*|new|state-of-the-art)\b/.test(text)) return 'introduction'
  if (text.includes('artifact') || text.includes('artifacts')) return 'artifacts'
  if (/\b(accuracy|accurate|testing|test)\b/.test(text)) return 'accuracy testing'
  if (/\b(detail|details|evaluate|evaluation)\b/.test(text)) return 'detail evaluation'
  if (/\b(improv\w*|consistency|responsive|quality|better|accurate)\b/.test(text)) return 'improvements'
  if (/\b(capabilit\w*|can|create|generate|animation|action|reaction|damage)\b/.test(text)) return 'capabilities'
  if (/\b(demo\w*|example|showcase|walkthrough)\b/.test(text)) return 'demonstration'
  if (/\b(problem|limit\w*|memory)\b/.test(text)) return 'limitations'
  if (/\b(mean|why|how|because|explain\w*)\b/.test(text)) return 'explanation'
  return 'overview'
}

function fallbackConceptTitle(words: string[], index: number) {
  if (!words.length) return `Section ${index + 1}`
  const strongKeyword = firstStrongKeyword(words)
  if (!strongKeyword) return `Section ${index + 1}`
  const primary = formatTitleWord(strongKeyword)
  const fallbackLabels: Record<string, string> = {
    Image: 'demonstration',
    memory: 'limitations',
    Memory: 'limitations',
    performance: 'improvements',
    Performance: 'improvements',
    AI: 'capabilities',
    model: 'introduction',
    Model: 'introduction',
    consistency: 'improvements',
    Consistency: 'improvements',
    accuracy: 'testing',
    Accuracy: 'testing',
    detail: 'evaluation',
    Detail: 'evaluation',
    artifacts: 'evaluation',
    Artifacts: 'evaluation',
  }
  return rejectNoisyTitle(`${primary} ${fallbackLabels[primary] ?? 'demonstration'}`) ?? `Section ${index + 1}`
}

function firstStrongKeyword(words: string[]) {
  const weak = new Set(['see', 'highly', 'thing', 'stuff', 'part', 'way', 'use', 'make'])
  return words.find((word) => !weak.has(word.toLowerCase()) && word.length >= 4) ?? null
}

function disambiguateTranscriptTitles(chapters: TranscriptChapter[]) {
  let previousTitle = ''
  return chapters.map((chapter) => {
    if (chapter.source !== 'generated') {
      previousTitle = chapter.title
      return chapter
    }
    if (chapter.title !== previousTitle) {
      previousTitle = chapter.title
      return chapter
    }
    const title = alternateTranscriptTitle(chapter, previousTitle)
    previousTitle = title
    return { ...chapter, title }
  })
}

function alternateTranscriptTitle(chapter: TranscriptChapter, currentTitle: string) {
  const cleaned = cleanTitleSource(firstSentences(mergeSegmentTexts(chapter.segments), 3))
  const candidates = [
    titleFromKnownPattern(cleaned),
    imageSpecificTitle(cleaned),
    reconstructConceptTitle(cleaned, titleCandidateWords(cleaned)),
    fallbackConceptTitle(titleCandidateWords(cleaned).slice(1), 0),
  ]
  return candidates.find((candidate) => candidate && candidate !== currentTitle && !isWeakTitle(candidate)) ?? currentTitle
}

function imageSpecificTitle(text: string) {
  if (!text.includes('image') && !text.includes('visual')) return null
  if (/\b(accuracy|accurate|test|testing)\b/.test(text)) return 'Visual accuracy testing'
  if (text.includes('artifact') || text.includes('artifacts')) return 'Generated image artifacts'
  if (/\b(detail|details|evaluate|evaluation)\b/.test(text)) return 'Image detail evaluation'
  if (text.includes('consistency')) return 'Image model consistency'
  return null
}

function rejectNoisyTitle(title: string) {
  const words = title.split(/\s+/).filter(Boolean)
  const noisy = new Set([
    'you', 'we', 'okay', 'so', 'now', 'well', 'like', 'lets', "let's",
    'unbelievable', 'impressive', 'really', 'very', 'nice', 'look', 'seems',
    'basically', 'kind', 'sort',
  ])
  if (words.length < 2 || words.length > 8) return null
  if (words.some((word) => noisy.has(word.toLowerCase()))) return null
  if (isWeakTitle(title)) return null
  const cleaned = title.replace(/[^A-Za-z0-9 -]/g, '').trim()
  return cleaned && !cleaned.startsWith('AI ') ? `${cleaned[0].toUpperCase()}${cleaned.slice(1)}` : cleaned
}

function isWeakTitle(title: string) {
  const words = title.toLowerCase().split(/\s+/).filter(Boolean)
  const weakPrimary = new Set(['see', 'highly', 'thing', 'stuff', 'part', 'way', 'use', 'make'])
  return words.length === 2 && words[1] === 'overview' && weakPrimary.has(words[0])
}

function escapeRegExp(text: string) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function cleanupChapterText(text: string) {
  return formatChapterParagraphs(text.replace(/\s+/g, ' ').trim())
}

function formatChapterParagraphs(text: string) {
  if (!text) return ''
  const sentences = splitSentences(text)
  if (sentences.length <= 1) return wrapLongTextAsParagraphs(text)

  const paragraphs: string[] = []
  let current: string[] = []
  let wordCount = 0

  for (const sentence of sentences) {
    const words = sentence.split(/\s+/).filter(Boolean).length
    current.push(sentence)
    wordCount += words
    if (current.length >= 3 || wordCount >= 70) {
      paragraphs.push(current.join(' '))
      current = []
      wordCount = 0
    }
  }

  if (current.length) {
    paragraphs.push(current.join(' '))
  }

  return paragraphs.join('\n\n')
}

function splitSentences(text: string) {
  return text
    .split(/(?<=[.!?])\s+(?=[A-Z0-9"'])/)
    .map((sentence) => sentence.trim())
    .filter(Boolean)
}

function wrapLongTextAsParagraphs(text: string) {
  const words = text.split(/\s+/).filter(Boolean)
  const paragraphs = []
  for (let index = 0; index < words.length; index += 90) {
    paragraphs.push(words.slice(index, index + 90).join(' '))
  }
  return paragraphs.join('\n\n')
}

function sectionText(section: { text?: string; segments?: Array<{ text: string }> }) {
  return section.text ?? (section.segments ? mergeSegmentTexts(section.segments) : '')
}

function firstSentences(text: string, limit: number) {
  const parts = text.replace(/\n/g, ' ').split(/(?<=[.!?])\s+/).filter((part) => part.trim())
  return parts.length ? parts.slice(0, limit).join(' ') : text.trim()
}

function segmentsInRange(
  segments: Array<{ start: string; end: string; text: string }>,
  start: string,
  end: string,
) {
  const startSeconds = parseTimestampSeconds(start)
  const endSeconds = parseTimestampSeconds(end)
  if (startSeconds === null || endSeconds === null) return []
  return segments.filter((segment) => {
    const segmentStart = parseTimestampSeconds(segment.start)
    const segmentEnd = parseTimestampSeconds(segment.end)
    return segmentStart !== null && segmentEnd !== null && segmentEnd >= startSeconds && segmentStart <= endSeconds
  })
}

function mergeSegmentTexts(segments: Array<{ text: string }>) {
  const words: string[] = []
  for (const segment of segments) {
    const nextWords = segment.text.replace(/\s+/g, ' ').trim().split(/\s+/).filter(Boolean)
    if (!nextWords.length) continue
    const overlap = overlappingWordCount(words, nextWords)
    words.push(...nextWords.slice(overlap))
  }
  return words.join(' ')
}

function overlappingWordCount(previousWords: string[], nextWords: string[]) {
  const max = Math.min(14, previousWords.length, nextWords.length)
  for (let count = max; count > 0; count -= 1) {
    const previousSlice = previousWords.slice(-count).map(normalizeWord).join(' ')
    const nextSlice = nextWords.slice(0, count).map(normalizeWord).join(' ')
    if (previousSlice === nextSlice) return count
  }
  return 0
}

function normalizeWord(word: string) {
  return word.toLowerCase().replace(/^[^a-z0-9]+|[^a-z0-9]+$/g, '')
}

function sectionDuration(segments: Array<{ start: string; end: string }>) {
  const start = parseTimestampSeconds(segments[0]?.start ?? '')
  const end = parseTimestampSeconds(segments.at(-1)?.end ?? '')
  return start === null || end === null ? 0 : Math.max(0, end - start)
}

function timestampGap(previous: { end: string }, next: { start: string }) {
  const previousEnd = parseTimestampSeconds(previous.end)
  const nextStart = parseTimestampSeconds(next.start)
  return previousEnd === null || nextStart === null ? null : Math.max(0, nextStart - previousEnd)
}

function isCleanClientBoundary(previousText: string, nextText: string, duration: number) {
  if (!previousText.trim() || !nextText.trim()) return false
  if (endsWithContinuation(previousText) || startsMidPhrase(nextText)) return false
  if (/[.!?]["')\]]*$/.test(previousText.trim())) return true
  return duration >= 45 && startsWithTransition(nextText)
}

function startsMidPhrase(text: string) {
  const trimmed = text.trim()
  return Boolean(trimmed) && (trimmed[0] === trimmed[0].toLowerCase() && /[a-z]/i.test(trimmed[0]) || startsWithContinuation(trimmed))
}

function startsWithTransition(text: string) {
  const normalized = normalizeBoundaryText(text)
  const transitions = [
    'okay so', 'ok so', 'all right', 'alright', 'now', 'next', 'then', 'so now',
    "let's", 'lets', 'moving on', 'another', 'finally', 'first', 'second', 'third',
    'here', 'what i want', 'the next', 'but now',
  ]
  return transitions.some((transition) => normalized === transition || normalized.startsWith(`${transition} `))
}

function startsWithContinuation(text: string) {
  const normalized = normalizeBoundaryText(text)
  const continuations = [
    'and', 'but', 'or', 'so', 'because', 'which', 'that', 'this', 'these', 'those',
    'to', 'of', 'for', 'with', 'from', 'in', 'on', 'at', 'as', 'than', 'then the',
  ]
  return continuations.some((word) => normalized === word || normalized.startsWith(`${word} `))
}

function endsWithContinuation(text: string) {
  const words = normalizeBoundaryText(text).split(/\s+/).filter(Boolean)
  const lastWord = words.at(-1)
  return Boolean(lastWord && new Set([
    'and', 'but', 'or', 'so', 'because', 'that', 'which', 'to', 'of', 'for',
    'with', 'from', 'in', 'on', 'at', 'as', 'than', 'the', 'a', 'an',
  ]).has(lastWord))
}

function normalizeBoundaryText(text: string) {
  return text.toLowerCase().replace(/[^a-z0-9'\s]/g, ' ').replace(/\s+/g, ' ').trim()
}

function trimTimestamp(timestamp: string) {
  return timestamp.replace(/^00:/, '').replace(/\.\d+$/, '')
}

const METADATA_GROUPS: Array<{ title: string; keys: string[] }> = [
  {
    title: 'General',
    keys: ['id', 'title', 'fulltitle', 'full_title', 'description'],
  },
  {
    title: 'Author',
    keys: ['uploader', 'uploader_id', 'uploader_url', 'channel', 'channel_id', 'channel_url', 'creator'],
  },
  {
    title: 'Engagement',
    keys: ['view_count', 'like_count', 'dislike_count', 'comment_count', 'average_rating'],
  },
  {
    title: 'Technical',
    keys: [
      'duration',
      'duration_string',
      'upload_date',
      'release_date',
      'release_timestamp',
      'categories',
      'tags',
      'language',
      'thumbnail',
      'thumbnails',
      'chapters',
      'webpage_url',
      'caption_languages',
      'automatic_caption_languages',
    ],
  },
]

function MetadataView({ data }: { data: Record<string, unknown> }) {
  const entries = Object.entries(data).filter(
    ([, value]) => value !== null && value !== undefined && value !== '',
  )
  const entryMap = new Map(entries)

  const groups = METADATA_GROUPS.map((group) => ({
    title: group.title,
    rows: group.keys
      .filter((key) => entryMap.has(key))
      .map((key) => [key, entryMap.get(key) as unknown] as const),
  })).filter((group) => group.rows.length > 0)

  const usedKeys = new Set(groups.flatMap((group) => group.rows.map(([key]) => key)))
  const otherRows = entries.filter(([key]) => !usedKeys.has(key))
  if (otherRows.length) {
    groups.push({ title: 'Other', rows: otherRows })
  }

  return (
    <div className="metadata-view">
      {groups.map((group) => (
        <section className="metadata-group" key={group.title}>
          <h4 className="metadata-group-title">{group.title}</h4>
          <div className="metadata-group-rows">
            {group.rows.map(([key, value]) => (
              <div className="metadata-row" key={key}>
                <span>{key.replaceAll('_', ' ')}</span>
                <div className="metadata-value">{renderMetadataValue(key, value)}</div>
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}

function renderMetadataValue(key: string, value: unknown): ReactNode {
  if (key === 'chapters' && Array.isArray(value)) return <ChapterMetadataList chapters={value} />
  if (key === 'thumbnails' && Array.isArray(value)) return <ThumbnailMetadataGrid thumbnails={value} />
  if ((key === 'caption_languages' || key === 'automatic_caption_languages') && Array.isArray(value)) {
    return <CollapsedMetadataList items={value.map(String)} />
  }
  if (Array.isArray(value)) {
    if (!value.length) return 'None'
    if (value.every((item) => typeof item !== 'object' || item === null)) return value.map(String).join(', ')
    return <pre>{JSON.stringify(value, null, 2)}</pre>
  }
  if (typeof value === 'object' && value !== null) return <pre>{JSON.stringify(value, null, 2)}</pre>
  return String(value)
}

function ChapterMetadataList({ chapters }: { chapters: unknown[] }) {
  const rows = chapters.filter(isRecord)
  if (!rows.length) return 'None'
  return (
    <div className="metadata-table">
      {rows.map((chapter, index) => (
        <div className="metadata-table-row" key={`${chapter.title}-${index}`}>
          <em>{formatChapterTime(chapter.start_time ?? chapter.start)}</em>
          <strong>{String(chapter.title ?? `Chapter ${index + 1}`)}</strong>
          <small>{formatChapterTime(chapter.end_time ?? chapter.end)}</small>
        </div>
      ))}
    </div>
  )
}

function ThumbnailMetadataGrid({ thumbnails }: { thumbnails: unknown[] }) {
  const rows = thumbnails.filter(isRecord).filter((item) => typeof item.url === 'string')
  if (!rows.length) return 'None'
  return (
    <div className="metadata-thumbnails">
      {rows.slice(0, 8).map((thumbnail) => (
        <a href={String(thumbnail.url)} target="_blank" rel="noreferrer" key={String(thumbnail.url)}>
          <img src={String(thumbnail.url)} alt="" loading="lazy" />
          <small>{[thumbnail.width, thumbnail.height].filter(Boolean).join(' x ') || 'preview'}</small>
        </a>
      ))}
    </div>
  )
}

function CollapsedMetadataList({ items }: { items: string[] }) {
  if (!items.length) return 'None'
  return (
    <details className="metadata-collapsed">
      <summary>{items.length} languages</summary>
      <div>{items.join(', ')}</div>
    </details>
  )
}

function formatChapterTime(value: unknown) {
  if (typeof value === 'number') return trimTimestamp(secondsToTimestamp(value))
  if (typeof value === 'string') return value
  return ''
}

function secondsToTimestamp(seconds: number) {
  const safeSeconds = Math.max(0, Math.floor(seconds))
  const hours = Math.floor(safeSeconds / 3600)
  const minutes = Math.floor((safeSeconds % 3600) / 60)
  const secs = safeSeconds % 60
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function WarningChip({ warnings }: { warnings: Array<{ code: string; message: string; severity: string }> }) {
  return (
    <div
      className="gw-warnings"
      tabIndex={0}
      aria-label={`${warnings.length} warning${warnings.length === 1 ? '' : 's'}`}
    >
      <span className="gw-warnings-trigger">
        <CircleAlert size={12} />
        <em>{warnings.length}</em>
      </span>
      <div className="gw-warnings-popover" role="tooltip">
        <p className="eyebrow">Warnings</p>
        {warnings.slice(0, 6).map((warning, index) => (
          <p
            className={`gw-warnings-item sev-${warning.severity || 'warning'}`}
            key={`${warning.code}-${index}`}
          >
            {warning.message}
          </p>
        ))}
      </div>
    </div>
  )
}

function ResultBreadcrumb({
  title,
  navigation,
  onNavigate,
  onBack,
}: {
  title: string
  navigation: VideoNavigationState
  onNavigate: (jobId: string) => Promise<void>
  onBack: () => void
}) {
  return (
    <div className="gw-breadcrumb" aria-label="Selected extraction navigation">
      <button
        type="button"
        className="gw-breadcrumb-button"
        onClick={navigation.previousId ? () => void onNavigate(navigation.previousId as string) : onBack}
      >
        {navigation.previousId ? '← Previous' : '← Back'}
      </button>
      <p className="gw-breadcrumb-title">
        {navigation.index + 1} of {navigation.total}: {truncate(title, 80)}
      </p>
      <button
        type="button"
        className="gw-breadcrumb-button"
        disabled={!navigation.nextId}
        onClick={() => navigation.nextId && void onNavigate(navigation.nextId)}
      >
        Next →
      </button>
    </div>
  )
}

type TimeRange = { start?: string; end?: string; reason?: string; value?: string }
type GuideMoment = {
  start?: string
  end?: string
  title?: string
  detail?: string
  value?: string
  type?: UsableVideoIntelligence['keyMoments'][number]['type']
}

function analysisGuideMoments(analysis: Analysis | null, intelligence: UsableVideoIntelligence | null = null): GuideMoment[] {
  if (intelligence?.keyMoments.length) {
    return intelligence.keyMoments.map((moment) => ({
      start: moment.start,
      end: moment.end,
      title: moment.title,
      detail: moment.value,
      value: moment.value,
      type: moment.type,
    }))
  }
  const explicitMoments = analysis?.key_moments ?? []
  if (explicitMoments.length) return explicitMoments

  const mustWatch = analysis?.timeBreakdown?.mustWatch ?? []
  if (!mustWatch.length) return []
  return mustWatch.map((range, index) => ({
    start: range.start,
    end: range.end,
    title: index === 0 ? 'Best segment to watch first' : `Must-watch segment ${index + 1}`,
    detail: range.reason,
  }))
}

function rangeBoundsSeconds(range: TimeRange, fallbackEnd: number | null) {
  const start = parseTimestampSeconds(range.start ?? '')
  const end = parseTimestampSeconds(range.end ?? '')
  if (start === null) return null
  return {
    start,
    end: end !== null && end > start ? end : Math.min((fallbackEnd ?? start) + 30, (fallbackEnd ?? start + 30)),
  }
}

function Timeline({
  durationSeconds,
  mustWatch,
  skippable,
  keyMoments,
  currentTime,
  onSeek,
}: {
  durationSeconds: number | null
  mustWatch: TimeRange[]
  skippable: TimeRange[]
  keyMoments: GuideMoment[]
  currentTime: number
  onSeek: (seconds: number) => void
}) {
  const fallbackDuration = useMemo(() => {
    const candidates: number[] = []
    for (const item of [...mustWatch, ...skippable]) {
      const end = parseTimestampSeconds(item.end ?? '')
      if (end !== null) candidates.push(end)
    }
    for (const moment of keyMoments) {
      const end = parseTimestampSeconds(moment.end ?? '') ?? parseTimestampSeconds(moment.start ?? '')
      if (end !== null) candidates.push(end)
    }
    return candidates.length ? Math.max(...candidates) : null
  }, [mustWatch, skippable, keyMoments])

  const total = durationSeconds && durationSeconds > 0 ? durationSeconds : fallbackDuration
  const hasMarkers = mustWatch.length > 0 || skippable.length > 0 || keyMoments.length > 0

  if (!total || !hasMarkers) {
    return (
      <div className="gw-timeline empty" aria-hidden="true">
        <div className="gw-timeline-track placeholder" />
        <p className="gw-timeline-legend">Run analysis to see useful moments.</p>
      </div>
    )
  }

  const renderRange = (range: TimeRange, kind: 'must' | 'skip') => {
    const bounds = rangeBoundsSeconds(range, total)
    if (!bounds) return null
    const left = Math.max(0, Math.min(100, (bounds.start / total) * 100))
    const widthPct = Math.max(1, Math.min(100 - left, ((bounds.end - bounds.start) / total) * 100))
    const note = range.reason ?? range.value
    const label = `${kind === 'must' ? 'Useful moment' : 'Lower-value moment'}: ${range.start ?? ''}${range.end ? `–${range.end}` : ''}${note ? ` · ${note}` : ''}`
    return (
      <button
        key={`${kind}-${range.start}-${range.end}`}
        type="button"
        className={`gw-timeline-marker ${kind}`}
        style={{ left: `${left}%`, width: `${widthPct}%` }}
        onClick={() => onSeek(bounds.start)}
        title={label}
        aria-label={label}
      />
    )
  }

  const playheadPct = total > 0 ? Math.max(0, Math.min(100, (currentTime / total) * 100)) : 0

  return (
    <div className="gw-timeline">
      <div className="gw-timeline-track">
        {skippable.map((range) => renderRange(range, 'skip'))}
        {mustWatch.map((range) => renderRange(range, 'must'))}
        {keyMoments.map((moment) => {
          const start = parseTimestampSeconds(moment.start ?? '')
          if (start === null) return null
          const left = Math.max(0, Math.min(100, (start / total) * 100))
          return (
            <button
              key={`moment-${moment.start}-${moment.title}`}
              type="button"
              className="gw-timeline-dot"
              style={{ left: `${left}%` }}
              onClick={() => onSeek(start)}
              title={`${moment.title ?? 'Key moment'} · ${moment.start ?? ''}`}
              aria-label={`Jump to ${moment.title ?? 'key moment'}`}
            />
          )
        })}
        <div className="gw-timeline-playhead" style={{ left: `${playheadPct}%` }} aria-hidden="true" />
      </div>
      <div className="gw-timeline-legend">
        <span><i className="dot must" /> Useful</span>
        <span><i className="dot skip" /> Lower value</span>
        <span><i className="dot moment" /> Key moment</span>
        <span className="gw-timeline-time">{formatSecondsClock(currentTime)} / {formatSecondsClock(total)}</span>
      </div>
    </div>
  )
}

function formatSecondsClock(seconds: number) {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00'
  const total = Math.floor(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
  }
  return `${minutes}:${String(secs).padStart(2, '0')}`
}

function GuideTab({
  intelligence,
  analysis,
  currentTime,
  isAnalyzing,
  hasTranscript,
  onSeek,
  onJump,
  onAnalyze,
}: {
  intelligence: UsableVideoIntelligence | null
  analysis: Analysis | null
  currentTime: number
  isAnalyzing: boolean
  hasTranscript: boolean
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
  onAnalyze: () => void
}) {
  const report = intelligence ?? analysis?.usable_intelligence ?? null
  const moments = useMemo(() => analysisGuideMoments(analysis, report), [analysis, report])

  const activeIndex = useMemo(() => {
    if (!moments.length) return -1
    let candidate = -1
    for (let index = 0; index < moments.length; index += 1) {
      const start = parseTimestampSeconds(moments[index].start ?? '')
      if (start === null) continue
      if (start <= currentTime) candidate = index
      else break
    }
    return candidate
  }, [moments, currentTime])

  if (isAnalyzing) {
    return (
      <div className="gw-empty">
        <p><Loader2 size={14} className="spin" style={{ verticalAlign: 'middle', marginRight: 6 }} />Analyzing video…</p>
      </div>
    )
  }

  if (!report && !analysis) {
    return (
      <div className="gw-empty">
        <p>{hasTranscript
          ? 'Run analysis to extract key moments with what/why and evidence badges.'
          : 'Transcript needed. Once captions are available, you can run analysis to populate the guide.'}
        </p>
        {hasTranscript && (
          <button type="button" className="gw-guide-run" onClick={onAnalyze}>
            <Sparkles size={13} /> Run analysis
          </button>
        )}
      </div>
    )
  }

  return (
    <div className="gw-guide-stack">
      <div className="gw-guide-head">
        <button
          type="button"
          className="gw-guide-regenerate"
          onClick={onAnalyze}
          disabled={!hasTranscript}
          title="Regenerate analysis"
        >
          <RefreshCw size={12} /> Regenerate
        </button>
      </div>
      {report ? (
        <UsableIntelligenceReport intelligence={report} onSeek={onSeek} onJump={onJump} />
      ) : analysis ? (
        <UsableIntelligenceReport intelligence={legacyUsableFromAnalysis(analysis)} onSeek={onSeek} onJump={onJump} />
      ) : null}
      <section className="gw-report-section">
        <div className="gw-report-section-head">
          <h3>Jump to value</h3>
          <p>{moments.length ? `${moments.length} moments` : 'No moments detected'}</p>
        </div>
        {moments.length ? (
          <div className="gw-moments">
            {moments.map((moment, index) => {
              const start = parseTimestampSeconds(moment.start ?? '')
              const isActive = index === activeIndex
              const what = moment.title ?? 'Moment'
              const why = moment.detail ?? moment.value ?? ''
              return (
                <article
                  className={`gw-moment ${isActive ? 'active' : ''}`}
                  key={`${moment.start}-${moment.title ?? index}`}
                >
                  <header className="gw-moment-head">
                    <button
                      type="button"
                      className="gw-moment-time"
                      onClick={() => {
                        if (start !== null) onSeek(start)
                      }}
                      title={start !== null ? `Jump to ${moment.start}` : 'Jump'}
                    >
                      {moment.start ?? '—'}
                    </button>
                    <h4 className="gw-moment-title">{what}</h4>
                  </header>
                  {why && <p className="gw-moment-why">{truncate(why, 220)}</p>}
                  <div className="gw-moment-badges">
                    {moment.type && <span className="gw-badge segment">{formatMomentType(moment.type)}</span>}
                    {moment.end && (
                      <span className="gw-badge range">{moment.start}–{moment.end}</span>
                    )}
                    {isActive && <span className="gw-badge active">Now playing</span>}
                  </div>
                  <div className="gw-moment-actions">
                    <button
                      type="button"
                      className="gw-jump-cta"
                      onClick={() => {
                        if (start !== null) onSeek(start)
                        onJump({ start: moment.start })
                      }}
                      disabled={start === null}
                    >
                      <ArrowRight size={13} />
                      Jump to moment
                    </button>
                  </div>
                </article>
              )
            })}
          </div>
        ) : (
          <p className="gw-report-empty">Use the timeline above to scrub manually, or open the transcript.</p>
        )}
      </section>
    </div>
  )
}

function UsableIntelligenceReport({
  intelligence,
  onSeek,
  onJump,
}: {
  intelligence: UsableVideoIntelligence
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
}) {
  const decision = usableDecision(intelligence)

  return (
    <div className="gw-analysis-report">
      <section className="gw-report-section">
        <div className="gw-report-section-head">
          <h3>{intelligence.decision.headline}</h3>
          <p>{decision.label}</p>
        </div>
        <div className="gw-report-verdict">
          <span className={`gw-report-verdict-pill tone-${decision.tone}`}>
            {decision.label}
          </span>
          <p>{intelligence.decision.reason}</p>
          <div className="gw-report-metrics">
            <span><strong>{intelligence.decision.bestUseCase}</strong> Best use case</span>
          </div>
        </div>
      </section>

      <UsableKnowledgeSection items={intelligence.extractedKnowledge} onSeek={onSeek} onJump={onJump} />
      <UsableActionSection items={intelligence.actionableSteps} onSeek={onSeek} onJump={onJump} />
      <UsableIdeaSection items={intelligence.reusableIdeas} onSeek={onSeek} onJump={onJump} />
      <UsableBuildSection items={intelligence.buildFromThis} />
      <ReportListSection title="Limitations" items={intelligence.limitations} />
    </div>
  )
}

function UsableKnowledgeSection({
  items,
  onSeek,
  onJump,
}: {
  items: UsableVideoIntelligence['extractedKnowledge']
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
}) {
  if (!items.length) return null
  return (
    <section className="gw-report-section">
      <div className="gw-report-section-head">
        <h3>What you can take from this</h3>
        <p>{items.length}</p>
      </div>
      <div className="gw-usable-list">
        {items.map((item, index) => (
          <UsableEvidenceCard
            key={`${item.title}-${index}`}
            title={item.title}
            body={item.explanation}
            evidence={item.evidence}
            onSeek={onSeek}
            onJump={onJump}
          />
        ))}
      </div>
    </section>
  )
}

function UsableActionSection({
  items,
  onSeek,
  onJump,
}: {
  items: UsableVideoIntelligence['actionableSteps']
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
}) {
  if (!items.length) return null
  return (
    <section className="gw-report-section">
      <div className="gw-report-section-head">
        <h3>How to apply it</h3>
        <p>{items.length}</p>
      </div>
      <div className="gw-usable-list">
        {items.map((item, index) => (
          <UsableEvidenceCard
            key={`${item.step}-${index}`}
            title={item.step}
            body={item.detail}
            evidence={item.evidence}
            onSeek={onSeek}
            onJump={onJump}
          />
        ))}
      </div>
    </section>
  )
}

function UsableIdeaSection({
  items,
  onSeek,
  onJump,
}: {
  items: UsableVideoIntelligence['reusableIdeas']
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
}) {
  if (!items.length) return null
  return (
    <section className="gw-report-section">
      <div className="gw-report-section-head">
        <h3>Reusable ideas</h3>
        <p>{items.length}</p>
      </div>
      <div className="gw-usable-list">
        {items.map((item, index) => (
          <UsableEvidenceCard
            key={`${item.title}-${index}`}
            title={item.title}
            body={[item.angle, item.whyItWorks].filter(Boolean).join(' ')}
            evidence={item.evidence}
            onSeek={onSeek}
            onJump={onJump}
          />
        ))}
      </div>
    </section>
  )
}

function UsableBuildSection({ items }: { items: UsableVideoIntelligence['buildFromThis'] }) {
  if (!items.length) return null
  return (
    <section className="gw-report-section">
      <div className="gw-report-section-head">
        <h3>Build from this</h3>
        <p>{items.length}</p>
      </div>
      <div className="gw-usable-list">
        {items.map((item, index) => (
          <article className="gw-usable-card" key={`${item.title}-${index}`}>
            <header>
              <h4>{item.title}</h4>
              {item.difficulty && <span>{item.difficulty}</span>}
            </header>
            <p>{item.description}</p>
            {item.sourceBasis && <em>{item.sourceBasis}</em>}
          </article>
        ))}
      </div>
    </section>
  )
}

function UsableEvidenceCard({
  title,
  body,
  evidence,
  onSeek,
  onJump,
}: {
  title: string
  body: string
  evidence?: { start?: string; end?: string; ref?: string }
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
}) {
  const seconds = parseTimestampSeconds(evidence?.start ?? '')
  return (
    <article className="gw-usable-card">
      <header>
        <h4>{title}</h4>
        {evidence?.start && (
          <button
            type="button"
            onClick={() => {
              if (seconds !== null) onSeek(seconds)
              onJump({ start: evidence.start })
            }}
            disabled={seconds === null}
          >
            {[evidence.start, evidence.end].filter(Boolean).join('-')}
          </button>
        )}
      </header>
      <p>{body}</p>
      {evidence?.ref && <em>{evidence.ref}</em>}
    </article>
  )
}

function ReportListSection({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null
  return (
    <section className="gw-report-section">
      <div className="gw-report-section-head">
        <h3>{title}</h3>
        <p>{items.length}</p>
      </div>
      <ul className="gw-report-list">
        {items.slice(0, 8).map((item, index) => <li key={`${title}-${index}`}>{item}</li>)}
      </ul>
    </section>
  )
}

function formatMomentType(type: NonNullable<GuideMoment['type']>) {
  return type.replace(/_/g, ' ')
}

function legacyUsableFromAnalysis(analysis: Analysis): UsableVideoIntelligence {
  const shouldWatch = analysis.verdict?.shouldWatch
  const label: UsableVideoIntelligence['decision']['label'] = shouldWatch
    ? 'watch'
    : (analysis.claims?.length || analysis.timeBreakdown?.mustWatch?.length)
      ? 'reference_only'
      : 'skip'
  return {
    decision: {
      label,
      headline: shouldWatch ? 'Use the strongest moments from this video.' : 'Use this only as a reference.',
      reason: analysis.verdict?.reason ?? analysis.summary ?? 'Only legacy analysis fields were available.',
      bestUseCase: analysis.replication?.steps?.length
        ? 'Turn the transcript-grounded steps into an implementation checklist.'
        : 'Jump to the strongest timestamped moments.',
    },
    extractedKnowledge: (analysis.learningValue?.whatYouGet ?? []).slice(0, 6).map((item) => ({
      title: truncate(item, 70),
      explanation: item,
    })),
    actionableSteps: (analysis.replication?.steps ?? []).slice(0, 6).map((step) => ({
      step,
      detail: 'This step was preserved from transcript-grounded replication evidence.',
    })),
    reusableIdeas: (analysis.takeaways ?? []).slice(0, 6).map((item) => ({
      title: item.title ?? 'Reusable idea',
      angle: item.detail ?? item.title ?? 'Reusable angle from the analysis.',
    })),
    keyMoments: analysisGuideMoments(analysis).slice(0, 6).flatMap((moment) => {
      if (!moment.start) return []
      return [{
        start: moment.start,
        end: moment.end,
        title: moment.title ?? 'Key moment',
        value: moment.detail ?? 'Timestamped value from legacy analysis.',
        type: 'core_concept' as const,
      }]
    }),
    buildFromThis: [],
    limitations: analysis.learningValue?.whatYouDontGet ?? analysis.uncertainty?.reasons ?? [],
  }
}

// ---------------- Quick reference + Create-from-video ----------------

function QuickReferenceCard({
  intelligence,
  analysis,
  isAnalyzing,
  hasTranscript,
  jobStatus,
  onSeek,
  onJump,
  onShowGuide,
  onAnalyze,
}: {
  intelligence: UsableVideoIntelligence | null
  analysis: Analysis | null
  isAnalyzing: boolean
  hasTranscript: boolean
  jobStatus: BackendJob['status']
  onSeek: (seconds: number) => void
  onJump: (options: { start?: string; term?: string }) => void
  onShowGuide: () => void
  onAnalyze: () => void
}) {
  const decision = intelligence ? usableDecision(intelligence) : decisionVerdict(analysis)
  const mustWatch = intelligence?.keyMoments.filter((moment) => moment.type !== 'skippable') ?? analysis?.timeBreakdown?.mustWatch ?? []
  const bestSegment = mustWatch[0] ?? null
  const allMoments = analysisGuideMoments(analysis, intelligence)
  const moments = allMoments.slice(0, 2)

  let badgeLabel: string = decision.label
  if (decision.tone === 'watch' && bestSegment?.start) {
    const range = bestSegment.end ? `${bestSegment.start}–${bestSegment.end}` : bestSegment.start
    badgeLabel = `Watch first ${range}`
  }

  const reasonText = intelligence?.decision.reason ?? analysis?.verdict?.reason
  const reasonSentence = reasonText
    ? truncate(reasonText.split(/(?<=[.!?])\s+/)[0] ?? reasonText, 160)
    : null

  const bestRangeLabel = bestSegment?.start
    ? bestSegment.end
      ? `${bestSegment.start}–${bestSegment.end}`
      : bestSegment.start
    : null

  if (isAnalyzing) {
    return (
      <section className="gw-quickref compact state-loading" aria-label="Quick reference">
        <p className="gw-quickref-empty"><Loader2 size={14} className="spin" /> Analyzing video…</p>
      </section>
    )
  }

  if (!intelligence && !analysis) {
    const helper = !hasTranscript
      ? jobStatus === 'partial'
        ? 'Transcript unavailable for this video.'
        : 'Waiting for transcript…'
      : 'Run analysis to generate verdict and key moments.'
    return (
      <section className="gw-quickref compact state-empty" aria-label="Quick reference">
        <p className="gw-quickref-empty">{helper}</p>
        {hasTranscript && (
          <button
            type="button"
            className="gw-quickref-run"
            onClick={onAnalyze}
            disabled={!hasTranscript}
          >
            <Sparkles size={13} /> Run analysis
          </button>
        )}
      </section>
    )
  }

  return (
    <section className={`gw-quickref compact tone-${decision.tone}`} aria-label="Quick reference">
      <header className="gw-quickref-row">
        <span className={`gw-quickref-badge tone-${decision.tone}`}>{badgeLabel}</span>
          <span className="gw-quickref-meta">
          {bestRangeLabel ? (
            <>
              <button
                type="button"
                className="gw-quickref-best"
                onClick={() => {
                  const seconds = parseTimestampSeconds(bestSegment?.start ?? '')
                  if (seconds !== null) onSeek(seconds)
                  if (bestSegment?.start) onJump({ start: bestSegment.start })
                }}
                title={`Jump to best segment ${bestRangeLabel}`}
              >
                <strong>{bestRangeLabel}</strong>
              </button>
              <span aria-hidden="true">·</span>
            </>
          ) : null}
          <span><strong>{truncate(intelligence?.decision.bestUseCase ?? 'Open guide for use cases', 80)}</strong></span>
        </span>
      </header>

      {reasonSentence && <p className="gw-quickref-reason">{reasonSentence}</p>}

      {moments.length > 0 && (
        <ul className="gw-quickref-moments">
          {moments.map((moment, index) => {
            const seconds = parseTimestampSeconds(moment.start ?? '')
            return (
              <li key={`${moment.start}-${index}`}>
                <button
                  type="button"
                  className="gw-quickref-moment"
                  onClick={() => {
                    if (seconds !== null) onSeek(seconds)
                    onJump({ start: moment.start })
                  }}
                  disabled={seconds === null}
                >
                  <span className="gw-quickref-moment-time">{moment.start ?? '—'}</span>
                  <span className="gw-quickref-moment-title">{truncate(moment.title ?? 'Moment', 80)}</span>
                </button>
              </li>
            )
          })}
          {allMoments.length > moments.length && (
            <li>
              <button type="button" className="gw-quickref-more" onClick={onShowGuide}>
                See all {allMoments.length} <ArrowRight size={12} />
              </button>
            </li>
          )}
        </ul>
      )}
    </section>
  )
}

function CreateFromVideoButton() {
  const options: Array<{ key: string; label: string }> = [
    { key: 'idea', label: 'Generate original video idea' },
    { key: 'seo', label: 'SEO title + description' },
    { key: 'script', label: 'Draft script' },
    { key: 'thumbnail', label: 'Thumbnail concept' },
  ]

  return (
    <div className="gw-create-button-wrap" aria-label="Create from this video">
      <button
        type="button"
        className="gw-create-button"
        disabled
        aria-disabled="true"
        aria-describedby="gw-create-popover"
      >
        <Sparkles size={13} />
        <span>Create from this video</span>
        <span className="gw-create-soon">Soon</span>
      </button>
      <div className="gw-create-popover" role="tooltip" id="gw-create-popover">
        <p className="eyebrow">Coming soon</p>
        <ul>
          {options.map((option) => (
            <li key={option.key}>{option.label}</li>
          ))}
        </ul>
      </div>
    </div>
  )
}

function EmbeddedChat({
  messages,
  chatInput,
  setChatInput,
  onSubmitChat,
  isAsking,
  hasTranscript,
}: {
  messages: ChatMessage[]
  chatInput: string
  setChatInput: (value: string) => void
  onSubmitChat: (event: FormEvent) => Promise<void>
  isAsking: boolean
  hasTranscript: boolean
}) {
  if (!hasTranscript) {
    return (
      <div className="gw-empty">
        <p>Chat needs a transcript. Once captions are available, you can ask questions about this video.</p>
      </div>
    )
  }
  return (
    <div className="gw-chat-embedded">
      <ChatConversation messages={messages} />
      <form className="gw-chat-input" onSubmit={onSubmitChat}>
        <input
          value={chatInput}
          onChange={(event) => setChatInput(event.target.value)}
          aria-label="Ask about this video"
          placeholder="Extract something specific..."
          disabled={isAsking}
        />
        <button
          type="submit"
          className="chat-send-button"
          disabled={isAsking || !chatInput.trim()}
          aria-label="Send question"
        >
          {isAsking ? <Loader2 size={16} className="spin" /> : <Send size={16} />}
        </button>
      </form>
    </div>
  )
}

export default ResultView
