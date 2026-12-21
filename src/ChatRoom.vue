<script setup>
import { nextTick, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from './api'

const props = defineProps({ userId: { type: String, required: true }, admin: Boolean })

const messages = ref([])
const draft = ref('')
const status = ref('正在连接…')
const error = ref('')
const connected = ref(false)
const sending = ref(false)
const deleting = ref(null)
const deletedIds = new Set()
const log = ref(null)
let socket, reconnectTimer, closed = false, retry = 1000
const formatTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

function mergeMessages(incoming, replace = false) {
  const follow = !log.value || log.value.scrollHeight - log.value.scrollTop - log.value.clientHeight < 48
  const recent = replace ? incoming : [...messages.value, ...incoming]
  const byId = new Map(recent.map(message => [message.id, message]))
  messages.value = [...byId.values()].filter(message => !deletedIds.has(message.id)).sort((a, b) =>
    a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id)).slice(-50)
  if (follow) void nextTick(() => { if (log.value) log.value.scrollTop = log.value.scrollHeight })
}

function removeFromChat(id) {
  // The Redis relay and the local broadcast can deliver events in either order.
  deletedIds.add(id)
  if (deletedIds.size > 250) deletedIds.delete(deletedIds.values().next().value)
  messages.value = messages.value.filter(message => message.id !== id)
}

async function deleteMessage(message) {
  if (!props.admin || !message.object_name || deleting.value) return
  deleting.value = message.id
  try {
    const confirmed = await ElMessageBox.confirm('确定删除这条聊天消息？', '删除聊天消息', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
    }).then(() => true, () => false)
    if (!confirmed || closed) return
    await api(`/admin/chat/messages/${encodeURIComponent(message.object_name)}`, { method: 'DELETE' })
    removeFromChat(message.id)
  } catch (error) {
    if (!closed) ElMessage.error(error.message)
  } finally {
    deleting.value = null
  }
}

function connect() {
  const url = new URL('/api/chat/ws', location.href)
  url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  socket = new WebSocket(url)
  socket.onopen = () => {
    connected.value = true
    status.value = '已连接'
    retry = 1000
  }
  socket.onmessage = ({ data }) => {
    const event = JSON.parse(data)
    if (event.type === 'history') mergeMessages(event.messages, true)
    if (event.type === 'message') mergeMessages([event.message])
    if (event.type === 'deleted') removeFromChat(event.id)
    if (event.type === 'error' || event.type === 'send_error') error.value = event.message
    if (event.type === 'sent' || event.type === 'send_error') sending.value = false
    if (event.type === 'sent') draft.value = ''
  }
  socket.onclose = event => {
    connected.value = false
    if (sending.value) error.value = '连接中断，请查看记录确认消息是否已送达。'
    sending.value = false
    if (closed) return
    if (event.code === 1008) {
      status.value = '会话已失效，请重新登录'
      return
    }
    status.value = '连接中断，正在重连…'
    reconnectTimer = setTimeout(connect, retry)
    retry = Math.min(retry * 2, 15000)
  }
}

function enter(event) {
  if (event.isComposing) return
  event.preventDefault()
  send()
}

function send() {
  const text = draft.value.trim()
  if (!text || sending.value || socket?.readyState !== WebSocket.OPEN) return
  sending.value = true
  error.value = ''
  socket.send(JSON.stringify({ text }))
}

onMounted(connect)
onUnmounted(() => {
  closed = true
  clearTimeout(reconnectTimer)
  socket?.close()
})
</script>

<template>
  <section class="chat-room" aria-labelledby="chat-heading">
    <div class="chat-heading">
      <h1 id="chat-heading">聊天室</h1>
      <span role="status">{{ status }}</span>
    </div>
    <div ref="log" class="chat-log" role="log" aria-label="最近 50 条聊天记录" tabindex="0">
      <p v-if="!messages.length" class="chat-empty">暂无消息</p>
      <article v-for="message in messages" :key="message.id" :class="{ own: message.user_id === userId }">
        <div class="chat-meta">
          <strong>{{ message.name }}</strong>
          <time :datetime="message.created_at">{{ formatTime.format(new Date(message.created_at)) }}</time>
          <el-button v-if="admin && message.object_name" text type="danger" size="small"
            aria-label="删除这条聊天消息" :loading="deleting === message.id"
            :disabled="deleting !== null" @click="deleteMessage(message)">删除</el-button>
        </div>
        <p>{{ message.text }}</p>
      </article>
    </div>
    <form class="chat-form" @submit.prevent="send">
      <label for="chat-message">消息</label>
      <textarea id="chat-message" v-model="draft" maxlength="500" rows="3" :readonly="sending"
        placeholder="输入消息" @keydown.enter.exact="enter" />
      <p v-if="error" role="alert">{{ error }}</p>
      <el-button native-type="submit" type="primary" :loading="sending" :disabled="!connected || !draft.trim()">发送</el-button>
    </form>
  </section>
</template>

<style scoped>
.chat-room {
  max-width: 54rem;
  margin-inline: auto;
}
.chat-heading {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px 20px;
  margin-bottom: 16px;
}
.chat-heading h1 { margin: 0; }
.chat-heading span, .chat-meta, .chat-empty { color: var(--ink-muted); font-size: 13px; }
.chat-log {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: clamp(220px, 52dvh, 620px);
  overflow-y: auto;
  padding: 18px;
  background: var(--bg-panel);
  border: 1px solid var(--border-default);
  border-radius: 9px;
}
.chat-log article { align-self: flex-start; max-width: min(90%, 42rem); }
.chat-log .own { align-self: flex-end; }
.chat-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; overflow-wrap: anywhere; }
.chat-log article p {
  margin: 4px 0 0;
  padding: 9px 12px;
  border: 1px solid var(--border-default);
  border-radius: 8px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.chat-log .own p { background: var(--gold-soft); }
.chat-form { display: grid; gap: 8px; margin-top: 16px; }
.chat-form textarea {
  width: 100%;
  box-sizing: border-box;
  resize: vertical;
  padding: 10px;
  background: var(--bg-panel);
  border: 1px solid var(--border-default);
  border-radius: 6px;
  color: inherit;
  font: inherit;
}
.chat-form button { justify-self: end; }
.chat-form p { margin: 0; }
</style>
