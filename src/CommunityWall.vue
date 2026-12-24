<script setup>
import { computed, onUnmounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from './api'
import { compareEntries, useCommunityFeed } from './useCommunityFeed'

const props = defineProps({ params: Object, update: Object, admin: Boolean, archiveYears: Array })
const mobile = window.matchMedia('(max-width: 980px)')
const opened = ref(!mobile.matches)
const onViewport = event => { opened.value = !event.matches }
mobile.addEventListener('change', onViewport)
onUnmounted(() => mobile.removeEventListener('change', onViewport))

const messages = ref([]), extras = ref([]), featured = ref([])
const nextCursor = ref(null), startCursor = ref(null)
const scroller = ref(null), visited = ref([]), pages = ref(0)
const pendingLatest = ref(false), ready = ref(false), loading = ref(false)
const error = ref(''), appendError = ref(''), postError = ref('')
const draft = ref({ message: '', farewell: '' }), posting = ref(null), deleting = ref(null)
const recommendations = position => extras.value.filter(item => item.kind === 'recommendation' && item.position === position)
const farewells = computed(() => extras.value.filter(item => item.kind === 'farewell'))
const visibleFeatured = computed(() => featured.value.filter(item =>
  item.year == null || props.archiveYears?.includes(item.year)))
const PAGE_WINDOW = 3

function merge(existing, ids, incoming) {
  return [...existing.filter(item => !ids.includes(item.id)), ...incoming].sort(compareEntries)
}

function apply(ids, result) {
  const current = new Set(messages.value.map(item => item.id))
  const updated = result.entries.filter(item => item.kind === 'message')
  const browsing = startCursor.value || scroller.value?.scrollTop > 8 || messages.value.length >= 120
  if (browsing && updated.some(item => !current.has(item.id))) pendingLatest.value = true
  messages.value = merge(messages.value, ids, browsing ? updated.filter(item => current.has(item.id)) : updated)
  extras.value = merge(extras.value, ids, result.entries.filter(item => ['recommendation', 'farewell'].includes(item.kind)))
  if (result.featured) featured.value = result.featured
}

async function reconcile() {
  if (!ready.value || (!startCursor.value && pages.value === 1 && (scroller.value?.scrollTop || 0) < 8)) {
    await snapshot(null)
    return
  }
  const head = await feed.read({ view: 'wall' })
  const ids = messages.value.map(item => item.id)
  const actual = []
  for (let offset = 0; offset < ids.length; offset += 32) {
    const result = await feed.getChanges(ids.slice(offset, offset + 32))
    actual.push(...result.entries)
  }
  if (head.entries.some(item => item.kind === 'message' && !ids.includes(item.id))) pendingLatest.value = true
  messages.value = actual.sort(compareEntries)
  extras.value = head.entries.filter(item => item.kind === 'recommendation' || item.kind === 'farewell')
  featured.value = head.featured
  error.value = ''
}

const feed = useCommunityFeed(props.params, () => props.update, {
  wantsKind: kind => kind !== 'danmaku',
  onChanges: apply,
  onResync: reconcile,
  onError: message => { error.value = message },
})

async function snapshot(cursor, fresh = false) {
  const result = await feed.read(cursor ? { cursor } : { fresh, view: 'wall' })
  messages.value = result.entries.filter(item => item.kind === 'message')
  if (!cursor) {
    extras.value = result.entries.filter(item => item.kind === 'recommendation' || item.kind === 'farewell')
    featured.value = result.featured
    pendingLatest.value = false
  }
  startCursor.value = cursor
  nextCursor.value = result.next_cursor
  pages.value = 1
  ready.value = true
  error.value = ''
}

function refresh(fresh = false) {
  if (loading.value) return
  loading.value = true
  appendError.value = ''
  return feed.run(async () => {
    await snapshot(null, fresh)
    visited.value = []
    if (scroller.value) scroller.value.scrollTop = 0
  }).finally(() => { loading.value = false })
}
void refresh()

function loadOlder(moveWindow = false) {
  if (loading.value || !nextCursor.value) return
  loading.value = true
  appendError.value = ''
  void feed.run(async () => {
    try {
      const cursor = nextCursor.value
      if (!cursor) return
      if (moveWindow) {
        const previous = startCursor.value
        await snapshot(cursor)
        visited.value.push(previous)
        if (scroller.value) scroller.value.scrollTop = 0
      } else {
        const result = await feed.read({ cursor })
        const ids = result.entries.map(item => item.id)
        messages.value = merge(messages.value, ids, result.entries)
        nextCursor.value = result.next_cursor
        pages.value++
      }
    } catch (err) {
      appendError.value = err.message
    }
  }).finally(() => { loading.value = false })
}

function previousWindow() {
  if (loading.value || !visited.value.length) return
  loading.value = true
  appendError.value = ''
  void feed.run(async () => {
    await snapshot(visited.value.at(-1))
    visited.value.pop()
    if (scroller.value) scroller.value.scrollTop = 0
  }).finally(() => { loading.value = false })
}

function onScroll(event) {
  const panel = event.currentTarget
  if (!appendError.value && pages.value < PAGE_WINDOW
      && panel.scrollHeight - panel.scrollTop - panel.clientHeight < 100) loadOlder()
}

async function post(kind) {
  const text = draft.value[kind]
  if (posting.value || !text.trim()) return
  posting.value = kind
  postError.value = ''
  try {
    const row = await api('/community', { method: 'POST', body: { ...props.params, kind, text } })
    if (feed.signal.aborted) return
    if (draft.value[kind] === text) draft.value[kind] = ''
    feed.showCreated(row)
  } catch (err) {
    postError.value = err.message
  } finally {
    posting.value = null
  }
}

async function removeMessage(item) {
  if (!props.admin || deleting.value) return
  deleting.value = item.id
  try {
    const confirmed = await ElMessageBox.confirm('确定删除这条留言？删除后无法恢复。', '删除留言',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }).then(() => true, () => false)
    if (!confirmed || feed.signal.aborted) return
    try {
      await api(`/admin/community/${item.id}`, { method: 'DELETE', signal: feed.signal })
    } catch (error) {
      if (error.status !== 404) throw error
    }
    await feed.run(() => {
      messages.value = messages.value.filter(row => row.id !== item.id)
      featured.value = featured.value.filter(row => row.id !== item.id)
    })
  } catch (error) {
    if (!feed.signal.aborted) ElMessage.error(error.message)
  } finally {
    deleting.value = null
  }
}

