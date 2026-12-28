import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown, ChevronRight, Search, X } from 'lucide-react'
import { buildOrgTree, flattenOrgTree, orgAncestorIds, orgCodeText } from '../utils/orgNodes'

function emitChange(onChange, value) {
  onChange?.({ target: { value }, stopPropagation() {} })
}

export default function OrgTreeSelect({
  items,
  value,
  onChange,
  disabled = false,
  placeholder = '请选择',
  emptyLabel = '',
  size = 'md',
  variant = 'field',
  block = true,
  className = '',
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState(() => new Set())
  const btnRef = useRef(null)
  const searchRef = useRef(null)
  const [pos, setPos] = useState({ top: 0, left: 0, width: 280, placement: 'below', bottom: 0, maxHeight: 320 })

  const { roots, byId } = useMemo(() => buildOrgTree(items), [items])
  const flat = useMemo(() => flattenOrgTree(roots), [roots])
  const selected = value === '' || value == null ? null : byId.get(Number(value)) || byId.get(value)
  const kw = query.trim().toLowerCase()

  const visibleRows = useMemo(() => {
    if (kw) {
      return flat
        .filter((node) => (
          node.name.toLowerCase().includes(kw)
          || node.path.toLowerCase().includes(kw)
          || orgCodeText(node).toLowerCase().includes(kw)
        ))
        .map((node) => ({ node, searching: true }))
    }
    const rows = []
    const walk = (nodes) => {
      for (const node of nodes) {
        rows.push({ node, searching: false })
        if (node.children.length && expanded.has(node.id)) walk(node.children)
      }
    }
    walk(roots)
    return rows
  }, [kw, flat, roots, expanded])

  const close = () => {
    setOpen(false)
    setQuery('')
  }

  const openMenu = () => {
    if (disabled || !btnRef.current) return
    const rect = btnRef.current.getBoundingClientRect()
    const width = Math.max(rect.width, 320)
    let left = rect.left
    if (left + width > window.innerWidth - 8) left = Math.max(8, window.innerWidth - width - 8)
    const menuH = 320
    const placement = rect.bottom + 4 + menuH > window.innerHeight - 8 ? 'above' : 'below'
    setPos({
      top: rect.bottom + 4,
      bottom: window.innerHeight - rect.top + 4,
      left,
      width,
      placement,
      maxHeight: placement === 'above' ? Math.max(180, rect.top - 12) : Math.max(180, window.innerHeight - rect.bottom - 12),
    })
    const next = new Set(roots.map((node) => node.id))
    if (selected) orgAncestorIds(selected, byId).forEach((id) => next.add(id))
    setExpanded(next)
    setQuery('')
    setOpen(true)
  }

  useEffect(() => {
    if (open) searchRef.current?.focus()
  }, [open])

  useEffect(() => {
    if (!open) return undefined
    const onDoc = (e) => {
      if (btnRef.current?.contains(e.target)) return
      if (e.target.closest?.('[data-org-tree-menu]')) return
      close()
    }
    const onKey = (e) => { if (e.key === 'Escape') close() }
    const onScroll = (e) => {
      if (e.target?.closest?.('[data-org-tree-menu]')) return
      close()
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    document.addEventListener('scroll', onScroll, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('resize', close)
    }
  }, [open])

  const toggleExpand = (id) => {
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const pick = (nextValue) => {
    close()
    if (String(nextValue) === String(value ?? '')) return
    emitChange(onChange, nextValue)
  }

  const triggerSizeCls = size === 'lg'
    ? 'h-9 py-0 pl-2.5 pr-9 text-sm'
    : size === 'sm'
      ? 'h-7 py-0 pl-2 pr-7 text-xs'
      : 'h-8 py-0 pl-2.5 pr-8 text-sm'
  const chrome = variant === 'input'
    ? 'border-border bg-background text-foreground hover:border-primary/45 focus:border-primary'
    : 'border-border bg-secondary text-secondary-foreground hover:bg-accent focus:border-primary'
  const display = selected?.path || (emptyLabel && (value === '' || value == null) ? emptyLabel : placeholder)
  const empty = !selected

  return (
    <div className={`relative inline-flex items-center ${block ? 'w-full' : ''} ${className}`}>
      <button
        ref={btnRef}
        type="button"
        disabled={disabled}
        title={selected?.path || undefined}
        onClick={() => (open ? close() : openMenu())}
        className={`inline-flex flex-1 items-center rounded-md border text-left outline-none transition disabled:cursor-not-allowed disabled:opacity-60 ${chrome} ${triggerSizeCls} ${block ? 'w-full' : ''} ${empty ? 'text-muted-foreground' : ''}`}
      >
        <span className="block min-w-0 flex-1 truncate">{display}</span>
      </button>
      <ChevronDown
        className={`pointer-events-none absolute top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground transition ${size === 'lg' ? 'right-2.5' : 'right-2'} ${open ? 'rotate-180' : ''}`}
      />
      {open && createPortal(
        <div
          data-org-tree-menu
          data-allow-scroll
          className="fixed z-[10000] overflow-hidden rounded-md border border-border bg-card text-foreground shadow-2xl"
          style={{
            left: pos.left,
            width: pos.width,
            ...(pos.placement === 'above'
              ? { bottom: pos.bottom, maxHeight: pos.maxHeight }
              : { top: pos.top, maxHeight: pos.maxHeight }),
          }}
          role="tree"
        >
          <div className="border-b border-border bg-card px-1.5 py-1.5">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                ref={searchRef}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape') {
                    e.stopPropagation()
                    close()
                  } else if (e.key === 'Enter') {
                    const first = visibleRows[0]
                    if (first) pick(String(first.node.id))
                  }
                }}
                placeholder="搜索部门名称…"
                aria-label="搜索部门名称"
                autoComplete="off"
                className="h-7 w-full rounded border border-input bg-background pl-7 pr-7 text-xs text-foreground outline-none transition placeholder:text-muted-foreground focus:border-primary"
              />
              {query && (
                <button
                  type="button"
                  aria-label="清空搜索"
                  onClick={() => {
                    setQuery('')
                    searchRef.current?.focus()
                  }}
                  className="absolute right-1 top-1/2 flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded text-muted-foreground transition hover:bg-accent hover:text-foreground"
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>
          </div>
          <div className="overflow-y-auto overscroll-contain py-1" style={{ maxHeight: Math.max(120, pos.maxHeight - 44) }}>
            {emptyLabel ? (
              <button
                type="button"
                onClick={() => pick('')}
                className={`flex w-full items-center px-3 py-1.5 text-left text-xs transition ${
                  !selected ? 'bg-primary/20 text-primary' : 'text-muted-foreground hover:bg-accent'
                }`}
              >
                {emptyLabel}
              </button>
            ) : null}
            {visibleRows.map(({ node, searching }) => {
              const active = String(node.id) === String(value ?? '')
              const hasChildren = node.children.length > 0
              const isOpen = expanded.has(node.id)
              return (
                <div
                  key={node.id}
                  className={`flex w-full items-start gap-0.5 pr-2 ${active ? 'bg-primary/20' : 'hover:bg-accent'}`}
                  style={{ paddingLeft: searching ? 8 : 6 + node.depth * 16 }}
                >
                  {searching ? (
                    <span className="mt-1.5 h-5 w-5 shrink-0" />
                  ) : (
                    <button
                      type="button"
                      aria-label={hasChildren ? (isOpen ? '收起下级' : '展开下级') : undefined}
                      disabled={!hasChildren}
                      onClick={(e) => {
                        e.stopPropagation()
                        if (hasChildren) toggleExpand(node.id)
                      }}
                      className={`mt-0.5 flex h-6 w-5 shrink-0 items-center justify-center rounded text-muted-foreground ${
                        hasChildren ? 'hover:bg-background hover:text-foreground' : 'invisible'
                      }`}
                    >
                      {hasChildren && (isOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />)}
                    </button>
                  )}
                  <button
                    type="button"
                    role="treeitem"
                    aria-selected={active}
                    title={node.path}
                    onClick={() => pick(String(node.id))}
                    className={`min-w-0 flex-1 py-1.5 text-left text-xs ${active ? 'text-primary' : 'text-foreground'}`}
                  >
                    <span className="block truncate">{node.name}</span>
                    {searching && node.depth > 0 ? (
                      <span className="mt-0.5 block truncate text-[11px] text-muted-foreground">{node.path}</span>
                    ) : null}
                  </button>
                </div>
              )
            })}
            {visibleRows.length === 0 && (
              <div className="px-3 py-2 text-xs text-muted-foreground">无匹配部门</div>
            )}
          </div>
        </div>,
        document.body,
      )}
    </div>
  )
}
