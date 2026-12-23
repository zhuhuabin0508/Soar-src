import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { Save, Send } from 'lucide-react'
import request from '../../api/client'
import { assetV7Api } from '../../api/assetV7'
import { toast } from '../../store/toastStore'
import {
  Card, CompactSelect, ErrorState, PageContainer, PageHeader, Skeleton,
} from '../../components/ui'

const CATEGORY_OPTIONS = [
  ['VM', '虚拟服务器'], ['PHYSICAL', '实体服务器'], ['SECURITY', '安全设备'],
  ['NETWORK', '网络设备'], ['TERMINAL', '终端资产'], ['STORAGE', '存储设备'],
  ['PERIPHERAL', '办公外设'], ['IOT', '物联网设备'], ['UNKNOWN', '未知'],
]

const EMPTY_FORM = {
  asset_name: '', ip: '', org_node_id: '', category_l1: '', category_l2: '',
  ip_external: '', ip_internal: '', mac: '', deploy_env: 'PROD',
  app_ops_owner: '', app_ops_owner_phone: '', security_owner: '', security_owner_phone: '',
  biz_owner: '', ops_owner: '', os_name: '', database_name: '', device_vendor: '',
  device_model: '', app_name: '', web_app: '', frontend_url: '', backend_url: '',
  remark: '', version: null,
}

function Field({ label, required, children, className = '' }) {
  return (
    <label className={`block ${className}`}>
      <span className="mb-1 block text-xs text-muted-foreground">
        {label}{required && <span className="ml-0.5 text-danger">*</span>}
      </span>
      {children}
    </label>
  )
}

