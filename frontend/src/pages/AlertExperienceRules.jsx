// 运营规则 › 经验规则：安全专家人工纠正安全GPT分析结果后沉淀的规则
// - 自动分类存储：运营规则库（按标准告警字段精确匹配）/ 知识库（按特征关键词匹配）
// - 调用效果：规则被后续告警分析调用的次数、GPT 结论采纳规则的次数与采纳率
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Eye, RefreshCw } from 'lucide-react'
import { alertExperienceRuleApi } from '../api/alert'
import { ExperienceRuleCard, RISK_VARIANT } from '../components/AlertGptCorrection'
import { Modal } from '../components/Dialog'
import { Badge, Button, Card, DataTable, Pagination, SearchInput } from '../components/ui'
import { toast } from '../store/toastStore'
import { hasPermission } from '../utils/permissions'

const LIBRARY_TABS = [
  { key: '', label: '全部' },
  { key: 'ops_rule', label: '运营规则库' },
  { key: 'knowledge', label: '知识库' },
]
const fmtTime = (t) => (t ? String(t).replace('T', ' ').slice(0, 16) : '--')
const pct = (value) => (value == null ? '--' : `${Math.round(value * 100)}%`)

function StatTile({ label, value, hint }) {
  return (
    <div className="min-w-0 rounded-md border border-border bg-muted/30 px-3 py-2">
      <div className="truncate text-xs text-muted-foreground" title={hint || label}>{label}</div>
      <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-foreground">{value}</div>
    </div>
  )
}

// 近 14 天趋势：每日规则调用次数（浅色）与其中被 GPT 采纳的次数（主色）
function EffectTrend({ trend = [] }) {
  const max = Math.max(1, ...trend.map((day) => day.hits))
  return (
    <div className="rounded-md border border-border bg-background p-3">
      <div className="mb-2 flex items-center gap-3 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">近 14 天规则调用趋势</span>
        <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-primary/30" />调用次数</span>
        <span className="inline-flex items-center gap-1"><span className="h-2 w-2 rounded-sm bg-primary" />其中结论被采纳</span>
      </div>
      <div className="flex h-16 items-end gap-1">
        {trend.map((day) => (
          <div
            key={day.date}
            className="group relative flex h-full flex-1 flex-col justify-end"
            title={`${day.date}：新增规则 ${day.rules} 条，调用 ${day.hits} 次，结论被采纳 ${day.adopted} 次`}
          >
            <div className="w-full rounded-sm bg-primary/30 transition-colors group-hover:bg-primary/50" style={{ height: `${(day.hits / max) * 100}%` }} />
            <div
              className="absolute bottom-0 left-0 w-full rounded-sm bg-primary"
              style={{ height: `${(day.adopted / max) * 100}%` }}
            />
          </div>
        ))}
      </div>
      <div className="mt-1 flex gap-1 text-[10px] text-muted-foreground">
        {trend.map((day, index) => (
          <span key={day.date} className="flex-1 truncate text-center">{index % 2 === 0 || index === trend.length - 1 ? day.date.slice(5) : ''}</span>
        ))}
      </div>
    </div>
  )
}

