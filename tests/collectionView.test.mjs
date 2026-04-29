import assert from 'node:assert/strict'
import test from 'node:test'

import {
  collectionHeading,
  collectionStatusSummary,
  collectionStatusLabel,
  isCollectionComplete,
} from '../src/collectionView.ts'

test('formats collection status labels', () => {
  assert.equal(collectionStatusLabel('queued'), 'Extracting')
  assert.equal(collectionStatusLabel('extracting'), 'Extracting')
  assert.equal(collectionStatusLabel('indexed'), 'Extracted')
  assert.equal(collectionStatusLabel('partial'), 'Partial')
  assert.equal(collectionStatusLabel('failed'), 'Failed')
})

test('formats collection heading for in-progress and complete states', () => {
  assert.equal(collectionHeading(3, 'browser automation', false), 'Extracting 3 videos for "browser automation"...')
  assert.equal(collectionHeading(3, 'browser automation', true), '3 videos for "browser automation"')
})

test('detects complete collection when every job is terminal', () => {
  assert.equal(isCollectionComplete(['indexed', 'partial', 'failed']), true)
  assert.equal(isCollectionComplete(['indexed', 'extracting']), false)
  assert.equal(isCollectionComplete([]), false)
})

test('formats collection status summary', () => {
  assert.equal(collectionStatusSummary(['indexed', 'indexed', 'partial']), '3 videos • 2 extracted • 1 partial')
  assert.equal(collectionStatusSummary(['indexed', 'extracting']), '2 videos • 1 extracted • 1 extracting')
})
