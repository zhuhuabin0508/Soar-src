// 变量选择器：点开下拉，按节点分组选择上游变量。
// 弹层挂到 document.body。属性面板在右侧时优先向左展开，和 Dify 嵌套变量面板一样；
// 左侧空间不够时再向右，最后才向下或向上，避免挡住下面的表单。

import { useMemo, useState, useRef, useEffect, useLayoutEffect, useCallback } from 'react'
import { createPortal } from 'react-dom'
import { Braces, Search, Variable as VariableIcon, X } from 'lucide-react'
import { useWorkflowStore } from '../store/workflowStore'
import { inputBaseCls } from './property/FormControls'
import { AutoGrowTextarea } from './ui'
import { NODE_OUTPUT_FIELDS, NODE_TYPE_LABELS } from '../constants/nodeOutputs'
import { TypeBadge } from './TypeBadge'
import { workflows as workflowsApi } from '../api/client'

function getUpstreamNodes(nodeId, nodes, edges) {
  const visited = new Set()
  const result = []
  const queue = [nodeId]
  while (queue.length > 0) {
    const current = queue.shift()
    const sources = edges.filter((e) => e.target === current).map((e) => e.source)
    for (const src of sources) {
      if (!visited.has(src)) {
        visited.add(src)
        const node = nodes.find((n) => n.id === src)
        if (node) result.push(node)
        queue.push(src)
      }
    }
  }
  return result
}

function getNodeLabel(node) {
  return (
    node?.data?.label ||
    node?.data?.name ||
    NODE_TYPE_LABELS[node?.type] ||
    node?.type ||
    node?.id
  )
}

function getContainerAncestors(nodeId, nodes) {
  const result = []
  const seen = new Set()
  let current = nodes.find((n) => n.id === nodeId)
  while (current?.parentId && !seen.has(current.parentId)) {
    seen.add(current.parentId)
    const parent = nodes.find((n) => n.id === current.parentId)
    if (!parent) break
    result.push(parent)
    current = parent
  }
  return result
}

function getContainerDescendants(containerId, nodes) {
  const result = []
  const seen = new Set([containerId])
  const queue = [containerId]
  while (queue.length > 0) {
    const current = queue.shift()
    nodes.forEach((n) => {
      if (n.parentId === current && !seen.has(n.id)) {
        seen.add(n.id)
        result.push(n)
        queue.push(n.id)
      }
    })
  }
  return result
}

function buildNodeOutputChildren(n) {
  const declaredOutputs = Array.isArray(n.data?.output_variables) ? n.data.output_variables : []
  let children
  if (declaredOutputs.length > 0) {
    children = declaredOutputs
      .filter((v) => v && (v.name || (typeof v === 'string' && v)))
      .map((v) => {
        const name = typeof v === 'string' ? v : v.name
        const desc = typeof v === 'string' ? '' : v.description || ''
        return {
          name,
          label: desc || name,
          type: typeof v === 'string' ? 'any' : v.type || 'any',
          path: `${n.id}.output.${name}`,
        }
      })
  } else {
    const fields = NODE_OUTPUT_FIELDS[n.type] || [{ field: 'output', label: 'output', type: 'any' }]
    children = fields.map((f) => ({
      name: f.field,
      label: fieldLabel(f.label, f.field),
      type: f.type || 'any',
      path: `${n.id}.${f.field}`,
    }))
  }
  return children
}

export function parseVarPath(value) {
  if (Array.isArray(value)) return value.filter((p) => p != null && p !== '').join('.')
  if (value == null || typeof value === 'number' || typeof value === 'boolean' || typeof value === 'object') return ''
  const text = String(value).trim()
  if (!text) return ''
  const mustache = text.match(/^\{\{\s*([\w.]+)\s*\}\}$/)
  if (mustache) return mustache[1]
  const dollar = text.match(/^\$\{\s*([\w.]+)\s*\}$/)
  if (dollar) return dollar[1]
  if (/^[\w.]+$/.test(text)) return text
  return ''
}

export function wrapVarPath(path, insertStyle = 'mustache') {
  if (!path) return ''
  if (insertStyle === 'dollar') return `\${${path}}`
  if (insertStyle === 'raw') return path
  return `{{${path}}}`
}

