<script setup>
import { computed, ref } from 'vue'
import { api } from './api'

const props = defineProps({ loginPage: Boolean, username: String })
const feedbackAddress = '1244859104@qq.com'
const feedbackCategories = ['Bug', '修改意见', '新增功能', '其他']

const topics = [
  {
    title: '关于声影',
    body: [
      '声影是播音中心成员和校友的影像纪念馆。这里收藏历届成员的照片、节目视频和录音，也留存大家写下的回忆。',
      '成员审核通过并登录后，可以按年级和栏目浏览馆藏，也可以上传自己的回忆。',
    ],
  },
  {
    title: '注册与审核',
    body: [
      '在登录页选择「注册成为成员」，填写姓名、所属年级和栏目。提交申请后，等管理员审核通过，就可以用注册时的姓名和密码登录。',
      '如果申请一直待审核，或填错了年级、栏目，请通过你已有的播音中心联系方式找管理员核对。',
    ],
  },
  {
    title: '登录遇到问题',
    loginOnly: true,
    body: [
      '请检查姓名是否与注册时一致。新成员也可以先向播音中心管理员确认申请是否已通过。',
      '忘记密码时，请通过你已有的播音中心联系方式找管理员协助核实账号。沟通时请勿发送密码。',
    ],
  },
  {
    title: '内容反馈',
    feedback: true,
  },
]

const visibleTopics = computed(() => topics.filter(topic => props.loginPage || !topic.loginOnly))
const activeTopic = ref(topics[0])
const open = defineModel({ type: Boolean, required: true })
const feedbackText = ref('')
const feedbackCategory = ref('')
const sending = ref(false)
defineExpose({ sending })
const sent = ref(false)
const error = ref('')
const emailFallback = ref(false)
const emailDraft = computed(() => {
  const subject = ['声影 · 内容反馈', feedbackCategory.value].filter(Boolean).join(' · ')
  const body = `${props.username || '访客'}：${feedbackText.value.trim()}`
  return `mailto:${feedbackAddress}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`
})

function openTopic(topic) {
  activeTopic.value = topic
  sent.value = false
  error.value = ''
  emailFallback.value = false
  open.value = true
}

async function submitFeedback() {
  const text = feedbackText.value.trim()
  if (!text || sending.value) return
  sending.value = true
  error.value = ''
  emailFallback.value = false
  try {
    const body = { text, category: feedbackCategory.value || undefined }
    await api('/feedback', { method: 'POST', body, signal: AbortSignal.timeout(20000) })
    feedbackText.value = ''
    feedbackCategory.value = ''
    sent.value = true
  } catch (failure) {
    error.value = failure.message
    emailFallback.value = [502, 503].includes(failure.status)
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <nav class="help-links" aria-label="站点帮助">
    <button v-for="topic in visibleTopics" :key="topic.title" type="button" class="text-button help-link"
      aria-haspopup="dialog" @click="openTopic(topic)">
      {{ topic.title }}
    </button>
  </nav>

  <el-dialog v-model="open" :title="activeTopic.title" width="min(92vw, 460px)"
    :close-on-click-modal="!sending" :close-on-press-escape="!sending" :show-close="!sending">
    <template v-if="activeTopic.feedback">
      <p v-if="sent" class="help-copy" role="status">反馈已发送，感谢你的反馈。</p>
      <el-form v-else class="help-copy" label-position="top" :disabled="sending" @submit.prevent="submitFeedback">
        <el-form-item label="反馈分类">
          <el-select v-model="feedbackCategory" placeholder="请选择（可选）" clearable>
            <el-option v-for="category in feedbackCategories" :key="category" :label="category" :value="category" />
          </el-select>
        </el-form-item>
        <el-form-item label="反馈内容">
          <el-input v-model="feedbackText" type="textarea" :rows="5" maxlength="2000" show-word-limit
            placeholder="请写下遇到的问题。涉及馆藏时，可附上资料标题、年级和栏目。" />
        </el-form-item>
        <p v-if="error" class="feedback-error" role="alert">{{ error }}</p>
        <div class="feedback-actions">
          <el-button type="primary" native-type="submit" :loading="sending" :disabled="!feedbackText.trim()">提交反馈</el-button>
          <a v-if="emailFallback" :href="emailDraft">打开邮件应用发送</a>
        </div>
      </el-form>
    </template>
    <div v-else class="help-copy">
      <p v-for="paragraph in activeTopic.body" :key="paragraph">{{ paragraph }}</p>
    </div>
  </el-dialog>
</template>

<style scoped>
.help-links {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  column-gap: 16px;
}
.help-link {
  min-height: 36px;
  padding: 4px 0;
  color: var(--ink-secondary);
  font-size: 12px;
  line-height: 1.4;
}
.help-link:hover {
  color: var(--gold-deep);
  text-decoration: underline;
  text-underline-offset: 4px;
}
.help-copy {
  color: var(--ink-secondary);
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}
.help-copy p {
  margin-bottom: 12px;
}
.help-copy p:last-child {
  margin-bottom: 0;
}
.feedback-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.feedback-actions a {
  color: var(--gold-deep);
  font-size: 13px;
}
.feedback-error {
  color: var(--accent-danger);
}
</style>
