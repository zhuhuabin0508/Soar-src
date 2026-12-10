/**
 * 对话页面 —— 左右分栏布局
 *
 * 左侧（~280px）：智能体导航区（搜索 / 分组 / 选中高亮 / 置顶）
 * 右侧（flex-1）：对话功能区（欢迎态 / 消息气泡 / 流式打字机 / 自适应输入）
 *
 * 会话历史的权威来源是服务端（chat_sessions + chat_messages，按用户隔离）：
 * 登录后自动拉取当前账号在该智能体下的全部会话与消息，因此换浏览器/换设备/
 * 无痕模式都能看到完整历史。localStorage 只做展示层缓存（key 按用户+智能体隔离），
 * 用于秒开与离线兜底。切换智能体 / 切换会话都不串上下文，「新建会话」只追加
 * 空白会话，「清空历史」才删除该智能体的全部会话记录。
 * 流式输出复用 AgentEditor 的 SSE 解析逻辑（Hermes 引擎）。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  MessageSquare, Sparkles, Settings, Pin, MapPin, Brain, ScrollText, Paperclip, Check,
  X, Loader2, AlertTriangle, Sheet, FileText, File, Flag, Wrench, Download,
  ChevronDown, ChevronRight, HelpCircle, ArrowUp, Trash2, MoreHorizontal, Pencil, PinOff,
  Presentation, Globe, ShieldAlert,
} from 'lucide-react'
import { agents as agentsApi, agentFiles as agentFilesApi, llmConfigs as llmConfigsApi, skills as skillsApi, request as apiRequest } from '../api/client'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { EmptyState, Skeleton } from '../components/ui'
import { toast } from '../store/toastStore'
import {
  defaultOverride, loadOverrides, saveOverrides, buildOverride,
  countEnabledParams, isSystemPromptModified, isModelOverridden,
} from '../hooks/useChatOverrides'
import {
  MAX_MESSAGES_PER_CONVERSATION, SESSION_TITLE_MAX,
  clearAllConversations, createConversation, deriveConversationTitle, findConversation,
  fillConversationMessages, normalizeConversations, renameConversation, startNewConversation,
  stripFileWrapper,
  sortConversationsByPinned, updateConversationMessages,
} from '../utils/chatConversations'
import {
  loadActiveSid, loadConversations, loadPinnedSessions, saveActiveSid, saveConversations,
  savePinnedSessions, togglePinnedSid,
} from '../utils/chatStorage'
import {
  abortChatTask, abortTasksForOtherUser, discardChatTasks, discardTaskResult,
  getChatTask, listChatTasks, startChatStream, subscribeTaskUpdates,
} from '../store/chatStreamStore'
import { mergeServerSessions, toDisplayMessages } from '../utils/chatSync'
import { collectDocFiles } from '../utils/docFiles'
import { useAuthStore } from '../store/authStore'
import { hasPermission } from '../utils/permissions'
import ChatToolbar from '../components/chat/ChatToolbar'
import ModelSwitcher from '../components/chat/ModelSwitcher'
import SystemPromptEditor from '../components/chat/SystemPromptEditor'
import SkillPicker from '../components/chat/SkillPicker'
import MessageEditor from '../components/chat/MessageEditor'
import ThinkingPanel from '../components/chat/ThinkingPanel'
import ToolTimeline from '../components/chat/ToolTimeline'

// ============================================================================
// 常量 & 工具
// ============================================================================
const SIDEBAR_WIDTH = 280
const SIDEBAR_MIN = 240
const INPUT_MAX_HEIGHT = 200
// 技能面板每次滚动加载的条数（后端一次性返回全部技能，前端分批渲染）
const SKILL_PAGE_SIZE = 30

/** 模糊匹配：忽略大小写与空白的子序列命中即可，兼顾中英文技能名 / 分类 / 标签 */
function fuzzyMatch(text, query) {
  const t = (text || '').toLowerCase()
  const q = (query || '').toLowerCase().replace(/\s+/g, '')
  if (!q) return true
  if (t.replace(/\s+/g, '').includes(q)) return true
  let i = 0
  for (const ch of q) {
    i = t.indexOf(ch, i)
    if (i === -1) return false
    i += 1
  }
  return true
}
// localStorage 持久化防抖：流式 token 期间只累积内存状态，停止更新 400ms 后再落盘，
// 避免每个 token（60ms 一次）都 JSON.stringify 全量会话导致卡顿与配额超限。
const PERSIST_DEBOUNCE_MS = 400
// 服务端会话列表分页大小（后端上限 500）；消息分页大小（后端上限 2000）
const SESSION_PAGE_SIZE = 500
const MESSAGE_PAGE_SIZE = 500

const LS_PINNED = 'soar_chat_pinned_agents'
const LS_SELECTED = 'soar_chat_selected_agent'

// 生成唯一消息 ID
const genId = () => `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`

// 读取某智能体的本地会话列表缓存（按用户隔离；脏数据自动修正）
function readLocalConversations(userScope, agentId) {
  try {
    return normalizeConversations(loadConversations(localStorage, userScope, agentId))
  } catch {
    return []
  }
}

/** 写入本地会话缓存；返回是否成功（无痕/配额超限时由调用方决定是否提示降级） */
function persistLocalConversations(userScope, agentId, list) {
  try {
    return saveConversations(localStorage, userScope, agentId, list)
  } catch {
    // 无痕/禁用存储：静默失败，页面仍可用
    return false
  }
}

/**
 * 按游标分页拉取某会话的全部历史消息（新→旧逐页取，最终拼成正序）。
 *
 * 后端每页最多 limit 条，返回 has_more / next_before_id；这里循环到取完或
 * 达到前端保留上限（MAX_MESSAGES_PER_CONVERSATION），避免一次请求过大。
 */
async function fetchDisplayMessages(agentId, sid) {
  const collected = []
  let beforeId = null
  for (let page = 0; page < 10; page += 1) {
    const data = await agentsApi.getChatSessionMessages(agentId, sid, {
      limit: MESSAGE_PAGE_SIZE,
      beforeId,
    })
    const msgs = toDisplayMessages(data?.messages)
    // 越早的页越先展示：新页拼到已有内容前面
    if (msgs.length > 0) collected.unshift(...msgs)
    if (collected.length >= MAX_MESSAGES_PER_CONVERSATION) break
    if (!data?.has_more || !data?.next_before_id) break
    beforeId = data.next_before_id
  }
  const trimmed =
    collected.length > MAX_MESSAGES_PER_CONVERSATION
      ? collected.slice(-MAX_MESSAGES_PER_CONVERSATION)
      : collected
  // 分页边界可能从一轮对话中间开始：丢弃缺少用户问题的那段 AI 回复，避免孤立气泡
  const firstUser = trimmed.findIndex((m) => m.role === 'user')
  return firstUser > 0 ? trimmed.slice(firstUser) : trimmed
}

/** 分页拉取当前用户在该智能体下的全部会话元数据（返回完整快照标记） */
async function fetchAllServerSessions(agentId) {
  const sessions = []
  let offset = 0
  let complete = true
  for (let page = 0; page < 10; page += 1) {
    let data
    try {
      data = await agentsApi.listChatSessions(agentId, { limit: SESSION_PAGE_SIZE, offset })
    } catch (err) {
      complete = false
      if (page === 0) throw err
      break
    }
    const batch = Array.isArray(data?.sessions) ? data.sessions : []
    sessions.push(...batch)
    if (!data?.has_more || batch.length === 0) break
    offset += batch.length
    if (page === 9) complete = false
  }
  return { sessions, complete }
}

// 会话条目的时间展示：今天显示 HH:MM，其它显示 M/D
function formatConvTime(ts) {
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  if (sameDay) {
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  }
  return `${d.getMonth() + 1}/${d.getDate()}`
}

/** 会话时间戳的完整格式（用于 title 悬浮提示，避免列表里只有“10:24”的歧义） */
function formatConvTimeFull(ts) {
  if (!ts) return ''
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}


/**
 * 把后台流式任务已生成的助手消息合并回会话列表（按消息 ID 覆盖）。
 *
 * 页面在生成过程中卸载 / 重新挂载时，本地会话可能只有部分内容，
 * 用任务内的完整状态覆盖同 ID 消息即可无缝接续，不出现内容断层。
 * 会话不存在时返回原引用（由「智能体切换加载」流程统一合并）。
 */
function mergeTaskMessage(list, task) {
  if (!Array.isArray(list) || !task || !task.message) return list
  const conv = findConversation(list, task.sid)
  if (!conv) return list
  // 生成中的任务实时刷新会话时间；已完成任务回放时沿用原时间，避免仅切换页面就把旧会话顶到最前
  const now =
    task.status === 'streaming'
      ? Date.now()
      : Math.max(conv.updatedAt || 0, task.finishedAt || task.startedAt || 0)
  return updateConversationMessages(
    list,
    task.sid,
    (msgs) => {
      let working = msgs
      // 用户消息可能因切页时尚未落盘而缺失：以任务内的快照补齐，避免只剩半条对话
      if (task.userMessage && !working.some((m) => m && m.id === task.userMessage.id)) {
        const aiAt = working.findIndex((m) => m && m.id === task.messageId)
        const insertAt = aiAt < 0 ? working.length : aiAt
        working = [
          ...working.slice(0, insertAt),
          { ...task.userMessage },
          ...working.slice(insertAt),
        ]
      }
      const idx = working.findIndex((m) => m && m.id === task.messageId)
      const incoming = { ...task.message }
      if (idx < 0) return [...working, incoming]
      const prev = working[idx]
      // 保留纯前端的交互状态（澄清已选、子智能体分组展开），
      // 否则后台任务每次推送都会把它们覆盖回初始值
      if (Array.isArray(prev.clarifies) && Array.isArray(incoming.clarifies)) {
        incoming.clarifies = incoming.clarifies.map((c, i) => {
          const old = prev.clarifies[i]
          return old && old.answered != null ? { ...c, answered: old.answered } : c
        })
      }
      if (Array.isArray(prev.delegateGroups) && Array.isArray(incoming.delegateGroups)) {
        const expanded = new Map(prev.delegateGroups.map((g) => [g.subagent_id, g.expanded]))
        incoming.delegateGroups = incoming.delegateGroups.map((g) => ({
          ...g,
          expanded: expanded.has(g.subagent_id) ? expanded.get(g.subagent_id) : g.expanded,
        }))
      }
      const copy = working.slice()
      copy[idx] = { ...prev, ...incoming }
      return copy
    },
    now
  )
}

/** 本地缓存里遗留的「生成中」消息（任务已不在后台运行）：收尾为已完成，避免永久转圈 */
function settleStaleStreaming(list, liveMessageIds) {
  if (!Array.isArray(list)) return list
  let changed = false
  const next = list.map((conv) => {
    const msgs = Array.isArray(conv?.messages) ? conv.messages : null
    if (!msgs || !msgs.some((m) => m && m.status === 'streaming' && !liveMessageIds.has(m.id))) {
      return conv
    }
    changed = true
    return {
      ...conv,
      messages: msgs.map((m) =>
        m && m.status === 'streaming' && !liveMessageIds.has(m.id) ? { ...m, status: 'done' } : m
      ),
    }
  })
  return changed ? next : list
}

/** 把该智能体下仍在后台生成的任务结果合并进会话列表，并收尾无主流的“生成中”消息 */
function applyPendingTasks(list, userScope, agentId) {
  const tasks = listChatTasks({ userId: userScope, agentId })
  let next = list
  for (const task of tasks) {
    next = mergeTaskMessage(next, task)
  }
  return settleStaleStreaming(next, new Set(tasks.map((t) => t.messageId)))
}

// 读取置顶列表
function loadPinned() {
  try {
    const raw = localStorage.getItem(LS_PINNED)
    return raw ? JSON.parse(raw) : []
  } catch {
    return []
  }
}

function savePinned(ids) {
  try {
    localStorage.setItem(LS_PINNED, JSON.stringify(ids))
  } catch {
    // ignore
  }
}

