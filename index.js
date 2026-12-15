import { spawn } from 'node:child_process'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'sag2-memory'
export const inject = ['tools']

const pluginDir = dirname(fileURLToPath(import.meta.url))
const DEFAULT_REQUEST_TIMEOUT_MS = 30_000
const MAX_RESPONSE_BYTES = 1_048_576
const PYTHON_HINT = 'Python 3.11+ is required. Set DSH_SAG2_MEMORY_PYTHON to the Python executable.'
// Check the interpreter before importing the bundled package, in the same request process.
const PYTHON_ENTRY = `
import sys
if sys.version_info < (3, 11):
    sys.exit("${PYTHON_HINT}")
from dsh_sag2_memory.mcp_server import main
sys.exit(main())
`

function validateName(value, field) {
  if (!value || [...value].length > 240 || /[\x00-\x1f]/u.test(value)) {
    throw new Error(`${field} must contain 1 to 240 characters without control characters`)
  }
}

function parseScopes(raw = '') {
  const scopes = new Set(raw.split(',').map((value) => value.trim()).filter(Boolean))
  for (const scope of scopes) validateName(scope, 'memory scope')
  return [...scopes]
}

function configuration() {
  const env = { ...process.env, PYTHONPATH: join(pluginDir, 'src'), PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' }
  let scopes = parseScopes(env.DSH_SAG2_MEMORY_SCOPES)
  if (!scopes.length) scopes = parseScopes(env.DSH_SAG2_MEMORY_SCOPE)
  if (!scopes.length) throw new Error('No memory scopes configured. Set DSH_SAG2_MEMORY_SCOPES.')
  const adminScopes = parseScopes(env.DSH_SAG2_MEMORY_ADMIN_SCOPES)
  const namespace = env.DSH_SAG2_MEMORY_NAMESPACE?.trim()
  if (namespace !== undefined) validateName(namespace, 'DSH_SAG2_MEMORY_NAMESPACE')
  const owner = env.DSH_SAG2_MEMORY_OWNER?.trim()
  if (owner !== undefined) validateName(owner, 'DSH_SAG2_MEMORY_OWNER')
  const timeout = (env.DSH_SAG2_MEMORY_TIMEOUT_MS || String(DEFAULT_REQUEST_TIMEOUT_MS)).trim()
  const timeoutMs = Number(timeout)
  if (!/^\d+$/.test(timeout) || timeoutMs < 1_000 || timeoutMs > 300_000) {
    throw new Error('DSH_SAG2_MEMORY_TIMEOUT_MS must be an integer between 1000 and 300000')
  }
  const python = env.DSH_SAG2_MEMORY_PYTHON?.trim() ?? (process.platform === 'win32' ? 'python' : 'python3')
  if (!python) throw new Error(PYTHON_HINT)
  const defaultDb = join(env.DSH_HOME || join(homedir(), '.dsh'), 'data', 'dsh-sag2-memory.sqlite')
  const db = resolve(env.DSH_SAG2_MEMORY_DB || defaultDb)
  if (env.DSH_SAG2_MEMORY_INDEX) env.DSH_SAG2_MEMORY_INDEX = resolve(env.DSH_SAG2_MEMORY_INDEX)
  return { env, scopes, adminScopes, namespace, owner, timeoutMs, python, db }
}

function request(config, name, args, admin) {
  return new Promise((resolveResult, reject) => {
    const params = { name, arguments: args }
    const message = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call', params })
    const scopes = admin ? config.adminScopes : config.scopes
    const argv = ['-c', PYTHON_ENTRY, `--db=${config.db}`]
    for (const scope of scopes) argv.push(`--scope=${scope}`)
    if (config.owner) argv.push(`--owner=${config.owner}`)
    if (admin) argv.push('--admin')
    const child = spawn(config.python, argv, {
      cwd: pluginDir,
      env: config.env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
    })
    let stdout = ''
    let stderr = ''
    let settled = false
    let timer
    const finish = (callback, value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      callback(value)
    }
    const rejectOnce = (error) => finish(reject, error)
    const resolveOnce = (value) => finish(resolveResult, value)
    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')
    child.stdout.on('data', (chunk) => {
      stdout += chunk
      if (Buffer.byteLength(stdout, 'utf8') > MAX_RESPONSE_BYTES) {
        child.kill()
        rejectOnce(new Error('memory service response exceeded the size limit'))
      }
    })
    child.stderr.on('data', (chunk) => {
      stderr += chunk
      if (Buffer.byteLength(stderr, 'utf8') > MAX_RESPONSE_BYTES) stderr = stderr.slice(-MAX_RESPONSE_BYTES)
    })
    child.once('error', (error) => rejectOnce(new Error(`${PYTHON_HINT} ${error.message}`, { cause: error })))
    child.stdin.once('error', (error) => {
      // A process that exited before consuming stdin reports the startup error on close.
      if (error.code !== 'EPIPE') rejectOnce(error)
    })
    child.once('close', (code) => {
      if (settled) return
      if (code !== 0) {
        const message = stderr.trim() || `memory service exited with code ${code}`
        rejectOnce(new Error(code === 9009 ? `${PYTHON_HINT} ${message}` : message))
        return
      }
      try {
        const response = JSON.parse(stdout.trim().split('\n').pop())
        if (response.error) rejectOnce(new Error(response.error.message || 'memory service request failed'))
        else resolveOnce(response.result)
      } catch (error) {
        rejectOnce(new Error(`invalid memory service response: ${error.message}`))
      }
    })
    timer = setTimeout(() => {
      child.kill()
      rejectOnce(new Error(`memory service request timed out after ${config.timeoutMs} ms`))
    }, config.timeoutMs)
    child.stdin.end(message + '\n')
  })
}

function textOutput() {
  return {
    schema: { type: 'object' },
    render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
  }
}

export function apply(ctx) {
  if (!ctx?.tools?.register) return
  const config = configuration()
  // Register JSON Schema directly so a profile needs only the injected tools service.
  function toolDefinition(name, description, properties, required, { admin = false } = {}) {
    return {
      name,
      description,
      parameters: { type: 'object', properties, required },
      output: textOutput(),
      async execute(args = {}) {
        const response = await request(config, name, args, admin)
        return response?.structuredContent ?? response
      },
    }
  }

  const registrations = [
    toolDefinition('memory_search', 'Search committed memories within the configured scopes.', {
      query: { type: 'string' },
      namespace: { type: 'string' },
      branch: { type: 'string' },
      topK: { type: 'integer' },
    }, ['query']),
    toolDefinition('memory_propose', 'Propose a memory for later review and commit.', {
      namespace: { type: 'string', description: 'Target namespace. Defaults to the configured namespace if set.' },
      kind: { type: 'string' },
      text: { type: 'string' },
      source: { type: 'object', properties: { type: { type: 'string' } }, required: ['type'] },
      scope: { type: 'array', items: { type: 'string' }, description: 'Defaults to the target namespace alone.' },
      branch: { type: 'string' },
      confidence: { type: 'number' },
      expiresAt: { type: 'string' },
    }, config.namespace ? ['kind', 'text', 'source'] : ['namespace', 'kind', 'text', 'source']),
    toolDefinition('memory_get', 'Read one memory after scope authorization.', {
      memoryId: { type: 'string' },
    }, ['memoryId']),
  ]
  if (config.adminScopes.length) {
    registrations.push(
      toolDefinition('memory_commit', 'Commit a proposed memory.', {
        memoryId: { type: 'string' },
        supersedes: { type: 'string' },
      }, ['memoryId'], { admin: true }),
      toolDefinition('memory_forget', 'Forget one memory and create a tombstone.', {
        memoryId: { type: 'string' },
        reason: { type: 'string' },
      }, ['memoryId'], { admin: true }),
      toolDefinition('memory_rebuild', 'Rebuild the local search index.', {}, [], { admin: true }),
    )
  }
  for (const definition of registrations) ctx.tools.register(definition)
}
