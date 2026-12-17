<script setup>
import { onMounted, ref, watch } from 'vue'
import { ElCheckbox, ElInputNumber, ElLoadingDirective as vLoading, ElMessageBox, ElTable, ElTableColumn } from 'element-plus'
import 'element-plus/es/components/checkbox/style/css'
import 'element-plus/es/components/input-number/style/css'
import 'element-plus/es/components/loading/style/css'
import 'element-plus/es/components/table/style/css'
import { api } from './api'

const props = defineProps({ years: Array, columnConfig: Object })
const kinds = { recommendation: '推荐', message: '留言', danmaku: '弹幕', farewell: '告别词' }
const zones = { home: '主页', selection: '栏目选择页', column: '栏目详情页', media: '媒体' }
const kind = ref('recommendation'), featured = ref(false), year = ref(null), column = ref('')
const page = ref(0), records = ref([]), edit = ref(null), rowId = ref('')
const loading = ref(false), saving = ref(false), error = ref('')
let version = 0

async function refresh() {
  const id = ++version
  loading.value = true
  const query = new URLSearchParams({ kind: kind.value, offset: page.value * 50 })
  if (kind.value === 'message' && featured.value) query.set('featured', 'true')
  if (['message', 'farewell'].includes(kind.value) && year.value) {
    query.set('year', year.value)
    if (column.value) query.set('column', column.value)
  }
  try {
    const rows = await api(`/admin/community?${query}`)
    if (id === version) { records.value = rows; error.value = '' }
  } catch (err) {
    if (id === version) error.value = err.message
  } finally {
    if (id === version) loading.value = false
  }
}

watch([kind, featured, year, column], () => {
  if (page.value) page.value = 0
  else void refresh()
})
watch(page, refresh)
onMounted(refresh)

function columnsFor(year) {
  const cfg = props.columnConfig
  if (!cfg) return []
  return year >= cfg.from_year ? [...new Set([...cfg.current, ...cfg.legacy])] : cfg.legacy
}

function open(row) {
  error.value = ''
  rowId.value = row?.id || ''
  edit.value = row ? { ...row } : { kind: kind.value, zone: kind.value === 'farewell' ? 'column' : 'home',
    title: '', text: '', image_url: '', link_url: '', year: null, column: null, media_id: null,
    position: 'top', rank: 0, featured: false, visible: true }
}

async function save() {
  if (saving.value) return
  saving.value = true
  const { id, author, created_at, ...body } = edit.value
  if (['home', 'media'].includes(body.zone)) body.year = null
  if (body.zone !== 'column') body.column = null
  if (body.zone !== 'media') {
    body.media_id = null
    delete body.playback_ms
  }
  try {
    await api(`/admin/community${id ? '/' + id : ''}`, { method: id ? 'PUT' : 'POST', body })
    edit.value = null
    await refresh()
  } catch (err) {
    error.value = err.message
  } finally {
    saving.value = false
  }
}

async function remove(row) {
  try { await ElMessageBox.confirm('删除后无法恢复，确认移除这条内容？', '删除内容', { type: 'warning' }) }
  catch { return }
  try {
    await api(`/admin/community/${row.id}`, { method: 'DELETE' })
    await refresh()
  } catch (err) { error.value = err.message }
}
defineExpose({ refresh })
</script>

