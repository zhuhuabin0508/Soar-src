// 安全GPT分析结果人工纠正
// - 结构化纠正输入：纠正说明 / 正确判定结论 / 风险等级 / 处置参考 / 被纠正的维度
// - 澄清交互：安全GPT认为信息不足时逐轮提问，专家逐题回答，直至生成可复用的经验规则
// - 规则展示：生成的经验规则及其自动归入的存储位置（运营规则库 / 知识库）
import { useEffect, useMemo, useState } from 'react'
import { Bot, Eye, ShieldCheck, UserCheck } from 'lucide-react'
import { alertCorrectionApi } from '../api/alert'
import { confirm } from './ConfirmDialog'
import { Drawer } from './Dialog'
import { inputBaseCls } from './property/FormControls'
import { Badge, Button } from './ui'
import { toast } from '../store/toastStore'

const RISK_LEVELS = ['严重', '高危', '中危', '低危', '信息']
const ERROR_FIELD_OPTIONS = ['研判结论', '风险等级', '根因分析', '行为链', '处置建议']
const MAX_ROUNDS = 6
// 供其他页面复用的展示常量
export const CORRECTION_MAX_ROUNDS = MAX_ROUNDS

export const CORRECTION_STATUS_META = {
  processing: { label: '安全GPT处理中', variant: 'info' },
  clarifying: { label: '待专家补充', variant: 'warning' },
  completed: { label: '已生成规则', variant: 'success' },
  failed: { label: '未生成规则', variant: 'danger' },
  cancelled: { label: '已取消', variant: 'neutral' },
}

export const RISK_VARIANT = { 严重: 'danger', 高危: 'danger', 中危: 'warning', 低危: 'info', 信息: 'neutral' }

const fmtTime = (t) => (t ? String(t).replace('T', ' ').slice(0, 19) : '--')

const text = (value) => (value == null ? '' : String(value).trim())

// 长文本分段：先按换行拆，再按句末标点拆成短句，逐条展示
export function splitSentences(value) {
  const raw = text(value)
  if (!raw) return []
  return raw
    .split(/\n+/)
    .flatMap((line) => line.split(/(?<=[。！？；;])\s*/))
    .map((item) => item.trim())
    .filter(Boolean)
}

export function Paragraphs({ value, className = '' }) {
  const items = splitSentences(value)
  if (!items.length) return <span className="text-muted-foreground">--</span>
  if (items.length === 1) return <span className={className}>{items[0]}</span>
  return (
    <ul className={`space-y-1 ${className}`}>
      {items.map((item, index) => (
        <li key={index} className="flex gap-1.5">
          <span className="shrink-0 text-muted-foreground">•</span>
          <span className="min-w-0 flex-1 break-words">{item}</span>
        </li>
      ))}
    </ul>
  )
}

function Field({ label, required, hint, children }) {
  return (
    <div>
      <div className="mb-1.5 flex flex-wrap items-baseline gap-x-1.5 text-xs">
        <span className="font-medium text-foreground">{label} {required && <span className="text-destructive">*</span>}</span>
        {hint && <span className="text-muted-foreground">{hint}</span>}
      </div>
      {children}
    </div>
  )
}

