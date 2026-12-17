import { computed, ref, watch } from 'vue'

const LATE_ARRIVAL_MS = 1000
const timeOf = item => item.playback_ms ?? 0

export function useDanmakuTimeline(getPlayer, getItems, { onDue, onReset }) {
  const playing = ref(false)
  const timeline = computed(() => [...getItems()].sort((a, b) => timeOf(a) - timeOf(b)
    || a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id)))
  const emitted = new Set()
  let start = 0, position = 0

  function reset(at) {
    start = position = at
    emitted.clear()
    onReset()
  }

  function advance() {
    const player = getPlayer()
    if (!playing.value || !player || player.seeking || !Number.isFinite(player.currentTime)) return
    const now = Math.floor(player.currentTime * 1000)
    if (now < position) reset(now)
    const earliest = Math.max(start, position - LATE_ARRIVAL_MS)
    const entries = timeline.value
    let low = 0, high = entries.length
    while (low < high) {
      const middle = (low + high) >>> 1
      if (timeOf(entries[middle]) < earliest) low = middle + 1
      else high = middle
    }
    const due = []
    for (let index = low; index < entries.length && timeOf(entries[index]) <= now; index++) {
      const item = entries[index]
      if (emitted.has(item.id)) continue
      emitted.add(item.id)
      due.push(item)
    }
    position = now
    if (due.length) onDue(due)
  }

  watch(getPlayer, (player, previous, onCleanup) => {
    playing.value = false
    if (!player) return
    const seekPosition = () => Math.floor((player.currentTime || 0) * 1000)
    const stop = () => { playing.value = false }
    const resume = () => {
      if (player.paused || player.seeking || player.ended || player.readyState < 3) return
      playing.value = true
      advance()
    }
    const seeking = () => { stop(); reset(seekPosition()) }
    const seeked = () => { reset(seekPosition()); resume() }
    const listeners = { playing: resume, timeupdate: advance, pause: stop, waiting: stop,
      ended: stop, seeking, seeked, emptied: () => { stop(); reset(0) } }
    for (const [event, handler] of Object.entries(listeners)) player.addEventListener(event, handler)
    onCleanup(() => {
      for (const [event, handler] of Object.entries(listeners)) player.removeEventListener(event, handler)
    })
    reset(seekPosition())
    resume()
  }, { immediate: true })
  watch(timeline, advance)
  return playing
}
