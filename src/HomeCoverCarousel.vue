<script setup>
import { computed, ref, watch } from 'vue'
import archiveCover from '../img/FM51.png'

const props = defineProps({ selection: { type: Object, required: true } })
const fallback = { url: archiveCover, title: '播音中心 FM51《广播之花》封面' }
const index = ref(0)
const paused = ref(window.matchMedia('(prefers-reduced-motion: reduce)').matches)
const hovering = ref(false)
const focused = ref(false)
const slides = computed(() => props.selection.covers.length ? props.selection.covers : [fallback])
const slide = computed(() => slides.value[index.value] || slides.value[0])
const playing = computed(() => slides.value.length > 1 && !paused.value && !hovering.value && !focused.value)

function move(step) {
  index.value = (index.value + step + slides.value.length) % slides.value.length
}

function restoreImage(event) {
  if (event.target.getAttribute('src') !== archiveCover) {
    event.target.src = archiveCover
    event.target.alt = fallback.title
  }
}

watch(() => props.selection.version, () => { index.value = 0 })
watch([playing, () => props.selection.version], ([active], _, onCleanup) => {
  if (!active) return
  const timer = setInterval(() => move(1), 6000)
  onCleanup(() => clearInterval(timer))
}, { immediate: true })
</script>

<template>
  <section class="cover-carousel" aria-label="首页封面"
    @mouseenter="hovering = true" @mouseleave="hovering = false" @focusin="focused = true"
    @focusout="focused = $event.currentTarget.contains($event.relatedTarget)">
    <div class="cover-slide" :aria-live="playing ? 'off' : 'polite'">
      <img :key="slide.url" :src="slide.url" :alt="slide.title" @error="restoreImage">
    </div>
    <div v-if="slides.length > 1" class="cover-controls" @click.stop>
      <button type="button" aria-label="上一张封面" @click="move(-1)">‹</button>
      <span>{{ index + 1 }} / {{ slides.length }}</span>
      <button type="button" aria-label="下一张封面" @click="move(1)">›</button>
      <button type="button" @click="paused = !paused">{{ paused ? '播放' : '暂停' }}</button>
    </div>
  </section>
</template>

<style scoped>
.cover-carousel { position: absolute; inset: 0 0 0 auto; width: 50%; background: var(--bg-cover-stage); }
.cover-slide { width: 100%; height: 100%; }
.cover-slide img { display: block; width: 100%; height: 100%; object-fit: contain; }
.cover-controls { position: absolute; inset: auto 10px 10px; display: flex; justify-content: center; gap: 6px; align-items: center; cursor: default; }
.cover-controls button, .cover-controls span { border-radius: 20px; background: var(--bg-pill-dark); color: var(--ink-inverse); border: 1px solid rgba(201, 164, 92, 0.35); padding: 4px 10px; font-size: 12px; }
.cover-controls button { min-width: 28px; min-height: 28px; }
.cover-controls button:hover { background: var(--gold-primary); }
@media (max-width: 760px) {
  :global(.year-feature) { flex-direction: column; }
  .cover-carousel { position: relative; inset: auto; width: 100%; height: clamp(200px, 65vw, 320px); }
}
</style>
