import { onMounted, onUnmounted, watch } from 'vue'

const historyKey = 'shengyingNavigation'
const edgeWidth = 28
const swipeDistance = 64
const nativeControls = 'input, textarea, select, [contenteditable], video, audio, [role="slider"], .music-widget'

function sharedDepth(first, second) {
  let depth = 0
  while (depth < Math.min(first.length, second.length) &&
         JSON.stringify(first[depth]) === JSON.stringify(second[depth])) depth++
  return depth
}

export function useSiteBack(trail, restore, canGoBack) {
  let movingHistory = false
  let swipe = null

  function writeHistory(method, entries) {
    history[method]({ ...history.state, [historyKey]: entries }, '')
  }

  function syncHistory() {
    const next = trail.value
    if (movingHistory || !next.length) return
    const current = history.state?.[historyKey] ?? []
    let depth = sharedDepth(current, next)
    if (!depth) {
      writeHistory('replaceState', next.slice(0, 1))
      depth = 1
    } else if (depth < current.length) {
      movingHistory = true
      history.go(depth - current.length)
      return
    }
    for (let index = depth; index < next.length; index++) {
      writeHistory('pushState', next.slice(0, index + 1))
    }
  }

  function onPopState(event) {
    if (movingHistory) {
      movingHistory = false
      syncHistory()
      return
    }
    const target = event.state?.[historyKey] ?? []
    if (canGoBack() && sharedDepth(target, trail.value) > 0) restore(target)
    syncHistory()
  }

  function startSwipe(event) {
    clearSwipe()
    if (event.touches.length !== 1 || event.target.closest?.(nativeControls)) return
    const { identifier, clientX, clientY } = event.touches[0]
    const direction = clientX <= edgeWidth ? 1 : clientX >= window.innerWidth - edgeWidth ? -1 : 0
    if (!direction) return
    swipe = { identifier, x: clientX, y: clientY, direction }
    document.addEventListener('touchmove', moveSwipe, { passive: false })
  }

  function moveSwipe(event) {
    if (!swipe || event.touches.length !== 1) return clearSwipe()
    const { clientX, clientY } = event.touches[0]
    const inward = (clientX - swipe.x) * swipe.direction
    const vertical = Math.abs(clientY - swipe.y)
    if (vertical > 12 && vertical > Math.abs(inward)) return clearSwipe()
    if (event.cancelable && inward > 10 && inward > vertical * 1.5) event.preventDefault()
  }

  function endSwipe(event) {
    if (!swipe) return
    const gesture = swipe
    clearSwipe()
    const touch = Array.from(event.changedTouches).find(item => item.identifier === gesture.identifier)
    if (!touch) return
    const inward = (touch.clientX - gesture.x) * gesture.direction
    if (inward < swipeDistance || inward <= Math.abs(touch.clientY - gesture.y) * 1.5) return
    if (event.cancelable) event.preventDefault()
    if (canGoBack() && trail.value.length > 1) restore(trail.value.slice(0, -1))
  }

  function clearSwipe() {
    swipe = null
    document.removeEventListener('touchmove', moveSwipe)
  }

  watch(trail, syncHistory)
  onMounted(() => {
    syncHistory()
    window.addEventListener('popstate', onPopState)
    document.addEventListener('touchstart', startSwipe, { passive: true })
    document.addEventListener('touchend', endSwipe, { passive: false })
    document.addEventListener('touchcancel', clearSwipe)
  })
  onUnmounted(() => {
    clearSwipe()
    window.removeEventListener('popstate', onPopState)
    document.removeEventListener('touchstart', startSwipe)
    document.removeEventListener('touchend', endSwipe)
    document.removeEventListener('touchcancel', clearSwipe)
  })
}
