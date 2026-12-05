import { useEffect, useState } from 'react'
import { Button, Empty, List, Popconfirm, Space, Tooltip, Typography } from 'antd'
import { PlusOutlined, DeleteOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { aiAPI } from '../../services/api'
import { extractData } from '../../services/apiHelper'
import { useChatStore } from '../../stores/chatStore'
import type { AIChatMessage, AIChatSession } from '../../types'
import { useI18n } from '../../i18n'

const { Text } = Typography

/**
 * Conversation sidebar (Phase 3) — lists past chat sessions, lets the user
 * switch, start a fresh one, or delete. The list reloads whenever
 * ``sessionVersion`` is bumped (i.e. after a reply finishes).
 */
export default function SessionList() {
  const { t } = useI18n()
  const sessionId = useChatStore((s) => s.sessionId)
  const sessions = useChatStore((s) => s.sessions)
  const sessionVersion = useChatStore((s) => s.sessionVersion)
  const setSessions = useChatStore((s) => s.setSessions)
  const switchSession = useChatStore((s) => s.switchSession)
  const clear = useChatStore((s) => s.clear)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      setLoading(true)
      try {
        const res = await aiAPI.listSessions()
        if (!cancelled) setSessions(extractData(res, []) as AIChatSession[])
      } catch {
        // sessions are optional; a failure must not block the chat page
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    load()
    return () => { cancelled = true }
  }, [sessionVersion])

  const handleSelect = async (sid: string) => {
    if (sid === sessionId) return
    try {
      const res = await aiAPI.getSessionMessages(sid)
      const data: any = extractData(res, [])
      const msgs: AIChatMessage[] = (Array.isArray(data) ? data : []).map((m: any) => ({
        role: m.role,
        content: m.content,
      }))
      switchSession(sid, msgs)
    } catch {
      // ignore — the current conversation stays untouched
    }
  }

  const handleNew = () => clear()

  const handleDelete = async (sid: string) => {
    try {
      await aiAPI.deleteSession(sid)
      if (sid === sessionId) clear()
      setSessions((sessions || []).filter((s) => s.session_id !== sid))
    } catch {
      // ignore
    }
  }

  const fmtTime = (iso?: string | null) => {
    if (!iso) return ''
    return dayjs(iso).format('MM-DD HH:mm')
  }

  return (
    // Shrinks (down to 180px) instead of pinning 240px, so a narrow window
    // still leaves the chat column usable; the media query in index.css hides
    // it entirely on phones (issue #36).
    <div className="chat-session-list" style={{ flex: '0 1 240px', minWidth: 180 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 8 }}>
        <Text strong>{t('label.sessions')}</Text>
        <Tooltip title={t('btn.newSession')}>
          <Button size="small" type="text" icon={<PlusOutlined />} onClick={handleNew} />
        </Tooltip>
      </div>
      <List
        size="small"
        loading={loading}
        dataSource={sessions || []}
        style={{ maxHeight: 'calc(100vh - 300px)', overflow: 'auto' }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('msg.noSessions')} /> }}
        renderItem={(s) => (
          <div
            onClick={() => handleSelect(s.session_id)}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              padding: '6px 8px',
              borderRadius: 6,
              cursor: 'pointer',
              background: s.session_id === sessionId ? 'var(--app-accent-subtle)' : undefined,
            }}
          >
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {s.preview || '—'}
              </div>
              <Space size={8} style={{ fontSize: 11, color: 'var(--app-fg-subtle)' }}>
                <span>{s.message_count}</span>
                <span>{fmtTime(s.updated_at)}</span>
              </Space>
            </div>
            <Popconfirm
              title={t('msg.deleteSessionConfirm')}
              okText={t('common.delete')}
              cancelText={t('common.cancel')}
              onConfirm={() => handleDelete(s.session_id)}
            >
              <Button
                type="text"
                size="small"
                danger
                icon={<DeleteOutlined />}
                onClick={(e) => e.stopPropagation()}
              />
            </Popconfirm>
          </div>
        )}
      />
    </div>
  )
}
