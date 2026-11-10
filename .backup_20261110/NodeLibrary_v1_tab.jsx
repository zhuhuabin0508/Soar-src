// 节点库面板：顶部 Tab + 网格（Dify 式）
// 原为分组展开折叠列表，改造为顶部一排分类 Tab，点 Tab 下方网格显示该分类节点
// 保留：搜索 / 收藏 / 自定义工具 / 注册入口 / 拖拽能力

import { useEffect, useMemo, useState } from 'react'
import {
  Star,
  Search,
  PlusCircle,
  Wrench,
  // 分类图标
  Zap,
  GitBranch,
  Bot,
  Shield,
  Bell,
  Database,
  UserCheck,
  StickyNote,
  // 节点图标
  Webhook,
  Clock,
  Radio,
  Hand,
  Shuffle,
  Repeat,
  RefreshCw,
  Hourglass,
  GitMerge,
  Box,
  MessageSquare,
  ScanSearch,
  Ban,
  Megaphone,
  Globe,
  Braces,
  Variable,
  Code2,
  FileText,
  SquareStack,
  CircleStop,
} from 'lucide-react'
import { NODE_CATEGORIES, nodeCatalog, isNodeBackendReady } from '../constants/nodeCatalog'
import { tools as toolsApi } from '../api/client'
import { useWorkflowStore } from '../store/workflowStore'
import { inputCls } from '../components/property/FormControls'

// 图标名 → lucide 组件映射
const ICON_MAP = {
  // 分类图标
  Zap,
  GitBranch,
  Bot,
  Shield,
  Bell,
  Database,
  UserCheck,
  StickyNote,
  Wrench,
  // 节点图标
  Webhook,
  Clock,
  Radio,
  Hand,
  Shuffle,
  Repeat,
  RefreshCw,
  Hourglass,
  GitMerge,
  Box,
  MessageSquare,
  ScanSearch,
  Ban,
  Megaphone,
  Globe,
  Braces,
  Variable,
  Code2,
  FileText,
  SquareStack,
  CircleStop,
}

// 根据 icon 字段渲染 lucide 图标，未命中时回退到 Wrench
function renderIcon(iconName, className = 'h-5 w-5') {
  const Icon = ICON_MAP[iconName] || Wrench
  return <Icon className={className} />
}

// 工具节点卡片的固定展示色（与 nodeCatalog 中 tool 节点一致）
const TOOL_COLOR = '#14b8a6'

// 收藏星标的金色（amber-400）
const FAV_COLOR = '#fbbf24'

// 节点卡片：图标徽章 + 名称 + 描述 + 右上角收藏星标
function NodeCard({ node, isFavorite, onToggleFavorite, onDragStart }) {
  const backendReady = isNodeBackendReady(node.type)
  return (
    <div
      draggable={backendReady}
      onDragStart={backendReady ? onDragStart : undefined}
      title={
        backendReady
          ? node.description || node.label
          : `${node.label}（后端执行器尚未实现，暂不可拖入画布）`
      }
      className={`group relative flex w-full items-center gap-2 rounded-md border border-transparent px-2 py-1.5 transition ${
        backendReady
          ? 'cursor-grab bg-secondary hover:border-border hover:bg-secondary active:cursor-grabbing'
          : 'cursor-not-allowed bg-secondary opacity-50'
      }`}
    >
      <div
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded"
        style={{ background: `${node.color}22`, color: node.color }}
      >
        {renderIcon(node.icon, 'h-3.5 w-3.5')}
      </div>
      <div className="min-w-0 flex-1 truncate text-xs font-medium text-foreground">
        {node.label}
      </div>
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation()
          onToggleFavorite()
        }}
        title={isFavorite ? '取消收藏' : '收藏'}
        aria-label={isFavorite ? '取消收藏' : '收藏'}
        className={`shrink-0 rounded p-0.5 text-muted-foreground transition hover:text-foreground ${
          isFavorite ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
        }`}
      >
        <Star
          className="h-3 w-3"
          fill={isFavorite ? FAV_COLOR : 'none'}
          color={isFavorite ? FAV_COLOR : 'currentColor'}
        />
      </button>
    </div>
  )
}

// 工具节点卡片：固定 Wrench 图标 + 工具名 + 描述
function ToolCard({ tool, onDragStart }) {
  return (
    <div
      draggable
      onDragStart={onDragStart}
      title={tool.description || tool.name}
      className="flex w-full cursor-grab items-center gap-2 rounded-md border border-transparent bg-secondary px-2 py-1.5 transition hover:border-border hover:bg-secondary active:cursor-grabbing"
    >
      <div
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded"
        style={{ background: `${TOOL_COLOR}22`, color: TOOL_COLOR }}
      >
        <Wrench className="h-3.5 w-3.5" />
      </div>
      <div className="min-w-0 flex-1 truncate text-xs font-medium text-foreground">
        {tool.name || `工具 ${tool.id}`}
        {tool.enabled === false && (
          <span className="ml-1 text-[10px] text-muted-foreground">（已禁用）</span>
        )}
      </div>
    </div>
  )
}

