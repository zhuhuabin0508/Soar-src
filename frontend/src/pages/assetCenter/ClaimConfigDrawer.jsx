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
  org_node_id: '',
  owner_user_id: '',
  category_l1: '',
  category_l2: '',
  remark: '',
}

export default function ClaimConfigDrawer({ open, row, orgOptions, onClose, onSubmitted }) {
  const navigate = useNavigate()
  const [form, setForm] = useState(EMPTY_FORM)
  const [owners, setOwners] = useState([])
  const [loadingOwners, setLoadingOwners] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    if (!open || !row) return
    setForm({
      ...EMPTY_FORM,
      org_node_id: row.vdc_org_node_id ? String(row.vdc_org_node_id) : '',
      category_l1: row.asset_type === 'terminal' ? 'TERMINAL' : '',
    })
    setOwners([])
  }, [open, row])

  useEffect(() => {
    if (!open || !form.org_node_id) {
      setOwners([])
      return undefined
    }
    let cancelled = false
    setLoadingOwners(true)
    assetV7Api.orgUsers(form.org_node_id)
      .then((res) => {
        if (!cancelled) setOwners(res.items || [])
      })
      .catch(() => {
        if (!cancelled) setOwners([])
      })
      .finally(() => {
        if (!cancelled) setLoadingOwners(false)
      })
    return () => { cancelled = true }
  }, [open, form.org_node_id])

  const subtypes = useMemo(
    () => SUBTYPE_OPTIONS[form.category_l1] || [],
    [form.category_l1],
  )

  const setField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }))

  const submit = async () => {
    if (!row) return
    if (!form.org_node_id) return toast.error('请选择归属单位')
    if (!form.category_l1) return toast.error('请选择资产类型')
    if (!form.category_l2) return toast.error('请选择细分类型')
    if (owners.length > 0 && !form.owner_user_id) return toast.error('请选择责任负责人')
    setSubmitting(true)
    try {
      const res = await assetV7Api.claim({
        discovery_key: row.discovery_key,
        org_node_id: Number(form.org_node_id),
        owner_user_id: form.owner_user_id ? Number(form.owner_user_id) : null,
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
          <div className="rounded-lg border border-border bg-secondary/40 px-3 py-2 text-xs text-muted-foreground">
            <div className="font-mono text-foreground">{row.ip || '—'}</div>
            <div className="mt-1">
              {[row.host_name, row.mac, row.source_label].filter(Boolean).join(' · ') || '待认领记录'}
            </div>
          </div>

          <label className="block space-y-1.5">
            <span className="text-xs text-muted-foreground">归属单位</span>
            <CompactSelect
              block
              searchable
              disabled={Boolean(row.vdc_org_node_id)}
              value={form.org_node_id}
              onChange={(e) => setForm((prev) => ({ ...prev, org_node_id: e.target.value, owner_user_id: '' }))}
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
            <span className="text-xs text-muted-foreground">责任负责人</span>
            <CompactSelect
              block
              searchable
              disabled={!form.org_node_id || loadingOwners}
              value={form.owner_user_id}
              onChange={(e) => setField('owner_user_id', e.target.value)}
            >
              <option value="">
                {!form.org_node_id ? '请先选择归属单位' : (loadingOwners ? '加载中…' : (owners.length ? '请选择' : '该单位暂无人员'))}
              </option>
              {owners.map((item) => (
                <option key={item.id} value={item.id}>{item.name}</option>
              ))}
            </CompactSelect>
          </label>

          <label className="block space-y-1.5">
            <span className="text-xs text-muted-foreground">资产类型</span>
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
            <span className="text-xs text-muted-foreground">细分类型</span>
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
            <button
              type="button"
              className="btn-secondary btn-sm"
              onClick={() => navigate('/assets/center/tags')}
            >
              维护
            </button>
          </div>

          <label className="block space-y-1.5">
            <span className="text-xs text-muted-foreground">认领备注</span>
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
