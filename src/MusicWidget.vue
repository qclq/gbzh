<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { VideoPause, VideoPlay } from '@element-plus/icons-vue'

defineProps({ playing: Boolean, muted: Boolean, status: String })
defineEmits(['toggle', 'mute'])

const widget = ref(null)
const position = ref(null)
const mobile = window.matchMedia('(max-width: 760px), (pointer: coarse)')
const viewport = window.visualViewport
const margin = 8
let gesture = null
let suppressClick = false
let observer

function startDrag(event) {
  if (!mobile.matches || !event.isPrimary || event.button !== 0) return
  const { left, top } = widget.value.getBoundingClientRect()
  gesture = { id: event.pointerId, x: event.clientX, y: event.clientY, left, top, moved: false }
  suppressClick = false
  const target = event.target.closest('button') || widget.value
  target.setPointerCapture(event.pointerId)
}

function placeWidget(left, top) {
  const { width, height } = widget.value.getBoundingClientRect()
  const x = viewport?.offsetLeft ?? 0
  const y = viewport?.offsetTop ?? 0
  const maxLeft = x + (viewport?.width ?? window.innerWidth) - width - margin
  const maxTop = y + (viewport?.height ?? window.innerHeight) - height - margin
  position.value = {
    left: Math.max(x + margin, Math.min(left, maxLeft)) + 'px',
    top: Math.max(y + margin, Math.min(top, maxTop)) + 'px',
    right: 'auto',
    bottom: 'auto',
  }
}

function moveWidget(event) {
  if (gesture?.id !== event.pointerId) return
  const dx = event.clientX - gesture.x
  const dy = event.clientY - gesture.y
  if (!gesture.moved && Math.hypot(dx, dy) < 6) return
  gesture.moved = true
  placeWidget(gesture.left + dx, gesture.top + dy)
}

function finishDrag(event) {
  if (gesture?.id !== event.pointerId) return
  const { moved } = gesture
  gesture = null
  // A browser can omit the click after a touch drag. Handle taps on release
  // and ignore any follow-up click generated for the same gesture.
  suppressClick = moved || event.pointerType === 'touch'
  if (!moved && event.pointerType === 'touch') event.target.closest('button')?.click()
}

function cancelDrag(event) {
  if (gesture?.id === event.pointerId) gesture = null
}

function guardClick(event) {
  if (suppressClick && event.detail) event.stopPropagation()
}

function fitWidget() {
  if (!mobile.matches) {
    gesture = null
    suppressClick = false
    position.value = null
  } else if (position.value) {
    const { left, top } = widget.value.getBoundingClientRect()
    placeWidget(left, top)
  }
}

onMounted(() => {
  observer = new ResizeObserver(fitWidget)
  observer.observe(widget.value)
  window.addEventListener('resize', fitWidget)
  viewport?.addEventListener('resize', fitWidget)
  viewport?.addEventListener('scroll', fitWidget)
})

onUnmounted(() => {
  observer.disconnect()
  window.removeEventListener('resize', fitWidget)
  viewport?.removeEventListener('resize', fitWidget)
  viewport?.removeEventListener('scroll', fitWidget)
})
</script>

<template>
  <div ref="widget" class="music-widget" :style="position"
    @pointerdown="startDrag" @pointermove="moveWidget" @pointerup="finishDrag"
    @lostpointercapture="cancelDrag" @click.capture="guardClick">
    <button type="button" class="music-disc" @click="$emit('toggle')" :aria-label="playing ? '暂停背景音乐' : '播放背景音乐'">
      <el-icon><component :is="playing ? VideoPause : VideoPlay" /></el-icon>
    </button>
    <div><strong>广播之花</strong><small aria-live="polite">{{ status }}</small></div>
    <button type="button" class="text-button" @click="$emit('mute')">{{ muted ? '取消静音' : '静音' }}</button>
  </div>
</template>

<style scoped>
@media (max-width: 760px), (pointer: coarse) {
  .music-widget {
    touch-action: none;
    user-select: none;
    -webkit-user-select: none;
    cursor: grab;
  }
  .music-widget:active {
    cursor: grabbing;
  }
}
</style>
