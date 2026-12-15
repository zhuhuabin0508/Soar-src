import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, FileSpreadsheet, Plus, Upload } from 'lucide-react'
import { assetsApi } from '../../api/assets'
import { toast } from '../../store/toastStore'
import {
  Card, CompactSelect, PageContainer, PageHeader, SegmentedTabs,
} from '../../components/ui'
import { inputCls, labelCls } from '../../components/property/FormControls'
import { hasPermission } from '../../utils/permissions'

const TABS = [
  { key: 'single', label: '单个资产录入' },
  { key: 'batch', label: '批量导入' },
]

const EMPTY_FORM = {
  type_code: 'host_asset',
  name: '',
  ip: '',
  department: '',
  owner: '',
  criticality: 'medium',
  status: 'in_use',
}

export default function AssetEntry() {
  const canEdit = hasPermission('asset_list', 'edit')
  const canImport = hasPermission('asset_list', 'import')
  const visibleTabs = useMemo(
    () => TABS.filter((item) => (item.key === 'single' ? canEdit : canImport)),
    [canEdit, canImport],
  )
  const [tab, setTab] = useState('single')
  const [templates, setTemplates] = useState([])
  const [form, setForm] = useState(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [importing, setImporting] = useState(false)
  const [importResult, setImportResult] = useState(null)
  const effectiveTab = visibleTabs.some((item) => item.key === tab)
    ? tab
    : (visibleTabs[0]?.key || 'single')

  useEffect(() => {
    assetsApi.listTemplates()
      .then((items) => setTemplates(items || []))
      .catch(() => setTemplates([]))
  }, [])

  const setField = (key) => (e) => setForm((prev) => ({ ...prev, [key]: e.target.value }))

  const handleSave = useCallback(async () => {
    if (!canEdit) return
    if (!form.name.trim() || !form.ip.trim()) {
      toast.error('资产名称和 IP 为必填项')
      return
    }
    setSaving(true)
    try {
      await assetsApi.create({
        type_code: form.type_code,
        name: form.name.trim(),
        ip: form.ip.trim(),
        department: form.department.trim(),
        owner: form.owner.trim(),
        criticality: form.criticality,
        status: form.status,
      })
      toast.success('资产已录入')
      setForm((prev) => ({ ...EMPTY_FORM, type_code: prev.type_code }))
    } catch (e) {
      toast.error(e.message || '录入失败')
    } finally {
      setSaving(false)
    }
  }, [form, canEdit])

  const handleTemplate = async () => {
    if (!canImport) return
    try {
      await assetsApi.downloadImportTemplate(form.type_code)
    } catch (e) {
      toast.error(e.message || '下载模板失败')
    }
  }

  const handleImport = async (event) => {
    if (!canImport) return
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setImporting(true)
    setImportResult(null)
    try {
      const res = await assetsApi.importAssets(file, 'skip', form.type_code)
      setImportResult(res)
      toast.success(`导入完成：新增 ${res.inserted || 0}，更新 ${res.updated || 0}，跳过 ${res.skipped || 0}`)
    } catch (e) {
      toast.error(e.message || '导入失败')
    } finally {
      setImporting(false)
    }
  }

  if (!canEdit && !canImport) {
    return (
      <PageContainer>
        <PageHeader title="资产录入" />
        <Card className="mt-4">
          <div className="py-12 text-center text-sm text-muted-foreground">
            当前账号只有资产查看权限，无法录入或导入资产。请联系管理员授予“资产清单 - 编辑/导入”权限。
          </div>
        </Card>
      </PageContainer>
    )
  }

  return (
    <PageContainer>
      <PageHeader
        title="资产录入"
        extra={<span className="text-xs text-muted-foreground">单条/批量写入现有台账</span>}
        tabs={<SegmentedTabs items={visibleTabs} value={effectiveTab} onChange={setTab} />}
      />

      {effectiveTab === 'single' ? (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div>
              <label className={labelCls}>资产类型模板</label>
              <CompactSelect value={form.type_code} onChange={setField('type_code')} className="w-full">
                {(templates.length ? templates : [{ code: 'host_asset', name: '主机资产' }]).map((item) => (
                  <option key={item.code} value={item.code}>{item.name}</option>
                ))}
              </CompactSelect>
            </div>
            <div>
              <label className={labelCls}>资产名称 *</label>
              <input className={inputCls} value={form.name} onChange={setField('name')} placeholder="如 web-01" />
            </div>
            <div>
              <label className={labelCls}>IP *</label>
              <input className={inputCls} value={form.ip} onChange={setField('ip')} placeholder="如 10.1.1.10" />
            </div>
            <div>
              <label className={labelCls}>归属部门</label>
              <input className={inputCls} value={form.department} onChange={setField('department')} placeholder="如 数据管理局" />
            </div>
            <div>
              <label className={labelCls}>负责人</label>
              <input className={inputCls} value={form.owner} onChange={setField('owner')} placeholder="如 张三" />
            </div>
            <div>
              <label className={labelCls}>重要性</label>
              <CompactSelect value={form.criticality} onChange={setField('criticality')} className="w-full">
                <option value="low">低</option>
                <option value="medium">中</option>
                <option value="high">高</option>
                <option value="critical">严重</option>
              </CompactSelect>
            </div>
            <div>
              <label className={labelCls}>状态</label>
              <CompactSelect value={form.status} onChange={setField('status')} className="w-full">
                <option value="in_use">在用</option>
                <option value="idle">闲置</option>
                <option value="repair">维修</option>
                <option value="retired">报废</option>
                <option value="lost">丢失</option>
              </CompactSelect>
            </div>
          </div>
          <div className="mt-5 flex justify-end">
            <button type="button" className="btn-primary btn-sm" onClick={handleSave} disabled={saving}>
              <Plus className="mr-1 h-4 w-4" /> {saving ? '保存中…' : '保存资产'}
            </button>
          </div>
        </Card>
      ) : (
        <Card className="mt-4">
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div>
              <label className={labelCls}>资产类型模板</label>
              <CompactSelect value={form.type_code} onChange={setField('type_code')} className="w-full">
                {(templates.length ? templates : [{ code: 'host_asset', name: '主机资产' }]).map((item) => (
                  <option key={item.code} value={item.code}>{item.name}</option>
                ))}
              </CompactSelect>
            </div>
            <div className="flex items-end gap-2">
              <button type="button" className="btn-secondary btn-sm" onClick={handleTemplate}>
                <Download className="mr-1 h-4 w-4" /> 下载模板
              </button>
              <label className={`btn-primary btn-sm cursor-pointer ${importing ? 'pointer-events-none opacity-60' : ''}`}>
                <Upload className="mr-1 h-4 w-4" /> {importing ? '导入中…' : '选择文件导入'}
                <input type="file" accept=".csv,.xlsx,.xls" className="hidden" onChange={handleImport} />
              </label>
            </div>
          </div>

          <div className="mt-4 rounded-lg border border-border bg-muted/30 px-4 py-3 text-xs text-muted-foreground">
            <div className="flex items-center gap-2 font-medium text-foreground">
              <FileSpreadsheet className="h-4 w-4" /> 导入说明
            </div>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>支持 CSV / XLSX / XLS，冲突策略默认跳过已存在的标识。</li>
              <li>按当前选择的资产类型模板字段生成模板，请勿修改表头。</li>
              <li>导入结果会显示新增、更新、跳过数量。</li>
            </ul>
          </div>

          {importResult && (
            <div className="mt-4 rounded-lg border border-border px-4 py-3 text-sm">
              <div className="font-medium text-foreground">导入结果</div>
              <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-muted-foreground md:grid-cols-4">
                <span>总数：{importResult.total ?? 0}</span>
                <span>新增：{importResult.inserted ?? 0}</span>
                <span>更新：{importResult.updated ?? 0}</span>
                <span>跳过：{importResult.skipped ?? 0}</span>
              </div>
            </div>
          )}
        </Card>
      )}
    </PageContainer>
  )
}
