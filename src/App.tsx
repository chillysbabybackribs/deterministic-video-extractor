import {
  ArrowRight,
  Check,
  CircleAlert,
  CircleDot,
  Download,
  Loader2,
  MoreHorizontal,
  Search,
  Video,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import './App.css'
import ResultView from './components/result/ResultView'
import { formatSearchResultMetadata } from './searchResultFormat'
import {
  MAX_SEARCH_SELECTION,
  buildSelectedExtractionRequest,
  toggleSearchSelection,
} from './searchSelection'
import { getVideoNavigationState } from './videoNavigation'
import {
  collectionHeading,
  collectionStatusSummary,
  collectionStatusLabel,
  isCollectionComplete,
} from './collectionView'
import {
  isExtractionObject,
  isJobBatchResponse,
  isRecord,
  isTranscriptPayload,
  normalizeArtifactPayload,
  resultToMetadata,
  resultToTranscript,
} from './artifacts'
import {
  captionWarningLabel,
  collectionUploadDate,
  formatCount,
  formatStatus,
  getMetadataString,
} from './metadataFormat'
import {
  deterministicAccountSummary,
  formatAccountAnalyzedCount,
  formatAccountProvenanceSummary,
  formatAccountStatus,
  formatCompletionRate,
  formatDurationLabel,
  formatTranscriptCoverage,
  formatViewCountLabel,
  hasAccountProvenanceSummary,
  hasAccountDurations,
  hasAccountViewCounts,
} from './accountAnalysisReport'
import type {
  AccountAnalysisRecord,
  AccountAnalysisStatus,
  AccountMetricLink,
  AccountMetricTerm,
  Analysis,
  ArtifactPayload,
  ArtifactView,
  AskResponse,
  BackendJob,
  ChatMessage,
  CollectionArtifactState,
  DiscoverySource,
  ExtractionObject,
  ExtractionStep,
  JobBatchResponse,
  SearchResponse,
  SearchResult,
  UiState,
} from './types'

function App() {
  const [uiState, setUiState] = useState<UiState>('landing')
  const [jobs, setJobs] = useState<BackendJob[]>([])
  const [activeJobId, setActiveJobId] = useState('')
  const [landingInput, setLandingInput] = useState('')
  const [landingError, setLandingError] = useState('')
  const [isStarting, setIsStarting] = useState(false)
  const [searchResults, setSearchResults] = useState<SearchResult[]>([])
  const [activeSearchId, setActiveSearchId] = useState<string | null>(null)
  const [activeSearchQuery, setActiveSearchQuery] = useState('')
  const [activeAccountAnalysisId, setActiveAccountAnalysisId] = useState('')
  const [activeAccountAnalysis, setActiveAccountAnalysis] = useState<AccountAnalysisRecord | null>(null)
  const [hasSearched, setHasSearched] = useState(false)
  const [batchJobIds, setBatchJobIds] = useState<string[]>([])

  const [chatInput, setChatInput] = useState('')
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [, setIsChatOpen] = useState(false)

  const [activeView, setActiveView] = useState<ArtifactView>('guide')
  const [artifactPayload, setArtifactPayload] = useState<ArtifactPayload | null>(null)
  const [artifactError, setArtifactError] = useState('')
  const [extractionObject, setExtractionObject] = useState<ExtractionObject | null>(null)
  const [overviewMetadata, setOverviewMetadata] = useState<Record<string, unknown> | null>(null)
  const [overviewTranscript, setOverviewTranscript] =
    useState<Extract<ArtifactPayload, { type: 'transcript' }> | null>(null)
  const [overviewAnalysis, setOverviewAnalysis] = useState<Analysis | null>(null)
  const [collectionArtifacts, setCollectionArtifacts] = useState<Record<string, CollectionArtifactState>>({})
  const [analysisError, setAnalysisError] = useState('')
  const [isAnalyzing, setIsAnalyzing] = useState(false)
  const [isAsking, setIsAsking] = useState(false)
  const [transcriptJumpStart, setTranscriptJumpStart] = useState<string | null>(null)
  const [transcriptHighlightTerm, setTranscriptHighlightTerm] = useState<string | null>(null)
  const [transcriptJumpToken, setTranscriptJumpToken] = useState(0)
  const [headerSearchInput, setHeaderSearchInput] = useState('')
  const headerSearchRef = useRef<HTMLInputElement | null>(null)

  const activeJob = useMemo(
    () => jobs.find((job) => job.id === activeJobId) ?? null,
    [activeJobId, jobs],
  )
  const activeArtifacts = useMemo(() => {
    if (!activeJob) return []
    return activeJob.artifacts.map((artifact) => ({
      ...artifact,
      jobId: activeJob.id,
      fileName: artifact.path.split('/').at(-1) ?? '',
    }))
  }, [activeJob])
  const selectedArtifact = useMemo(
    () => {
      if (activeView === 'transcript') {
        return activeArtifacts.find((artifact) => artifact.kind === 'Transcript') ?? null
      }
      if (activeView === 'metadata') {
        return activeArtifacts.find((artifact) => artifact.fileName === 'metadata.json') ?? null
      }
      return null
    },
    [activeArtifacts, activeView],
  )
  const isJobInFlight = activeJob ? !['indexed', 'partial', 'failed'].includes(activeJob.status) : false
  const batchJobs = useMemo(
    () => batchJobIds
      .map((jobId) => jobs.find((job) => job.id === jobId))
      .filter((job): job is BackendJob => Boolean(job)),
    [batchJobIds, jobs],
  )
  const collectionJobIds = useMemo(() => {
    if (batchJobIds.length > 1) return batchJobIds
    if ((activeJob?.selected_job_ids ?? []).length > 1) return activeJob?.selected_job_ids ?? []
    return []
  }, [activeJob, batchJobIds])
  const collectionJobs = useMemo(
    () => collectionJobIds
      .map((jobId) => jobs.find((job) => job.id === jobId))
      .filter((job): job is BackendJob => Boolean(job)),
    [collectionJobIds, jobs],
  )
  const activeCollectionJobIds = useMemo(() => {
    if (!activeJob) return []
    if ((activeJob.selected_job_ids ?? []).length > 1) return activeJob.selected_job_ids ?? []
    if (batchJobIds.length > 1 && batchJobIds.includes(activeJob.id)) return batchJobIds
    return []
  }, [activeJob, batchJobIds])
  const videoNavigation = useMemo(
    () => activeJob ? getVideoNavigationState(activeCollectionJobIds, activeJob.id) : null,
    [activeCollectionJobIds, activeJob],
  )
  const collectionQuery = useMemo(() => {
    for (const job of collectionJobs) {
      const query = job.discovery_query ?? collectionArtifacts[job.id]?.result?.discovery_query
      if (query) return query
    }
    return ''
  }, [collectionArtifacts, collectionJobs])

  const fetchJob = useCallback(async (jobId: string): Promise<BackendJob | null> => {
    try {
      const response = await fetch(`/api/jobs/${jobId}`)
      if (!response.ok) return null
      return (await response.json()) as BackendJob
    } catch {
      return null
    }
  }, [])

  const fetchAccountAnalysis = useCallback(async (analysisId: string): Promise<AccountAnalysisRecord | null> => {
    try {
      const response = await fetch(`/api/account-analysis/${analysisId}`)
      if (!response.ok) return null
      return (await response.json()) as AccountAnalysisRecord
    } catch {
      return null
    }
  }, [])

  const refreshJobsList = useCallback(async () => {
    try {
      const response = await fetch('/api/jobs')
      if (!response.ok) throw new Error(`Backend returned ${response.status}`)
      const nextJobs = (await response.json()) as BackendJob[]
      setJobs(nextJobs)
      return nextJobs
    } catch {
      return null
    }
  }, [])

  const navigateToJob = useCallback(async (jobId: string) => {
    const nextJob = jobs.find((job) => job.id === jobId) ?? null
    if (!nextJob) {
      const fetchedJob = await fetchJob(jobId)
      if (!fetchedJob) return
      setJobs((current) => mergeJobs(current, [fetchedJob]))
    }
    setActiveJobId(jobId)
    setActiveView('guide')
    setIsChatOpen(false)
  }, [fetchJob, jobs])

  const openCollectionJob = useCallback(async (jobId: string) => {
    await navigateToJob(jobId)
    setUiState('result')
  }, [navigateToJob])

  const backToCollection = useCallback(() => {
    if (collectionJobIds.length <= 1) return
    setUiState('collection')
    setActiveView('guide')
    setIsChatOpen(false)
  }, [collectionJobIds])

  useEffect(() => {
    if (uiState !== 'extracting' || !activeJobId) return
    let cancelled = false

    async function tick() {
      if (batchJobIds.length > 1) {
        const nextJobs = await Promise.all(batchJobIds.map((jobId) => fetchJob(jobId)))
        if (cancelled) return
        const foundJobs = nextJobs.filter((job): job is BackendJob => Boolean(job))
        if (foundJobs.length) {
          setJobs((current) => mergeJobs(current, foundJobs))
        }
        const allBatchJobsLoaded = foundJobs.length === batchJobIds.length
        const allBatchJobsDone = allBatchJobsLoaded
          && foundJobs.every((job) => ['indexed', 'partial', 'failed'].includes(job.status))
        if (allBatchJobsDone) {
          setActiveJobId(batchJobIds[0])
          setUiState('collection')
          setActiveView('guide')
        }
        return
      }

      const job = await fetchJob(activeJobId)
      if (cancelled) return
      if (job) {
        setJobs((current) => {
          const idx = current.findIndex((item) => item.id === job.id)
          if (idx === -1) return [job, ...current]
          const copy = current.slice()
          copy[idx] = job
          return copy
        })
        if (job.status === 'indexed' || job.status === 'partial') {
          setUiState('result')
          setActiveView('guide')
        }
      }
    }

    void tick()
    const timer = window.setInterval(() => {
      void tick()
    }, 1500)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [uiState, activeJobId, batchJobIds, fetchJob])

  useEffect(() => {
    if (uiState !== 'account-analysis' || !activeAccountAnalysisId) return
    let cancelled = false

    async function tick() {
      const analysis = await fetchAccountAnalysis(activeAccountAnalysisId)
      if (cancelled || !analysis) return
      setActiveAccountAnalysis(analysis)
    }

    void tick()
    const timer = window.setInterval(() => {
      const currentStatus = activeAccountAnalysis?.status
      if (currentStatus && !isAccountAnalysisInFlight(currentStatus)) return
      void tick()
    }, 1800)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [activeAccountAnalysis?.status, activeAccountAnalysisId, fetchAccountAnalysis, uiState])

  useEffect(() => {
    if (uiState !== 'result' || !activeJob) return
    if (!isJobInFlight) return
    const timer = window.setInterval(() => {
      void refreshJobsList()
    }, 2200)
    return () => window.clearInterval(timer)
  }, [uiState, activeJob, isJobInFlight, refreshJobsList])

  useEffect(() => {
    if (uiState !== 'result' || !videoNavigation) return
    const nav = videoNavigation

    function handleKeyDown(event: KeyboardEvent) {
      if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) return
      if (event.key === 'ArrowLeft' && nav.previousId) {
        event.preventDefault()
        void navigateToJob(nav.previousId)
      }
      if (event.key === 'ArrowRight' && nav.nextId) {
        event.preventDefault()
        void navigateToJob(nav.nextId)
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [uiState, videoNavigation, navigateToJob])

  useEffect(() => {
    if (uiState !== 'collection' || collectionJobIds.length <= 1) return
    let cancelled = false
    const controller = new AbortController()

    async function tick() {
      const nextJobs = await Promise.all(collectionJobIds.map((jobId) => fetchJob(jobId)))
      if (cancelled) return
      const foundJobs = nextJobs.filter((job): job is BackendJob => Boolean(job))
      if (foundJobs.length) {
        setJobs((current) => mergeJobs(current, foundJobs))
      }

      const artifactEntries = await Promise.all(collectionJobIds.map(async (jobId) => {
        const job = foundJobs.find((item) => item.id === jobId) ?? jobs.find((item) => item.id === jobId) ?? null
        const [result, metadata] = await Promise.all([
          fetchJobArtifactIfAvailable(job, jobId, 'result.json', controller.signal),
          fetchJobArtifactIfAvailable(job, jobId, 'metadata.json', controller.signal),
        ])
        return [
          jobId,
          {
            result: isExtractionObject(result) ? result : undefined,
            metadata: isRecord(metadata) ? metadata : undefined,
          },
        ] as const
      }))
      if (cancelled) return
      setCollectionArtifacts((current) => {
        const next = { ...current }
        for (const [jobId, artifacts] of artifactEntries) {
          next[jobId] = {
            result: artifacts.result ?? current[jobId]?.result,
            metadata: artifacts.metadata ?? current[jobId]?.metadata,
          }
        }
        return next
      })
    }

    void tick()
    const timer = window.setInterval(() => {
      void tick()
    }, 1800)
    return () => {
      cancelled = true
      controller.abort()
      window.clearInterval(timer)
    }
  }, [collectionJobIds, fetchJob, jobs, uiState])

  useEffect(() => {
    if (!activeJob) {
      setExtractionObject(null)
      setOverviewMetadata(null)
      setOverviewTranscript(null)
      setOverviewAnalysis(null)
      return
    }

    const controller = new AbortController()
    async function loadOverviewArtifacts() {
      if (!activeJob) return
      const result = await fetchJobArtifactIfAvailable(activeJob, activeJob.id, 'result.json', controller.signal)
      const metadata = await fetchJobArtifactIfAvailable(activeJob, activeJob.id, 'metadata.json', controller.signal)
      const analysis = await fetchJobArtifactIfAvailable(activeJob, activeJob.id, 'analysis.json', controller.signal)
      if (isExtractionObject(result)) {
        setExtractionObject(result)
        setOverviewMetadata(resultToMetadata(result, isRecord(metadata) ? metadata : null))
        setOverviewTranscript(resultToTranscript(result))
      } else {
        const transcript = await fetchJobArtifactIfAvailable(activeJob, activeJob.id, 'transcript.json', controller.signal)
        setExtractionObject(null)
        setOverviewMetadata(isRecord(metadata) ? metadata : null)
        setOverviewTranscript(isTranscriptPayload(transcript) ? { type: 'transcript', ...transcript } : null)
      }
      setOverviewAnalysis(isRecord(analysis) ? (analysis as Analysis) : null)
    }

    void loadOverviewArtifacts()
    return () => controller.abort()
  }, [activeJob])

  useEffect(() => {
    if (!selectedArtifact) {
      setArtifactPayload(null)
      setArtifactError('')
      return
    }

    const artifact = selectedArtifact
    const controller = new AbortController()
    async function loadArtifact() {
      try {
        setArtifactError('')
        const response = await fetch(
          `/api/artifacts/${artifact.jobId}/${artifact.fileName}`,
          { signal: controller.signal },
        )
        if (!response.ok) throw new Error(`Could not load artifact ${response.status}`)
        const data = await response.json()
        setArtifactPayload(normalizeArtifactPayload(artifact.fileName, data))
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return
        setArtifactPayload(null)
        setArtifactError(error instanceof Error ? error.message : 'Could not load artifact')
      }
    }

    void loadArtifact()
    return () => controller.abort()
  }, [selectedArtifact])

  function resetToLanding() {
    setUiState('landing')
    setActiveJobId('')
    setLandingInput('')
    setLandingError('')
    setSearchResults([])
    setActiveSearchId(null)
    setActiveSearchQuery('')
    setActiveAccountAnalysisId('')
    setActiveAccountAnalysis(null)
    setHasSearched(false)
    setBatchJobIds([])
    setMessages([])
    setIsChatOpen(false)
    setActiveView('guide')
    setExtractionObject(null)
    setOverviewMetadata(null)
    setOverviewTranscript(null)
    setOverviewAnalysis(null)
    setCollectionArtifacts({})
    setAnalysisError('')
    setTranscriptJumpStart(null)
    setTranscriptHighlightTerm(null)
  }

  function jumpToTranscript(options: { start?: string; term?: string }) {
    setTranscriptJumpStart(options.start ?? null)
    setTranscriptHighlightTerm(options.term ?? null)
    setTranscriptJumpToken((token) => token + 1)
    setActiveView('transcript')
  }

  function jobErrorMessage(payload: unknown, fallback: string) {
    if (!isRecord(payload)) return fallback
    const detail = payload.detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (!isRecord(item)) return ''
          const path = Array.isArray(item.loc) ? item.loc.join('.') : ''
          const message = typeof item.msg === 'string' ? item.msg : ''
          return [path, message].filter(Boolean).join(': ')
        })
        .filter(Boolean)
        .join('; ') || fallback
    }
    return fallback
  }

  async function startExtraction(rawText: string, context?: {
    searchSessionId: string | null
    discoveryQuery: string
    discoverySource: DiscoverySource
    selectedCandidate: SearchResult
  }) {
    const text = rawText.trim()
    const url = extractFirstUrl(text)
    if (!url) {
      await searchTopic(text)
      return
    }
    if (!context && isYouTubeAccountUrl(url)) {
      await startAccountAnalysis(url)
      return
    }

    setLandingError('')
    setIsStarting(true)
    setSearchResults([])
    setHasSearched(false)
    try {
      const body: Record<string, unknown> = {
        url,
        goal: 'Extract structured data from this video.',
      }
      if (context?.searchSessionId) {
        body.search_session_id = context.searchSessionId
        body.discovery_query = context.discoveryQuery
        body.discovery_source = context.discoverySource
        body.selected_candidate = context.selectedCandidate
      }
      const response = await fetch('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        throw new Error(jobErrorMessage(payload, `Backend returned ${response.status}`))
      }
      const job = (await response.json()) as BackendJob
      setJobs((current) => [job, ...current.filter((item) => item.id !== job.id)])
      setActiveJobId(job.id)
      setBatchJobIds([])
      setMessages([])
      setActiveView('guide')
      setUiState('extracting')
      setActiveSearchId(null)
      setActiveSearchQuery('')
      setActiveAccountAnalysisId('')
      setActiveAccountAnalysis(null)
    } catch (error) {
      setLandingError(
        error instanceof Error
          ? `Could not start extraction: ${error.message}`
          : 'Could not start extraction. Check the backend.',
      )
    } finally {
      setIsStarting(false)
    }
  }

  async function startSelectedExtractions(candidates: SearchResult[]) {
    if (!candidates.length) return
    if (candidates.length > MAX_SEARCH_SELECTION) {
      setLandingError(`Select up to ${MAX_SEARCH_SELECTION} videos`)
      return
    }

    setLandingError('')
    setIsStarting(true)
    setSearchResults([])
    setHasSearched(false)
    try {
      const response = await fetch('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildSelectedExtractionRequest(candidates, {
          searchSessionId: activeSearchId,
          discoveryQuery: activeSearchQuery,
          discoverySource: 'youtube_search',
        })),
      })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        throw new Error(jobErrorMessage(payload, `Backend returned ${response.status}`))
      }
      const payload = await response.json() as JobBatchResponse | BackendJob
      if (!isJobBatchResponse(payload)) {
        throw new Error('Selected extraction did not return job_ids. Restart the API server so /api/jobs uses the multi-URL batch route.')
      }
      const jobIds = payload.job_ids
      const createdJobs = (await Promise.all(jobIds.map((jobId) => fetchJob(jobId))))
        .filter((job): job is BackendJob => Boolean(job))
      setJobs((current) => mergeJobs(current, createdJobs))
      setActiveJobId(jobIds[0] ?? '')
      setBatchJobIds(jobIds)
      setMessages([])
      setActiveView('guide')
      setUiState('collection')
      setActiveSearchId(null)
      setActiveSearchQuery('')
    } catch (error) {
      setLandingError(
        error instanceof Error
          ? `Could not start extraction: ${error.message}`
          : 'Could not start extraction. Check the backend.',
      )
    } finally {
      setIsStarting(false)
    }
  }

  async function searchTopic(query: string) {
    const text = query.trim()
    if (!text) {
      setLandingError('Enter a YouTube URL or topic')
      setSearchResults([])
      setActiveSearchId(null)
      setActiveSearchQuery('')
      setHasSearched(false)
      return
    }

    setLandingError('')
    setIsStarting(true)
    setHasSearched(false)
    try {
      const response = await fetch('/api/search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: text }),
      })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        const detail = payload.detail
        const message = typeof detail === 'string'
          ? detail
          : detail?.message ?? `Backend returned ${response.status}`
        throw new Error(message)
      }
      const payload = await response.json() as SearchResponse | SearchResult[]
      const searchResponse = Array.isArray(payload)
        ? { search_id: null, query: text, source: 'youtube_search' as const, candidates: payload }
        : payload
      setSearchResults(searchResponse.candidates)
      setActiveSearchId(searchResponse.search_id)
      setActiveSearchQuery(searchResponse.query)
      setHasSearched(true)
    } catch (error) {
      setSearchResults([])
      setActiveSearchId(null)
      setActiveSearchQuery('')
      setLandingError(
        error instanceof Error
          ? `Could not search topic: ${error.message}`
          : 'Could not search topic. Check the backend.',
      )
    } finally {
      setIsStarting(false)
    }
  }

  async function startAccountAnalysis(url: string) {
    const accountUrl = normalizeInputUrl(url)
    setLandingError('')
    setIsStarting(true)
    setHasSearched(false)
    setSearchResults([])
    setActiveSearchId(null)
    setActiveSearchQuery('')
    setBatchJobIds([])
    setActiveJobId('')
    try {
      const response = await fetch('/api/account-analysis', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: accountUrl, limit: 10 }),
      })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        const detail = payload.detail
        const message = typeof detail === 'string'
          ? detail
          : detail?.message ?? `Backend returned ${response.status}`
        throw new Error(message)
      }
      const analysis = await response.json() as AccountAnalysisRecord
      setActiveAccountAnalysisId(analysis.id)
      setActiveAccountAnalysis(analysis)
      setUiState('account-analysis')
    } catch (error) {
      setActiveAccountAnalysisId('')
      setActiveAccountAnalysis(null)
      setLandingError(
        error instanceof Error
          ? `Could not start account audit: ${error.message}`
          : 'Could not start account audit. Check the backend.',
      )
    } finally {
      setIsStarting(false)
    }
  }

  async function askActiveVideo(question: string) {
    if (!activeJob) return
    setIsAsking(true)
    setMessages((current) => [
      ...current,
      { role: 'user', text: question },
      { role: 'assistant', text: 'Processing answer', pending: true },
    ])
    try {
      const response = await fetch(`/api/jobs/${activeJob.id}/ask`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question }),
      })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        throw new Error(payload.detail ?? `Question failed ${response.status}`)
      }
      const answer = (await response.json()) as AskResponse
      setMessages((current) => replacePendingMessage(current, {
        role: 'assistant',
        text: answer.answer ?? 'I could not find a supported answer.',
        citations: answer.citations ?? [],
        followups: answer.followups ?? [],
      }))
    } catch (error) {
      setMessages((current) => replacePendingMessage(current, {
        role: 'assistant',
        text: error instanceof Error ? error.message : 'Could not answer this question.',
      }))
    } finally {
      setIsAsking(false)
    }
  }

  async function submitChat(event: FormEvent) {
    event.preventDefault()
    const text = chatInput.trim()
    if (!text || !activeJob) return
    setChatInput('')
    await askActiveVideo(text)
  }

  async function runAnalysis() {
    if (!activeJob) return
    setIsAnalyzing(true)
    setAnalysisError('')
    try {
      const response = await fetch(`/api/jobs/${activeJob.id}/analyze`, { method: 'POST' })
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}))
        throw new Error(payload.detail ?? `Analysis failed ${response.status}`)
      }
      const analysis = (await response.json()) as Analysis
      setOverviewAnalysis(analysis)
      if ((analysis.key_moments?.length ?? 0) > 0) {
        setActiveView('guide')
      }
      await refreshJobsList()
    } catch (error) {
      setAnalysisError(error instanceof Error ? error.message : 'Could not run analysis')
    } finally {
      setIsAnalyzing(false)
    }
  }

  function exportActiveJob(kind: 'markdown' | 'json' | 'transcript.txt' | 'transcript_chapters.md' | 'claims.csv' | 'key_moments.csv') {
    if (!activeJob) return
    window.open(`/api/jobs/${activeJob.id}/export/${kind}`, '_blank', 'noopener,noreferrer')
  }

  async function submitHeaderSearch(rawText: string) {
    const text = rawText.trim()
    if (!text) return
    const url = extractFirstUrl(text)
    setLandingInput(text)
    if (!url) {
      setUiState('landing')
    }
    await startExtraction(text)
    setHeaderSearchInput('')
  }

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        if (!headerSearchRef.current) return
        event.preventDefault()
        headerSearchRef.current.focus()
        headerSearchRef.current.select()
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [])

  const hasActiveTranscript = useMemo(
    () => Boolean(overviewTranscript) || (activeJob?.artifacts ?? []).some((artifact) => artifact.kind === 'Transcript'),
    [overviewTranscript, activeJob],
  )

  return (
    <main className={`app-shell state-${uiState}`}>
      <CommandHeader
        uiState={uiState}
        onBrandClick={resetToLanding}
        searchValue={headerSearchInput}
        onSearchChange={setHeaderSearchInput}
        onSearchSubmit={submitHeaderSearch}
        searchInputRef={headerSearchRef}
        isStarting={isStarting}
        showSearch={uiState !== 'landing'}
        showExport={uiState === 'result' && Boolean(activeJob)}
        hasTranscript={hasActiveTranscript}
        hasAnalysis={Boolean(overviewAnalysis)}
        onExport={exportActiveJob}
      />

      {uiState === 'landing' && (
        <LandingView
          input={landingInput}
          onChange={setLandingInput}
          onSubmit={startExtraction}
          onSubmitSelected={startSelectedExtractions}
          error={landingError}
          isStarting={isStarting}
          results={searchResults}
          searchId={activeSearchId}
          searchQuery={activeSearchQuery}
          hasSearched={hasSearched}
        />
      )}

      {uiState === 'extracting' && (
        <ExtractionProgressView
          job={activeJob}
          batchJobs={batchJobs}
          batchCount={batchJobIds.length}
          metadata={overviewMetadata}
          transcript={overviewTranscript}
          onRestart={resetToLanding}
          onSelectJob={(jobId) => {
            setActiveJobId(jobId)
            const job = jobs.find((item) => item.id === jobId)
            if (job && ['indexed', 'partial', 'failed'].includes(job.status)) {
              setUiState('result')
              setActiveView('guide')
            }
          }}
        />
      )}

      {uiState === 'collection' && (
        <CollectionView
          jobs={collectionJobs}
          jobIds={collectionJobIds}
          artifacts={collectionArtifacts}
          query={collectionQuery}
          onOpenJob={openCollectionJob}
        />
      )}

      {uiState === 'account-analysis' && (
        <AccountAnalysisView analysis={activeAccountAnalysis} />
      )}

      {uiState === 'result' && activeJob && (
        <ResultView
          job={activeJob}
          metadata={overviewMetadata}
          extractionObject={extractionObject}
          transcript={overviewTranscript}
          analysis={overviewAnalysis}
          analysisError={analysisError}
          isAnalyzing={isAnalyzing}
          activeView={activeView}
          setActiveView={setActiveView}
          activeArtifacts={activeArtifacts}
          selectedArtifact={selectedArtifact}
          artifactPayload={artifactPayload}
          artifactError={artifactError}
          onAnalyze={runAnalysis}
          messages={messages}
          chatInput={chatInput}
          setChatInput={setChatInput}
          onSubmitChat={submitChat}
          isAsking={isAsking}
          setIsChatOpen={setIsChatOpen}
          onJumpToTranscript={jumpToTranscript}
          transcriptJumpStart={transcriptJumpStart}
          transcriptHighlightTerm={transcriptHighlightTerm}
          transcriptJumpToken={transcriptJumpToken}
          videoNavigation={videoNavigation}
          onNavigate={navigateToJob}
          onBack={backToCollection}
        />
      )}
    </main>
  )
}

