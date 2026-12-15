import assert from 'node:assert/strict'
import { mkdtempSync, rmSync, rmdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { apply } from '../index.js'

function register(settings, tools = {}) {
  const previous = process.env
  const env = { ...previous }
  for (const key of Object.keys(env)) {
    if (key.startsWith('DSH_SAG2_MEMORY_') && key !== 'DSH_SAG2_MEMORY_PYTHON') delete env[key]
  }
  for (const [key, value] of Object.entries(settings)) env[`DSH_SAG2_MEMORY_${key}`] = value
  try {
    process.env = env
    apply({ tools: { register(tool) { tools[tool.name] = tool } } })
    return tools
  } finally {
    process.env = previous
  }
}

function temporaryDatabase(t) {
  const dir = mkdtempSync(join(tmpdir(), 'dsh adapter '))
  const db = join(dir, 'memory.sqlite')
  t.after(() => {
    rmSync(db, { force: true })
    rmdirSync(dir)
  })
  return db
}

test('registration requires ordinary scopes even with admin scopes configured', () => {
  const tools = {}
  assert.throws(() => register({ SCOPES: ' , ', ADMIN_SCOPES: 'private' }, tools), /DSH_SAG2_MEMORY_SCOPES/)
  assert.deepEqual(tools, {})
  assert.throws(() => register({ SCOPES: 'project:\nalpha' }), /scope/)
  assert.throws(() => register({ SCOPES: 'public', ADMIN_SCOPES: 'a'.repeat(241) }), /scope/)
  assert.throws(() => register({ SCOPES: 'public', NAMESPACE: ' ' }), /DSH_SAG2_MEMORY_NAMESPACE/)
  assert.throws(() => register({ SCOPES: 'public', NAMESPACE: 'a'.repeat(241) }), /DSH_SAG2_MEMORY_NAMESPACE/)
  assert.equal(Object.keys(register({ SCOPE: 'public' })).length, 3)
  assert.equal(Object.keys(register({ SCOPE: 'public', ADMIN_SCOPES: 'public' })).length, 6)
})

test('Harness receives JSON Schema for every registered tool', () => {
  const tools = register({ SCOPES: 'public', ADMIN_SCOPES: 'public' })
  for (const tool of Object.values(tools)) {
    assert.equal(tool.parameters.type, 'object')
    assert.equal(tool.output.schema.type, 'object')
    for (const key of tool.parameters.required) assert.ok(key in tool.parameters.properties)
  }
  const proposal = tools.memory_propose.parameters
  assert.deepEqual(proposal.required, ['namespace', 'kind', 'text', 'source'])
  assert.equal(proposal.properties.source.type, 'object')
  assert.deepEqual(proposal.properties.source.required, ['type'])
})

test('proposals default to a single namespace within a broader allowlist', async (t) => {
  const tools = register({ DB: temporaryDatabase(t), SCOPES: 'alpha,beta', NAMESPACE: ' alpha ' })
  assert.deepEqual(tools.memory_propose.parameters.required, ['kind', 'text', 'source'])
  const input = { kind: 'fact', text: 'test', source: { type: 'user' } }
  const proposal = await tools.memory_propose.execute(input)
  assert.equal(proposal.namespace, 'alpha')
  assert.deepEqual(proposal.scope, ['alpha'])
  const second = await tools.memory_propose.execute({ ...input, namespace: 'beta' })
  assert.deepEqual(second.scope, ['beta'])
  await assert.rejects(tools.memory_propose.execute({ ...input, namespace: 'private' }), /scope/)
})

test('timeouts require an integer in the supported range', () => {
  for (const value of ['999', '300001', '1000ms', '1000.5', '2e3']) {
    assert.throws(() => register({ SCOPE: 'public', TIMEOUT_MS: value }), /DSH_SAG2_MEMORY_TIMEOUT_MS/)
  }
  for (const value of ['1000', '300000']) register({ SCOPE: 'public', TIMEOUT_MS: value })
})

test('missing interpreter reports the minimum version and override', async () => {
  const tools = register({ SCOPE: 'public', PYTHON: join(tmpdir(), 'missing-python-for-dsh-sag2-test') })
  await assert.rejects(tools.memory_search.execute({ query: 'test' }), /Python 3\.11\+.*DSH_SAG2_MEMORY_PYTHON/)
})

test('each registration fixes its scopes and treats option-like values literally', async (t) => {
  const db = temporaryDatabase(t)
  const first = register({ DB: db, SCOPES: ', ', SCOPE: '--team', OWNER: '--admin' })
  const second = register({ DB: db, SCOPES: ' research, research ', SCOPE: '--team' })
  const candidate = await first.memory_propose.execute({
    namespace: '--team', scope: ['--team'], kind: 'fact', text: 'test', source: { type: 'user' },
  })
  assert.equal(candidate.source.owner, '--admin')
  const results = await second.memory_search.execute({ query: 'test' })
  assert.deepEqual(results.trace.scopes, ['research'])
  await assert.rejects(second.memory_get.execute({ memoryId: candidate.id }), /scope denied/)
})
