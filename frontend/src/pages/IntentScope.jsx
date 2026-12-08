import { useState } from 'react'
import {
  Radar, Search, RefreshCw, ShieldCheck, ListChecks, Boxes, Loader2, Workflow,
} from 'lucide-react'
import { request as apiRequest } from '../api/client'
import { toast } from '../store/toastStore'
import { inputCls } from '../components/property/FormControls'

const INTENT_LABELS = {
  threat_intel: { label: '威胁情报研判', desc: '查威胁情报、封禁、白名单、封禁记录' },
  asset_query: { label: '资产查询', desc: '查资产归属、搜索资产、资产发现' },
  file_ops: { label: '文件操作', desc: '读文档/Excel/PDF、生成文档' },
  device_action: { label: '设备动作', desc: '封禁/隔离/查询设备' },
  notification: { label: '通知发送', desc: '邮件/通知' },
  tool_manage: { label: '工具管理', desc: '创建/测试工具/智能体' },
  memory: { label: '记忆读写', desc: '保存/回忆' },
  general: { label: '其他（通用）', desc: '未命中任何意图分类，按通用处理' },
}

export default function IntentScope() {
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState(null)

  async function run() {
    if (!query.trim()) {
      toast.warning('请输入任务描述')
      return
    }
    setLoading(true)
    try {
      const r = await apiRequest(`/tools/intent-scope?q=${encodeURIComponent(query.trim())}`)
      setResult(r)
    } catch (e) {
      toast.error('查询失败: ' + (e.message || e))
    } finally {
      setLoading(false)
    }
  }

  const meta = result ? INTENT_LABELS[result.intent] || INTENT_LABELS.general : null

  return (
    <div className="w-full">
      <div className="mb-4">
        <h1 className="flex items-center gap-2 text-lg font-semibold text-foreground">
          <Radar className="h-5 w-5 text-primary" /> 意图解析（最小权限调试）
        </h1>
        <p className="mt-0.5 text-sm text-muted-foreground">
          输入一个任务描述，查看它被归到哪个意图、只允许调用哪些工具。防止 AI 越权调用无关工具。
        </p>
      </div>

      {/* 输入区 */}
      <div className="mb-4 flex gap-2">
        <input
          className={`${inputCls} flex-1`}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') run() }}
          placeholder="例如：查询这个 IP 的资产归属，并查一下威胁情报"
        />
        <button type="button" onClick={run} disabled={loading} className="btn-primary btn-sm">
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />} 解析
        </button>
      </div>

      {!result && (
        <div className="rounded-lg border border-dashed border-border p-8 text-center text-sm text-muted-foreground">
          输入任务描述后点击「解析」，查看意图分类与允许的工具白名单
        </div>
      )}

      {result && meta && (
        <div className="flex flex-col gap-3">
          {/* 意图分类 */}
          <div className="rounded-lg border border-border bg-card p-4">
            <div className="flex items-center gap-2 text-sm font-medium text-foreground">
              <ShieldCheck className="h-4 w-4 text-primary" /> 意图分类
            </div>
            <div className="mt-2 flex items-center gap-2">
              <span className="rounded border border-primary/40 bg-primary/10 px-2 py-0.5 text-sm font-medium text-primary">
                {meta.label}
              </span>
              <code className="font-mono text-xs text-muted-foreground">{result.intent}</code>
            </div>
            <p className="mt-1.5 text-xs text-muted-foreground">{meta.desc}</p>
            <p className="mt-1.5 text-xs text-muted-foreground">
              模式：<span className="font-medium text-foreground">{result.strict ? 'strict（拦截）' : 'warn（仅记录）'}</span>
              {' '}· {result.note || ''}
            </p>
          </div>

          {/* 允许的工具白名单 */}
          <div className="rounded-lg border border-border bg-card p-4">
            <div className="flex items-center gap-2 text-sm font-medium text-foreground">
              <ListChecks className="h-4 w-4 text-primary" /> 允许调用的工具（{result.allowed_tools ? result.allowed_tools.length : 0}）
            </div>
            {result.allowed_tools && result.allowed_tools.length > 0 ? (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {result.allowed_tools.map((t) => (
                  <span key={t} className="inline-flex items-center rounded border border-border bg-secondary px-2 py-0.5 font-mono text-xs text-foreground">
                    {t}
                  </span>
                ))}
              </div>
            ) : (
              <p className="mt-2 text-xs text-muted-foreground">该意图没有匹配到已启用的工具</p>
            )}
          </div>

          {/* 参数范围 + 调用次序 */}
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <div className="rounded-lg border border-border bg-card p-4">
              <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                <Boxes className="h-4 w-4 text-primary" /> 参数范围
              </div>
              {result.parameter_scope && Object.keys(result.parameter_scope).length > 0 ? (
                <pre className="mt-2 max-h-48 overflow-auto rounded bg-muted p-2 text-[11px] leading-relaxed text-foreground">
                  {JSON.stringify(result.parameter_scope, null, 2)}
                </pre>
              ) : (
                <p className="mt-2 text-xs text-muted-foreground">无参数限制</p>
              )}
            </div>
            <div className="rounded-lg border border-border bg-card p-4">
              <div className="flex items-center gap-2 text-sm font-medium text-foreground">
                <Workflow className="h-4 w-4 text-primary" /> 调用次序
              </div>
              {result.call_order && result.call_order.length > 0 ? (
                <ol className="mt-2 flex flex-col gap-1.5">
                  {result.call_order.map((intent, i) => {
                    const m = INTENT_LABELS[intent] || { label: intent }
                    return (
                      <li key={intent} className="flex items-center gap-2 text-xs">
                        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-[10px] font-medium text-primary">{i + 1}</span>
                        <span className="text-foreground">{m.label}</span>
                        <code className="font-mono text-muted-foreground">{intent}</code>
                      </li>
                    )
                  })}
                </ol>
              ) : (
                <p className="mt-2 text-xs text-muted-foreground">无调用次序</p>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