// 经验规则卡片：规则内容 + 自动归入的存储位置
export function ExperienceRuleCard({ rule, compact = false, onShowHits }) {
  if (!rule) return null
  const storage = rule.storage || {}
  const kb = storage.knowledge_base
  const storageText = rule.library === 'ops_rule' ? '运营规则 › 经验规则' : `知识库 › ${kb?.kb_name || '安全GPT经验规则库'}`
  return (
    <div className="rounded-lg border border-border bg-background p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="break-all text-sm font-semibold text-foreground">{rule.name}</span>
            <Badge variant="info">{rule.library_label || '知识库'}</Badge>
            {rule.enabled === false && <Badge variant="neutral">已停用</Badge>}
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted-foreground">专家判定</span>
            <span className="text-sm font-medium text-foreground">{rule.verdict || '--'}</span>
            {rule.risk_level && <Badge variant={RISK_VARIANT[rule.risk_level] || 'neutral'}>{rule.risk_level}</Badge>}
          </div>
        </div>
        {!compact && onShowHits && (
          <Button size="sm" variant="ghost" onClick={() => onShowHits(rule)}><Eye className="h-3.5 w-3.5" />调用记录</Button>
        )}
      </div>
      <div className="mt-2 space-y-2 text-xs leading-relaxed text-foreground">
        <div>
          <div className="mb-0.5 text-muted-foreground">规则内容</div>
          <Paragraphs value={rule.statement} />
        </div>
        {rule.conditions_text && (
          <div>
            <div className="mb-0.5 text-muted-foreground">判定条件</div>
            <div>{rule.conditions_text}</div>
          </div>
        )}
        {!compact && rule.keywords?.length > 0 && (
          <div className="flex flex-wrap items-center gap-1">
            <span className="mr-1 text-muted-foreground">特征关键词</span>
            {rule.keywords.map((keyword) => <Badge key={keyword} variant="neutral">{keyword}</Badge>)}
          </div>
        )}
        {rule.disposal && (
          <div>
            <div className="mb-0.5 text-muted-foreground">处置参考</div>
            <Paragraphs value={rule.disposal} />
          </div>
        )}
        {!compact && rule.scope_note && (
          <div>
            <div className="mb-0.5 text-muted-foreground">适用范围</div>
            <Paragraphs value={rule.scope_note} />
          </div>
        )}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border pt-2 text-[11px] text-muted-foreground">
        <span>存储位置：{storageText}</span>
        {rule.created_by && <span>纠正人：{rule.created_by}</span>}
        {rule.created_at && <span>{fmtTime(rule.created_at)}</span>}
      </div>
      {!compact && rule.library_reason && (
        <div className="mt-1 text-[11px] text-muted-foreground">归类依据：{rule.library_reason}</div>
      )}
    </div>
  )
}

export const isCorrectionActive = (item) => item?.status === 'processing' || item?.status === 'clarifying'

