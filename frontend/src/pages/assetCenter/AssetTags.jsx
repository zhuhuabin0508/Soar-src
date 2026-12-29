import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Box, Cpu, HardDrive, HelpCircle, Monitor, Network, Printer, RefreshCw, Server, Shield, Wifi,
} from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { toast } from '../../store/toastStore'
import { hasPermission } from '../../utils/permissions'
import {
  Badge, Card, ErrorState, PageContainer, PageHeader, Skeleton,
} from '../../components/ui'

const CATEGORY_ICONS = {
  VM: Server,
  PHYSICAL: HardDrive,
  SECURITY: Shield,
  NETWORK: Network,
  TERMINAL: Monitor,
  STORAGE: Box,
  PERIPHERAL: Printer,
  IOT: Wifi,
  UNKNOWN: HelpCircle,
}

export default function AssetTags() {
  const canEdit = hasPermission('asset_list', 'edit')
  const [items, setItems] = useState([])
  const [activeId, setActiveId] = useState(null)
  const [name, setName] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await assetV7Api.categories({ include_disabled: true })
      const next = res.items || []
      setItems(next)
      setActiveId((current) => current || next[0]?.id || null)
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const active = useMemo(
    () => items.find((item) => item.id === activeId) || items[0] || null,
    [items, activeId],
  )

  const summary = useMemo(() => {
    const children = items.flatMap((item) => item.children || [])
    return {
      types: items.length,
      active: children.filter((item) => item.status === 'ACTIVE').length,
      disabled: children.filter((item) => item.status !== 'ACTIVE').length,
    }
  }, [items])

  const activeCount = (active?.children || []).filter((item) => item.status === 'ACTIVE').length

  const addChild = async () => {
    if (!active) return
    const text = name.trim()
    if (!text) {
      toast.error('请填写细分类型名称')
      return
    }
    setSaving(true)
    try {
      await assetV7Api.createCategory({ parent_id: active.id, name: text })
      setName('')
      toast.success('已添加，认领、录入和导入会使用这个细分类型')
      await load()
    } catch (e) {
      toast.error(e.message || '添加失败')
    } finally {
      setSaving(false)
    }
  }

  const toggleChild = async (child) => {
    const next = child.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE'
    try {
      await assetV7Api.updateCategory(child.id, { status: next })
      toast.success(next === 'ACTIVE' ? '已启用' : '已停用，认领和导入不再出现这一项')
      await load()
    } catch (e) {
      toast.error(e.message || '更新失败')
    }
  }

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={load} /></PageContainer>
  }

  return (
    <PageContainer>
      <PageHeader
        title="分类标签"
        extra={<span className="text-xs text-muted-foreground">认领、资产录入和导入共用这里的资产类型与细分类型</span>}
        actions={
          <button type="button" className="btn-secondary btn-sm" onClick={load} disabled={loading}>
            <RefreshCw className={`mr-1 h-4 w-4 ${loading ? 'animate-spin' : ''}`} /> 刷新
          </button>
        }
      />

      {loading && items.length === 0 ? (
        <Skeleton lines={6} className="mt-4" />
      ) : (
        <>
          <div className="grid grid-cols-3 gap-3">
            <div className="rounded-xl border border-border bg-card px-4 py-3">
              <div className="truncate text-xs text-muted-foreground">资产类型</div>
              <div className="mt-1 text-xl font-semibold tabular-nums">{summary.types}</div>
            </div>
            <div className="rounded-xl border border-border bg-card px-4 py-3">
              <div className="truncate text-xs text-muted-foreground">启用细分</div>
              <div className="mt-1 text-xl font-semibold tabular-nums text-primary">{summary.active}</div>
            </div>
            <div className="rounded-xl border border-border bg-card px-4 py-3">
              <div className="truncate text-xs text-muted-foreground">已停用</div>
              <div className="mt-1 text-xl font-semibold tabular-nums">{summary.disabled}</div>
            </div>
          </div>

          <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-[240px_minmax(0,1fr)]">
            <div className="flex gap-2 overflow-x-auto pb-1 [scrollbar-width:none] lg:hidden [&::-webkit-scrollbar]:hidden">
              {items.map((item) => {
                const selected = active?.id === item.id
                const enabled = (item.children || []).filter((child) => child.status === 'ACTIVE').length
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setActiveId(item.id)}
                    className={`shrink-0 rounded-full border px-3 py-1.5 text-sm ${
                      selected ? 'border-primary bg-primary/10 font-medium text-primary' : 'border-border bg-card text-foreground'
                    }`}
                  >
                    {item.name}
                    <span className="ml-1.5 tabular-nums text-xs text-muted-foreground">{enabled}</span>
                  </button>
                )
              })}
            </div>

            <Card className="hidden h-fit lg:block" bodyClassName="p-2">
              <div className="px-2 pb-2 pt-1 text-xs font-medium text-muted-foreground">资产类型</div>
              <div className="space-y-1">
                {items.map((item) => {
                  const Icon = CATEGORY_ICONS[item.code] || Cpu
                  const selected = active?.id === item.id
                  const enabled = (item.children || []).filter((child) => child.status === 'ACTIVE').length
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => setActiveId(item.id)}
                      className={`flex w-full items-center gap-3 rounded-xl px-2.5 py-2 text-left transition ${
                        selected ? 'bg-primary/10 text-primary' : 'text-foreground hover:bg-muted'
                      }`}
                    >
                      <span className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ${
                        selected ? 'bg-primary text-primary-foreground' : 'bg-muted text-muted-foreground'
                      }`}>
                        <Icon className="h-4 w-4" />
                      </span>
                      <span className="min-w-0 flex-1 truncate text-sm font-medium">{item.name}</span>
                      <span className="rounded-full bg-muted px-2 py-0.5 text-xs tabular-nums text-muted-foreground">
                        {enabled}
                      </span>
                    </button>
                  )
                })}
              </div>
            </Card>

            <Card bodyClassName="p-0">
              <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-4">
                <div className="min-w-0">
                  <div className="text-base font-semibold">{active?.name || '细分类型'}</div>
                  <div className="mt-1 text-xs leading-5 text-muted-foreground">
                    启用 {activeCount} 项，停用后认领和导入不再出现
                  </div>
                </div>
                <Badge variant="info" className="shrink-0 whitespace-nowrap">{active?.children?.length || 0} 项</Badge>
              </div>

              {canEdit && (
                <div className="flex items-center gap-2 border-b border-border bg-muted/40 px-4 py-3">
                  <input
                    className="input-base h-9 min-w-0 flex-1"
                    maxLength={64}
                    placeholder="新增细分类型"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') addChild() }}
                  />
                  <button type="button" className="btn-primary btn-sm h-9 shrink-0 px-4" onClick={addChild} disabled={saving}>
                    添加
                  </button>
                </div>
              )}

              <div className="grid grid-cols-1 gap-2.5 p-4 sm:grid-cols-2 2xl:grid-cols-3">
                {(active?.children || []).map((child) => {
                  const enabled = child.status === 'ACTIVE'
                  return (
                    <div
                      key={child.id}
                      className={`flex items-center justify-between gap-3 rounded-xl border px-3 py-3 ${
                        enabled ? 'border-border bg-card' : 'border-dashed border-border bg-muted/50'
                      }`}
                    >
                      <div className="min-w-0">
                        <div className={`truncate text-sm font-medium ${enabled ? 'text-foreground' : 'text-muted-foreground'}`}>
                          {child.name}
                        </div>
                        <div className="mt-1">
                          <Badge variant={enabled ? 'success' : 'neutral'}>{enabled ? '启用' : '停用'}</Badge>
                        </div>
                      </div>
                      {canEdit && (
                        <button
                          type="button"
                          className={`shrink-0 rounded-lg px-2.5 py-1 text-xs ${
                            enabled
                              ? 'text-muted-foreground hover:bg-muted hover:text-foreground'
                              : 'bg-primary/10 text-primary hover:bg-primary/15'
                          }`}
                          onClick={() => toggleChild(child)}
                        >
                          {enabled ? '停用' : '启用'}
                        </button>
                      )}
                    </div>
                  )
                })}
                {(active?.children || []).length === 0 && (
                  <div className="col-span-full rounded-xl border border-dashed border-border px-4 py-8 text-center text-sm text-muted-foreground">
                    这个资产类型下还没有细分类型
                  </div>
                )}
              </div>
            </Card>
          </div>
        </>
      )}
    </PageContainer>
  )
}
