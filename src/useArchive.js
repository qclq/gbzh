import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, bindSession } from './api'

const VIEW_KEY = 'shengying:current-view'
const STARTUP_RETRY_DELAYS = [1000, 2000, 4000, 8000, 15000]

export function useArchive() {
  const data = ref({ users: [], media: [], comments: [] })
  const user = ref(null), page = ref('boot'), authMode = ref('login'), admin = ref(false)
  const year = ref(new Date().getFullYear()), column = ref('总'), years = ref([])
  const query = ref(''), filter = ref('image'), selected = ref(null), mediaUrl = ref('')
  const uploadOpen = ref(false), authBusy = ref(false), connectionError = ref('')
  const columnConfig = ref(null), uploadLimits = ref({}), liveUpdate = ref(null)
  const totals = ref({}), kindCounts = ref({}), refreshing = ref(false)
  const mediaOffset = ref(0), mediaHasMore = ref(false)
  const mediaPageSize = 60
  const roster = value => {
    const config = columnConfig.value
    return config ? value >= config.from_year ? config.current : config.legacy : []
  }
  const registrationColumns = computed(() => roster(form.value.year))
  const columnChoices = computed(() => [...roster(year.value), ...(
    Object.keys(totals.value).filter(name => !roster(year.value).includes(name)))])
  const historicColumns = computed(() => columnChoices.value.filter(name => !roster(year.value).includes(name)))
  const comment = ref(''), reply = ref(null), expanded = ref({}), adminTab = ref('users'), wall = ref(null)
  const form = ref({ name: '', password: '', year: null, column: '' })
  const items = computed(() => data.value.media.filter(item => item.type === filter.value && item.title.includes(query.value.trim())))
  const selectedTypeLabel = computed(() => ({ image: '照片', video: '视频', audio: '音频' })[filter.value])
  const galleryTitle = computed(() => ({ image: '光影存叙', video: '影像时光', audio: '电波流年' })[filter.value])
  const counts = computed(() => Object.values(kindCounts.value).reduce((sum, value) => sum + value, 0))
  const comments = computed(() => data.value.comments.filter(c => c.media === selected.value?.id))
  const pending = computed(() => data.value.users.filter(u => u.status === 'pending').length)

  let sessionVersion = 0, pageVersion = 0, commentsVersion = 0
  let stream = null, eventTimer = null, filterTimer = null, bootstrapTimer = null
  const bootstrapController = new AbortController()
  const authChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('shengying-auth') : null
  if (authChannel) authChannel.onmessage = ({ data: active }) => {
    if (user.value && active !== user.value.id) resetSession()
  }
  const pendingEvents = new Map(), seenEvents = new Set()

  function resetSession({ keepView = false } = {}) {
    if (!keepView) {
      try { sessionStorage.removeItem(VIEW_KEY) } catch { /* Storage can be blocked. */ }
    }
    sessionVersion++; pageVersion++; commentsVersion++
    stream?.close(); stream = null
    pendingEvents.clear(); seenEvents.clear()
    clearTimeout(eventTimer); eventTimer = null
    clearTimeout(filterTimer)
    bindSession(null)
    user.value = null; admin.value = false; page.value = 'login'; form.value.password = ''
    data.value = { users: [], media: [], comments: [] }
    totals.value = {}; kindCounts.value = {}; uploadOpen.value = false; liveUpdate.value = null
    closePreview(); resetMusic()
  }
  function fail(error) {
    if (error.status === 401 && user.value) resetSession()
    ElMessage.error(error.message || '操作失败，请稍后重试')
  }
  async function refresh({ append = false, clear = false } = {}) {
    if (!user.value) return
    const request = ++pageVersion
    const scope = { view: page.value, year: year.value, column: column.value, tab: adminTab.value }
    const offset = append ? mediaOffset.value : 0
    const pageQuery = new URLSearchParams({ limit: mediaPageSize + 1, offset })
    const yearQuery = new URLSearchParams({ year: scope.year })
    const archiveQuery = new URLSearchParams({ ...Object.fromEntries(yearQuery), column: scope.column })
    if (clear) {
      data.value.media = []
      totals.value = {}; kindCounts.value = {}; mediaHasMore.value = false
    }
    try {
      let media = null, users = null, sizes = null, types = null
      if (scope.view === 'years') sizes = await api('/media/counts')
      if (scope.view === 'columns') sizes = await api(`/media/counts?${yearQuery}`)
      if (scope.view === 'wall') {
        const params = new URLSearchParams({ ...Object.fromEntries(archiveQuery), ...Object.fromEntries(pageQuery),
          kind: filter.value, search: query.value.trim() })
        ;[media, types] = await Promise.all([api(`/media?${params}`),
          append ? Promise.resolve(null) : api(`/media/counts?${archiveQuery}`)])
      }
      if (scope.view === 'admin' && scope.tab === 'media') media = await api(`/admin/media?${pageQuery}`)
      if (scope.view === 'admin' && scope.tab === 'users') users = await api('/admin/users')
      if (request !== pageVersion) return
      if (media) {
        mediaHasMore.value = media.length > mediaPageSize
        const rows = media.slice(0, mediaPageSize)
        mediaOffset.value = offset + rows.length
        data.value.media = append ? [...data.value.media, ...rows] : rows
      }
      if (sizes) totals.value = sizes
      if (types) kindCounts.value = types
      if (users) data.value.users = users
    } catch (error) {
      if (request === pageVersion) throw error
    }
  }

  async function syncView() {
    if (refreshing.value || !user.value) return
    refreshing.value = true
    const session = sessionVersion
    try {
      const account = await api('/auth/me')
      if (session !== sessionVersion) return
      if (account.id !== user.value?.id || account.role !== user.value?.role) {
        enter(account)
        return
      }
      user.value = account
      await Promise.all([refresh(), selected.value ? reloadComments(selected.value.id) : null])
    } catch (error) {
      if (session === sessionVersion) fail(error)
    } finally { refreshing.value = false }
  }

  function connect() {
    const session = sessionVersion
    stream = new EventSource('/api/events')
    stream.onmessage = message => {
      if (session !== sessionVersion) return
      const event = JSON.parse(message.data)
      if (event.id && seenEvents.has(event.id)) return
      if (event.id) {
        seenEvents.add(event.id)
        if (seenEvents.size > 250) seenEvents.delete(seenEvents.values().next().value)
      }
      pendingEvents.set(event.type === 'community' ? event.scope : event.type + ':' + (event.subject || ''), event)
      if (!eventTimer) eventTimer = setTimeout(async () => {
        eventTimer = null
        const events = [...pendingEvents.values()]
        pendingEvents.clear()
        const resync = events.some(event => event.type === 'resync')
        const relevant = events.find(event => event.type === 'community' && event.scope === (
          page.value === 'years' ? 'home' : page.value === 'columns' ? `selection:${year.value}`
            : `column:${year.value}:${column.value}`))
        if (resync || relevant) liveUpdate.value = resync ? { type: 'resync' } : relevant
        try {
          if (resync) await syncView()
          else {
            if (events.some(event => event.type === 'media') && !refreshing.value) await refresh()
            const active = selected.value?.id
            if (active && events.some(event => event.type === 'comments' && event.subject === active)) await reloadComments(active)
          }
        } catch (error) {
          if (session === sessionVersion) fail(error)
        }
      }, 160)
    }
    stream.onerror = () => {
      if (stream?.readyState !== EventSource.CLOSED) return
      if (session === sessionVersion) void syncView()
    }
  }

  function savedView(account) {
    try {
      const view = JSON.parse(sessionStorage.getItem(VIEW_KEY))
      if (view?.accountId === account.id && view.role === account.role) return view
    } catch { /* A missing or unavailable snapshot leaves the default view. */ }
  }

  function enter(account, view) {
    if (user.value) resetSession()
    bindSession(account.id)
    user.value = account; admin.value = account.role === 'admin'
    year.value = account.year; column.value = account.column
    adminTab.value = 'users'; filter.value = 'image'; query.value = ''
    page.value = admin.value ? 'admin' : 'years'

    if (view?.page === 'admin' && admin.value) {
      if (['users', 'media', 'community'].includes(view.adminTab)) adminTab.value = view.adminTab
    } else if (view?.page === 'years') {
      page.value = 'years'
    } else if (['columns', 'wall'].includes(view?.page) && years.value.includes(view.year)) {
      year.value = view.year
      page.value = 'columns'
      if (view.page === 'wall' && (roster(view.year).includes(view.column) || columnConfig.value.legacy.includes(view.column))) {
        column.value = view.column
        if (['image', 'video', 'audio'].includes(view.filter)) filter.value = view.filter
        if (typeof view.query === 'string') query.value = view.query.slice(0, 120)
        page.value = 'wall'
      }
    }

    if (admin.value) resetMusic()
    else void startMusic()
    connect()
  }

  watch([page, year, column, adminTab, filter, query], (next, previous) => {
    if (!user.value) return
    try {
      sessionStorage.setItem(VIEW_KEY, JSON.stringify({
        accountId: user.value.id, role: user.value.role, page: page.value,
        year: year.value, column: column.value, adminTab: adminTab.value,
        filter: filter.value, query: query.value.slice(0, 120),
      }))
    } catch { /* Navigation still works when storage is blocked. */ }

    clearTimeout(filterTimer)
    const [view, selectedYear, selectedColumn, tab] = next
    const [previousView, previousYear, previousColumn, previousTab] = previous
    if (view !== previousView || selectedYear !== previousYear || selectedColumn !== previousColumn || tab !== previousTab) {
      void refresh({ clear: true }).catch(fail)
    } else if (view === 'wall') {
      filterTimer = setTimeout(() => { void refresh().catch(fail) }, 200)
    }
  })
  watch(() => form.value.year, () => { form.value.column = '' })

  async function bootstrap(attempt = 0) {
    connectionError.value = ''
    const { signal } = bootstrapController
    try {
      const [config, account] = await Promise.all([
        api('/config', { signal }),
        api('/auth/me', { signal }).catch(error => {
          if (error.status !== 401) throw error
          return null
        }),
      ])
      years.value = config.years; columnConfig.value = config.column_config; uploadLimits.value = config.upload_limits
      if (account) enter(account, savedView(account))
      else resetSession()
    } catch (error) {
      if (signal.aborted) return
      const delay = STARTUP_RETRY_DELAYS[attempt]
      if (delay && (!error.status || error.status >= 500)) {
        bootstrapTimer = setTimeout(() => void bootstrap(attempt + 1), delay)
      } else {
        connectionError.value = error.message
      }
    }
  }
  onMounted(() => void bootstrap())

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
        form.value.password = ''; enter(account)
        authChannel?.postMessage(account.id)
      }
    } catch (error) { fail(error) } finally { authBusy.value = false }
  }
  async function logout() {
    if (uploadOpen.value) return ElMessage.warning('请先关闭上传窗口')
    try { await api('/auth/logout', { method: 'POST' }); resetSession(); authChannel?.postMessage(null) } catch (error) { fail(error) }
  }
  async function loadMore() {
    if (!mediaHasMore.value || refreshing.value) return
    refreshing.value = true
    try { await refresh({ append: true }) }
    catch (error) { fail(error) }
    finally { refreshing.value = false }
  }
  function uploaded(media) {
    if (media && page.value === 'wall' && media.year === year.value && media.column === column.value) {
      filter.value = media.type
      query.value = ''
    }
    void refresh().catch(fail)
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
    try { await reloadComments(media.id) } catch (error) { fail(error) }
  }
  function closePreview() {
    selected.value = null; mediaUrl.value = ''; data.value.comments = []
    if (resumeAfterPreview && user.value && !admin.value) void startMusic()
    resumeAfterPreview = false
  }
  function mediaError() { ElMessage.error('媒体无法加载，可能登录已过期或浏览器不支持此格式；请重新登录或下载原文件') }
  async function removeMedia(media) {
    try { await ElMessageBox.confirm('删除后无法恢复，确定删除这份影像吗？', '删除影像', { type: 'warning' }) }
    catch { return }
    try {
      await api(`${admin.value ? '/admin' : ''}/media/${media.id}`, { method: 'DELETE' })
      await refresh()
      closePreview(); ElMessage.success('影像已删除')
    } catch (error) { fail(error) }
  }
  async function reloadComments(mediaId) {
    const request = ++commentsVersion
    try {
      const result = await api(`/media/${mediaId}/comments`)
      if (request === commentsVersion && selected.value?.id === mediaId) data.value.comments = result
    } catch (error) {
      if (request !== commentsVersion || selected.value?.id !== mediaId) return
      if (error.status === 404) closePreview()
      else throw error
    }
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
  onUnmounted(() => {
    bootstrapController.abort()
    clearTimeout(bootstrapTimer)
    authChannel?.close()
    resetSession({ keepView: true })
  })
  return { data, user, page, authMode, admin, year, column, years, query, filter, selected, mediaUrl,
    uploadOpen, uploadLimits, uploaded, authBusy, connectionError, bootstrap,
    columnConfig, registrationColumns, columnChoices, historicColumns, liveUpdate, refreshing, syncView,
    counts, totals, kindCounts, mediaHasMore, loadMore,
    comment, reply, expanded, adminTab, wall, form, items, selectedTypeLabel, galleryTitle, comments, pending, login, logout,
    chooseYear, chooseColumn, preview, closePreview, removeMedia,
    post, posting, deleteComment, audit, music, muted, autoplayBlocked, toggleMusic, mute, mediaError }
}
