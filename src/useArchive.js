import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, bindSession } from './api'

const VIEW_KEY = 'shengying:current-view'
const REMEMBERED_ACCOUNT_KEY = 'shengying:remembered-member'
const STARTUP_RETRY_DELAYS = [1000, 2000, 4000, 8000, 15000]

export function useArchive() {
  const data = ref({ users: [], media: [], comments: [] })
  const user = ref(null), page = ref('boot'), authMode = ref('login'), admin = ref(false)
  const year = ref(new Date().getFullYear()), column = ref('总')
  const registrationYears = ref([]), archiveYears = ref(null)
  const query = ref(''), filter = ref('image'), selected = ref(null), mediaUrl = ref('')
  const uploadOpen = ref(false), authBusy = ref(false), connectionError = ref('')
  const columnConfig = ref(null), uploadLimits = ref({}), uploadExtensions = ref({}), liveUpdate = ref(null)
  const registered = ref(null), uploadBatchLimit = ref(30)
  const totals = ref({}), kindCounts = ref({}), refreshing = ref(false)
  const homeCovers = ref({ version: -1, covers: [] })
  const mediaOffset = ref(0), mediaHasMore = ref(false)
  const mediaPageSize = 60
  const galleryColumns = ref(2), galleryPage = ref(1)
  const galleryHasNext = ref(false), galleryLoading = ref(false), galleryItems = ref([])
  const galleryPageSize = computed(() => galleryColumns.value * 5)
  const items = computed(() => galleryItems.value.slice(0, galleryPageSize.value))
  let galleryTarget = 1
  const roster = value => {
    const config = columnConfig.value
    return config ? value >= config.from_year ? config.current : config.legacy : []
  }
  const registrationColumns = computed(() => roster(form.value.year))
  const memberArchive = computed(() => {
    const member = user.value
    if (!member || admin.value || !archiveYears.value?.includes(member.year)) return null
    const hasColumn = roster(member.year).includes(member.column) || columnConfig.value?.legacy.includes(member.column)
    return { year: member.year, column: hasColumn ? member.column : null }
  })
  const columnChoices = computed(() => [...roster(year.value), ...(
    Object.keys(totals.value).filter(name => !roster(year.value).includes(name)))])
  const historicColumns = computed(() => columnChoices.value.filter(name => !roster(year.value).includes(name)))
  const comment = ref(''), reply = ref(null), expanded = ref({}), adminTab = ref('users')
  const form = ref({ name: '', password: '', year: null, column: '' })
  const rememberAccount = ref(false)
  const passwordOpen = ref(false), passwordBusy = ref(false)
  const passwordForm = ref({ current_password: '', new_password: '' })
  const selectedTypeLabel = computed(() => ({ image: '照片', video: '视频', audio: '音频' })[filter.value])
  const galleryTitle = computed(() => ({ image: '光影存叙', video: '影像时光', audio: '电波流年' })[filter.value])
  const counts = computed(() => Object.values(kindCounts.value).reduce((sum, value) => sum + value, 0))
  const comments = computed(() => data.value.comments.filter(c => c.media === selected.value?.id))
  const pending = computed(() => data.value.users.filter(u => u.status === 'pending').length)

  watch([galleryItems, () => data.value.media], ([gallery, library]) => {
    const current = selected.value
    if (current?.type !== 'video' || current.playback) return
    const updated = (page.value === 'admin' ? library : gallery).find(item => item.id === current.id)
    if (updated?.playback) selected.value = updated
  })

  let sessionVersion = 0, pageVersion = 0, commentsVersion = 0
  let stream = null, eventTimer = null, filterTimer = null, bootstrapTimer = null, statsTimer = null
  const bootstrapController = new AbortController()
  const authChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('shengying-auth') : null
  if (authChannel) authChannel.onmessage = ({ data: active }) => {
    if (user.value && active !== user.value.id) resetSession()
  }
  const pendingEvents = new Map(), seenEvents = new Set()

  function restoreRememberedAccount(fallback = '') {
    let account = ''
    try { account = localStorage.getItem(REMEMBERED_ACCOUNT_KEY) || '' } catch { /* Storage may be blocked. */ }
    rememberAccount.value = Boolean(account)
    form.value.name = account || fallback
  }

  function updateRememberedAccount(enabled) {
    rememberAccount.value = enabled
    if (!enabled) {
      try { localStorage.removeItem(REMEMBERED_ACCOUNT_KEY) }
      catch { ElMessage.warning('浏览器阻止了清除已记住的账号') }
    }
  }

  function setAuthMode(mode, fallback = '') {
    authMode.value = mode
    form.value.password = ''
    if (mode === 'login') restoreRememberedAccount(fallback)
    else form.value.name = ''
  }

  function clearPasswordForm() {
    passwordForm.value = { current_password: '', new_password: '' }
  }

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
    user.value = null; admin.value = false; page.value = 'login'
    setAuthMode('login')
    passwordOpen.value = false
    clearPasswordForm()
    data.value = { users: [], media: [], comments: [] }
    totals.value = {}; kindCounts.value = {}; uploadOpen.value = false; liveUpdate.value = null
    resetGallery()
    homeCovers.value = { version: -1, covers: [] }
    archiveYears.value = null
    closePreview(); resetMusic()
  }
  function fail(error) {
    if (error.status === 401 && user.value) resetSession()
    ElMessage.error(error.message || '操作失败，请稍后重试')
  }
  async function reloadHomeCovers() {
    const session = sessionVersion
    const result = await api('/home-covers')
    if (session === sessionVersion && result.version > homeCovers.value.version) homeCovers.value = result
  }
  function resetGallery() {
    galleryPage.value = galleryTarget = 1
    galleryHasNext.value = false
    galleryLoading.value = false
    galleryItems.value = []
  }

  async function refreshGallery(request, scope, updateCounts) {
    const pageSize = galleryPageSize.value
    const archive = new URLSearchParams({ year: scope.year, column: scope.column })
    const params = new URLSearchParams(archive)
    params.set('kind', filter.value)
    params.set('search', query.value.trim())
    params.set('limit', pageSize + 1)
    const readPage = (number) => {
      params.set('offset', (number - 1) * pageSize)
      return api(`/media?${params}`)
    }
    let number = galleryTarget
    galleryLoading.value = true
    try {
      const [media, types] = await Promise.all([
        readPage(number),
        updateCounts ? api(`/media/counts?${archive}`) : null,
      ])
      if (request !== pageVersion) return
      let rows = media
      if (!rows.length && number > 1) {
        number = 1
        rows = await readPage(number)
        if (request !== pageVersion) return
      }
      galleryPage.value = galleryTarget = number
      galleryHasNext.value = rows.length > pageSize
      galleryItems.value = rows.slice(0, pageSize)
      if (types) kindCounts.value = types
    } catch (error) {
      if (request === pageVersion) {
        galleryTarget = galleryPage.value
        throw error
      }
    } finally {
      if (request === pageVersion) galleryLoading.value = false
    }
  }

  async function refresh({ append = false, clear = false, updateCounts = true } = {}) {
    if (!user.value) return
    const request = ++pageVersion
    const scope = { view: page.value, year: year.value, column: column.value, tab: adminTab.value }
    const offset = append ? mediaOffset.value : 0
    const pageQuery = new URLSearchParams({ limit: mediaPageSize + 1, offset })
    const yearQuery = new URLSearchParams({ year: scope.year })
    if (clear) {
      data.value.media = []
      totals.value = {}; kindCounts.value = {}; mediaHasMore.value = false
    }
    if (scope.view === 'wall') return refreshGallery(request, scope, updateCounts)
    try {
      let media = null, users = null, sizes = null, approvedCohorts = null
      if (scope.view === 'years') {
        [approvedCohorts, sizes] = await Promise.all([
          api('/archive/years'), api('/media/counts'), reloadHomeCovers(),
        ])
      }
      if (scope.view === 'columns') sizes = await api(`/media/counts?${yearQuery}`)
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
      if (approvedCohorts) archiveYears.value = approvedCohorts.years
      if (users) data.value.users = users
    } catch (error) {
      if (request === pageVersion) throw error
    }
  }

  async function refreshStats() {
    try {
      const stats = await api('/stats', { signal: bootstrapController.signal })
      registered.value = stats.registered
    } catch { /* Keep the last count while the endpoint is unavailable. */ }
  }

  async function syncView() {
    if (refreshing.value || !user.value) return
    refreshing.value = true
    const session = sessionVersion
    try {
      const account = await api('/auth/me')
      if (session !== sessionVersion) return
      if (account.id !== user.value?.id || account.role !== user.value?.role
          || account.must_change_password !== user.value?.must_change_password) {
        enter(account)
        return
      }
      user.value = account
      await Promise.all([refresh(), refreshStats(), selected.value ? reloadComments(selected.value.id) : null])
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
      // Several entries can change in one scope during the same batch.
      const key = event.type === 'community' ? event.id : event.type + ':' + (event.subject || '')
      pendingEvents.set(key, event)
      if (!eventTimer) eventTimer = setTimeout(async () => {
        eventTimer = null
        const events = [...pendingEvents.values()]
        pendingEvents.clear()
        const resync = events.some(event => event.type === 'resync')
        const changes = events.filter(event => event.type === 'community')
        if (resync || changes.length) liveUpdate.value = { resync, changes }
        try {
          if (resync && !refreshing.value) await syncView()
          else {
            if (page.value === 'years' && (resync || events.some(event => event.type === 'home-covers'))) {
              await reloadHomeCovers()
            }
            if (page.value === 'years' && events.some(event => event.type === 'archive-years')) await refresh()
            else if (events.some(event => event.type === 'media') && !refreshing.value) await refresh()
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
    if (account.must_change_password) {
      page.value = 'password'
      passwordOpen.value = true
      return
    }
    year.value = account.year; column.value = account.column
    adminTab.value = 'users'; filter.value = 'image'; query.value = ''
    page.value = admin.value ? 'admin' : 'years'

    if (view?.page === 'admin' && admin.value) {
      if (['users', 'media', 'community', 'covers'].includes(view.adminTab)) adminTab.value = view.adminTab
    } else if (['years', 'chat'].includes(view?.page)) {
      page.value = view.page
    } else if (['columns', 'wall'].includes(view?.page) && registrationYears.value.includes(view.year)) {
      year.value = view.year
      page.value = 'columns'
      if (view.page === 'wall' && (roster(view.year).includes(view.column) || columnConfig.value.legacy.includes(view.column))) {
        column.value = view.column
        if (['image', 'video', 'audio'].includes(view.filter)) filter.value = view.filter
        if (typeof view.query === 'string') query.value = view.query.slice(0, 120)
        page.value = 'wall'
      }
    }

    void startMusic()
    connect()
  }

  watch([page, year, column, adminTab, filter, query], (next, previous) => {
    if (!user.value || page.value === 'password') return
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
      resetGallery()
      void refresh({ clear: true }).catch(fail)
    } else if (view === 'wall') {
      pageVersion++
      resetGallery()
      galleryLoading.value = true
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
      registrationYears.value = config.years; columnConfig.value = config.column_config; uploadLimits.value = config.upload_limits
      uploadBatchLimit.value = config.upload_batch_limit
      uploadExtensions.value = config.upload_extensions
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
  onMounted(() => {
    void bootstrap()
    void refreshStats()
    statsTimer = setInterval(refreshStats, 60_000)
  })

  async function login() {
    if (authBusy.value) return
    const name = form.value.name.trim()
    const mode = authMode.value
    const remember = mode === 'login' && rememberAccount.value
    if (!name || !form.value.password) return ElMessage.warning('请填写姓名和密码')
    authBusy.value = true
    try {
      if (mode === 'register') {
        if (!form.value.year) return ElMessage.warning('请选择您所属年纪')
        if (!form.value.column) return ElMessage.warning('请选择栏目')
        await api('/auth/register', { method: 'POST', body: form.value })
        void refreshStats()
        setAuthMode('login', name)
        ElMessage.success('注册成功，请等待管理员审核')
      } else {
        const account = await api(mode === 'admin' ? '/admin/login' : '/auth/login', {
          method: 'POST', body: { name, password: form.value.password },
        })
        if (remember) {
          try { localStorage.setItem(REMEMBERED_ACCOUNT_KEY, name) }
          catch { ElMessage.warning('浏览器阻止了账号记忆') }
        }
        form.value.password = ''; enter(account)
        authChannel?.postMessage(account.id)
      }
    } catch (error) { fail(error) } finally { authBusy.value = false }
  }
  async function logout() {
    if (uploadOpen.value) return ElMessage.warning('请先关闭上传窗口')
    try { await api('/auth/logout', { method: 'POST' }); resetSession(); authChannel?.postMessage(null) } catch (error) { fail(error) }
  }
  async function changePassword() {
    if (passwordBusy.value) return
    if (!passwordForm.value.current_password || passwordForm.value.new_password.trim().length < 6) {
      return ElMessage.warning('请输入当前密码，新密码至少 6 位')
    }
    passwordBusy.value = true
    try {
      await api('/auth/password', { method: 'POST', body: passwordForm.value })
      resetSession()
      authChannel?.postMessage(null)
      ElMessage.success('密码已更新，请重新登录')
    } catch (error) { fail(error) } finally { passwordBusy.value = false }
  }
  async function loadMore() {
    if (!mediaHasMore.value || refreshing.value) return
    refreshing.value = true
    try { await refresh({ append: true }) }
    catch (error) { fail(error) }
    finally { refreshing.value = false }
  }
  async function changeGalleryPage(direction) {
    if (galleryLoading.value || page.value !== 'wall') return false
    const current = galleryPage.value
    const next = current + direction
    if (next < 1 || (direction > 0 && !galleryHasNext.value)) return false
    galleryTarget = next
    try {
      await refresh({ updateCounts: false })
      return page.value === 'wall' && galleryPage.value !== current
    } catch (error) {
      fail(error)
      return false
    }
  }
  function resizeGallery(columns) {
    const next = Math.max(1, Math.min(10, columns))
    if (next === galleryColumns.value) return
    const firstVisible = (galleryPage.value - 1) * galleryPageSize.value
    galleryColumns.value = next
    if (page.value === 'wall') {
      galleryTarget = Math.floor(firstVisible / galleryPageSize.value) + 1
      void refresh().catch(fail)
    }
  }
  function uploaded() {
    void refresh().catch(fail)
  }
  function chooseYear(value) { year.value = value; page.value = 'columns' }
  function chooseColumn(value) { column.value = value; query.value = ''; filter.value = 'image'; page.value = 'wall' }
  function openMemberArchive() {
    const archive = memberArchive.value
    if (!archive) return
    chooseYear(archive.year)
    if (archive.column) chooseColumn(archive.column)
  }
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
    if (resumeAfterPreview && user.value) void startMusic()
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
    try { await ElMessageBox.confirm('删除这条评论？', '删除评论', { type: 'warning' }) }
    catch { return }
    try { await api(`/comments/${c.id}`, { method: 'DELETE' }); await reloadComments(c.media) }
    catch (error) { fail(error) }
  }
  async function audit(u, status) {
    try { await api(`/admin/users/${u.id}`, { method: 'PATCH', body: { status } }); await refresh(); ElMessage.success(status === 'pass' ? '已通过审核' : '已拒绝申请') }
    catch (error) { fail(error) }
  }

  async function updateMemberAccess(member, action) {
    const actions = {
      revoke: { question: '结束该成员在所有设备上的会话？', success: '已撤销所有会话' },
      disable: { question: '停用该成员账号并结束其所有会话？', success: '已停用登录' },
      enable: { question: '允许该成员重新登录？', success: '已恢复登录权限' },
      'reset-password': {
        question: '将该成员密码重置为 123456 并结束其所有会话？成员下次登录时必须修改密码。',
        success: '密码已重置，成员下次登录时须修改密码',
      },
    }
    try {
      await ElMessageBox.confirm(actions[action].question, member.name, { type: 'warning' })
    } catch { return }
    try {
      await api(`/admin/users/${member.id}/access`, { method: 'POST', body: { action } })
      await refresh()
      ElMessage.success(actions[action].success)
    } catch (error) { fail(error) }
  }
  const music = ref(false), muted = ref(false), autoplayBlocked = ref(false), musicError = ref(false)
  const musicStatus = computed(() => {
    if (musicError.value) return '播放失败，点击重试'
    if (!music.value) return '点击播放'
    return muted.value ? '已静音' : '正在播放 · 循环'
  })
  let audio = null, playbackId = 0, resumeAfterPreview = false
  function musicElement() {
    if (!audio) {
      audio = new Audio('/audio/guangbozhihua.mp3')
      audio.loop = true
      audio.preload = 'auto'
      audio.volume = 0.35
      audio.addEventListener('error', () => {
        if (!user.value) return
        music.value = false
        musicError.value = true
      })
    }
    audio.muted = muted.value
    return audio
  }
  function clearGestureRetry() {
    if (!autoplayBlocked.value) return
    autoplayBlocked.value = false
    document.removeEventListener('click', retryMusic, true)
    document.removeEventListener('keydown', retryMusic, true)
  }
  function retryMusic(event) {
    if (event.target.closest?.('.music-widget')) return
    clearGestureRetry()
    void startMusic()
  }
  async function startMusic() {
    if (!user.value) return
    const id = ++playbackId
    const player = musicElement()
    musicError.value = false
    if (player.error) player.load()
    try {
      await player.play()
      if (id !== playbackId) return
      music.value = true
      clearGestureRetry()
    } catch (error) {
      if (id !== playbackId) return
      music.value = false
      if (error.name === 'NotAllowedError') {
        if (!autoplayBlocked.value) {
          autoplayBlocked.value = true
          // Page controls can stop events before they bubble to the document.
          document.addEventListener('click', retryMusic, true)
          document.addEventListener('keydown', retryMusic, true)
        }
      } else if (error.name !== 'AbortError') {
        musicError.value = true
        clearGestureRetry()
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
    musicError.value = false
  }
  function toggleMusic() {
    if (audio && !audio.paused) pauseMusic()
    else void startMusic()
  }
  function mute() { muted.value = !muted.value; if (audio) audio.muted = muted.value }
  onUnmounted(() => {
    bootstrapController.abort()
    clearTimeout(bootstrapTimer)
    clearInterval(statsTimer)
    authChannel?.close()
    resetSession({ keepView: true })
  })
  return { data, user, page, authMode, admin, year, column, registrationYears, archiveYears, query, filter, selected, mediaUrl,
    uploadOpen, uploadLimits, uploadExtensions, uploadBatchLimit, uploaded, registered, authBusy, connectionError, bootstrap,
    rememberAccount, updateRememberedAccount, setAuthMode, passwordOpen, passwordBusy,
    passwordForm, changePassword, clearPasswordForm, updateMemberAccess,
    columnConfig, registrationColumns, columnChoices, historicColumns, memberArchive, liveUpdate, refreshing, syncView,
    counts, totals, kindCounts, mediaHasMore, loadMore, homeCovers,
    galleryColumns, galleryPage, galleryHasNext, galleryLoading, changeGalleryPage, resizeGallery,
    comment, reply, expanded, adminTab, form, items, selectedTypeLabel, galleryTitle, comments, pending, login, logout,
    chooseYear, chooseColumn, openMemberArchive, preview, closePreview, removeMedia,
    post, posting, deleteComment, audit, music, muted, musicStatus, toggleMusic, mute, mediaError }
}
