import assert from 'node:assert/strict'
import test from 'node:test'

import {
  MAX_SEARCH_SELECTION,
  buildSelectedExtractionRequest,
  toggleSearchSelection,
} from '../src/searchSelection.ts'

test('toggles selected search result urls up to the max', () => {
  let selected = []
  for (let index = 0; index < MAX_SEARCH_SELECTION; index += 1) {
    selected = toggleSearchSelection(selected, `url-${index}`)
  }

  assert.deepEqual(selected, ['url-0', 'url-1', 'url-2', 'url-3', 'url-4'])
  assert.deepEqual(toggleSearchSelection(selected, 'url-5'), selected)
  assert.deepEqual(toggleSearchSelection(selected, 'url-2'), ['url-0', 'url-1', 'url-3', 'url-4'])
})

test('builds multi extraction request with selected candidates', () => {
  const candidates = [
    { title: 'One', url: 'https://www.youtube.com/watch?v=one' },
    { title: 'Two', url: 'https://www.youtube.com/watch?v=two' },
  ]

  assert.deepEqual(
    buildSelectedExtractionRequest(candidates, {
      searchSessionId: 'search-1',
      discoveryQuery: 'AI agents 2026',
      discoverySource: 'youtube_search',
    }),
    {
      url: 'https://www.youtube.com/watch?v=one',
      urls: [
        'https://www.youtube.com/watch?v=one',
        'https://www.youtube.com/watch?v=two',
      ],
      goal: 'Extract structured data from these videos.',
      search_session_id: 'search-1',
      discovery_query: 'AI agents 2026',
      discovery_source: 'youtube_search',
      selected_candidates: candidates,
    },
  )
})
