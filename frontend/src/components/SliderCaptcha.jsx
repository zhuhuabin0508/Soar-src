// 登录页滑块拼图验证码：拖动拼图块对准背景缺口，松手提交 x 坐标
// - 后端 GET /auth/captcha 返回 {captcha_id, image, slider_image, slider_y, slider_size}
// - 松手后调用父组件 onTry(x)（内部调 POST /auth/captcha/check 预校验，不消费验证码）：
//   passed → 显示「验证通过」并回调 onComplete(x)（父组件用 x 发起登录）
//   未对准 → 提示重试并复位滑块（背景不变，用户可重拖同一张图）
//   expired → 调 onRefresh 自动换图（同一图累计 5 次未对准会被后端作废）
// - 换图（image prop 变化）自动复位滑块位置与状态
// - Pointer Events 实现，同时支持鼠标与触摸屏拖动
import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronRight, CheckCircle2, RefreshCw, Loader2, AlertCircle } from 'lucide-react'

// 与后端 captcha.py 常量一致（固定尺寸渲染，坐标即背景图像素坐标，无需缩放换算）
const BG_WIDTH = 300
const BG_HEIGHT = 150

export default function SliderCaptcha({
  image, sliderImage, sliderY, sliderSize = 44,
  verified, onTry, onComplete, onRefresh, disabled = false,
}) {
  const [offset, setOffset] = useState(0) // 拼图块当前 x 偏移（0 ~ BG_WIDTH-sliderSize）
  const [dragging, setDragging] = useState(false)
  const [checking, setChecking] = useState(false) // 松手后预校验请求进行中
  const [tryError, setTryError] = useState('') // 预校验失败提示（未对准等）
  const trackRef = useRef(null)
  // 拖动状态走 ref：按下同一帧的 pointermove 不能等 React 重渲染，否则滑块会“划不动”
  const draggingRef = useRef(false)
  const offsetRef = useRef(0)
  const checkingRef = useRef(false)

  const applyOffset = useCallback((clientX) => {
    const rect = trackRef.current?.getBoundingClientRect()
    if (!rect) return 0
    const x = Math.max(0, Math.min(BG_WIDTH - sliderSize, clientX - rect.left - sliderSize / 2))
    offsetRef.current = x
    setOffset(x)
    return x
  }, [sliderSize])

  // 换图自动复位：image 变化时清空滑块位置、错误提示与通过态
  useEffect(() => {
    draggingRef.current = false
    offsetRef.current = 0
    checkingRef.current = false
    setOffset(0)
    setDragging(false)
    setChecking(false)
    setTryError('')
  }, [image])

  // 按下立刻挂 window 监听（不依赖 dragging state / useEffect），拼图区与滑轨共用
  const handlePointerDown = useCallback((e) => {
    if (verified || disabled || checkingRef.current) return
    if (e.button != null && e.button !== 0) return
    e.preventDefault()
    e.stopPropagation()
    draggingRef.current = true
    setDragging(true)
    setTryError('')
    applyOffset(e.clientX)

    const onMove = (ev) => {
      if (!draggingRef.current) return
      ev.preventDefault()
      applyOffset(ev.clientX)
    }
    const onUp = async () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      if (!draggingRef.current) return
      draggingRef.current = false
      setDragging(false)
      const x = Math.round(offsetRef.current)
      if (x < 2) {
        offsetRef.current = 0
        setOffset(0)
        return
      }
      if (verified || checkingRef.current) return
      checkingRef.current = true
      setChecking(true)
      try {
        const res = (await onTry?.(x)) || {}
        if (res.passed) {
          setTryError('')
          onComplete?.(x)
          return
        }
        offsetRef.current = 0
        setOffset(0)
        if (res.expired) {
          setTryError('验证图已失效，已为您更换，请重新拖动')
          onRefresh?.()
        } else {
          setTryError('未对准缺口，请重新拖动')
        }
      } catch {
        offsetRef.current = 0
        setOffset(0)
        setTryError('校验服务暂时不可用，请重试')
      } finally {
        checkingRef.current = false
        setChecking(false)
      }
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }, [verified, disabled, applyOffset, onTry, onComplete, onRefresh])

  return (
    <div className="select-none">
      {/* 拼图区：背景图（含缺口）+ 浮动拼图块 */}
      <div
        className="relative w-[300px] cursor-grab overflow-hidden rounded-lg border border-border bg-muted active:cursor-grabbing"
        style={{ height: BG_HEIGHT, touchAction: 'none' }}
        onPointerDown={handlePointerDown}
      >
        {image ? (
          <img src={image} alt="验证码背景" draggable={false}
            className="block h-full w-full" style={{ objectFit: 'fill' }} />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-muted-foreground">
            <RefreshCw className="h-4 w-4 animate-spin" />
          </div>
        )}
        {sliderImage && (
          <img src={sliderImage} alt="拼图块" draggable={false}
            className="pointer-events-none absolute drop-shadow-md"
            style={{ left: offset, top: sliderY, width: sliderSize, height: sliderSize }} />
        )}
        {/* 预校验进行中遮罩 */}
        {checking && !dragging && (
          <div className="absolute inset-0 flex items-center justify-center bg-background">
            <Loader2 className="h-5 w-5 animate-spin text-primary" />
          </div>
        )}
      </div>

      {/* 滑轨区 */}
      <div
        ref={trackRef}
        className={`relative mt-2 h-10 w-[300px] cursor-grab overflow-hidden rounded-lg border transition-colors active:cursor-grabbing ${
          verified ? 'border-emerald-500/50 bg-emerald-500/10'
            : tryError ? 'border-destructive/50 bg-destructive/5'
            : dragging ? 'border-primary/60 bg-primary/5' : 'border-border bg-muted'
        }`}
        style={{ touchAction: 'none' }}
        onPointerDown={handlePointerDown}
      >
        {/* 轨道提示文案 */}
        {!verified && !checking && (
          <span
            className="pointer-events-none absolute inset-0 flex items-center justify-center gap-1 text-xs text-muted-foreground transition-opacity"
            style={{ opacity: dragging || offset > 0 ? 0 : 1 }}
          >
            <ChevronRight className="h-3.5 w-3.5" />
            按住滑块拖动，对准缺口
          </span>
        )}
        {/* 校验中提示 */}
        {checking && !verified && (
          <span className="pointer-events-none absolute inset-0 flex items-center justify-center gap-1 text-xs text-primary">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />正在校验...
          </span>
        )}
        {/* 已完成提示 */}
        {verified && (
          <span className="pointer-events-none absolute inset-0 flex items-center justify-center gap-1 text-xs font-medium text-emerald-500">
            <CheckCircle2 className="h-3.5 w-3.5" />验证通过
          </span>
        )}
        {/* 进度填充条 */}
        <div
          className={`pointer-events-none absolute inset-y-0 left-0 rounded-lg transition-[background] ${
            verified ? 'bg-emerald-500/15' : 'bg-primary/10'
          }`}
          style={{ width: offset + sliderSize }}
        />
        {/* 滑块按钮 */}
        <div
          className={`absolute top-0 flex h-10 cursor-grab items-center justify-center rounded-lg border shadow-sm transition-colors active:cursor-grabbing ${
            verified
              ? 'border-emerald-500 bg-emerald-500 text-white'
              : 'border-primary/50 bg-primary text-primary-foreground'
          } ${disabled || checking ? 'opacity-60' : ''}`}
          style={{ left: offset, width: sliderSize + 8, transform: 'translateX(-4px)' }}
        >
          {verified
            ? <CheckCircle2 className="h-4 w-4" />
            : checking
            ? <Loader2 className="h-4 w-4 animate-spin" />
            : <ChevronRight className={`h-4 w-4 ${dragging ? 'animate-pulse' : ''}`} />}
        </div>
      </div>

      {/* 预校验失败提示 */}
      {tryError && !verified && (
        <div className="mt-1.5 flex items-center gap-1 text-xs text-destructive">
          <AlertCircle className="h-3 w-3 shrink-0" />
          <span>{tryError}</span>
        </div>
      )}

      {/* 刷新按钮 */}
      <button
        type="button"
        onClick={onRefresh}
        disabled={disabled || checking}
        className="mt-1.5 flex items-center gap-1 text-xs text-muted-foreground transition hover:text-primary disabled:opacity-50"
      >
        <RefreshCw className="h-3 w-3" />
        <span>看不清？点击刷新验证码</span>
      </button>
    </div>
  )
}
