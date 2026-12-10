import test from 'node:test'
import assert from 'node:assert/strict'
import { createRequestGate } from './asyncGate.js'

test('runOnce filters duplicate in-flight calls', async () => {
  const gate = createRequestGate()
  let calls = 0
  let release
  const task = () => {
    calls += 1
    return new Promise((resolve) => { release = resolve })
  }
  const first = gate.runOnce('sync:1', task)
  const second = gate.runOnce('sync:1', task)
  await Promise.resolve()
  assert.equal(calls, 1)
  release('ok')
  assert.equal(await first, 'ok')
  assert.equal(await second, 'ok')
})

test('runLatest keeps only the last debounced call', async () => {
  const gate = createRequestGate()
  const calls = []
  const first = gate.runLatest('search', () => calls.push('first'), 20)
  const second = gate.runLatest('search', () => {
    calls.push('second')
    return 'second'
  }, 20)
  assert.deepEqual(await first, { canceled: true })
  assert.equal(await second, 'second')
  assert.deepEqual(calls, ['second'])
})

test('runOnce releases key after failure', async () => {
  const gate = createRequestGate()
  let calls = 0
  await assert.rejects(
    gate.runOnce('fail', async () => {
      calls += 1
      throw new Error('boom')
    }),
    /boom/,
  )
  const value = await gate.runOnce('fail', async () => {
    calls += 1
    return 'ok'
  })
  assert.equal(value, 'ok')
  assert.equal(calls, 2)
})
