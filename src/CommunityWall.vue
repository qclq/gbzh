<script setup>
import { computed, ref, watch } from 'vue'
import { api } from './api'

const props = defineProps({ zone: String, year: Number, column: String, update: Object })
const page = ref({ entries: [], featured: [] })
const draft = ref({ message: '', danmaku: '', farewell: '' })
const posting = ref(false), error = ref('')
const params = computed(() => ({
  zone: props.zone,
  ...(props.zone !== 'home' && { year: props.year }),
  ...(props.zone === 'column' && { column: props.column }),
}))
const scope = computed(() => Object.values(params.value).join(':'))
const streams = computed(() => [
  { kind: 'message', title: '留言墙' },
  ...(props.zone === 'home' ? [{ kind: 'danmaku', title: '主页弹幕' }]
    : props.zone === 'column' ? [{ kind: 'farewell', title: '告别词' }] : []),
])
const entriesOf = kind => page.value.entries.filter(item => item.kind === kind)
const recommendations = position => entriesOf('recommendation').filter(item => item.position === position)
let request = 0

async function refresh(fresh = false) {
  const id = ++request
  try {
    const query = new URLSearchParams({ ...params.value, fresh })
    const result = await api(`/community?${query}`)
    if (id === request) { page.value = result; error.value = '' }
  } catch (err) {
    if (id === request) error.value = err.message
  }
}

watch(scope, () => {
  draft.value = { message: '', danmaku: '', farewell: '' }
  page.value = { entries: [], featured: [] }
  void refresh()
}, { immediate: true })
watch(() => props.update, event => {
  if (event?.type === 'resync' || event?.type === 'community' && event.scope === scope.value) void refresh()
})

async function post(kind) {
  if (posting.value || !draft.value[kind].trim()) return
  const submittedScope = scope.value
  posting.value = true
  try {
    await api('/community', { method: 'POST', body: { ...params.value, kind, text: draft.value[kind] } })
    if (submittedScope === scope.value) {
      draft.value[kind] = ''
      await refresh(true)
    }
  } catch (err) {
    if (submittedScope === scope.value) error.value = err.message
  } finally {
    posting.value = false
  }
}
defineExpose({ refresh })
</script>

<template>
  <div class="community">
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-for="position in ['top', 'bottom']" :key="position">
      <section v-if="recommendations(position).length" class="community-recommendations" :class="'recommendations-' + position">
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
    </template>
    <section v-for="{ kind, title } in streams" :key="kind" class="community-section">
      <h3>{{ title }}</h3>
      <ul v-if="kind === 'danmaku'" class="danmaku" aria-label="最新弹幕">
        <li v-for="item in entriesOf(kind).slice(0, 7)" :key="item.id">{{ item.text }}</li>
      </ul>
      <div v-else class="community-entries">
        <article v-for="item in entriesOf(kind)" :key="item.id" :class="{ 'community-bottom': item.position === 'bottom' }">
          <strong>{{ item.author }}</strong><p>{{ item.text }}</p>
        </article>
      </div>
      <p v-if="!entriesOf(kind).length" class="muted">还没有{{ title === '留言墙' ? '留言' : title }}。</p>
      <form class="community-compose" @submit.prevent="post(kind)">
        <el-input v-model="draft[kind]" :aria-label="title" :maxlength="kind === 'danmaku' ? 100 : 800"
          :type="kind === 'danmaku' ? 'text' : 'textarea'" />
        <el-button type="primary" native-type="submit" :loading="posting" :disabled="!draft[kind].trim()">发布</el-button>
      </form>
    </section>
    <section v-if="page.featured.length" class="community-section featured-messages">
      <h3>精选留言</h3>
      <article v-for="item in page.featured" :key="item.id" :class="{ 'community-bottom': item.position === 'bottom' }">
        <strong>{{ item.author }}</strong><p>{{ item.text }}</p>
      </article>
    </section>
  </div>
</template>
