// 统一读取系统「减少动态效果」偏好，供脚本驱动的动画与定时演示降级使用。
export function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}