// 顶部 Tab 按钮：图标 + 名称 + 数量（选中高亮）
function TabButton({ active, icon, label, count, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      className={`flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition ${
        active
          ? 'bg-primary text-primary-foreground'
          : 'text-muted-foreground hover:bg-accent hover:text-foreground'
      }`}
    >
      {renderIcon(icon, 'h-3.5 w-3.5')}
      <span>{label}</span>
      {count !== undefined && (
        <span
          className={`text-[10px] tabular-nums ${
            active ? 'text-primary-foreground/70' : 'text-muted-foreground'
          }`}
        >
          {count}
        </span>
      )}
    </button>
  )
}

// 空态占位
function EmptyTip({ text }) {
  return (
    <div className="rounded-md border border-border bg-muted p-3 text-center text-[11px] text-muted-foreground">
      {text}
    </div>
  )
}

// 节点库面板：搜索 + 顶部 Tab + 网格 + 收藏 + 自定义工具 + 注册入口
function NodeLibrary() {
  const favoriteNodes = useWorkflowStore((s) => s.favoriteNodes)
  const toggleFavoriteNode = useWorkflowStore((s) => s.toggleFavoriteNode)

  // 搜索关键词（同时过滤静态节点与工具节点）
  const [keyword, setKeyword] = useState('')
  // 当前选中的分类 Tab key（trigger / logic / ... / tools / favorites）
  const [activeTab, setActiveTab] = useState('trigger')

  // 动态拉取后端工具列表
  const [toolList, setToolList] = useState([])
  const [loadingTools, setLoadingTools] = useState(true)
  const [toolErr, setToolErr] = useState('')

  // 静态节点拖拽：dataTransfer 仅设节点 type
  const onDragStart = (e, type) => {
    e.dataTransfer.setData('application/reactflow', type)
    e.dataTransfer.effectAllowed = 'move'
  }

  // 工具节点拖拽：额外携带工具名，供 FlowCanvas 注入到节点 data
  const onToolDragStart = (e, toolName) => {
    e.dataTransfer.setData('application/reactflow', 'tool')
    e.dataTransfer.setData('application/reactflow-tool-name', toolName)
    e.dataTransfer.effectAllowed = 'move'
  }

  // 拉取后端已注册工具
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const data = await toolsApi.list()
        if (!alive) return
        setToolList(Array.isArray(data) ? data : [])
        setToolErr('')
      } catch (err) {
        setToolErr(err.message || '加载工具失败')
        setToolList([])
      } finally {
        if (alive) setLoadingTools(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  // 按关键词过滤静态节点（匹配 label / type / description）
  const filteredNodes = useMemo(() => {
    const kw = keyword.trim().toLowerCase()
    if (!kw) return nodeCatalog
    return nodeCatalog.filter(
      (n) =>
        n.label.toLowerCase().includes(kw) ||
        n.type.toLowerCase().includes(kw) ||
        (n.description || '').toLowerCase().includes(kw)
    )
  }, [keyword])

  // 按关键词过滤工具节点（匹配 name / description）
  const filteredTools = useMemo(() => {
    const kw = keyword.trim().toLowerCase()
    if (!kw) return toolList
    return toolList.filter(
      (t) =>
        (t.name || '').toLowerCase().includes(kw) ||
        (t.description || '').toLowerCase().includes(kw)
    )
  }, [keyword, toolList])

  // 将过滤后的静态节点按 category 分组
  const groupedNodes = useMemo(() => {
    const groups = {}
    NODE_CATEGORIES.forEach((c) => {
      groups[c.key] = []
    })
    filteredNodes.forEach((n) => {
      const cat = n.category || 'other'
      if (!groups[cat]) groups[cat] = []
      groups[cat].push(n)
    })
    return groups
  }, [filteredNodes])

  // 收藏节点定义列表（按 favoriteNodes 顺序查找 nodeCatalog）
  const favoriteNodeDefs = useMemo(
    () =>
      favoriteNodes
        .map((type) => nodeCatalog.find((n) => n.type === type))
        .filter(Boolean),
    [favoriteNodes]
  )

  const hasKeyword = keyword.trim().length > 0

  // 默认选中第一个有节点的分类 Tab（避免初始空态）
  useEffect(() => {
    if (hasKeyword) return
    // 仅当当前 Tab 是分类且无节点时跳到第一个有节点的分类
    const isCatTab = NODE_CATEGORIES.some((c) => c.key === activeTab)
    if (isCatTab && (groupedNodes[activeTab] || []).length === 0) {
      const first = NODE_CATEGORIES.find((c) => (groupedNodes[c.key] || []).length > 0)
      if (first && first.key !== activeTab) setActiveTab(first.key)
    }
  }, [activeTab, groupedNodes, hasKeyword])

  // 当前 Tab 显示的节点列表
  const currentNodes = useMemo(() => {
    if (activeTab === 'favorites') return favoriteNodeDefs
    return groupedNodes[activeTab] || []
  }, [activeTab, groupedNodes, favoriteNodeDefs])

  return (
    <div className="flex flex-col gap-2 p-2">
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <input
          className={`${inputCls} pl-8`}
          placeholder="搜索节点 / 工具…"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
        />
      </div>

      {hasKeyword ? (
        /* 搜索结果：平铺显示匹配的节点与工具 */
        <div className="flex flex-col gap-2">
          {filteredNodes.length === 0 && filteredTools.length === 0 ? (
            <EmptyTip text="无匹配的节点" />
          ) : (
            <>
              {filteredNodes.map((n) => (
                <NodeCard
                  key={n.type}
                  node={n}
                  isFavorite={favoriteNodes.includes(n.type)}
                  onToggleFavorite={() => toggleFavoriteNode(n.type)}
                  onDragStart={(e) => onDragStart(e, n.type)}
                />
              ))}
              {filteredTools.map((t) => (
                <ToolCard
                  key={t.id ?? t.name}
                  tool={t}
                  onDragStart={(e) => onToolDragStart(e, t.name)}
                />
              ))}
            </>
          )}
        </div>
      ) : (
        <>
          {/* 顶部分类 Tab 行 */}
          <div className="flex flex-wrap gap-1 border-b border-border pb-1.5">
            {NODE_CATEGORIES.map((cat) => (
              <TabButton
                key={cat.key}
                active={activeTab === cat.key}
                icon={cat.icon}
                label={cat.label}
                count={groupedNodes[cat.key]?.length || 0}
                onClick={() => setActiveTab(cat.key)}
              />
            ))}
            {/* 工具 Tab：并入自定义工具列表 */}
            <TabButton
              active={activeTab === 'tools'}
              icon="Wrench"
              label="工具"
              count={toolList.length}
              onClick={() => setActiveTab('tools')}
            />
            {/* 收藏 Tab：仅在存在收藏时显示 */}
            {favoriteNodeDefs.length > 0 && (
              <TabButton
                active={activeTab === 'favorites'}
                icon="Star"
                label="收藏"
                count={favoriteNodeDefs.length}
                onClick={() => setActiveTab('favorites')}
              />
            )}
          </div>

          {/* 当前 Tab 内容：网格（两列） */}
          <div className="grid grid-cols-2 gap-1.5">
            {activeTab === 'tools' ? (
              loadingTools ? (
                <EmptyTip text="加载中…" />
              ) : toolErr ? (
                <div className="col-span-2 rounded-md border border-destructive/40 bg-destructive/10 p-3 text-center text-[11px] text-destructive">
                  {toolErr}
                </div>
              ) : toolList.length === 0 ? (
                <EmptyTip text="暂无已注册工具" />
              ) : (
                toolList.map((t) => (
                  <ToolCard
                    key={t.id ?? t.name}
                    tool={t}
                    onDragStart={(e) => onToolDragStart(e, t.name)}
                  />
                ))
              )
            ) : currentNodes.length === 0 ? (
              <EmptyTip text="该分类暂无节点" />
            ) : (
              currentNodes.map((n) => (
                <NodeCard
                  key={n.type}
                  node={n}
                  isFavorite={favoriteNodes.includes(n.type)}
                  onToggleFavorite={() => toggleFavoriteNode(n.type)}
                  onDragStart={(e) => onDragStart(e, n.type)}
                />
              ))
            )}
          </div>
        </>
      )}

      {/* 注册自定义节点入口 */}
      <div className="mt-1 border-t border-border pt-3">
        <button
          type="button"
          onClick={() => {
            window.location.href = '/tools'
          }}
          className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-border bg-secondary px-3 py-2.5 text-sm font-medium text-foreground transition hover:border-primary hover:bg-accent hover:text-primary"
        >
          <PlusCircle className="h-4 w-4" />
          注册自定义节点
        </button>
        <p className="mt-1.5 text-center text-[11px] leading-relaxed text-muted-foreground">
          扩展节点能力，前往工具管理
        </p>
      </div>
    </div>
  )
}

export default NodeLibrary
