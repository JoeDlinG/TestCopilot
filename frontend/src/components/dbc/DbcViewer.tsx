import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Alert, Button, Collapse, Empty, Input, Popconfirm, Space, Tag, Tooltip,
  Typography, message,
} from 'antd'
import {
  ArrowLeftOutlined, CopyOutlined, DeleteOutlined, FileTextOutlined,
  ReloadOutlined, SearchOutlined, UploadOutlined,
} from '@ant-design/icons'
import { dbcAPI } from '../../services/api'
import { extractItemsCompat, handleApiError, unwrapPayload } from '../../services/apiHelper'
import { useI18n } from '../../i18n'
import { DataTable } from '../ui'
import type { DbcFile, DbcMessage, DbcSignal } from '../../types'

const { Text } = Typography

/** Fired after an import / delete so every mounted DBC view refreshes. */
export const DBC_CHANGED_EVENT = 'aitestlab:dbc-changed'

function fmtDate(v?: string | null): string {
  if (!v) return '-'
  const d = new Date(v)
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString()
}

function fmtSize(bytes?: number | null): string {
  const n = Number(bytes || 0)
  if (!n) return '-'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}

function byteOrderLabel(bo?: string): string {
  return bo === 'big_endian' ? 'Motorola' : 'Intel'
}

function canIdText(m: DbcMessage): string {
  const raw = m.can_id ?? m.message_id ?? 0
  return `0x${Number(raw).toString(16).toUpperCase()}`
}

interface Props {
  /** Embedded inside another page (AI assistant tab): no page chrome. */
  compact?: boolean
}

/**
 * DBC browser shared by the DBC page and the AI assistant tab (issue #35).
 *
 * One implementation for both entry points keeps the two views from drifting:
 * file list (size / time / counts / delete), message list (CAN id + frame type,
 * DLC, sender, signal count) and the full signal detail (bit layout, byte
 * order, signedness, factor / offset, range, unit, comment and the enum table).
 */
