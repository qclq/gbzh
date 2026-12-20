<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from './api'

const maxCovers = 8
const maxPhotoBytes = 8 * 1024 ** 2
const photoPageSize = 24
const selection = ref([])
const published = ref(null)
const fileInput = ref(null)
const loading = ref(false), saving = ref(false), error = ref('')
const pickerOpen = ref(false), photos = ref([]), photoSearch = ref(''), photoError = ref('')
const searchTerm = ref(''), hasMore = ref(false), loadingPhotos = ref(false)
let photoRequest = 0, nextFileId = 0

const full = computed(() => selection.value.length >= maxCovers)
const dirty = computed(() => published.value && (selection.value.length !== published.value.covers.length ||
  selection.value.some((item, index) => item.key !== published.value.covers[index]?.id)))

function releasePreviews() {
  for (const cover of selection.value) if (cover.file) URL.revokeObjectURL(cover.url)
}

function apply(result) {
  releasePreviews()
  published.value = result
  selection.value = result.covers.map(cover => ({ ...cover, type: 'cover', key: cover.id }))
}

async function reload() {
  error.value = ''
  loading.value = true
  try { apply(await api('/home-covers')) }
  catch (cause) { error.value = cause.message }
  finally { loading.value = false }
}

function addFiles(event) {
  const files = [...event.target.files]
  event.target.value = ''
  const allowed = files.filter(file => file.size > 0 && file.size <= maxPhotoBytes)
  const remaining = maxCovers - selection.value.length
  if (allowed.length < files.length) ElMessage.warning('每张封面必须是非空图片，且不超过 8 MB')
  if (allowed.length > remaining) ElMessage.warning('最多可保存 8 张封面')
  for (const file of allowed.slice(0, remaining)) {
    selection.value.push({ type: 'upload', key: `upload-${nextFileId++}`, file, title: file.name, url: URL.createObjectURL(file) })
  }
}

function move(index, step) {
  const [cover] = selection.value.splice(index, 1)
  selection.value.splice(index + step, 0, cover)
}

function remove(index) {
  const [cover] = selection.value.splice(index, 1)
  if (cover.file) URL.revokeObjectURL(cover.url)
}

async function searchPhotos(append = false) {
  const request = ++photoRequest
  if (!append) {
    searchTerm.value = photoSearch.value.trim()
    photos.value = []
    hasMore.value = false
  }
  loadingPhotos.value = true
  photoError.value = ''
  try {
    const params = new URLSearchParams({ kind: 'image', search: searchTerm.value,
      offset: photos.value.length, limit: photoPageSize + 1 })
    const result = await api(`/admin/media?${params}`)
    if (request !== photoRequest) return
    photos.value.push(...result.slice(0, photoPageSize))
    hasMore.value = result.length > photoPageSize
  } catch (cause) {
    if (request === photoRequest) photoError.value = cause.message
  } finally {
    if (request === photoRequest) loadingPhotos.value = false
  }
}

function openPicker() {
  pickerOpen.value = true
  photoSearch.value = ''
  void searchPhotos()
}

function alreadySelected(photo) {
  return selection.value.some(cover => cover.type === 'media' && cover.id === photo.id)
}

function addPhoto(photo) {
  selection.value.push({ type: 'media', key: `media-${photo.id}`, id: photo.id, title: photo.title, url: photo.url })
}

async function save() {
  if (!dirty.value || saving.value) return
  saving.value = true
  error.value = ''
  const body = new FormData()
  let index = 0
  const covers = selection.value.map(cover => {
    if (cover.type !== 'upload') return { type: cover.type, id: cover.id }
    body.append('files', cover.file)
    return { type: 'upload', index: index++ }
  })
  body.append('manifest', JSON.stringify({ version: published.value.version, covers }))
  try {
    apply(await api('/admin/home-covers', { method: 'PUT', body }))
    ElMessage.success('首页封面已更新')
  } catch (cause) { error.value = cause.message }
  finally { saving.value = false }
}

onMounted(reload)
onBeforeUnmount(releasePreviews)
</script>

