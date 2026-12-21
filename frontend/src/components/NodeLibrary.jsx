// 节点库面板：顶部 Tab + 按分类罗列（Dify 式）
// 顶部 Tab 只有 4 个：节点 / 工具 / 开始 / 收藏
// 「节点」Tab 下按分类分组罗列（分类小标题 + 两列网格），点 Tab 切换
// 搜索框与 Tab 行 sticky 固定在顶部，滚动时不动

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
  LogOut,
} from 'lucide-react'
import { NODE_CATEGORIES, nodeCatalog, isNodeBackendReady } from '../constants/nodeCatalog'
import { tools as toolsApi } from '../api/client'
import { useWorkflowStore } from '../store/workflowStore'
import { inputCls } from '../components/property/FormControls'

// 图标名 → lucide 组件映射
// Dify 同款「输出」图标（箭头 + 托盘，白字）
function WorkflowEndIcon({ className = 'h-4 w-4' }) {
  return (
    <svg viewBox="0 0 14 14" fill="none" xmlns="http://www.w3.org/2000/svg" className={className}>
      <path
        fillRule="evenodd"
        clipRule="evenodd"
        fill="currentColor"
        d="M6.67315 1.18094C6.87691 1.0639 7.12769 1.06475 7.33067 1.18315L10.8307 3.22481C11.0323 3.34242 11.1562 3.55826 11.1562 3.79167C11.1562 4.02507 11.0323 4.24091 10.8307 4.35852L7.65625 6.21026V9.91667C7.65625 10.2791 7.36244 10.5729 7 10.5729C6.63756 10.5729 6.34375 10.2791 6.34375 9.91667V5.84577C6.34361 5.83788 6.34361 5.83 6.34375 5.82213V1.75C6.34375 1.51502 6.46939 1.29797 6.67315 1.18094ZM7.65625 4.69078L9.19758 3.79167L7.65625 2.89256V4.69078ZM5.31099 8.25466C5.37977 8.61051 5.14704 8.95473 4.79119 9.0235C3.97285 9.18165 3.32667 9.41764 2.90374 9.67762C2.45323 9.95454 2.40625 10.1564 2.40625 10.2086C2.40625 10.2448 2.42254 10.3508 2.60674 10.5202C2.79151 10.6901 3.09509 10.8732 3.52555 11.0406C4.38229 11.3738 5.61047 11.594 7 11.594C8.38954 11.594 9.61773 11.3738 10.4745 11.0406C10.9049 10.8732 11.2085 10.6901 11.3933 10.5202C11.5775 10.3508 11.5938 10.2448 11.5938 10.2086C11.5938 10.1564 11.5468 9.95454 11.0963 9.67762C10.6733 9.41764 10.0271 9.18165 9.20881 9.0235C8.85296 8.95473 8.62023 8.61051 8.68901 8.25465C8.75778 7.8988 9.102 7.66608 9.45786 7.73485C10.3682 7.91077 11.1803 8.18867 11.7836 8.55947C12.3592 8.91331 12.9062 9.45912 12.9062 10.2086C12.9062 10.7361 12.6287 11.1672 12.2816 11.4864C11.935 11.805 11.4698 12.0618 10.9502 12.2639C9.90679 12.6696 8.50997 12.9065 7 12.9065C5.49004 12.9065 4.09322 12.6696 3.04983 12.2639C2.53023 12.0618 2.06497 11.805 1.7184 11.4864C1.37128 11.1672 1.09375 10.7361 1.09375 10.2086C1.09375 9.45913 1.64077 8.91332 2.21642 8.55947C2.81966 8.18867 3.63181 7.91077 4.54215 7.73485C4.898 7.66608 5.24222 7.8988 5.31099 8.25466Z"
      />
    </svg>
  )
}

const ICON_MAP = {
  WorkflowEnd: WorkflowEndIcon,
  Zap,
  GitBranch,
  Bot,
  Shield,
  Bell,
  Database,
  UserCheck,
  StickyNote,
  Wrench,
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
  LogOut,
}

// 根据 icon 字段渲染 lucide 图标，未命中时回退到 Wrench
function renderIcon(iconName, className = 'h-5 w-5') {
  const Icon = ICON_MAP[iconName] || Wrench
  return <Icon className={className} />
}

// 对外暴露图标渲染（属性面板「下一步」选择器复用）
export function NodeIcon({ icon, className = 'h-4 w-4' }) {
  return renderIcon(icon, className)
}

// 工具节点卡片的固定展示色
const TOOL_COLOR = '#14b8a6'
// 收藏星标的金色
const FAV_COLOR = '#fbbf24'