// ============================================================================
// 主页面
// ============================================================================
export default function ChatPage() {
  // ----- 智能体列表 -----
  const [agentList, setAgentList] = useState([])
  const [loadingAgents, setLoadingAgents] = useState(true)

  // ----- 选中的智能体 -----
  const [selectedAgentId, setSelectedAgentId] = useState(() => {
    try {
      return localStorage.getItem(LS_SELECTED) || ''
    } catch {
      return ''
    }
  })

  // ----- 搜索 -----
  const [searchQuery, setSearchQuery] = useState('')

  // ----- 置顶 -----
  const [pinnedIds, setPinnedIds] = useState(() => loadPinned())

  // ----- 会话列表（按 agentId 隔离）：每个会话对应独立的 session_id 与消息 -----
  const [conversations, setConversations] = useState({})
  // 当前活动会话 ID（按 agentId 隔离）
  const [activeSids, setActiveSids] = useState({})
  // 会话置顶（按 agentId 隔离）：置顶项排在列表最前，持久化到本地缓存
  const [pinnedSessionIds, setPinnedSessionIds] = useState({})
  // 未读会话（按 agentId 隔离）：后台会话生成完成且用户不在该会话时标记，切换过去即清除
  const [unreadSids, setUnreadSids] = useState({})
  // 本次新建会话请求（含时间戳，保证对同一空白会话重复点击也能再次触发标题编辑）
  const [newSessionRequest, setNewSessionRequest] = useState(null)
  // 页面挂载时间：避免 subscribeTaskUpdates 回放历史已完成任务时误标未读
  const mountedAtRef = useRef(Date.now())

  // 当前登录用户 ID：本地缓存按「用户 + 智能体」隔离，切换账号不会串对话
  const userId = useAuthStore((s) => s.user?.id)
  const userScope = userId ?? ''
  // 异步拉取服务端数据时读取最新会话状态，避免闭包陈旧
  const conversationsRef = useRef(conversations)
  useEffect(() => { conversationsRef.current = conversations }, [conversations])
  // 本次页面会话内已删除的会话（key: `${agentId}:${sid}`）：
  // 防止删除瞬间仍在途的服务端列表请求把已删会话合并回来
  const deletedSidsRef = useRef(new Set())
  // 活动会话的最新值（异步删除/同步回调中避免读到过期闭包）
  const activeSidsRef = useRef(activeSids)
  useEffect(() => { activeSidsRef.current = activeSids }, [activeSids])

  // ----- 本地缓存持久化：防抖 + 脏标记，避免流式期间每个 token 都全量写 localStorage -----
  const dirtyAgentsRef = useRef(new Set())
  const persistTimerRef = useRef(null)
  const storageWarnedRef = useRef(false)

  const flushPersistence = useCallback(() => {
    const ids = [...dirtyAgentsRef.current]
    dirtyAgentsRef.current.clear()
    for (const agentId of ids) {
      const list = conversationsRef.current[agentId]
      if (!Array.isArray(list)) continue
      const ok = persistLocalConversations(userScope, agentId, list)
      // 只在首次失败时提示，避免配额超限时刷屏；服务端仍是权威数据源
      if (!ok && !storageWarnedRef.current) {
        storageWarnedRef.current = true
        toast.warning('本地缓存写入失败（可能空间不足或处于无痕模式），对话仍会保存在服务端')
      }
    }
  }, [userScope])

  /** 标记某智能体的会话已变更，防抖写入本地缓存（流式 token 期间不会真正落盘） */
  const schedulePersist = useCallback((agentId) => {
    if (agentId) dirtyAgentsRef.current.add(String(agentId))
    if (persistTimerRef.current) clearTimeout(persistTimerRef.current)
    persistTimerRef.current = setTimeout(() => {
      persistTimerRef.current = null
      flushPersistence()
    }, PERSIST_DEBOUNCE_MS)
  }, [flushPersistence])

  // 页面隐藏/卸载前立即落盘，避免防抖窗口内的最新消息丢失
  useEffect(() => {
    const handleFlush = () => {
      if (persistTimerRef.current) {
        clearTimeout(persistTimerRef.current)
        persistTimerRef.current = null
      }
      flushPersistence()
    }
    window.addEventListener('pagehide', handleFlush)
    return () => {
      window.removeEventListener('pagehide', handleFlush)
      handleFlush()
    }
  }, [flushPersistence])

  // 正在拉取消息的会话（key: `${agentId}:${sid}`）：防止重复点击/并发请求
  const loadingMessagesRef = useRef(new Set())

  /** 按需拉取某个会话的历史消息并填充到本地空会话（不改变 updatedAt） */
  const loadConversationMessages = useCallback(async (agentId, sid) => {
    if (!agentId || !sid) return
    const key = `${agentId}:${sid}`
    if (loadingMessagesRef.current.has(key)) return
    loadingMessagesRef.current.add(key)
    try {
      const msgs = await fetchDisplayMessages(agentId, sid)
      if (msgs.length === 0) return
      setConversations((prev) => {
        const list = prev[agentId] || []
        const next = fillConversationMessages(list, sid, msgs)
        if (next === list) return prev
        return { ...prev, [agentId]: next }
      })
      schedulePersist(agentId)
    } catch {
      // 拉取失败：保留本地已有内容，用户可再次点击重试
    } finally {
      loadingMessagesRef.current.delete(key)
    }
  }, [schedulePersist])

  // 删除请求并发保护：避免重复点击造成同一会话被删除多次 / 与流式落库竞争
  const [deleting, setDeleting] = useState(false)
  const deletingRef = useRef(false)

  // 当前选中智能体的会话列表 / 活动会话 / 消息
  const currentConversations = selectedAgentId ? conversations[selectedAgentId] || [] : []
  const activeSid = selectedAgentId ? activeSids[selectedAgentId] || '' : ''
  const currentMessages = useMemo(() => {
    const conv =
      findConversation(currentConversations, activeSid) || currentConversations[0]
    return conv?.messages || []
  }, [currentConversations, activeSid])


  // ----- 流式状态：由全局后台任务管理器提供（与组件生命周期解耦）-----
  // 任务在模块级持续运行，切换页面 / 智能体 / 会话都不再中止生成；
  // 这里只负责把任务状态映射为 UI 的“生成中”标识（按当前活动会话判断）。
  const [taskVersion, setTaskVersion] = useState(0)
  const selectedAgentIdRef = useRef(selectedAgentId)
  useEffect(() => { selectedAgentIdRef.current = selectedAgentId }, [selectedAgentId])
  const activeTask = useMemo(
    () => (selectedAgentId && activeSid ? getChatTask(userScope, selectedAgentId, activeSid) : null),
    [taskVersion, userScope, selectedAgentId, activeSid]
  )
  const streaming = activeTask?.status === 'streaming'
  // 侧栏标识：哪些智能体 / 会话正在后台生成
  const streamingAgentIds = useMemo(() => {
    const ids = new Set()
    for (const task of listChatTasks({ userId: userScope })) {
      if (task.status === 'streaming') ids.add(task.agentId)
    }
    return ids
  }, [taskVersion, userScope])
  const streamingSids = useMemo(() => {
    const sids = new Set()
    if (!selectedAgentId) return sids
    for (const task of listChatTasks({ userId: userScope, agentId: selectedAgentId })) {
      if (task.status === 'streaming') sids.add(task.sid)
    }
    return sids
  }, [taskVersion, userScope, selectedAgentId])

  // ----- 输入文本 -----
  const [inputText, setInputText] = useState('')

  // ----- 上传文件（不做 RAG，供 read_document 工具读取） -----
  const [uploadedFiles, setUploadedFiles] = useState([])
  const [uploading, setUploading] = useState(false)

  // ----- 会话级参数覆盖（对标 new-api Playground）-----
  // 按 agentId 隔离持久化到 localStorage，切换智能体时参数独立
  const [overrides, setOverrides] = useState({})
  // LLM 配置列表（供模型切换下拉用）
  const [llmConfigs, setLlmConfigs] = useState([])

  // ----- 加载智能体列表 -----
  useEffect(() => {
    let alive = true
    ;(async () => {
      setLoadingAgents(true)
      try {
        const list = await agentsApi.list({ usable: true })
        if (!alive) return
        const arr = Array.isArray(list) ? list : []
        setAgentList(arr)
        const restored = localStorage.getItem(LS_SELECTED)
        const exists = restored && arr.find((a) => String(a.id) === String(restored))
        if (arr.length > 0) {
          setSelectedAgentId(exists ? String(exists.id) : String(arr[0].id))
        } else {
          setSelectedAgentId('')
        }
      } catch {
        // ignore
      } finally {
        if (alive) setLoadingAgents(false)
      }
    })()
    return () => { alive = false }
  }, [])

  // ----- 账号切换：丢弃上一账号的内存会话，按新账号重新从服务端加载 -----
  useEffect(() => {
    // 同步清空 ref，避免旧账号的会话被合并进新账号（异步请求返回时的读取源）
    conversationsRef.current = {}
    deletedSidsRef.current = new Set()
    setConversations({})
    setActiveSids({})
    // 置顶/未读同样是账号级数据：不清空会残留上一账号的置顶项与未读徽标
    // （置顶懒加载用 hasOwnProperty 判断，残留后新账号也不会重新读取）
    setPinnedSessionIds({})
    setUnreadSids({})
    // 旧账号的后台生成任务不再需要（token 已变化），中止避免继续消耗与串号
    abortTasksForOtherUser(userScope)
  }, [userScope])

  // ----- 选中智能体 / 账号变化时加载会话：本地缓存秒开 + 服务端完整同步 -----
  useEffect(() => {
    if (!selectedAgentId) return
    const agentId = selectedAgentId
    try {
      localStorage.setItem(LS_SELECTED, agentId)
    } catch {
      // ignore
    }

    let alive = true

    // 1) 先用「用户 + 智能体」隔离的本地缓存秒开；无缓存时补一条空白会话
    const cached = readLocalConversations(userScope, agentId)
    const hadCache = cached.length > 0
    const baseList = hadCache ? cached : [createConversation()]
    schedulePersist(agentId)
    // 后台仍在生成的会话：把任务内的完整内容合并回来，避免只看到缓存里的半截回复
    setConversations((prev) => ({ ...prev, [agentId]: applyPendingTasks(baseList, userScope, agentId) }))
    // 活动会话：沿用上次选中的会话（必须存在于列表），否则用列表首条
    const savedSid = loadActiveSid(localStorage, userScope, agentId)
    const sid = findConversation(baseList, savedSid) ? savedSid : baseList[0].sid
    saveActiveSid(localStorage, userScope, agentId, sid)
    setActiveSids((prev) => ({ ...prev, [agentId]: sid }))

    // 2) 再从服务端分页拉取该账号的全部会话元数据并合并（跨浏览器/无痕恢复的关键）
    ;(async () => {
      let serverSessions = []
      let complete = false
      try {
        const snapshot = await fetchAllServerSessions(agentId)
        serverSessions = snapshot.sessions
        // 只有拿到完整快照，才能把「服务端没有」判定为其它端的删除
        complete = snapshot.complete
      } catch {
        // 网络异常/离线：保留本地缓存继续可用，不把不完整结果当成删除依据
        return
      }
      if (!alive) return

      // 过滤本次已删除的会话，避免在途响应把已删记录带回来
      serverSessions = serverSessions.filter((s) => {
        const remoteSid = s && typeof s.session_id === 'string' ? s.session_id : ''
        return remoteSid && !deletedSidsRef.current.has(`${agentId}:${remoteSid}`)
      })
      const serverSids = new Set(
        serverSessions.map((s) => (s && typeof s.session_id === 'string' ? s.session_id : '')).filter(Boolean)
      )
      const localNow = conversationsRef.current[agentId] || baseList
      let merged = mergeServerSessions(localNow, serverSessions, {
        allowRemoteDeletion: complete,
      }).list
      // 新浏览器首次登录：本地补建的空白占位会话不是真实历史，服务端有会话时直接丢弃
      if (!hadCache && serverSids.size > 0) {
        merged = merged.filter(
          (conv) => conv.synced === true || (Array.isArray(conv.messages) && conv.messages.length > 0)
        )
      }
      // 所有会话都被删/服务端为空时，保留一条空白会话供继续对话
      if (merged.length === 0) merged = [createConversation()]

      // 本地手动命名但当时尚未落库的会话：落库后补一次标题同步，
      // 否则其它浏览器会看到服务端按首条消息自动生成的标题
      const serverTitleBySid = new Map(
        serverSessions.map((s) => [
          s && typeof s.session_id === 'string' ? s.session_id : '',
          String((s && s.title) || '').trim(),
        ])
      )
      for (const conv of merged) {
        if (
          conv.titleCustom === true &&
          conv.title &&
          serverSids.has(conv.sid) &&
          serverTitleBySid.get(conv.sid) !== conv.title
        ) {
          agentsApi.renameChatSession(agentId, conv.sid, conv.title).catch(() => {})
        }
      }

      // 未读标记按合并后的会话集合收敛：其它端已删除的会话不再残留未读徽标
      setUnreadSids((prev) => {
        const cur = prev[agentId] || []
        if (cur.length === 0) return prev
        const aliveSids = new Set(merged.map((c) => c.sid))
        const next = cur.filter((sidItem) => aliveSids.has(sidItem))
        return next.length === cur.length ? prev : { ...prev, [agentId]: next }
      })
      setConversations((prev) => ({
        ...prev,
        [agentId]: applyPendingTasks(merged, userScope, agentId),
      }))
      schedulePersist(agentId)

      let nextActive = sid
      if (!findConversation(merged, nextActive)) {
        // 当前会话已在其它端删除：回退到列表首条，保证界面始终有有效上下文
        nextActive = merged[0].sid
        saveActiveSid(localStorage, userScope, agentId, nextActive)
        setActiveSids((prev) => ({ ...prev, [agentId]: nextActive }))
      } else if (!hadCache && !serverSids.has(sid)) {
        // 新浏览器/无痕模式（本地无缓存）首次登录：默认打开最近一次服务端会话，
        // 而不是停留在刚补建的空白草稿上，避免用户误以为历史记录缺失。
        const newestServer = merged.find((c) => serverSids.has(c.sid))
        if (newestServer) {
          nextActive = newestServer.sid
          saveActiveSid(localStorage, userScope, agentId, nextActive)
          setActiveSids((prev) => ({ ...prev, [agentId]: nextActive }))
        }
      }

      // 3) 只加载当前活动会话的消息；其它会话在用户点击切换时按需拉取，
      //    避免新浏览器一次性对上百个会话发起请求。
      const activeConv = findConversation(merged, nextActive)
      if (
        activeConv &&
        serverSids.has(activeConv.sid) &&
        !(Array.isArray(activeConv.messages) && activeConv.messages.length > 0)
      ) {
        void loadConversationMessages(agentId, activeConv.sid)
      }
    })()

    // 从 localStorage 加载 overrides（参数覆盖配置），无则用默认
    if (!overrides[selectedAgentId]) {
      const saved = loadOverrides(selectedAgentId)
      setOverrides((prev) => ({ ...prev, [selectedAgentId]: saved || defaultOverride() }))
    }

    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedAgentId, userScope])

  // ----- 登录后后台预取其它智能体的服务端会话列表（仅元数据，用于侧栏排序/完整性） -----
  useEffect(() => {
    if (!agentList.length) return
    let alive = true
    ;(async () => {
      for (const agent of agentList) {
        const agentId = String(agent.id || '')
        if (!agentId || conversationsRef.current[agentId]) continue
        try {
          const data = await agentsApi.listChatSessions(agentId, { limit: SESSION_PAGE_SIZE })
          if (!alive) return
          const sessions = (Array.isArray(data?.sessions) ? data.sessions : []).filter(
            (s) => !deletedSidsRef.current.has(`${agentId}:${s?.session_id}`)
          )
          if (!sessions.length) continue
          // 这里只取第一页做侧栏排序，不是完整快照：不能据此删除本地会话
          setConversations((prev) => {
            if (prev[agentId]) return prev
            const local = readLocalConversations(userScope, agentId)
            const { list } = mergeServerSessions(local, sessions, { allowRemoteDeletion: false })
            return { ...prev, [agentId]: list }
          })
          schedulePersist(agentId)
        } catch {
          // 单个智能体失败不影响其它
        }
      }
    })()
    return () => { alive = false }
  }, [agentList, userScope])

  // ----- 中止当前会话的生成 -----
  // 只影响当前活动会话：其它会话 / 其它智能体的后台任务继续生成（并行思考）
  const abortStream = useCallback(() => {
    if (!selectedAgentId || !activeSid) return
    abortChatTask(userScope, selectedAgentId, activeSid)
  }, [selectedAgentId, activeSid, userScope])

  // ----- 切换智能体 -----
  // 注意：不再中止正在生成的回复。生成任务在全局后台运行，
  // 切回该智能体时可直接看到完整结果与后续持续输出。
  const selectAgent = useCallback(
    (agentId) => {
      if (agentId === selectedAgentId) return
      setSelectedAgentId(String(agentId))
    },
    [selectedAgentId]
  )

  // ----- 置顶/取消置顶 -----
  const togglePin = useCallback((agentId) => {
    const id = String(agentId)
    setPinnedIds((prev) => {
      const next = prev.includes(id)
        ? prev.filter((x) => x !== id)
        : [...prev, id]
      savePinned(next)
      return next
    })
  }, [])

  // ----- 会话置顶（与智能体置顶相互独立）-----
  // 缓存按「用户 + 智能体」隔离，首次进入某智能体时懒加载，避免启动时全量读取。
  useEffect(() => {
    if (!selectedAgentId) return
    setPinnedSessionIds((prev) => (
      Object.prototype.hasOwnProperty.call(prev, selectedAgentId)
        ? prev
        : { ...prev, [selectedAgentId]: loadPinnedSessions(localStorage, userScope, selectedAgentId) }
    ))
  }, [selectedAgentId, userScope])

  const toggleSessionPin = useCallback((sid) => {
    if (!selectedAgentId || !sid) return
    const agentId = selectedAgentId
    setPinnedSessionIds((prev) => {
      const next = togglePinnedSid(prev[agentId] || [], sid)
      savePinnedSessions(localStorage, userScope, agentId, next)
      return { ...prev, [agentId]: next }
    })
  }, [selectedAgentId, userScope])

  // ----- 未读标记：后台会话生成完成且用户不在该会话时点亮，点开即清除 -----
  const markSessionUnread = useCallback((agentId, sid) => {
    if (!agentId || !sid) return
    setUnreadSids((prev) => {
      const cur = prev[agentId] || []
      if (cur.includes(sid)) return prev
      return { ...prev, [agentId]: [...cur, sid] }
    })
  }, [])

  const clearSessionUnread = useCallback((agentId, sid) => {
    if (!agentId || !sid) return
    setUnreadSids((prev) => {
      const cur = prev[agentId] || []
      if (!cur.includes(sid)) return prev
      const next = cur.filter((x) => x !== sid)
      return next.length === cur.length ? prev : { ...prev, [agentId]: next }
    })
  }, [])

  // ----- 会话重命名：本地立即生效，已落库会话再同步到服务端 -----
  const renameSession = useCallback(async (sid, rawTitle) => {
    if (!selectedAgentId || !sid) return false
    const agentId = selectedAgentId
    const list = conversationsRef.current[agentId] || []
    const current = findConversation(list, sid)
    if (!current) return false
    // 空标题恢复为按首条消息自动推导的标题
    const title = (rawTitle || '').trim() || deriveConversationTitle(current.messages) || ''
    const next = renameConversation(list, sid, title)
    if (next === list) return false
    setConversations((prev) => ({ ...prev, [agentId]: next }))
    schedulePersist(agentId)
    // 尚未落库（新建后还没发消息）的会话没有服务端记录，保留本地标题即可，
    // 首次发送消息后服务端会按首条消息生成标题；标题为空时后端 min_length=1
    // 会拒绝，跳过 PATCH 以免弹 422 告警。
    if (current.synced && title) {
      try {
        await agentsApi.renameChatSession(agentId, sid, title)
      } catch (err) {
        const message = String(err?.message || err || '')
        if (!/404|不存在|尚未创建/.test(message)) {
          toast.warning(`会话标题未同步到服务端：${message}`)
        }
      }
    }
    return true
  }, [selectedAgentId, schedulePersist])

  // ----- 新建会话：只追加一条空白会话并切换上下文，绝不删除已有会话 -----
  // 注意：这里**不调用**后端 clearChatSession —— 旧会话的消息与服务端记忆都必须保留，
  // 用户仍可在左侧「对话历史」中切回查看。
  const newConversation = useCallback(() => {
    if (!selectedAgentId) return
    const list = conversationsRef.current[selectedAgentId] || []
    const { list: nextList, sid, created } = startNewConversation(list, activeSid)
    if (!created) {
      // 当前已是空白会话：不重复堆叠空会话，但同样允许直接为它命名
      setNewSessionRequest({ sid: activeSid || sid, at: Date.now() })
      toast.info('当前已是空白会话，可直接输入标题命名')
      return
    }
    setConversations((prev) => ({ ...prev, [selectedAgentId]: nextList }))
    schedulePersist(selectedAgentId)
    saveActiveSid(localStorage, userScope, selectedAgentId, sid)
    setActiveSids((prev) => ({ ...prev, [selectedAgentId]: sid }))
    clearSessionUnread(selectedAgentId, sid)
    // 新建后让侧栏自动聚焦标题输入框，支持直接自定义命名（回车保存 / Esc 使用默认标题）
    setNewSessionRequest({ sid, at: Date.now() })
    toast.success('已新建会话，历史对话已保留')
  }, [selectedAgentId, activeSid, userScope, schedulePersist, clearSessionUnread])

  // ----- 切换会话（仅切换上下文，不删除任何记录） -----
  // 若目标会话本地没有消息（如跨浏览器恢复后的会话），按需从服务端拉取。
  const selectConversation = useCallback(
    async (sid) => {
      if (!selectedAgentId || !sid) return
      // 点开会话即视为已读
      clearSessionUnread(selectedAgentId, sid)
      const conv = findConversation(conversationsRef.current[selectedAgentId] || [], sid)
      const hasMessages = !!conv && Array.isArray(conv.messages) && conv.messages.length > 0
      // 已选中且本地有消息时无需重复拉取
      if (sid === activeSid && hasMessages) return
      if (sid !== activeSid) {
        // 切换会话不再中止生成：原会话的回复在后台继续，
        // 切回时可直接看到完整内容与后续输出
        saveActiveSid(localStorage, userScope, selectedAgentId, sid)
        setActiveSids((prev) => ({ ...prev, [selectedAgentId]: sid }))
      }
      // 本地已有消息直接展示；否则（含删除后回退到的空会话）按需分页拉取。
      // 只填充消息、不修改 updatedAt：仅查看历史不应把旧会话顶到列表最前面。
      if (hasMessages) return
      await loadConversationMessages(selectedAgentId, sid)
    },
    [selectedAgentId, activeSid, userScope, loadConversationMessages, clearSessionUnread]
  )

  // ----- 清空全部历史（显式操作，需用户在工具栏二次确认）-----
  // 同时清理服务端该智能体下当前用户的全部会话记忆与本地会话列表。
  const clearAllHistory = useCallback(async () => {
    if (!selectedAgentId || deletingRef.current) return
    const agentId = selectedAgentId
    // 清空历史会删除该智能体的全部会话：丢弃其后台任务，避免结果被回写/回放；
    // 服务端删除会写墓碑，流式收尾落库时检测到墓碑会跳过
    discardChatTasks(agentId, null)

    deletingRef.current = true
    setDeleting(true)
    try {
      await agentsApi.clearChatSessions(agentId)
    } catch (err) {
      // 服务端清理失败时保持本地历史不动，避免刷新后“删掉的历史又回来”
      toast.error(`清空历史失败：${err.message || err}`)
      return
    } finally {
      deletingRef.current = false
      setDeleting(false)
    }

    const previous = conversationsRef.current[agentId] || []
    // 记录墓碑，防止在途的服务端列表请求把已清空会话合并回来
    for (const conv of previous) {
      if (conv?.sid) deletedSidsRef.current.add(`${agentId}:${conv.sid}`)
    }
    const fresh = clearAllConversations()
    setConversations((prev) => ({ ...prev, [agentId]: fresh }))
    schedulePersist(agentId)
    saveActiveSid(localStorage, userScope, agentId, fresh[0].sid)
    setActiveSids((prev) => ({ ...prev, [agentId]: fresh[0].sid }))
    // 置顶与未读均随历史一起清空，避免留下指向已删除会话的脏标记
    savePinnedSessions(localStorage, userScope, agentId, [])
    setPinnedSessionIds((prev) => ({ ...prev, [agentId]: [] }))
    setUnreadSids((prev) => ({ ...prev, [agentId]: [] }))
    toast.success(`已清空 ${previous.length} 个历史会话`)
  }, [selectedAgentId, userScope, schedulePersist])

  // ----- 删除选中的历史会话（单条 / 多条） -----
  // 与「清空历史」完全独立：只删除传入的 sid，服务端与本地缓存同步删除。
  const deleteConversations = useCallback(async (sids) => {
    if (!selectedAgentId || !Array.isArray(sids)) return
    // 并发保护：同一时间只允许一次删除，避免重复点击造成同一会话被重复删除
    if (deletingRef.current) return
    const agentId = selectedAgentId
    const targets = [...new Set(sids.filter((sid) => typeof sid === 'string' && sid))]
    if (targets.length === 0) return
    // 被删除会话的后台任务先丢弃：中止生成且不回写结果，避免已删除的对话被复活
    discardChatTasks(agentId, targets)

    deletingRef.current = true
    setDeleting(true)
    const failed = []
    try {
      // 每批 4 个请求，多选很多时避免瞬时打满后端
      for (let i = 0; i < targets.length; i += 4) {
        await Promise.all(
          targets.slice(i, i + 4).map(async (sid) => {
            try {
              await agentsApi.clearChatSession(agentId, sid)
            } catch {
              failed.push(sid)
            }
          })
        )
      }
    } finally {
      deletingRef.current = false
      setDeleting(false)
    }
    const deleted = new Set(targets.filter((sid) => !failed.includes(sid)))
    if (deleted.size === 0) {
      toast.error('删除失败，请稍后重试')
      // 不清理选择状态，用户可直接重试
      return
    }
    // 记录墓碑：过滤在途列表响应，避免刚删的会话被重新合并
    deleted.forEach((sid) => deletedSidsRef.current.add(`${agentId}:${sid}`))

    // 请求返回后重新读取最新列表/活动会话，避免使用发起时的过期状态
    const currentList = conversationsRef.current[agentId] || []
    const latestActive = activeSidsRef.current[agentId] || ''
    let nextList = currentList.filter((conv) => !deleted.has(conv?.sid))
    let nextActive = latestActive
    if (!findConversation(nextList, nextActive)) {
      // 删掉的是当前会话：回退到剩余首条；全部删完则补一条空白会话
      nextList = nextList.length > 0 ? nextList : [createConversation()]
      nextActive = nextList[0].sid
    }
    setConversations((prev) => ({ ...prev, [agentId]: nextList }))
    schedulePersist(agentId)
    // 清理已删除会话的置顶与未读标记，避免列表里留下幽灵状态
    setPinnedSessionIds((prev) => {
      const cur = prev[agentId]
      if (!Array.isArray(cur)) return prev
      const filtered = cur.filter((sid) => !deleted.has(sid))
      if (filtered.length === cur.length) return prev
      savePinnedSessions(localStorage, userScope, agentId, filtered)
      return { ...prev, [agentId]: filtered }
    })
    setUnreadSids((prev) => {
      const cur = prev[agentId]
      if (!Array.isArray(cur)) return prev
      const filtered = cur.filter((sid) => !deleted.has(sid))
      return filtered.length === cur.length ? prev : { ...prev, [agentId]: filtered }
    })
    if (nextActive !== latestActive) {
      saveActiveSid(localStorage, userScope, agentId, nextActive)
      setActiveSids((prev) => ({ ...prev, [agentId]: nextActive }))
    }

    if (failed.length > 0) {
      toast.warning(`已删除 ${deleted.size} 个对话，${failed.length} 个删除失败`)
    } else {
      toast.success(`已删除 ${deleted.size} 个对话`)
    }
  }, [selectedAgentId, userScope, schedulePersist])

  // ----- 更新当前活动会话的消息列表（其它会话不受影响） -----
  const updateMessages = useCallback(
    (updater) => {
      if (!selectedAgentId || !activeSid) return
      setConversations((prev) => {
        const list = prev[selectedAgentId] || []
        const next = updateConversationMessages(list, activeSid, updater)
        // 会话已不存在时返回原引用，不做无谓写入
        if (next === list) return prev
        return { ...prev, [selectedAgentId]: next }
      })
      // 不在 setState updater 内写 localStorage（流式时每个 token 都会全量序列化）；
      // 这里只标记脏数据，由防抖定时器在流式停止后统一落盘。
      schedulePersist(selectedAgentId)
    },
    [selectedAgentId, activeSid, schedulePersist]
  )

  // ----- 更新当前智能体的 overrides（参数覆盖配置）-----
  // 与 updateMessages 同款按 agentId 隔离 + localStorage 持久化
  const updateOverrides = useCallback(
    (updater) => {
      if (!selectedAgentId) return
      setOverrides((prev) => {
        const cur = prev[selectedAgentId] || defaultOverride()
        const next = typeof updater === 'function' ? updater(cur) : updater
        saveOverrides(selectedAgentId, next)
        return { ...prev, [selectedAgentId]: next }
      })
    },
    [selectedAgentId]
  )

  // ----- 构造请求体的 override 对象（仅含启用的字段）-----
  const currentOverride = selectedAgentId ? overrides[selectedAgentId] : null
  const overridePayload = useMemo(
    () => buildOverride(currentOverride),
    [currentOverride]
  )

  // ----- 加载已上传文件列表（按当前智能体隔离：公共文件 + 本人上传）-----
  // 只取 source=upload 的用户上传文件：对话过程中工具生成的交付/中间产物
  // （source=agent）不属于用户上传内容，不应出现在“已上传文件”区域，
  // 它们只通过消息气泡内的下载卡片暴露。
  const loadUploadedFiles = useCallback(async () => {
    try {
      const list = await agentFilesApi.list(selectedAgentId || undefined, 'upload')
      setUploadedFiles(Array.isArray(list) ? list : [])
    } catch {
      // 静默失败
    }
  }, [selectedAgentId])

  // ----- 加载 LLM 配置列表（供模型切换用）-----
  const loadLlmConfigs = useCallback(async () => {
    try {
      const list = await llmConfigsApi.list()
      setLlmConfigs(Array.isArray(list) ? list : [])
    } catch {
      // 静默失败，模型切换下拉会显示空
    }
  }, [])

  useEffect(() => {
    loadUploadedFiles()
    loadLlmConfigs()
  }, [loadUploadedFiles, loadLlmConfigs])

  // ----- 后台流式任务：把生成中的内容实时镜像回本地会话 -----
  // 任务在全局模块中运行，与页面生命周期无关；这里只做展示层同步：
  // - 无论当前停留在哪个智能体 / 页面，任务更新都会写回对应会话；
  // - 页面重新挂载时 subscribeTaskUpdates 会回放任务现状，内容无断层。
  const loadUploadedFilesRef = useRef(loadUploadedFiles)
  useEffect(() => { loadUploadedFilesRef.current = loadUploadedFiles }, [loadUploadedFiles])
  // 已处理过“完成”的任务：避免重复刷新附件列表
  const completedTaskKeysRef = useRef(new Set())

  useEffect(() => {
    const unsub = subscribeTaskUpdates((task) => {
      if (!task || task.userId !== String(userScope ?? '')) return
      setConversations((prev) => {
        const list = prev[task.agentId]
        if (!Array.isArray(list)) return prev
        const next = mergeTaskMessage(list, task)
        return next === list ? prev : { ...prev, [task.agentId]: next }
      })
      if (task.status !== 'streaming') {
        // 最终结果落盘（页面已卸载时由任务管理器自身写缓存兜底）
        schedulePersist(task.agentId)
        // 未读提示：后台会话生成完成、但用户当前停留在别的会话时点亮；
        // 只标记页面挂载之后完成的任务，避免 subscribeTaskUpdates 回放旧任务时误标。
        const finishedAt = Number(task.finishedAt) || 0
        const isActiveSession = task.sid && task.sid === (activeSidsRef.current[task.agentId] || '')
        if (isActiveSession) {
          clearSessionUnread(task.agentId, task.sid)
        } else if (task.sid && finishedAt >= mountedAtRef.current) {
          markSessionUnread(task.agentId, task.sid)
        }
        if (
          task.agentId === String(selectedAgentIdRef.current) &&
          !completedTaskKeysRef.current.has(task.key)
        ) {
          completedTaskKeysRef.current.add(task.key)
          // 智能体可能通过工具生成了输出文件：刷新附件列表
          loadUploadedFilesRef.current?.()
        }
      }
      // 驱动 streaming / 侧栏“生成中”标识重新计算
      setTaskVersion((v) => v + 1)
    })
    return unsub
  }, [userScope, schedulePersist, markSessionUnread, clearSessionUnread])

  // ----- 上传文件 -----
  const handleFileUpload = useCallback(
    async (file) => {
      if (!file) return
      // 前端校验：文件大小和类型
      const MAX_SIZE = 50 * 1024 * 1024 // 50MB
      const ALLOWED_EXT = ['.xlsx', '.xls', '.docx', '.pdf', '.csv', '.txt', '.md', '.json']
      const ext = '.' + (file.name.split('.').pop() || '').toLowerCase()
      if (!ALLOWED_EXT.includes(ext)) {
        toast.warning(`不支持的文件类型：${ext}，仅支持 ${ALLOWED_EXT.join(' / ')}`)
        return
      }
      if (file.size > MAX_SIZE) {
        toast.warning(`文件超过 50MB（当前 ${(file.size / 1024 / 1024).toFixed(1)}MB），请压缩或拆分后上传`)
        return
      }
      setUploading(true)
      try {
        await agentFilesApi.upload(file, selectedAgentId || undefined)
        await loadUploadedFiles()
      } catch (err) {
        toast.error(`文件上传失败：${err.message || err}`)
      } finally {
        setUploading(false)
      }
    },
    [loadUploadedFiles, selectedAgentId]
  )

  // ----- 删除文件 -----
  const handleDeleteFile = useCallback(
    async (fileId) => {
      try {
        await agentFilesApi.remove(fileId)
        setUploadedFiles((prev) => prev.filter((f) => f.id !== fileId))
      } catch (err) {
        toast.error(`文件删除失败：${err.message || err}`)
      }
    },
    []
  )

  // ----- 下载文件 -----
  const handleDownloadFile = useCallback(async (file) => {
    try {
      await agentFilesApi.download(file.id, file.original_name)
    } catch (err) {
      toast.error(`文件下载失败：${err.message || err}`)
    }
  }, [])

  // ----- 确保 read_document 工具已启用 -----
  const ensureReadDocumentEnabled = useCallback(
    async (agent) => {
      const tools = agent.enabled_tools || []
      if (tools.includes('read_document')) return agent
      try {
        const updated = { ...agent, enabled_tools: [...tools, 'read_document'] }
        await agentsApi.update(agent.id, updated)
        // 同步本地列表
        setAgentList((prev) =>
          prev.map((a) => (String(a.id) === String(agent.id) ? { ...a, enabled_tools: updated.enabled_tools } : a))
        )
        return updated
      } catch {
        // 启用失败不阻断发送，智能体可能仍能回答（无文件读取能力）
        return agent
      }
    },
    []
  )

  // ----- 发送消息（核心实现，接收文本参数）-----
  // 抽取为独立函数，供 sendMessage（输入框发送）和 regenerateFromMsg（重新生成）复用，
  // 避免依赖 inputText state 更新时序（setInputText 是异步的，setTimeout 触发不可靠）
  const sendText = useCallback(async (text, skillIds = []) => {
    // 已上传的文件直接随消息发送，无需额外勾选
    const selectedFiles = uploadedFiles
    // 允许"仅发送附件"：文本为空但存在已上传文件时也可发送；两者皆空才拦截
    if ((!text && selectedFiles.length === 0) || !selectedAgentId || streaming) return

    const agent = agentList.find((a) => String(a.id) === String(selectedAgentId))
    if (!agent) return

    let messageText = text
    if (selectedFiles.length > 0) {
      // 自动启用 read_document（如果尚未启用）
      await ensureReadDocumentEnabled(agent)
      // 将文件名列表注入消息，让 LLM 知道可读取哪些文件
      const fileList = selectedFiles.map((f) => `- ${f.original_name}`).join('\n')
      messageText =
        `[用户上传了以下文件，可使用 read_document 工具按文件名读取完整内容：\n${fileList}\n]\n\n${text}`
    }

    // 1. 追加用户消息 + 空的 AI 消息
    const userMsg = {
      id: genId(),
      role: 'user',
      // 文件注入前缀仅用于告知模型可读取哪些文件，不进入用户可见的消息内容
      content: stripFileWrapper(messageText),
      timestamp: Date.now(),
    }
    const aiMsg = {
      id: genId(),
      role: 'assistant',
      content: '',
      timestamp: Date.now(),
      status: 'streaming',
      toolCalls: [],
      delegateGroups: [],
      statusMsgs: [],
      clarifies: [],
    }
    updateMessages((prev) => [...prev, userMsg, aiMsg])
    setInputText('')
    // 2. 交给全局后台任务管理器生成：与组件生命周期解耦，
    //    切换页面 / 智能体 / 会话都不会中断，切回时可继续看到完整输出与后续内容。
    const task = startChatStream({
      userId: userScope,
      agentId: selectedAgentId,
      sid: activeSid || 'default',
      text: messageText,
      override: overridePayload,
      messageId: aiMsg.id,
      userMessage: userMsg,
      skillIds: Array.isArray(skillIds) ? skillIds : [],
    })
    if (!task) {
      // 同一会话已有后台任务在生成：撤回占位气泡与未发出的用户消息，
      // 避免留下一条从未发往后端、永远没有回复的消息并落盘
      updateMessages((prev) => prev.filter((m) => m.id !== aiMsg.id && m.id !== userMsg.id))
      setInputText(stripFileWrapper(messageText))
      toast.info('该对话正在生成回复，请稍候')
    }
  }, [selectedAgentId, streaming, agentList, updateMessages, uploadedFiles, ensureReadDocumentEnabled, overridePayload, activeSid, userScope])

  // ----- 高危工具审批：确认/拒绝 → 调审批接口 → 重新发送让智能体继续 -----
  const handleApprove = useCallback(async (approval) => {
    try {
      await apiRequest(`/ban-workflow/approvals/${approval.ticket_id}/approve`, {
        method: 'POST',
        body: JSON.stringify({ comment: '已在对话中确认执行' }),
      })
      toast.success('已确认，正在执行该操作…')
      sendText('已确认执行该高危操作，请继续。')
    } catch (e) {
      toast.error('确认失败: ' + (e.message || e))
    }
  }, [sendText])

  const handleReject = useCallback(async (approval) => {
    try {
      await apiRequest(`/ban-workflow/approvals/${approval.ticket_id}/reject`, {
        method: 'POST',
        body: JSON.stringify({ reason: '用户在对话中拒绝' }),
      })
      toast.success('已拒绝，智能体将换用安全方案')
      sendText('已拒绝该高危操作，请不要执行，请换一个安全的方案。')
    } catch (e) {
      toast.error('拒绝失败: ' + (e.message || e))
    }
  }, [sendText])

  // ----- 发送消息（输入框入口，读取 inputText）-----
  const sendMessage = useCallback((skillIds = []) => {
    return sendText(inputText.trim(), Array.isArray(skillIds) ? skillIds : [])
  }, [inputText, sendText])

  // ----- 回答 clarify 澄清选项：标记已选，并以选项文本作为用户消息发送下一轮 -----
  const answerClarify = useCallback(
    (msgId, clarifyIndex, choice) => {
      if (!selectedAgentId || streaming || !choice) return
      // 标记该澄清项已回答（卡片转为已选态，防止重复点击）
      updateMessages((prev) =>
        prev.map((m) => {
          if (m.id !== msgId) return m
          const clarifies = [...(m.clarifies || [])]
          if (clarifies[clarifyIndex]) {
            clarifies[clarifyIndex] = { ...clarifies[clarifyIndex], answered: choice }
          }
          return { ...m, clarifies }
        })
      )
      // 选项文本即用户回答，进入下一轮对话
      sendText(choice)
    },
    [selectedAgentId, streaming, updateMessages, sendText]
  )

  // ----- 重新生成指定 AI 消息（支持任意位置，不再限制为最后一条）-----
  // 流程：定位 AI 消息 → 找其前一条用户消息 → 删除用户消息及之后所有消息 → 重发用户文本
  const regenerateFromMsg = useCallback(
    (msgId) => {
      if (!selectedAgentId || streaming) return
      const msgs = currentMessages
      const aiIdx = msgs.findIndex((m) => m.id === msgId && m.role === 'assistant')
      if (aiIdx < 0) return
      // 找前面的用户消息
      let userIdx = -1
      for (let i = aiIdx - 1; i >= 0; i--) {
        if (msgs[i].role === 'user') {
          userIdx = i
          break
        }
      }
      if (userIdx < 0) return
      const userText = msgs[userIdx].content
      // 去掉文件注入的包裹文本（如果原消息含 [用户上传了以下文件...] 前缀，还原为原始用户输入）
      // 匹配 [用户上传了以下文件...]\n\n<用户原始文本> 的格式
      const fileWrapMatch = userText.match(
        /^\[用户上传了以下文件[^\]]*\]\s*\n\n([\s\S]*)$/
      )
      const pureText = fileWrapMatch ? fileWrapMatch[1] : userText
      // 删除用户消息及之后所有消息（含目标 AI 消息）
      // 同时丢弃这些助手消息的后台结果：避免重新挂载时把已删除的旧回复回放回来
      for (const m of msgs.slice(userIdx)) {
        if (m.role === 'assistant') discardTaskResult(m.id)
      }
      updateMessages((prev) => prev.slice(0, userIdx))
      // 直接调用 sendText，避免依赖 inputText state 时序
      sendText(pureText)
    },
    [selectedAgentId, streaming, currentMessages, updateMessages, sendText]
  )

  // ----- 删除单条消息 -----
  const deleteMessage = useCallback(
    (msgId) => {
      discardTaskResult(msgId)
      updateMessages((prev) => prev.filter((m) => m.id !== msgId))
    },
    [updateMessages]
  )

  // ----- 编辑用户消息并重发 -----
  // 流程：找到该用户消息 → 删除该消息及之后所有消息 → 用新文本重新发送
  // 用于用户消息的"编辑重发"功能（对标 new-api Playground）
  const handleEditResend = useCallback(
    (msgId, newText) => {
      if (!selectedAgentId || streaming) return
      const msgs = currentMessages
      const userIdx = msgs.findIndex((m) => m.id === msgId && m.role === 'user')
      if (userIdx < 0) return
      // 删除该用户消息及之后所有消息；同时丢弃被移除助手消息的后台结果
      for (const m of msgs.slice(userIdx)) {
        if (m.role === 'assistant') discardTaskResult(m.id)
      }
      updateMessages((prev) => prev.slice(0, userIdx))
      // 直接用新文本发送（不依赖 inputText state）
      sendText(newText)
    },
    [selectedAgentId, streaming, currentMessages, updateMessages, sendText]
  )

  // ----- 切换 delegate 分组展开 -----
  const toggleDelegateGroup = useCallback(
    (msgId, subagentId) => {
      updateMessages((prev) =>
        prev.map((m) =>
          m.id === msgId
            ? {
                ...m,
                delegateGroups: (m.delegateGroups || []).map((g) =>
                  g.subagent_id === subagentId
                    ? { ...g, expanded: !g.expanded }
                    : g
                ),
              }
            : m
        )
      )
    },
    [updateMessages]
  )

  // ----- 过滤后的智能体列表 -----
  const filteredAgents = useMemo(() => {
    if (!searchQuery.trim()) return agentList
    const q = searchQuery.toLowerCase()
    return agentList.filter(
      (a) =>
        (a.name || '').toLowerCase().includes(q) ||
        (a.description || '').toLowerCase().includes(q)
    )
  }, [agentList, searchQuery])

  // ----- 分组 -----
  const pinnedAgents = filteredAgents
    .filter((a) => pinnedIds.includes(String(a.id)))
    .map((a) => ({ ...a, _pinned: true }))
  // 各智能体最近一次对话时间（取会话列表中最新的 updatedAt；未加载的读当前用户缓存）
  const lastActiveMap = useMemo(() => {
    const map = {}
    for (const a of agentList) {
      const key = String(a.id)
      const inMem = conversations[key]
      const list = Array.isArray(inMem) ? inMem : readLocalConversations(userScope, key)
      map[key] = list.reduce((acc, c) => Math.max(acc, c?.updatedAt || 0), 0)
    }
    return map
  }, [agentList, conversations, userScope])
  // 全部智能体：按最近对话时间倒序（最新对话的智能体放最上面，无对话的保持原顺序）
  const otherAgents = filteredAgents
    .filter((a) => !pinnedIds.includes(String(a.id)))
    .slice()
    .sort((a, b) => (lastActiveMap[String(b.id)] || 0) - (lastActiveMap[String(a.id)] || 0))

  const selectedAgent = agentList.find(
    (a) => String(a.id) === String(selectedAgentId)
  )

  // 注意：这里刻意不做“卸载时中止流式”——生成任务由全局后台管理器执行，
  // 离开页面 / 切换智能体后仍需继续生成，切回时可看到完整结果。

  return (
    <div className="flex h-full w-full overflow-hidden">
      {/* ===== 左侧边栏 ===== */}
      <ChatSidebar
        width={SIDEBAR_WIDTH}
        minWidth={SIDEBAR_MIN}
        agents={agentList}
        filteredAgents={filteredAgents}
        pinnedAgents={pinnedAgents}
        otherAgents={otherAgents}
        selectedAgentId={selectedAgentId}
        searchQuery={searchQuery}
        loading={loadingAgents}
        onSelect={selectAgent}
        onSearch={setSearchQuery}
        onTogglePin={togglePin}
        onNewConversation={newConversation}
        conversations={currentConversations}
        activeSid={activeSid}
        onSelectConversation={selectConversation}
        onDeleteConversations={deleteConversations}
        deleting={deleting}
        userScope={userScope}
        streamingAgentIds={streamingAgentIds}
        streamingSids={streamingSids}
        pinnedSids={pinnedSessionIds[selectedAgentId] || []}
        unreadSids={unreadSids[selectedAgentId] || []}
        onTogglePinSession={toggleSessionPin}
        onRenameConversation={renameSession}
        newSessionRequest={newSessionRequest}
      />

      {/* ===== 右侧主区域 ===== */}
      <ChatMain
        agent={selectedAgent}
        messages={currentMessages}
        streaming={streaming}
        inputText={inputText}
        onInputChange={setInputText}
        onSend={sendMessage}
        onStop={abortStream}
        onRegenerate={regenerateFromMsg}
        onDeleteMessage={deleteMessage}
        onEditResend={handleEditResend}
        onToggleDelegate={toggleDelegateGroup}
        onAnswerClarify={answerClarify}
        uploadedFiles={uploadedFiles}
        uploading={uploading}
        onFileUpload={handleFileUpload}
        onFileDelete={handleDeleteFile}
        onFileDownload={handleDownloadFile}
        overrides={currentOverride}
        updateOverrides={updateOverrides}
        llmConfigs={llmConfigs}
        onClearHistory={clearAllHistory}
        conversationKey={activeSid}
        onApprove={handleApprove}
        onReject={handleReject}
      />
    </div>
  )
}

