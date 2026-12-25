<script setup>
import { computed, ref } from 'vue'
import { Plus } from '@element-plus/icons-vue'
import { ElMessage, ElProgress, ElUpload } from 'element-plus'
import 'element-plus/es/components/progress/style/css'
import 'element-plus/es/components/upload/style/css'
import { api, uploadMedia } from './api'

const props = defineProps({
  modelValue: Boolean, year: Number, column: String, limits: Object, extensions: Object, batchLimit: Number,
})
const emit = defineEmits(['update:modelValue', 'uploaded'])
const queue = ref([])
const active = computed(() => queue.value.some(row => row.status === 'active' || row.status === 'waiting'))
const accept = computed(() => Object.keys(props.extensions).join(','))
const formats = computed(() => {
  const groups = { image: [], video: [], audio: [] }
  for (const [suffix, type] of Object.entries(props.extensions)) {
    groups[type].push(suffix.slice(1).toUpperCase())
  }
  return groups
})
let workers = 0

function selectFile(file) {
  const raw = file.raw
  const type = props.extensions[raw.name.slice(raw.name.lastIndexOf('.')).toLowerCase()]
  if (!type || !raw.size || raw.size > props.limits?.[type]) {
    ElMessage.warning(`${raw.name} 的格式或容量不受支持`)
    return
  }
  if (queue.value.length >= props.batchLimit) {
    ElMessage.warning({ message: `每批最多选择 ${props.batchLimit} 个文件`, grouping: true })
    return
  }
  queue.value.push({ id: file.uid, file: raw, title: raw.name.slice(0, 120), status: 'ready', percent: 0 })
}

function start() {
  for (const row of queue.value) {
    if (row.status !== 'ready') continue
    row.archive = { year: props.year, column: props.column, title: row.title.trim() || row.file.name.slice(0, 120) }
    row.status = 'waiting'
  }
  dispatch()
}

function retry(row) {
  row.status = 'waiting'
  dispatch()
}

function dispatch() {
  while (workers < 2) {
    const row = queue.value.find(item => item.status === 'waiting')
    if (!row) return
    workers++
    void transfer(row).finally(() => { workers--; dispatch() })
  }
}

async function deleteTask(row) {
  if (!row.task) return
  try { await api(`/uploads/${row.task}`, { method: 'DELETE' }) }
  catch (error) {
    if (error.status === 409) {
      row.status = 'done'
      emit('uploaded')
      return
    }
    if (![404, 410].includes(error.status)) throw error
  }
  row.task = null
}

async function transfer(row) {
  row.status = 'active'
  row.error = ''
  const controller = new AbortController()
  row.controller = controller
  try {
    const media = await uploadMedia(row.file, row.archive, {
      signal: controller.signal,
      onProgress: percentage => { row.percent = percentage },
      onTask: task => { row.task = task },
      onStage: stage => { row.stage = stage },
    })
    row.status = 'done'
    emit('uploaded', media)
  } catch (error) {
    if (controller.signal.aborted) {
      try {
        await deleteTask(row)
        if (row.status !== 'done') row.status = 'cancelled'
      } catch (cancelError) {
        row.status = 'failed'
        row.error = cancelError.message
      }
    } else {
      row.status = 'failed'
      row.error = error.message
      if (error.status === 404 || error.status === 410) row.task = null
    }
  } finally {
    row.controller = null
  }
}

async function cancel(row) {
  if (row.status === 'active') {
    row.stage = '正在取消'
    row.controller.abort()
    return
  }
  if (row.status === 'waiting') row.status = 'cancelled'
  try {
    await deleteTask(row)
    if (row.status !== 'done') row.status = 'cancelled'
  } catch (error) {
    row.error = error.message
  }
}

function close() {
  queue.value = []
  emit('update:modelValue', false)
}
defineExpose({ active })
</script>

<template>
  <el-dialog :model-value="modelValue" :before-close="close" :close-on-click-modal="!active"
    :close-on-press-escape="!active" :show-close="!active" title="收藏新的瞬间" width="min(560px, 94vw)">
    <p class="upload-context">归档至 {{ year }} 级 / {{ column === '总' ? '年级总览' : column }}</p>
    <el-upload drag multiple :auto-upload="false" :show-file-list="false" :on-change="selectFile"
      :accept="accept">
      <el-icon class="upload-icon"><Plus /></el-icon>
      <h3>拖入文件，或点击多选</h3>
      <p>可混选照片、视频和音频，每批最多 {{ batchLimit }} 个。上传后按媒体类型自动归档。</p>
      <p>视频最大 3 GB，图片和音频最大 1 GB。</p>
    </el-upload>
    <details class="upload-context">
      <summary>查看支持的格式</summary>
      <p>图片 {{ formats.image.join('、') }}</p>
      <p>视频 {{ formats.video.join('、') }}</p>
      <p>音频 {{ formats.audio.join('、') }}</p>
    </details>
    <ul class="upload-queue">
      <li v-for="row in queue" :key="row.id">
        <el-input v-if="row.status === 'ready'" v-model="row.title" maxlength="120" aria-label="影像标题" />
        <strong v-else>{{ row.archive?.title || row.title }}</strong>
        <el-progress v-if="!['ready', 'waiting'].includes(row.status)" :percentage="row.percent"
          :status="{ done: 'success', failed: 'exception' }[row.status]" />
        <div class="upload-row">
          <span role="status">{{ row.error || { ready: '待上传', waiting: '排队中', active: row.stage,
            cancelled: '已取消', failed: '上传失败', done: '已完成' }[row.status] }}</span>
          <el-button v-if="row.status === 'failed'" text @click="retry(row)">重试</el-button>
          <el-button v-if="['ready', 'waiting', 'active', 'failed'].includes(row.status)" text @click="cancel(row)">取消</el-button>
          <el-button v-else text @click="queue = queue.filter(item => item.id !== row.id)">移除</el-button>
        </div>
      </li>
    </ul>
    <p class="upload-context">中断后，在 24 小时内选择相同文件和归档位置可续传。</p>
    <template #footer>
      <el-button :disabled="active" @click="close">关闭</el-button>
      <el-button type="primary" :disabled="!queue.some(row => row.status === 'ready')" @click="start">开始上传</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
details {
  margin-block: 12px;
  line-height: 1.7;
}
summary {
  cursor: pointer;
}
</style>
