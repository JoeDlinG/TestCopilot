import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Card, Input, Button, Select, Space, Typography, message, Tag,
  Collapse, Empty, List, Tabs, Tooltip, Modal, Divider, Alert,
  Upload, Image, Checkbox,
} from 'antd'
import {
  SendOutlined, AudioOutlined,
  DiffOutlined, SearchOutlined, SettingOutlined, StopOutlined,
  ClearOutlined, ApiOutlined, ImportOutlined, CheckCircleOutlined,
  EyeOutlined, BulbOutlined, SaveOutlined, DeleteOutlined,
  FileMarkdownOutlined, EditOutlined, PaperClipOutlined, FileOutlined,
  ReloadOutlined, DatabaseOutlined,
} from '@ant-design/icons'
import { aiAPI, testCaseAPI, pluginAPI, deviceAPI, memoryAPI, dbcAPI } from '../services/api'
import { extractData, extractItems, extractItemsCompat, unwrapPayload, handleApiError, _errorMessage } from '../services/apiHelper'
import { useChatStore } from '../stores/chatStore'
import TestCasePreviewModal from '../components/ai/TestCasePreviewModal'
import SessionList from '../components/ai/SessionList'
import MessageBubble from '../components/ai/MessageBubble'
import DbcViewer, { DBC_CHANGED_EVENT } from '../components/dbc/DbcViewer'
import type { AIModel, TestCase } from '../types'
import { useI18n } from '../i18n'

const { Title, Text } = Typography
const { TextArea } = Input

// Virtual built-in "skills" that are always available (not from plugins).
// Checked by default so users immediately get test-case generation capability.
const BUILTIN_TESTGEN = '__builtin_testgen'
const BUILTIN_DBC = '__builtin_dbc'

const BUILTIN_SKILLS = (tr: (k: string) => string) => [
  { name: tr('card.caseGeneration'), protocol: BUILTIN_TESTGEN, default: true },
  // CAN DBC 解析 (issue #35): enabled automatically once a DBC is imported.
  { name: tr('ai.dbcSkill'), protocol: BUILTIN_DBC, default: false },
]

/** Height of the scrollable output area (the input stays visible below it). */
const OUTPUT_STYLE: React.CSSProperties = {
  height: 'calc(100vh - 400px)',
  minHeight: 260,
  overflow: 'auto',
}

const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024

interface Attachment {
  uid: string
  name: string
  size: number
  mime: string
  /** base64 payload WITHOUT the `data:...;base64,` prefix */
  data: string
  kind: 'image' | 'file' | 'dbc'
  /** Set for `.dbc` attachments: the imported DBC file record. */
  dbcId?: string
  dbcName?: string
}

const isDbcFile = (file: File) => /\.dbc$/i.test(file.name || '')

/**
 * Device scoping (issue #36 follow-up). Mirrors the server rule in
 * `ai_service._scope_devices`: only devices actually named in the requirement
 * may be handed to the generator, otherwise a request like "let the gateway
 * receive a frame" also lets the model add an unrelated CAN adapter as the
 * stimulus sender.
 */
const normToken = (value: string) => (value || '').toLowerCase().replace(/[^0-9a-z\u4e00-\u9fff]+/g, '')

const deviceNeedles = (device: any): string[] => {
  const name = String(device?.name || '')
  const out: string[] = []
  const token = normToken(name)
  if (token.length >= 3) out.push(token)
  const words = name.split(/[^0-9a-zA-Z\u4e00-\u9fff]+/).filter(Boolean)
  if (words.length >= 2 && words.every((w) => /^[\x00-\x7F]+$/.test(w))) {
    const letters = words.filter((w) => /^[a-zA-Z]/.test(w)).map((w) => w[0].toLowerCase()).join('')
    const digits = words.filter((w) => /^\d+$/.test(w)).join('')
    const alias = `${letters}${digits}`
    if (alias.length >= 3 && !out.includes(alias)) out.push(alias)
  }
  return out
}

/** Devices a requirement names; empty when it names none. */
const matchDevicesForText = (devices: any[], text: string): any[] => {
  const norm = normToken(text)
  if (!norm || devices.length === 0) return []
  const byName = devices.filter((d) => deviceNeedles(d).some((n) => n && norm.includes(n)))
  if (byName.length > 0) return byName
  return devices.filter((d) => {
    const protocol = normToken(String(d?.protocol || ''))
    return protocol.length >= 3 && norm.includes(protocol)
  })
}

const readFileAsBase64 = (file: File, t: (k: string) => string): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error || new Error(t('msg.readFileFailed')))
    reader.readAsDataURL(file)
  })