// 节点卡片：图标徽章 + 名称 + 右上角收藏星标
function NodeCard({ node, isFavorite, onToggleFavorite, onDragStart, onClick }) {
  const backendReady = isNodeBackendReady(node.type)
  const pickMode = typeof onClick === 'function'
  return (
    <div
      draggable={!pickMode && backendReady}
      onDragStart={!pickMode && backendReady ? onDragStart : undefined}
      onClick={pickMode ? onClick : undefined}
      title={
        backendReady
          ? node.description || node.label
          : `${node.label}（后端执行器尚未实现，暂不可拖入画布）`
      }
      className={`group relative flex w-full items-center gap-1.5 rounded-md border border-transparent px-1.5 py-1.5 transition ${
        pickMode
          ? 'cursor-pointer bg-secondary hover:border-border hover:bg-secondary'
          : backendReady
          ? 'cursor-grab bg-secondary hover:border-border hover:bg-secondary active:cursor-grabbing'
          : 'cursor-not-allowed bg-secondary opacity-50'
      }`}
    >
      <div
        className="flex h-5 w-5 shrink-0 items-center justify-center rounded"
        style={node.solid ? { background: node.color, color: '#ffffff' } : { background: `${node.color}22`, color: node.color }}
      >
        {renderIcon(node.icon, 'h-3 w-3')}
      </div>
      <div className="min-w-0 flex-1 truncate text-[11px] font-medium text-foreground">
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
          className="h-2.5 w-2.5"
          fill={isFavorite ? FAV_COLOR : 'none'}
          color={isFavorite ? FAV_COLOR : 'currentColor'}
        />
      </button>
    </div>
  )
}

// 工具节点卡片
function ToolCard({ tool, onDragStart, onClick }) {
  const pickMode = typeof onClick === 'function'
  return (
    <div
      draggable={!pickMode}
      onDragStart={pickMode ? undefined : onDragStart}
      onClick={pickMode ? onClick : undefined}
      title={tool.description || tool.name}
      className={`flex w-full items-center gap-1.5 rounded-md border border-transparent bg-secondary px-1.5 py-1.5 transition hover:border-border hover:bg-secondary ${
        pickMode ? 'cursor-pointer' : 'cursor-grab active:cursor-grabbing'
      }`}
    >
      <div
        className="flex h-5 w-5 shrink-0 items-center justify-center rounded"
        style={{ background: `${TOOL_COLOR}22`, color: TOOL_COLOR }}
      >
        <Wrench className="h-3 w-3" />
      </div>
      <div className="min-w-0 flex-1 truncate text-[11px] font-medium text-foreground">
        {tool.name || `工具 ${tool.id}`}
        {tool.enabled === false && (
          <span className="ml-1 text-[10px] text-muted-foreground">（已禁用）</span>
        )}
      </div>
    </div>
  )
}

