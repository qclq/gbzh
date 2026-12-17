<script setup>
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({ items: Array, density: String, rows: Number })
const SPEED = 96
const LANE_DELAYS = [0, 250, 520, 140, 390]
const GAP_VARIATION = [0, 18, 6, 27, 11, 21]
const VERTICAL_OFFSETS = [0, 3, 1, 4, 2]
const stage = ref(null)
const active = ref([])
const nodes = new Map()
const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
let available = new Map(), queue = [], lanes = 0, sequence = 0, observer, stepTimer

function recycle(predicate) {
  active.value = active.value.filter(item => {
    if (!predicate(item)) return true
    const next = available.get(item.id)
    if (next) queue.push(next)
    return false
  })
}

function launch(entries) {
  if (!stage.value) return
  const { width } = stage.value.getBoundingClientRect()
  if (!width) {
    const flights = new Set(entries.map(entry => entry.flight))
    recycle(item => flights.has(item.flight))
    return
  }
  for (const entry of entries) {
    const node = nodes.get(entry.flight)
    if (!node) continue
    const itemWidth = node.getBoundingClientRect().width
    node.style.width = `${itemWidth}px`
    node.style.setProperty('--danmaku-start', `${width}px`)
    node.style.setProperty('--flight', `${(width + itemWidth) / SPEED}s`)
    node.classList.add('danmaku-playing')
  }
  fill()
}

function fill() {
  clearTimeout(stepTimer)
  const bounds = stage.value?.getBoundingClientRect()
  if (!bounds?.width || !queue.length || !lanes) return

  const minimumGap = (bounds.width < 540 ? 20 : 28) + (props.density === 'low' ? 48 : 0)
  const tails = new Map(active.value.map(item => [item.lane, item]))
  const entries = []
  let wait = Infinity
  for (let lane = 0; lane < lanes && queue.length; lane++) {
    const tail = tails.get(lane)
    if (tail) {
      const node = nodes.get(tail.flight)
      if (motion.matches || !node?.classList.contains('danmaku-playing')) continue
      const gap = minimumGap + GAP_VARIATION[(sequence + lane * 2) % GAP_VARIATION.length]
      const remaining = node.getBoundingClientRect().right - (bounds.right - gap)
      if (remaining > 0) {
        wait = Math.min(wait, remaining / SPEED * 1000)
        continue
      }
    }
    const offset = VERTICAL_OFFSETS[(sequence + lane) % VERTICAL_OFFSETS.length]
    entries.push({ ...queue.shift(), flight: sequence, lane, delay: tail ? 0 : LANE_DELAYS[lane], offset })
    sequence++
  }
  if (entries.length) {
    active.value.push(...entries)
    void nextTick(() => launch(entries))
  }
  if (queue.length && Number.isFinite(wait)) {
    stepTimer = setTimeout(fill, Math.max(24, Math.ceil(wait)))
  }
}

function finish(flight) {
  recycle(item => item.flight === flight)
  fill()
}

function resize() {
  if (!stage.value) return
  const { width, height } = stage.value.getBoundingClientRect()
  const row = parseFloat(getComputedStyle(stage.value).getPropertyValue('--danmaku-row'))
  const capacity = props.rows ?? Math.min(width < 540 ? 3 : 5, Math.floor(height / row))
  lanes = props.density === 'low' && capacity > 1 ? Math.min(2, capacity - 1) : capacity
  recycle(item => item.lane >= lanes)
  fill()
}

function motionChanged() {
  recycle(() => true)
  fill()
}

watch(() => props.items, items => {
  available = new Map(items.map(item => [item.id, item]))
  // A deleted item can finish its current flight, but must not enter or replay.
  active.value = active.value.filter(item => available.has(item.id) || nodes.get(item.flight)?.dataset.started === 'true')
    .map(item => available.has(item.id) ? { ...item, text: available.get(item.id).text } : item)
  queue = queue.map(item => available.get(item.id)).filter(Boolean)
  const scheduled = new Set([...active.value, ...queue].map(item => item.id))
  queue.unshift(...[...available.values()].reverse().filter(item => !scheduled.has(item.id)))
  fill()
}, { immediate: true })

watch(() => [props.density, props.rows], resize)
onMounted(() => {
  resize()
  motion.addEventListener('change', motionChanged)
  if (typeof ResizeObserver === 'function') {
    observer = new ResizeObserver(resize)
    observer.observe(stage.value)
  } else window.addEventListener('resize', resize)
})
onUnmounted(() => {
  clearTimeout(stepTimer)
  motion.removeEventListener('change', motionChanged)
  observer?.disconnect()
  window.removeEventListener('resize', resize)
})
</script>

<template>
  <div ref="stage" class="danmaku-layer" aria-hidden="true">
    <span v-for="item in active" :key="item.flight" class="danmaku-item"
      :ref="node => node ? nodes.set(item.flight, node) : nodes.delete(item.flight)"
      :style="{ '--lane': item.lane, '--danmaku-delay': `${item.delay}ms`, '--danmaku-offset': `${item.offset}px` }"
      @animationstart="$event.currentTarget.dataset.started = 'true'"
      @animationend="finish(item.flight)">{{ item.text }}</span>
  </div>
</template>
