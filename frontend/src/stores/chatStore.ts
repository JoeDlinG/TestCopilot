/**
 * Chat store — persists AI conversation state across page switches so the
 * user doesn't lose their chat history or generated test cases when
 * navigating to other pages and back.
 *
 * The durable conversation context (session id + messages + selected skills +
 * memory project) is also written to localStorage via zustand's ``persist``
 * middleware, so a full page reload no longer clears the chat.
 */
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { AIChatMessage, AIChatSession } from '../types'

interface ChatStore {
  sessionId: string
  messages: AIChatMessage[]
  testCaseResult: any
  queryResult: any
  activeTab: string
  selectedSkills: string[]
  input: string
  /** Draft of the "keep refining the generated cases" input box. */
  refineInput: string
  /** Memory file (Project_<name> Memory.md) the AI panel writes to. */
  memoryProject: string
  /** Conversation list (recent first) shown in the sidebar. */
  sessions: AIChatSession[]
  /** Bumped whenever a chat finishes so the sidebar reloads its list. */
  sessionVersion: number

  setSessionId: (id: string) => void
  addMessage: (msg: AIChatMessage) => void
  /** Append a streaming delta to the last assistant message (or start one). */
  appendToLast: (content: string) => void
  /** Append a reasoning (thinking) delta to the last assistant message. */
  appendReasoningToLast: (content: string) => void
  /** Drop the trailing assistant message (used by "regenerate"). */
  removeLastAssistant: () => void
  setMessages: (msgs: AIChatMessage[]) => void
  setTestCaseResult: (r: any) => void
  setQueryResult: (r: any) => void
  setActiveTab: (tab: string) => void
  setSelectedSkills: (skills: string[]) => void
  setInput: (v: string) => void
  setRefineInput: (v: string) => void
  setMemoryProject: (v: string) => void
  setSessions: (sessions: AIChatSession[]) => void
  bumpSessionVersion: () => void
  /** Load a past conversation into the current view. */
  switchSession: (sessionId: string, messages: AIChatMessage[]) => void
  clear: () => void
}

export const useChatStore = create<ChatStore>()(
  persist(
    (set) => ({
      sessionId: '',
      messages: [],
      testCaseResult: null,
      queryResult: null,
      activeTab: 'chat',
      selectedSkills: [],
      input: '',
      refineInput: '',
      memoryProject: 'AITestLab',
      sessions: [],
      sessionVersion: 0,

      setSessionId: (id) => set({ sessionId: id }),
      addMessage: (msg) =>
        set((s) => ({
          messages: [...s.messages, { ...msg, createdAt: msg.createdAt || new Date().toISOString() }],
        })),
      appendToLast: (content) =>
        set((s) => {
          const messages = [...s.messages]
          const last = messages[messages.length - 1]
          if (last && last.role === 'assistant') {
            messages[messages.length - 1] = { ...last, content: last.content + content }
          } else {
            messages.push({ role: 'assistant', content })
          }
          return { messages }
        }),
      appendReasoningToLast: (content) =>
        set((s) => {
          const messages = [...s.messages]
          const last = messages[messages.length - 1]
          if (last && last.role === 'assistant') {
            messages[messages.length - 1] = { ...last, reasoning: (last.reasoning || '') + content }
          }
          return { messages }
        }),
      removeLastAssistant: () =>
        set((s) => {
          const messages = [...s.messages]
          if (messages.length && messages[messages.length - 1].role === 'assistant') {
            messages.pop()
          }
          return { messages }
        }),
      setMessages: (msgs) => set({ messages: msgs }),
      setTestCaseResult: (r) => set({ testCaseResult: r }),
      setQueryResult: (r) => set({ queryResult: r }),
      setActiveTab: (tab) => set({ activeTab: tab }),
      setSelectedSkills: (skills) => set({ selectedSkills: skills }),
      setInput: (v) => set({ input: v }),
      setRefineInput: (v) => set({ refineInput: v }),
      setMemoryProject: (v) => set({ memoryProject: v }),
      setSessions: (sessions) => set({ sessions }),
      bumpSessionVersion: () => set((s) => ({ sessionVersion: s.sessionVersion + 1 })),
      switchSession: (sessionId, messages) =>
        set({
          sessionId,
          messages,
          testCaseResult: null,
          queryResult: null,
          activeTab: 'chat',
          input: '',
          refineInput: '',
        }),

      clear: () =>
        set({
          sessionId: '',
          messages: [],
          testCaseResult: null,
          queryResult: null,
          activeTab: 'chat',
          input: '',
          refineInput: '',
        }),
    }),
    {
      name: 'aitestlab.chat',
      // Only durable conversation context is persisted; transient inputs,
      // generated results and the sidebar session cache stay in memory.
      partialize: (s) => ({
        sessionId: s.sessionId,
        messages: s.messages,
        selectedSkills: s.selectedSkills,
        memoryProject: s.memoryProject,
      }),
    },
  ),
)