export default function AssetEntryV7() {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const mode = params.get('mode') || 'new'
  const assetCode = params.get('asset') || ''
  const claimKey = params.get('claim_key') || ''
  const prefillIp = params.get('ip') || ''
  const prefillName = params.get('name') || ''
  const prefillMac = params.get('mac') || ''
  const prefillCategory = params.get('category') || ''

  const [form, setForm] = useState({
    ...EMPTY_FORM, ip: prefillIp, asset_name: prefillName, mac: prefillMac, category_l1: prefillCategory,
  })
  const [orgOptions, setOrgOptions] = useState([])
  const [systems, setSystems] = useState([])
  const [tags, setTags] = useState([])
  const [relations, setRelations] = useState([])
  const [selectedTags, setSelectedTags] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const loadMeta = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [orgs, sysList, tagList] = await Promise.all([
        request('/asset/v7/org-options'),
        assetV7Api.systems({ page: 1, page_size: 100 }),
        assetV7Api.tags(),
      ])
      setOrgOptions(orgs.items || [])
      setSystems(sysList.items || [])
      setTags(tagList.items || [])
      if (mode === 'edit' && assetCode) {
        const detail = await assetV7Api.ledgerDetail(assetCode)
        const asset = detail.asset || {}
        setForm({
          ...EMPTY_FORM,
          asset_name: asset.asset_name || '',
          ip: asset.ip || '',
          org_node_id: asset.org_node_id || '',
          category_l1: asset.category_l1 || '',
          category_l2: asset.category_l2 || '',
          ip_external: asset.ip_external || '',
          ip_internal: asset.ip_internal || '',
          mac: asset.mac || '',
          deploy_env: asset.deploy_env || 'PROD',
          app_ops_owner: asset.owner || '',
          app_ops_owner_phone: asset.app_ops_owner_phone || '',
          security_owner: asset.security_owner || '',
          security_owner_phone: asset.security_owner_phone || '',
          biz_owner: asset.biz_owner || '',
          ops_owner: asset.ops_owner || '',
          os_name: asset.os_name || '',
          database_name: asset.database_name || '',
          device_vendor: asset.device_vendor || '',
          device_model: asset.device_model || '',
          app_name: asset.app_name || '',
          web_app: asset.web_app || '',
          frontend_url: asset.frontend_url || '',
          backend_url: asset.backend_url || '',
          remark: asset.remark || '',
          version: asset.version ?? null,
        })
        setRelations((detail.systems || []).map((item) => ({
          system_id: item.system_id,
          subsystem_id: item.subsystem_id || '',
          deploy_env: item.deploy_env || '',
          port: item.port || '',
          app_ops_org_id: item.app_ops_org_id || '',
          ops_owner: item.ops_owner || '',
          is_primary: item.is_primary,
        })))
        setSelectedTags((detail.tags || []).map((item) => item.tag_code))
      }
    } catch (e) {
      setError(e.message || '加载失败')
    } finally {
      setLoading(false)
    }
  }, [mode, assetCode])

  useEffect(() => { loadMeta() }, [loadMeta])

  const riskTags = useMemo(() => tags.filter((t) => t.dimension_code === 'RISK'), [tags])
  const subtypeTags = useMemo(() => tags.filter((t) => t.dimension_code === 'ASSET_SUBTYPE'), [tags])

  const setField = (key, value) => setForm((prev) => ({ ...prev, [key]: value }))

  const addRelation = () => {
    setRelations((prev) => [...prev, {
      system_id: '', subsystem_id: '', deploy_env: '', port: '',
      app_ops_org_id: '', ops_owner: '', is_primary: prev.length === 0,
    }])
  }
  const updateRelation = (index, key, value) => {
    setRelations((prev) => prev.map((row, i) => {
      if (i !== index) return key === 'is_primary' && value ? { ...row, is_primary: false } : row
      return { ...row, [key]: value }
    }))
  }
  const removeRelation = (index) => setRelations((prev) => prev.filter((_, i) => i !== index))

  const toggleTag = (code) => {
    setSelectedTags((prev) => (prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code]))
  }

  const submit = useCallback(async () => {
    if (!form.asset_name.trim()) return toast.error('请填写资产名称')
    if (!form.ip.trim()) return toast.error('请填写 IP')
    if (!form.org_node_id) return toast.error('请选择所属单位')
    if (!form.category_l1) return toast.error('请选择资产类别')
    setSubmitting(true)
    try {
      const payload = {
        ...form,
        org_node_id: Number(form.org_node_id),
        systems: relations
          .filter((row) => row.system_id)
          .map((row) => ({
            system_id: Number(row.system_id),
            subsystem_id: row.subsystem_id ? Number(row.subsystem_id) : null,
            deploy_env: row.deploy_env || null,
            port: row.port ? Number(row.port) : null,
            app_ops_org_id: row.app_ops_org_id ? Number(row.app_ops_org_id) : null,
            ops_owner: row.ops_owner || null,
            is_primary: Boolean(row.is_primary),
          })),
        tags: selectedTags,
        claim_key: claimKey || null,
      }
      if (mode === 'edit' && assetCode) {
        await assetV7Api.updateAsset(assetCode, payload)
        toast.success('资产已更新')
        navigate('/assets/center/ledger')
      } else {
        const res = await assetV7Api.createAsset(payload)
        toast.success(`已提交，等待运维确认入库（${res.asset_code}）`)
        navigate('/assets/center/inbound')
      }
    } catch (e) {
      toast.error(e.message || '提交失败')
    } finally {
      setSubmitting(false)
    }
  }, [form, relations, selectedTags, claimKey, mode, assetCode, navigate])

  if (error) {
    return <PageContainer><ErrorState description={error} onRetry={loadMeta} /></PageContainer>
  }
  if (loading) {
    return <PageContainer><Skeleton lines={10} className="mt-4" /></PageContainer>
  }

  const modeTip = mode === 'edit'
    ? `正在编辑 ${assetCode}`
    : claimKey
      ? `认领登记：${claimKey}`
      : '新建真资产，提交后进入待入库，由运维人员确认后计入台账'

  return (
    <PageContainer>
      <PageHeader
        title="资产录入"
        extra={<span className="text-xs text-muted-foreground">{modeTip}</span>}
        actions={
          <button type="button" className="btn-primary btn-sm" onClick={submit} disabled={submitting}>
            {mode === 'edit' ? <Save className="mr-1 h-4 w-4" /> : <Send className="mr-1 h-4 w-4" />}
            {mode === 'edit' ? '保存' : '提交入库'}
          </button>
        }
      />

      <Card className="mt-4">
        <div className="text-sm font-medium">基础信息</div>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
          <Field label="资产类别" required>
            <select className="input" value={form.category_l1} onChange={(e) => setField('category_l1', e.target.value)}>
              <option value="">请选择</option>
              {CATEGORY_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </Field>
          <Field label="资产名称" required>
            <input className="input" maxLength={64} value={form.asset_name} onChange={(e) => setField('asset_name', e.target.value)} />
          </Field>
          <Field label="IP" required>
            <input className="input font-mono" value={form.ip} onChange={(e) => setField('ip', e.target.value)} placeholder="IPv4" />
          </Field>
          <Field label="所属单位/部门" required>
            <select className="input" value={form.org_node_id} onChange={(e) => setField('org_node_id', e.target.value)}>
              <option value="">请选择</option>
              {orgOptions.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </Field>
          <Field label="二级分类">
            <input className="input" maxLength={64} value={form.category_l2} onChange={(e) => setField('category_l2', e.target.value)} />
          </Field>
          <Field label="部署环境">
            <select className="input" value={form.deploy_env} onChange={(e) => setField('deploy_env', e.target.value)}>
              <option value="PROD">生产</option>
              <option value="TEST">测试</option>
              <option value="DR">灾备</option>
              <option value="RANGE">靶场</option>
            </select>
          </Field>
          <Field label="外网 IP">
            <input className="input font-mono" maxLength={256} value={form.ip_external} onChange={(e) => setField('ip_external', e.target.value)} />
          </Field>
          <Field label="云内 IP">
            <input className="input font-mono" maxLength={256} value={form.ip_internal} onChange={(e) => setField('ip_internal', e.target.value)} />
          </Field>
          <Field label="MAC 地址">
            <input className="input font-mono" maxLength={32} value={form.mac} onChange={(e) => setField('mac', e.target.value)} />
          </Field>
        </div>
      </Card>

      <Card className="mt-4">
        <div className="flex items-center justify-between">
          <div className="text-sm font-medium">关联信息系统</div>
          <button type="button" className="btn-secondary btn-sm" onClick={addRelation}>+ 添加关联</button>
        </div>
        {relations.length === 0 && (
          <div className="mt-2 text-xs text-muted-foreground">暂未关联，可先建档，后续在信息系统管理中补充</div>
        )}
        <div className="mt-3 space-y-2">
          {relations.map((row, index) => (
            <div key={`rel-${index}`} className="grid grid-cols-1 gap-2 md:grid-cols-5">
              <CompactSelect value={row.system_id} onChange={(e) => updateRelation(index, 'system_id', e.target.value)}>
                <option value="">选择系统</option>
                {systems.map((item) => <option key={item.id} value={item.id}>{item.system_name}</option>)}
              </CompactSelect>
              <input
                className="input"
                placeholder="端口（可选）"
                value={row.port}
                onChange={(e) => updateRelation(index, 'port', e.target.value)}
              />
              <label className="flex items-center gap-1 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={Boolean(row.is_primary)}
                  onChange={(e) => updateRelation(index, 'is_primary', e.target.checked)}
                />
                主系统
              </label>
              <button type="button" className="text-left text-xs text-danger hover:underline" onClick={() => removeRelation(index)}>
                移除
              </button>
            </div>
          ))}
        </div>
      </Card>

      <Card className="mt-4">
        <div className="text-sm font-medium">标签</div>
        <div className="mt-3 flex flex-wrap gap-2">
          {riskTags.map((tag) => (
            <button
              key={tag.id}
              type="button"
              onClick={() => toggleTag(tag.tag_code)}
              className={`rounded-full border px-3 py-1 text-xs ${
                selectedTags.includes(tag.tag_code) ? 'border-brand bg-brand/10 text-brand' : 'border-border text-muted-foreground'
              }`}
            >
              风险：{tag.tag_name}
            </button>
          ))}
          {subtypeTags.map((tag) => (
            <button
              key={tag.id}
              type="button"
              onClick={() => toggleTag(tag.tag_code)}
              className={`rounded-full border px-3 py-1 text-xs ${
                selectedTags.includes(tag.tag_code) ? 'border-brand bg-brand/10 text-brand' : 'border-border text-muted-foreground'
              }`}
            >
              {tag.tag_name}
            </button>
          ))}
        </div>
      </Card>

      <Card className="mt-4">
        <div className="text-sm font-medium">运维与责任</div>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
          <Field label="责任人">
            <input className="input" value={form.app_ops_owner} onChange={(e) => setField('app_ops_owner', e.target.value)} />
          </Field>
          <Field label="责任人电话">
            <input className="input" value={form.app_ops_owner_phone} onChange={(e) => setField('app_ops_owner_phone', e.target.value)} />
          </Field>
          <Field label="安全责任人">
            <input className="input" value={form.security_owner} onChange={(e) => setField('security_owner', e.target.value)} />
          </Field>
          <Field label="安全责任人电话">
            <input className="input" value={form.security_owner_phone} onChange={(e) => setField('security_owner_phone', e.target.value)} />
          </Field>
          <Field label="业务负责人">
            <input className="input" value={form.biz_owner} onChange={(e) => setField('biz_owner', e.target.value)} />
          </Field>
          <Field label="运维负责人">
            <input className="input" value={form.ops_owner} onChange={(e) => setField('ops_owner', e.target.value)} />
          </Field>
        </div>
      </Card>

      <Card className="mt-4">
        <div className="text-sm font-medium">技术属性与硬件</div>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
          <Field label="操作系统">
            <input className="input" value={form.os_name} onChange={(e) => setField('os_name', e.target.value)} />
          </Field>
          <Field label="数据库">
            <input className="input" value={form.database_name} onChange={(e) => setField('database_name', e.target.value)} />
          </Field>
          <Field label="设备厂商">
            <input className="input" value={form.device_vendor} onChange={(e) => setField('device_vendor', e.target.value)} />
          </Field>
          <Field label="设备型号">
            <input className="input" value={form.device_model} onChange={(e) => setField('device_model', e.target.value)} />
          </Field>
          <Field label="APP 名称">
            <input className="input" value={form.app_name} onChange={(e) => setField('app_name', e.target.value)} />
          </Field>
          <Field label="Web 应用">
            <input className="input" value={form.web_app} onChange={(e) => setField('web_app', e.target.value)} />
          </Field>
          <Field label="前端地址">
            <input className="input" value={form.frontend_url} onChange={(e) => setField('frontend_url', e.target.value)} />
          </Field>
          <Field label="后端地址">
            <input className="input" value={form.backend_url} onChange={(e) => setField('backend_url', e.target.value)} />
          </Field>
          <Field label="备注" className="md:col-span-3">
            <textarea className="input" rows={2} maxLength={500} value={form.remark} onChange={(e) => setField('remark', e.target.value)} />
          </Field>
        </div>
      </Card>

      <div className="mt-4 flex justify-end gap-2">
        <button type="button" className="btn-secondary btn-sm" onClick={() => navigate(-1)}>取消</button>
        <button type="button" className="btn-primary btn-sm" onClick={submit} disabled={submitting}>
          {mode === 'edit' ? '保存' : '提交入库'}
        </button>
      </div>
    </PageContainer>
  )
}