// 纠正会话的完整交互过程（专家输入与安全GPT的逐轮澄清问答）
export function CorrectionTranscript({ session }) {
  const turns = session.turns || []
  return (
    <div className="space-y-2">
      {turns.map((turn) => {
        const input = turn.expert_input || {}
        const output = turn.gpt_output || {}
        const isAnswer = Array.isArray(input.answers)
        return (
          <div key={turn.id} className="rounded-lg border border-border bg-muted/20 p-3">
            <div className="mb-2 flex items-center gap-2 text-xs">
              <span className="font-medium text-foreground">第 {turn.round} 轮</span>
              <Badge variant={turn.status === 'error' ? 'danger' : turn.status === 'rule' ? 'success' : turn.status === 'processing' ? 'info' : 'warning'}>
                {turn.status === 'error' ? '调用失败' : turn.status === 'rule' ? '生成规则' : turn.status === 'processing' ? '处理中' : '澄清提问'}
              </Badge>
              {turn.model_name && <span className="text-muted-foreground">模型：{turn.model_name}</span>}
              {turn.duration_ms != null && <span className="text-muted-foreground">耗时 {Math.round(turn.duration_ms / 1000)} 秒</span>}
              {turn.created_at && <span className="text-muted-foreground">{fmtTime(turn.created_at)}</span>}
            </div>
            <div className="space-y-2 text-xs">
              <div className="flex gap-2">
                <UserCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
                <div className="min-w-0 flex-1">
                  <div className="text-muted-foreground">{isAnswer ? '专家补充回答' : '专家纠正内容'}</div>
                  {isAnswer ? (
                    input.retry ? <div className="text-foreground">重新提交上一轮内容</div> : (
                      <ul className="mt-1 space-y-1">
                        {input.answers.map((item, index) => (
                          <li key={index} className="break-words">
                            <span className="text-muted-foreground">问：{item.question}</span>
                            <br />
                            <span className="text-foreground">答：{item.answer}</span>
                          </li>
                        ))}
                      </ul>
                    )
                  ) : (
                    <ul className="mt-1 space-y-0.5">
                      <li><span className="text-muted-foreground">纠正说明：</span>{text(input.error_description) || '--'}</li>
                      <li><span className="text-muted-foreground">正确判定：</span>{text(input.correct_verdict) || '--'}</li>
                      {input.risk_level && <li><span className="text-muted-foreground">风险等级：</span>{input.risk_level}</li>}
                      {text(input.disposal) && <li><span className="text-muted-foreground">处置参考：</span>{text(input.disposal)}</li>}
                    </ul>
                  )}
                </div>
              </div>
              <div className="flex gap-2">
                <Bot className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" />
                <div className="min-w-0 flex-1">
                  {turn.status === 'processing' ? (
                    <div className="text-muted-foreground">安全GPT正在处理本轮内容…</div>
                  ) : turn.status === 'error' ? (
                    <div className="text-destructive">{turn.error_msg || '安全GPT调用失败'}</div>
                  ) : turn.status === 'rule' ? (
                    <div className="text-foreground">信息已足够，已生成标准化经验规则。</div>
                  ) : (
                    <>
                      <div className="text-muted-foreground">安全GPT需要进一步确认以下信息：</div>
                      <ul className="mt-1 space-y-1.5">
                        {(output.questions || []).map((question, index) => (
                          <li key={index} className="break-words">
                            <span className="text-foreground">{index + 1}. {question.question}</span>
                            {question.reason && <span className="text-muted-foreground">（{question.reason}）</span>}
                          </li>
                        ))}
                      </ul>
                    </>
                  )}
                </div>
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}

const emptyForm = () => ({ error_description: '', correct_verdict: '', risk_level: '', disposal: '', error_fields: [] })

// 人工纠正弹窗：填写纠正 → 澄清问答 → 生成规则
export default function AlertGptCorrection({ open, alertId, analysis, initial, onClose, onCompleted }) {
  const [session, setSession] = useState(null)
  const [form, setForm] = useState(emptyForm)
  const [answers, setAnswers] = useState({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setSession(initial || null)
    setForm(emptyForm())
    setAnswers({})
    setBusy(false)
    setError('')
    // 仅在打开弹窗时读取进行中的会话：外部刷新记录时不重置正在填写的回答
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, alertId])

  const result = analysis?.result || {}
  // 最新一轮澄清问题：专家需逐题回答
  const pendingQuestions = useMemo(() => {
    const turns = session?.turns || []
    const last = turns[turns.length - 1]
    if (session?.status !== 'clarifying' || !last || last.status !== 'clarify') return []
    return last.gpt_output?.questions || []
  }, [session])
  const lastTurn = (session?.turns || [])[(session?.turns || []).length - 1]
  const lastFailed = session?.status === 'clarifying' && lastTurn?.status === 'error'

  const apply = (data) => {
    setSession(data)
    if (data.status === 'completed') onCompleted?.(data)
  }

  // 每轮交互在后台处理（模型推理耗时较长）：处理中时轮询会话状态，直到得到澄清问题或生成的规则
  useEffect(() => {
    if (!open || !session || session.status !== 'processing') return undefined
    let stopped = false
    const refresh = async () => {
      try {
        const res = await alertCorrectionApi.list(alertId)
        if (stopped) return
        const latest = (res.items || []).find((item) => item.id === session.id)
        if (latest) apply(latest)
      } catch {
        // 轮询失败时等待下一次轮询
      }
    }
    const timer = setInterval(refresh, 4000)
    return () => { stopped = true; clearInterval(timer) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, alertId, session?.id, session?.status])

  const run = async (task) => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      apply(await task())
    } catch (err) {
      setError(err.message || '提交失败，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  const submit = () => {
    const body = {
      error_description: form.error_description.trim(),
      correct_verdict: form.correct_verdict.trim(),
      risk_level: form.risk_level,
      disposal: form.disposal.trim(),
      error_fields: form.error_fields,
    }
    if (!body.error_description) { setError('请填写纠正说明'); return }
    if (!body.correct_verdict) { setError('请填写正确判定结论'); return }
    run(() => alertCorrectionApi.create(alertId, body))
  }

  const submitAnswers = () => {
    const filled = pendingQuestions
      .map((question, index) => ({ question: question.question, answer: (answers[index] || '').trim() }))
      .filter((item) => item.answer)
    if (!filled.length) { setError('请至少回答一个澄清问题'); return }
    run(() => alertCorrectionApi.answer(alertId, session.id, { answers: filled }))
  }

  const retry = () => run(() => alertCorrectionApi.answer(alertId, session.id, { answers: [], retry: true }))

  const cancel = async () => {
    // 纠正抽屉位于告警详情抽屉之上，确认框需再上一层，避免被抽屉遮挡
    if (!(await confirm({
      title: '取消人工纠正',
      message: '取消后本次纠正不会生成经验规则，已填写的内容仍会保留在纠正记录中。',
      variant: 'danger',
      zIndex: 'z-[140]',
    }))) return
    run(() => alertCorrectionApi.cancel(alertId, session.id))
  }

  const setF = (patch) => setForm((prev) => ({ ...prev, ...patch }))
  const toggleField = (name) => setF({
    error_fields: form.error_fields.includes(name)
      ? form.error_fields.filter((item) => item !== name)
      : [...form.error_fields, name],
  })

  const footer = (
    <div className="flex w-full items-center justify-between gap-2">
      <div className="text-xs text-muted-foreground">
        纠正过程与安全GPT的交互将完整记录，支持追溯
      </div>
      <div className="flex items-center gap-2">
        {session?.status === 'clarifying' && (
          <Button variant="secondary" onClick={cancel} disabled={busy}>取消纠正</Button>
        )}
        <Button variant="secondary" onClick={onClose} disabled={busy}>{session?.status === 'completed' ? '关闭' : '稍后处理'}</Button>
        {!session && <Button onClick={submit} disabled={busy}>{busy ? '提交中…' : '提交纠正'}</Button>}
        {session?.status === 'clarifying' && lastFailed && <Button onClick={retry} disabled={busy}>{busy ? '重试中…' : '重试'}</Button>}
        {session?.status === 'clarifying' && pendingQuestions.length > 0 && (
          <Button onClick={submitAnswers} disabled={busy}>{busy ? '提交中…' : '提交回答'}</Button>
        )}
      </div>
    </div>
  )

  return (
    // 从告警详情抽屉（z-[110]）内打开：抽屉层级取 z-[130]，高于详情抽屉与日志详情弹层（z-[120]）
    <Drawer
      open={open}
      title="人工纠正安全GPT分析结果"
      width="w-[760px]"
      zIndex="z-[130]"
      closeOnOverlayClick={false}
      onClose={() => { if (!busy) onClose() }}
      footer={footer}
    >
      <div className="space-y-3">
        {/* 被纠正的安全GPT原结论 */}
        <div className="rounded-lg border border-border bg-muted/30 p-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted-foreground">安全GPT原结论</span>
            <span className="text-sm font-semibold text-foreground">{result.verdict || '--'}</span>
            {result.risk_level && <Badge variant={RISK_VARIANT[result.risk_level] || 'neutral'}>{result.risk_level}</Badge>}
          </div>
          {result.headline && <p className="mt-1 text-xs leading-relaxed text-foreground">{result.headline}</p>}
        </div>

        {error && <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">{error}</div>}

        {!session && (
          <div className="space-y-4">
            <div>
              <Field label="纠正说明" required hint="说明安全GPT的分析错在哪里、正确结论的依据是什么，越具体越有助于生成可复用的规则">
                <textarea
                  className={`${inputBaseCls} w-full resize-y text-sm leading-relaxed`}
                  rows={6}
                  maxLength={4000}
                  disabled={busy}
                  placeholder="例如：GPT 将该请求判定为攻击成功，但该账号为资产责任人，请求为只读查询，响应未返回敏感数据，属于例行巡检。"
                  value={form.error_description}
                  onChange={(e) => setF({ error_description: e.target.value })}
                />
              </Field>
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="正确判定结论" required hint="不超过 60 字">
                <input className={`${inputBaseCls} h-8 w-full text-sm`} maxLength={60} disabled={busy}
                  placeholder="例如：正常业务巡检，非攻击" value={form.correct_verdict}
                  onChange={(e) => setF({ correct_verdict: e.target.value })} />
              </Field>
              <Field label="风险等级" hint="选填">
                <select className={`${inputBaseCls} h-8 w-full text-sm`} disabled={busy} value={form.risk_level}
                  onChange={(e) => setF({ risk_level: e.target.value })}>
                  <option value="">未指定</option>
                  {RISK_LEVELS.map((level) => <option key={level} value={level}>{level}</option>)}
                </select>
              </Field>
            </div>
            <Field label="处置参考" hint="选填，处置对象、动作与验证方法">
              <textarea
                className={`${inputBaseCls} w-full resize-y text-sm leading-relaxed`}
                rows={4}
                maxLength={4000}
                disabled={busy}
                placeholder="例如：无需处置，核对巡检账号后关闭告警；如账号非责任人所有，重置该账号凭据并验证旧凭据失效。"
                value={form.disposal}
                onChange={(e) => setF({ disposal: e.target.value })}
              />
            </Field>
            <div>
              <Field label="被纠正的维度" hint="选填">
                <div className="flex flex-wrap gap-2">
                  {ERROR_FIELD_OPTIONS.map((name) => {
                    const active = form.error_fields.includes(name)
                    return (
                      <button
                        key={name}
                        type="button"
                        disabled={busy}
                        onClick={() => toggleField(name)}
                        className={`rounded-md border px-2.5 py-1 text-xs transition ${
                          active ? 'border-primary bg-primary/10 text-primary' : 'border-border text-muted-foreground hover:text-foreground'
                        }`}
                      >
                        {name}
                      </button>
                    )
                  })}
                </div>
              </Field>
            </div>
          </div>
        )}

        {session && session.status !== 'completed' && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge variant={CORRECTION_STATUS_META[session.status]?.variant || 'neutral'}>
                {CORRECTION_STATUS_META[session.status]?.label || session.status}
              </Badge>
              {session.status === 'clarifying' && (
                <span className="text-muted-foreground">安全GPT正在补充生成规则所需的信息，最多 {MAX_ROUNDS} 轮，当前第 {session.round_count} 轮</span>
              )}
            </div>
            {session.status === 'failed' && (
              <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
                {session.error_msg || '未能生成经验规则'}
              </div>
            )}
            <CorrectionTranscript session={session} />
            {session.status === 'processing' && (
              <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs leading-relaxed text-muted-foreground">
                安全GPT正在根据你提交的内容判断是否需要澄清，或生成可复用的经验规则，通常需要 1～3 分钟。
                可以先关闭弹窗，完成后在告警的「人工纠正」区域继续查看。
              </div>
            )}
            {session.status === 'clarifying' && pendingQuestions.length > 0 && (
              <div className="space-y-3 rounded-lg border border-border bg-background p-3">
                <div className="text-xs font-medium text-foreground">请补充以下信息</div>
                {pendingQuestions.map((question, index) => (
                  <div key={index}>
                    <div className="mb-1 text-xs text-foreground">
                      {index + 1}. {question.question}
                      {question.dimension && <span className="ml-1.5 text-muted-foreground">（{question.dimension}）</span>}
                    </div>
                    {question.example && <div className="mb-1 text-[11px] text-muted-foreground">回答示例：{question.example}</div>}
                    <textarea
                      className={`${inputBaseCls} w-full resize-y text-sm leading-relaxed`}
                      rows={3}
                      maxLength={2000}
                      disabled={busy}
                      placeholder="请输入你的回答"
                      value={answers[index] || ''}
                      onChange={(e) => setAnswers((prev) => ({ ...prev, [index]: e.target.value }))}
                    />
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {session?.status === 'completed' && (
          <div className="space-y-3">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
              <ShieldCheck className="h-4 w-4 text-success" />已生成经验规则并关联到本告警
            </div>
            <ExperienceRuleCard rule={session.rule} />
            <div className="text-xs text-muted-foreground">
              后续同类告警进行安全GPT分析时将自动调用该规则；可在「运营规则 › 经验规则」中查看调用情况或停用。
            </div>
          </div>
        )}
      </div>
    </Drawer>
  )
}