export function isSingleVarRef(value) {
  if (Array.isArray(value)) return value.length > 0
  const text = String(value ?? '').trim()
  return /^\{\{\s*[\w.]+\s*\}\}$/.test(text) || /^\$\{\s*[\w.]+\s*\}$/.test(text)
}

function fieldLabel(field, fallback) {
  if (!field) return fallback
  const raw = String(field)
  const cut = raw.indexOf(' (')
  return cut > 0 ? raw.slice(0, cut) : raw
}

function buildVariableTree(currentNodeId, nodes, edges, variables, envVars, varScope = 'upstream') {
  const tree = []

  if (varScope === 'container-children' && currentNodeId) {
    getContainerDescendants(currentNodeId, nodes).forEach((n) => {
      if (n.type === 'iteration-start' || n.type === 'annotation' || n.type === 'group') return
      const children = buildNodeOutputChildren(n)
      if (children.length > 0) {
        tree.push({
          key: n.id,
          label: getNodeLabel(n),
          hint: NODE_TYPE_LABELS[n.type] || n.type,
          children,
        })
      }
    })
    return tree
  }

  const containers = currentNodeId ? getContainerAncestors(currentNodeId, nodes) : []
  containers.forEach((n) => {
    if (n.type === 'iteration') {
      tree.push({
        key: `container-${n.id}`,
        label: getNodeLabel(n),
        hint: '迭代',
        children: [
          { name: 'item', label: '当前这一条', type: 'any', path: `${n.id}.item` },
          { name: 'index', label: '当前下标', type: 'number', path: `${n.id}.index` },
        ],
      })
    } else if (n.type === 'loop') {
      tree.push({
        key: `container-${n.id}`,
        label: getNodeLabel(n),
        hint: '循环',
        children: [
          { name: 'index', label: '当前轮次', type: 'number', path: `${n.id}.index` },
        ],
      })
    }
  })

  const globalVars = Array.isArray(variables) ? variables : []
  if (globalVars.length > 0) {
    tree.push({
      key: 'variables',
      label: '全局变量',
      children: globalVars
        .filter((v) => v && v.name)
        .map((v) => ({
          name: v.name,
          label: v.description || v.name,
          type: v.value_type || 'any',
          path: `variables.${v.name}`,
        })),
    })
  }

  const envList = Array.isArray(envVars) ? envVars.filter((v) => v && v.name) : []
  if (envList.length > 0) {
    tree.push({
      key: 'env',
      label: '环境变量',
      children: envList.map((v) => ({
        name: v.name,
        label: v.description || v.name,
        type: 'string',
        path: `env.${v.name}`,
      })),
    })
  }

  const triggerNode = nodes.find(
    (n) => n.type === 'webhook_trigger' || n.type === 'manual_trigger' || n.type === 'event_trigger' || n.type === 'schedule_trigger'
  )
  if (triggerNode) {
    const payloadChildren = []
    if (triggerNode.type === 'webhook_trigger') {
      const bodyParams = (triggerNode.data?.body_params || []).filter((p) => p.name)
      const queryParams = (triggerNode.data?.query_params || []).filter((p) => p.name)
      payloadChildren.push(
        { name: 'payload', label: '触发数据', type: 'object', path: 'payload' },
        { name: 'body', label: '请求体', type: 'object', path: 'payload.body' },
        { name: 'query', label: '查询参数', type: 'object', path: 'payload.query' },
        { name: 'headers', label: '请求头', type: 'object', path: 'payload.headers' }
      )
      bodyParams.forEach((p) => {
        payloadChildren.push({
          name: p.name,
          label: p.name,
          type: p.type || 'string',
          path: `payload.body.${p.name}`,
        })
      })
      queryParams.forEach((p) => {
        payloadChildren.push({
          name: p.name,
          label: p.name,
          type: p.type || 'string',
          path: `payload.query.${p.name}`,
        })
      })
    } else if (triggerNode.type === 'manual_trigger') {
      const entryForm = (triggerNode.data?.entry_form || []).filter((p) => p.name)
      payloadChildren.push({ name: 'payload', label: '触发数据', type: 'object', path: 'payload' })
      entryForm.forEach((p) => {
        payloadChildren.push({
          name: p.name,
          label: p.name,
          type: p.type || 'string',
          path: `payload.${p.name}`,
        })
      })
    } else {
      payloadChildren.push({ name: 'payload', label: '触发数据', type: 'object', path: 'payload' })
    }
    if (payloadChildren.length > 0) {
      tree.push({
        key: 'payload',
        label: getNodeLabel(triggerNode),
        hint: '触发器',
        children: payloadChildren,
      })
    }
  }

  if (currentNodeId) {
    const upstreamNodes = getUpstreamNodes(currentNodeId, nodes, edges)
    upstreamNodes.forEach((n) => {
      if (n.type === 'iteration-start') return
      const children = buildNodeOutputChildren(n)
      if (children.length > 0) {
        tree.push({
          key: n.id,
          label: getNodeLabel(n),
          hint: NODE_TYPE_LABELS[n.type] || n.type,
          children,
        })
      }
    })
  }

  return tree
}

