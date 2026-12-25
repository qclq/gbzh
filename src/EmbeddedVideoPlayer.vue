<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import hlsWorkerUrl from 'hls.js/dist/hls.worker.js?url'
import { signedFragmentLoader } from './hlsSignedFragments.js'

const props = defineProps({ src: String, mime: String, poster: String, title: String, playback: Object, hlsUrl: String })
const emit = defineEmits(['player'])

const video = ref(null)
const mobilePlayback = matchMedia('(pointer: coarse)').matches || navigator.connection?.saveData
const firstQuality = mobilePlayback ? '360p' : '720p'
const quality = ref(firstQuality)
const adaptive = ref(props.hlsUrl ? 'loading' : '')
const needsConversion = computed(() => !props.playback && props.mime && video.value && !video.value.canPlayType(props.mime))
const source = computed(() => {
  if (needsConversion.value || adaptive.value === 'loading' || adaptive.value === 'mse') return undefined
  if (adaptive.value === 'native' && quality.value === 'auto') {
    const url = new URL(props.hlsUrl, location.href)
    if (mobilePlayback) url.searchParams.set('start', firstQuality)
    return url.href
  }
  return props.playback?.[quality.value] ?? props.src
})
const state = ref('')

let hls, noticeTimer, resumeAt = null, retryId = 0, mounted = false, nativeRetried = false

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
  if (adaptive.value === 'native' && quality.value === 'auto' && !nativeRetried) {
    nativeRetried = true
    restart(undefined, !video.value.paused || video.value.currentTime > 0)
    return
  }
  if (adaptive.value && (hls || quality.value === 'auto')) {
    useMp4()
    return
  }
  clearNotice()
  state.value = 'error'
}

function restorePosition() {
  if (resumeAt === null) return
  video.value.currentTime = resumeAt
  resumeAt = null
}

async function useMp4() {
  const fallback = quality.value === 'auto' ? '360p' : quality.value
  const player = video.value
  const shouldPlay = !player.paused && !player.ended
  resumeAt ??= player.currentTime
  adaptive.value = ''
  hls?.destroy()
  hls = undefined
  await restart(fallback, shouldPlay)
}

function levelFor(quality) {
  if (quality === 'auto') return -1
  return hls.levels.findIndex(level => new URL(level.uri, location.href).pathname.endsWith(`/${quality}.m3u8`))
}

async function restart(nextQuality, playAfterChange) {
  const player = video.value
  if (nextQuality && hls) {
    quality.value = nextQuality
    if (hls.levels.length) {
      const level = levelFor(nextQuality)
      if (nextQuality !== 'auto' && level === -1) return useMp4()
      hls.currentLevel = level
    }
    clearNotice()
    return
  }
  if (!nextQuality && hls) {
    await useMp4()
    await restart()
    return
  }
  const id = ++retryId
  const shouldPlay = playAfterChange ?? (!nextQuality || (!player.paused && !player.ended))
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
    if (!shouldPlay) return
  }
  try {
    await player.play()
  } catch {
    if (id !== retryId) return
    if (player.error) playbackError()
    else clearNotice()
  }
}

onMounted(async () => {
  mounted = true
  const player = video.value
  emit('player', player)
  if (!props.hlsUrl) return
  const Hls = await import('hls.js/light').then(module => module.default, () => null)
  if (!mounted) return
  if (Hls?.isSupported()) {
    adaptive.value = 'mse'
    quality.value = 'auto'
    await nextTick()
    if (!mounted) return
    const buffer = mobilePlayback
      ? { maxBufferLength: 20, maxMaxBufferLength: 30, backBufferLength: 20 }
      : { maxBufferLength: 12, maxMaxBufferLength: 24 }
    const abr = mobilePlayback
      ? { abrEwmaSlowVoD: 15, abrBandWidthFactor: 0.85, abrBandWidthUpFactor: 0.6 }
      : {}
    hls = new Hls({ ...buffer, ...abr, autoStartLoad: false, workerPath: hlsWorkerUrl,
      fLoader: signedFragmentLoader(Hls.DefaultConfig.loader) })
    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      const start = levelFor(quality.value === 'auto' ? firstQuality : quality.value)
      if (quality.value !== 'auto' && start === -1) return useMp4()
      hls.startLevel = start
      if (quality.value !== 'auto') hls.loadLevel = start
      hls.startLoad()
    })
    hls.on(Hls.Events.ERROR, (_, event) => {
      if (event.fatal) useMp4()
    })
    hls.loadSource(props.hlsUrl)
    hls.attachMedia(player)
  } else if (player.canPlayType('application/vnd.apple.mpegurl')) {
    adaptive.value = 'native'
    quality.value = 'auto'
  } else {
    adaptive.value = ''
  }
})
onBeforeUnmount(() => {
  mounted = false
  retryId++
  hls?.destroy()
  clearTimeout(noticeTimer)
  emit('player', null)
})
</script>

<template>
  <div class="video-player">
    <video ref="video" :src="source" :poster="poster" :aria-label="title" preload="metadata" playsinline :controls="!needsConversion"
      @waiting="showBuffering" @playing="clearNotice" @pause="playbackPaused" @ended="clearNotice"
      @error="playbackError" @loadedmetadata="restorePosition" />
    <p v-if="needsConversion" role="status">此格式需要转码后播放，播放版就绪后会自动加载。</p>
    <div v-else-if="playback || state" class="video-actions">
      <select v-if="playback && adaptive !== 'loading'" aria-label="播放清晰度" :value="quality" @change="restart($event.target.value)">
        <option v-if="adaptive" value="auto">自动</option>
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
