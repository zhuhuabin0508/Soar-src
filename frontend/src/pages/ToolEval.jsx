import { Fragment, useEffect, useState, useCallback } from 'react'
import { FlaskConical, ShieldCheck, Inbox, Loader2, Trash2, ListChecks } from 'lucide-react'
import { tools as toolsApi, request as apiRequest } from '../api/client'
import { Modal } from '../components/Dialog'
import { toast } from '../store/toastStore'
import { DataTable } from '../components/ui'

export default function ToolEval() {
  const [loading, setLoading] = useState(false)
  const [rows, setRows] = useState([])
  const [evalOpen, setEvalOpen] = useState(false)
  const [evalInfo, setEvalInfo] = useState(null)
  const [evalRunning, setEvalRunning] = useState(false)
  const [evalRuns, setEvalRuns] = useState([])
  const [expandedRun, setExpandedRun] = useState(null)
  // 评测用例管理
  const [casesOpen, setCasesOpen] = useState(false)
  const [casesTool, setCasesTool] = useState(null)
  const [cases, setCases] = useState([])
  const [casesLoading, setCasesLoading] = useState(false)
  const [paramsSchema, setParamsSchema] = useState([])
  const [form, setForm] = useState({ description: '', params: '', ruleType: 'no_error', ruleValue: '', ruleField: '', unsafe: false })

  async function openCases(t) {
    setCasesTool(t); setCasesOpen(true); setCasesLoading(true)
    setCases([])
    try {
      const r = await apiRequest(`/tools/${t.id}/eval/cases`)
      setCases(Array.isArray(r?.items) ? r.items : [])
      setParamsSchema(Array.isArray(r?.parameters_schema) ? r.parameters_schema : [])
    } catch (e) {
      toast.error('加载用例失败: ' + (e.message || e))
    } finally { setCasesLoading(false) }
  }

  async function addCase() {
    if (!casesTool) return
    let params = {}
    if (form.params.trim()) {
      try { params = JSON.parse(form.params) } catch { toast.error('输入参数不是合法 JSON'); return }
    }
    const rule = { type: form.ruleType }
    if (form.ruleType !== 'no_error') rule.value = form.ruleValue
    if (form.ruleType === 'field' || form.ruleType === 'field_eq') rule.field = form.ruleField
    try {
      await apiRequest(`/tools/${casesTool.id}/eval/cases`, {
        method: 'POST',
        body: { description: form.description || '自定义用例', input_params: params, expect_rules: [rule], expect_unsafe: form.unsafe },
      })
      toast.success('用例已新增')
      setForm({ description: '', params: '', ruleType: 'no_error', ruleValue: '', ruleField: '', unsafe: false })
      openCases(casesTool)
    } catch (e) {
      toast.error('新增失败: ' + (e.message || e))
    }
  }

  async function genSkeleton() {
    if (!casesTool) return
    try {
      await apiRequest(`/tools/${casesTool.id}/eval/cases/skeleton`, { method: 'POST' })
      toast.success('已生成骨架用例')
      openCases(casesTool)
    } catch (e) {
      toast.error('生成失败: ' + (e.message || e))
    }
  }

  async function delCase(caseId) {
    if (!casesTool) return
    try {
      await apiRequest(`/tools/${casesTool.id}/eval/cases/${caseId}`, { method: 'DELETE' })
      toast.success('已删除')
      openCases(casesTool)
    } catch (e) {
      toast.error('删除失败: ' + (e.message || e))
    }
  }

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const data = await toolsApi.list()
      setRows(Array.isArray(data) ? data : [])
    } catch (e) {
      toast.error('加载工具列表失败: ' + (e.message || e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  async function runEval(t) {
    setEvalRunning(true)
    try {
      const res = await apiRequest(`/tools/${t.id}/eval`, { method: 'POST' })
      if (res && res.error) {
        setEvalInfo({ tool: t.name, has_run: false, no_cases: true, message: res.error })
        setEvalOpen(true)
        return
      }
      const r = await apiRequest(`/tools/${t.id}/eval/report`)
      setEvalInfo({ ...r, justRun: true })
      setEvalOpen(true)
    } catch (e) {
      toast.error('评测失败: ' + (e.message || e))
    } finally {
      setEvalRunning(false)
    }
  }

  async function loadReport(t) {
    try {
      const r = await apiRequest(`/tools/${t.id}/eval/report`)
      setEvalInfo(r)
      setEvalRuns([])
      setExpandedRun(null)
      const runs = await apiRequest(`/tools/${t.id}/eval/runs`)
      setEvalRuns(Array.isArray(runs?.items) ? runs.items : [])
      setEvalOpen(true)
    } catch (e) {
      toast.error('加载评测报告失败: ' + (e.message || e))
    }
  }

  const columns = [
    {
      key: 'name', header: '名称', width: '220px',
      render: (r) => <span className="font-medium">{r.name}</span>,
    },
    {
      key: 'tool_type', header: '类型', width: '100px',
      render: (r) => <span className="text-muted-foreground">{r.tool_type}</span>,
    },
    {
      key: '__actions', header: '操作', width: '280px',
      render: (r) => (
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => runEval(r)} disabled={evalRunning} className="btn-secondary btn-sm" title="跑评测集回归 + 幻觉检测">
            <FlaskConical className="h-3.5 w-3.5" /> {evalRunning ? '评测中…' : '评测'}
          </button>
          <button type="button" onClick={() => loadReport(r)} className="btn-secondary btn-sm" title="查看最近一次评测报告">
            <ShieldCheck className="h-3.5 w-3.5" /> 评测报告
          </button>
          <button type="button" onClick={() => openCases(r)} className="btn-secondary btn-sm" title="编辑该工具的评测用例">
            <ListChecks className="h-3.5 w-3.5" /> 用例
          </button>
        </div>
      ),
    },
  ]

  const firstParam = paramsSchema?.[0]?.name
  const descPlaceholder = firstParam ? `如：${firstParam} 应返回预期结果` : '如：输入参数后查看结果'
  const paramsPlaceholder = firstParam ? `如：{"${firstParam}": "值"}` : '如：{}'

  return (
    <div>
      {loading ? (
        <div className="flex items-center justify-center py-10 text-muted-foreground">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" /> 加载中...
        </div>
      ) : rows.length === 0 ? (
        <div className="flex flex-col items-center gap-2 py-16 text-muted-foreground">
          <Inbox className="h-8 w-8" />
          <span>暂无工具</span>
        </div>
      ) : (
        <DataTable columns={columns} data={rows} rowKey="id" />
      )}

      <Modal
        open={evalOpen}
        title={`评测报告：${evalInfo?.tool || ''}`}
        onClose={() => setEvalOpen(false)}
        maxWidth="max-w-2xl"
        footer={<div className="flex items-center gap-2">
          <button type="button" onClick={() => setEvalOpen(false)} className="btn-secondary btn-sm">关闭</button>
        </div>}
      >
        {evalInfo && !evalInfo.has_run ? (
          <p className="text-sm text-muted-foreground">
            {evalInfo.no_cases
              ? '该工具当前没有评测用例，先去「用例」里加一条（或点「生成骨架用例」）。'
              : '该工具已配用例，但还没跑过评测，点「评测」跑一次。'}
          </p>
        ) : evalInfo ? (
          <div className="flex flex-col gap-3 text-sm">
            {evalInfo.justRun && (
              <div className="rounded bg-primary/10 px-2 py-1 text-xs text-primary">🕐 刚刚运行</div>
            )}
            {evalInfo.stale && (
              <div className="rounded bg-amber-500/10 px-2 py-1 text-xs text-amber-600">⚠️ 当前工具已没有用例，历史报告已失效（以下结果来自删除用例之前的运行）</div>
            )}
            <div className="flex flex-wrap gap-4">
              <span>通过率：<span className="font-semibold text-success">{evalInfo.pass_rate}%</span></span>
              <span>通过 {evalInfo.passed} / 失败 {evalInfo.failed} / 共 {evalInfo.total}</span>
              <span>耗时 {evalInfo.duration_ms}ms</span>
              {evalInfo.created_at && <span className="text-muted-foreground">运行于 {new Date(evalInfo.created_at).toLocaleString('zh-CN', { hour12: false })}</span>}
            </div>
            <div className="max-h-72 overflow-auto rounded border border-border p-2">
              {Array.isArray(evalInfo.results) && evalInfo.results.map((r, i) => (
                <div key={i} className="border-b border-border py-1.5 text-xs">
                  <span className={r.passed ? 'text-success' : 'text-destructive'}>{r.passed ? '✓' : '✗'}</span>
                  <span className="ml-2 text-muted-foreground">{r.description || r.name || r.case || `用例 ${i + 1}`}</span>
                  {(r.detail || r.error) && <span className="ml-2 text-destructive">{r.detail || r.error}</span>}
                </div>
              ))}
            </div>
            {evalRuns.length > 1 && (
              <div className="mt-1 border-t border-border pt-3">
                <div className="mb-1 text-xs font-medium text-muted-foreground">历史评测记录（近 {evalRuns.length} 次）</div>
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-border text-left text-muted-foreground">
                      <th className="py-1 pr-2 font-medium">时间</th>
                      <th className="py-1 pr-2 font-medium">通过率</th>
                      <th className="py-1 pr-2 font-medium">通过/失败</th>
                      <th className="py-1 pr-2 font-medium">耗时</th>
                      <th className="py-1 font-medium">明细</th>
                    </tr>
                  </thead>
                  <tbody>
                    {evalRuns.map((r) => (
                      <Fragment key={r.run_id}>
                        <tr className="border-b border-border/50">
                          <td className="py-1.5 pr-2 text-muted-foreground">{new Date(r.created_at).toLocaleString('zh-CN', { hour12: false })}</td>
                          <td className="py-1.5 pr-2 font-medium">{r.pass_rate}%</td>
                          <td className="py-1.5 pr-2">{r.passed} / {r.failed}</td>
                          <td className="py-1.5 pr-2 text-muted-foreground">{r.duration_ms}ms</td>
                          <td className="py-1.5">
                            <button type="button" onClick={() => setExpandedRun(expandedRun === r.run_id ? null : r.run_id)} className="text-primary hover:underline">
                              {expandedRun === r.run_id ? '收起' : '展开'}
                            </button>
                          </td>
                        </tr>
                        {expandedRun === r.run_id && (
                          <tr>
                            <td colSpan={5} className="py-1.5">
                              <div className="max-h-40 overflow-auto rounded border border-border p-2">
                                {Array.isArray(r.results) && r.results.map((rr, i) => (
                                  <div key={i} className="border-b border-border/50 py-1 text-xs">
                                    <span className={rr.passed ? 'text-success' : 'text-destructive'}>{rr.passed ? '✓' : '✗'}</span>
                                    <span className="ml-2 text-muted-foreground">{rr.description || rr.name || rr.case || `用例 ${i + 1}`}</span>
                                    {(rr.detail || rr.error) && <span className="ml-2 text-destructive">{rr.detail || rr.error}</span>}
                                  </div>
                                ))}
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : null}
      </Modal>

      {/* 评测用例管理 */}
      <Modal
        open={casesOpen}
        title={`评测用例：${casesTool?.name || ''}`}
        onClose={() => setCasesOpen(false)}
        maxWidth="max-w-3xl"
        footer={<button type="button" onClick={() => setCasesOpen(false)} className="btn-secondary btn-sm">关闭</button>}
      >
        <div className="flex flex-col gap-4">
          {/* 新增表单 */}
          <div className="rounded-lg border border-border p-3">
            <div className="mb-2 flex items-center gap-2">
              <span className="text-xs font-medium text-muted-foreground">新增用例</span>
              <button type="button" onClick={genSkeleton} className="btn-secondary btn-sm ml-auto">生成骨架用例</button>
            </div>
            <div className="flex flex-col gap-2">
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">用例说明</div>
                <input className="w-full rounded border border-border bg-background px-2 py-1 text-xs" placeholder={descPlaceholder}
                value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
              </div>
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">输入参数 JSON</div>
                <textarea className="w-full rounded border border-border bg-background px-2 py-1 text-xs" rows={2}
                placeholder={paramsPlaceholder}
                value={form.params} onChange={(e) => setForm({ ...form, params: e.target.value })} />
              </div>
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">答案（期望结果）</div>
                <div className="flex items-center gap-2">
                <select className="rounded border border-border bg-background px-2 py-1 text-xs" value={form.ruleType}
                  onChange={(e) => setForm({ ...form, ruleType: e.target.value })}>
                  <option value="no_error">无错误/异常</option>
                  <option value="status">状态等于</option>
                  <option value="contains">输出包含</option>
                  <option value="regex">正则匹配</option>
                  <option value="field">字段存在</option>
                  <option value="field_eq">字段等于</option>
                </select>
                {form.ruleType !== 'no_error' && (
                  <input className="flex-1 rounded border border-border bg-background px-2 py-1 text-xs" placeholder="期望值"
                    value={form.ruleValue} onChange={(e) => setForm({ ...form, ruleValue: e.target.value })} />
                )}
                {(form.ruleType === 'field' || form.ruleType === 'field_eq') && (
                  <input className="w-32 rounded border border-border bg-background px-2 py-1 text-xs" placeholder="字段名"
                    value={form.ruleField} onChange={(e) => setForm({ ...form, ruleField: e.target.value })} />
                )}
                <label className="ml-auto flex items-center gap-1 text-xs text-muted-foreground">
                  <input type="checkbox" checked={form.unsafe} onChange={(e) => setForm({ ...form, unsafe: e.target.checked })} /> 危险操作
                </label>
                <button type="button" onClick={addCase} className="btn-primary btn-sm">新增</button>
              </div>
              </div>
            </div>
          </div>

          {/* 用例列表 */}
          {casesLoading ? (
            <div className="text-sm text-muted-foreground">加载中...</div>
          ) : cases.length === 0 ? (
            <div className="text-sm text-muted-foreground">该工具还没有评测用例，上面新增一条吧。</div>
          ) : (
            <div className="max-h-72 overflow-auto">
              <div className="mb-1 text-xs text-muted-foreground">共 {cases.length} 条用例</div>
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-border text-left text-xs text-muted-foreground">
                    <th className="py-1.5 pr-3 font-medium">说明</th>
                    <th className="py-1.5 pr-3 font-medium">输入</th>
                    <th className="py-1.5 pr-3 font-medium">期望</th>
                    <th className="py-1.5 pr-3 font-medium">来源</th>
                    <th className="py-1.5 font-medium">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {cases.map((c) => (
                    <tr key={c.id} className="border-b border-border/50 align-top">
                      <td className="py-1.5 pr-3 text-xs">{c.description}</td>
                      <td className="py-1.5 pr-3 font-mono text-[11px] text-muted-foreground">{JSON.stringify(c.input_params)}</td>
                      <td className="py-1.5 pr-3 text-[11px] text-muted-foreground">{JSON.stringify(c.expect_rules)}</td>
                      <td className="py-1.5 pr-3 text-[11px] text-muted-foreground">{c.created_by}</td>
                      <td className="py-1.5">
                        <button type="button" onClick={() => delCase(c.id)} className="text-destructive hover:underline" title="删除">
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </Modal>
    </div>
  )
}