function describeSelected(value, nodes, variables) {
  const path = parseVarPath(value)
  if (!path) return null
  const parts = path.split('.')
  const head = parts[0]
  const rest = parts.slice(1).join('.')
  if (head === 'env') return { nodeLabel: '环境变量', varName: rest || 'env', type: 'string' }
  if (head === 'variables') {
    const found = (variables || []).find((v) => v && v.name === parts[1])
    return { nodeLabel: '全局变量', varName: rest || parts[1] || 'variables', type: found?.value_type || 'any' }
  }
  if (head === 'payload') return { nodeLabel: '触发器', varName: rest || 'payload', type: rest ? 'any' : 'object' }
  const node = nodes.find((n) => n.id === head)
  if (!node) return { nodeLabel: '', varName: path, type: '' }
  if (parts[1] === 'item') return { nodeLabel: getNodeLabel(node), varName: 'item', type: 'any' }
  if (parts[1] === 'index') return { nodeLabel: getNodeLabel(node), varName: 'index', type: 'number' }
  const declared = Array.isArray(node.data?.output_variables) ? node.data.output_variables : []
  if (parts[1] === 'output' && parts[2] && declared.length > 0) {
    const hit = declared.find((v) => (typeof v === 'string' ? v : v?.name) === parts[2])
    return {
      nodeLabel: getNodeLabel(node),
      varName: parts.slice(2).join('.'),
      type: (hit && typeof hit === 'object' && hit.type) || 'any',
    }
  }
  const fields = NODE_OUTPUT_FIELDS[node.type] || []
  const field = fields.find((f) => f.field === parts[1])
  return {
    nodeLabel: getNodeLabel(node),
    varName: rest || getNodeLabel(node),
    type: field?.type || 'any',
  }
}

