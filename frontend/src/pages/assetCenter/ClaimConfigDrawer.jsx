import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { assetV7Api } from '../../api/assetV7'
import { Drawer } from '../../components/Dialog'
import { CompactSelect } from '../../components/ui'
import { toast } from '../../store/toastStore'

const CATEGORY_OPTIONS = [
  ['VM', '虚拟服务器'], ['PHYSICAL', '实体服务器'], ['SECURITY', '安全设备'],
  ['NETWORK', '网络设备'], ['TERMINAL', '终端资产'], ['STORAGE', '存储设备'],
  ['PERIPHERAL', '办公外设'], ['IOT', '物联网设备'], ['UNKNOWN', '未知'],
]

const SUBTYPE_OPTIONS = {
  VM: ['应用服务器', '数据库服务器', '中间件服务器', '其他'],
  PHYSICAL: ['存储备份服务器', '数据库服务器', '中间件服务器', '其他'],
  SECURITY: ['防火墙', '数据库审计', 'IDS/IPS', '上网行为管理（AC）', 'VPN', '防病毒', 'WAF', '安全网关', '数据脱敏', '网闸', '网页防篡改', '流量采集分析', '终端准入', '零信任', '探针', '资产发现', '漏洞扫描', '其他'],
  NETWORK: ['交换机', '路由设备', '网关', '其他'],
  STORAGE: ['视频存储', '业务存储', '云存储', '其他'],
  PERIPHERAL: ['多功能一体机', '打印机', '复印机', '扫描仪', '传真机', '其他'],
  IOT: ['视频监控', '智能家居', '语音视频', '门禁系统', '工业控制', '防盗报警', '其他'],
  TERMINAL: ['信创', '非信创', '其他'],
  UNKNOWN: ['未知'],
}

const EMPTY_FORM = {
  asset_name: '',
  org_node_id: '',
  owner: '',
  category_l1: '',
  category_l2: '',
  remark: '',
}

function defaultAssetName(row) {
  const name = (row?.host_name || '').trim()
  if (name.length >= 2 && name.length <= 64) return name
  return (row?.ip || '').slice(0, 64)
}

function FieldLabel({ children, required = false }) {
  return (
    <span className="text-xs text-muted-foreground">
      {children}
      {required ? <span className="ml-0.5 text-danger">*</span> : null}
    </span>
  )
}

