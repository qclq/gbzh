<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

defineProps({ src: String, poster: String, title: String })
const emit = defineEmits(['player'])

const video = ref(null)
const state = ref('')
const errorCode = ref(0)
const message = computed(() => {
  if (state.value === 'buffering') return '视频正在缓冲'
  if (state.value === 'retrying') return '正在重新连接视频'
  if (state.value !== 'error') return ''
  if (errorCode.value === 2) return '视频连接中断'
  if (errorCode.value === 3) return '浏览器无法解码这段视频'
  return '视频暂时无法播放'
})

let noticeTimer, resumeAt = null, retryId = 0

function clearNotice() {
  clearTimeout(noticeTimer)
  noticeTimer = undefined
  state.value = ''
}

function showBuffering() {
  if (video.value.paused || video.value.ended || state.value || noticeTimer) return
  noticeTimer = setTimeout(() => {
    noticeTimer = undefined
    state.value = 'buffering'
  }, 1200)
}

function playbackPaused() {
  if (state.value !== 'retrying' && state.value !== 'error') clearNotice()
}

function playbackError() {
  clearNotice()
  errorCode.value = video.value.error?.code ?? 0
  state.value = 'error'
}

function restorePosition() {
  if (resumeAt === null) return
  video.value.currentTime = resumeAt
  resumeAt = null
}

async function retry() {
  const player = video.value
  const id = ++retryId
  resumeAt ??= player.currentTime
  clearNotice()
  state.value = 'retrying'
  noticeTimer = setTimeout(() => {
    noticeTimer = undefined
    state.value = 'buffering'
  }, 8000)
  player.load()
  try {
    await player.play()
  } catch {
    if (id !== retryId) return
    if (player.error) playbackError()
    else clearNotice()
  }
}

onMounted(() => emit('player', video.value))
onBeforeUnmount(() => {
  retryId++
  clearTimeout(noticeTimer)
  emit('player', null)
})
</script>

<template>
  <video ref="video" :src="src" :poster="poster" :aria-label="title" preload="metadata" playsinline controls
    @waiting="showBuffering" @playing="clearNotice" @pause="playbackPaused" @ended="clearNotice"
    @error="playbackError" @loadedmetadata="restorePosition" />
  <div v-if="message" class="video-notice">
    <span role="status">{{ message }}</span>
    <button type="button" :disabled="state === 'retrying'" @click="retry">重试播放</button>
  </div>
</template>

<style scoped>
.video-notice {
  position: absolute;
  inset: 50% auto auto 50%;
  z-index: 3;
  display: grid;
  justify-items: center;
  gap: 8px;
  width: max-content;
  max-width: calc(100% - 32px);
  padding: 12px 16px;
  transform: translate(-50%, -50%);
  border: 1px solid rgb(255 255 255 / 25%);
  border-radius: 8px;
  background: rgb(31 25 19 / 94%);
  color: #fffaf0;
  font-size: 14px;
  text-align: center;
}

.video-notice button {
  min-height: 44px;
  padding: 0 12px;
  border-radius: 5px;
  background: #fff6e6;
  color: #35281b;
  font: inherit;
}

.video-notice button:disabled {
  opacity: 0.55;
  cursor: wait;
}
</style>
