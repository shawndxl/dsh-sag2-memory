import { spawn } from 'node:child_process'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

let defineTool
try {
  ({ defineTool } = await import('@deepseek-ai/dsh-tools'))
} catch {
  // Desktop profiles may omit this optional peer. The host still accepts the
  // tool descriptor shape, so keep the plugin loadable and register directly.
  defineTool = (definition) => definition
}

export const name = 'sag2-memory'
export const inject = ['tools']

const pluginDir = dirname(fileURLToPath(import.meta.url))
const defaultDb = join(process.env.DSH_HOME || join(homedir(), '.dsh'), 'data', 'dsh-sag2-memory.sqlite')
const DEFAULT_REQUEST_TIMEOUT_MS = 30_000
const MAX_RESPONSE_BYTES = 1_048_576

function configuredDb() {
  return resolve(process.env.DSH_SAG2_MEMORY_DB || defaultDb)
}

function configuredScopes() {
  const raw = process.env.DSH_SAG2_MEMORY_SCOPES || 'project:dafeiyu'
  return raw.split(',').map((value) => value.trim()).filter(Boolean)
}

function configuredTimeout() {
  const value = Number.parseInt(process.env.DSH_SAG2_MEMORY_TIMEOUT_MS || '', 10)
  return Number.isFinite(value) && value >= 1_000 && value <= 300_000
    ? value
    : DEFAULT_REQUEST_TIMEOUT_MS
}

function configuredAdminScopes() {
  const raw = process.env.DSH_SAG2_MEMORY_ADMIN_SCOPES || ''
  return raw.split(',').map((value) => value.trim()).filter(Boolean)
}

function adminEnabled() {
  return configuredAdminScopes().length > 0
}

function pythonCommand() {
  return process.env.DSH_SAG2_MEMORY_PYTHON || 'python'
}

function request(method, params = {}, { admin = false } = {}) {
  return new Promise((resolveResult, reject) => {
    if (admin && !adminEnabled()) {
      reject(new Error('administrator mode is disabled; set DSH_SAG2_MEMORY_ADMIN_SCOPES'))
      return
    }
    const db = configuredDb()
    const srcDir = join(pluginDir, 'src')
    const args = ['-m', 'dsh_sag2_memory.mcp_server', '--db', db]
    const scopes = admin ? configuredAdminScopes() : configuredScopes()
    if (scopes.length === 0) {
      reject(new Error(admin ? 'administrator mode has no configured scopes' : 'no memory scopes configured'))
      return
    }
    for (const scope of scopes) args.push('--scope', scope)
    if (admin) args.push('--admin')
    const child = spawn(pythonCommand(), args, {
      cwd: pluginDir,
      env: { ...process.env, PYTHONPATH: srcDir, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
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
    child.once('error', rejectOnce)
    child.stdin.once('error', rejectOnce)
    child.once('close', (code) => {
      if (settled) return
      if (code !== 0) {
        rejectOnce(new Error(stderr.trim() || `memory service exited with code ${code}`))
        return
      }
      try {
        const response = JSON.parse(stdout.trim().split('\n').filter(Boolean).pop() || '{}')
        if (response.error) rejectOnce(new Error(response.error.message || 'memory service request failed'))
        else resolveOnce(response.result)
      } catch (error) {
        rejectOnce(new Error(`invalid memory service response: ${error.message}`))
      }
    })
    timer = setTimeout(() => {
      child.kill()
      rejectOnce(new Error(`memory service request timed out after ${configuredTimeout()} ms`))
    }, configuredTimeout())
    child.stdin.end(JSON.stringify({ jsonrpc: '2.0', id: 1, method, params }) + '\n')
  })
}

function textOutput() {
  return {
    schema: { type: 'json' },
    render: (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }],
  }
}

function toolDefinition(name, description, parameters, method, transform = (args) => args, options = {}) {
  return {
    name,
    description,
    parameters,
    output: textOutput(),
    async execute(args = {}) {
      const response = await request('tools/call', { name: method, arguments: transform(args) }, options)
      return response?.structuredContent ?? response
    },
  }
}

export function apply(ctx) {
  if (!ctx?.tools?.register) return
  const registrations = [
    toolDefinition('memory_search', 'Search committed SAG2 memories visible to the current scopes.', {
      query: { type: 'string', required: true },
      namespace: { type: 'string' },
      branch: { type: 'string' },
      topK: { type: 'integer' },
    }, 'memory_search'),
    toolDefinition('memory_propose', 'Propose a memory for later review and commit.', {
      namespace: { type: 'string', required: true },
      kind: { type: 'string', required: true },
      text: { type: 'string', required: true },
      source: { type: 'json', required: true },
      scope: { type: 'array', items: { type: 'string' }, required: true },
      branch: { type: 'string' },
      confidence: { type: 'number' },
      expiresAt: { type: 'string' },
    }, 'memory_propose'),
    toolDefinition('memory_get', 'Read one memory after scope authorization.', {
      memoryId: { type: 'string', required: true },
    }, 'memory_get'),
  ]
  if (adminEnabled()) {
    registrations.push(
      toolDefinition('memory_commit', 'Commit a proposed memory.', {
        memoryId: { type: 'string', required: true },
        supersedes: { type: 'string' },
      }, 'memory_commit', (args) => args, { admin: true }),
      toolDefinition('memory_forget', 'Forget one memory and create a tombstone.', {
        memoryId: { type: 'string', required: true },
        reason: { type: 'string' },
      }, 'memory_forget', (args) => args, { admin: true }),
      toolDefinition('memory_rebuild', 'Rebuild the local SAG2 search index.', {
      }, 'memory_rebuild', (args) => args, { admin: true }),
    )
  }
  for (const definition of registrations) ctx.tools.register(defineTool(definition))
}
