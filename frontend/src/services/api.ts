import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 120000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// AI generation (especially reasoning models) can take 60-180 seconds;
// we expose a separate long-timeout instance for those calls.
const apiLongTimeout = axios.create({
  baseURL: '/api',
  timeout: 300000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Share interceptor logic
const _attachInterceptor = (instance: typeof api) => {
  instance.interceptors.response.use(
    (response) => response,
    (error) => {
      const body = error.response?.data
      const detail = body?.detail
      let msg: string
      if (typeof detail === 'string') {
        msg = detail
      } else if (detail && typeof detail === 'object') {
        msg = detail.detail || detail.message || error.message || '请求失败'
      } else {
        msg = body?.message || error.message || '请求失败'
      }
      console.error('API Error:', msg, error.response?.status)
      return Promise.reject(error)
    }
  )
}
_attachInterceptor(api)
_attachInterceptor(apiLongTimeout)

// Response interceptor
api.interceptors.response.use(
  (response) => response,
  (error) => {
    // Unwrap FastAPI detail payload to log the actual reason, not just
    // the generic outer "message" string (e.g. log "API key invalid"
    // instead of "AI chat failed").
    const body = error.response?.data
    const detail = body?.detail
    let msg: string
    if (typeof detail === 'string') {
      msg = detail
    } else if (detail && typeof detail === 'object') {
      msg = detail.detail || detail.message || error.message || '请求失败'
    } else {
      msg = body?.message || error.message || '请求失败'
    }
    console.error('API Error:', msg, error.response?.status)
    return Promise.reject(error)
  }
)

// Device APIs
export const deviceAPI = {
  list: () => api.get('/devices/'),
  get: (id: string) => api.get(`/devices/${id}`),
  create: (data: any) => api.post('/devices/', data),
  update: (id: string, data: any) => api.put(`/devices/${id}`, data),
  delete: (id: string) => api.delete(`/devices/${id}`),
  discover: () => api.get('/devices/discover'),
  /** Physical COM / tty ports for the serial-port drop-down. */
  listSerialPorts: () => api.get('/devices/serial-ports'),
  connect: (deviceId: string, config?: any) =>
    api.post('/devices/connect', { device_id: deviceId, config }),
  disconnect: (id: string) => api.post(`/devices/${id}/disconnect`),
  sendCommand: (id: string, command: string) =>
    api.post(`/devices/${id}/command`, { command }),
  // Physical interface (connection) configuration
  listInterfaces: () => api.get('/devices/interfaces'),
  getInterface: (id: string) => api.get(`/devices/${id}/interface`),
  updateInterface: (id: string, connectionType: string, params: any, protocol?: string) =>
    api.put(`/devices/${id}/interface`, {
      connection_type: connectionType,
      params,
      protocol,
    }),
}

// AI APIs — use long timeout because reasoning models can take minutes
export interface StreamHandlers {
  onMeta?: (sessionId: string) => void
  onDelta?: (content: string) => void
  onReasoning?: (content: string) => void
  onDone?: (data: { session_id: string; usage?: any }) => void
  onError?: (message: string) => void
}

/** Dispatch one SSE frame (already split by a blank line) to the handlers. */
function handleSseFrame(raw: string, handlers: StreamHandlers) {
  let event = 'message'
  const dataLines: string[] = []
  for (const line of raw.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
  }
  if (dataLines.length === 0) return
  let data: any
  try {
    data = JSON.parse(dataLines.join('\n'))
  } catch {
    return
  }
  switch (event) {
    case 'meta': handlers.onMeta?.(data.session_id); break
    case 'delta': handlers.onDelta?.(data.content ?? ''); break
    case 'reasoning': handlers.onReasoning?.(data.content ?? ''); break
    case 'done': handlers.onDone?.(data); break
    case 'error': handlers.onError?.(data.message ?? 'AI request failed'); break
  }
}

export const aiAPI = {
  listModels: () => api.get('/ai/models'),
  createModel: (data: any) => api.post('/ai/models', data),
  updateModel: (id: string, data: any) => api.put(`/ai/models/${id}`, data),
  deleteModel: (id: string) => api.delete(`/ai/models/${id}`),
  activateModel: (id: string) => api.post(`/ai/models/${id}/activate`),
  testModel: (id: string) => apiLongTimeout.post(`/ai/models/${id}/test`),
  chat: (data: any) => apiLongTimeout.post('/ai/chat', data),
  /**
   * Stream a chat reply over SSE. axios cannot consume a streaming body, so
   * this uses fetch + ReadableStream directly; the caller owns the
   * AbortController and cancels it to stop generation.
   */
  chatStream: async (data: any, handlers: StreamHandlers, signal?: AbortSignal) => {
    const resp = await fetch('/api/ai/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
      signal,
    })
    if (!resp.ok || !resp.body) {
      let detail = `HTTP ${resp.status}`
      try {
        const body = await resp.json()
        const d = body?.detail
        detail = (typeof d === 'object' ? (d?.detail || d?.message) : d) || detail
      } catch { /* non-JSON error body */ }
      handlers.onError?.(detail)
      return
    }
    const reader = resp.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
      let idx: number
      while ((idx = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, idx)
        buffer = buffer.slice(idx + 2)
        if (frame.trim()) handleSseFrame(frame, handlers)
      }
    }
    if (buffer.trim()) handleSseFrame(buffer.trim(), handlers)
  },
  generateTestCases: (data: any) => apiLongTimeout.post('/ai/generate-testcases', data),
  // Conversational revision of an already generated test-case set
  refineTestCases: (data: any) => apiLongTimeout.post('/ai/refine-testcases', data),
  // Condense a conversation into durable project memory notes
  extractMemory: (data: any) => apiLongTimeout.post('/ai/memory/extract', data),
  naturalLanguageQuery: (data: any) => apiLongTimeout.post('/ai/query', data),
  // Conversation sessions (multi-conversation sidebar)
  listSessions: () => api.get('/ai/sessions'),
  getSessionMessages: (id: string) => api.get(`/ai/sessions/${encodeURIComponent(id)}/messages`),
  deleteSession: (id: string) => api.delete(`/ai/sessions/${encodeURIComponent(id)}`),
  transcribeSpeech: (file: File) => {
    const formData = new FormData()
    formData.append('file', file)
    return apiLongTimeout.post('/ai/speech/transcribe', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },
}

// Test Case APIs
export const testCaseAPI = {
  list: () => api.get('/testcases/'),
  get: (id: string) => api.get(`/testcases/${id}`),
  create: (data: any) => api.post('/testcases/', data),
  update: (id: string, data: any) => api.put(`/testcases/${id}`, data),
  delete: (id: string) => api.delete(`/testcases/${id}`),
  generate: (data: any) => api.post('/testcases/generate', data),
  // Import AI-generated test cases with flows
  importAiResult: (data: any) => api.post('/testcases/import-ai-result', data),
  // Flowchart
  getFlow: (id: string) => api.get(`/testcases/${id}/flow`),
  createFlow: (id: string, data: any) => api.post(`/testcases/${id}/flow`, data),
  updateFlow: (id: string, data: any) => api.put(`/testcases/${id}/flow`, data),
  // Code generation
  generateCode: (id: string) => api.post(`/testcases/${id}/generate-code`),
  // Device bindings that outlived their device (device deleted + re-added)
  staleDevices: () => api.get('/testcases/stale-devices'),
  rebindDevices: () => api.post('/testcases/rebind-devices'),
  // Switch a case to another device by 设备ID号 — returns regenerated code
  switchDevice: (id: string, toDeviceKey: string, fromDeviceKey?: string) =>
    api.post(`/testcases/${id}/switch-device`, {
      to_device_key: toDeviceKey,
      from_device_key: fromDeviceKey || null,
    }),
  backfillDeviceKeys: () => api.post('/testcases/backfill-device-keys'),
  // Result parsing preview (uses the same engine as the execution)
  parsePreview: (raw: string, parsers: any[]) =>
    api.post('/testcases/parse-preview', { raw, parsers }),
  // Historical trend of parsed values (read back from stored step results)
  parsedTrend: (id: string, limit = 50) =>
    api.get(`/testcases/${id}/parsed-trend`, { params: { limit } }),
}

// Execution APIs
export const executionAPI = {
  list: (testCaseId?: string) =>
    api.get('/executions/', { params: { test_case_id: testCaseId } }),
  get: (id: string) => api.get(`/executions/${id}`),
  run: (testCaseId: string, options?: any) =>
    api.post('/executions/run', { test_case_id: testCaseId, options }),
  stop: (id: string) => api.post(`/executions/${id}/stop`),
}

// Execution plan APIs (batch orchestration)
export const planAPI = {
  list: () => api.get('/execution-plans/'),
  get: (id: string) => api.get(`/execution-plans/${id}`),
  create: (data: any) => api.post('/execution-plans/', data),
  update: (id: string, data: any) => api.put(`/execution-plans/${id}`, data),
  delete: (id: string) => api.delete(`/execution-plans/${id}`),
  duplicate: (id: string) => api.post(`/execution-plans/${id}/duplicate`),
  // Draft validation — no save needed, debounced while the user edits.
  validateDraft: (data: any) => api.post('/execution-plans/validate', data),
  validate: (id: string) => api.get(`/execution-plans/${id}/validate`),
  resolveDevices: (id: string) => api.post(`/execution-plans/${id}/resolve-devices`),
  run: (id: string) => api.post(`/execution-plans/${id}/run`),
}

// Batch run APIs
export const planRunAPI = {
  list: (planId?: string) =>
    api.get('/execution-runs/', { params: { plan_id: planId, page_size: 50 } }),
  get: (id: string) => api.get(`/execution-runs/${id}`),
  stop: (id: string) => api.post(`/execution-runs/${id}/stop`),
  stopItem: (runId: string, itemId: string) =>
    api.post(`/execution-runs/${runId}/items/${itemId}/stop`),
}

// Log APIs
export const logAPI = {
  list: (params?: any) => api.get('/logs/', { params }),
  exportCSV: (params?: any) =>
    api.get('/logs/export/csv', { params, responseType: 'blob' }),
}

// Report APIs
export const reportAPI = {
  list: () => api.get('/reports/'),
  generate: (data: any) => api.post('/reports/generate', data),
  listTemplates: () => api.get('/reports/templates'),
  createTemplate: (data: any) => api.post('/reports/templates', data),
}

// Custom dashboard APIs
export const dashboardAPI = {
  list: () => api.get('/dashboards/'),
  get: (id: string) => api.get(`/dashboards/${id}`),
  create: (data: any) => api.post('/dashboards/', data),
  update: (id: string, data: any) => api.put(`/dashboards/${id}`, data),
  delete: (id: string) => api.delete(`/dashboards/${id}`),
  duplicate: (id: string) => api.post(`/dashboards/${id}/duplicate`),
  setDefault: (id: string) => api.post(`/dashboards/${id}/set-default`),
  importJson: (data: any) => api.post('/dashboards/import', data),
  snapshot: (testCaseId?: string | null, limit = 50, since?: string | null) =>
    api.get('/dashboards/snapshot', {
      params: {
        test_case_id: testCaseId || undefined,
        limit,
        since: since || undefined,
      },
    }),
}

// System control APIs
export const systemAPI = {
  restart: () => api.post('/system/restart'),
  // Closing/exit handshake: the backend exits when the last page goes away
  // (see backend/app/core/session_guard.py).
  shutdown: () => api.post('/system/shutdown'),
}

// Plugin APIs
export const pluginAPI = {
  list: () => api.get('/plugins/'),
  install: (data: any) => api.post('/plugins/install', data),
  discovered: () => api.get('/plugins/discovered'),
  installDiscovered: (item: any) =>
    api.post('/plugins/install', {
      name: item.name,
      version: item.version || '1.0.0',
      description: item.description,
      protocol_type: item.protocol_name,
      file_path: item.file_path,
      module_name: item.module_name,
      class_name: item.class_name,
    }),
  enable: (id: string) => api.post(`/plugins/${id}/enable`),
  disable: (id: string) => api.post(`/plugins/${id}/disable`),
  addDevice: (id: string) => api.post(`/plugins/${id}/add-device`),
  listSkills: () => api.get('/plugins/skills'),
  getSkill: (protocol: string) => api.get(`/plugins/skills/${protocol}`),
  createSkill: (data: any) => api.post('/plugins/skills', data),
  updateSkill: (protocol: string, data: any) => api.put(`/plugins/skills/${protocol}`, data),
  importSkill: (data: any) => api.post('/plugins/skills/import', data),
  deleteSkill: (protocol: string) => api.delete(`/plugins/skills/${protocol}`),
}

// Plugin editor APIs (templates + plugin source files)
export const pluginEditorAPI = {
  listTemplates: () => api.get('/plugin-editor/templates'),
  getTemplate: (key: string) => api.get(`/plugin-editor/templates/${key}`),
  listFiles: () => api.get('/plugin-editor/files'),
  readFile: (moduleName: string) => api.get(`/plugin-editor/files/${moduleName}`),
  createFile: (data: any) => api.post('/plugin-editor/files', data),
  writeFile: (moduleName: string, content: string) =>
    api.put(`/plugin-editor/files/${moduleName}`, { content }),
  deleteFile: (moduleName: string) => api.delete(`/plugin-editor/files/${moduleName}`),
  validate: (moduleName: string, content?: string) =>
    api.post('/plugin-editor/validate', { module_name: moduleName, content }),
}

// Project memory (Project_<name> Memory.md)
export const memoryAPI = {
  list: () => api.get('/memory'),
  read: (name: string) => api.get(`/memory/${encodeURIComponent(name)}`),
  write: (data: { name: string; content: string; mode?: string; title?: string }) =>
    api.post('/memory', data),
  remove: (name: string) => api.delete(`/memory/${encodeURIComponent(name)}`),
}

// Project engineering file — bundle / 另存为 / 导入 / 导出 / 重命名
export const projectAPI = {
  list: () => api.get('/projects'),
  exportBundle: (data?: { sections?: string[]; project_name?: string }) =>
    api.post('/projects/export', data || {}),
  save: (name: string, sections?: string[]) =>
    api.post('/projects/save', { name, sections }),
  importBundle: (bundle: any, sections?: string[], mode: string = 'merge') =>
    api.post('/projects/import', { bundle, sections, mode }),
  get: (name: string) => api.get(`/projects/${encodeURIComponent(name)}`),
  rename: (name: string, newName: string) =>
    api.put(`/projects/${encodeURIComponent(name)}`, { new_name: newName }),
  remove: (name: string) => api.delete(`/projects/${encodeURIComponent(name)}`),
  sync: (name: string, sections?: string[]) =>
    api.post(`/projects/${encodeURIComponent(name)}/sync`, { sections }),
  // 新建项目工程：清空配置（默认保留 AI 模型设置）
  newProject: (sections?: string[], keepModels: boolean = true) =>
    api.post('/projects/new', { sections, keep_models: keepModels, confirm: true }),
}

export const feedbackAPI = {
  submit: (data: any) => api.post('/feedback', data),
  list: (limit = 50) => api.get('/feedback', { params: { limit } }),
  getSettings: () => api.get('/feedback/settings'),
  putSettings: (data: any) => api.put('/feedback/settings', data),
}

export const updateAPI = {
  check: () => api.get('/update/check'),
  status: () => api.get('/update/status'),
  /** The server decides *what* to download; the client only says "go". */
  download: () => api.post('/update/download', {}),
  /** Only the token issued by a verified download can be applied. */
  apply: (token: string) => api.post('/update/apply', { token }),
  ignore: (version: string) => api.post('/update/ignore', { version }),
  getSettings: () => api.get('/update/settings'),
  putSettings: (data: any) => api.put('/update/settings', data),
}

export const helpAPI = {
  /** Manuals bundled with the backend (``docs/*.md``), served as markdown. */
  listDocs: () => api.get('/help/docs'),
  getDoc: (id: string) => api.get(`/help/docs/${id}`),
}

/**
 * Project sections (issue #27).
 *
 * ``labelKey`` — not ``label``. The names used to be hard-coded Chinese here,
 * which put them permanently out of ``t()``'s reach: English users saw Chinese
 * no matter how complete the catalogue was. Render sites call ``t(s.labelKey)``.
 */
export const PROJECT_SECTIONS = [
  { key: 'models', labelKey: 'section.models' },
  { key: 'devices', labelKey: 'section.devices' },
  { key: 'plugins', labelKey: 'section.plugins' },
  { key: 'skills', labelKey: 'section.skills' },
  { key: 'test_cases', labelKey: 'section.testCases' },
  { key: 'execution_plans', labelKey: 'section.executionPlans' },
  { key: 'dashboards', labelKey: 'section.dashboards' },
]

export const MEMORY_SECTIONS = PROJECT_SECTIONS

// CAN DBC APIs (issue #24)
export const dbcAPI = {
  importJson: (data: { filename?: string; content: string }) => api.post('/dbc/import', data),
  upload: (file: File) => {
    const formData = new FormData()
    formData.append('file', file)
    return api.post('/dbc/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },
  listFiles: () => api.get('/dbc/files'),
  getFile: (id: string) => api.get(`/dbc/files/${id}`),
  deleteFile: (id: string) => api.delete(`/dbc/files/${id}`),
  searchFile: (id: string, q: string) => api.get(`/dbc/files/${id}/search`, { params: { q } }),
  // Cross-file lookup used by the AI assistant's DBC skill (issue #35).
  resolve: (q: string, fileId?: string) =>
    api.get('/dbc/resolve', { params: { q, ...(fileId ? { file_id: fileId } : {}) } }),
  getMessage: (id: string) => api.get(`/dbc/messages/${id}`),
  getSignal: (id: string) => api.get(`/dbc/signals/${id}`),
  signalParserSpec: (signalId: string) => api.post(`/dbc/signals/${signalId}/parser-spec`),
  preview: (data: any) => api.post('/dbc/preview', data),
}

export default api
