// 统一读取系统「减少动态效果」偏好，供脚本驱动的动画与定时演示降级使用。
export function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

export function easeOutCubic(progress: number): number {
  return 1 - Math.pow(1 - progress, 3)
}

export interface CountUpOptions {
  from: number[]
  to: number[]
  duration?: number
  ease?: (progress: number) => number
  onUpdate: (values: number[]) => void
  onComplete?: () => void
}

// 统一的数值递增/过渡工具：按帧插值，返回取消函数以便组件卸载时释放 rAF。
export function runCountUp(options: CountUpOptions): () => void {
  const {
    from,
    to,
    duration = 700,
    ease = easeOutCubic,
    onUpdate,
    onComplete,
  } = options
  const targets = to.map((value, index) =>
    Number.isFinite(value) ? value : (from[index] ?? 0),
  )
  const starts = targets.map((_, index) => from[index] ?? 0)

  if (
    typeof window === 'undefined' ||
    prefersReducedMotion() ||
    duration <= 0
  ) {
    onUpdate([...targets])
    onComplete?.()
    return () => {}
  }

  let frame: number | undefined
  let cancelled = false
  const startedAt = performance.now()

  onUpdate([...starts])

  const tick = (now: number): void => {
    if (cancelled) {
      return
    }
    const progress = Math.min(1, Math.max(0, (now - startedAt) / duration))
    const eased = ease(progress)
    onUpdate(
      targets.map((target, index) =>
        Math.round(starts[index] + (target - starts[index]) * eased),
      ),
    )
    if (progress < 1) {
      frame = window.requestAnimationFrame(tick)
    } else {
      frame = undefined
      onComplete?.()
    }
  }

  frame = window.requestAnimationFrame(tick)

  return () => {
    cancelled = true
    if (frame !== undefined) {
      window.cancelAnimationFrame(frame)
      frame = undefined
    }
  }
}