<template>
  <section class="community-section">
    <div class="community-admin-tools">
      <el-select v-model="kind" aria-label="内容类型"><el-option v-for="(label, key) in kinds" :key="key" :value="key" :label="label" /></el-select>
      <el-select v-if="['message', 'farewell'].includes(kind)" v-model="year" clearable placeholder="全部年级" @change="column = ''">
        <el-option v-for="y in years" :key="y" :value="y" :label="y + ' 级'" />
      </el-select>
      <el-select v-if="year && ['message', 'farewell'].includes(kind)" v-model="column" clearable placeholder="全部栏目">
        <el-option v-for="c in columnsFor(year)" :key="c" :value="c" />
      </el-select>
      <el-checkbox v-if="kind === 'message'" v-model="featured">仅精选</el-checkbox>
      <el-button type="primary" @click="open()">新增{{ kinds[kind] }}</el-button>
    </div>
    <p v-if="error && !edit" role="alert">{{ error }}</p>
    <el-table :data="records" v-loading="loading">
      <el-table-column label="内容" min-width="160"><template #default="{ row }">{{ row.title || row.text }}</template></el-table-column>
      <el-table-column label="范围" min-width="135" show-overflow-tooltip><template #default="{ row }">{{ [zones[row.zone], row.year, row.column, row.media_id].filter(Boolean).join(' · ') }}</template></el-table-column>
      <el-table-column label="状态" width="100"><template #default="{ row }">{{ row.visible ? '显示' : '隐藏' }}{{ row.featured ? ' · 精选' : '' }}</template></el-table-column>
      <el-table-column label="操作" width="130"><template #default="{ row }">
        <el-button text @click="open(row)">编辑</el-button><el-button text type="danger" @click="remove(row)">删除</el-button>
      </template></el-table-column>
    </el-table>
    <div class="community-admin-tools">
      <el-button :disabled="!page || loading" @click="page--">上一页</el-button>
      <el-button :disabled="records.length < 50 || loading" @click="page++">下一页</el-button>
    </div>
  </section>
  <el-dialog :model-value="!!edit" @close="edit = null" :title="(rowId ? '编辑' : '新增') + kinds[kind]" width="min(560px, 94vw)">
    <el-form v-if="edit" label-position="top" @submit.prevent="save">
      <p v-if="error" role="alert">{{ error }}</p>
      <template v-if="edit.kind === 'recommendation'">
        <el-form-item label="标题"><el-input v-model="edit.title" maxlength="120" /></el-form-item>
        <el-form-item label="图片 HTTPS 地址"><el-input v-model="edit.image_url" /></el-form-item>
        <el-form-item label="跳转 HTTPS 地址"><el-input v-model="edit.link_url" /></el-form-item>
      </template>
      <el-form-item label="正文"><el-input v-model="edit.text" type="textarea" maxlength="800" /></el-form-item>
      <el-form-item v-if="['message', 'danmaku'].includes(edit.kind)" label="展示范围">
        <el-select v-model="edit.zone" @change="edit.column = null">
          <el-option v-for="key in (edit.kind === 'danmaku' ? Object.keys(zones) : ['home', 'selection', 'column'])"
            :key="key" :label="zones[key]" :value="key" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="edit.zone === 'media'" label="媒体 ID">
        <el-input v-model="edit.media_id" maxlength="36" />
      </el-form-item>
      <el-form-item v-if="['selection', 'column'].includes(edit.zone)" label="年级">
        <el-select v-model="edit.year" @change="edit.column = null"><el-option v-for="y in years" :key="y" :value="y" :label="y + ' 级'" /></el-select>
      </el-form-item>
      <el-form-item v-if="edit.zone === 'column'" label="栏目">
        <el-select v-model="edit.column"><el-option v-for="c in columnsFor(edit.year)" :key="c" :value="c" /></el-select>
      </el-form-item>
      <div class="community-admin-tools">
        <el-form-item label="展示位置">
          <el-select v-model="edit.position"><el-option value="top" label="靠前" /><el-option value="bottom" label="靠后" /></el-select>
        </el-form-item>
        <el-form-item label="排序值"><el-input-number v-model="edit.rank" :min="0" :max="10000" /></el-form-item>
      </div>
      <el-checkbox v-model="edit.visible">向成员展示</el-checkbox>
      <el-checkbox v-if="edit.kind === 'message'" v-model="edit.featured">精选并在主页展示</el-checkbox>
      <div><el-button type="primary" native-type="submit" :loading="saving">保存</el-button></div>
    </el-form>
  </el-dialog>
</template>
