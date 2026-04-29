(async () => {
  const helpers = await import(chrome.runtime.getURL('src/shared/sessionEvidence.mjs'))
  let lastSignature = ''
  let timer = 0

  function scheduleCollection() {
    window.clearTimeout(timer)
    timer = window.setTimeout(() => {
      void collectAndSend()
    }, 1200)
  }

  async function collectAndSend() {
    if (!helpers.isSupportedYouTubeWatchUrl(window.location.href)) return
    await expandDescription()
    await openTranscriptIfAvailable()
    await loadFullTranscriptPanel()
    const snapshot = collectWatchSnapshot()
    const evidence = helpers.buildWatchEvidenceFromSnapshot(snapshot)
    if (!evidence) return
    const signature = JSON.stringify({
      video_id: evidence.video_id,
      title: evidence.watch.title?.value,
      description: evidence.watch.description_text?.value,
      links: evidence.watch.description_links?.map((link) => link.url),
      chapters: evidence.watch.chapters?.map((chapter) => `${chapter.start_text}:${chapter.title}`),
      transcriptCount: evidence.watch.transcript?.segments?.length || 0,
    })
    if (signature === lastSignature) return
    lastSignature = signature
    chrome.runtime.sendMessage({ type: 'SESSION_EVIDENCE_COLLECTED', evidence }, () => {
      void chrome.runtime.lastError
    })
  }

  function collectWatchSnapshot() {
    const title =
      textFrom('h1.ytd-watch-metadata yt-formatted-string') ||
      textFrom('h1.title yt-formatted-string') ||
      document.title.replace(/- YouTube$/i, '')
    const channelAnchor =
      document.querySelector('#owner a[href*="/@"]') ||
      document.querySelector('#owner a[href*="/channel/"]') ||
      document.querySelector('ytd-video-owner-renderer a[href]')
    const channelName = channelAnchor?.textContent || ''
    const channelUrl = channelAnchor?.href || ''
    const descriptionRoot =
      document.querySelector('ytd-watch-metadata #description') ||
      document.querySelector('#description')
    const descriptionText = descriptionRoot?.textContent || ''
    const descriptionLinks = Array.from(descriptionRoot?.querySelectorAll('a[href]') || [])
      .map((anchor) => ({ text: anchor.textContent || '', url: anchor.href }))
    const chapters = collectChapters(descriptionRoot)
    const transcriptSegments = collectTranscriptSegments()
    const metadataText = [
      textFrom('#info-container'),
      textFrom('ytd-watch-info-text'),
      textFrom('#info'),
    ].filter(Boolean).join(' ')
    const durationText =
      document.querySelector('video')?.duration
        ? secondsToDuration(document.querySelector('video').duration)
        : ''

    return {
      url: window.location.href,
      collectedAt: new Date().toISOString(),
      extensionVersion: chrome.runtime.getManifest().version,
      title,
      channelName,
      channelUrl,
      viewCountText: firstMatch(metadataText, /[\d,.]+\s+views?/i),
      publishedDateText: firstMatch(metadataText, /\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+\d{4}\b/i),
      durationText,
      descriptionText,
      descriptionLinks,
      chapters,
      transcriptLanguage: textFrom('ytd-transcript-renderer h2, ytd-transcript-search-panel-renderer h2') || null,
      transcriptSegments,
      capabilities: {
        canViewTranscript: transcriptSegments.length > 0 || Boolean(findButtonByText(/transcript/i)),
        canExpandDescription: Boolean(findButtonByText(/more|show more/i)),
        canViewMetadata: Boolean(title || metadataText || descriptionText),
        isAuthenticated: detectAuthenticatedState(),
      },
    }
  }

  async function expandDescription() {
    const button = findButtonByText(/more|show more/i)
    if (!button) return
    try {
      button.click()
      await new Promise((resolve) => window.setTimeout(resolve, 250))
    } catch {
      // Expanding is opportunistic; collection can still proceed with visible text.
    }
  }

  async function openTranscriptIfAvailable() {
    if (document.querySelector('ytd-transcript-renderer, ytd-transcript-segment-list-renderer')) return
    const button = findButtonByText(/show transcript|transcript/i)
    if (!button) return
    try {
      button.click()
      await new Promise((resolve) => window.setTimeout(resolve, 800))
    } catch {
      // Transcript collection is opportunistic and must not block evidence collection.
    }
  }

  async function loadFullTranscriptPanel() {
    const transcriptRoot = document.querySelector('ytd-transcript-renderer, ytd-transcript-segment-list-renderer')
    if (!transcriptRoot) return
    const scroller =
      transcriptRoot.querySelector('#segments-container') ||
      transcriptRoot.querySelector('#content') ||
      transcriptRoot.closest('ytd-engagement-panel-section-list-renderer') ||
      transcriptRoot
    let previousCount = -1
    let stablePasses = 0
    for (let pass = 0; pass < 40 && stablePasses < 3; pass += 1) {
      const count = collectTranscriptSegments().length
      stablePasses = count === previousCount ? stablePasses + 1 : 0
      previousCount = count
      try {
        scroller.scrollTop = scroller.scrollHeight
        scroller.dispatchEvent(new Event('scroll', { bubbles: true }))
      } catch {
        break
      }
      await new Promise((resolve) => window.setTimeout(resolve, 150))
    }
  }

  function collectChapters(descriptionRoot) {
    const chapterRows = Array.from(document.querySelectorAll('ytd-macro-markers-list-item-renderer'))
      .map((row) => ({
        title: row.querySelector('#details, h4, yt-formatted-string')?.textContent || row.textContent || '',
        startText: row.querySelector('#time, .time, span')?.textContent || '',
      }))
    const descriptionChapters = Array.from(descriptionRoot?.querySelectorAll('a[href*="&t="], a[href*="?t="]') || [])
      .map((anchor) => ({
        title: anchor.parentElement?.textContent?.replace(anchor.textContent || '', '').trim() || anchor.textContent || '',
        startText: anchor.textContent || '',
      }))
      .filter((chapter) => /^\d{1,2}:\d{2}(?::\d{2})?$/.test(chapter.startText.trim()))
    return [...chapterRows, ...descriptionChapters]
  }

  function collectTranscriptSegments() {
    return Array.from(document.querySelectorAll('ytd-transcript-segment-renderer, ytd-transcript-segment-list-renderer yt-formatted-string'))
      .map((segment) => {
        const text = segment.textContent || ''
        const startText =
          segment.querySelector?.('.segment-timestamp, #timestamp, [class*="timestamp"]')?.textContent ||
          text.match(/\b\d{1,2}:\d{2}(?::\d{2})?\b/)?.[0] ||
          ''
        const cleanText = text.replace(startText, '').trim()
        return { startText, text: cleanText }
      })
      .filter((segment) => segment.startText && segment.text)
  }

  function textFrom(selector) {
    return document.querySelector(selector)?.textContent?.replace(/\s+/g, ' ').trim() || ''
  }

  function firstMatch(text, pattern) {
    return text.match(pattern)?.[0] || ''
  }

  function findButtonByText(pattern) {
    return Array.from(document.querySelectorAll('button, tp-yt-paper-button, yt-button-shape button'))
      .find((button) => pattern.test(button.textContent || '') && isVisible(button))
  }

  function isVisible(element) {
    const rect = element.getBoundingClientRect()
    return rect.width > 0 && rect.height > 0
  }

  function secondsToDuration(value) {
    if (!Number.isFinite(value) || value <= 0) return ''
    const total = Math.round(value)
    const minutes = Math.floor(total / 60)
    const seconds = String(total % 60).padStart(2, '0')
    return `${minutes}:${seconds}`
  }

  function detectAuthenticatedState() {
    if (document.querySelector('button[aria-label*="Account menu"], ytd-topbar-menu-button-renderer #avatar-btn')) {
      return true
    }
    if (document.querySelector('a[href*="ServiceLogin"], ytd-button-renderer a[href*="ServiceLogin"]')) {
      return false
    }
    return null
  }

  function installUrlChangeHooks() {
    const originalPushState = history.pushState
    const originalReplaceState = history.replaceState
    history.pushState = function patchedPushState(...args) {
      const result = originalPushState.apply(this, args)
      scheduleCollection()
      return result
    }
    history.replaceState = function patchedReplaceState(...args) {
      const result = originalReplaceState.apply(this, args)
      scheduleCollection()
      return result
    }
    window.addEventListener('popstate', scheduleCollection)
  }

  installUrlChangeHooks()
  new MutationObserver(scheduleCollection).observe(document.documentElement, { childList: true, subtree: true })
  scheduleCollection()
})()