function TreeGroup({ group, onPick, filter, selectedPath }) {
  const filterLower = (filter || '').toLowerCase()
  const match = (text) => !filterLower || String(text || '').toLowerCase().includes(filterLower)
  const visible = group.children.filter(
    (c) => match(c.name) || match(c.label) || match(c.path) || match(group.label)
  )
  if (filterLower && visible.length === 0) return null

  return (
    <div className="px-1.5 py-1">
      <div className="flex items-center gap-2 px-2 py-1.5">
        <span className="truncate text-xs font-medium text-foreground">{group.label}</span>
        {group.hint && (
          <span className="shrink-0 text-[11px] text-muted-foreground">{group.hint}</span>
        )}
      </div>
      <div className="flex flex-col gap-0.5">
        {visible.map((child) => {
          const active = selectedPath && child.path === selectedPath
          return (
            <button
              key={child.path}
              type="button"
              onClick={() => onPick(child.path)}
              title={child.path}
              className={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left transition ${
                active ? 'bg-primary/15 text-primary' : 'text-foreground hover:bg-accent'
              }`}
            >
              <VariableIcon className="h-3.5 w-3.5 shrink-0 text-primary" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm leading-5">{child.name}</span>
                {child.label && child.label !== child.name && (
                  <span className="block truncate text-[11px] leading-4 text-muted-foreground">{child.label}</span>
                )}
              </span>
              {child.type && <TypeBadge type={child.type} />}
            </button>
          )
        })}
      </div>
    </div>
  )
}

export function VariablePicker({
  currentNodeId,
  onPick,
  align = 'right',
  field = null,
  insertStyle = 'mustache',
  varScope = 'upstream',
  slash = false,
  slashValue = '',
  onSlashChange,
  slashPlaceholder = "键入 '/' 键快速插入变量",
  slashClassName = '',
  slashRows = 0,
  // 外部 slash 模式：输入框由调用方提供（如带语法高亮的编辑器），
  // 弹层开关、锚点与输入框 ref 均由外部传入
  slashExternal = false,
  slashExternalOpen = false,
  slashExternalClose = null,
  slashExternalAnchor = null,
  slashExternalInput = null,
  embedded = false,
  filterTypes = null,
  emptyText = '暂无可用变量',
}) {
  const nodes = useWorkflowStore((s) => s.nodes)
  const edges = useWorkflowStore((s) => s.edges)
  const variables = useWorkflowStore((s) => s.variables)
  const workflowId = useWorkflowStore((s) => s.workflowId)
  const [envVars, setEnvVars] = useState([])
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState('')
  const [popupStyle, setPopupStyle] = useState(null)
  const ref = useRef(null)
  const popupRef = useRef(null)
  const slashInputRef = useRef(null)
  const slashReplaceRef = useRef(null)

  // 外部 slash 模式：弹层开关交给外部，输入框 / 锚点也用外部传入的
  const isExternal = slash && slashExternal
  const isOpen = isExternal ? !!slashExternalOpen : open
  const closePopup = useCallback(() => {
    if (isExternal) slashExternalClose?.()
    else setOpen(false)
  }, [isExternal, slashExternalClose])

  useEffect(() => {
    let alive = true
    if (!workflowId) {
      setEnvVars([])
      return undefined
    }
    workflowsApi.getEnvVars(workflowId)
      .then((res) => {
        if (!alive) return
        setEnvVars(Array.isArray(res?.items) ? res.items : [])
      })
      .catch(() => {
        if (alive) setEnvVars([])
      })
    return () => {
      alive = false
    }
  }, [workflowId])

  const tree = useMemo(() => {
    const built = buildVariableTree(currentNodeId, nodes, edges, variables, envVars, varScope)
    if (!Array.isArray(filterTypes) || filterTypes.length === 0) return built
    const allow = new Set(filterTypes.map((t) => String(t).toLowerCase()))
    return built
      .map((group) => ({
        ...group,
        children: group.children.filter((child) => allow.has(String(child.type || '').toLowerCase())),
      }))
      .filter((group) => group.children.length > 0)
  }, [currentNodeId, nodes, edges, variables, envVars, varScope, filterTypes])

  const isField = !!field
  const selectedPath = parseVarPath(field?.value)
  const selectedInfo = describeSelected(field?.value, nodes, variables)

  const placePopup = useCallback(() => {
    const el = (isExternal ? slashExternalAnchor?.current : null) || ref.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const pad = 8
    const gap = 6
    if (rect.bottom < pad || rect.top > window.innerHeight - pad) {
      closePopup()
      return
    }
    const width = Math.min(320, window.innerWidth - pad * 2)
    const maxPopupHeight = Math.min(440, window.innerHeight - pad * 2)
    const spaceLeft = rect.left - pad
    const spaceRight = window.innerWidth - rect.right - pad

    let left
    let top
    let maxHeight

    if (spaceLeft >= width + gap || spaceRight >= width + gap) {
      const openLeft = spaceLeft >= width + gap
      left = openLeft ? rect.left - gap - width : rect.right + gap
      maxHeight = maxPopupHeight
      top = rect.top
      if (top + Math.min(maxHeight, 280) > window.innerHeight - pad) {
        top = window.innerHeight - pad - maxHeight
      }
      top = Math.max(pad, top)
    } else {
      left = isField || align === 'left' ? rect.left : rect.right - width
      left = Math.max(pad, Math.min(left, window.innerWidth - width - pad))

      const spaceBelow = window.innerHeight - rect.bottom - pad
      const spaceAbove = rect.top - pad
      let openUp = spaceBelow < 260 && spaceAbove > spaceBelow
      let available = Math.max(0, (openUp ? spaceAbove : spaceBelow) - gap)
      if (available < 180) {
        const other = Math.max(0, (openUp ? spaceBelow : spaceAbove) - gap)
        if (other > available) {
          openUp = !openUp
          available = other
        }
      }
      maxHeight = Math.min(440, available, window.innerHeight - pad * 2)
      top = openUp ? rect.top - gap - maxHeight : rect.bottom + gap
      top = Math.max(pad, Math.min(top, window.innerHeight - maxHeight - pad))
    }

    setPopupStyle((prev) => {
      if (
        prev &&
        prev.left === left &&
        prev.top === top &&
        prev.width === width &&
        prev.maxHeight === maxHeight
      ) {
        return prev
      }
      return { left, width, maxHeight, top }
    })
  }, [align, isField, isExternal, slashExternalAnchor, closePopup])

  useLayoutEffect(() => {
    if (!isOpen) {
      setPopupStyle(null)
      return undefined
    }
    placePopup()
    const onScroll = (e) => {
      if (popupRef.current && popupRef.current.contains(e.target)) return
      placePopup()
    }
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', placePopup)
    return () => {
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('resize', placePopup)
    }
  }, [isOpen, placePopup])

  useEffect(() => {
    if (!isOpen) return undefined
    const onPointer = (e) => {
      const inTrigger =
        (ref.current && ref.current.contains(e.target)) ||
        (isExternal && slashExternalInput?.current && slashExternalInput.current.contains(e.target))
      const inPopup = popupRef.current && popupRef.current.contains(e.target)
      if (!inTrigger && !inPopup) closePopup()
    }
    const onKey = (e) => {
      if (e.key === 'Escape') closePopup()
    }
    document.addEventListener('mousedown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [isOpen, closePopup, isExternal, slashExternalInput])

  useEffect(() => {
    if (!isOpen) setFilter('')
  }, [isOpen])

  const didScrollToSelected = useRef(false)
  useEffect(() => {
    if (!isOpen) {
      didScrollToSelected.current = false
      return
    }
    if (didScrollToSelected.current || !selectedPath || !popupRef.current || !popupStyle) return
    const safe = typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(selectedPath) : selectedPath.replace(/"/g, '')
    const btn = popupRef.current.querySelector(`button[title="${safe}"]`)
    const list = popupRef.current.querySelector('.overflow-y-auto')
    if (btn && list) {
      const listRect = list.getBoundingClientRect()
      const btnRect = btn.getBoundingClientRect()
      if (btnRect.top < listRect.top) list.scrollTop -= listRect.top - btnRect.top
      else if (btnRect.bottom > listRect.bottom) list.scrollTop += btnRect.bottom - listRect.bottom
    }
    didScrollToSelected.current = true
  }, [isOpen, selectedPath, popupStyle])

  const handlePick = (path) => {
    const insert = wrapVarPath(path, insertStyle)
    if (slash) {
      const text = String(slashValue ?? '')
      const el = isExternal ? slashExternalInput?.current : slashInputRef.current
      const caret = el?.selectionStart ?? text.length
      let slashAt = null
      if (isExternal) {
        // 外部模式没有内部检测：取光标前最近一个 '/'（即刚键入的那个）
        for (let i = Math.min(caret, text.length) - 1; i >= 0; i--) {
          if (text[i] === '/') {
            slashAt = i
            break
          }
        }
      } else {
        slashAt = slashReplaceRef.current
      }
      const replaceSlash = slashAt != null && text[slashAt] === '/'
      const start = replaceSlash ? slashAt : caret
      const end = replaceSlash ? slashAt + 1 : start
      const next = text.slice(0, start) + insert + text.slice(end)
      onSlashChange?.(next)
      slashReplaceRef.current = null
      closePopup()
      requestAnimationFrame(() => {
        if (!el) return
        const pos = start + insert.length
        try {
          el.focus()
          el.setSelectionRange(pos, pos)
        } catch {
          /* 忽略 */
        }
      })
      return
    }
    onPick?.(insert)
    closePopup()
  }

  const popup =
    isOpen && popupStyle
      ? createPortal(
          <div
            ref={popupRef}
            className="fixed z-modal flex flex-col overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-2xl"
            style={{
              top: popupStyle.top,
              left: popupStyle.left,
              width: popupStyle.width,
              maxHeight: popupStyle.maxHeight,
            }}
          >
            <div className="shrink-0 border-b border-border p-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                <input
                  autoFocus
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                  placeholder="搜索变量"
                  className={`${inputBaseCls} h-8 w-full pl-8 text-sm`}
                />
              </div>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto py-1">
              {tree.length === 0 ? (
                <div className="px-3 py-8 text-center text-sm text-muted-foreground">{emptyText}</div>
              ) : (
                tree.map((group) => (
                  <TreeGroup
                    key={group.key}
                    group={group}
                    onPick={handlePick}
                    filter={filter}
                    selectedPath={selectedPath}
                  />
                ))
              )}
            </div>
          </div>,
          document.body
        )
      : null

  // 外部 slash 模式：不渲染触发元素，只挂变量下拉弹层
  if (isExternal) return popup

  return (
    <div className={field || slash ? 'relative min-w-0 flex-1' : 'relative shrink-0'} ref={ref}>
      {slash ? (
        slashRows > 1 ? (
          <textarea
            ref={slashInputRef}
            className={slashClassName}
            placeholder={slashPlaceholder}
            rows={slashRows}
            value={slashValue ?? ''}
            onChange={(e) => {
              const next = e.target.value
              const prev = String(slashValue ?? '')
              const caret = e.target.selectionStart ?? next.length
              onSlashChange?.(next)
              if (next.length === prev.length + 1 && caret > 0 && next[caret - 1] === '/') {
                slashReplaceRef.current = caret - 1
                setOpen(true)
              }
            }}
          />
        ) : (
          <input
            ref={slashInputRef}
            className={slashClassName}
            placeholder={slashPlaceholder}
            value={slashValue ?? ''}
            onChange={(e) => {
              const next = e.target.value
              const prev = String(slashValue ?? '')
              const caret = e.target.selectionStart ?? next.length
              onSlashChange?.(next)
              if (next.length === prev.length + 1 && caret > 0 && next[caret - 1] === '/') {
                slashReplaceRef.current = caret - 1
                setOpen(true)
              }
            }}
          />
        )
      ) : field ? (
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          className={
            embedded
              ? 'group flex h-8 w-full min-w-0 items-center gap-1 overflow-hidden bg-transparent px-2 text-left'
              : `${inputBaseCls} group flex h-8 w-full min-w-0 items-center gap-1 overflow-hidden px-2 text-left`
          }
        >
          {selectedInfo ? (
            <>
              <VariableIcon className="h-3.5 w-3.5 shrink-0 text-primary" />
              {selectedInfo.nodeLabel ? (
                <>
                  <span className="min-w-0 truncate text-xs text-muted-foreground">{selectedInfo.nodeLabel}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">/</span>
                </>
              ) : null}
              <span className="shrink-0 truncate text-xs font-medium text-primary">{selectedInfo.varName}</span>
              {selectedInfo.type ? (
                <span className="ml-auto shrink-0 pl-1 text-[11px] text-muted-foreground">{selectedInfo.type}</span>
              ) : null}
              <span
                role="button"
                tabIndex={0}
                title="清除"
                className="flex h-5 w-5 shrink-0 items-center justify-center rounded text-muted-foreground opacity-0 transition hover:bg-accent hover:text-foreground group-hover:opacity-100"
                onClick={(e) => {
                  e.stopPropagation()
                  onPick('')
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    e.stopPropagation()
                    onPick('')
                  }
                }}
              >
                <X className="h-3 w-3" />
              </span>
            </>
          ) : (
            <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{field.placeholder || '选择变量'}</span>
          )}
        </button>
      ) : (
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          title="选择变量"
          className={
            embedded
              ? 'flex h-8 w-7 items-center justify-center text-muted-foreground transition hover:text-primary'
              : 'flex h-[34px] w-8 items-center justify-center rounded-lg border border-input bg-background text-muted-foreground transition hover:border-primary/50 hover:text-primary'
          }
        >
          <Braces className="h-4 w-4" />
        </button>
      )}
      {popup}
    </div>
  )
}

export function VariableBindField({
  label,
  value,
  onChange,
  currentNodeId,
  placeholder,
  constantPlaceholder,
  hint,
  required,
  insertStyle = 'mustache',
  rows,
}) {
  const selected = isSingleVarRef(value) || Array.isArray(value)
  const [constMode, setConstMode] = useState(() => !!value && !selected)

  useEffect(() => {
    setConstMode(!!value && !selected)
  }, [value, selected])

  return (
    <div>
      {label && (
        <label className="mb-1 block text-xs font-medium text-muted-foreground">
          {label}
          {required ? <span className="text-destructive">*</span> : null}
        </label>
      )}
      <div className={`flex min-w-0 overflow-hidden rounded-lg border border-input bg-background ${rows && rows > 1 ? 'items-stretch' : 'h-8 items-center'}`}>
        <select
          className="h-8 w-auto min-w-[84px] shrink-0 border-0 border-r border-input bg-transparent px-1.5 text-xs text-foreground outline-none"
          value={constMode ? 'constant' : 'variable'}
          onChange={(e) => {
            const nextConst = e.target.value === 'constant'
            if (nextConst === constMode) return
            setConstMode(nextConst)
            onChange('')
          }}
        >
          <option value="variable">变量</option>
          <option value="constant">固定值</option>
        </select>
        <div className="min-w-0 flex-1">
          {constMode ? (
            <VariableField
              value={value ?? ''}
              onChange={onChange}
              placeholder={constantPlaceholder || placeholder || '输入固定值'}
              rows={rows}
              currentNodeId={currentNodeId}
              insertStyle={insertStyle}
              embedded
              showPicker={false}
            />
          ) : (
            <VariablePicker
              currentNodeId={currentNodeId}
              align="left"
              insertStyle={insertStyle}
              embedded
              field={{ value: value ?? '', placeholder: placeholder || '选择变量' }}
              onPick={(next) => {
                onChange(next)
                if (next) setConstMode(false)
              }}
            />
          )}
        </div>
      </div>
      {hint && <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{hint}</p>}
    </div>
  )
}

export function VariableField({
  label,
  value,
  onChange,
  placeholder,
  hint,
  rows,
  currentNodeId,
  multiline = false,
  insertStyle = 'mustache',
  embedded = false,
  showPicker = true,
}) {
  const inputRef = useRef(null)
  const isMultiline = multiline || (rows && rows > 1)

  const insertVariable = (insert) => {
    const el = inputRef.current
    if (!el) {
      onChange(value ? `${value} ${insert}` : insert)
      return
    }
    const start = el.selectionStart ?? value?.length ?? 0
    const end = el.selectionEnd ?? value?.length ?? 0
    const newValue = (value || '').slice(0, start) + insert + (value || '').slice(end)
    onChange(newValue)
    requestAnimationFrame(() => {
      try {
        el.focus()
        el.setSelectionRange(start + insert.length, start + insert.length)
      } catch {
        /* 忽略 */
      }
    })
  }

  return (
    <div>
      {label && (
        <label className="mb-1 block text-xs font-medium text-muted-foreground">
          {label}
        </label>
      )}
      <div className={`flex ${embedded ? 'items-center' : 'items-start gap-1.5'}`}>
        <div className="min-w-0 flex-1">
          {isMultiline ? (
            <AutoGrowTextarea
              ref={inputRef}
              className={embedded ? 'w-full resize-y bg-transparent px-2 py-1.5 font-mono text-xs text-foreground outline-none placeholder:text-muted-foreground' : `${inputBaseCls} w-full resize-y font-mono`}
              rows={rows || 4}
              placeholder={placeholder}
              value={value ?? ''}
              onChange={(e) => onChange(e.target.value)}
            />
          ) : (
            <input
              ref={inputRef}
              className={embedded ? 'h-8 w-full bg-transparent px-2 text-xs text-foreground outline-none placeholder:text-muted-foreground' : `${inputBaseCls} w-full`}
              placeholder={placeholder}
              value={value ?? ''}
              onChange={(e) => onChange(e.target.value)}
            />
          )}
        </div>
        {showPicker !== false && (
          <div className={isMultiline ? 'pt-[2px]' : ''}>
            <VariablePicker currentNodeId={currentNodeId} insertStyle={insertStyle} onPick={insertVariable} embedded={embedded} />
          </div>
        )}
      </div>
      {hint && <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{hint}</p>}
    </div>
  )
}

const FILE_VAR_TYPES = ['file', 'array[file]']

export function normalizeAttachmentRefs(value) {
  const raw = Array.isArray(value)
    ? value
    : typeof value === 'string' && value.trim()
      ? [value.trim()]
      : []
  return raw
    .map((item) => (typeof item === 'string' ? item.trim() : ''))
    .filter((item) => isSingleVarRef(item))
}

export function FileAttachmentField({ value, onChange, currentNodeId }) {
  const saved = Array.isArray(value) ? value.map((item) => (typeof item === 'string' ? item : '')) : normalizeAttachmentRefs(value)
  const rows = saved.length > 0 ? saved : ['']

  const commit = (next) => onChange(next)

  return (
    <div className="flex flex-col gap-1.5">
      {rows.map((row, idx) => (
        <div key={idx} className="flex items-center gap-1.5">
          <VariablePicker
            currentNodeId={currentNodeId}
            align="left"
            insertStyle="dollar"
            filterTypes={FILE_VAR_TYPES}
            emptyText="上游没有文件变量"
            field={{ value: row, placeholder: '选择文件变量' }}
            onPick={(next) => {
              const copy = rows.slice()
              copy[idx] = next || ''
              commit(copy)
            }}
          />
          <button
            type="button"
            title="删除附件"
            onClick={() => commit(saved.filter((_, i) => i !== idx))}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-border text-muted-foreground hover:border-destructive hover:text-destructive"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      ))}
      <button
        type="button"
        onClick={() => commit([...(saved.length > 0 ? saved : ['']), ''])}
        className="w-full rounded-lg border border-dashed border-border py-1.5 text-xs text-muted-foreground hover:border-primary hover:text-primary"
      >
        添加附件
      </button>
    </div>
  )
}

export function ToolStringParamField({
  label,
  value,
  onChange,
  currentNodeId,
  required,
}) {
  const text = value == null ? '' : String(value)
  const selected = isSingleVarRef(text)
  return (
    <div>
      {label && (
        <label className="mb-1 block text-xs font-medium text-muted-foreground">
          {label}
          {required ? <span className="text-destructive">*</span> : null}
        </label>
      )}
      {selected ? (
        <VariablePicker
          currentNodeId={currentNodeId}
          align="left"
          insertStyle="dollar"
          field={{ value: text, placeholder: "键入 '/' 键快速插入变量" }}
          onPick={(next) => onChange(next || '')}
        />
      ) : (
        <SlashVarInput
          value={text}
          onChange={onChange}
          currentNodeId={currentNodeId}
          insertStyle="dollar"
          className={`${inputBaseCls} h-8 w-full`}
        />
      )}
    </div>
  )
}

export function SlashVarInput({
  value,
  onChange,
  currentNodeId,
  placeholder = "键入 '/' 键快速插入变量",
  insertStyle = 'dollar',
  className = '',
  rows = 0,
}) {
  return (
    <VariablePicker
      slash
      slashValue={value ?? ''}
      onSlashChange={onChange}
      slashPlaceholder={placeholder}
      slashClassName={className}
      slashRows={rows}
      currentNodeId={currentNodeId}
      insertStyle={insertStyle}
      align="left"
    />
  )
}

// 外部 slash 模式封装：输入框由外部提供（如带语法高亮的编辑器），
// 外部检测到键入 '/' 后把 open 置真，本组件只负责变量下拉与插入
export function SlashVarPopup({
  open,
  onClose,
  value,
  onChange,
  anchorRef,
  inputRef,
  currentNodeId,
  insertStyle = 'mustache',
}) {
  return (
    <VariablePicker
      slash
      slashExternal
      slashExternalOpen={open}
      slashExternalClose={onClose}
      slashExternalAnchor={anchorRef}
      slashExternalInput={inputRef}
      slashValue={value ?? ''}
      onSlashChange={onChange}
      currentNodeId={currentNodeId}
      insertStyle={insertStyle}
      align="left"
    />
  )
}

export default VariablePicker