// ============================================================================
// 左侧边栏：智能体导航区
// ============================================================================
function ChatSidebar({
  width,
  minWidth,
  agents,
  filteredAgents,
  pinnedAgents,
  otherAgents,
  selectedAgentId,
  searchQuery,
  loading,
  onSelect,
  onSearch,
  onTogglePin,
  onNewConversation,
  conversations = [],
  activeSid = '',
  onSelectConversation,
  onDeleteConversations,
  deleting = false,
  userScope = '',
  streamingAgentIds,
  streamingSids,
  pinnedSids = [],
  unreadSids = [],
  onTogglePinSession,
  onRenameConversation,
  newSessionRequest = null,
}) {
  // ----- 历史会话删除：选择模式 + 二次确认 -----
  const [selectMode, setSelectMode] = useState(false)
  const [selectedSids, setSelectedSids] = useState(() => new Set())
  // 二次确认对象：`one:<sid>` 或 `batch`；超时自动撤销，避免误触
  const [confirmKey, setConfirmKey] = useState('')
  const confirmTimerRef = useRef(null)
  // 会话列表：滚动加载 + 操作菜单 + 内联重命名
  const SESSION_BATCH = 20
  const [visibleNormalCount, setVisibleNormalCount] = useState(SESSION_BATCH)
  const [menuSid, setMenuSid] = useState('')
  const [editingSid, setEditingSid] = useState('')
  const [draftTitle, setDraftTitle] = useState('')
  const titleInputRef = useRef(null)
  // 回车/Esc 结束编辑时跳过随后的 blur 提交，避免重复保存或取消后又被保存
  const skipBlurRef = useRef(false)

  const pinnedSet = useMemo(() => new Set(pinnedSids), [pinnedSids])
  const unreadSet = useMemo(() => new Set(unreadSids), [unreadSids])
  const sortedConversations = useMemo(
    () => sortConversationsByPinned(conversations, pinnedSet),
    [conversations, pinnedSet]
  )
  const pinnedConversations = useMemo(
    () => sortedConversations.filter((conv) => pinnedSet.has(conv.sid)),
    [sortedConversations, pinnedSet]
  )
  const normalConversations = useMemo(
    () => sortedConversations.filter((conv) => !pinnedSet.has(conv.sid)),
    [sortedConversations, pinnedSet]
  )
  const visibleNormal = normalConversations.slice(0, visibleNormalCount)
  const hiddenCount = normalConversations.length - visibleNormal.length
  const unreadCount = unreadSet.size

  // 切换智能体：重置滚动加载与临时交互状态
  useEffect(() => {
    setVisibleNormalCount(SESSION_BATCH)
    setMenuSid('')
    setEditingSid('')
    setDraftTitle('')
  }, [selectedAgentId])

  // 新建会话后自动进入标题编辑态，支持直接自定义命名
  useEffect(() => {
    const sid = newSessionRequest?.sid
    if (!sid) return
    if (!conversations.some((conv) => conv?.sid === sid)) return
    setMenuSid('')
    setDraftTitle('')
    setEditingSid(sid)
    // 仅响应新的新建请求；无必要不因 conversations 变化重开编辑框
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newSessionRequest])

  useEffect(() => {
    if (!editingSid) return
    const el = titleInputRef.current
    if (el) {
      // 新建会话可能落在置顶项之后：先滚到可见区域再聚焦
      el.scrollIntoView({ block: 'nearest' })
      el.focus()
      el.select()
    }
  }, [editingSid])

  const finishRename = (commit) => {
    if (!editingSid) return
    skipBlurRef.current = true
    const sid = editingSid
    const value = draftTitle
    setEditingSid('')
    setDraftTitle('')
    if (commit) onRenameConversation?.(sid, value)
  }

  const handleListScroll = (event) => {
    if (hiddenCount <= 0) return
    const el = event.currentTarget
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 32) {
      setVisibleNormalCount((count) => count + SESSION_BATCH)
    }
  }

  const startRename = (conv) => {
    setMenuSid('')
    // 上一次 Enter/Esc 结束编辑时输入框被卸载、blur 不会触发，
    // 该标志可能停留在 true；此处复位，避免下一次失焦保存被跳过
    skipBlurRef.current = false
    setDraftTitle(conv.title || '')
    setEditingSid(conv.sid)
  }

  const clearConfirm = useCallback(() => {
    if (confirmTimerRef.current) {
      clearTimeout(confirmTimerRef.current)
      confirmTimerRef.current = null
    }
    setConfirmKey('')
  }, [])

  const armConfirm = useCallback((key) => {
    if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current)
    setConfirmKey(key)
    confirmTimerRef.current = setTimeout(() => {
      confirmTimerRef.current = null
      setConfirmKey('')
    }, 4000)
  }, [])

  useEffect(() => () => {
    if (confirmTimerRef.current) clearTimeout(confirmTimerRef.current)
  }, [])

  // 切换智能体 / 切换账号：退出选择模式，避免误删其它智能体或其它账号的会话
  useEffect(() => {
    setSelectMode(false)
    setSelectedSids(new Set())
    clearConfirm()
  }, [selectedAgentId, userScope, clearConfirm])

  // 列表刷新后剔除已不存在的选中项（删除/跨端同步都会触发）
  useEffect(() => {
    setSelectedSids((prev) => {
      if (prev.size === 0) return prev
      const valid = new Set(
        [...prev].filter((sid) => conversations.some((conv) => conv?.sid === sid))
      )
      return valid.size === prev.size ? prev : valid
    })
  }, [conversations])

  const toggleSelect = (sid) => {
    setSelectedSids((prev) => {
      const next = new Set(prev)
      if (next.has(sid)) next.delete(sid)
      else next.add(sid)
      return next
    })
  }

  const handleItemClick = (sid) => {
    if (selectMode) {
      toggleSelect(sid)
      return
    }
    onSelectConversation?.(sid)
  }

  // 单条删除：第一次点击进入确认态，4 秒内再次点击才真正删除
  const requestDeleteOne = (sid) => {
    if (deleting) return
    if (confirmKey !== `one:${sid}`) {
      armConfirm(`one:${sid}`)
      return
    }
    clearConfirm()
    onDeleteConversations?.([sid])
  }

  // 批量删除：同样二次确认。成功后由列表刷新剔除选中项；
  // 失败时保留选择状态，用户可直接重试（不提前清空选择）。
  const requestDeleteSelected = () => {
    const sids = [...selectedSids]
    if (sids.length === 0 || deleting) return
    if (confirmKey !== 'batch') {
      armConfirm('batch')
      return
    }
    clearConfirm()
    onDeleteConversations?.(sids)
  }

  // 单条会话渲染：置顶标记、未读点、时间戳、生成中状态、操作菜单与内联重命名
  const renderSessionRow = (conv) => {
    const active = conv.sid === activeSid
    const selected = selectedSids.has(conv.sid)
    const pinned = pinnedSet.has(conv.sid)
    const unread = unreadSet.has(conv.sid) && !active
    const streaming = streamingSids?.has(conv.sid)
    const confirming = confirmKey === `one:${conv.sid}`
    const editing = editingSid === conv.sid
    const messageCount = Array.isArray(conv.messages) ? conv.messages.length : 0

    return (
      <div
        key={conv.sid}
        className={`group relative flex flex-col rounded-lg border text-xs transition-all ${
          active
            ? 'border-primary/30 bg-primary/10 shadow-sm'
            : unread
              ? 'border-primary/15 bg-primary/[0.04] hover:border-border hover:bg-muted/70'
              : 'border-transparent hover:border-border hover:bg-muted/70'
        }`}
      >
        {active && (
          <span
            aria-hidden
            className="absolute bottom-1.5 left-0 top-1.5 w-[2px] rounded-full bg-primary"
          />
        )}
        <div className="flex min-w-0 items-center">
          {selectMode && (
            <button
              type="button"
              role="checkbox"
              aria-checked={selected}
              aria-label={selected ? '取消选择该对话' : '选择该对话'}
              onClick={() => toggleSelect(conv.sid)}
              className={`ml-2 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition ${
                selected
                  ? 'border-red-500 bg-red-500 text-white'
                  : 'border-border bg-card hover:border-red-400'
              }`}
            >
              {selected && <Check className="h-2.5 w-2.5" />}
            </button>
          )}
          <MessageSquare
            className={`ml-2 h-3.5 w-3.5 shrink-0 ${
              active ? 'text-primary' : unread ? 'text-primary/80' : 'text-muted-foreground'
            }`}
          />
          <div className="min-w-0 flex-1 py-1.5 pl-2 pr-1">
            {editing ? (
              <input
                ref={titleInputRef}
                value={draftTitle}
                maxLength={SESSION_TITLE_MAX}
                onChange={(e) => setDraftTitle(e.target.value)}
                onBlur={() => {
                  if (skipBlurRef.current) {
                    skipBlurRef.current = false
                    return
                  }
                  finishRename(true)
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    finishRename(true)
                  } else if (e.key === 'Escape') {
                    e.preventDefault()
                    finishRename(false)
                  }
                }}
                placeholder="输入会话标题（回车保存）"
                aria-label="会话标题"
                className="w-full rounded border border-primary/40 bg-card px-1.5 py-0.5 text-xs text-foreground outline-none ring-1 ring-primary/20 placeholder:text-muted-foreground"
              />
            ) : (
              <button
                type="button"
                onClick={() => handleItemClick(conv.sid)}
                title={formatConvTimeFull(conv.updatedAt)}
                aria-current={active ? 'true' : undefined}
                className="block w-full min-w-0 text-left"
              >
                <span className="flex min-w-0 items-center gap-1">
                  {pinned && (
                    <Pin
                      className="h-2.5 w-2.5 shrink-0 text-primary"
                      fill="currentColor"
                      aria-label="已置顶"
                    />
                  )}
                  <span
                    className={`truncate ${
                      active
                        ? 'font-semibold text-primary'
                        : unread
                          ? 'font-semibold text-foreground'
                          : 'text-foreground'
                    }`}
                  >
                    {conv.title || '新对话'}
                  </span>
                  {unread && (
                    <span
                      className="ml-auto h-1.5 w-1.5 shrink-0 rounded-full bg-primary"
                      aria-label="有新的回复"
                    />
                  )}
                </span>
                <span className="mt-0.5 flex items-center gap-1.5 text-[10px] text-muted-foreground">
                  <span className="tabular-nums">{formatConvTime(conv.updatedAt)}</span>
                  {messageCount > 0 && <span className="truncate">· {messageCount} 条</span>}
                  {streaming && (
                    <span className="inline-flex items-center gap-1 text-primary">
                      <Loader2 className="h-2.5 w-2.5 animate-spin" aria-hidden />
                      生成中
                    </span>
                  )}
                  {unread && !streaming && <span className="text-primary">未读</span>}
                </span>
              </button>
            )}
          </div>
          {!selectMode && (
            confirming ? (
              <button
                type="button"
                onClick={() => requestDeleteOne(conv.sid)}
                disabled={deleting}
                title="再次点击确认删除"
                className="mr-1 shrink-0 rounded-md bg-red-500/15 px-1.5 py-1 text-[10px] font-medium text-red-500 transition hover:bg-red-500/25 disabled:cursor-not-allowed disabled:opacity-40"
              >
                确认删除
              </button>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setMenuSid(menuSid === conv.sid ? '' : conv.sid)
                  clearConfirm()
                }}
                title="更多操作"
                aria-label="更多操作"
                aria-expanded={menuSid === conv.sid}
                className={`mr-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition hover:bg-background hover:text-foreground ${
                  menuSid === conv.sid
                    ? 'bg-background opacity-100'
                    : 'opacity-60 focus-visible:opacity-100 group-hover:opacity-100'
                }`}
              >
                <MoreHorizontal className="h-3.5 w-3.5" />
              </button>
            )
          )}
        </div>
        {menuSid === conv.sid && !selectMode && (
          <div className="animate-menu-in flex items-center gap-1 border-t border-border/60 px-2 py-1">
            <button
              type="button"
              onClick={() => startRename(conv)}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[10px] text-muted-foreground transition hover:bg-background hover:text-foreground"
            >
              <Pencil className="h-3 w-3" />
              重命名
            </button>
            <button
              type="button"
              onClick={() => {
                setMenuSid('')
                onTogglePinSession?.(conv.sid)
              }}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[10px] text-muted-foreground transition hover:bg-background hover:text-foreground"
            >
              {pinned ? <PinOff className="h-3 w-3" /> : <Pin className="h-3 w-3" />}
              {pinned ? '取消置顶' : '置顶'}
            </button>
            <button
              type="button"
              onClick={() => {
                setMenuSid('')
                requestDeleteOne(conv.sid)
              }}
              disabled={deleting}
              className="ml-auto inline-flex items-center gap-1 rounded-md px-1.5 py-1 text-[10px] text-red-500 transition hover:bg-red-500/10 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Trash2 className="h-3 w-3" />
              删除
            </button>
          </div>
        )}
      </div>
    )
  }

  return (
    <aside
      className="flex shrink-0 flex-col border-r border-border bg-background"
      style={{ width: `${width}px`, minWidth: `${minWidth}px`, maxWidth: '46vw' }}
    >
      {/* 顶部功能区 */}
      <div className="shrink-0 p-3">
        <button
          type="button"
          onClick={onNewConversation}
          title="新建会话（创建后可直接输入自定义标题）"
          className="mb-2 inline-flex w-full items-center justify-center gap-1.5 whitespace-nowrap rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground shadow-sm transition hover:opacity-90 hover:shadow-[0_0_16px_oklch(var(--primary)/0.35)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <Sparkles className="h-4 w-4" />
          新建会话
        </button>
        <input
          type="text"
          value={searchQuery}
          onChange={(e) => onSearch(e.target.value)}
          placeholder="搜索智能体…"
          className="w-full rounded-md border border-transparent bg-muted px-3 py-1.5 text-xs text-foreground outline-none transition placeholder:text-muted-foreground hover:border-border focus:border-primary/40 focus:bg-card focus:ring-1 focus:ring-primary/25"
        />
      </div>

      {/* 智能体列表区 */}
      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        {/* 加载态：骨架流光模拟智能体条目高度 */}
        {loading && (
          <div className="flex flex-col gap-2 px-1 py-2">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-4/5" />
          </div>
        )}

        {/* 空态：统一 EmptyState 风格（图标 + 标题 + 引导文案） */}
        {!loading && filteredAgents.length === 0 && (
          <EmptyState
            title={searchQuery ? '未找到匹配的智能体' : '暂无已发布的智能体'}
            description={searchQuery ? '尝试更换关键词搜索' : '请先在智能体工作室创建并发布'}
            className="py-8"
          />
        )}

        {/* 已置顶分组 */}
        {pinnedAgents.length > 0 && (
          <AgentGroup
            title="已置顶"
            agents={pinnedAgents}
            selectedAgentId={selectedAgentId}
            onSelect={onSelect}
            onTogglePin={onTogglePin}
            streamingAgentIds={streamingAgentIds}
            defaultExpanded
          />
        )}

        {/* 全部智能体分组：按最近对话时间排序，最新对话的智能体在最上面 */}
        {otherAgents.length > 0 && (
          <AgentGroup
            title="全部智能体"
            agents={otherAgents}
            selectedAgentId={selectedAgentId}
            onSelect={onSelect}
            onTogglePin={onTogglePin}
            streamingAgentIds={streamingAgentIds}
            defaultExpanded
          />
        )}
      </div>

      {/* 当前智能体的对话历史：每条对应一个独立会话，点击可切回查看。
          「新建会话」支持直接自定义标题；单条操作菜单含重命名/置顶/删除，
          删除仍保留二次确认（与工具栏的「清空历史」是两个独立操作）。 */}
      {selectedAgentId && (
        <div className="flex min-h-0 shrink-0 flex-col border-t border-border">
          <div className="flex items-center gap-1.5 px-3 py-2 text-xs font-semibold tracking-wider text-muted-foreground">
            <span className="uppercase">对话历史</span>
            <span className="rounded-full bg-secondary px-1.5 py-0.5 text-[10px] tabular-nums">
              {conversations.length}
            </span>
            {unreadCount > 0 && (
              <span className="rounded-full bg-primary/15 px-1.5 py-0.5 text-[10px] font-medium text-primary">
                {unreadCount} 未读
              </span>
            )}
            {conversations.length > 0 && (
              <div className="ml-auto flex items-center gap-1 normal-case tracking-normal">
                {selectMode ? (
                  <>
                    <button
                      type="button"
                      onClick={requestDeleteSelected}
                      disabled={selectedSids.size === 0 || deleting}
                      title={confirmKey === 'batch' ? '再次点击确认删除' : '删除所选对话'}
                      className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium transition ${
                        selectedSids.size === 0 || deleting
                          ? 'cursor-not-allowed text-muted-foreground/40'
                          : confirmKey === 'batch'
                            ? 'bg-red-500/15 text-red-500'
                            : 'text-red-500 hover:bg-red-500/10'
                      }`}
                    >
                      {deleting
                        ? '删除中…'
                        : confirmKey === 'batch'
                          ? `确认删除 ${selectedSids.size} 条`
                          : `删除所选${selectedSids.size ? ` (${selectedSids.size})` : ''}`}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectMode(false)
                        setSelectedSids(new Set())
                        clearConfirm()
                      }}
                      className="rounded-md px-1 py-0.5 text-[10px] text-muted-foreground transition hover:bg-muted"
                    >
                      取消
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={() => {
                      setSelectMode(true)
                      clearConfirm()
                      setMenuSid('')
                    }}
                    title="选择要删除的历史对话"
                    className="rounded-md px-1.5 py-0.5 text-[10px] text-muted-foreground transition hover:bg-muted hover:text-foreground"
                  >
                    选择
                  </button>
                )}
              </div>
            )}
          </div>
          <div
            onScroll={handleListScroll}
            className="flex max-h-[42vh] flex-col gap-1 overflow-y-auto px-1.5 pb-2"
          >
            {conversations.length === 0 && (
              <div className="px-2 py-2 text-xs text-muted-foreground">暂无历史对话</div>
            )}
            {pinnedConversations.map(renderSessionRow)}
            {pinnedConversations.length > 0 && normalConversations.length > 0 && (
              <div className="mt-1 flex items-center gap-2 px-2 text-[10px] uppercase tracking-wider text-muted-foreground/70">
                <span>其他会话</span>
                <span className="h-px flex-1 bg-border" />
              </div>
            )}
            {visibleNormal.map(renderSessionRow)}
            {hiddenCount > 0 && (
              <button
                type="button"
                onClick={() => setVisibleNormalCount((count) => count + SESSION_BATCH)}
                className="mt-1 rounded-md py-1.5 text-[10px] text-muted-foreground transition hover:bg-muted hover:text-foreground"
              >
                加载更多（剩余 {hiddenCount} 条）
              </button>
            )}
          </div>
        </div>
      )}

      {/* 底部入口 */}
      <div className="shrink-0 border-t border-border p-2">
        <a
          href="/studio"
          className="flex items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-muted-foreground"
        >
          <Settings className="h-4 w-4" />
          <span>管理智能体</span>
        </a>
      </div>
    </aside>
  )
}

// 可折叠的智能体分组
function AgentGroup({
  title,
  agents,
  selectedAgentId,
  onSelect,
  onTogglePin,
  streamingAgentIds,
  defaultExpanded = true,
}) {
  const [expanded, setExpanded] = useState(defaultExpanded)
  return (
    <div className="mb-2">
      <button
        type="button"
        onClick={() => setExpanded((e) => !e)}
        className="flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-semibold uppercase tracking-wider text-muted-foreground transition hover:text-muted-foreground"
      >
        <span className="text-[9px]">{expanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}</span>
        <span>{title}</span>
        <span className="ml-auto whitespace-nowrap rounded bg-secondary px-1.5 py-0.5 text-[10px] tabular-nums text-muted-foreground">
          {agents.length}
        </span>
      </button>
      {expanded && (
        <div className="mt-0.5 flex flex-col gap-0.5">
          {agents.map((agent) => (
            <AgentItem
              key={agent.id}
              agent={agent}
              selected={String(agent.id) === String(selectedAgentId)}
              streaming={streamingAgentIds?.has(String(agent.id))}
              onSelect={onSelect}
              onTogglePin={onTogglePin}
            />
          ))}
        </div>
      )}
    </div>
  )
}

// 单个智能体条目（仅头像 + 名称，不展示描述）
function AgentItem({ agent, selected, streaming, onSelect, onTogglePin }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const name = agent.name || `智能体 ${agent.id}`
  const avatar = agent.avatar
  const isPinned = agent._pinned

  return (
    <div
      className={`group relative flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 transition-colors ${
        selected
          ? 'nav-indicator bg-primary/10 font-medium text-primary ring-1 ring-primary/25'
          : 'text-foreground hover:bg-muted'
      }`}
      onClick={() => onSelect(agent.id)}
    >
      {/* 头像：选中态加主色描边，与激活底色呼应 */}
      <div
        className={`flex h-8 w-8 shrink-0 items-center justify-center overflow-hidden rounded-full bg-secondary text-sm transition ${
          selected ? 'ring-1 ring-primary/25' : ''
        }`}
      >
        {avatar ? (
          <img src={avatar} alt={name} className="h-full w-full object-cover" />
        ) : (
          <span className={`font-semibold transition-colors ${selected ? 'text-primary' : 'text-muted-foreground'}`}>
            {name.charAt(0).toUpperCase()}
          </span>
        )}
      </div>
      {/* 名称 */}
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5">
          <span className="truncate text-sm font-medium" title={name}>{name}</span>
          {streaming && (
            <span
              className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-primary"
              title="正在后台生成回复"
              aria-label="正在后台生成回复"
            />
          )}
        </div>
      </div>
      {/* 右键菜单触发 */}
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation()
          setMenuOpen((o) => !o)
        }}
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded text-muted-foreground opacity-0 transition hover:bg-muted hover:text-foreground group-hover:opacity-100"
        title="更多操作"
      >
        ⋯
      </button>
      {menuOpen && (
        <>
          <div
            className="fixed inset-0 z-40"
            onClick={(e) => {
              e.stopPropagation()
              setMenuOpen(false)
            }}
          />
          <div className="absolute right-2 top-8 z-50 w-28 overflow-hidden rounded-lg border border-border bg-popover py-1 shadow-xl">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                onTogglePin(agent.id)
                setMenuOpen(false)
              }}
              className="flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-muted-foreground transition hover:bg-muted"
            >
              {isPinned ? <Pin className="h-4 w-4" /> : <MapPin className="h-4 w-4" />}
              <span>{isPinned ? '取消置顶' : '置顶'}</span>
            </button>
          </div>
        </>
      )}
    </div>
  )
}

// ============================================================================
// 右侧主区域：对话功能区
// ============================================================================
function ChatMain({
  agent,
  messages,
  streaming,
  inputText,
  onInputChange,
  onSend,
  onStop,
  onRegenerate,
  onDeleteMessage,
  onEditResend,
  onToggleDelegate,
  onAnswerClarify,
  uploadedFiles,
  uploading,
  onFileUpload,
  onFileDelete,
  onFileDownload,
  overrides,
  updateOverrides,
  llmConfigs,
  onClearHistory,
  conversationKey = '',
  onApprove,
  onReject,
}) {
  const messagesEndRef = useRef(null)
  const scrollContainerRef = useRef(null)
  // 首次进入 / 切换会话 / 历史加载完成时用瞬时滚动（直接定位到最新消息），
  // 新消息到达用平滑滚动。解决"从其他页面进入对话停在顶部要手动下拉"的问题。
  const instantScrollRef = useRef(true)
  const prevAgentIdRef = useRef(agent?.id)
  const prevConversationKeyRef = useRef(conversationKey)
  const prevMsgLenRef = useRef(0)
  // 记录"用户是否在底部附近"——用户上滑阅读历史时,新消息到达不强制拉回,
  // 仅在用户已在底部附近时自动跟随。底部阈值 80px,容许小波动不算"离开底部"。
  const isNearBottomRef = useRef(true)
  // System Prompt 编辑器显隐（本地状态，切换智能体时重置为 false）
  const [showSystemPrompt, setShowSystemPrompt] = useState(false)
  // 空态（无消息）：输入卡片垂直居中展示；提早日计算供下方 effect 依赖
  const showWelcome = messages.length === 0

  const scrollToBottom = useCallback((instant = false) => {
    const container = scrollContainerRef.current
    if (!container) return
    // 直接操作滚动容器（比 scrollIntoView 更可靠，不依赖末尾元素渲染状态）
    container.scrollTo({
      top: container.scrollHeight,
      behavior: instant ? 'auto' : 'smooth',
    })
  }, [])

  // 监听滚动位置:更新 isNearBottomRef
  // 阈值 80px:用户在底部附近视为"跟随中",新消息自动滚;
  // 用户主动上滑超过 80px 视为"阅读历史",不强制打断
  // 依赖 showWelcome:空态与非空态切换时滚动容器重新挂载,需重新绑定监听
  useEffect(() => {
    const container = scrollContainerRef.current
    if (!container) return
    const handler = () => {
      const { scrollTop, scrollHeight, clientHeight } = container
      const distanceToBottom = scrollHeight - scrollTop - clientHeight
      isNearBottomRef.current = distanceToBottom <= 80
    }
    container.addEventListener('scroll', handler, { passive: true })
    return () => container.removeEventListener('scroll', handler)
  }, [showWelcome])

  // 切换智能体时：标记瞬时滚动并主动触发（切换会话时 messages 引用可能不变，
  // 单靠 messages useEffect 不会触发，必须在此主动滚一次）
  // 同时收起 System Prompt 编辑器（避免上一位智能体的编辑器残留显示）
  useEffect(() => {
    if (agent?.id !== prevAgentIdRef.current) {
      prevAgentIdRef.current = agent?.id
      instantScrollRef.current = true
      isNearBottomRef.current = true  // 切换会话重置为跟随态
      setShowSystemPrompt(false)     // 收起 System Prompt 编辑器
      // 双 rAF 确保新会话消息渲染完成后再瞬时定位
      requestAnimationFrame(() => requestAnimationFrame(() => scrollToBottom(true)))
    }
  }, [agent?.id, scrollToBottom])

  // 同一智能体内切换会话：重置为跟随态并瞬时定位到该会话最新消息
  useEffect(() => {
    if (!conversationKey || conversationKey === prevConversationKeyRef.current) return
    prevConversationKeyRef.current = conversationKey
    instantScrollRef.current = true
    isNearBottomRef.current = true
    requestAnimationFrame(() => requestAnimationFrame(() => scrollToBottom(true)))
  }, [conversationKey, scrollToBottom])

  // 组件挂载时：标记需要瞬时滚动
  // 解决"从其他页面切回对话页"场景：ChatPage 重新挂载时会话列表从 localStorage 异步加载，
  // messages 从 [] 变为非空时需要强制滚动到底部
  useEffect(() => {
    instantScrollRef.current = true
  }, [])

  // messages 变化时滚动到底部
  useEffect(() => {
    const curLen = messages.length
    const prevLen = prevMsgLenRef.current
    // 历史"空→非空"（首次加载历史 / 进入对话页历史加载完成）也视为瞬时滚动场景，
    // 避免首次进入时 messages 先为 [] 把 instantScrollRef 提前耗尽，历史加载完只能平滑滚动
    const loadedFromEmpty = prevLen === 0 && curLen > 0
    // 新消息到达(条数增加):用户发了新消息或助手开始回复,强制跟随
    const newMessageArrived = curLen > prevLen
    prevMsgLenRef.current = curLen

    // 强制滚动的场景:瞬时标记 / 首次加载 / 新消息到达(用户主动发消息应立即跟随)
    const forceScroll = instantScrollRef.current || loadedFromEmpty || newMessageArrived
    if (forceScroll) {
      // 瞬时定位：用双 rAF 等 DOM 完全渲染完成（含 markdown/代码高亮）后再滚动
      // 单 rAF 不足以等完大量历史消息的渲染，scrollHeight 可能还是旧值导致定位不准
      // 再加 120ms 兜底：markdown 代码高亮/图片加载可能比双 rAF 更晚完成
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          scrollToBottom(true)
          // 兜底：部分场景（如代码高亮异步渲染）双 rAF 后高度仍变化，再滚一次确保到位
          setTimeout(() => scrollToBottom(true), 120)
          instantScrollRef.current = false
        })
      )
    } else if (isNearBottomRef.current) {
      // 流式 token 更新(条数不变,仅内容增长):仅在用户已在底部附近时跟随
      // 用瞬时滚动避免平滑滚动被 60ms 的频繁 token 打断导致卡顿
      requestAnimationFrame(() => scrollToBottom(true))
    }
    // 用户不在底部附近且无新消息:不打断阅读,不滚动
  }, [messages, scrollToBottom])

  // 最后一条用户消息下标：一次遍历得出，避免渲染时逐条 slice+some 形成 O(n²)
  const lastUserIndex = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i]?.role === 'user') return i
    }
    return -1
  }, [messages])

  // 没有选中智能体：EmptyState 风格空态 + 科技网格背景装饰（仅样式）
  if (!agent) {
    return (
      <div className="flex min-w-0 flex-1 items-center justify-center bg-card bg-tech-grid">
        <EmptyState
          icon={MessageSquare}
          title="请选择一个智能体"
          description="从左侧选择智能体开始对话"
        />
      </div>
    )
  }

  const name = agent.name || `智能体 ${agent.id}`
  const suggestedQuestions = agent.suggested_questions || []

  // 输入卡片（空态与非空态共用同一组件与交互，仅展示位置不同）：
  // 卡片底部右侧集成模型选择下拉（自 ChatToolbar 迁入，数据流不变）
  const inputEl = (
    <ChatInput
      value={inputText}
      onChange={onInputChange}
      onSend={onSend}
      onStop={onStop}
      streaming={streaming}
      agentName={name}
      resetKey={`${agent.id}:${conversationKey}`}
      uploadedFiles={uploadedFiles}
      uploading={uploading}
      onFileUpload={onFileUpload}
      onFileDelete={onFileDelete}
      onFileDownload={onFileDownload}
      modelValue={overrides?.model_config_id ?? null}
      onModelChange={(id) =>
        updateOverrides((prev) => ({ ...prev, model_config_id: id }))
      }
      llmConfigs={llmConfigs}
      agentDefaultModelId={agent.model_config_id ?? null}
    />
  )

  return (
    <div className="flex min-w-0 flex-1 flex-col bg-card">
      {/* 顶部工具栏：智能体信息 + 参数 + System Prompt + 清空 */}
      <ChatToolbar
        agent={agent}
        streaming={streaming}
        overrides={overrides}
        updateOverrides={updateOverrides}
        llmConfigs={llmConfigs}
        onClearHistory={onClearHistory}
        onToggleSystemPrompt={() => setShowSystemPrompt((v) => !v)}
        showSystemPrompt={showSystemPrompt}
      />

      {/* System Prompt 折叠编辑区（仅展开时显示） */}
      {(showSystemPrompt || (overrides?.system_prompt && overrides.system_prompt.trim())) && (
        <SystemPromptEditor
          value={overrides?.system_prompt || ''}
          onChange={(text) =>
            updateOverrides((prev) => ({ ...prev, system_prompt: text }))
          }
          agentDefaultPrompt={agent.system_prompt || ''}
        />
      )}

      {showWelcome ? (
        // 空态：品牌标题 + 垂直居中的输入卡片 + 快捷操作 chips（仅样式）
        <div className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-y-auto bg-tech-grid px-6 py-8">
          <div className="mb-6 flex flex-col items-center text-center">
            <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-secondary text-2xl ring-1 ring-primary/25">
              {agent.avatar ? (
                <img src={agent.avatar} alt={name} className="h-full w-full rounded-2xl object-cover" />
              ) : (
                <span className="font-bold text-foreground">
                  {name.charAt(0).toUpperCase()}
                </span>
              )}
            </div>
            <h2 className="text-gradient-primary mb-2 text-2xl font-bold tracking-tight">{name}</h2>
            <p className="max-w-md text-sm leading-relaxed text-muted-foreground">
              {agent.description ||
                `你可以向我提问相关问题，我会结合工具与上下文为你解答。`}
            </p>
          </div>
          <div className="w-full max-w-3xl">{inputEl}</div>
          {suggestedQuestions.length > 0 && (
            <div className="mt-4 flex max-w-3xl flex-wrap justify-center gap-2">
              {suggestedQuestions.slice(0, 6).map((q, i) => (
                <span
                  key={i}
                  className="cursor-default truncate rounded-full border border-border bg-card px-3 py-1.5 text-xs text-muted-foreground transition hover:bg-muted"
                  title={q}
                >
                  {q}
                </span>
              ))}
            </div>
          )}
        </div>
      ) : (
        <>
          {/* 对话内容区（限宽居中，与输入卡片同宽） */}
          <div
            ref={scrollContainerRef}
            className="min-h-0 flex-1 overflow-y-auto bg-background scroll-smooth"
          >
            <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-4 py-6 sm:gap-6 sm:px-6 sm:py-8">
              {messages.map((msg, index) => {
                // 仅最后一条用户消息展示发送状态，历史消息无需重复提示
                const isLastUser = msg.role === 'user' && index === lastUserIndex
                let sendState = ''
                if (isLastUser) {
                  const next = messages[index + 1]
                  if (!next) sendState = streaming ? 'sending' : 'sent'
                  else if (next.status === 'error') sendState = 'failed'
                  else if (next.status === 'streaming') sendState = 'sending'
                  else sendState = 'sent'
                }
                return (
                  <MessageBubble
                    key={msg.id}
                    msg={msg}
                    sendState={sendState}
                    onRegenerate={onRegenerate}
                    onDelete={() => onDeleteMessage(msg.id)}
                    onEdit={(newText) => onEditResend(msg.id, newText)}
                    onToggleDelegate={(sid) => onToggleDelegate(msg.id, sid)}
                    onAnswerClarify={(clarifyIndex, choice) =>
                      onAnswerClarify(msg.id, clarifyIndex, choice)
                    }
                    onApprove={onApprove}
                    onReject={onReject}
                    isLast={msg.id === messages[messages.length - 1]?.id}
                  />
                )
              })}
              <div ref={messagesEndRef} />
            </div>
          </div>

          {/* 底部输入区 */}
          {inputEl}
        </>
      )}
    </div>
  )
}

// ============================================================================
// 消息气泡
// ============================================================================
function MessageBubble({ msg, onRegenerate, onDelete, onEdit, onToggleDelegate, onAnswerClarify, isLast, sendState = '', onApprove, onReject }) {
  const isUser = msg.role === 'user'
  // 用户消息可能带有「文件注入前缀」（历史缓存/服务端），展示时还原为原始输入
  const visibleContent = isUser ? stripFileWrapper(msg.content) : msg.content
  const [copied, setCopied] = useState(false)
  const [processOpen, setProcessOpen] = useState(false)
  // 用户消息编辑态
  const [editing, setEditing] = useState(false)

  // ===== 高危工具审批：从工具调用结果里找 pending_approval =====
  const pendingApproval = useMemo(() => {
    for (const tc of msg.toolCalls || []) {
      if (!tc || tc.result == null) continue
      try {
        const o = typeof tc.result === 'string' ? JSON.parse(tc.result) : tc.result
        if (o && o.status === 'pending_approval') return o
      } catch { /* 非 JSON 结果跳过 */ }
    }
    return null
  }, [msg.toolCalls])

  // ===== 正文文件名点击下载（generate_document 产物 + file 事件文件） =====
  // msg 引用在两次更新之间保持稳定 → fileLinks 引用稳定，避免输入重渲染时
  // MarkdownRenderer 全量重解析；消息更新（工具结果到达等）产生新引用自动重算
  const docFileLinks = useMemo(() => {
    const files = collectDocFiles(msg.toolCalls)
    for (const f of msg.files || []) {
      if (
        f && f.file_id != null && f.file_name &&
        !files.some((x) => String(x.file_id) === String(f.file_id))
      ) {
        files.push({ file_id: f.file_id, file_name: f.file_name })
      }
    }
    return files
  }, [msg])

  const handleDownloadDocFile = useCallback(async (file) => {
    if (!file || file.file_id == null) return
    try {
      await agentFilesApi.download(file.file_id, file.file_name)
    } catch (err) {
      toast.error(`下载失败：${err.message || err}`)
    }
  }, [])

  const handleCopy = () => {
    navigator.clipboard.writeText(visibleContent || '').then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    })
  }

  return (
    <div
      className={`group flex gap-2.5 ${isUser ? 'justify-end' : 'justify-start'} ${
        isLast ? 'animate-msg-enter' : ''
      }`}
    >
      {/* AI 头像：与用户消息形成明确的左右视觉分区 */}
      {!isUser && (
        <div className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary ring-1 ring-primary/20">
          <Sparkles className="h-3.5 w-3.5" aria-hidden />
        </div>
      )}
      {/* 消息体（用户消息：右侧主色气泡；AI 消息：左侧卡片式气泡，层次分明） */}
      <div
        className={`flex min-w-0 flex-col ${
          isUser ? 'max-w-[80%] items-end' : 'min-w-0 flex-1 items-start'
        }`}
      >
          {/* 气泡（用户消息编辑态时切换为 MessageEditor） */}
          {isUser && editing ? (
            <MessageEditor
              value={visibleContent || ''}
              onSave={(newText) => {
                setEditing(false)
                onEdit?.(newText)
              }}
              onCancel={() => setEditing(false)}
            />
          ) : (
            <div
              className={`px-4 py-2.5 text-sm leading-relaxed shadow-sm ${
                isUser
                  ? 'rounded-2xl rounded-br-md bg-primary text-primary-foreground'
                  : msg.status === 'error'
                    ? 'w-full rounded-2xl rounded-tl-md border border-destructive/40 bg-destructive/10 text-destructive'
                    : 'w-full rounded-2xl rounded-tl-md border border-border bg-card text-foreground'
              }`}
            >
              {/* 生成状态：让用户明确知道消息处于“思考/生成”阶段，而不是无响应 */}
              {!isUser && msg.status === 'streaming' && (
                <div className="mb-2 inline-flex items-center gap-1.5 rounded-full bg-primary/10 px-2 py-0.5 text-[10px] font-medium text-primary">
                  <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-primary" aria-hidden />
                  {msg.content ? '正在生成回复…' : '正在思考…'}
                </div>
              )}
              {/* 流式光标 */}
              {msg.status === 'streaming' && !msg.content ? (
                <span className="inline-flex gap-1">
                  <span className="h-2 w-2 animate-bounce rounded-full bg-primary/60 [animation-delay:-0.3s]" />
                  <span className="h-2 w-2 animate-bounce rounded-full bg-primary/60 [animation-delay:-0.15s]" />
                  <span className="h-2 w-2 animate-bounce rounded-full bg-primary/60" />
                </span>
              ) : (
                <div className="break-words">
                  {isUser ? (
                    <div className="whitespace-pre-wrap">{visibleContent || '已上传文件'}</div>
                  ) : msg.status === 'streaming' ? (
                    <div className="whitespace-pre-wrap">{msg.content}</div>
                  ) : (
                    <MarkdownRenderer
                      content={msg.content}
                      fileLinks={docFileLinks}
                      onDownloadFile={handleDownloadDocFile}
                    />
                  )}
                  {msg.status === 'streaming' && (
                    <span className="ml-0.5 inline-block h-4 w-0.5 animate-pulse bg-primary align-middle" />
                  )}
                </div>
              )}
            </div>
          )}

          {/* 澄清选项卡片（clarify 提问：点击选项即作为用户回答发送下一轮） */}
          {!isUser && msg.clarifies && msg.clarifies.length > 0 && (
            <div className="mt-1.5 flex w-full flex-col gap-1.5">
              {msg.clarifies.map((c, i) => (
                <ClarifyCard
                  key={i}
                  clarify={c}
                  disabled={msg.status === 'streaming'}
                  onPick={(choice) => onAnswerClarify?.(i, choice)}
                />
              ))}
            </div>
          )}

          {/* 高危工具审批卡片（需要用户在对话中确认/拒绝） */}
          {!isUser && pendingApproval && (
            <div className="mt-1.5 w-full rounded-lg border border-warning/40 bg-warning/5 p-3">
              <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                <ShieldAlert className="h-4 w-4 text-warning" />
                高危操作待审批
              </div>
              <div className="mt-1.5 text-xs text-muted-foreground">
                工具：<span className="font-mono text-foreground">{pendingApproval.tool || '-'}</span>
                {pendingApproval.danger_level ? (
                  <span className="ml-2">危险等级：<span className="font-medium text-warning">{pendingApproval.danger_level}</span></span>
                ) : null}
              </div>
              {pendingApproval.arguments && Object.keys(pendingApproval.arguments).length > 0 && (
                <pre className="mt-1.5 max-h-32 overflow-auto rounded bg-muted p-2 text-[11px] leading-relaxed text-foreground">
                  {JSON.stringify(pendingApproval.arguments, null, 2)}
                </pre>
              )}
              <p className="mt-1.5 text-xs text-muted-foreground">{pendingApproval.message || '该操作需要您确认后才会执行'}</p>
              <div className="mt-2 flex gap-2">
                <button
                  type="button"
                  onClick={() => onApprove?.(pendingApproval)}
                  disabled={msg.status === 'streaming'}
                  className="btn-primary btn-sm"
                >
                  <Check className="h-3.5 w-3.5" /> 确认执行
                </button>
                <button
                  type="button"
                  onClick={() => onReject?.(pendingApproval)}
                  disabled={msg.status === 'streaming'}
                  className="btn-secondary btn-sm"
                >
                  <X className="h-3.5 w-3.5" /> 拒绝
                </button>
              </div>
            </div>
          )}

          {/* 生成的文件（AI 消息，点击下载） */}
          {!isUser && msg.files && msg.files.length > 0 && (
            <div className="mt-1.5 flex flex-col gap-1">
              {msg.files.map((f) => (
                <button
                  key={f.file_id}
                  type="button"
                  onClick={async () => {
                    try {
                      await agentFilesApi.download(f.file_id, f.file_name)
                    } catch (err) {
                      toast.error(`下载失败：${err.message || err}`)
                    }
                  }}
                  className="flex w-fit max-w-full items-center gap-2 whitespace-nowrap rounded-lg border border-border bg-card px-3 py-1.5 text-xs text-foreground transition hover:border-primary/40 hover:bg-accent"
                  title={`下载 ${f.file_name}`}
                >
                  <Download className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  <span className="min-w-0 truncate">{f.file_name}</span>
                  {f.rows != null && (
                    <span className="shrink-0 text-[10px] text-muted-foreground">{f.rows} 行</span>
                  )}
                </button>
              ))}
            </div>
          )}

          {/* 思考过程折叠区（仅 AI 消息有 thinking 时显示）——左侧主色竖线 + 缩进，
              与正文/执行过程形成视觉分区 */}
          {!isUser && msg.thinking && (
            <div className="mt-1.5 w-full border-l-2 border-primary/30 pl-3">
              <ThinkingPanel thinking={msg.thinking} streaming={msg.status === 'streaming'} />
            </div>
          )}

          {/* 执行过程面板（工具链路 + 引擎状态日志合并为紧凑面板：默认折叠、
              折叠头横向展示步骤 chips 与状态圆点，展开显示每步详情，仅 AI 消息） */}
          {!isUser &&
            ((msg.toolCalls && msg.toolCalls.length > 0) ||
              (msg.statusMsgs && msg.statusMsgs.length > 0)) && (
              <div className="mt-2 w-full">
                {/* 折叠头：标题 + 横向步骤 chips */}
                <button
                  type="button"
                  onClick={() => setProcessOpen((v) => !v)}
                  className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-left transition hover:bg-muted"
                >
                  <ChevronRight
                    className={`h-3 w-3 shrink-0 text-muted-foreground transition-transform ${processOpen ? 'rotate-90' : ''}`}
                  />
                  <ScrollText className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                  <span className="shrink-0 text-xs text-muted-foreground">执行过程</span>
                  <span className="shrink-0 whitespace-nowrap text-[10px] tabular-nums text-muted-foreground">
                    ({(msg.toolCalls?.length || 0) + (msg.statusMsgs?.length || 0)})
                  </span>
                  {/* 横向步骤 chips：状态圆点（运行中/成功/失败）+ 工具名 */}
                  <span className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden">
                    {(msg.toolCalls || []).map((tc, i) => (
                      <span
                        key={tc.call_id || `${tc.name}-${i}`}
                        className="inline-flex shrink-0 items-center gap-1 rounded-full bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground"
                        title={tc.name}
                      >
                        <span
                          className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                            tc.status === 'running'
                              ? 'dot-pulse bg-primary'
                              : tc.message &&
                                (tc.message.includes('错误') || tc.message.includes('error'))
                              ? 'bg-destructive'
                              : 'bg-success'
                          }`}
                        />
                        <span className="max-w-[10rem] truncate font-mono">{tc.name}</span>
                      </span>
                    ))}
                  </span>
                </button>
                {/* 展开内容：工具时间线（含每步「详情」）+ 状态/日志（圆角浅灰底） */}
                {processOpen && (
                  <div className="mt-1 rounded-lg bg-muted p-2.5">
                    {msg.toolCalls && msg.toolCalls.length > 0 && (
                      <ToolTimeline toolCalls={msg.toolCalls} embedded />
                    )}
                    {msg.statusMsgs && msg.statusMsgs.length > 0 && (
                      <div
                        className={`max-h-40 overflow-y-auto text-xs leading-relaxed text-muted-foreground whitespace-pre-wrap break-words ${
                          msg.toolCalls && msg.toolCalls.length > 0
                            ? 'mt-1.5 border-t border-border pt-1.5'
                            : ''
                        }`}
                      >
                        {msg.statusMsgs.map((s, i) => (
                          <div key={i} className="py-0.5">{s}</div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

          {/* 子代理委派事件折叠区 */}
          {!isUser && msg.delegateGroups && msg.delegateGroups.length > 0 && (
            <div className="mt-1.5 flex flex-col gap-1">
              {msg.delegateGroups.map((g) => (
                <DelegateGroupMini
                  key={g.subagent_id}
                  group={g}
                  onToggle={() => onToggleDelegate(g.subagent_id)}
                />
              ))}
            </div>
          )}

          {/* 操作按钮（用户消息：复制/编辑/删除；AI 消息：复制/重新生成/删除） */}
          {msg.status !== 'streaming' && !editing && (
            <div
              className={`mt-1 flex items-center gap-2 opacity-0 transition group-hover:opacity-100 ${
                isUser ? 'justify-end' : 'justify-start'
              }`}
            >
              <button
                type="button"
                onClick={handleCopy}
                className="whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] text-muted-foreground transition hover:bg-muted hover:text-muted-foreground"
                title="复制"
              >
                {copied ? <span className="inline-flex items-center gap-1 whitespace-nowrap"><Check className="h-3 w-3" /> 已复制</span> : '复制'}
              </button>
              {isUser && (
                <button
                  type="button"
                  onClick={() => setEditing(true)}
                  className="whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] text-muted-foreground transition hover:bg-muted hover:text-muted-foreground"
                  title="编辑并重发（删除此消息及之后所有消息，用新文本重新发送）"
                >
                  编辑
                </button>
              )}
              {!isUser && (msg.status === 'done' || msg.status === 'error') && (
                <button
                  type="button"
                  onClick={() => onRegenerate(msg.id)}
                  className="whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] text-muted-foreground transition hover:bg-muted hover:text-muted-foreground"
                  title="重新生成（删除此消息及之后所有消息，从对应用户消息重发）"
                >
                  重新生成
                </button>
              )}
              <button
                type="button"
                onClick={onDelete}
                className="whitespace-nowrap rounded px-1.5 py-0.5 text-[10px] text-muted-foreground transition hover:bg-destructive/10 hover:text-destructive"
                title="删除"
              >
                删除
              </button>
            </div>
          )}

          {/* 时间戳 + 发送状态 + Token 用量 */}
          <div className={`mt-1 flex items-center gap-2 text-[10px] text-muted-foreground ${isUser ? 'justify-end' : 'justify-start'}`}>
            {isUser && sendState && (
              <span
                className={`inline-flex items-center gap-1 whitespace-nowrap ${
                  sendState === 'failed'
                    ? 'text-destructive'
                    : sendState === 'sending'
                      ? 'text-primary'
                      : 'text-muted-foreground'
                }`}
              >
                {sendState === 'sending' && <Loader2 className="h-2.5 w-2.5 animate-spin" aria-hidden />}
                {sendState === 'sent' && <Check className="h-2.5 w-2.5" aria-hidden />}
                {sendState === 'failed' && <AlertTriangle className="h-2.5 w-2.5" aria-hidden />}
                {sendState === 'sending' ? '发送中…' : sendState === 'failed' ? '发送失败' : '已发送'}
              </span>
            )}
            <span className="whitespace-nowrap tabular-nums">{new Date(msg.timestamp).toLocaleTimeString('zh-CN', {
              hour: '2-digit',
              minute: '2-digit',
            })}</span>
            {/* Token 用量（仅 AI 消息且 done 状态有 usage 时显示）——badge 徽章 + 等宽数字 */}
            {!isUser && msg.status === 'done' && msg.usage && (
              <span className="badge whitespace-nowrap bg-primary/10 tabular-nums text-primary" title="Token 用量">
                <span title="输入 Token">入 {msg.usage.input_tokens ?? 0}</span>
                <span title="输出 Token">出 {msg.usage.output_tokens ?? 0}</span>
                <span title="总 Token">共 {msg.usage.total_tokens ?? 0}</span>
              </span>
            )}
          </div>
        </div>
    </div>
  )
}


// ============================================================================
// clarify 澄清选项卡片：智能体向用户提问（如"要查询哪台设备的主机信息？"），
// 点击选项即以该选项文本作为用户回答发送进入下一轮；已回答后转为已选态
// ============================================================================
function ClarifyCard({ clarify, disabled, onPick }) {
  if (!clarify || (!clarify.choices || clarify.choices.length === 0)) {
    // 无选项的开放性提问：仅展示问题（用户在输入框回答）
    if (!clarify || !clarify.question) return null
    return (
      <div className="mt-1.5 flex w-full items-center gap-1.5 rounded-lg border border-border bg-muted px-3 py-2 text-xs text-foreground">
        <HelpCircle className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate" title={clarify.question}>{clarify.question}</span>
      </div>
    )
  }
  return (
    <div className="mt-1.5 w-full rounded-lg border border-border bg-muted px-3 py-2.5">
      {/* 问题 */}
      <div className="mb-2 flex items-center gap-1.5 text-xs font-medium text-foreground">
        <HelpCircle className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate" title={clarify.question}>{clarify.question}</span>
      </div>
      {clarify.answered ? (
        // 已回答：展示所选项
        <div className="flex items-center gap-1.5 rounded-md border border-border bg-card px-2.5 py-1.5 text-xs text-foreground">
          <Check className="h-3.5 w-3.5 shrink-0 text-success" />
          <span className="truncate" title={clarify.answered}>{clarify.answered}</span>
        </div>
      ) : (
        // 选项列表：点击即作为用户回答发送
        <div className="flex flex-col gap-1.5">
          {clarify.choices.map((choice, i) => (
            <button
              key={i}
              type="button"
              disabled={disabled}
              onClick={() => onPick?.(choice)}
              className="flex w-full items-center gap-2 rounded-md border border-border bg-card px-2.5 py-1.5 text-left text-xs text-foreground transition hover:border-primary/40 hover:bg-accent disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:border-border disabled:hover:bg-card"
              title={choice}
            >
              <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded border border-border text-[9px] font-semibold text-muted-foreground">
                {String.fromCharCode(65 + i)}
              </span>
              <span className="truncate">{choice}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

// 子代理委派事件迷你卡片（简化版）
function DelegateGroupMini({ group, onToggle }) {
  const statusIcon = {
    running: <Loader2 className="h-3 w-3 animate-spin" />,
    completed: <Check className="h-3 w-3" />,
    failed: <X className="h-3 w-3" />,
  }
  const statusColor = {
    running: 'text-primary',
    completed: 'text-emerald-500',
    failed: 'text-destructive',
  }
  return (
    <button
      type="button"
      onClick={onToggle}
      className="flex items-center gap-1.5 rounded-md border border-border bg-card px-2 py-1 text-[10px] transition hover:bg-muted"
    >
      <span className="text-[8px] text-muted-foreground">{group.expanded ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}</span>
      <span className={statusColor[group.status] || 'text-muted-foreground'}>
        {statusIcon[group.status] || '•'}
      </span>
      <span className="font-mono text-foreground">{group.subagent_id}</span>
      <span className="whitespace-nowrap tabular-nums text-muted-foreground">
        ({group.events.length} 事件)
      </span>
      {group.expanded && (
        <span className="ml-1 flex max-w-md flex-col gap-0.5 text-left text-[10px] text-muted-foreground">
          {group.events
            .filter((e) => e.type !== 'token')
            .slice(-5)
            .map((e, i) => (
              <span key={i}>
                <span className="text-muted-foreground">
                  {e.type === 'tool_start' ? <Wrench className="inline h-3 w-3" /> : e.type === 'tool_end' ? <Check className="inline h-3 w-3 text-success" /> : e.type === 'done' ? <Flag className="inline h-3 w-3 text-primary" /> : '•'}
                </span>{' '}
                {e.tool_name || e.message || e.content || e.type}
              </span>
            ))}
        </span>
      )}
    </button>
  )
}

// ============================================================================
// 底部输入区
// ============================================================================
function ChatInput({
  value,
  onChange,
  onSend,
  onStop,
  streaming,
  agentName,
  resetKey = '',
  uploadedFiles = [],
  uploading = false,
  onFileUpload,
  onFileDelete,
  onFileDownload,
  modelValue = null,
  onModelChange,
  llmConfigs = [],
  agentDefaultModelId = null,
}) {
  const textareaRef = useRef(null)
  const fileInputRef = useRef(null)
  // 只读角色可查看对话历史，但发起对话需要 chat:execute
  const canChat = hasPermission('chat', 'execute')

  // ===== 技能快捷选择 =====
  // 手动按钮唤起 / 输入框开头输入 "/" 唤起；技能按分类分组展示，支持模糊过滤与滚动分批加载。
  const rootRef = useRef(null)
  const skillSearchRef = useRef(null)
  const skillFetchRef = useRef(false)
  const [skills, setSkills] = useState([])
  const [skillsLoading, setSkillsLoading] = useState(false)
  const [skillsError, setSkillsError] = useState('')
  const [skillOpen, setSkillOpen] = useState(false)
  const [slashMode, setSlashMode] = useState(false)
  const [skillQuery, setSkillQuery] = useState('')
  const [visibleCount, setVisibleCount] = useState(SKILL_PAGE_SIZE)
  const [activeIndex, setActiveIndex] = useState(0)
  const [selectedSkills, setSelectedSkills] = useState([])
  // 删除动画期间的卡片 id（先淡出，再真正移除卡片）
  const [removingSkillIds, setRemovingSkillIds] = useState([])
  const removalTimersRef = useRef(new Map())

  useEffect(
    () => () => {
      removalTimersRef.current.forEach((timer) => clearTimeout(timer))
      removalTimersRef.current.clear()
    },
    []
  )

  // 切换会话/智能体时清空本次对话已选技能，避免技能选择残留到其他会话
  useEffect(() => {
    removalTimersRef.current.forEach((timer) => clearTimeout(timer))
    removalTimersRef.current.clear()
    setSelectedSkills([])
    setRemovingSkillIds([])
    setSkillOpen(false)
    setSlashMode(false)
    setSkillQuery('')
  }, [resetKey])

  // 仅首次打开时拉取启用中的技能；失败后允许下次打开重试
  const loadSkills = () => {
    if (skillFetchRef.current) return
    skillFetchRef.current = true
    setSkillsLoading(true)
    setSkillsError('')
    skillsApi
      .list({ enabled: true })
      .then((data) => setSkills(Array.isArray(data) ? data : []))
      .catch((err) => {
        skillFetchRef.current = false
        setSkillsError(err?.message || '技能加载失败，请稍后重试')
      })
      .finally(() => setSkillsLoading(false))
  }

  const closeSkillPanel = () => {
    setSkillOpen(false)
    setSlashMode(false)
    setSkillQuery('')
  }

  // 手动触发：展开 / 收起（展开时聚焦搜索框，便于直接输入过滤）
  const toggleSkillPanel = () => {
    if (skillOpen) {
      closeSkillPanel()
      return
    }
    setSlashMode(false)
    setSkillQuery('')
    setSkillOpen(true)
    loadSkills()
    requestAnimationFrame(() => skillSearchRef.current?.focus())
  }

  // 输入框内容变化：开头输入 "/" 自动展开并同步过滤词；"/xxx" 被破坏时收起
  const handleValueChange = (e) => {
    const next = e.target.value
    onChange(next)
    const slash = /^\/(\S*)$/.exec(next)
    if (slash) {
      if (!skillOpen) loadSkills()
      setSkillOpen(true)
      setSlashMode(true)
      setSkillQuery(slash[1])
    } else if (slashMode) {
      closeSkillPanel()
    }
  }

  // 模糊过滤：名称 / 分类 / 描述 / 标签
  const filteredSkills = useMemo(() => {
    const q = skillQuery.trim()
    if (!q) return skills
    return skills.filter((s) =>
      fuzzyMatch(
        `${s.name || ''} ${s.category || ''} ${s.description || ''} ${(s.tags || []).join(' ')}`,
        q
      )
    )
  }, [skills, skillQuery])

  // 按分类分组 + 截断到 visibleCount（滚动到底继续追加）
  const { skillGroups, flatSkills, hasMoreSkills } = useMemo(() => {
    const map = new Map()
    filteredSkills.forEach((s) => {
      const category = s.category || '未分类'
      if (!map.has(category)) map.set(category, [])
      map.get(category).push(s)
    })
    const groups = []
    const flat = []
    for (const [category, items] of map) {
      if (flat.length >= visibleCount) break
      const visible = []
      for (const skill of items) {
        if (flat.length >= visibleCount) break
        visible.push({ skill, index: flat.length })
        flat.push(skill)
      }
      if (visible.length) groups.push({ category, items: visible })
    }
    return {
      skillGroups: groups,
      flatSkills: flat,
      hasMoreSkills: flat.length < filteredSkills.length,
    }
  }, [filteredSkills, visibleCount])

  // 过滤词 / 开关变化时回到顶部与第一项
  useEffect(() => {
    setVisibleCount(SKILL_PAGE_SIZE)
    setActiveIndex(0)
  }, [skillQuery, skillOpen])

  // 点击面板外部区域关闭
  useEffect(() => {
    if (!skillOpen) return undefined
    const handlePointerDown = (e) => {
      if (rootRef.current && !rootRef.current.contains(e.target)) closeSkillPanel()
    }
    document.addEventListener('pointerdown', handlePointerDown)
    return () => document.removeEventListener('pointerdown', handlePointerDown)
  }, [skillOpen])

  // 选中技能：仅添加卡片，不向输入框写入 /技能名 文本；斜杠模式同时清掉 "/过滤词"
  const applySkill = (skill) => {
    if (!skill) return
    if (!selectedSkills.some((s) => s.id === skill.id)) {
      setSelectedSkills((prev) => [...prev, skill])
    }
    if (slashMode) onChange('')
    closeSkillPanel()
    requestAnimationFrame(() => textareaRef.current?.focus())
  }

  // 删除技能卡片：先播放淡出动画，再移除卡片（不影响输入框内容）
  const removeSelectedSkill = (skill) => {
    if (!skill || removalTimersRef.current.has(skill.id)) return
    setRemovingSkillIds((prev) => [...prev, skill.id])
    const timer = setTimeout(() => {
      removalTimersRef.current.delete(skill.id)
      setSelectedSkills((prev) => prev.filter((s) => s.id !== skill.id))
      setRemovingSkillIds((prev) => prev.filter((id) => id !== skill.id))
    }, 180)
    removalTimersRef.current.set(skill.id, timer)
  }

  // 面板键盘导航：↑↓ 移动、Enter 确认、Esc 关闭；返回 true 表示已消费该按键
  const handlePickerKeyDown = (e) => {
    if (!skillOpen) return false
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      if (flatSkills.length === 0) return true
      const delta = e.key === 'ArrowDown' ? 1 : -1
      setActiveIndex((i) => {
        const cur = Math.min(i, flatSkills.length - 1)
        return (cur + delta + flatSkills.length) % flatSkills.length
      })
      return true
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      const target = flatSkills[Math.min(activeIndex, flatSkills.length - 1)]
      if (target) applySkill(target)
      return true
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      closeSkillPanel()
      textareaRef.current?.focus()
      return true
    }
    return false
  }

  // 自适应高度
  useEffect(() => {
    const ta = textareaRef.current
    if (!ta) return
    ta.style.height = 'auto'
    ta.style.height = `${Math.min(ta.scrollHeight, INPUT_MAX_HEIGHT)}px`
  }, [value])

  // 文件选择：实际上传到服务器
  const handleFileSelect = (e) => {
    const files = Array.from(e.target.files || [])
    files.forEach((f) => onFileUpload?.(f))
    e.target.value = ''
  }

  // 键盘事件：技能面板打开时优先处理导航，否则 Enter 发送，Shift+Enter 换行
  const handleKeyDown = (e) => {
    if (handlePickerKeyDown(e)) return
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      // 文本为空但存在已上传文件时同样允许发送（仅发附件）
      if (!streaming && canChat && (value.trim() || uploadedFiles.length > 0)) {
        onSend(selectedSkills.map((s) => s.id))
      }
    }
  }

  const handleSendClick = () => {
    onSend(selectedSkills.map((s) => s.id))
  }

  // 文件类型图标
  const fileIcon = (type) => {
    const icons = {
      xlsx: <Sheet className="h-3.5 w-3.5" />, xls: <Sheet className="h-3.5 w-3.5" />, csv: <Sheet className="h-3.5 w-3.5" />,
      docx: <FileText className="h-3.5 w-3.5" />, pdf: <FileText className="h-3.5 w-3.5" />,
      pptx: <Presentation className="h-3.5 w-3.5" />, ppt: <Presentation className="h-3.5 w-3.5" />,
      html: <Globe className="h-3.5 w-3.5" />, htm: <Globe className="h-3.5 w-3.5" />,
      txt: <File className="h-3.5 w-3.5" />, md: <File className="h-3.5 w-3.5" />, json: <File className="h-3.5 w-3.5" />,
    }
    return icons[type] || <Paperclip className="h-3.5 w-3.5" />
  }

  // 文件类型图标底色（对齐办公软件配色习惯）
  const fileTileClass = (type) => {
    const tones = {
      xlsx: 'bg-emerald-500/10 text-emerald-500', xls: 'bg-emerald-500/10 text-emerald-500', csv: 'bg-emerald-500/10 text-emerald-500',
      docx: 'bg-blue-500/10 text-blue-500', doc: 'bg-blue-500/10 text-blue-500',
      pdf: 'bg-red-500/10 text-red-500',
      pptx: 'bg-orange-500/10 text-orange-500', ppt: 'bg-orange-500/10 text-orange-500',
      md: 'bg-slate-500/10 text-slate-500', txt: 'bg-slate-500/10 text-slate-500', json: 'bg-amber-500/10 text-amber-500',
      html: 'bg-cyan-500/10 text-cyan-500', htm: 'bg-cyan-500/10 text-cyan-500',
    }
    return tones[type] || 'bg-muted text-muted-foreground'
  }

  // 文件大小格式化
  const formatSize = (bytes) => {
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  }

  return (
    <div ref={rootRef} className="shrink-0 px-4 pb-3 pt-1 sm:px-6">
      {/* 与消息区同宽居中（max-w-3xl） */}
      <div className="mx-auto w-full max-w-3xl">
        {/* 已上传文件：上传后直接随消息发送，无需勾选 */}
        {uploadedFiles.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-2">
            {uploadedFiles.map((f) => {
              const ext = (f.file_type || '').toLowerCase()
              return (
                <div
                  key={f.id}
                  className="group flex w-[240px] max-w-full items-center gap-2.5 rounded-xl border border-primary/20 bg-primary/[0.04] py-2 pl-2.5 pr-1.5 text-left shadow-sm transition-all duration-200 hover:border-primary/35"
                >
                  <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg [&>svg]:h-4 [&>svg]:w-4 ${fileTileClass(ext)}`}>
                    {fileIcon(ext)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-xs font-medium text-foreground" title={f.original_name}>
                      {f.original_name}
                    </span>
                    <span className="mt-0.5 block truncate text-[10px] tabular-nums text-muted-foreground">
                      {(ext || 'file').toUpperCase()} · {formatSize(f.file_size)}
                    </span>
                  </span>
                  <span className="flex shrink-0 items-center gap-0.5 opacity-100 transition sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
                    <button
                      type="button"
                      onClick={() => onFileDownload?.(f)}
                      className="flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground transition hover:bg-muted hover:text-foreground"
                      title="下载文件"
                    >
                      <Download className="h-3 w-3" />
                    </button>
                    <button
                      type="button"
                      onClick={() => onFileDelete?.(f.id)}
                      className="flex h-6 w-6 items-center justify-center rounded-md text-muted-foreground transition hover:bg-destructive/10 hover:text-destructive"
                      title="删除文件"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                </div>
              )
            })}
          </div>
        )}

        {/* 上传中提示（呼吸点动画） */}
        {uploading && (
          <div className="mb-2 flex items-center gap-2 whitespace-nowrap text-xs text-muted-foreground">
            <span className="dot-pulse h-2 w-2 rounded-full bg-primary" />
            正在上传文件…
          </div>
        )}

        {/* 已选技能卡片：仅展示名称，右侧固定删除按钮；多卡片自动换行 */}
        {selectedSkills.length > 0 && (
          <div className="mb-2 flex flex-wrap items-center gap-1.5">
            {selectedSkills.map((skill) => {
              const removing = removingSkillIds.includes(skill.id)
              return (
                <span
                  key={skill.id}
                  className={`expand-in inline-flex max-w-full items-center gap-1 rounded-lg border border-primary/30 bg-primary/10 py-1 pl-2 pr-0.5 text-xs font-medium text-primary transition-all duration-200 ${
                    removing ? 'scale-95 opacity-0' : 'opacity-100'
                  }`}
                  title={skill.description || skill.name}
                >
                  <span className="max-w-[12rem] truncate whitespace-nowrap">{skill.name}</span>
                  <button
                    type="button"
                    onClick={() => removeSelectedSkill(skill)}
                    disabled={removing}
                    className="ml-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-primary/70 transition hover:bg-primary/20 hover:text-primary active:scale-90 disabled:pointer-events-none disabled:opacity-40"
                    title={`移除技能 ${skill.name}`}
                    aria-label={`移除技能 ${skill.name}`}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              )
            })}
          </div>
        )}

        {/* 悬浮输入卡片：上方文本域，底部一行分左右两组
            （左：技能 + 附件按钮；右：模型选择 + 发送按钮）。
            悬停/聚焦主色边框 + 光环反馈（对齐 .input-base 交互） */}
        <div className="relative rounded-2xl border border-border bg-card p-2.5 shadow-sm transition hover:border-primary/45 focus-within:border-primary focus-within:ring-1 focus-within:ring-primary">
          {/* 技能面板：绝对定位于输入卡片上方，不遮挡输入区 */}
          <SkillPicker
            open={skillOpen}
            loading={skillsLoading}
            error={skillsError}
            total={filteredSkills.length}
            groups={skillGroups}
            hasMore={hasMoreSkills}
            activeIndex={Math.min(activeIndex, Math.max(flatSkills.length - 1, 0))}
            onHover={setActiveIndex}
            onSelect={applySkill}
            onQueryChange={setSkillQuery}
            onLoadMore={() => setVisibleCount((c) => c + SKILL_PAGE_SIZE)}
            onKeyDown={handlePickerKeyDown}
            query={skillQuery}
            searchRef={skillSearchRef}
          />
          <textarea
            ref={textareaRef}
            value={value}
            onChange={handleValueChange}
            onKeyDown={handleKeyDown}
            placeholder={
              !canChat
                ? '当前角色仅可查看对话，无对话执行权限'
                : streaming
                  ? '正在生成回复，可点击右侧停止…'
                  : `和 ${agentName || '智能体'} 对话中…`
            }
            rows={1}
            aria-label="消息输入框"
            className="w-full resize-none bg-transparent px-2 pb-2 pt-1.5 text-sm text-foreground outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed"
            style={{ maxHeight: `${INPUT_MAX_HEIGHT}px`, minHeight: '44px' }}
            disabled={streaming || !canChat}
          />
          <div className="flex items-center justify-between gap-2">
            {/* 左：技能选择 + 附件按钮 + 隐藏的文件选择 input */}
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={toggleSkillPanel}
                disabled={streaming || !canChat}
                aria-expanded={skillOpen}
                className={`flex h-8 items-center gap-1 rounded-md px-2 text-xs transition disabled:opacity-40 ${
                  skillOpen
                    ? 'bg-primary/10 text-primary'
                    : 'text-muted-foreground hover:bg-muted hover:text-foreground'
                }`}
                title="选择技能（也可在输入框开头输入 / 唤起）"
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span className="whitespace-nowrap">技能</span>
              </button>
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={streaming || uploading || !canChat}
                className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition hover:bg-muted hover:text-foreground disabled:opacity-40"
                title="上传文件（Excel/Word/PDF 等，不做 RAG）"
              >
                <Paperclip className="h-4 w-4" />
              </button>
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                accept=".xlsx,.xls,.docx,.pdf,.csv,.txt,.json,.md"
                onChange={handleFileSelect}
              />
            </div>

            {/* 右：模型选择 + 发送/停止按钮 */}
            <div className="flex items-center gap-1.5">
              <ModelSwitcher
                value={modelValue}
                onChange={onModelChange}
                llmConfigs={llmConfigs}
                agentDefaultModelId={agentDefaultModelId}
              />
              {streaming ? (
                <button
                  type="button"
                  onClick={onStop}
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-destructive text-destructive-foreground shadow-sm transition hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-destructive"
                  title="停止"
                >
                  <span className="h-2.5 w-2.5 rounded-[2px] bg-current" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={handleSendClick}
                  // 文本为空但存在已上传文件时同样可发送（仅发附件）
                  disabled={!canChat || !(value.trim() || uploadedFiles.length > 0)}
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-sm transition hover:opacity-90 hover:shadow-[0_0_14px_oklch(var(--primary)/0.4)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:opacity-40 disabled:hover:shadow-none"
                  title="发送"
                >
                  <ArrowUp className="h-4 w-4" />
                </button>
              )}
            </div>
          </div>
        </div>

        {/* 快捷键提示与字数统计（卡片外右下角小字，数字等宽） */}
        <div className="mt-1.5 flex items-center justify-between px-1 text-[10px] text-muted-foreground">
          <span className="whitespace-nowrap">
            {streaming ? '正在生成，可随时停止' : 'Enter 发送 · Shift+Enter 换行'}
          </span>
          <span className="whitespace-nowrap tabular-nums">{value.length} 字</span>
        </div>
      </div>
    </div>
  )
}
