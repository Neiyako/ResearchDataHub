import { onBeforeUnmount, ref, watch, type Ref } from 'vue'

export type WakeLockState =
  | 'unsupported'
  | 'idle'
  | 'requesting'
  | 'active'
  | 'released'
  | 'denied'

/**
 * 页面级屏幕唤醒锁（Screen Wake Lock API）。
 *
 * 后端会在下载期间阻止**系统**休眠；这里补上前端这一层：页面可见且下载进行中时，
 * 阻止浏览器因屏幕空闲而挂起页面/锁屏。切到后台时浏览器会自动释放，回到前台后
 * 自动重新申请。浏览器不支持或被拒绝时只降级提示，不影响下载本身。
 */
export function useWakeLock(active: Ref<boolean>) {
  const supported = typeof navigator !== 'undefined' && 'wakeLock' in navigator
  const state = ref<WakeLockState>(supported ? 'idle' : 'unsupported')
  let sentinel: WakeLockSentinel | null = null
  let disposed = false

  async function request() {
    if (!supported || !active.value || document.visibilityState !== 'visible') return
    if (sentinel !== null) return
    state.value = 'requesting'
    try {
      sentinel = await navigator.wakeLock.request('screen')
      sentinel.addEventListener('release', () => {
        sentinel = null
        // 浏览器因页面不可见主动释放时，回到前台由 sync() 重新申请。
        if (!disposed && active.value) state.value = 'released'
      })
      state.value = 'active'
    } catch {
      sentinel = null
      state.value = 'denied'
    }
  }

  async function release() {
    const current = sentinel
    sentinel = null
    if (current !== null) {
      try {
        await current.release()
      } catch {
        // 已释放或页面正在卸载；无需处理
      }
    }
    if (state.value === 'active' || state.value === 'requesting') state.value = 'idle'
  }

  function sync() {
    if (active.value) void request()
    else void release()
  }

  function onVisibilityChange() {
    if (document.visibilityState === 'visible') sync()
    else void release()
  }

  watch(active, sync, { immediate: true })
  document.addEventListener('visibilitychange', onVisibilityChange)

  onBeforeUnmount(() => {
    disposed = true
    document.removeEventListener('visibilitychange', onVisibilityChange)
    void release()
  })

  return { supported, state, request }
}