function Toggle({ checked, disabled, onChange }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={(e) => { e.stopPropagation(); if (!disabled) onChange(!checked) }}
      className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
        checked ? 'bg-primary' : 'bg-input'
      } ${disabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer hover:opacity-80'}`}
      title={disabled ? '无编辑权限' : checked ? '停用后不再用于后续告警分析' : '点击启用'}
    >
      <span className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${checked ? 'translate-x-[18px]' : 'translate-x-0.5'}`} />
    </button>
  )
}

const LIBRARY_VARIANT = { ops_rule: 'info', knowledge: 'neutral' }

export default function AlertExperienceRules() {
  const canEdit = hasPermission('alert_ops_rule', 'edit')
  const [items, setItems] = useState([])
  const [total, setTotal] = useState(0)
  const [stats, setStats] = useState(null)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [keyword, setKeyword] = useState('')
  const [library, setLibrary] = useState('')
  const [togglingId, setTogglingId] = useState(null)
  const [viewing, setViewing] = useState(null)
  const [hits, setHits] = useState([])
  const [hitsLoading, setHitsLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await alertExperienceRuleApi.list({ library, keyword: keyword.trim(), page, page_size: pageSize })
      setItems(data.items || [])
      setTotal(data.total || 0)
      setStats(data.stats || null)
    } catch (err) {
      toast.error(err.message || '加载经验规则失败')
    } finally {
      setLoading(false)
    }
  }, [library, keyword, page, pageSize])

  useEffect(() => { load() }, [load])

  const switchLibrary = (key) => {
    setLibrary(key)
    setPage(1)
  }

  const toggle = async (row) => {
    setTogglingId(row.id)
    try {
      await alertExperienceRuleApi.toggle(row.id)
      toast.success(row.enabled ? '规则已停用，不再用于后续告警分析' : '规则已启用')
      load()
    } catch (err) {
      toast.error(err.message || '操作失败')
    } finally {
      setTogglingId(null)
    }
  }

  // 查看规则详情与调用记录
  const view = async (row) => {
    setViewing(row)
    setHits([])
    setHitsLoading(true)
    try {
      const data = await alertExperienceRuleApi.hits(row.id)
      setHits(data.items || [])
    } catch (err) {
      toast.error(err.message || '调用记录加载失败')
    } finally {
      setHitsLoading(false)
    }
  }

  const columns = useMemo(() => [
    {
      key: 'name', header: '规则名称', width: '220px',
      render: (row) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-foreground" title={row.name}>{row.name}</div>
          <div className="truncate text-[11px] text-muted-foreground" title={`来源告警 #${row.alert_id}`}>来源：{row.alert_name || `告警 #${row.alert_id}`}</div>
        </div>
      ),
    },
    {
      key: 'library', header: '存储位置', width: '110px',
      render: (row) => <Badge variant={LIBRARY_VARIANT[row.library] || 'neutral'}>{row.library_label}</Badge>,
    },
    {
      key: 'verdict', header: '正确判定结论', width: '180px',
      render: (row) => (
        <div className="flex flex-wrap items-center gap-1">
          <span className="line-clamp-2 text-xs text-foreground" title={row.verdict}>{row.verdict || '--'}</span>
          {row.risk_level && <Badge variant={RISK_VARIANT[row.risk_level] || 'neutral'}>{row.risk_level}</Badge>}
        </div>
      ),
    },
    {
      key: 'statement', header: '规则内容', width: '300px',
      render: (row) => <span className="line-clamp-2 text-xs leading-snug text-muted-foreground" title={row.statement}>{row.statement || '--'}</span>,
    },
    {
      key: 'disposal', header: '处置参考', width: '220px',
      render: (row) => <span className="line-clamp-2 text-xs leading-snug text-muted-foreground" title={row.disposal}>{row.disposal || '--'}</span>,
    },
    {
      key: 'hits', header: '调用 / 采纳', width: '104px', render: (row) => (
        <span className="flex flex-col font-mono text-xs leading-tight tabular-nums">
          <span className="text-muted-foreground">调用 <span className="text-foreground">{row.hit_count ?? 0}</span></span>
          <span className="text-muted-foreground">采纳 <span className="text-foreground">{row.adopted_count ?? 0}</span></span>
        </span>
      ),
    },
    { key: 'last_hit', header: '最近调用', width: '130px', render: (row) => <span className="font-mono text-[11px] text-muted-foreground">{fmtTime(row.last_hit_at)}</span> },
    {
      key: 'enabled', header: '启用状态', width: '88px',
      render: (row) => <Toggle checked={!!row.enabled} disabled={!canEdit || togglingId === row.id} onChange={() => toggle(row)} />,
    },
    {
      key: 'ops', header: '操作', width: '90px',
      render: (row) => (
        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <Button size="sm" variant="ghost" onClick={() => view(row)}><Eye size={14} />查看</Button>
        </div>
      ),
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
  ], [page, pageSize, canEdit, togglingId])

  return (
    <div className="space-y-4">
      {stats && (
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-3 md:grid-cols-6">
            <StatTile label="经验规则总数" value={stats.total ?? 0} hint={`已生成规则 ${stats.total ?? 0} 条，来源于 ${stats.corrections_total ?? 0} 次人工纠正`} />
            <StatTile label="运营规则库" value={stats.ops_rule_total ?? 0} hint="判定条件可按标准告警字段精确匹配的规则" />
            <StatTile label="知识库" value={stats.knowledge_total ?? 0} hint="按特征关键词匹配的研判知识，已写入「安全GPT经验规则库」" />
            <StatTile label="启用中" value={stats.enabled_total ?? 0} hint="启用的规则会用于后续告警的安全GPT分析" />
            <StatTile label="累计调用次数" value={stats.hit_total ?? 0} hint="后续告警分析时命中并参考经验规则的次数" />
            <StatTile label="结论采纳率" value={pct(stats.adoption_rate)} hint="调用规则的分析中，安全GPT最终结论与专家判定一致的比例" />
          </div>
          <EffectTrend trend={stats.trend || []} />
        </div>
      )}

      <Card bodyClassName="p-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-1 rounded-lg bg-muted p-1">
            {LIBRARY_TABS.map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => switchLibrary(tab.key)}
                className={`h-7 rounded-md border px-3 text-xs font-medium transition-colors ${
                  library === tab.key ? 'border-border bg-card text-primary shadow-sm' : 'border-transparent text-muted-foreground hover:text-foreground'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-3">
            <SearchInput value={keyword} onChange={(v) => { setKeyword(v); setPage(1) }} placeholder="搜索规则名称 / 结论" className="w-64" />
            <span className="text-xs text-muted-foreground">共 {total} 条</span>
            <Button variant="secondary" onClick={load} disabled={loading}>
              <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />刷新
            </Button>
          </div>
        </div>
        <DataTable
          columns={columns}
          data={items}
          loading={loading}
          rowKey="id"
          resizable
          columnStorageKey="alert_experience_rules_cols"
          emptyText="暂无经验规则"
          emptyDescription="在告警详情的「安全GPT分析」中发起人工纠正，补充说明后即可沉淀为可复用的经验规则。"
        />
        <div className="px-4">
          <Pagination page={page} pageSize={pageSize} total={total} onPageChange={setPage} onPageSizeChange={(v) => { setPageSize(v); setPage(1) }} />
        </div>
      </Card>

      <Modal
        open={!!viewing}
        size="lg"
        title={viewing ? `经验规则：${viewing.name}` : ''}
        onClose={() => setViewing(null)}
        footer={<Button variant="secondary" onClick={() => setViewing(null)}>关闭</Button>}
      >
        <div className="space-y-4">
          {viewing && <ExperienceRuleCard rule={viewing} />}
          <div>
            <div className="mb-2 text-xs font-medium text-foreground">调用记录</div>
            {hitsLoading ? (
              <div className="py-4 text-center text-xs text-muted-foreground">加载中…</div>
            ) : hits.length === 0 ? (
              <div className="rounded-md border border-dashed border-border px-3 py-4 text-center text-xs text-muted-foreground">
                暂无调用记录，后续同类告警进行安全GPT分析时会自动调用该规则
              </div>
            ) : (
              <div className="overflow-x-auto rounded-md border border-border">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="text-left text-muted-foreground">
                      {['调用时间', '告警', '专家判定', '安全GPT最终结论', '是否采纳'].map((label) => (
                        <th key={label} className="whitespace-nowrap px-2 py-1.5 font-normal">{label}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {hits.map((hit) => (
                      <tr key={hit.id} className="border-t border-border text-foreground">
                        <td className="whitespace-nowrap px-2 py-1.5 font-mono">{fmtTime(hit.created_at)}</td>
                        <td className="max-w-[200px] truncate px-2 py-1.5" title={hit.alert_name}>{hit.alert_name || `告警 #${hit.alert_id}`}</td>
                        <td className="max-w-[180px] px-2 py-1.5">{hit.rule_verdict}</td>
                        <td className="max-w-[180px] px-2 py-1.5">{hit.gpt_verdict || '--'}</td>
                        <td className="px-2 py-1.5">
                          <Badge variant={hit.adopted ? 'success' : 'warning'}>{hit.adopted ? '已采纳' : '未采纳'}</Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </Modal>
    </div>
  )
}
