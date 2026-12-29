import { useCallback, useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { assetV7Api } from '../../api/assetV7'
import { Badge, SegmentedTabs, Skeleton } from '../../components/ui'
import MacCandidatesPanel from './MacCandidatesPanel'

const TABS = [
  { key: 'overview', label: '概览' },
  { key: 'systems', label: '关联系统' },
  { key: 'discovery', label: '防护与发现' },
  { key: 'changes', label: '标签与变更' },
]

const STATUS_VARIANT = {
  IN_USE: 'success',
  PENDING_INBOUND: 'warning',
  REJECTED: 'warning',
  OUTBOUND_PENDING: 'info',
  OUT_OF_USE: 'neutral',
}

const STATUS_HINT = {
  PENDING_INBOUND: '待入库确认',
  REJECTED: '已退回',
  OUTBOUND_PENDING: '退库审批中',
}

function Field({ label, value, emptyText = '—' }) {
  const text = value || ''
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="truncate text-sm text-foreground" title={text}>{text || emptyText}</div>
    </div>
  )
}

export default function AssetDetailDrawer({ assetCode, onClose, onChanged }) {
  const [tab, setTab] = useState('overview')
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    if (!assetCode) return
    setLoading(true)
    setError('')
    try {
      setData(await assetV7Api.ledgerDetail(assetCode))
    } catch (e) {
      setError(e.message || '详情加载失败，请重试')
    } finally {
      setLoading(false)
    }
  }, [assetCode])

  useEffect(() => { load() }, [load])

  if (!assetCode) return null
  const asset = data?.asset || {}

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/30" onMouseDown={onClose}>
      <div
        className="flex h-full w-full max-w-[720px] flex-col overflow-hidden bg-card shadow-xl"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="truncate text-base font-medium text-foreground">{asset.asset_name || '资产详情'}</span>
              {asset.status_label && (
                <span title={STATUS_HINT[asset.status_code] || asset.status_label}>
                  <Badge variant={STATUS_VARIANT[asset.status_code] || 'neutral'}>{asset.status_label}</Badge>
                </span>
              )}
            </div>
            <div className="mt-1 font-mono text-xs text-muted-foreground">{assetCode}</div>
          </div>
          <button type="button" className="btn-secondary btn-sm" onClick={onClose}>
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="border-b border-border px-5 py-2">
          <SegmentedTabs items={TABS} value={tab} onChange={setTab} />
        </div>

        <div className="flex-1 overflow-auto px-5 py-4">
          {loading && <Skeleton lines={8} />}
          {error && <div className="text-sm text-danger">{error}</div>}
          {!loading && !error && tab === 'overview' && (
            <div className="grid grid-cols-2 gap-x-6 gap-y-4">
              <Field label="IP" value={asset.ip} />
              {/* IPv6 以台账字段为准：有值显示原值，没有就空着 */}
              <Field label="IPv6" value={asset.ipv6} emptyText="" />
              <Field label="外网 IP" value={asset.ip_external} />
              <Field label="云内 IP" value={asset.ip_internal} />
              <Field label="MAC" value={asset.mac} />
              <Field label="资产类别" value={asset.category_l1_name} />
              <Field label="二级分类" value={asset.category_l2} />
              <Field label="所属单位" value={asset.org_name} />
              <Field label="关联信息系统" value={asset.system_name} />
              <Field label="部署环境" value={asset.deploy_env_name} />
              <Field
                label="状态"
                value={STATUS_HINT[asset.status_code] ? `${asset.status_label}（${STATUS_HINT[asset.status_code]}）` : asset.status_label}
              />
              <Field label="入库方式" value={asset.inbound_mode_name} />
              <Field label="入库时间" value={asset.inbound_at} />
              <Field label="主机防护" value={asset.host_protection_name} />
              <Field label="终端防护" value={asset.terminal_protection_name} />
              <Field label="风险标签" value={asset.risk_name} />
              <Field label="责任人" value={asset.owner} />
              <Field label="安全责任人" value={asset.security_owner} />
              <Field label="联系电话" value={asset.security_owner_phone} />
              <Field label="设备厂商" value={asset.device_vendor} />
              <Field label="设备型号" value={asset.device_model} />
              <Field label="机房名称" value={asset.room_name} />
              <Field label="操作系统" value={asset.os_name} />
              <Field label="数据库" value={asset.database_name} />
              <Field label="资产等级" value={asset.asset_level} />
              <Field label="更新时间" value={asset.updated_at} />
            </div>
          )}
          {!loading && !error && tab === 'overview' && (
            <MacCandidatesPanel
              key={`${assetCode}:${asset.mac || ''}`}
              assetCode={assetCode}
              mac={asset.mac}
              macStatus={asset.mac_status}
              onChanged={onChanged}
            />
          )}

          {!loading && !error && tab === 'systems' && (
            <div className="space-y-3">
              {(data?.systems || []).length === 0 && (
                <div className="text-sm text-muted-foreground">未关联信息系统，请到信息系统管理中补关联</div>
              )}
              {(data?.systems || []).map((item) => (
                <div key={item.rel_id} className="rounded-lg border border-border p-3">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium">{item.system_name}</span>
                    {item.is_primary && <Badge variant="success">主系统</Badge>}
                  </div>
                  <div className="mt-2 grid grid-cols-3 gap-3 text-xs text-muted-foreground">
                    <span>子系统：{item.subsystem_name || '—'}</span>
                    <span>端口：{item.port || '—'}</span>
                    <span>环境：{item.deploy_env || '—'}</span>
                  </div>
                </div>
              ))}
            </div>
          )}

          {!loading && !error && tab === 'discovery' && (
            <div className="space-y-3">
              {(data?.discoveries || []).length === 0 && (
                <div className="text-sm text-muted-foreground">未匹配到发现记录（可能为手工录入资产）</div>
              )}
              {(data?.discoveries || []).map((item) => (
                <div key={item.discovery_key} className="rounded-lg border border-border p-3">
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-xs">{item.discovery_key}</span>
                    <Badge variant="neutral">{item.match_type}</Badge>
                  </div>
                  <div className="mt-2 text-xs text-muted-foreground">
                    来源表：{item.source_table} · 匹配 IP：{item.matched_ip || '—'}
                  </div>
                </div>
              ))}
            </div>
          )}

          {!loading && !error && tab === 'changes' && (
            <div className="space-y-3">
              <div className="flex flex-wrap gap-2">
                {(data?.tags || []).length === 0 && (
                  <span className="text-sm text-muted-foreground">暂无标签</span>
                )}
                {(data?.tags || []).map((tag) => (
                  <Badge key={`${tag.dimension}-${tag.tag_code}`} variant="info">
                    {tag.dimension === 'RISK' ? '风险' : '子类'}：{tag.tag_name}
                  </Badge>
                ))}
              </div>
              <div className="text-xs text-muted-foreground">最近 20 条变更</div>
              {(data?.changes || []).length === 0 && (
                <div className="text-sm text-muted-foreground">暂无变更记录</div>
              )}
              {(data?.changes || []).map((item) => (
                <div key={item.id} className="rounded-lg border border-border p-3 text-xs">
                  <div className="flex items-center justify-between text-muted-foreground">
                    <span>{item.operator_name || '系统'} · {item.change_type}</span>
                    <span>{item.created_at}</span>
                  </div>
                  <div className="mt-1 text-foreground">
                    {item.field_name}：{item.before_value || '—'} → {item.after_value || '—'}
                  </div>
                  {item.reason && <div className="mt-1 text-muted-foreground">原因：{item.reason}</div>}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
