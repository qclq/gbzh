import { ref, computed, onMounted, onUnmounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, uploadMedia } from './api'

export function useArchive() {
  const data = ref({ users: [], media: [], comments: [] })
  const user = ref(null), page = ref('login'), authMode = ref('login'), admin = ref(false)
  const year = ref(new Date().getFullYear()), column = ref('总'), years = ref([]), columns = ref([])
  const query = ref(''), filter = ref('image'), selected = ref(null), mediaUrl = ref('')
  const uploadOpen = ref(false), title = ref(''), uploadFile = ref(null), busy = ref(false)
  const progress = ref(0), uploadTask = ref(null), authBusy = ref(false), ready = ref(false), connectionError = ref('')
  const comment = ref(''), reply = ref(null), expanded = ref({}), adminTab = ref('users'), wall = ref(null)
  const form = ref({ name: '', password: '', year: null, column: '' })
  const items = computed(() => data.value.media.filter(m => m.year === year.value && m.column === column.value &&
    m.type === filter.value && m.title.includes(query.value)))
  const selectedTypeLabel = computed(() => ({ image: '照片', video: '视频', audio: '音频' })[filter.value])
  const galleryTitle = computed(() => ({ image: '光影存叙', video: '影像时光', audio: '电波流年' })[filter.value])
  const counts = computed(() => data.value.media.filter(m => m.year === year.value && m.column === column.value))
  const comments = computed(() => data.value.comments.filter(c => c.media === selected.value?.id))
  const pending = computed(() => data.value.users.filter(u => u.status === 'pending').length)

  function resetSession() {
    user.value = null; admin.value = false; page.value = 'login'; form.value.password = ''
    data.value = { users: [], media: [], comments: [] }; closePreview(); resetMusic()
  }
  function fail(error) {
    if (error.status === 401 && user.value) resetSession()
    ElMessage.error(error.message || '操作失败，请稍后重试')
  }
  async function refresh() {
    const [media, users] = await Promise.all([api('/media'), admin.value ? api('/admin/users') : Promise.resolve([])])
    data.value.media = media; data.value.users = users
  }
  async function enter(account) {
    user.value = account; admin.value = account.role === 'admin'
    year.value = account.year; column.value = account.column
    if (admin.value) resetMusic()
    else void startMusic()
    try {
      await refresh()
    } catch (error) {
      pauseMusic()
      throw error
    }
    page.value = admin.value ? 'admin' : 'years'
  }
  async function bootstrap() {
    connectionError.value = ''; ready.value = false
    try {
      const config = await api('/config')
      years.value = config.years; columns.value = config.columns
      try { await enter(await api('/auth/me')) } catch (error) { if (error.status !== 401) throw error; resetSession() }
      ready.value = true
    } catch (error) { connectionError.value = error.message }
  }
  onMounted(bootstrap)

  async function login() {
    if (authBusy.value) return
    if (!form.value.name.trim() || !form.value.password) return ElMessage.warning('请填写姓名和密码')
    authBusy.value = true
    try {
      if (authMode.value === 'register') {
        if (!form.value.year) return ElMessage.warning('请选择您所属年纪')
        if (!form.value.column) return ElMessage.warning('请选择栏目')
        await api('/auth/register', { method: 'POST', body: form.value })
        authMode.value = 'login'; form.value.password = ''
        ElMessage.success('注册成功，请等待管理员审核')
      } else {
        const account = await api(authMode.value === 'admin' ? '/admin/login' : '/auth/login', {
          method: 'POST', body: { name: form.value.name.trim(), password: form.value.password },
        })
        form.value.password = ''; await enter(account)
      }
    } catch (error) { fail(error) } finally { authBusy.value = false }
  }
  async function logout() {
    if (busy.value) return ElMessage.warning('请等待当前上传完成后再退出')
    try { await api('/auth/logout', { method: 'POST' }); resetSession() } catch (error) { fail(error) }
  }
  function chooseYear(value) { year.value = value; page.value = 'columns' }
  function chooseColumn(value) { column.value = value; query.value = ''; filter.value = 'image'; page.value = 'wall' }
  async function preview(media) {
    if (media.type === 'video' || media.type === 'audio') {
      resumeAfterPreview = Boolean(audio && !audio.paused) || autoplayBlocked.value
      pauseMusic()
    }
    selected.value = media; comment.value = ''; reply.value = null; expanded.value = {}
    data.value.comments = []; mediaUrl.value = media.file_url
    try {
      const result = await api(`/media/${media.id}/comments`)
      if (selected.value?.id === media.id) data.value.comments = result
    } catch (error) { fail(error) }
  }
  function closePreview() {
    selected.value = null; mediaUrl.value = ''; data.value.comments = []
    if (resumeAfterPreview && user.value && !admin.value) void startMusic()
    resumeAfterPreview = false
  }
  function mediaError() { ElMessage.error('媒体无法加载，可能登录已过期或浏览器不支持此格式；请重新登录或下载原文件') }
  async function upload() {
    if (busy.value) return
    if (!uploadFile.value) return ElMessage.warning('请先选择媒体文件')
    busy.value = true
    try {
      const media = await uploadMedia(uploadFile.value, { title: title.value.trim() || uploadFile.value.name,
        year: year.value, column: column.value }, value => { progress.value = value }, id => { uploadTask.value = id })
      data.value.media = [media, ...data.value.media.filter(m => m.id !== media.id)]
      filter.value = media.type; query.value = ''
      uploadOpen.value = false; uploadFile.value = null; title.value = ''; uploadTask.value = null
      ElMessage.success('上传成功，记忆已收藏')
    } catch (error) { fail(error) } finally { busy.value = false }
  }
  function selectFile(file) {
    if (busy.value) return
    const raw = file.raw
    if (!/\.(jpe?g|png|webp|gif|mp4|webm|mov|mp3|wav|aac|m4a)$/i.test(raw.name) || !raw.size || raw.size > 100 * 1024 * 1024) {
      uploadFile.value = null
      return ElMessage.warning('请选择 100MB 以内的支持格式；不支持 SVG 等可执行内容')
    }
    uploadFile.value = raw; progress.value = 0; uploadTask.value = null
  }
  async function cancelUpload() {
    if (busy.value) return
    try {
      if (uploadTask.value) await api(`/uploads/${uploadTask.value}`, { method: 'DELETE' })
      uploadTask.value = null; uploadFile.value = null; progress.value = 0; uploadOpen.value = false
    } catch (error) { fail(error) }
  }
  async function removeMedia(media) {
    try { await ElMessageBox.confirm('删除后无法恢复，确定删除这份影像吗？', '删除影像', { type: 'warning' }) }
    catch { return }
    try {
      await api(`${admin.value ? '/admin' : ''}/media/${media.id}`, { method: 'DELETE' })
      data.value.media = data.value.media.filter(m => m.id !== media.id)
      closePreview(); ElMessage.success('影像已删除')
    } catch (error) { fail(error) }
  }
  async function reloadComments(mediaId) {
    const result = await api(`/media/${mediaId}/comments`)
    if (selected.value?.id === mediaId) data.value.comments = result
  }
  const posting = ref(false)
  async function post() {
    if (!comment.value.trim() || !selected.value || posting.value) return
    posting.value = true
    const mediaId = selected.value.id
    try {
      await api(`/media/${mediaId}/comments`, { method: 'POST', body: { text: comment.value.trim(), parent: reply.value?.id || null } })
      if (reply.value) expanded.value[reply.value.id] = true
      comment.value = ''; reply.value = null; await reloadComments(mediaId); ElMessage.success('留言已送达')
    } catch (error) { fail(error) } finally { posting.value = false }
  }
  async function deleteComment(c) {
    try { await api(`/comments/${c.id}`, { method: 'DELETE' }); await reloadComments(c.media) }
    catch (error) { fail(error) }
  }
  async function audit(u, status) {
    try { await api(`/admin/users/${u.id}`, { method: 'PATCH', body: { status } }); await refresh(); ElMessage.success(status === 'pass' ? '已通过审核' : '已拒绝申请') }
    catch (error) { fail(error) }
  }
  const music = ref(false), muted = ref(false), autoplayBlocked = ref(false)
  let audio = null, playbackId = 0, resumeAfterPreview = false
  function musicElement() {
    if (!audio) {
      audio = new Audio('/audio/guangbozhihua.mp3')
      audio.loop = true
      audio.preload = 'auto'
      audio.volume = 0.35
    }
    audio.muted = muted.value
    return audio
  }
  function clearGestureRetry() {
    if (!autoplayBlocked.value) return
    autoplayBlocked.value = false
    document.removeEventListener('click', retryMusic)
    document.removeEventListener('keydown', retryMusic)
  }
  function retryMusic(event) {
    if (event.target.closest?.('.music-disc')) return
    clearGestureRetry()
    void startMusic()
  }
  async function startMusic() {
    if (!user.value || admin.value) return
    const id = ++playbackId
    try {
      await musicElement().play()
      if (id !== playbackId) return
      if (!user.value || admin.value) { audio.pause(); return }
      music.value = true
      clearGestureRetry()
    } catch (error) {
      if (id !== playbackId) return
      music.value = false
      if (error.name === 'NotAllowedError' && !autoplayBlocked.value) {
        autoplayBlocked.value = true
        document.addEventListener('click', retryMusic)
        document.addEventListener('keydown', retryMusic)
      }
    }
  }
  function pauseMusic() {
    playbackId++
    clearGestureRetry()
    audio?.pause()
    music.value = false
  }
  function resetMusic() {
    pauseMusic()
    if (audio) audio.currentTime = 0
    muted.value = false
  }
  function toggleMusic() {
    if (audio && !audio.paused) pauseMusic()
    else void startMusic()
  }
  function mute() { muted.value = !muted.value; if (audio) audio.muted = muted.value }
  onUnmounted(resetMusic)
  return { data, user, page, authMode, admin, year, column, years, columns, query, filter, selected, mediaUrl,
    uploadOpen, title, uploadFile, busy, progress, uploadTask, authBusy, ready, connectionError, bootstrap,
    comment, reply, expanded, adminTab, wall, form, items, counts, selectedTypeLabel, galleryTitle, comments, pending, login, logout,
    chooseYear, chooseColumn, preview, closePreview, upload, selectFile, cancelUpload, removeMedia,
    post, posting, deleteComment, audit, music, muted, autoplayBlocked, toggleMusic, mute, mediaError }
}
