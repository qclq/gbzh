<script setup>
import { computed, ref, useId, watch } from 'vue'
import { ElMessageBox } from 'element-plus'
import { api } from './api'
import DanmakuLayer from './DanmakuLayer.vue'
import { compareEntries, useCommunityFeed } from './useCommunityFeed'

const props = defineProps({ params: Object, update: Object, media: Boolean, admin: Boolean, mediaType: String, player: Object })
const timed = computed(() => props.mediaType === 'video' || props.mediaType === 'audio')
const settingsKey = 'shengying:media-danmaku'
const settingsId = useId()
const controls = [
  { key: 'area', label: '显示区域', min: 0, max: 100, step: 5, initial: 0 },
  { key: 'opacity', label: '不透明度', min: 15, max: 100, step: 5, initial: 100 },
  { key: 'fontSize', label: '字体大小', min: 75, max: 175, step: 5, initial: 100 },
  { key: 'speed', label: '移动速度', min: 50, max: 200, step: 5, initial: 100 },
]

function loadSettings() {
  let saved
  if (props.media) {
    try { saved = JSON.parse(localStorage.getItem(settingsKey)) } catch { /* Storage may be unavailable. */ }
  }
  return Object.fromEntries(controls.map(({ key, min, max, initial }) => {
    const value = saved?.[key]
    return [key, Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : initial]
  }))
}

const preferences = ref(loadSettings()), settingsOpen = ref(false)
if (props.media) {
  watch(preferences, value => {
    try { localStorage.setItem(settingsKey, JSON.stringify(value)) } catch { /* Keep the current settings in memory. */ }
  }, { deep: true })
}
const density = ref(window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'off' : 'normal')
const items = ref([])
const draft = ref(''), updating = ref(false), notice = ref(''), error = ref(''), loadError = ref('')
const managing = ref(false), managementItems = ref([]), managementError = ref('')
const managementPage = ref(0), hasMore = ref(false), loading = ref(false), deleting = ref('')

function apply(ids, result) {
  const updated = [...items.value.filter(item => !ids.includes(item.id)),
    ...result.entries.filter(item => item.kind === 'danmaku')]
  items.value = props.media ? updated : updated.sort(compareEntries).slice(0, 40)
  loadError.value = ''
}