export default function AIChat() {
  const { t } = useI18n()
  const navigate = useNavigate()

  // --- global persisted state (survives page switches) ---
  const sessionId = useChatStore((s) => s.sessionId)
  const messages = useChatStore((s) => s.messages)
  const testCaseResult = useChatStore((s) => s.testCaseResult)
  const queryResult = useChatStore((s) => s.queryResult)
  const activeTab = useChatStore((s) => s.activeTab)
  const selectedSkills = useChatStore((s) => s.selectedSkills)
  const input = useChatStore((s) => s.input)
  const refineInput = useChatStore((s) => s.refineInput)
  const memoryProject = useChatStore((s) => s.memoryProject)

  const setSessionId = useChatStore((s) => s.setSessionId)
  const addMessage = useChatStore((s) => s.addMessage)
  const appendToLast = useChatStore((s) => s.appendToLast)
  const appendReasoningToLast = useChatStore((s) => s.appendReasoningToLast)
  const removeLastAssistant = useChatStore((s) => s.removeLastAssistant)
  const setMessages = useChatStore((s) => s.setMessages)
  const setTestCaseResult = useChatStore((s) => s.setTestCaseResult)
  const setQueryResult = useChatStore((s) => s.setQueryResult)
  const setActiveTab = useChatStore((s) => s.setActiveTab)
  const setSelectedSkills = useChatStore((s) => s.setSelectedSkills)
  const setInput = useChatStore((s) => s.setInput)
  const setRefineInput = useChatStore((s) => s.setRefineInput)
  const setMemoryProject = useChatStore((s) => s.setMemoryProject)
  const clearStore = useChatStore((s) => s.clear)
  const bumpSessionVersion = useChatStore((s) => s.bumpSessionVersion)

  // --- local UI-only state ---
  const [models, setModels] = useState<AIModel[]>([])
  // Distinguishes "still loading" from "genuinely none configured" so the
  // setup hint never flashes before the request resolves.
  const [modelsLoaded, setModelsLoaded] = useState(false)
  const [activeModel, setActiveModel] = useState<string>('')
  const [streaming, setStreaming] = useState(false)
  const [slashIndex, setSlashIndex] = useState(0)
  const [genLoading, setGenLoading] = useState(false)
  const [queryLoading, setQueryLoading] = useState(false)
  const [pluginSkills, setPluginSkills] = useState<any[]>([])
  const [importingIds, setImportingIds] = useState<Set<string>>(new Set())
  const [importingAll, setImportingAll] = useState(false)
  const [devices, setDevices] = useState<any[]>([])

  // --- generated test case: preview + conversational refinement ---
  const [previewCase, setPreviewCase] = useState<any | null>(null)
  const [refining, setRefining] = useState(false)
  const [refineLog, setRefineLog] = useState<string[]>([])

  // --- attachments (files + images) ---
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [dragging, setDragging] = useState(false)

  // --- CAN DBC (issue #35) ---
  const [dbcCount, setDbcCount] = useState(0)
  const [dbcInfo, setDbcInfo] = useState<any | null>(null)
  const [dbcRefusal, setDbcRefusal] = useState('')
  const [dbcCandidates, setDbcCandidates] = useState<any[]>([])
  const [dbcPickOpen, setDbcPickOpen] = useState(false)
  const [dbcPendingText, setDbcPendingText] = useState('')
  // Device scope confirmation: opened only when the requirement names no device.
  const [devicePickOpen, setDevicePickOpen] = useState(false)
  const [devicePickIds, setDevicePickIds] = useState<string[]>([])
  const [devicePickCandidates, setDevicePickCandidates] = useState<any[]>([])
  const [devicePickText, setDevicePickText] = useState('')
  const [devicePickDbcId, setDevicePickDbcId] = useState<string | undefined>(undefined)
  const [scopeUsed, setScopeUsed] = useState<string[]>([])

  // --- project memory ---
  const [memories, setMemories] = useState<any[]>([])
  const [memDraft, setMemDraft] = useState('')
  const [memView, setMemView] = useState<{ name: string; content: string } | null>(null)
  const [extracting, setExtracting] = useState(false)
  const [memSaving, setMemSaving] = useState(false)

  const messagesEndRef = useRef<HTMLDivElement>(null)
  const abortRef = useRef<AbortController | null>(null)

  /** Compact device payload sent to the generator (id + protocol + name). */
  const devicePayload = () => (Array.isArray(devices) ? devices : []).map((d: any) => ({
    id: d.id,
    name: d.name,
    type: d.type,
    protocol: d.protocol,
    status: d.status,
  }))

  const attachmentPayload = () =>
    attachments.map((a) => ({ name: a.name, size: a.size, mime: a.mime, data: a.data }))

  useEffect(() => {
    loadModels()
    loadPluginSkills()
    loadDevices()
    loadMemories()
    loadDbcLibrary()
    const store = useChatStore.getState()
    if (store.selectedSkills.length === 0) {
      store.setSelectedSkills(
        BUILTIN_SKILLS(t).filter((s) => s.default).map((s) => s.protocol),
      )
    }
  }, [])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  // Esc stops an in-flight generation (Phase 5); harmless when idle.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') abortRef.current?.abort()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const loadDevices = async () => {
    try {
      const res = await deviceAPI.list()
      setDevices(extractItems(res))
    } catch { /* device list is optional */ }
  }

  const loadModels = async () => {
    try {
      const res = await aiAPI.listModels()
      const ml = extractData(res, [])
      setModels(ml)
      const best: any = ml.find((m: any) => m.is_default) || ml.find((m: any) => m.status === 'active') || ml[0]
      if (best?.id) setActiveModel(best.id)
    } catch (err) {
      console.error('Failed to load models:', err)
    } finally {
      setModelsLoaded(true)
    }
  }

  const loadPluginSkills = async () => {
    try {
      const res = await pluginAPI.listSkills()
      setPluginSkills(extractData(res, []))
    } catch { /* ignore */ }
  }

  // --- CAN DBC library (issue #35) ---
  const loadDbcLibrary = async () => {
    try {
      const res = await dbcAPI.listFiles()
      const items = extractItemsCompat<any>(res)
      setDbcCount(items.length)
      // The DBC skill only makes sense once something is imported; turn it on
      // automatically so "发送 DBC 中的消息 xxx" works without extra clicks.
      if (items.length > 0) {
        const cur = useChatStore.getState().selectedSkills
        if (!cur.includes(BUILTIN_DBC)) setSelectedSkills([...cur, BUILTIN_DBC])
      }
    } catch { /* the DBC tab reports its own load errors */ }
  }

  /** Import a `.dbc` attachment into the persistent DBC library. */
  const importDbcAttachment = async (file: File) => {
    try {
      const res = await dbcAPI.upload(file)
      const payload = unwrapPayload<{
        id?: string; name?: string; duplicate?: boolean; warning?: string
      }>(res)
      // A 200 with no file record is not a successful import.
      if (!payload || !payload.id) throw new Error(t('dbc.importEmptyResult'))
      if (payload.warning) message.warning(payload.warning)
      message.success(payload.duplicate ? t('ai.dbcDuplicate') : t('ai.dbcImported'))
      setAttachments((prev) => [...prev, {
        uid: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        name: file.name,
        size: file.size,
        mime: 'application/x-dbc',
        // The raw DBC text is not inlined: the assistant reads the imported
        // definition through the DBC skill, which is what keeps it accurate.
        data: '',
        kind: 'dbc',
        dbcId: payload.id,
        dbcName: payload.name,
      }])
      window.dispatchEvent(new CustomEvent(DBC_CHANGED_EVENT, { detail: payload }))
      void loadDbcLibrary()
    } catch (err) {
      handleApiError(err, t('ai.dbcImportFailed'))
    }
  }

  // --- Attachments ---
  const addFiles = async (fileList: FileList | File[]) => {
    const files = Array.from(fileList || [])
    for (const file of files) {
      if (file.size > MAX_ATTACHMENT_BYTES) {
        message.warning(`「${file.name}」${t('msg.over10mb')}`)
        continue
      }
      if (isDbcFile(file)) {
        await importDbcAttachment(file)
        continue
      }
      try {
        const dataUrl = await readFileAsBase64(file, t)
        const base64 = dataUrl.split(',')[1] || ''
        const mime = file.type || 'application/octet-stream'
        setAttachments((prev) => [...prev, {
          uid: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          name: file.name,
          size: file.size,
          mime,
          data: base64,
          kind: mime.startsWith('image/') ? 'image' : 'file',
        }])
      } catch {
        message.error(`${t('msg.readingPrefix')}${file.name}」${t('status.failed')}`)
      }
    }
  }

  const removeAttachment = (uid: string) =>
    setAttachments((prev) => prev.filter((a) => a.uid !== uid))

  // --- Project memory ---
  const loadMemories = async () => {
    try {
      const res = await memoryAPI.list()
      setMemories(extractData(res, []))
    } catch { /* optional */ }
  }

  const handleExtractMemory = async () => {
    if (!activeModel) { message.warning(t('msg.pickModelFirst')); return }
    if (messages.length === 0) { message.warning(t('msg.noConversation')); return }
    setExtracting(true)
    try {
      const existing = (memories.find((m) => m.name === memoryProject) && memView?.content) || ''
      const res = await aiAPI.extractMemory({
        model_id: activeModel,
        messages: messages.slice(-40).map((m) => ({ role: m.role, content: m.content })),
        project_name: memoryProject,
        existing_memory: existing,
      })
      const data: any = res.data?.data || res.data
      if (!data?.content) { message.warning(`AI ${t('msg.nothingExtracted')}`); return }
      setMemDraft(data.content)
      message.success(t('msg.memoryExtracted'))
    } catch (err) {
      handleApiError(err, t('msg.extractFailed'))
    } finally {
      setExtracting(false)
    }
  }

  const handleWriteMemory = async () => {
    if (!memDraft.trim()) { message.warning(t('msg.nothingToWrite')); return }
    setMemSaving(true)
    try {
      await memoryAPI.write({
        name: memoryProject, content: memDraft, mode: 'append', title: `AI ${t('card.assistantPoints')}`,
      })
      message.success(`${t('msg.memoryWritten')}_${memoryProject} Memory.md`)
      setMemDraft('')
      loadMemories()
      setMemView(null)
    } catch (err) {
      handleApiError(err, t('msg.writeMemoryFailed'))
    } finally {
      setMemSaving(false)
    }
  }

  const handleReadMemory = async (name: string) => {
    try {
      const res = await memoryAPI.read(name)
      const data: any = extractData(res, {})
      setMemView({ name, content: data.content || '' })
    } catch (err) {
      handleApiError(err, t('msg.readMemoryFailed'))
    }
  }

  const handleDeleteMemory = (name: string) => {
    Modal.confirm({
      title: `${t('msg.deleteMemoryPrefix')}_${name} Memory.md？`,
      content: t('msg.deleteIrreversible'),
      okText: t('common.delete'),
      okButtonProps: { danger: true },
      cancelText: t('common.cancel'),
      onOk: async () => {
        try {
          await memoryAPI.remove(name)
          message.success(t('msg.deleted'))
          if (memView?.name === name) setMemView(null)
          loadMemories()
        } catch (err) {
          handleApiError(err, t('msg.deleteFailed'))
        }
      },
    })
  }

  // --- Chat (streaming) ---
  const sendChatMessage = async (
    text: string,
    files: { name: string; size: number; mime: string; data: string }[],
    opts?: { includeUserTurn?: boolean },
  ) => {
    if (!activeModel || streaming) return
    const includeUser = opts?.includeUserTurn ?? true
    const msg = text.trim()
    if (includeUser) {
      addMessage({ role: 'user', content: msg || `（${t('label.attachmentOnly')}` })
    }
    // Placeholder assistant bubble the stream appends to.
    addMessage({ role: 'assistant', content: '' })
    setStreaming(true)

    const controller = new AbortController()
    abortRef.current = controller

    await aiAPI.chatStream(
      {
        model_id: activeModel,
        message: msg,
        session_id: sessionId || undefined,
        input_type: 'text',
        skill_protocols: selectedSkills.filter((s) => s !== BUILTIN_TESTGEN),
        attachments: files,
      },
      {
        onMeta: (sid) => setSessionId(sid),
        onDelta: (c) => appendToLast(c),
        onReasoning: (c) => appendReasoningToLast(c),
        onDone: () => { bumpSessionVersion() },
        onError: (m) => {
          message.error(m)
          appendToLast(`\n\n⚠️ ${t('msg.requestFailedColon')}${m}`)
        },
      },
      controller.signal,
    ).catch((err) => {
      if (err?.name === 'AbortError') {
        appendToLast(`\n\n${t('msg.stopped')}`)
      } else {
        const errMsg = _errorMessage(err, `AI ${t('msg.requestFailed')}`)
        message.error(errMsg)
        appendToLast(`\n\n⚠️ ${t('msg.requestFailedColon')}${errMsg}`)
      }
    }).finally(() => {
      setStreaming(false)
      abortRef.current = null
    })
  }

  const handleChat = () => {
    if ((!input.trim() && attachments.length === 0) || !activeModel) return
    if (streaming) return
    const files = attachmentPayload()
    // A `.dbc` attachment is already in the library; tell the model which file
    // the user just dropped in so the DBC skill can resolve it by name.
    const dbcHint = attachments
      .filter((a) => a.kind === 'dbc')
      .map((a) => t('ai.dbcAttachedHint', { name: a.name }))
      .join(' ')
    const text = [input.trim(), dbcHint].filter(Boolean).join(' ')
    sendChatMessage(text, files)
    setInput('')
    setAttachments([])
  }

  const handleStop = () => {
    abortRef.current?.abort()
  }

  const handleRegenerate = () => {
    if (streaming || !activeModel) return
    const msgs = useChatStore.getState().messages
    let lastUserIdx = -1
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === 'user') { lastUserIdx = i; break }
    }
    if (lastUserIdx < 0) return
    const text = msgs[lastUserIdx].content
    removeLastAssistant()
    sendChatMessage(text, [], { includeUserTurn: false })
  }

  // --- Generate test cases ---
  const handleGenerateTestCases = async (
    textArg?: string,
    dbcMessageId?: string,
    scope?: { deviceIds: string[]; skipUserEcho?: boolean },
  ) => {
    const msg = (textArg ?? input).trim()
    if (!msg || !activeModel) return

    // Narrow the device list to the ones the requirement names. When it names
    // none, the full list is sent but *unconfirmed*: the server refuses to call
    // the model and returns the candidates, so the user picks before anything
    // is generated (and a DBC refusal still wins, because it is checked first).
    let deviceIds = scope?.deviceIds
    let requestDevices = devicePayload()
    if (!deviceIds) {
      const matched = matchDevicesForText(devices, msg)
      if (matched.length > 0) {
        deviceIds = matched.map((d: any) => d.id)
        requestDevices = devicePayload().filter((d: any) => deviceIds!.includes(d.id))
      }
    } else {
      requestDevices = devicePayload().filter((d: any) => deviceIds!.includes(d.id))
    }
    const scopedDevices = requestDevices

    if (!scope?.skipUserEcho) {
      addMessage({ role: 'user', content: msg })
    }
    setGenLoading(true)
    setDbcRefusal('')
    setDbcCandidates([])
    try {
      const res = await aiAPI.generateTestCases({
        requirements: msg,
        model_id: activeModel,
        input_type: 'text',
        skill_protocols: selectedSkills.filter((s) => s !== BUILTIN_TESTGEN),
        available_devices: requestDevices,
        device_scope_confirmed: !!deviceIds,
        ...(dbcMessageId ? { dbc_message_id: dbcMessageId } : {}),
      })
      const data: any = res.data?.data || res.data

      // Device scope needs the user's decision (server did not call the model).
      if (data?.device_scope?.status === 'needs_confirmation') {
        const cands = Array.isArray(data.device_scope.candidates)
          ? data.device_scope.candidates
          : []
        setDevicePickCandidates(cands.length > 0 ? cands : devices)
        setDevicePickText(msg)
        setDevicePickDbcId(dbcMessageId)
        setDevicePickIds([])
        setDevicePickOpen(true)
        return
      }
      const dbc = data?.dbc
      const refused = dbc && dbc.status && dbc.status !== 'skipped' && dbc.status !== 'ok'
      if (refused) {
        // Never show an empty "generated" result for a refused request: the
        // backend refused before calling the model, so surface the reason and
        // (when ambiguous) let the user pick the target message.
        const text = data.raw_response || t('ai.dbcRefused')
        setDbcInfo(dbc)
        setDbcRefusal(text)
        setDbcPendingText(msg)
        const cands = Array.isArray(dbc.candidates) ? dbc.candidates : []
        setDbcCandidates(cands)
        // Only an ambiguous target needs a picker; an unknown message / illegal
        // value already explains itself in the refusal text (which lists the
        // available messages), and a modal there would just block the UI.
        setDbcPickOpen(cands.length > 0 && dbc.status === 'ambiguous')
        addMessage({ role: 'assistant', content: text })
        message.warning(text.split('\n')[0])
        return
      }
      setDbcInfo(dbc && dbc.status === 'ok' ? dbc : null)
      setScopeUsed(scopedDevices.map((d: any) => d.name))
      setTestCaseResult(data)
      setRefineLog([])
      if (data?.raw_response) {
        addMessage({ role: 'assistant', content: data.raw_response })
      }
      setActiveTab('result')
    } catch (err) {
      handleApiError(err, t('msg.generateFailed'))
      addMessage({ role: 'assistant', content: `⚠️ ${t('msg.genFailedColon')}${_errorMessage(err, t('msg.generateFailed'))}` })
    } finally {
      setGenLoading(false)
    }
  }

  // --- Conversational refinement ---
  const handleRefine = async () => {
    const instruction = refineInput.trim()
    const cases = testCaseResult?.parsed?.test_cases || []
    if (!instruction || !activeModel) return
    if (cases.length === 0) { message.warning(t('msg.nothingToRefine')); return }
    setRefining(true)
    try {
      const res = await aiAPI.refineTestCases({
        model_id: activeModel,
        test_cases: cases,
        instruction,
        available_devices: devicePayload(),
        skill_protocols: selectedSkills.filter((s) => s !== BUILTIN_TESTGEN),
        requirements: input || '',
      })
      const data: any = res.data?.data || res.data
      setTestCaseResult(data)
      setRefineLog((prev) => [...prev, instruction])
      setRefineInput('')
      addMessage({ role: 'user', content: `${t('label.refineSuffix')}${instruction}` })
      if (data?.warning) message.warning(data.warning)
      else message.success(t('msg.casesRefined'))
    } catch (err) {
      handleApiError(err, t('msg.refineFailed'))
    } finally {
      setRefining(false)
    }
  }

  const handleNaturalQuery = async (textArg?: string) => {
    const q = (textArg ?? input).trim()
    if (!q || !activeModel) return
    setQueryLoading(true)
    try {
      const res = await aiAPI.naturalLanguageQuery({ query: q, model_id: activeModel })
      const data: any = res.data?.data || res.data
      setQueryResult(data)
      setActiveTab('query')
    } catch (err) {
      handleApiError(err, t('msg.queryFailed'))
    } finally {
      setQueryLoading(false)
    }
  }

  const handleSaveOne = async (tc: any) => {
    setImportingIds((prev) => new Set(prev).add(tc.name))
    try {
      await testCaseAPI.importAiResult({
        test_cases: [tc],
        requirements: input || '',
        model_id: activeModel,
        available_devices: devicePayload(),
      })
      message.success(`「${tc.name}」${t('msg.casesImported')}`)
    } catch {
      message.error(`「${tc.name}」${t('msg.importFailed')}`)
    } finally {
      setImportingIds((prev) => {
        const next = new Set(prev)
        next.delete(tc.name)
        return next
      })
    }
  }

  const handleImportAll = async () => {
    const cases = testCaseResult?.parsed?.test_cases || []
    if (cases.length === 0) { message.warning(t('msg.nothingToImport')); return }
    setImportingAll(true)
    try {
      const res = await testCaseAPI.importAiResult({
        test_cases: cases,
        requirements: input || '',
        model_id: activeModel,
        available_devices: devicePayload(),
      })
      const data: any = res.data?.data || res.data
      const total = data.total_imported || data.saved_cases?.length || 0
      message.success(`${t('msg.imported')} ${total} ${t('unit.casesWithFlows')}`)
      if (total > 0) navigate('/testcases')
    } catch (err) {
      handleApiError(err, t('msg.bulkImportFailed'))
    } finally {
      setImportingAll(false)
    }
  }

  const handleClear = () => {
    clearStore()
    setRefineLog([])
    setPreviewCase(null)
    setAttachments([])
    setDbcInfo(null)
    setDbcRefusal('')
    setDbcCandidates([])
    setDbcPickOpen(false)
  }

  // --- Slash commands (Phase 4) ---
  // Command names come from i18n (so /用例 works in zh, /cases in en) and are
  // therefore free of hard-coded CJK, which the i18n build gate forbids.
  const slashCommands = [
    {
      key: 'cases',
      command: '/' + t('cmd.cases'),
      label: t('btn.generateCases'),
      desc: t('slash.genDesc'),
      action: (text: string) => { if (text) handleGenerateTestCases(text) },
    },
    {
      key: 'query',
      command: '/' + t('cmd.query'),
      label: t('btn.queryDb'),
      desc: t('slash.queryDesc'),
      action: (text: string) => { if (text) handleNaturalQuery(text) },
    },
    {
      key: 'memory',
      command: '/' + t('cmd.memory'),
      label: t('tab.memory'),
      desc: t('slash.memoryDesc'),
      action: () => setActiveTab('memory'),
    },
    {
      key: 'clear',
      command: '/' + t('cmd.clear'),
      label: t('btn.clearChat'),
      desc: t('slash.clearDesc'),
      action: () => handleClear(),
    },
  ]

  const slashQuery = input.trim()
  const slashOpen = slashQuery.startsWith('/') && !slashQuery.includes(' ')
  const slashMatches = slashOpen ? slashCommands.filter((c) => c.command.startsWith(slashQuery)) : []
  const activeSlash = slashMatches.length
    ? ((slashIndex % slashMatches.length) + slashMatches.length) % slashMatches.length
    : 0

  const parseSlashCommand = (text: string): { cmd: typeof slashCommands[number]; text: string } | null => {
    const m = text.trim().match(/^(\/\S+)\s*(.*)$/)
    if (!m) return null
    const cmd = slashCommands.find((c) => c.command === m[1])
    return cmd ? { cmd, text: m[2] } : null
  }

  const handleVoiceInput = () => {
    message.info(t('msg.voiceHint'))
  }

  const allSkills = [
    ...BUILTIN_SKILLS(t).map((s) => ({ name: s.name, protocol: s.protocol, builtin: true })),
    ...pluginSkills.map((s: any) => ({ name: s.name, protocol: s.protocol, builtin: false })),
  ]

  const caseCount = testCaseResult?.parsed?.test_cases?.length || 0

  return (
    <div className="page-container">
      <div style={{ display: 'flex', gap: 16, alignItems: 'flex-start' }}>
        <SessionList />
        <div style={{ flex: 1, minWidth: 0 }}>
          {/* Title + model picker: wraps instead of pushing 清空对话 off-screen
              once the window is dragged narrower (issue #36). */}
          <div
            style={{
              display: 'flex', flexWrap: 'wrap', alignItems: 'center',
              justifyContent: 'space-between', gap: '8px 12px', marginBottom: 16,
            }}
          >
            <Title level={3} style={{ margin: 0 }}>AI {t('label.assistant')}</Title>
        <Space wrap>
          <Select
            placeholder={t('ph.pickModel')}
            value={activeModel || undefined}
            onChange={setActiveModel}
            style={{ width: 280, maxWidth: '100%' }}
            options={models.map((m) => ({ label: `${m.name} (${m.provider})`, value: m.id }))}
            notFoundContent={
              <Empty description={t('msg.noModelYet')} image={Empty.PRESENTED_IMAGE_SIMPLE}>
                <Button type="primary" size="small" onClick={() => navigate('/model-config')}>{t('btn.goConfigureModel')}</Button>
              </Empty>
            }
          />
          <Button icon={<ClearOutlined />} onClick={handleClear}>{t('btn.clearChat')}</Button>
        </Space>
      </div>

          {/* ---------- output area (top): reply / result ---------- */}
      {modelsLoaded && models.length === 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={t('ai.noModelTitle')}
          description={t('ai.noModelDesc')}
          action={
            <Space>
              <Button
                type="primary"
                size="small"
                icon={<SettingOutlined />}
                onClick={() => navigate('/model-config')}
              >
                {t('btn.goConfigureModel')}
              </Button>
              <Button
                size="small"
                icon={<ReloadOutlined />}
                onClick={loadModels}
              >
                {t('btn.recheck')}
              </Button>
            </Space>
          }
        />
      )}

      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        // The DBC tab made the strip wider; a smaller gutter keeps all five
        // tabs inside a 900px window instead of pushing the last one behind
        // the tab-strip scroll arrows (issue #36).
        tabBarGutter={12}
        items={[
          {
            key: 'chat',
            label: t('tab.chat'),
            children: (
              <Card>
                <div style={OUTPUT_STYLE} role="log" aria-live="polite">
                  {messages.length === 0 ? (
                    <Empty description={t('btn.startChat')} image={Empty.PRESENTED_IMAGE_SIMPLE} />
                  ) : (
                    messages.map((msg, i) => (
                      <MessageBubble
                        key={i}
                        message={msg}
                        isLast={i === messages.length - 1}
                        isStreaming={streaming && i === messages.length - 1}
                        onRegenerate={i === messages.length - 1 ? handleRegenerate : undefined}
                      />
                    ))
                  )}
                  <div ref={messagesEndRef} />
                </div>
              </Card>
            ),
          },
          {
            key: 'result',
            label: (
              <span>
                {t('tab.generatedCases')}
                {caseCount > 0 && <Tag color="blue" style={{ marginLeft: 6 }}>{caseCount}</Tag>}
              </span>
            ),
            children: (
              <Card>
                <div style={OUTPUT_STYLE}>
                  {testCaseResult ? (
                    <div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
                        <Title level={5} style={{ margin: 0 }}>{t('card.aiResult')}</Title>
                        {caseCount > 0 && (
                          <Button
                            type="primary" icon={<ImportOutlined />}
                            onClick={handleImportAll} loading={importingAll}
                          >
                            {t('btn.addAllPrefix')}{caseCount} {t('label.itemsParen')}
                          </Button>
                        )}
                      </div>

                      {caseCount > 0 && (
                        <Card size="small" style={{ marginBottom: 12, background: 'var(--app-accent-subtle)' }}>
                          <Text strong style={{ display: 'block', marginBottom: 8 }}>
                            <EditOutlined />{t('label.keepRefining')}</Text>
                          <TextArea
                            value={refineInput}
                            onChange={(e) => setRefineInput(e.target.value)}
                            placeholder={t('ph.refineInstruction')}
                            autoSize={{ minRows: 2, maxRows: 5 }}
                          />
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', justifyContent: 'space-between', marginTop: 8 }}>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              AI {t('tip.refineResult')}
                            </Text>
                            <Button
                              icon={<CheckCircleOutlined />}
                              onClick={handleRefine} loading={refining}
                              disabled={!activeModel || !refineInput.trim()}
                            >{t('btn.applyChanges')}</Button>
                          </div>
                          {refineLog.length > 0 && (
                            <div style={{ marginTop: 8 }}>
                              <Text type="secondary" style={{ fontSize: 12 }}>{t('label.appliedChanges')}</Text>
                              {refineLog.map((r, i) => (
                                <Tag key={i} color="green" style={{ marginTop: 4 }}>{i + 1}. {r}</Tag>
                              ))}
                            </div>
                          )}
                        </Card>
                      )}

                      {testCaseResult?.raw_response && (
                        <Collapse ghost style={{ marginBottom: 12 }} items={[{
                          key: 'raw',
                          label: <Text strong style={{ color: 'var(--app-accent)' }}>{t('btn.viewRawReply')}</Text>,
                          children: (
                            <div style={{
                              maxHeight: 400, overflow: 'auto', background: 'var(--app-surface-muted)',
                              padding: 16, borderRadius: 8, whiteSpace: 'pre-wrap',
                              fontSize: 13, lineHeight: 1.7,
                            }}>
                              {testCaseResult.raw_response}
                            </div>
                          ),
                        }]} />
                      )}

                      {dbcInfo?.message && (
                        <Alert
                          type="info"
                          showIcon
                          style={{ marginBottom: 12 }}
                          message={t('ai.dbcSource')}
                          description={
                            <Space size={[4, 4]} wrap>
                              <Tag>{t('ai.dbcSourceFile')}: {dbcInfo.message.file_name}</Tag>
                              <Tag>{t('dbc.message')}: {dbcInfo.message.name}</Tag>
                              <Tag>
                                {t('dbc.canId')}: 0x
                                {Number(dbcInfo.message.can_id ?? 0).toString(16).toUpperCase()}
                              </Tag>
                              <Tag>{t('dbc.dlc')}: {dbcInfo.message.dlc}</Tag>
                            </Space>
                          }
                        />
                      )}

                      {scopeUsed.length > 0 && (
                        <Text
                          type="secondary"
                          style={{ display: 'block', marginBottom: 12, fontSize: 12 }}
                        >
                          {t('ai.scopeUsed')}: {scopeUsed.join('、')}
                        </Text>
                      )}

                      {caseCount > 0 ? (
                        <List
                          dataSource={testCaseResult.parsed.test_cases}
                          renderItem={(tc: any) => (
                            <List.Item
                              actions={[
                                <Tag color="default" key="steps">{tc.steps?.length || 0} {t('col.steps')}</Tag>,
                                ...(tc.dbc_warnings?.length
                                  ? [
                                    <Tooltip title={tc.dbc_warnings.join('; ')} key="dbcwarn">
                                      <Tag color="warning">
                                        {t('ai.dbcWarnings')} ({tc.dbc_warnings.length})
                                      </Tag>
                                    </Tooltip>,
                                  ]
                                  : []),
                                <Tooltip title={t('btn.previewCase')} key="preview">
                                  <Button type="link" size="small" icon={<EyeOutlined />}
                                    onClick={() => setPreviewCase(tc)}>{t('btn.preview')}</Button>
                                </Tooltip>,
                                <Tooltip title={t('btn.importToList')} key="import">
                                  <Button type="link" size="small" icon={<ImportOutlined />}
                                    loading={importingIds.has(tc.name)}
                                    onClick={() => handleSaveOne(tc)}>{t('common.add')}</Button>
                                </Tooltip>,
                              ]}
                            >
                              <List.Item.Meta
                                title={tc.name}
                                description={
                                  <Text type="secondary" ellipsis style={{ maxWidth: 400 }}>
                                    {tc.description || `（${t('label.noDesc')}`}
                                  </Text>
                                }
                              />
                            </List.Item>
                          )}
                        />
                      ) : (
                        <Empty description={t('msg.parseCasesFailed')} />
                      )}
                    </div>
                  ) : (
                    <Empty description={t('msg.noCasesGenerated')} />
                  )}
                </div>
              </Card>
            ),
          },
          {
            key: 'memory',
            label: t('tab.memory'),
            children: (
              <Card>
                <div style={OUTPUT_STYLE}>
                  <Alert
                    type="info" showIcon style={{ marginBottom: 12 }}
                    message={t('memory.purposeFull')}
                    description={t('memory.howto')}
                  />
                  <Space direction="vertical" size={12} style={{ width: '100%' }}>
                    <Space wrap>
                      <Text strong>{t('label.projectNameColon')}</Text>
                      <Input
                        value={memoryProject}
                        onChange={(e) => setMemoryProject(e.target.value)}
                        style={{ width: 240 }} placeholder={t('ph.projectExample')}
                      />
                      <Button icon={<BulbOutlined />} onClick={handleExtractMemory}
                        loading={extracting} disabled={!activeModel || messages.length === 0}>{t('btn.extractMemory')}</Button>
                      <Button type="primary" icon={<SaveOutlined />} onClick={handleWriteMemory}
                        loading={memSaving} disabled={!memDraft.trim()}>{t('btn.writeMemory')}</Button>
                    </Space>

                    <TextArea
                      value={memDraft}
                      onChange={(e) => setMemDraft(e.target.value)}
                      placeholder={t('ph.memoryDraft')}
                      autoSize={{ minRows: 6, maxRows: 16 }}
                    />

                    <Divider orientation="left" style={{ margin: '8px 0' }}>{t('card.existingMemory')}</Divider>
                    {memories.length === 0 ? (
                      <Empty description={t('msg.noMemoryFiles')} image={Empty.PRESENTED_IMAGE_SIMPLE} />
                    ) : (
                      <List size="small" dataSource={memories} renderItem={(m: any) => (
                        <List.Item actions={[
                          <Button key="view" type="link" size="small" icon={<FileMarkdownOutlined />}
                            onClick={() => handleReadMemory(m.name)}>{t('btn.view')}</Button>,
                          <Button key="del" type="link" size="small" danger icon={<DeleteOutlined />}
                            onClick={() => handleDeleteMemory(m.name)}>{t('common.delete')}</Button>,
                        ]}>
                          <List.Item.Meta
                            title={<Space><Text strong>{m.name}</Text>
                              <Text type="secondary" style={{ fontSize: 12 }}>{m.file_name}</Text></Space>}
                            description={<Text type="secondary" style={{ fontSize: 12 }}>
                              {m.section_count} {t('unit.recordsDot')} {m.preview || `（${t('label.noSummary')}`}</Text>}
                          />
                        </List.Item>
                      )} />
                    )}

                    {memView && (
                      <>
                        <Divider orientation="left" style={{ margin: '8px 0' }}>{memView.name} {t('label.contentSuffix')}</Divider>
                        <pre style={{
                          background: 'var(--app-surface-muted)', padding: 16, borderRadius: 8,
                          maxHeight: 360, overflow: 'auto', fontSize: 12,
                        }}>
                          {memView.content}
                        </pre>
                      </>
                    )}
                  </Space>
                </div>
              </Card>
            ),
          },
          {
            key: 'query',
            label: t('card.queryResult'),
            children: (
              <Card>
                <div style={OUTPUT_STYLE}>
                  {queryResult ? (
                    <div>
                      <Title level={5}>{t('card.queryResult')}</Title>
                      <Text type="secondary">SQL: {queryResult.sql_generated}</Text>
                      <p>{t('label.foundTotal')} {queryResult.result_count} {t('unit.records')}</p>
                      {queryResult.results?.length > 0 && (
                        <pre style={{ background: 'var(--app-surface-sunken)', padding: 16, borderRadius: 8, overflow: 'auto' }}>
                          {JSON.stringify(queryResult.results, null, 2)}
                        </pre>
                      )}
                    </div>
                  ) : (
                    <Empty description={t('msg.notQueried')} />
                  )}
                </div>
              </Card>
            ),
          },
          {
            // CAN DBC browser inside the assistant (issue #35, FR2).
            key: 'dbc',
            label: (
              <span>
                <DatabaseOutlined /> {t('tab.dbc')}
              </span>
            ),
            children: (
              <Card>
                <div style={OUTPUT_STYLE}>
                  {dbcCount > 0 && (
                    <Text type="secondary" style={{ display: 'block', marginBottom: 8 }}>
                      {t('ai.dbcImportedCount', { count: dbcCount })}
                    </Text>
                  )}
                  <DbcViewer compact />
                </div>
              </Card>
            ),
          },
        ]}
      />

        {/* ---------- input area (bottom) ---------- */}
      <Card
        style={{ marginTop: 16, borderColor: dragging ? 'var(--app-accent)' : undefined }}
        onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragging(false)
          if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files)
        }}
      >
        {dbcRefusal && (
          <Alert
            type="warning"
            showIcon
            closable
            onClose={() => setDbcRefusal('')}
            style={{ marginBottom: 10 }}
            message={t('ai.dbcRefused')}
            description={(
              <pre style={{ whiteSpace: 'pre-wrap', margin: 0, fontSize: 12, fontFamily: 'inherit' }}>
                {dbcRefusal}
              </pre>
            )}
            action={dbcCandidates.length > 0 ? (
              <Button size="small" onClick={() => setDbcPickOpen(true)}>
                {t('ai.dbcPickCandidate')}
              </Button>
            ) : undefined}
          />
        )}

        {attachments.length > 0 && (
          <div style={{ marginBottom: 10 }}>
            <Space size={[8, 8]} wrap>
              {attachments.map((a) => (
                <span
                  key={a.uid}
                  style={{
                    display: 'inline-flex', alignItems: 'center', gap: 6,
                    padding: '4px 8px', border: '1px solid var(--app-border)',
                    borderRadius: 6, background: 'var(--app-surface-muted)', fontSize: 12,
                  }}
                >
                  {a.kind === 'image' ? (
                    <Image
                      src={`data:${a.mime};base64,${a.data}`}
                      alt={a.name}
                      width={28} height={28}
                      style={{ objectFit: 'cover', borderRadius: 4 }}
                    />
                  ) : a.kind === 'dbc' ? (
                    <DatabaseOutlined style={{ color: 'var(--app-accent)' }} />
                  ) : (
                    <FileOutlined style={{ color: 'var(--app-fg-subtle)' }} />
                  )}
                  <span style={{ maxWidth: 160, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {a.name}
                  </span>
                  {a.kind === 'dbc' && (
                    <Tag color="blue" style={{ marginInlineEnd: 0 }}>{t('ai.dbcAttached')}</Tag>
                  )}
                  <Text type="secondary" style={{ fontSize: 11 }}>
                    {(a.size / 1024).toFixed(0)}KB
                  </Text>
                  <Button
                    type="text" size="small" icon={<DeleteOutlined />}
                    onClick={() => removeAttachment(a.uid)}
                  />
                </span>
              ))}
            </Space>
          </div>
        )}

        <div style={{ position: 'relative' }}>
          <TextArea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={t('ph.chatInput')}
            autoSize={{ minRows: 3, maxRows: 6 }}
            aria-label={t('ph.chatInput')}
            onKeyDown={(e) => {
              if (slashOpen && slashMatches.length > 0) {
                if (e.key === 'ArrowDown') { e.preventDefault(); setSlashIndex((i) => i + 1) }
                else if (e.key === 'ArrowUp') { e.preventDefault(); setSlashIndex((i) => i - 1) }
                else if (e.key === 'Escape') { e.preventDefault(); setInput('') }
              }
            }}
            onPressEnter={(e) => {
              if (e.shiftKey) return
              e.preventDefault()
              const parsed = parseSlashCommand(input)
              if (parsed) {
                parsed.cmd.action(parsed.text)
                setInput('')
              } else {
                handleChat()
              }
            }}
            disabled={!activeModel}
          />
          {slashOpen && slashMatches.length > 0 && (
            <div
              data-testid="slash-menu"
              style={{
                position: 'absolute', bottom: '100%', left: 0, right: 0,
                marginBottom: 4, background: 'var(--app-surface-muted)',
                border: '1px solid var(--app-border)', borderRadius: 8,
                boxShadow: '0 4px 16px rgba(0, 0, 0, 0.12)', zIndex: 10,
                // Never grow past the viewport on a short / resized window
                // (issue #36): scroll inside the menu instead of overflowing.
                maxHeight: 'min(240px, 50vh)', overflowY: 'auto', overflowX: 'hidden',
              }}
            >
              {slashMatches.map((c, i) => (
                <div
                  key={c.command}
                  onMouseDown={(e) => { e.preventDefault(); c.action(''); setInput('') }}
                  style={{
                    display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center',
                    padding: '8px 12px', cursor: 'pointer', wordBreak: 'break-word',
                    background: i === activeSlash ? 'var(--app-accent-subtle)' : undefined,
                  }}
                >
                  <Text strong>{c.command}</Text>
                  <Text>{c.label}</Text>
                  <Text type="secondary" style={{ fontSize: 12 }}>{c.desc}</Text>
                </div>
              ))}
            </div>
          )}
        </div>
        {/* Toolbar. It used to be one non-wrapping row of two antd <Space>
            groups, so dragging the window narrower pushed 查询数据库 / 生成测试用例 /
            发送 past the right edge and the only way back was a horizontal
            scroll nobody could see (issue #36). Plain flex groups that wrap
            keep every action inside the visible area at any width. */}
        <div
          data-testid="chat-toolbar"
          style={{
            display: 'flex', flexWrap: 'wrap', alignItems: 'center',
            justifyContent: 'space-between', gap: '8px 12px', marginTop: 12, minWidth: 0,
          }}
        >
          <div
            style={{
              display: 'flex', flexWrap: 'wrap', alignItems: 'center',
              gap: 8, minWidth: 0, flex: '1 1 auto',
            }}
          >
            <Upload
              beforeUpload={(file) => { addFiles([file as any]); return false }}
              showUploadList={false}
              multiple
              accept="image/*,.txt,.md,.csv,.log,.json,.py,.yaml,.yml,.xml,.dbc,.DBC"
            >
              <Tooltip title={t('btn.attachFull')}>
                <Button icon={<PaperClipOutlined />} disabled={!activeModel}>
                  {t('label.attachment')}{attachments.length > 0 ? ` (${attachments.length})` : ''}
                </Button>
              </Tooltip>
            </Upload>
            <Button icon={<AudioOutlined />} onClick={handleVoiceInput} disabled={!activeModel}>{t('btn.voiceInput')}</Button>
            <Select
              mode="multiple" allowClear
              value={selectedSkills} onChange={setSelectedSkills}
              style={{ flex: '1 1 200px', minWidth: 0, maxWidth: 320 }}
              maxTagCount="responsive"
              placeholder={<span><ApiOutlined />{t('btn.importSkillKb')}</span>}
              options={allSkills.map((s) => ({
                label: s.builtin ? `⚡ ${s.name}（${t('label.builtin')}` : `${s.name} (${s.protocol})`,
                value: s.protocol,
              }))}
            />
            {selectedSkills.length > 0 && (
              <Tag color="blue">{t('status.enabled')} {selectedSkills.length} {t('unit.skills')}</Tag>
            )}
          </div>
          <div
            style={{
              display: 'flex', flexWrap: 'wrap', alignItems: 'center',
              gap: 8, minWidth: 0, flex: '0 1 auto', marginLeft: 'auto',
            }}
          >
            <Button icon={<SearchOutlined />} onClick={() => handleNaturalQuery()}
              disabled={!activeModel || !input.trim()} loading={queryLoading}>{t('btn.queryDb')}</Button>
            <Button icon={<DiffOutlined />} onClick={() => handleGenerateTestCases()}
              disabled={!activeModel || !input.trim()} loading={genLoading}>{t('btn.generateCases')}</Button>
            {streaming ? (
              <Button danger icon={<StopOutlined />} onClick={handleStop}>{t('btn.stopGenerating')}</Button>
            ) : (
              <Button type="primary" icon={<SendOutlined />} onClick={handleChat}
                disabled={!activeModel || (!input.trim() && attachments.length === 0)}>{t('btn.send')}</Button>
            )}
          </div>
        </div>
        {attachments.some((a) => a.kind === 'image') && (
          <Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 6 }}>{t('tip.imageUnsupported')}</Text>
        )}
      </Card>
        </div>
      </div>

      <TestCasePreviewModal
        open={!!previewCase}
        testCase={previewCase}
        onClose={() => setPreviewCase(null)}
        onImport={handleSaveOne}
        importing={!!previewCase && importingIds.has(previewCase.name)}
      />

      {/* Ambiguous DBC target: let the user pick, then regenerate (issue #35). */}
      <Modal
        open={dbcPickOpen}
        title={t('ai.dbcPickCandidate')}
        onCancel={() => setDbcPickOpen(false)}
        footer={null}
        destroyOnClose
      >
        <Alert type="warning" showIcon style={{ marginBottom: 12 }} message={t('ai.dbcAmbiguousHint')} />
        <List
          size="small"
          dataSource={dbcCandidates}
          renderItem={(c: any) => (
            <List.Item
              actions={[
                <Button
                  key="pick"
                  type="link"
                  size="small"
                  onClick={() => {
                    setDbcPickOpen(false)
                    void handleGenerateTestCases(dbcPendingText, c.message_id)
                  }}
                >
                  {t('ai.dbcRerun')}
                </Button>,
              ]}
            >
              <List.Item.Meta
                title={
                  <Space size={4} wrap>
                    <Text strong>{c.name}</Text>
                    <Text code>0x{Number(c.can_id ?? 0).toString(16).toUpperCase()}</Text>
                    <Tag color={c.is_extended ? 'purple' : 'default'}>
                      {c.is_extended ? t('dbc.frameExt') : t('dbc.frameStd')}
                    </Tag>
                  </Space>
                }
                description={
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {t('dbc.dlc')}: {c.dlc} · {t('dbc.signalCount')}: {c.signal_count} ·{' '}
                    {t('ai.dbcSourceFile')}: {c.file_name}
                  </Text>
                }
              />
            </List.Item>
          )}
        />
      </Modal>

      <Modal
        open={devicePickOpen}
        title={t('ai.deviceScopeTitle')}
        onCancel={() => setDevicePickOpen(false)}
        destroyOnClose
        okText={t('btn.generateCases')}
        okButtonProps={{ disabled: devicePickIds.length === 0 }}
        onOk={() => {
          setDevicePickOpen(false)
          void handleGenerateTestCases(devicePickText, devicePickDbcId, {
            deviceIds: devicePickIds,
            skipUserEcho: true,
          })
        }}
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message={t('ai.deviceScopeHint')}
        />
        <div style={{ marginBottom: 8 }}>
          <Button
            size="small"
            type="link"
            onClick={() => setDevicePickIds(devicePickCandidates.map((d: any) => d.id))}
          >
            {t('ai.deviceScopeAll')}
          </Button>
        </div>
        <Checkbox.Group
          value={devicePickIds}
          onChange={(vals) => setDevicePickIds(vals as string[])}
          style={{ display: 'block' }}
        >
          <Space direction="vertical" size={6} style={{ width: '100%' }}>
            {devicePickCandidates.map((d: any) => (
              <Checkbox key={d.id} value={d.id}>
                <Space size={6} wrap>
                  <Text strong>{d.name}</Text>
                  {d.protocol && <Tag>{d.protocol}</Tag>}
                  {d.status && <Text type="secondary" style={{ fontSize: 12 }}>{d.status}</Text>}
                </Space>
              </Checkbox>
            ))}
          </Space>
        </Checkbox.Group>
      </Modal>
    </div>
  )
}