export default function DbcViewer({ compact = false }: Props) {
  const { t } = useI18n()
  const [files, setFiles] = useState<DbcFile[]>([])
  const [loading, setLoading] = useState(false)
  const [importing, setImporting] = useState(false)
  const [detail, setDetail] = useState<DbcFile | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [query, setQuery] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)

  const loadFiles = useCallback(async (): Promise<DbcFile[]> => {
    setLoading(true)
    try {
      const res = await dbcAPI.listFiles()
      const items = extractItemsCompat<DbcFile>(res)
      setFiles(items)
      return items
    } catch (err) {
      setFiles([])
      handleApiError(err, t('dbc.loadFailed'))
      return []
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => { void loadFiles() }, [loadFiles])

  // Another view (e.g. the AI assistant attachment import) changed the library.
  useEffect(() => {
    const onChanged = () => {
      void loadFiles().then((items) => {
        setDetail((cur) => {
          if (!cur) return cur
          return items.some((f) => f.id === cur.id) ? cur : null
        })
      })
    }
    window.addEventListener(DBC_CHANGED_EVENT, onChanged)
    return () => window.removeEventListener(DBC_CHANGED_EVENT, onChanged)
  }, [loadFiles])

  const openDetail = async (file: DbcFile) => {
    setDetailLoading(true)
    setDetailError('')
    try {
      const res = await dbcAPI.getFile(file.id)
      const data = unwrapPayload<DbcFile>(res)
      if (!data || !Array.isArray(data.messages)) {
        throw new Error(t('dbc.detailFailed'))
      }
      setDetail(data)
      setQuery('')
    } catch (err) {
      setDetail(null)
      setDetailError(t('dbc.detailFailed'))
      handleApiError(err, t('dbc.detailFailed'))
    } finally {
      setDetailLoading(false)
    }
  }

  const doImport = async (file: File) => {
    setImporting(true)
    try {
      const res = await dbcAPI.upload(file)
      const payload = unwrapPayload<{
        id?: string; name?: string; duplicate?: boolean; warning?: string
      }>(res)
      // HTTP 200 alone is not proof of an import: reject an empty/unexpected
      // payload so the UI never reports success for a no-op.
      if (!payload || !payload.id) {
        throw new Error(t('dbc.importEmptyResult'))
      }
      if (payload.warning) message.warning(payload.warning)
      message.success(payload.duplicate ? t('dbc.importDuplicate') : t('dbc.importSuccess'))
      const fresh = await loadFiles()
      if (!fresh.some((f) => f.id === payload.id)) {
        message.warning(t('dbc.importNotListed'))
      }
      window.dispatchEvent(new CustomEvent(DBC_CHANGED_EVENT, { detail: payload }))
    } catch (err) {
      handleApiError(err, t('dbc.importFailed'))
    } finally {
      setImporting(false)
    }
  }

  const doDelete = async (file: DbcFile) => {
    try {
      await dbcAPI.deleteFile(file.id)
      message.success(t('dbc.deleted'))
      if (detail?.id === file.id) setDetail(null)
      await loadFiles()
      window.dispatchEvent(new CustomEvent(DBC_CHANGED_EVENT, { detail: { id: file.id, deleted: true } }))
    } catch (err) {
      handleApiError(err, t('dbc.deleteFailed'))
    }
  }

  const copySpec = async (signal: DbcSignal) => {
    try {
      const res = await dbcAPI.signalParserSpec(signal.id)
      const spec = unwrapPayload<Record<string, any>>(res)
      if (!spec || !spec.name) throw new Error(t('dbc.importFailed'))
      await navigator.clipboard.writeText(JSON.stringify(spec, null, 2))
      message.success(t('dbc.copySpecDone'))
    } catch (err) {
      handleApiError(err, t('dbc.importFailed'))
    }
  }

  const importButton = (
    <Button
      type="primary"
      icon={<UploadOutlined />}
      loading={importing}
      onClick={() => fileInput.current?.click()}
    >
      {t('dbc.import')}
    </Button>
  )

  const hiddenInput = (
    <input
      ref={fileInput}
      type="file"
      accept=".dbc,.DBC,text/plain"
      style={{ display: 'none' }}
      onChange={(e) => {
        const f = e.target.files?.[0]
        if (f) void doImport(f)
        e.target.value = ''
      }}
    />
  )

  // ---- list view ----
  if (!detail) {
    return (
      <div>
        {hiddenInput}
        <div
          style={{
            display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center',
            justifyContent: 'space-between', marginBottom: 12,
          }}
        >
          <Text type="secondary">{t('dbc.subtitle')}</Text>
          <Space wrap>
            <Button icon={<ReloadOutlined />} onClick={() => void loadFiles()} loading={loading}>
              {t('dbc.refresh')}
            </Button>
            {importButton}
          </Space>
        </div>

        {detailError && (
          <Alert
            type="error" showIcon style={{ marginBottom: 12 }}
            message={detailError}
            action={<Button size="small" onClick={() => setDetailError('')}>{t('common.close')}</Button>}
          />
        )}

        {files.length === 0 && !loading ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={t('dbc.importGuide')}
            style={{ padding: compact ? 24 : 48 }}
          >
            {importButton}
          </Empty>
        ) : (
          <DataTable<DbcFile>
            rowKey="id"
            loading={loading}
            dataSource={files}
            pagination={false}
            scrollX={980}
            columns={[
              {
                title: t('dbc.fileName'), dataIndex: 'name', width: 240,
                render: (v: string, r: DbcFile) => (
                  <Space size={4} wrap>
                    <FileTextOutlined style={{ color: 'var(--app-text-secondary)' }} />
                    <Text>{v}</Text>
                    {r.filename && (
                      <Text type="secondary" style={{ fontSize: 12 }}>({r.filename})</Text>
                    )}
                  </Space>
                ),
              },
              {
                title: t('dbc.size'), dataIndex: 'size', width: 110,
                render: (v: number) => fmtSize(v),
              },
              { title: t('dbc.messageCount'), dataIndex: 'message_count', width: 100 },
              { title: t('dbc.signalCount'), dataIndex: 'signal_count', width: 100 },
              { title: t('dbc.createdAt'), dataIndex: 'created_at', width: 190, render: fmtDate },
              {
                title: t('dbc.actions'), key: 'actions', width: 190, fixed: 'right',
                render: (_: any, r: DbcFile) => (
                  <Space size={4} wrap>
                    <Button size="small" type="link" onClick={() => void openDetail(r)}>
                      {t('dbc.view')}
                    </Button>
                    <Popconfirm
                      title={t('dbc.delete')}
                      description={t('dbc.deleteConfirm')}
                      okText={t('common.delete')}
                      cancelText={t('common.cancel')}
                      okButtonProps={{ danger: true }}
                      onConfirm={() => void doDelete(r)}
                    >
                      <Button size="small" type="link" danger icon={<DeleteOutlined />}>
                        {t('common.delete')}
                      </Button>
                    </Popconfirm>
                  </Space>
                ),
              },
            ]}
          />
        )}
      </div>
    )
  }

  // ---- detail view ----
  const allMessages = detail.messages || []
  const q = query.trim().toLowerCase()
  const filtered = allMessages.filter((m) => {
    if (!q) return true
    const idText = canIdText(m).toLowerCase()
    const hitMsg = (m.name || '').toLowerCase().includes(q)
      || String(m.message_id ?? '').includes(q)
      || idText.includes(q)
    const hitSig = (m.signals || []).some((s) => (s.name || '').toLowerCase().includes(q))
    return hitMsg || hitSig
  })

  // Signal detail as wrapping cards instead of a wide table: inside the AI
  // assistant tab the content column can be ~600px wide, and a table would
  // push the range / enum columns behind a horizontal scroll (issue #36 rule:
  // nothing the user needs may be clipped).
  const rangeText = (s: DbcSignal): string => {
    const lo = s.min ?? null
    const hi = s.max ?? null
    if (lo === null && hi === null) return t('dbc.unspecified')
    const unit = s.physical_unit ? ` ${s.physical_unit}` : ''
    return `[${lo ?? '-'}, ${hi ?? '-'}]${unit}`
  }

  const signalCard = (s: DbcSignal) => (
    <div
      key={s.id}
      style={{
        border: '1px solid var(--app-border)', borderRadius: 6,
        padding: '8px 10px', marginBottom: 8, background: 'var(--app-surface)',
      }}
    >
      <div
        style={{
          display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center',
          justifyContent: 'space-between',
        }}
      >
        <Space size={6} wrap>
          <Text strong>{s.name}</Text>
          <Tag>{byteOrderLabel(s.byte_order)}</Tag>
          <Tag color={s.is_signed ? 'orange' : 'default'}>{s.is_signed ? '±' : '+'}</Tag>
          {s.multiplexer && <Tag color="purple">{s.multiplexer}</Tag>}
        </Space>
        <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => void copySpec(s)}>
          {t('dbc.copySpec')}
        </Button>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 16px', marginTop: 6, fontSize: 12 }}>
        <span>{t('dbc.start')}: {s.start}</span>
        <span>{t('dbc.length')}: {s.length}</span>
        <span>{t('dbc.factor')}: {s.factor}</span>
        <span>{t('dbc.offset')}: {s.offset}</span>
        <span>
          {t('dbc.range')}: <Text code style={{ fontSize: 11 }}>{rangeText(s)}</Text>
        </span>
      </div>

      {(s.choices || []).length > 0 && (
        <div style={{ marginTop: 6 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('dbc.choices')}: </Text>
          <Space size={[4, 4]} wrap>
            {(s.choices || []).map((c, i) => (
              <Tag key={`${c.value}-${i}`} style={{ marginInlineEnd: 0 }}>
                <Text code style={{ fontSize: 11 }}>{String(c.value)}</Text>
                <Text style={{ fontSize: 11 }}> = {c.text}</Text>
              </Tag>
            ))}
          </Space>
        </div>
      )}

      {s.comment && (
        <div style={{ marginTop: 4 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {t('dbc.comment')}: {s.comment}
          </Text>
        </div>
      )}
    </div>
  )

  return (
    <div>
      {hiddenInput}
      <div
        style={{
          display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center',
          justifyContent: 'space-between', marginBottom: 12,
        }}
      >
        <Text strong>
          {detail.name} · {detail.message_count} {t('dbc.messageCount')} / {detail.signal_count} {t('dbc.signalCount')}
        </Text>
        <Space wrap>
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder={t('dbc.searchPlaceholder')}
            style={{ width: 240, maxWidth: '100%' }}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <Button icon={<ArrowLeftOutlined />} onClick={() => setDetail(null)}>
            {t('dbc.back')}
          </Button>
        </Space>
      </div>

      <Alert
        type="info" showIcon style={{ marginBottom: 12 }}
        message={t('dbc.formula')}
        description={t('dbc.formulaHint')}
      />

      <Collapse
        // Re-mount on file / query change so every visible frame is expanded —
        // a search hit on a signal name must be readable without extra clicks.
        key={`${detail.id}:${query}`}
        defaultActiveKey={filtered.map((m) => m.id)}
        items={filtered.map((m) => ({
          key: m.id,
          label: (
            <Space size={[6, 6]} wrap>
              <Text strong>{m.name}</Text>
              <Text code>{canIdText(m)}</Text>
              <Tag color={m.is_extended ? 'purple' : 'default'}>
                {m.is_extended ? t('dbc.frameExt') : t('dbc.frameStd')}
              </Tag>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {t('dbc.dlc')}: {m.dlc}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {t('dbc.sender')}: {m.sender || t('dbc.unspecified')}
              </Text>
              <Tag>{(m.signals || []).length} {t('dbc.signalCount')}</Tag>
            </Space>
          ),
          children: (
            <div>
              {m.comment && (
                <Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>
                  {t('dbc.comment')}: {m.comment}
                </Text>
              )}
              {(m.signals || []).length === 0 ? (
                <Text type="secondary">{t('dbc.noSignals')}</Text>
              ) : (
                (m.signals || []).map(signalCard)
              )}
            </div>
          ),
        }))}
      />

      {filtered.length === 0 && (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description={t('dbc.noMatch')}
          style={{ padding: 32 }}
        >
          <Button onClick={() => setQuery('')}>{t('dbc.clearSearch')}</Button>
        </Empty>
      )}
    </div>
  )
}
