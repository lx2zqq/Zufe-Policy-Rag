import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import type { ComputedRef, CSSProperties, Ref, WatchSource } from 'vue'

import { prefersReducedMotion } from '@/utils/motion'

const DEFAULT_ACTIVE_SELECTOR = '.is-active, .active, [aria-selected="true"]'
const INDICATOR_SELECTOR = '.sliding-indicator, [data-sliding-indicator]'

export interface UseSlidingIndicatorOptions {
  activeSelector?: string
  // 容器横向溢出时，将激活项滚入视口。
  scrollIntoView?: boolean
}

export interface SlidingIndicatorStyle extends CSSProperties {
  transform: string
  width: string
  opacity: string
  transition: string
}

export interface UseSlidingIndicatorReturn {
  indicatorStyle: ComputedRef<SlidingIndicatorStyle>
  update: (instant?: boolean) => void
}

interface MeasureOptions {
  instant?: boolean
  scroll?: boolean
}

/**
 * 通用滑动胶囊定位器：
 * 读取容器内激活项的 offsetLeft/offsetWidth，复用 --surface 材质令牌渲染底层滑块。
 * 兼容不等宽、数字角标、异步分类与横向滚动容器，支持 KeepAlive 激活重测。
 */
export function useSlidingIndicator(
  containerRef: Ref<HTMLElement | null>,
  activeSource: WatchSource<unknown>,
  options: UseSlidingIndicatorOptions = {},
): UseSlidingIndicatorReturn {
  const activeSelector = options.activeSelector ?? DEFAULT_ACTIVE_SELECTOR
  const scrollEnabled = options.scrollIntoView ?? true

  const offset = ref(0)
  const width = ref(0)
  const ready = ref(false)
  const animated = ref(false)
  const reducedMotion = ref(prefersReducedMotion())

  let boundContainer: HTMLElement | null = null
  let resizeObserver: ResizeObserver | undefined
  let mutationObserver: MutationObserver | undefined
  let motionQuery: MediaQueryList | undefined
  let measureFrame: number | undefined
  let transitionFrame: number | undefined
  let transitionFrameNext: number | undefined
  let hasPositioned = false
  let disposed = false
  let pendingInstant = false
  let pendingScroll = false
  const observedChildren = new Set<Element>()

  const indicatorStyle = computed<SlidingIndicatorStyle>(() => ({
    transform: `translate3d(${offset.value}px, 0, 0)`,
    width: `${width.value}px`,
    opacity: ready.value ? '1' : '0',
    transition:
      animated.value && !reducedMotion.value
        ? 'transform var(--dur-slow) var(--ease), width var(--dur-slow) var(--ease), opacity var(--dur-fast) var(--ease)'
        : 'none',
  }))

  function cancelMeasureFrame(): void {
    if (measureFrame !== undefined) {
      window.cancelAnimationFrame(measureFrame)
      measureFrame = undefined
    }
  }

  function cancelTransitionFrames(): void {
    if (transitionFrame !== undefined) {
      window.cancelAnimationFrame(transitionFrame)
      transitionFrame = undefined
    }
    if (transitionFrameNext !== undefined) {
      window.cancelAnimationFrame(transitionFrameNext)
      transitionFrameNext = undefined
    }
  }

  // 首帧先关闭过渡让滑块落在目标位置，等布局提交后再开启过渡，避免白块从最左侧飞入。
  function enableTransitionAfterPaint(): void {
    cancelTransitionFrames()
    transitionFrame = window.requestAnimationFrame(() => {
      transitionFrame = undefined
      transitionFrameNext = window.requestAnimationFrame(() => {
        transitionFrameNext = undefined
        if (!disposed) {
          animated.value = true
        }
      })
    })
  }

  function observeChildren(container: HTMLElement): void {
    if (!resizeObserver) {
      return
    }
    const children = Array.from(container.children).filter(
      (child): child is HTMLElement =>
        child instanceof HTMLElement && !child.matches(INDICATOR_SELECTOR),
    )
    for (const existing of Array.from(observedChildren)) {
      if (!children.includes(existing as HTMLElement)) {
        resizeObserver.unobserve(existing)
        observedChildren.delete(existing)
      }
    }
    for (const child of children) {
      if (!observedChildren.has(child)) {
        resizeObserver.observe(child)
        observedChildren.add(child)
      }
    }
  }

  function scrollActiveIntoView(
    container: HTMLElement,
    active: HTMLElement,
  ): void {
    if (!scrollEnabled || container.scrollWidth <= container.clientWidth + 1) {
      return
    }
    active.scrollIntoView({
      inline: 'nearest',
      block: 'nearest',
      behavior: prefersReducedMotion() ? 'auto' : 'smooth',
    })
  }

  function measure(instantRequested: boolean, shouldScroll: boolean): void {
    if (disposed) {
      return
    }
    const container = containerRef.value
    if (!container) {
      return
    }
    const active = container.querySelector<HTMLElement>(activeSelector)
    if (!active) {
      ready.value = false
      return
    }
    // 隐藏状态（KeepAlive 失活、v-if 隐藏）下尺寸为 0，保留上次坐标，激活后重测。
    if (container.clientWidth === 0 || active.offsetWidth === 0) {
      return
    }

    observeChildren(container)

    // 容器设 position: relative 时 offsetLeft 直接等于内部坐标（含滚动偏移）；
    // 漏设时才回退到边界矩形差值，避免滑块错位。
    const nextOffset =
      active.offsetParent === container
        ? active.offsetLeft
        : active.getBoundingClientRect().left -
          container.getBoundingClientRect().left +
          container.scrollLeft
    const firstPosition = !hasPositioned
    const instant = instantRequested || firstPosition

    if (instant) {
      animated.value = false
      cancelTransitionFrames()
    }

    offset.value = nextOffset
    width.value = active.offsetWidth
    ready.value = true
    hasPositioned = true

    if (instant) {
      enableTransitionAfterPaint()
    }
    if (shouldScroll) {
      scrollActiveIntoView(container, active)
    }
  }

  function scheduleMeasure(measureOptions: MeasureOptions = {}): void {
    if (disposed) {
      return
    }
    pendingInstant = pendingInstant || Boolean(measureOptions.instant)
    pendingScroll = pendingScroll || Boolean(measureOptions.scroll)
    if (measureFrame !== undefined) {
      return
    }
    measureFrame = window.requestAnimationFrame(() => {
      measureFrame = undefined
      const instant = pendingInstant
      const shouldScroll = pendingScroll
      pendingInstant = false
      pendingScroll = false
      measure(instant, shouldScroll)
    })
  }

  function disconnectObservers(): void {
    resizeObserver?.disconnect()
    resizeObserver = undefined
    mutationObserver?.disconnect()
    mutationObserver = undefined
    observedChildren.clear()
  }

  function bindContainer(element: HTMLElement | null): void {
    if (disposed || element === boundContainer) {
      return
    }
    // 容器被 v-if 移除或替换后，隐藏旧滑块并复位首帧标记，重新出现时不从旧坐标飞入。
    if (boundContainer !== null) {
      ready.value = false
      hasPositioned = false
    }
    disconnectObservers()
    boundContainer = element
    if (!element) {
      return
    }

    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        scheduleMeasure()
      })
      resizeObserver.observe(element)
      observeChildren(element)
    }
    if (typeof MutationObserver !== 'undefined') {
      // 分类异步加载、角标数字变化或项增删时，容器自身尺寸未必变化，额外监听 DOM 变更。
      mutationObserver = new MutationObserver(() => {
        if (!boundContainer) {
          return
        }
        observeChildren(boundContainer)
        scheduleMeasure()
      })
      mutationObserver.observe(element, {
        childList: true,
        subtree: true,
        characterData: true,
      })
    }
    scheduleMeasure()
  }

  function handleMotionChange(event: MediaQueryListEvent): void {
    reducedMotion.value = event.matches
  }

  watch(
    containerRef,
    (element) => {
      bindContainer(element)
    },
    { flush: 'post' },
  )

  watch(
    activeSource,
    () => {
      void nextTick(() => {
        scheduleMeasure({ scroll: true })
      })
    },
    { flush: 'post' },
  )

  onMounted(() => {
    if (typeof window.matchMedia === 'function') {
      motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
      reducedMotion.value = motionQuery.matches
      motionQuery.addEventListener?.('change', handleMotionChange)
    }
    bindContainer(containerRef.value)
    void nextTick(() => {
      scheduleMeasure({ instant: true })
    })
    void document.fonts?.ready?.then(() => {
      if (!disposed) {
        scheduleMeasure()
      }
    })
  })

  onActivated(() => {
    // 缓存页切回时布局可能已随窗口缩放变化，立即无过渡重测并滚入激活项。
    void nextTick(() => {
      bindContainer(containerRef.value)
      scheduleMeasure({ instant: true, scroll: true })
    })
  })

  onBeforeUnmount(() => {
    disposed = true
    cancelMeasureFrame()
    cancelTransitionFrames()
    disconnectObservers()
    motionQuery?.removeEventListener?.('change', handleMotionChange)
    motionQuery = undefined
  })

  function update(instant = false): void {
    scheduleMeasure({ instant })
  }

  return { indicatorStyle, update }
}