// 顶部 Tab 按钮：文字 + 数量
function TabButton({ active, label, count, onClick }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={`flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition ${
        active
          ? 'bg-primary text-primary-foreground'
          : 'text-muted-foreground hover:bg-accent hover:text-foreground'
      }`}
    >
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

// 分类小标题（Dify 风格：小字灰色 + 数量）
function CategoryLabel({ label, count }) {
  return (
    <div className="mb-1 flex items-center justify-between px-0.5">
      <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
        {label}
      </span>
      <span className="text-[10px] tabular-nums text-muted-foreground">{count}</span>
    </div>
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

// 节点库面板：搜索 + 顶部 Tab + 分类分组网格 + 收藏 + 工具 + 注册入口
function NodeLibrary({ onPick, hideRegister = false }) {
  const favoriteNodes = useWorkflowStore((s) => s.favoriteNodes)
  const toggleFavoriteNode = useWorkflowStore((s) => s.toggleFavoriteNode)

  // 搜索关键词
  const [keyword, setKeyword] = useState('')
  // 当前 Tab：nodes（全部节点，按分类分组）/ tools（工具）/ start（触发器）/ favorites（收藏）
  const [activeTab, setActiveTab] = useState('nodes')

  // 动态拉取后端工具列表
  const [toolList, setToolList] = useState([])
  const [loadingTools, setLoadingTools] = useState(true)
  const [toolErr, setToolErr] = useState('')

  // 静态节点拖拽
  const onDragStart = (e, type) => {
    e.dataTransfer.setData('application/reactflow', type)
    e.dataTransfer.effectAllowed = 'move'
  }

  // 工具节点拖拽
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

  // 按关键词过滤静态节点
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

  // 按关键词过滤工具节点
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

  // 收藏节点定义列表
  const favoriteNodeDefs = useMemo(
    () =>
      favoriteNodes
        .map((type) => nodeCatalog.find((n) => n.type === type))
        .filter(Boolean),
    [favoriteNodes]
  )

  const hasKeyword = keyword.trim().length > 0
  const triggerNodes = groupedNodes['trigger'] || []

  // 渲染一组节点卡片（单列，名称完整显示）
  const renderNodeGrid = (list) => (
    <div className="grid grid-cols-1 gap-1.5">
      {list.map((n) => (
        <NodeCard
          key={n.type}
          node={n}
          isFavorite={favoriteNodes.includes(n.type)}
          onToggleFavorite={() => toggleFavoriteNode(n.type)}
          onDragStart={(e) => onDragStart(e, n.type)}
          onClick={onPick ? () => onPick(n.type) : undefined}
        />
      ))}
    </div>
  )

  return (
    <div className="flex flex-col gap-2 p-2">
      {/* 固定头部：搜索框 + Tab 行（sticky，滚动时不动） */}
      <div className="sticky top-0 z-10 -mx-2 bg-background px-2 pb-1.5 pt-2">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <input
            className={`${inputCls} pl-8`}
            placeholder="搜索节点 / 工具…"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>

        {/* Tab 行：仅非搜索状态显示 */}
        {!hasKeyword && (
          <div className="mt-1.5 flex flex-wrap items-center gap-1 border-b border-border pb-1.5">
            <TabButton
              active={activeTab === 'nodes'}
              label="节点"
              count={nodeCatalog.length - triggerNodes.length}
              onClick={() => setActiveTab('nodes')}
            />
            <TabButton
              active={activeTab === 'tools'}
              label="工具"
              count={toolList.length}
              onClick={() => setActiveTab('tools')}
            />
            <TabButton
              active={activeTab === 'start'}
              label="开始"
              count={triggerNodes.length}
              onClick={() => setActiveTab('start')}
            />
            {favoriteNodeDefs.length > 0 && (
              <TabButton
                active={activeTab === 'favorites'}
                label="收藏"
                count={favoriteNodeDefs.length}
                onClick={() => setActiveTab('favorites')}
              />
            )}
          </div>
        )}
      </div>

      {hasKeyword ? (
        /* 搜索结果：平铺节点 + 工具 */
        <div className="flex flex-col gap-1.5">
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
                  onClick={onPick ? () => onPick(n.type) : undefined}
                />
              ))}
              {filteredTools.map((t) => (
                <ToolCard
                  key={t.id ?? t.name}
                  tool={t}
                  onDragStart={(e) => onToolDragStart(e, t.name)}
                  onClick={onPick ? () => onPick('tool', t.name) : undefined}
                />
              ))}
            </>
          )}
        </div>
      ) : activeTab === 'nodes' ? (
        /* 节点 Tab：按分类分组罗列（Dify 式） */
        <div className="flex flex-col gap-2.5">
          {NODE_CATEGORIES.filter((cat) => cat.key !== 'trigger').map((cat) => {
            const list = groupedNodes[cat.key] || []
            if (list.length === 0) return null
            return (
              <div key={cat.key}>
                <CategoryLabel label={cat.label} count={list.length} />
                {renderNodeGrid(list)}
              </div>
            )
          })}
        </div>
      ) : activeTab === 'start' ? (
        /* 开始 Tab：触发器节点 */
        triggerNodes.length === 0 ? (
          <EmptyTip text="暂无开始节点" />
        ) : (
          renderNodeGrid(triggerNodes)
        )
      ) : activeTab === 'tools' ? (
        /* 工具 Tab */
        loadingTools ? (
          <EmptyTip text="加载中…" />
        ) : toolErr ? (
          <div className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-center text-[11px] text-destructive">
            {toolErr}
          </div>
        ) : toolList.length === 0 ? (
          <EmptyTip text="暂无已注册工具" />
        ) : (
          <div className="grid grid-cols-1 gap-1.5">
            {toolList.map((t) => (
              <ToolCard
                key={t.id ?? t.name}
                tool={t}
                onDragStart={(e) => onToolDragStart(e, t.name)}
                onClick={onPick ? () => onPick('tool', t.name) : undefined}
              />
            ))}
          </div>
        )
      ) : (
        /* 收藏 Tab */
        favoriteNodeDefs.length === 0 ? (
          <EmptyTip text="暂无收藏" />
        ) : (
          renderNodeGrid(favoriteNodeDefs)
        )
      )}

      {/* 注册自定义节点入口 */}
      {!hideRegister && (
        <div className="border-t border-border pt-2.5">
          <button
            type="button"
            onClick={() => {
              window.location.href = '/tools'
            }}
            className="flex w-full items-center justify-center gap-2 rounded-lg border border-dashed border-border bg-secondary px-3 py-2 text-[11px] font-medium text-foreground transition hover:border-primary hover:bg-accent hover:text-primary"
          >
            <PlusCircle className="h-3.5 w-3.5" />
            注册自定义节点
          </button>
        </div>
      )}
    </div>
  )
}

export default NodeLibrary
