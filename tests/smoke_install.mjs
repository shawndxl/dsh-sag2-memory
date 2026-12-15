import assert from 'node:assert/strict'
import { apply } from 'dsh-sag2-memory'

function register() {
  const tools = {}
  apply({ tools: { register(tool) { tools[tool.name] = tool } } })
  return tools
}

const scope = process.env.DSH_SAG2_MEMORY_SCOPES
const regular = register()
assert.deepEqual(Object.keys(regular).sort(), ['memory_get', 'memory_propose', 'memory_search'])
process.env.DSH_SAG2_MEMORY_ADMIN_SCOPES = scope
const admin = register()
assert.deepEqual(Object.keys(admin).sort(), [
  'memory_commit', 'memory_forget', 'memory_get', 'memory_propose', 'memory_rebuild', 'memory_search',
])

const item = await regular.memory_propose.execute({
  namespace: scope, scope: [scope], kind: 'fact', text: 'offline 记忆', source: { type: 'user' },
})
assert.equal(item.status, 'candidate')
assert.equal(item.source.owner, 'smoke-user')
const target = { memoryId: item.id }
const search = () => regular.memory_search.execute({ query: 'offline' })
assert.deepEqual((await search()).hits, [])
assert.equal((await admin.memory_commit.execute(target)).status, 'active')
assert.equal((await search()).hits[0].memId, item.id)
assert.equal((await regular.memory_get.execute(target)).text, item.text)
assert.equal((await admin.memory_forget.execute(target)).status, 'forgotten')
await admin.memory_rebuild.execute()
assert.deepEqual((await search()).hits, [])