async function refresh() {
  let result = await feed.read({ view: 'danmaku' })
  if (props.media) {
    const entries = new Map(result.entries.map(item => [item.id, item]))
    while (result.next_cursor && !feed.signal.aborted) {
      result = await feed.read({ view: 'danmaku', cursor: result.next_cursor })
      for (const item of result.entries) entries.set(item.id, item)
    }
    items.value = [...entries.values()]
  } else items.value = result.entries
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
    const body = { ...props.params, kind: 'danmaku', text }
    if (timed.value) body.playback_ms = Math.floor((props.player?.currentTime || 0) * 1000)
    const item = await api('/community', { method: 'POST', body })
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

async function loadManagement(page = 0) {
  if (loading.value) return
  loading.value = true
  managementError.value = ''
  const readPage = index => api(`/community/danmaku?${new URLSearchParams({ ...props.params, page: index })}`,
    { signal: feed.signal })
  try {
    let result = await readPage(page)
    if (!result.entries.length && page > 0) {
      page = 0
      result = await readPage(page)
    }
    managementItems.value = result.entries
    managementPage.value = page
    hasMore.value = result.has_more
  } catch (err) {
    if (!feed.signal.aborted) managementError.value = err.message
  } finally {
    loading.value = false
  }
}

function openManagement() {
  managing.value = true
  managementItems.value = []
  managementPage.value = 0
  hasMore.value = false
  void loadManagement()
}

async function deleteDanmaku(item) {
  if (deleting.value) return
  deleting.value = item.id
  managementError.value = ''
  try {
    try { await ElMessageBox.confirm('删除这条弹幕？', '删除弹幕', { type: 'warning' }) }
    catch { return }
    if (feed.signal.aborted) return
    try { await api(`/community/danmaku/${item.id}`, { method: 'DELETE', signal: feed.signal }) }
    catch (err) { if (err.status !== 404) throw err }
    managementItems.value = managementItems.value.filter(entry => entry.id !== item.id)
    await feed.run(() => apply([item.id], { entries: [] }))
    await loadManagement(managementPage.value)
  } catch (err) {
    if (!feed.signal.aborted) managementError.value = err.message
  } finally {
    deleting.value = ''
  }
}
</script>

<template>
  <div class="danmaku-channel" :class="{ 'danmaku-media': media, 'danmaku-home': params.zone === 'home' }">
    <div class="danmaku-stage" :class="{ 'preview-media': media }">
      <slot />
      <DanmakuLayer v-if="density !== 'off'" :items="items" :density="density"
        :rows="params.zone === 'home' ? 3 : params.zone === 'column' ? 2 : undefined"
        :settings="media ? preferences : undefined" :chronological="mediaType === 'image'" :timed="timed" :player="player" />
    </div>
    <form class="danmaku-compose" @submit.prevent="post">
      <el-input v-model="draft" aria-label="弹幕内容" :placeholder="timed ? '在当前播放位置发弹幕…' : '发一条弹幕…'" :maxlength="100" />
      <el-button type="primary" native-type="submit" :loading="updating" :disabled="!draft.trim()">发送弹幕</el-button>
      <select v-model="density" aria-label="弹幕显示密度">
        <option value="normal">弹幕开启</option>
        <option value="low">较少弹幕</option>
        <option value="off">关闭弹幕</option>
      </select>
      <el-button v-if="media" text native-type="button" :aria-controls="settingsId" :aria-expanded="settingsOpen"
        @click="settingsOpen = !settingsOpen">弹幕设置</el-button>
      <el-button text native-type="button" @click="openManagement">{{ admin ? '管理弹幕' : '我的弹幕' }}</el-button>
    </form>
    <div v-if="media" v-show="settingsOpen" :id="settingsId" class="danmaku-settings">
      <label v-for="control in controls" :key="control.key">
        <span>{{ control.label }}</span>
        <span class="setting-value">{{ control.key === 'area' && !preferences.area ? '顶部两行' : preferences[control.key] + '%' }}</span>
        <input v-model.number="preferences[control.key]" type="range" :aria-label="control.label"
          :min="control.min" :max="control.max" :step="control.step">
      </label>
    </div>
    <p v-if="error || loadError" class="community-feedback" role="alert">{{ error || loadError }}</p>
    <p v-else-if="notice" class="community-feedback" role="status">{{ notice }}</p>
  </div>
  <el-dialog v-model="managing" append-to-body :title="admin ? '管理弹幕' : '我的弹幕'" width="min(92vw, 520px)"
    :show-close="!deleting" :close-on-click-modal="!deleting" :close-on-press-escape="!deleting">
    <p v-if="managementError" class="community-feedback" role="alert">{{ managementError }}</p>
    <p v-if="loading" role="status">正在加载弹幕…</p>
    <p v-else-if="!managementItems.length && !managementError">当前页面暂无{{ admin ? '' : '你发送的' }}弹幕。</p>
    <ul v-if="managementItems.length" class="danmaku-management-list">
      <li v-for="item in managementItems" :key="item.id">
        <div><strong v-if="admin">{{ item.author }}</strong><p>{{ item.text }}</p></div>
        <el-button type="danger" text :loading="deleting === item.id" :disabled="loading || !!deleting"
          @click="deleteDanmaku(item)">删除</el-button>
      </li>
    </ul>
    <div v-if="managementPage || hasMore" class="danmaku-management-pages">
      <el-button text :disabled="loading || !!deleting || !managementPage" @click="loadManagement(managementPage - 1)">上一页</el-button>
      <el-button text :disabled="loading || !!deleting || !hasMore" @click="loadManagement(managementPage + 1)">下一页</el-button>
    </div>
  </el-dialog>
</template>

<style scoped>
.danmaku-settings { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 18px; margin: 0 12px 10px; padding: 12px; border: 1px solid var(--border-subtle); border-radius: 8px; background: var(--bg-panel); }
.danmaku-settings label { display: grid; grid-template-columns: 1fr auto; align-items: center; gap: 4px; font-size: 12px; color: var(--ink-secondary); }
.danmaku-settings input { grid-column: 1 / -1; width: 100%; margin: 0; accent-color: var(--el-color-primary); }
.setting-value { font-variant-numeric: tabular-nums; }
.danmaku-management-list { list-style: none; padding: 0; margin: 0; max-height: 52vh; overflow-y: auto; }
.danmaku-management-list li { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 10px 0; border-bottom: 1px solid var(--border-subtle); }
.danmaku-management-list strong { color: var(--gold-deep); font-size: 12px; }
.danmaku-management-list p { margin: 0; overflow-wrap: anywhere; }
.danmaku-management-pages { display: flex; justify-content: flex-end; gap: 8px; padding-top: 10px; }
</style>
