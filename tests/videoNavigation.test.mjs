import assert from 'node:assert/strict'
import test from 'node:test'

import { getVideoNavigationState } from '../src/videoNavigation.ts'

test('computes current video position and adjacent job ids', () => {
  assert.deepEqual(getVideoNavigationState(['one', 'two', 'three'], 'two'), {
    ids: ['one', 'two', 'three'],
    index: 1,
    total: 3,
    previousId: 'one',
    nextId: 'three',
  })
})

test('disables previous on first and next on last', () => {
  assert.equal(getVideoNavigationState(['one', 'two', 'three'], 'one')?.previousId, null)
  assert.equal(getVideoNavigationState(['one', 'two', 'three'], 'three')?.nextId, null)
})

test('does not show navigation without a multi-video match', () => {
  assert.equal(getVideoNavigationState(['one'], 'one'), null)
  assert.equal(getVideoNavigationState(['one', 'two'], 'missing'), null)
})