export default function ClaimConfigDrawer({ open, row, orgOptions, onClose, onSubmitted }) {
  const navigate = useNavigate()
  const [form, setForm] = useState(EMPTY_FORM)
  const [submitting, setSubmitting] = useState(false)
  const [preview, setPreview] = useState(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState('')

  useEffect(() => {
    if (!open || !row) return
    setForm({
      ...EMPTY_FORM,
      asset_name: defaultAssetName(row),
      org_node_id: row.vdc_org_node_id ? String(row.vdc_org_node_id) : '',
      category_l1: row.asset_type === 'terminal' ? 'TERMINAL' : '',
    })
    setPreview(null)
    setPreviewError('')
    setPreviewLoading(true)
    let cancelled = false
    assetV7Api.claimPreview(row.discovery_key)
      .then((res) => {
        if (!cancelled) setPreview(res)
      })
      .catch((e) => {
        if (!cancelled) setPreviewError(e.message || '查询资产总览失败')
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false)
      })
    return () => { cancelled = true }
  }, [open, row])

  const subtypes = useMemo(
    () => SUBTYPE_OPTIONS[form.category_l1] || [],
    [form.category_l1],
  )

  const setField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }))

  const submit = async () => {
    if (!row) return
    if (!form.asset_name.trim() || form.asset_name.trim().length < 2) return toast.error('请填写资产名称（2–64 个字符）')
    if (!form.org_node_id) return toast.error('请选择归属单位')
    if (!form.owner.trim()) return toast.error('请填写责任负责人')
    if (!form.category_l1) return toast.error('请选择资产类型')
    if (!form.category_l2) return toast.error('请选择细分类型')
    setSubmitting(true)
    try {
      const res = await assetV7Api.claim({
        discovery_key: row.discovery_key,
        org_node_id: Number(form.org_node_id),
        asset_name: form.asset_name.trim(),
        owner: form.owner.trim(),
        category_l1: form.category_l1,
        category_l2: form.category_l2,
        remark: form.remark.trim() || null,
      })
      toast.success(`已提交认领审批（${res.order_no || ''}）`)
      onSubmitted?.()
    } catch (e) {
      toast.error(e.message || '认领失败')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Drawer
      open={open}
      title="认领配置"
      onClose={onClose}
      width="w-[480px]"
      footer={(
        <>
          <button type="button" className="btn-secondary btn-sm" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="button" className="btn-primary btn-sm" onClick={submit} disabled={submitting}>
            {submitting ? '提交中…' : '提交认领审批'}
          </button>
        </>
      )}
    >
      {row && (
        <div className="space-y-4">
          <div className="space-y-1.5 rounded-lg border border-border bg-secondary/40 px-3 py-2 text-xs">
            {[
              ['IP', row.ip, true],
              ['MAC', row.mac, true],
              ['资产名称', row.host_name, false],
              ['部门', row.vdc_org_name, false],
              ['来源', row.source_label, false],
            ].map(([label, value, mono]) => (
              <div key={label} className="flex items-start gap-3">
                <span className="w-14 shrink-0 text-muted-foreground">{label}</span>
                <span className={`min-w-0 break-all text-foreground ${mono ? 'font-mono tabular-nums' : ''}`}>
                  {value || '—'}
                </span>
              </div>
            ))}
          </div>

          <div className="space-y-2 rounded-lg border border-border px-3 py-2 text-xs">
            <div className="font-medium text-foreground">资产总览</div>
            {previewLoading ? (
              <div className="text-muted-foreground">正在查询资产总览…</div>
            ) : previewError ? (
              <div className="text-danger">{previewError}</div>
            ) : preview?.in_overview ? (
              <div className="space-y-2">
                {(preview.overview || []).map((item) => (
                  <div key={item.id || item.asset_code} className="space-y-1.5">
                    {[
                      ['资产编号', item.asset_code, false],
                      ['资产名称', item.asset_name, false],
                      ['IP', item.ip, true],
                      ['MAC', item.mac, true],
                      ['IPv6', item.ipv6, true],
                      ['部门', item.org_name, false],
                      ['状态', item.status_label, false],
                    ].map(([label, value, mono]) => (
                      <div key={label} className="flex items-start gap-3">
                        <span className="w-14 shrink-0 text-muted-foreground">{label}</span>
                        <span className={`min-w-0 break-all text-foreground ${mono ? 'font-mono tabular-nums' : ''}`}>
                          {value || '—'}
                        </span>
                      </div>
                    ))}
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-muted-foreground">{preview?.message || '该资产不在资产总览里头'}</div>
            )}
          </div>

          <label className="block space-y-1.5">
            <FieldLabel required>资产名称</FieldLabel>
            <input
              className="input-base h-9 w-full"
              maxLength={64}
              placeholder="2–64 个字符"
              value={form.asset_name}
              onChange={(e) => setField('asset_name', e.target.value)}
            />
          </label>

          <label className="block space-y-1.5">
            <FieldLabel required>归属单位</FieldLabel>
            <CompactSelect
              block
              searchable
              disabled={Boolean(row.vdc_org_node_id)}
              value={form.org_node_id}
              onChange={(e) => setField('org_node_id', e.target.value)}
            >
              <option value="">输入单位名称关键字模糊搜索...</option>
              {orgOptions.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </CompactSelect>
            {row.vdc_org_node_id ? (
              <span className="text-xs text-muted-foreground">该 IP 的归属单位已由网段确定</span>
            ) : null}
          </label>

          <label className="block space-y-1.5">
            <FieldLabel required>责任负责人</FieldLabel>
            <input
              className="input-base h-9 w-full"
              maxLength={128}
              placeholder="填写负责人姓名"
              value={form.owner}
              onChange={(e) => setField('owner', e.target.value)}
            />
          </label>

          <label className="block space-y-1.5">
            <FieldLabel required>资产类型</FieldLabel>
            <CompactSelect
              block
              value={form.category_l1}
              onChange={(e) => setForm((prev) => ({ ...prev, category_l1: e.target.value, category_l2: '' }))}
            >
              <option value="">请选择</option>
              {CATEGORY_OPTIONS.map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </CompactSelect>
          </label>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <FieldLabel required>细分类型</FieldLabel>
              <button
                type="button"
                className="text-xs text-brand hover:underline"
                onClick={() => navigate('/assets/center/tags')}
              >
                维护分类
              </button>
            </div>
            <CompactSelect
              block
              disabled={!form.category_l1}
              value={form.category_l2}
              onChange={(e) => setField('category_l2', e.target.value)}
            >
              <option value="">{form.category_l1 ? '请选择' : '请先选择资产类型'}</option>
              {subtypes.map((item) => (
                <option key={item} value={item}>{item}</option>
              ))}
            </CompactSelect>
          </div>

          <label className="block space-y-1.5">
            <FieldLabel>认领备注</FieldLabel>
            <textarea
              className="min-h-[96px] w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground outline-none focus:border-brand"
              maxLength={500}
              placeholder="认领说明..."
              value={form.remark}
              onChange={(e) => setField('remark', e.target.value)}
            />
          </label>
        </div>
      )}
    </Drawer>
  )
}
