// R5 归一化真实样本回放门禁：样本管理 + 回放结果 + 证明历史
import { useCallback, useEffect, useState } from 'react'
import { CheckCircle2, FlaskConical, Pencil, Plus, RefreshCw, Trash2, XCircle } from 'lucide-react'

import { strategyApi } from '../api/strategy'
import { confirm } from '../components/ConfirmDialog'
import { Drawer, Modal } from '../components/Dialog'
import { Badge, Button, EmptyState } from '../components/ui'
import { CheckRow, TextArea, TextInput } from '../components/property/FormControls'
import { toast } from '../store/toastStore'

const EMPTY_SAMPLE = { name: '', raw: '', expected_fields: '', enabled: 1 }

const fmtCoverage = (v) => (v == null ? '--' : `${Math.round(Number(v) * 1000) / 10}%`)

export default function NormalizationGateDrawer({ open, strategyId, strategyName, canEdit = false, onClose }) {
  const [samples, setSamples] = useState([])
  const [proofs, setProofs] = useState([])
  const [verdict, setVerdict] = useState(null)
  const [loading, setLoading] = useState(false)
  const [replaying, setReplaying] = useState(false)
  const [useDraft, setUseDraft] = useState(true)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY_SAMPLE)
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    if (!strategyId) return
    setLoading(true)
    Promise.all([
      strategyApi.samples(strategyId),
      strategyApi.proofs(strategyId, 20),
    ]).then(([s, p]) => {
      setSamples(s.items || [])
      setProofs(p.items || [])
    }).catch((e) => toast.error(e.message || '样本加载失败'))
      .finally(() => setLoading(false))
  }, [strategyId])

  useEffect(() => {
    if (!open) return
    setVerdict(null)
    load()
  }, [open, load])

  const openCreate = () => {
    setEditing(null)
    setForm(EMPTY_SAMPLE)
    setModalOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    setForm({
      name: row.name || '',
      raw: row.raw || '',
      expected_fields: (row.expected_fields || []).join(', '),
      enabled: row.enabled ? 1 : 0,
    })
    setModalOpen(true)
  }

  const save = () => {
    if (!form.raw.trim()) {
      toast.error('请粘贴真实原始报文')
      return
    }
    const body = {
      name: form.name.trim(),
      raw: form.raw,
      expected_fields: form.expected_fields.split(',').map((s) => s.trim()).filter(Boolean),
      enabled: form.enabled ? 1 : 0,
    }
    setSaving(true)
    const req = editing
      ? strategyApi.updateSample(strategyId, editing.id, body)
      : strategyApi.createSample(strategyId, body)
    req.then(() => {
      toast.success(editing ? '样本已更新' : '样本已添加')
      setModalOpen(false)
      load()
    }).catch((e) => toast.error(e.message || '保存失败'))
      .finally(() => setSaving(false))
  }

  const remove = async (row) => {
    if (!(await confirm({ title: '删除样本', message: `确定删除样本「${row.name || `#${row.id}`}」？`, variant: 'danger' }))) return
    try {
      await strategyApi.removeSample(strategyId, row.id)
      toast.success('样本已删除')
      load()
    } catch (e) {
      toast.error(e.message || '删除失败')
    }
  }

  const replay = () => {
    setReplaying(true)
    strategyApi.replaySamples(strategyId, useDraft)
      .then((res) => {
        setVerdict(res.verdict)
        if (res.verdict?.passed) toast.success('门禁通过，可发布')
        else if (res.verdict?.skipped) toast.warning('未配置启用样本，门禁已跳过')
        else toast.warning(`门禁未通过：${res.verdict?.reason || '请查看明细'}`)
        load()
      })
      .catch((e) => toast.error(e.message || '回放失败'))
      .finally(() => setReplaying(false))
  }

  return (
    <Drawer
      open={open}
      width="w-[760px]"
      title={`归一化回放门禁${strategyName ? ` · ${strategyName}` : ''}`}
      onClose={onClose}
      footer={(
        <div className="flex w-full items-center justify-between">
          <div className="flex items-center gap-2">
            <CheckRow label="回放草稿副本" checked={!!useDraft} onChange={(v) => setUseDraft(!!v)} />
            <Button size="sm" variant="secondary" onClick={load} disabled={loading}>
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />刷新
            </Button>
          </div>
          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" disabled={!canEdit} onClick={openCreate}>
              <Plus className="h-3.5 w-3.5" />添加样本
            </Button>
            <Button size="sm" variant="primary" loading={replaying} disabled={!canEdit} onClick={replay}>
              <FlaskConical className="h-3.5 w-3.5" />回放样本
            </Button>
          </div>
        </div>
      )}
    >
      <div className="space-y-4">
        <p className="text-xs leading-relaxed text-muted-foreground">
          发布草稿时，若模板配置了启用的真实样本，后端会先回放并校验核心字段覆盖率
          （uuid / alert_name / risk_level / occur_timestamp / device_type，默认阈值 90%）。
          未通过时需填写 break-glass 原因后才能发布，并留下证明。
        </p>

        {verdict && (
          <div className={`rounded-lg border p-4 ${verdict.passed ? 'border-success/40 bg-success/5' : 'border-destructive/40 bg-destructive/5'}`}>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-medium">
                {verdict.passed ? <CheckCircle2 className="h-4 w-4 text-success" /> : <XCircle className="h-4 w-4 text-destructive" />}
                {verdict.skipped ? '门禁已跳过' : verdict.passed ? '门禁通过' : '门禁未通过'}
              </div>
              <div className="text-xs text-muted-foreground">
                覆盖率 <span className="font-semibold text-foreground">{fmtCoverage(verdict.coverage)}</span>
                {' / '}阈值 {fmtCoverage(verdict.min_coverage)}
              </div>
            </div>
            <div className="mt-2 text-xs text-muted-foreground">
              样本 {verdict.passed_count}/{verdict.sample_count} 通过，失败 {verdict.failed_count}
              {verdict.reason ? ` · ${verdict.reason}` : ''}
            </div>
            {(verdict.details || []).length > 0 && (
              <div className="mt-3 max-h-[220px] overflow-auto rounded border border-border bg-card">
                <table className="w-full text-left text-xs">
                  <thead className="sticky top-0 bg-muted">
                    <tr>
                      <th className="px-2.5 py-1.5">样本</th>
                      <th className="px-2.5 py-1.5">状态</th>
                      <th className="px-2.5 py-1.5">覆盖率</th>
                      <th className="px-2.5 py-1.5">问题</th>
                    </tr>
                  </thead>
                  <tbody>
                    {verdict.details.map((d, i) => (
                      <tr key={`${d.sample_id || i}`} className="border-t border-border">
                        <td className="max-w-[180px] truncate px-2.5 py-1.5" title={d.name}>{d.name || `#${d.sample_id}`}</td>
                        <td className="px-2.5 py-1.5">
                          <Badge variant={d.status === 'fail' ? 'danger' : d.status === 'partial' ? 'warning' : 'success'}>{d.status}</Badge>
                        </td>
                        <td className="px-2.5 py-1.5 tabular-nums">{fmtCoverage(d.coverage)}</td>
                        <td className="max-w-[260px] truncate px-2.5 py-1.5 text-muted-foreground" title={d.error || ''}>
                          {d.error || [
                            d.missing_core?.length ? `缺核心字段：${d.missing_core.join(',')}` : '',
                            d.missing_expected?.length ? `缺期望字段：${d.missing_expected.join(',')}` : '',
                          ].filter(Boolean).join('；') || '--'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        <div>
          <div className="mb-2 flex items-center justify-between">
            <h4 className="text-sm font-medium text-foreground">真实样本（{samples.filter((s) => s.enabled).length} 启用 / {samples.length} 条）</h4>
          </div>
          {samples.length === 0 ? (
            <EmptyState
              icon={FlaskConical}
              title="暂无真实样本"
              description="添加脱敏后的 XDR 原始报文，发布前即可自动回放校验字段完整性。"
              action={canEdit ? <Button size="sm" variant="secondary" onClick={openCreate}><Plus className="h-3.5 w-3.5" />添加样本</Button> : undefined}
            />
          ) : (
            <div className="space-y-2">
              {samples.map((row) => (
                <div key={row.id} className="rounded-lg border border-border bg-card px-3 py-2.5">
                  <div className="flex items-center gap-2">
                    <span className="min-w-0 flex-1 truncate text-sm font-medium text-foreground" title={row.name}>
                      {row.name || `样本 #${row.id}`}
                    </span>
                    <Badge variant={row.enabled ? 'success' : 'neutral'}>{row.enabled ? '启用' : '停用'}</Badge>
                    <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => openEdit(row)}><Pencil className="h-3.5 w-3.5" />编辑</Button>
                    <Button size="sm" variant="ghost" disabled={!canEdit} onClick={() => remove(row)}><Trash2 className="h-3.5 w-3.5" /></Button>
                  </div>
                  <pre className="mt-1.5 max-h-[72px] overflow-hidden whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono text-[11px] leading-relaxed text-muted-foreground">{row.raw}</pre>
                  {(row.expected_fields || []).length > 0 && (
                    <div className="mt-1 text-xs text-muted-foreground">期望字段：{row.expected_fields.join(', ')}</div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <div>
          <h4 className="mb-2 text-sm font-medium text-foreground">门禁证明（最近 20 条）</h4>
          {proofs.length === 0 ? (
            <div className="rounded-lg border border-border px-3 py-6 text-center text-xs text-muted-foreground">暂无证明记录</div>
          ) : (
            <div className="overflow-hidden rounded-lg border border-border">
              <table className="w-full text-left text-xs">
                <thead className="bg-muted">
                  <tr>
                    <th className="px-2.5 py-1.5">时间</th>
                    <th className="px-2.5 py-1.5">版本</th>
                    <th className="px-2.5 py-1.5">结果</th>
                    <th className="px-2.5 py-1.5">样本</th>
                    <th className="px-2.5 py-1.5">覆盖率</th>
                    <th className="px-2.5 py-1.5">说明</th>
                  </tr>
                </thead>
                <tbody>
                  {proofs.map((p) => (
                    <tr key={p.id} className="border-t border-border">
                      <td className="px-2.5 py-1.5 text-muted-foreground">{p.created_at || '--'}</td>
                      <td className="px-2.5 py-1.5 tabular-nums">{p.version_no ? `v${p.version_no}` : '--'}</td>
                      <td className="px-2.5 py-1.5">
                        <Badge variant={p.passed ? 'success' : p.break_glass ? 'warning' : 'danger'}>
                          {p.passed ? '通过' : p.break_glass ? '破例放行' : '未通过'}
                        </Badge>
                      </td>
                      <td className="px-2.5 py-1.5 tabular-nums">{p.passed_count}/{p.sample_count}</td>
                      <td className="px-2.5 py-1.5 tabular-nums">{fmtCoverage(p.coverage)}</td>
                      <td className="max-w-[220px] truncate px-2.5 py-1.5 text-muted-foreground" title={p.reason}>{p.reason || '--'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      <Modal
        open={modalOpen}
        size="lg"
        title={editing ? '编辑真实样本' : '添加真实样本'}
        onClose={() => setModalOpen(false)}
        footer={(
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setModalOpen(false)}>取消</Button>
            <Button onClick={save} disabled={saving}>{saving ? '保存中…' : '保存'}</Button>
          </div>
        )}
      >
        <div className="space-y-3">
          <TextInput label="样本名称" value={form.name} onChange={(v) => setForm((f) => ({ ...f, name: v }))} placeholder="如：XDR 暴力破解告警 v3.2" />
          <TextArea
            label="原始报文（请脱敏）"
            value={form.raw}
            onChange={(v) => setForm((f) => ({ ...f, raw: v }))}
            rows={10}
            hint="支持 JSON 或纯文本；回放时会走与接收链路一致的预处理与解析。"
          />
          <TextInput
            label="期望字段（逗号分隔，可选）"
            value={form.expected_fields}
            onChange={(v) => setForm((f) => ({ ...f, expected_fields: v }))}
            placeholder="如：src_ip, dst_ip, threat_type"
          />
          <CheckRow label="启用（参与发布门禁）" checked={!!form.enabled} onChange={(v) => setForm((f) => ({ ...f, enabled: v ? 1 : 0 }))} />
        </div>
      </Modal>
    </Drawer>
  )
}