function LandingView({
  input,
  onChange,
  onSubmit,
  onSubmitSelected,
  error,
  isStarting,
  results,
  searchId,
  searchQuery,
  hasSearched,
}: {
  input: string
  onChange: (value: string) => void
  onSubmit: (text: string, context?: {
    searchSessionId: string | null
    discoveryQuery: string
    discoverySource: DiscoverySource
    selectedCandidate: SearchResult
  }) => Promise<void>
  onSubmitSelected: (candidates: SearchResult[]) => Promise<void>
  error: string
  isStarting: boolean
  results: SearchResult[]
  searchId: string | null
  searchQuery: string
  hasSearched: boolean
}) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const inputUrl = extractFirstUrl(input)
  const inputHasUrl = Boolean(inputUrl)
  const inputHasAccountUrl = inputHasUrl && isYouTubeAccountUrl(inputUrl)
  const inputIsEmpty = !input.trim()
  const [selectedUrls, setSelectedUrls] = useState<string[]>([])
  const visibleSelectedUrls = selectedUrls.filter((url) => results.some((result) => result.url === url))
  const selectedCandidates = results.filter((result) => visibleSelectedUrls.includes(result.url))

  useEffect(() => {
    inputRef.current?.focus()
  }, [])

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (isStarting) return
    void onSubmit(input)
  }

  function toggleResultSelection(url: string) {
    setSelectedUrls((current) => toggleSearchSelection(
      current.filter((item) => results.some((result) => result.url === item)),
      url,
    ))
  }

  return (
    <section className="landing">
      <div className="landing-content">
        <div className="landing-logo" aria-hidden="true">
          <Video size={22} />
        </div>
        <h1 className="landing-headline">Turn any video into structured data</h1>
        <form className="landing-form" onSubmit={handleSubmit}>
          <div className={`landing-input ${error ? 'has-error' : ''}`}>
            <input
              ref={inputRef}
              value={input}
              onChange={(event) => onChange(event.target.value)}
              placeholder="Paste a YouTube URL or search a topic"
              aria-label="YouTube video URL or topic"
              autoComplete="off"
              spellCheck={false}
              disabled={isStarting}
            />
            <button type="submit" className="primary-button" disabled={isStarting || inputIsEmpty}>
              {isStarting ? <Loader2 size={16} className="spin" /> : <ArrowRight size={16} />}
              {isStarting
                ? (inputHasUrl ? (inputHasAccountUrl ? 'Auditing' : 'Starting') : 'Searching')
                : (inputHasUrl ? (inputHasAccountUrl ? 'Audit account' : 'Extract') : 'Search')}
            </button>
          </div>
          {error ? (
            <p className="landing-error" role="alert">
              {error}
            </p>
          ) : (
            <p className="landing-hint">Video URL extracts. Channel URL starts an account audit. Text searches YouTube.</p>
          )}
        </form>
        {hasSearched && results.length === 0 && !error && (
          <p className="landing-empty">
            No videos found for this topic
          </p>
        )}
        {results.length > 0 && (
          <>
            <div className="search-results-heading">
              Results for: {searchQuery}
            </div>
            {selectedCandidates.length > 0 && (
              <div className="search-selection-bar">
                <span>{selectedCandidates.length} selected</span>
                <button
                  type="button"
                  className="primary-button"
                  disabled={isStarting}
                  onClick={() => void onSubmitSelected(selectedCandidates)}
                >
                  {isStarting ? <Loader2 size={16} className="spin" /> : <Check size={16} />}
                  Extract selected ({selectedCandidates.length})
                </button>
              </div>
            )}
            <div className="search-results" aria-label="Search results">
              {results.map((result) => (
                <SearchResultButton
                  key={result.url}
                  result={result}
                  isSelected={visibleSelectedUrls.includes(result.url)}
                  selectionDisabled={!visibleSelectedUrls.includes(result.url) && visibleSelectedUrls.length >= MAX_SEARCH_SELECTION}
                  isStarting={isStarting}
                  onToggleSelected={() => toggleResultSelection(result.url)}
                  onSubmit={() => onSubmit(result.url, {
                    searchSessionId: searchId,
                    discoveryQuery: searchQuery,
                    discoverySource: 'youtube_search',
                    selectedCandidate: result,
                  })}
                />
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  )
}

function SearchResultButton({
  result,
  isSelected,
  selectionDisabled,
  isStarting,
  onToggleSelected,
  onSubmit,
}: {
  result: SearchResult
  isSelected: boolean
  selectionDisabled: boolean
  isStarting: boolean
  onToggleSelected: () => void
  onSubmit: () => Promise<void>
}) {
  const [channel, details] = formatSearchResultMetadata(result)

  return (
    <div className={`search-result-row ${isSelected ? 'selected' : ''}`}>
      <label className="search-result-check">
        <input
          type="checkbox"
          checked={isSelected}
          disabled={isStarting || selectionDisabled}
          onChange={onToggleSelected}
          aria-label={`Select ${result.title}`}
        />
      </label>
      <button
        type="button"
        className="search-result"
        onClick={() => void onSubmit()}
        disabled={isStarting}
      >
      {result.thumbnail ? (
        <img src={result.thumbnail} alt="" />
      ) : (
        <span className="search-result-thumbnail">
          <Video size={18} />
        </span>
      )}
      <span className="search-result-body">
        <strong>{result.title}</strong>
        <span>{channel}</span>
        <span>{details}</span>
      </span>
      </button>
    </div>
  )
}

function CollectionView({
  jobs,
  jobIds,
  artifacts,
  query,
  onOpenJob,
}: {
  jobs: BackendJob[]
  jobIds: string[]
  artifacts: Record<string, CollectionArtifactState>
  query: string
  onOpenJob: (jobId: string) => Promise<void>
}) {
  const isLoading = jobIds.length > 0 && jobs.length === 0
  const complete = isCollectionComplete(jobs.map((job) => job.status))
  const statusSummary = collectionStatusSummary(jobs.map((job) => job.status))

  return (
    <section className="collection-view">
      <div className="collection-content">
        {isLoading ? (
          <h1>Loading collection...</h1>
        ) : jobs.length === 0 ? (
          <h1>No extracted videos found</h1>
        ) : (
          <>
            <header className="collection-header">
              <p className="eyebrow">Collection</p>
              <h1>{collectionHeading(jobIds.length || jobs.length, query, complete)}</h1>
              {statusSummary && <p>{statusSummary}</p>}
            </header>
            <div className="collection-list" aria-label="Extracted videos">
              {jobs.map((job) => (
                <CollectionCard
                  key={job.id}
                  job={job}
                  artifacts={artifacts[job.id]}
                  onOpen={() => onOpenJob(job.id)}
                />
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  )
}

function CollectionCard({
  job,
  artifacts,
  onOpen,
}: {
  job: BackendJob
  artifacts: CollectionArtifactState | undefined
  onOpen: () => Promise<void>
}) {
  const result = artifacts?.result
  const metadata = artifacts?.metadata ?? null
  const selectedCandidate = job.selected_candidate
  const title = result?.title ?? job.title ?? selectedCandidate?.title ?? job.url
  const channel = result?.author.name || job.creator || getMetadataString(metadata, 'channel') || selectedCandidate?.channel || 'Unknown creator'
  const thumbnail = result?.thumbnails[0]?.url || getMetadataString(metadata, 'thumbnail') || selectedCandidate?.thumbnail || ''
  const duration = result?.duration.display || job.duration || selectedCandidate?.duration || ''
  const uploadDate = collectionUploadDate(result, metadata, selectedCandidate)
  const warnings = result?.warnings ?? job.warnings ?? []
  const status = collectionStatusLabel(job.status)

  return (
    <button type="button" className="collection-card" onClick={() => void onOpen()}>
      {thumbnail ? (
        <img src={thumbnail} alt="" />
      ) : (
        <span className="collection-thumbnail-placeholder">
          <Video size={18} />
        </span>
      )}
      <span className="collection-card-body">
        <strong>{title}</strong>
        <span>{channel}</span>
        <span>{[uploadDate, duration].filter(Boolean).join(' • ') || 'Metadata pending'}</span>
        <span className="collection-card-footer">
          <em className={`collection-status status-${job.status}`}>{status}</em>
          {warnings.length > 0 && (
            <em className="collection-warning">
              <CircleAlert size={13} />
              {captionWarningLabel(warnings)}
            </em>
          )}
        </span>
      </span>
    </button>
  )
}

function AccountAnalysisView({ analysis }: { analysis: AccountAnalysisRecord | null }) {
  const status = analysis?.status ?? 'queued'
  const inFlight = isAccountAnalysisInFlight(status)
  const metrics = analysis?.metrics ?? {}
  const titlePatterns = metrics.title_patterns
  const contentSignals = metrics.content_signals
  const summary = analysis?.llm_summary
  const accountName = analysis?.account.name ?? 'YouTube account'
  const accountUrl = analysis?.account.url ?? analysis?.url ?? ''
  const candidates = analysis?.video_candidates ?? []
  const warnings = analysis?.warnings ?? []
  const errors = analysis?.errors ?? []
  const hasViews = hasAccountViewCounts(metrics, candidates)
  const hasDurations = hasAccountDurations(metrics, candidates)
  const deterministicSummary = deterministicAccountSummary(metrics)
  const analyzedVideoDetails = new Map((metrics.analyzed_videos ?? []).map((video) => [video.url, video]))
  const provenanceLines = formatAccountProvenanceSummary(metrics)

  return (
    <section className="account-analysis-view">
      <div className="account-analysis-content">
        <header className="account-analysis-header">
          <p className="eyebrow">Account audit</p>
          <div className="account-title-row">
            <div>
              <h1>{accountName}</h1>
              {accountUrl && (
                <a href={accountUrl} target="_blank" rel="noreferrer">
                  {accountUrl}
                </a>
              )}
              {analysis && (
                <p className="account-analyzed-count">{formatAccountAnalyzedCount(metrics, candidates.length)}</p>
              )}
            </div>
            <span className={`account-status status-${status}`}>
              {inFlight && <Loader2 size={14} className="spin" />}
              {formatAccountStatus(status)}
            </span>
          </div>
        </header>

        <div className="account-progress-grid">
          <AccountStat label="Candidates" value={formatCount(candidates.length)} />
          <AccountStat label="Extraction jobs" value={formatCount(analysis?.job_ids.length ?? 0)} />
          <AccountStat label="Complete" value={formatCount(metrics.complete_count ?? 0)} />
          <AccountStat label="Partial / failed" value={`${formatCount(metrics.partial_count ?? 0)} / ${formatCount(metrics.failed_count ?? 0)}`} />
        </div>

        {inFlight && (
          <div className="account-progress-panel">
            <ol className="extraction-steps">
              {buildAccountAnalysisSteps(status).map((step) => (
                <li key={step.key} className={`extraction-step ${step.state}`}>
                  <span className="extraction-step-icon">{stepIcon(step.state)}</span>
                  <span className="extraction-step-label">{step.label}</span>
                </li>
              ))}
            </ol>
          </div>
        )}

        {[...errors, ...warnings].map((warning) => (
          <div className="inline-alert" key={`${warning.code}-${warning.message}`}>
            <CircleAlert size={16} />
            {warning.message}
          </div>
        ))}

        {!inFlight && analysis && (
          <>
            <section className="account-section">
              <div className="account-section-heading">
                <h2>{summary ? 'Audit summary' : 'Deterministic metrics'}</h2>
                <p>{summary ? `${summary.provider} · ${summary.model}` : 'LLM summary unavailable; computed from extraction objects'}</p>
              </div>
              {summary ? (
                <div className="account-summary">
                  <p>{summary.summary}</p>
                  <AccountList title="Patterns" items={summary.patterns} />
                  <AccountList title="Opportunities" items={summary.opportunities} />
                  <AccountList title="Risks or limitations" items={summary.risks_or_limitations} />
                </div>
              ) : (
                <div className="account-summary">
                  {warnings.some((warning) => warning.code === 'LLM_NOT_CONFIGURED') && (
                    <p className="account-empty">LLM summary is not configured, so this report uses deterministic metrics only.</p>
                  )}
                  {deterministicSummary.map((sentence) => <p key={sentence}>{sentence}</p>)}
                </div>
              )}
            </section>

            <section className="account-section">
              <div className="account-section-heading">
                <h2>Executive snapshot</h2>
                <p>Deterministic account metrics</p>
              </div>
              <div className="account-metric-grid">
                <AccountStat label="Videos analyzed" value={formatCount(metrics.video_count ?? candidates.length)} />
                <AccountStat label="Completion rate" value={formatCompletionRate(metrics)} />
                <AccountStat label="Avg duration" value={hasDurations ? formatDurationLabel(metrics.duration?.average_seconds) : 'duration unavailable'} />
                {hasViews && <AccountStat label="Avg views" value={formatViewCountLabel(metrics.engagement?.average_views)} />}
                <AccountStat label="Transcript coverage" value={formatTranscriptCoverage(metrics)} />
              </div>
              {hasAccountProvenanceSummary(metrics) && (
                <div className="account-provenance-list">
                  {provenanceLines.map((line) => <span key={line}>{line}</span>)}
                </div>
              )}
            </section>

            <section className="account-section">
              <div className="account-section-heading">
                <h2>Content strategy</h2>
                <p>
                  {formatCount(titlePatterns?.uses_questions_count ?? 0)} questions · {formatCount(titlePatterns?.uses_caps_count ?? 0)} caps emphasis
                </p>
              </div>
              <AccountSubsection title="Title term patterns">
                <TermPills terms={titlePatterns?.common_terms ?? []} emptyLabel="No title signals available." />
              </AccountSubsection>
              <AccountSubsection title="Repeated transcript themes">
                <TermPills terms={contentSignals?.common_top_terms ?? []} emptyLabel="No transcript themes available." />
              </AccountSubsection>
              {contentSignals?.videos_with_transcripts ? null : (
                <p className="account-empty">No transcripts were available, so content themes are limited to title and metadata signals.</p>
              )}
            </section>

            <section className="account-section">
              <div className="account-section-heading">
                <h2>Link / CTA ecosystem</h2>
                <p>{formatCount(contentSignals?.common_links?.length ?? 0)} repeated links</p>
              </div>
              <CommonLinks links={contentSignals?.common_links ?? []} />
            </section>

            <section className="account-section">
              <div className="account-section-heading">
                <h2>Transcript and content signals</h2>
                <p>{formatCount(contentSignals?.videos_with_transcripts ?? 0)} videos with transcripts</p>
              </div>
              <TermPills terms={contentSignals?.common_top_terms ?? []} />
            </section>

            <section className="account-section">
              <div className="account-section-heading">
                <h2>Analyzed videos</h2>
                <p>{formatCount(candidates.length)} collected candidates</p>
              </div>
              <div className="account-video-list">
                {candidates.length ? candidates.map((candidate, index) => {
                  const detail = analyzedVideoDetails.get(candidate.url)
                  return (
                    <a
                      className="account-video-row"
                      href={candidate.url}
                      target="_blank"
                      rel="noreferrer"
                      key={`${candidate.url}-${index}`}
                    >
                      {candidate.thumbnail ? (
                        <img src={candidate.thumbnail} alt="" />
                      ) : (
                        <span className="account-video-placeholder">
                          <Video size={16} />
                        </span>
                      )}
                      <span>
                        <strong>{candidate.title}</strong>
                        <em>{[candidate.channel, candidate.duration, formatViewCountLabel(candidate.view_count)].filter(Boolean).join(' · ')}</em>
                        <span className="account-video-badges">
                          <i className={`account-video-badge status-${detail?.status ?? 'queued'}`}>{formatVideoAuditStatus(detail?.status)}</i>
                          <i className="account-video-badge">{formatTranscriptAvailability(detail?.transcript_available)}</i>
                          {detail?.warning_count ? <i className="account-video-badge warning">{detail.warning_count} warnings</i> : null}
                        </span>
                      </span>
                    </a>
                  )
                }) : <p className="account-empty">No analyzed videos were returned for this audit.</p>}
              </div>
            </section>

            <section className="account-section">
              <div className="account-section-heading">
                <h2>Warnings and caveats</h2>
                <p>Extraction caveats across the audited videos</p>
              </div>
              {metrics.warnings_summary?.length ? (
                <div className="warning-summary-list">
                  {metrics.warnings_summary?.map((warning) => (
                    <span key={warning.code}>{warning.code}: {warning.count}</span>
                  ))}
                </div>
              ) : (
                <p className="account-empty">No extraction warnings were reported for the analyzed videos.</p>
              )}
            </section>
          </>
        )}
      </div>
    </section>
  )
}

function AccountStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="account-stat">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}

function AccountList({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null
  return (
    <div className="account-list">
      <h3>{title}</h3>
      {items.slice(0, 5).map((item) => <p key={item}>{item}</p>)}
    </div>
  )
}

function AccountSubsection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="account-subsection">
      <h3>{title}</h3>
      {children}
    </div>
  )
}

function TermPills({ terms, emptyLabel = 'No terms available.' }: { terms: AccountMetricTerm[]; emptyLabel?: string }) {
  if (!terms.length) return <p className="account-empty">{emptyLabel}</p>
  return (
    <div className="term-pills">
      {terms.slice(0, 12).map((term) => (
        <span key={term.term}>{term.term}<em>{term.count}</em></span>
      ))}
    </div>
  )
}

function CommonLinks({ links }: { links: AccountMetricLink[] }) {
  if (!links.length) return <p className="account-empty">No repeated links were found in the analyzed content.</p>
  return (
    <div className="common-links">
      {links.slice(0, 8).map((link) => (
        <a href={link.url} target="_blank" rel="noreferrer" key={link.url}>
          <span>{link.url}</span>
          <em>{link.count}</em>
        </a>
      ))}
    </div>
  )
}

function formatVideoAuditStatus(status: string | undefined) {
  switch (status) {
    case 'complete':
    case 'indexed':
      return 'Complete'
    case 'partial':
      return 'Partial'
    case 'failed':
      return 'Failed'
    case 'queued':
    case undefined:
      return 'Status pending'
    default:
      return status.charAt(0).toUpperCase() + status.slice(1)
  }
}

function formatTranscriptAvailability(value: boolean | null | undefined) {
  if (value === true) return 'Transcript available'
  if (value === false) return 'No transcript'
  return 'Transcript pending'
}

function ExtractionProgressView({
  job,
  batchJobs,
  batchCount,
  metadata,
  transcript,
  onRestart,
  onSelectJob,
}: {
  job: BackendJob | null
  batchJobs: BackendJob[]
  batchCount: number
  metadata: Record<string, unknown> | null
  transcript: Extract<ArtifactPayload, { type: 'transcript' }> | null
  onRestart: () => void
  onSelectJob: (jobId: string) => void
}) {
  const steps = useMemo(
    () => buildExtractionSteps(job, metadata, transcript),
    [job, metadata, transcript],
  )
  const isFailed = job?.status === 'failed'
  const isPartial = job?.status === 'partial'
  const isBatch = batchCount > 1
  const title =
    (typeof metadata?.title === 'string' && metadata.title) || job?.title || job?.url || 'your video'

  return (
    <section className="extracting">
      <div className="extracting-content">
        <p className="eyebrow">{isFailed ? 'Extraction failed' : isPartial ? 'Partial extraction' : 'Analyzing video'}</p>
        <h2 className="extracting-title">
          {isBatch
            ? `Extracting ${batchCount} videos...`
            : isFailed
            ? 'Something went wrong'
            : isPartial
              ? 'Metadata extracted; transcript unavailable.'
              : `Analyzing ${truncate(title, 64)}…`}
        </h2>

        {isBatch ? (
          <div className="batch-job-list" aria-label="Selected extraction jobs">
            {batchJobs.map((batchJob) => (
              <button
                key={batchJob.id}
                type="button"
                className="batch-job"
                onClick={() => onSelectJob(batchJob.id)}
              >
                <span>{batchJob.title ?? truncate(batchJob.url, 54)}</span>
                <em>{formatStatus(batchJob.status)}</em>
              </button>
            ))}
          </div>
        ) : (
          <ol className="extraction-steps">
            {steps.map((step) => (
              <li key={step.key} className={`extraction-step ${step.state}`}>
                <span className="extraction-step-icon">{stepIcon(step.state)}</span>
                <span className="extraction-step-label">{step.label}</span>
              </li>
            ))}
          </ol>
        )}

        {!isFailed && !isBatch && (
          <p className="extraction-hint">This usually takes 5–15 seconds.</p>
        )}

        {job?.error && (
          <div className="inline-alert">
            <CircleAlert size={16} />
            {job.error}
          </div>
        )}

        {job?.warnings?.slice(0, 3).map((warning) => (
          <div className="inline-alert" key={`${warning.code}-${warning.message}`}>
            <CircleAlert size={16} />
            {warning.message}
          </div>
        ))}

        {isFailed && (
          <button type="button" className="primary-button outline" onClick={onRestart}>
            Try another video
          </button>
        )}
      </div>
    </section>
  )
}

function buildExtractionSteps(
  job: BackendJob | null,
  metadata: Record<string, unknown> | null,
  transcript: Extract<ArtifactPayload, { type: 'transcript' }> | null,
): ExtractionStep[] {
  const failed = job?.status === 'failed'
  const status = job?.status ?? 'queued'
  const progress = job?.progress ?? 0

  const finalState: ExtractionStep['state'] = failed
    ? 'failed'
    : status === 'indexed' || status === 'partial'
      ? 'done'
      : progress >= 80
        ? 'active'
        : 'pending'

  return [
    {
      key: 'identify',
      label: 'Identifying source',
      state: failed && status === 'queued' ? 'failed' : 'done',
    },
    {
      key: 'metadata',
      label: 'Fetching metadata',
      state: failed && !metadata
        ? 'failed'
        : metadata || progress >= 30 || status === 'extracting' || status === 'indexed' || status === 'partial'
          ? 'done'
          : status === 'fetching'
            ? 'active'
            : 'pending',
    },
    {
      key: 'transcript',
      label: 'Extracting transcript',
      state: failed && !transcript
        ? 'failed'
        : transcript || status === 'indexed'
          ? 'done'
          : status === 'partial'
            ? 'failed'
          : status === 'extracting' || progress >= 50
            ? 'active'
            : 'pending',
    },
    {
      key: 'object',
      label: 'Building structured object',
      state: finalState,
    },
  ]
}

function stepIcon(state: ExtractionStep['state']) {
  if (state === 'done') return <Check size={14} />
  if (state === 'active') return <Loader2 size={14} className="spin" />
  if (state === 'failed') return <CircleAlert size={14} />
  return <CircleDot size={14} />
}

function extractFirstUrl(input: string) {
  const match = input.match(/(?:https?:\/\/)?(?:www\.)?(?:m\.)?(?:youtube\.com|youtu\.be)\/[^\s]+/i)
  return match ? normalizeInputUrl(match[0].replace(/[),.]+$/, '')) : ''
}

function normalizeInputUrl(value: string) {
  return /^https?:\/\//i.test(value) ? value : `https://${value}`
}

function isYouTubeAccountUrl(value: string) {
  let parsed: URL
  try {
    parsed = new URL(normalizeInputUrl(value))
  } catch {
    return false
  }
  const host = parsed.hostname.replace(/^www\./, '').toLowerCase()
  if (host !== 'youtube.com' && host !== 'm.youtube.com') return false
  const path = parsed.pathname.replace(/\/$/, '')
  return /^\/@[^/]+(?:\/videos)?$/.test(path)
    || /^\/c\/[^/]+(?:\/videos)?$/.test(path)
    || /^\/channel\/[^/]+(?:\/videos)?$/.test(path)
    || /^\/user\/[^/]+(?:\/videos)?$/.test(path)
}

function replacePendingMessage(messages: ChatMessage[], replacement: ChatMessage) {
  const next = [...messages]
  const index = next.findLastIndex((message) => message.pending)
  if (index === -1) return [...messages, replacement]
  next[index] = replacement
  return next
}

async function fetchOptionalArtifact(jobId: string, fileName: string, signal: AbortSignal) {
  try {
    const response = await fetch(`/api/artifacts/${jobId}/${fileName}`, { signal })
    if (!response.ok) return null
    return await response.json()
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null
    return null
  }
}

function artifactListed(job: BackendJob | null, fileName: string) {
  if (!job) return false
  return job.artifacts.some((artifact) => artifact.path.split('/').at(-1) === fileName)
}

async function fetchJobArtifactIfAvailable(
  job: BackendJob | null,
  jobId: string,
  fileName: string,
  signal: AbortSignal,
) {
  if (!artifactListed(job, fileName)) return null
  return fetchOptionalArtifact(jobId, fileName, signal)
}

function isAccountAnalysisInFlight(status: AccountAnalysisStatus) {
  return ['queued', 'collecting', 'extracting', 'analyzing'].includes(status)
}

function buildAccountAnalysisSteps(status: AccountAnalysisStatus): ExtractionStep[] {
  const order: AccountAnalysisStatus[] = ['queued', 'collecting', 'extracting', 'analyzing']
  const activeIndex = order.indexOf(status)
  const failed = status === 'failed'
  return [
    { key: 'queued', label: 'Creating audit job', state: accountStepState(0, activeIndex, failed) },
    { key: 'collecting', label: 'Collecting recent videos', state: accountStepState(1, activeIndex, failed) },
    { key: 'extracting', label: 'Extracting selected videos', state: accountStepState(2, activeIndex, failed) },
    { key: 'analyzing', label: 'Computing metrics and summary', state: accountStepState(3, activeIndex, failed) },
  ]
}

function accountStepState(index: number, activeIndex: number, failed: boolean): ExtractionStep['state'] {
  if (failed) return index < Math.max(activeIndex, 0) ? 'done' : 'failed'
  if (activeIndex === -1) return 'done'
  if (index < activeIndex) return 'done'
  if (index === activeIndex) return 'active'
  return 'pending'
}

function mergeJobs(current: BackendJob[], nextJobs: BackendJob[]) {
  const byId = new Map(current.map((job) => [job.id, job]))
  for (const job of nextJobs) {
    byId.set(job.id, job)
  }
  const nextIds = new Set(nextJobs.map((job) => job.id))
  return [
    ...nextJobs,
    ...current.filter((job) => !nextIds.has(job.id) && byId.has(job.id)),
  ]
}

function truncate(value: string, max: number) {
  if (value.length <= max) return value
  return `${value.slice(0, max - 1)}…`
}

function CommandHeader({
  uiState,
  onBrandClick,
  searchValue,
  onSearchChange,
  onSearchSubmit,
  searchInputRef,
  isStarting,
  showSearch,
  showExport,
  hasTranscript,
  hasAnalysis,
  onExport,
}: {
  uiState: UiState
  onBrandClick: () => void
  searchValue: string
  onSearchChange: (value: string) => void
  onSearchSubmit: (text: string) => Promise<void>
  searchInputRef: React.MutableRefObject<HTMLInputElement | null>
  isStarting: boolean
  showSearch: boolean
  showExport: boolean
  hasTranscript: boolean
  hasAnalysis: boolean
  onExport: (kind: 'markdown' | 'json' | 'transcript.txt' | 'transcript_chapters.md' | 'claims.csv' | 'key_moments.csv') => void
}) {
  const [exportOpen, setExportOpen] = useState(false)
  const exportRef = useRef<HTMLDivElement | null>(null)
  const [moreOpen, setMoreOpen] = useState(false)
  const moreRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!exportOpen && !moreOpen) return
    const handle = (event: MouseEvent) => {
      if (exportOpen && !exportRef.current?.contains(event.target as Node)) {
        setExportOpen(false)
      }
      if (moreOpen && !moreRef.current?.contains(event.target as Node)) {
        setMoreOpen(false)
      }
    }
    window.addEventListener('mousedown', handle)
    return () => window.removeEventListener('mousedown', handle)
  }, [exportOpen, moreOpen])

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (isStarting || !searchValue.trim()) return
    void onSearchSubmit(searchValue)
  }

  return (
    <header className={`command-header state-${uiState}`}>
      <button
        type="button"
        className="command-brand"
        onClick={onBrandClick}
        aria-label="Back to start"
        title="Home"
      >
        <Video size={16} />
      </button>

      {showSearch ? (
        <form className="command-search" onSubmit={handleSubmit} role="search">
          <Search size={14} aria-hidden="true" />
          <input
            ref={searchInputRef}
            value={searchValue}
            onChange={(event) => onSearchChange(event.target.value)}
            placeholder="Paste YouTube URL or search…"
            aria-label="Paste YouTube URL or search a topic"
            autoComplete="off"
            spellCheck={false}
            disabled={isStarting}
          />
          <kbd className="command-kbd" aria-hidden="true">⌘K</kbd>
          <button
            type="submit"
            className="command-search-submit"
            disabled={isStarting || !searchValue.trim()}
            aria-label="Submit search"
            title="Submit"
          >
            {isStarting ? <Loader2 size={14} className="spin" /> : <ArrowRight size={14} />}
          </button>
        </form>
      ) : (
        <span className="command-spacer" aria-hidden="true" />
      )}

      <div className="command-actions">
        {showExport && (
          <div className="command-menu-wrapper" ref={exportRef}>
            <button
              type="button"
              className="command-icon-button"
              onClick={() => setExportOpen((prev) => !prev)}
              aria-expanded={exportOpen}
              aria-label="Export"
              title="Export"
            >
              <Download size={15} />
            </button>
            {exportOpen && (
              <div className="command-menu" role="menu">
                <button type="button" onClick={() => { setExportOpen(false); onExport('markdown') }}>Report (Markdown)</button>
                <button type="button" onClick={() => { setExportOpen(false); onExport('json') }}>Bundle (JSON)</button>
                <button
                  type="button"
                  onClick={() => { setExportOpen(false); onExport('transcript.txt') }}
                  disabled={!hasTranscript}
                >
                  Transcript (TXT)
                </button>
                <button
                  type="button"
                  onClick={() => { setExportOpen(false); onExport('transcript_chapters.md') }}
                  disabled={!hasTranscript}
                >
                  Chapters (Markdown)
                </button>
                <button type="button" onClick={() => { setExportOpen(false); onExport('claims.csv') }}>Claims (CSV)</button>
                <button
                  type="button"
                  onClick={() => { setExportOpen(false); onExport('key_moments.csv') }}
                  disabled={!hasAnalysis}
                >
                  Key moments (CSV)
                </button>
              </div>
            )}
          </div>
        )}
        {uiState !== 'landing' && (
          <div className="command-menu-wrapper" ref={moreRef}>
            <button
              type="button"
              className="command-icon-button"
              onClick={() => setMoreOpen((prev) => !prev)}
              aria-expanded={moreOpen}
              aria-label="More"
              title="More"
            >
              <MoreHorizontal size={15} />
            </button>
            {moreOpen && (
              <div className="command-menu" role="menu">
                <button type="button" onClick={() => { setMoreOpen(false); onBrandClick() }}>New extraction</button>
              </div>
            )}
          </div>
        )}
      </div>
    </header>
  )
}

export default App
