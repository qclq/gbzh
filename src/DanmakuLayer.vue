<script setup>
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({ items: Array, density: String })
const stage = ref(null)
const active = ref([])
const seen = new Set()
let queue = [], lanes = 0, capacity = 0, width = 0, observer

function fill() {
  const taken = new Set(active.value.map(item => item.lane))
  const duration = Math.max(8, Math.min(14, (width + 240) / 85))
  for (let lane = 0; lane < lanes && queue.length; lane++) {
    if (!taken.has(lane)) active.value.push({ ...queue.shift(), lane, duration })
  }
}

function finish(id) {
  active.value = active.value.filter(item => item.id !== id)
  // Let Vue remove the old animation node before reusing the lane.
  void nextTick(fill)
}

function resize() {
  if (!stage.value) return
  const { width: nextWidth, height } = stage.value.getBoundingClientRect()
  const row = nextWidth < 540 ? 24 : 29
  width = nextWidth
  capacity = Math.min(nextWidth < 540 ? 3 : 5, Math.floor(height / row))
  lanes = props.density === 'low' ? Math.min(2, capacity) : capacity
  stage.value.style.setProperty('--danmaku-row', `${row}px`)
  stage.value.style.setProperty('--danmaku-width', `${width}px`)
  active.value = active.value.filter(item => item.lane < lanes)
  fill()
}

watch(() => props.items, items => {
  const visible = new Map(items.map(item => [item.id, item]))
  active.value = active.value.filter(item => visible.has(item.id))
    .map(item => ({ ...item, text: visible.get(item.id).text }))
  queue = queue.filter(item => visible.has(item.id)).map(item => visible.get(item.id))
  for (const item of [...items].reverse()) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    if (seen.size > 200) seen.delete(seen.values().next().value)
    queue.push(item)
  }
  queue = queue.slice(-24)
  fill()
}, { immediate: true })

watch(() => props.density, resize)
onMounted(() => {
  resize()
  if (typeof ResizeObserver === 'function') {
    observer = new ResizeObserver(resize)
    observer.observe(stage.value)
  } else window.addEventListener('resize', resize)
})
onUnmounted(() => {
  observer?.disconnect()
  window.removeEventListener('resize', resize)
})
</script>

<template>
  <div ref="stage" class="danmaku-layer" aria-hidden="true">
    <span v-for="item in active" :key="item.id" class="danmaku-item"
      :style="{ '--lane': item.lane, '--flight': item.duration + 's' }"
      @animationend="finish(item.id)">{{ item.text }}</span>
  </div>
</template>
