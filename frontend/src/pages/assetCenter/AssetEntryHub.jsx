import { useSearchParams } from 'react-router-dom'
import AssetEntryV7 from './AssetEntryV7'
import ImportCenter from './ImportCenter'
import { PageContainer, PageHeader, SegmentedTabs } from '../../components/ui'

const TABS = [
  { key: 'entry', label: '资产录入' },
  { key: 'import', label: '批量导入' },
]

export default function AssetEntryHub() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') === 'import' ? 'import' : 'entry'
  const editing = params.get('mode') === 'edit'

  const setTab = (next) => {
    const nextParams = new URLSearchParams(params)
    if (next === 'import') nextParams.set('tab', 'import')
    else nextParams.delete('tab')
    setParams(nextParams, { replace: true })
  }

  return (
    <PageContainer>
      <PageHeader
        title={editing && tab === 'entry' ? '编辑资产' : '资产录入'}
        extra={(
          <span className="text-xs text-muted-foreground">
            {tab === 'import' ? '上传校验后确认写入' : '单条录入提交后进入入库确认'}
          </span>
        )}
        tabs={<SegmentedTabs items={TABS} value={tab} onChange={setTab} />}
      />
      <div className={tab === 'entry' ? '' : 'hidden'}>
        <AssetEntryV7 embedded />
      </div>
      <div className={tab === 'import' ? '' : 'hidden'}>
        <ImportCenter embedded />
      </div>
    </PageContainer>
  )
}
