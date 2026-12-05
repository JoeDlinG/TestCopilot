import { useState } from 'react'
import { Button, Collapse, Space, Tooltip, Typography, message as antdMessage } from 'antd'
import {
  RobotOutlined, UserOutlined, CopyOutlined, ReloadOutlined, CheckOutlined,
} from '@ant-design/icons'
import ReactMarkdown from 'react-markdown'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { oneDark, oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism'
import dayjs from 'dayjs'
import { useTheme } from '../../theme'
import { useI18n } from '../../i18n'
import type { AIChatMessage } from '../../types'

const { Text } = Typography

/** Copy to the clipboard, falling back to a hidden textarea on non-secure
 *  contexts (file:// / plain http) where ``navigator.clipboard`` is absent. */
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      document.body.removeChild(ta)
      return ok
    } catch {
      return false
    }
  }
}

interface MessageBubbleProps {
  message: AIChatMessage
  /** Whether this is the message currently being streamed. */
  isStreaming: boolean
  /** Whether this is the last message (controls the regenerate affordance). */
  isLast: boolean
  onRegenerate?: () => void
}

export default function MessageBubble({ message, isStreaming, isLast, onRegenerate }: MessageBubbleProps) {
  const { t } = useI18n()
  const { mode } = useTheme()
  const [copied, setCopied] = useState(false)
  const isAssistant = message.role === 'assistant'
  const codeStyle = mode === 'dark' ? oneDark : oneLight

  const handleCopy = async () => {
    const ok = await copyText(message.content)
    if (ok) {
      setCopied(true)
      antdMessage.success(t('msg.copied'))
      setTimeout(() => setCopied(false), 1500)
    } else {
      antdMessage.error(t('msg.copyFailed'))
    }
  }

  return (
    <div style={{ display: 'flex', gap: 12, padding: '12px 0', borderBottom: '1px solid var(--app-border)' }}>
      <div>
        {isAssistant
          ? <RobotOutlined style={{ color: 'var(--app-accent)', fontSize: 20 }} />
          : <UserOutlined style={{ color: 'var(--app-pass)', fontSize: 20 }} />}
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, alignItems: 'center', justifyContent: 'space-between' }}>
          <Text strong>{isAssistant ? 'AI' : t('label.user')}</Text>
          <Space size={4} wrap>
            {message.createdAt && (
              <Text type="secondary" style={{ fontSize: 11 }}>
                {dayjs(message.createdAt).format('HH:mm')}
              </Text>
            )}
            {message.content && (
              <Tooltip title={t('btn.copy')}>
                <Button
                  type="text"
                  size="small"
                  aria-label={t('btn.copy')}
                  icon={copied ? <CheckOutlined /> : <CopyOutlined />}
                  onClick={handleCopy}
                />
              </Tooltip>
            )}
            {isAssistant && isLast && !isStreaming && onRegenerate && (
              <Tooltip title={t('btn.regenerate')}>
                <Button
                  type="text"
                  size="small"
                  aria-label={t('btn.regenerate')}
                  icon={<ReloadOutlined />}
                  onClick={onRegenerate}
                />
              </Tooltip>
            )}
          </Space>
        </div>

        {isAssistant && message.reasoning && (
          <Collapse
            ghost
            size="small"
            style={{ marginBottom: 6 }}
            items={[{
              key: 'reasoning',
              label: <Text type="secondary" style={{ fontSize: 12 }}>{t('label.reasoning')}</Text>,
              children: (
                <div style={{ whiteSpace: 'pre-wrap', fontSize: 12, color: 'var(--app-fg-subtle)' }}>
                  {message.reasoning}
                </div>
              ),
            }]}
          />
        )}

        {message.content ? (
          <ReactMarkdown
            components={{
              code: ({ className, children, ...rest }: any) => {
                const match = /language-(\w+)/.exec(className || '')
                const value = String(children).replace(/\n$/, '')
                return match ? (
                  <SyntaxHighlighter
                    language={match[1]}
                    style={codeStyle}
                    PreTag="div"
                    customStyle={{ margin: '8px 0', borderRadius: 6, fontSize: 12 }}
                  >
                    {value}
                  </SyntaxHighlighter>
                ) : (
                  <code className={className} {...rest}>{children}</code>
                )
              },
            }}
          >
            {message.content}
          </ReactMarkdown>
        ) : (
          isStreaming && isAssistant && (
            <Text type="secondary" style={{ display: 'block' }}>{t('ai.thinking')}</Text>
          )
        )}

        {isStreaming && isAssistant && message.content && (
          <span className="stream-cursor" aria-hidden="true" />
        )}
      </div>
    </div>
  )
}