<template>
  <section class="cover-editor" aria-labelledby="cover-editor-title">
    <div class="cover-editor-heading">
      <div>
        <h2 id="cover-editor-title">首页封面</h2>
        <p>按列表顺序展示，选用多张时每 6 秒轮换。最多 8 张。</p>
      </div>
      <el-button :loading="loading" :disabled="saving" @click="reload">重新载入</el-button>
    </div>
    <p v-if="error" class="cover-error" role="alert">{{ error }}</p>
    <template v-if="published">
      <div class="cover-editor-actions">
        <input ref="fileInput" type="file" accept="image/jpeg,image/png,image/webp,image/gif" multiple hidden @change="addFiles">
        <el-button :disabled="full || saving || loading" @click="fileInput.click()">上传图片</el-button>
        <el-button :disabled="full || saving || loading" @click="openPicker">从成员照片选择</el-button>
        <el-button type="primary" :loading="saving" :disabled="!dirty || loading" @click="save">保存封面</el-button>
      </div>
      <p v-if="!selection.length" class="cover-empty">
        {{ dirty ? '保存后，首页将恢复默认封面。' : '首页正在使用默认封面。' }}
      </p>
      <ol v-else class="cover-editor-list">
        <li v-for="(cover, index) in selection" :key="cover.key">
          <img :src="cover.url" alt="">
          <span class="cover-title">{{ cover.title }}</span>
          <div class="cover-order">
            <el-button size="small" :disabled="index === 0 || saving || loading" :aria-label="`上移 ${cover.title}`" @click="move(index, -1)">上移</el-button>
            <el-button size="small" :disabled="index === selection.length - 1 || saving || loading" :aria-label="`下移 ${cover.title}`" @click="move(index, 1)">下移</el-button>
            <el-button size="small" type="danger" text :disabled="saving || loading" :aria-label="`移除 ${cover.title}`" @click="remove(index)">移除</el-button>
          </div>
        </li>
      </ol>
    </template>

    <el-dialog v-model="pickerOpen" title="从成员照片选择" width="min(720px, 92vw)">
      <form class="cover-search" @submit.prevent="searchPhotos()">
        <el-input v-model="photoSearch" aria-label="搜索照片标题" placeholder="搜索照片标题" clearable />
        <el-button native-type="submit" :loading="loadingPhotos">搜索</el-button>
      </form>
      <p v-if="photoError" class="cover-error" role="alert">{{ photoError }}</p>
      <p v-else-if="!photos.length" role="status">{{ loadingPhotos ? '正在载入照片…' : '没有找到照片' }}</p>
      <div v-if="photos.length" class="cover-photo-grid">
        <button v-for="photo in photos" :key="photo.id" type="button" :disabled="!photo.url || alreadySelected(photo) || full"
          @click="addPhoto(photo)">
          <img v-if="photo.url" :src="photo.url" alt="" loading="lazy">
          <strong>{{ photo.title }}</strong>
          <small>{{ photo.name }} · {{ photo.year }} 级</small>
          <small v-if="alreadySelected(photo)">已添加</small>
        </button>
      </div>
      <el-button v-if="hasMore" :loading="loadingPhotos" @click="searchPhotos(true)">加载更多</el-button>
      <template #footer>
        <span class="cover-picker-count">已选 {{ selection.length }} / {{ maxCovers }} 张</span>
        <el-button type="primary" @click="pickerOpen = false">完成</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.cover-editor { padding: clamp(14px, 3vw, 26px); background: var(--bg-surface); border: 1px solid var(--border-subtle); border-radius: 10px; }
.cover-editor-heading { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.cover-editor-heading h2 { margin-bottom: 8px; }
.cover-editor-heading p, .cover-empty { color: var(--ink-muted); font-size: 13px; }
.cover-editor-actions, .cover-order, .cover-search { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cover-editor-actions :deep(.el-button), .cover-order :deep(.el-button) { margin-left: 0; }
.cover-editor-actions { margin-bottom: 16px; }
.cover-editor-list { display: grid; gap: 8px; list-style: none; padding: 0; margin: 0; }
.cover-editor-list li { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 8px; background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: 8px; }
.cover-editor-list img { width: 72px; height: 54px; object-fit: contain; background: var(--bg-panel); border-radius: 4px; }
.cover-title { flex: 1; min-width: 90px; overflow-wrap: anywhere; }
.cover-error { color: var(--accent-danger); margin: 12px 0; }
.cover-search { flex-wrap: nowrap; margin-bottom: 14px; }
.cover-photo-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 10px; margin-bottom: 14px; max-height: 45vh; overflow: auto; padding: 4px; }
.cover-photo-grid button { display: grid; align-content: start; gap: 5px; text-align: left; padding: 8px; color: var(--ink-primary); background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: 8px; overflow-wrap: anywhere; }
.cover-photo-grid button:disabled { cursor: default; opacity: .6; }
.cover-photo-grid img { width: 100%; height: 90px; object-fit: cover; border-radius: 4px; }
.cover-picker-count { margin-right: 12px; }
</style>