defineExpose({ refresh })
</script>

<template>
  <aside class="community" aria-label="留言与社区内容">
    <section v-for="position in ['top', 'bottom'].filter(value => recommendations(value).length)" :key="position"
      class="community-recommendations" :class="'recommendations-' + position">
      <h3>主页推荐</h3>
      <article v-for="item in recommendations(position)" :key="item.id">
        <img v-if="item.image_url" :src="item.image_url" alt="" loading="lazy" referrerpolicy="no-referrer">
        <div>
          <a v-if="item.link_url" :href="item.link_url" rel="noopener noreferrer">{{ item.title }}</a>
          <strong v-else>{{ item.title }}</strong>
          <p>{{ item.text }}</p>
        </div>
      </article>
    </section>
    <section class="community-section community-wall" aria-labelledby="wall-heading">
      <button class="wall-toggle" :aria-expanded="opened" aria-controls="wall-body" @click="opened = !opened">
        留言墙 <span aria-hidden="true">{{ opened ? '−' : '+' }}</span>
      </button>
      <h3 id="wall-heading">留言墙</h3>
      <div id="wall-body" v-show="opened">
        <button v-if="pendingLatest" class="text-button" :disabled="loading" @click="refresh()">查看最新留言 ↑</button>
        <button v-if="visited.length" class="text-button wall-previous" :disabled="loading" @click="previousWindow()">上一组留言 ↑</button>
        <div ref="scroller" class="community-entries wall-scroll" role="region" aria-label="留言列表"
          tabindex="0" @scroll.passive="onScroll">
          <article v-for="item in messages" :key="item.id" :class="{ 'community-bottom': item.position === 'bottom' }">
            <div class="message-header">
              <strong>{{ item.author }}</strong>
              <el-button v-if="admin" text type="danger" :loading="deleting === item.id"
                :disabled="deleting !== null" @click="removeMessage(item)">删除</el-button>
            </div>
            <p>{{ item.text }}</p>
          </article>
          <div class="wall-pagination">
            <p v-if="loading" class="muted" role="status">正在加载留言…</p>
            <template v-if="appendError || error">
              <p role="alert">{{ appendError || error }}</p>
              <button v-if="!ready" class="text-button" :disabled="loading" @click="refresh()">重试</button>
            </template>
            <button v-if="nextCursor" class="text-button" :disabled="loading" @click="loadOlder(pages >= PAGE_WINDOW)">
              {{ appendError ? '重试加载' : pages >= PAGE_WINDOW ? '下一组留言 ↓' : '加载更多留言 ↓' }}
            </button>
            <p v-else-if="ready && !loading" class="muted">{{ messages.length ? '已经到底了' : '还没有留言。' }}</p>
          </div>
        </div>
        <form class="community-compose" @submit.prevent="post('message')">
          <el-input v-model="draft.message" aria-label="留言" placeholder="写下你的留言…" :maxlength="800" type="textarea" />
          <el-button type="primary" native-type="submit" :loading="posting === 'message'"
            :disabled="!!posting || !draft.message.trim()">发布</el-button>
        </form>
        <p v-if="postError" class="community-feedback" role="alert">{{ postError }}</p>
      </div>
    </section>
    <section v-if="visibleFeatured.length" class="community-section featured-messages">
      <h3>精选留言</h3>
      <article v-for="item in visibleFeatured" :key="item.id" :class="{ 'community-bottom': item.position === 'bottom' }">
        <div class="message-header">
          <strong>{{ item.author }}</strong>
          <el-button v-if="admin" text type="danger" :loading="deleting === item.id"
            :disabled="deleting !== null" @click="removeMessage(item)">删除</el-button>
        </div>
        <p>{{ item.text }}</p>
      </article>
    </section>
    <section v-if="params.zone === 'column'" class="community-section">
      <h3>告别词</h3>
      <div class="community-entries farewell-entries">
        <article v-for="item in farewells" :key="item.id" :class="{ 'community-bottom': item.position === 'bottom' }">
          <strong>{{ item.author }}</strong><p>{{ item.text }}</p>
        </article>
      </div>
      <p v-if="!farewells.length" class="muted">还没有告别词。</p>
      <form class="community-compose" @submit.prevent="post('farewell')">
        <el-input v-model="draft.farewell" aria-label="告别词" type="textarea" :maxlength="800" />
        <el-button type="primary" native-type="submit" :loading="posting === 'farewell'"
          :disabled="!!posting || !draft.farewell.trim()">发布</el-button>
      </form>
    </section>
  </aside>
</template>

<style scoped>
.message-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.message-header strong {
  overflow-wrap: anywhere;
}
.message-header .el-button {
  margin: 0;
  padding-inline: 6px;
}
</style>
