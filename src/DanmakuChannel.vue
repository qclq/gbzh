<script setup>
import { ref } from 'vue'
import { api } from './api'
import DanmakuLayer from './DanmakuLayer.vue'
import { compareEntries, useCommunityFeed } from './useCommunityFeed'

const props = defineProps({ params: Object, update: Object, media: Boolean })
const density = ref(window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'off' : 'normal')
const items = ref([])
const draft = ref(''), updating = ref(false), notice = ref(''), error = ref(''), loadError = ref('')

function apply(ids, result) {
  items.value = [...items.value.filter(item => !ids.includes(item.id)),
    ...result.entries.filter(item => item.kind === 'danmaku')].sort(compareEntries).slice(0, 40)
  loadError.value = ''
}

async function refresh() {
  const result = await feed.read({ view: 'danmaku' })
  items.value = result.entries
  loadError.value = ''
}

const feed = useCommunityFeed(props.params, () => props.update, {
  wantsKind: kind => kind === 'danmaku',
  onChanges: apply,
  onResync: refresh,
  onError: message => { loadError.value = message },
})
void feed.run(refresh)

async function post() {
  if (updating.value || !draft.value.trim()) return
  updating.value = true
  error.value = notice.value = ''
  const text = draft.value
  try {
    const item = await api('/community', { method: 'POST', body: { ...props.params, kind: 'danmaku', text } })
    if (feed.signal.aborted) return
    if (draft.value === text) draft.value = ''
    notice.value = '弹幕已发送'
    feed.showCreated(item)
  } catch (err) {
    error.value = err.message
  } finally {
    updating.value = false
  }
}
</script>

<template>
  <div class="danmaku-channel" :class="{ 'danmaku-media': media }">
    <div class="danmaku-stage" :class="{ 'preview-media': media }">
      <slot />
      <DanmakuLayer v-if="density !== 'off'" :items="items" :density="density" />
    </div>
    <form class="danmaku-compose" @submit.prevent="post">
      <el-input v-model="draft" aria-label="弹幕内容" placeholder="发一条弹幕…" :maxlength="100" />
      <el-button type="primary" native-type="submit" :loading="updating" :disabled="!draft.trim()">发送弹幕</el-button>
      <select v-model="density" aria-label="弹幕显示密度">
        <option value="normal">弹幕开启</option>
        <option value="low">较少弹幕</option>
        <option value="off">关闭弹幕</option>
      </select>
    </form>
    <p v-if="error || loadError" class="community-feedback" role="alert">{{ error || loadError }}</p>
    <p v-else-if="notice" class="community-feedback" role="status">{{ notice }}</p>
  </div>
</template>
