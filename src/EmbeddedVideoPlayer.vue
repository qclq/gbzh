<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({ src: String, poster: String, title: String, playback: Object })
const emit = defineEmits(['player'])

const video = ref(null)
const quality = ref('720p')
const source = computed(() => props.playback?.[quality.value] ?? props.src)
const state = ref('')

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
  state.value = 'error'
}

function restorePosition() {
  if (resumeAt === null) return
  video.value.currentTime = resumeAt
  resumeAt = null
}

async function restart(nextQuality) {
  const player = video.value
  const id = ++retryId
  const shouldPlay = !nextQuality || (!player.paused && !player.ended)
  resumeAt ??= player.currentTime
  clearNotice()
  if (nextQuality) {
    quality.value = nextQuality
    await nextTick()
    if (id !== retryId || !shouldPlay) return
  } else {
    state.value = 'retrying'
    noticeTimer = setTimeout(() => {
      noticeTimer = undefined
      state.value = 'buffering'
    }, 8000)
    player.load()
  }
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
  <div class="video-player">
    <video ref="video" :src="source" :poster="poster" :aria-label="title" preload="metadata" playsinline controls
      @waiting="showBuffering" @playing="clearNotice" @pause="playbackPaused" @ended="clearNotice"
      @error="playbackError" @loadedmetadata="restorePosition" />
    <div v-if="playback || state" class="video-actions">
      <select v-if="playback" aria-label="播放清晰度" :value="quality" @change="restart($event.target.value)">
        <option value="720p">720p 高清</option>
        <option value="360p">360p 流畅</option>
      </select>
      <button v-if="state" type="button" :disabled="state === 'retrying'" @click="restart()">重试播放</button>
    </div>
  </div>
</template>

<style scoped>
.video-player {
  display: grid;
  justify-items: center;
  width: 100%;
  min-width: 0;
}

.video-actions {
  position: relative;
  z-index: 3;
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  width: 100%;
  padding: 8px 12px;
}

.video-actions :is(select, button) {
  min-height: 40px;
  padding: 0 10px;
  border: 1px solid rgb(255 255 255 / 35%);
  border-radius: 6px;
  background: #31271d;
  color: #fffaf0;
  font: inherit;
  font-size: 13px;
}

.video-actions button:disabled {
  opacity: 0.55;
  cursor: wait;
}
</style>
