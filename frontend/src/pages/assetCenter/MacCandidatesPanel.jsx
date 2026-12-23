import { useCallback, useEffect, useState } from 'react'
import { assetV7Api } from '../../api/assetV7'
import { hasPermission } from '../../utils/permissions'
import { Badge, Pagination } from '../../components/ui'

const STATUS_LABEL = { online: '在线', offline: '离线', disabled: '已禁用', unknown: '未知' }
const PAGE_SIZE = 10

// 资产详情里的 MAC 候选：来自清洗主机表，一个来源一行；多个候选没有自动选定时由人在这里选
export default function MacCandidatesPanel({ assetCode, mac, macStatus, onChanged }) {
  const [data, setData] = useState(null)
  const [page, setPage] = useState(1)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busyMac, setBusyMac] = useState('')
  const canEdit = hasPermission('asset_list', 'edit')

  const load = useCallback(async () => {
    setError('')
    try {
      setData(await assetV7Api.macCandidates(assetCode, { page, page_size: PAGE_SIZE }))
    } catch (e) {
      setError(e.message || '候选加载失败')
    }
  }, [assetCode, page])

  useEffect(() => { load() }, [load])

  const select = async (candidate) => {
    setBusyMac(candidate.mac)
    setNotice('')
    setError('')
    try {
      await assetV7Api.selectMac(assetCode, { mac: candidate.mac })
      setNotice(`已选定 MAC：${candidate.mac}`)
      await load()
      if (onChanged) onChanged()
    } catch (e) {
      setError(e.message || '选定失败')
    } finally {
      setBusyMac('')
    }
  }

  if (!data) return null
  const items = data.items || []
  const pending = macStatus === 'PENDING_SELECT'
  const reselect = macStatus === 'RESELECT'

  return (
    <div className="mt-4 rounded-lg border border-border p-3">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>MAC 候选</span>
        {pending && <Badge variant="warning">待选定</Badge>}
        {reselect && <Badge variant="danger">待重选（原选定来源没了或又冲突，请重新选定）</Badge>}
        <span>共 {data.total} 条记录</span>
      </div>
      {notice && <div className="mt-2 text-xs text-success">{notice}</div>}
      {error && <div className="mt-2 text-xs text-danger">{error}</div>}
      {items.length === 0 && <div className="mt-2 text-xs text-muted-foreground">清洗主机表里没有这个 IP 的 MAC 记录</div>}
      {items.length > 0 && (
        <table className="mt-2 w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              <th className="py-1 pr-3 font-normal">来源</th>
              <th className="py-1 pr-3 font-normal">机器名称</th>
              <th className="py-1 pr-3 font-normal">MAC</th>
              <th className="py-1 pr-3 font-normal">在线状态</th>
              <th className="py-1 pr-3 font-normal">来源编号</th>
              <th className="py-1 font-normal" />
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={`${item.source_code}:${item.source_id}`} className="border-t border-border">
                <td className="py-1 pr-3">{item.source_name}</td>
                <td className="py-1 pr-3">{item.asset_name || '—'}</td>
                <td className="py-1 pr-3 font-mono">{item.mac}</td>
                <td className="py-1 pr-3">{STATUS_LABEL[item.status] || item.status}</td>
                <td className="py-1 pr-3 font-mono text-muted-foreground">{item.source_id}</td>
                <td className="py-1 text-right">
                  {canEdit && item.mac !== mac && (
                    <button
                      type="button"
                      className="text-xs text-brand hover:underline disabled:opacity-50"
                      disabled={busyMac !== ''}
                      onClick={() => select(item)}
                    >
                      {busyMac === item.mac ? '处理中…' : (mac ? '改为这个' : '选定')}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {data.total > PAGE_SIZE && (
        <Pagination
          className="mt-2"
          page={page}
          pageSize={PAGE_SIZE}
          total={data.total}
          onPageChange={setPage}
          showPageSize={false}
        />
      )}
    </div>
  )
}
