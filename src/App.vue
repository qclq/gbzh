<script setup>
import {Picture, VideoCamera, Headset, Plus, ArrowRight, Search, Close, SwitchButton, Lock, User, FolderOpened, VideoPlay, VideoPause, Brush, ChatDotRound} from '@element-plus/icons-vue'
import {useArchive} from './useArchive'
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { communityScope } from './useCommunityFeed'
import { useSiteBack } from './useSiteBack'
import HomeCoverCarousel from './HomeCoverCarousel.vue'
import DanmakuChannel from './DanmakuChannel.vue'
import EmbeddedVideoPlayer from './EmbeddedVideoPlayer.vue'
import SiteHelp from './SiteHelp.vue'
import ThemeSettings from './ThemeSettings.vue'
import { ElTable, ElTableColumn, ElTag } from 'element-plus'
import 'element-plus/es/components/table/style/css'
import 'element-plus/es/components/tag/style/css'

const CommunityWall = defineAsyncComponent(() => import('./CommunityWall.vue'))
const AdminCommunity = defineAsyncComponent(() => import('./AdminCommunity.vue'))
const AdminHomeCovers = defineAsyncComponent(() => import('./AdminHomeCovers.vue'))
const ChatRoom = defineAsyncComponent(() => import('./ChatRoom.vue'))
const UploadDialog = defineAsyncComponent(() => import('./UploadDialog.vue'))

const { data, user, page, authMode, admin, year, column, registrationYears, archiveYears, query, filter, selected, mediaUrl,
  uploadOpen, uploadLimits, uploadBatchLimit, uploaded, registered, authBusy, connectionError, bootstrap,
  rememberAccount, updateRememberedAccount, setAuthMode, passwordOpen, passwordBusy,
  passwordForm, changePassword, clearPasswordForm, updateMemberAccess,
  columnConfig, registrationColumns, columnChoices, historicColumns, memberArchive, liveUpdate, refreshing, syncView,
  counts, totals, kindCounts, mediaHasMore, loadMore, homeCovers,
  galleryColumns, galleryPage, galleryHasNext, galleryLoading, changeGalleryPage, resizeGallery,
  comment, reply, expanded, adminTab, form, items, selectedTypeLabel, galleryTitle, comments, pending, login, logout,
  chooseYear, chooseColumn, openMemberArchive, preview, closePreview, removeMedia,
  post, posting, deleteComment, audit, music, muted, musicStatus, toggleMusic, mute, mediaError } = useArchive()

const community = ref(null), moderator = ref(null), previewPlayer = ref(null)
const themeOpen = ref(false)
const helpOpen = ref(false), help = ref(null), uploadDialog = ref(null)
let lastPreview = null
watch(selected, media => { if (media) lastPreview = media })
watch(() => user.value?.id, () => {
  lastPreview = null
  helpOpen.value = false
})

const navigationTrail = computed(() => {
  const view = page.value
  if (view === 'boot') return []
  const root = { page: view === 'login' || view === 'password' ? view : 'years', account: user.value?.id ?? null }
  const trail = [root]
  if (view === 'login' && authMode.value !== 'login') trail.push({ page: 'login', mode: authMode.value })
  if (view === 'columns' || view === 'wall') trail.push({ page: 'columns', year: year.value })
  if (view === 'wall') trail.push({ page: 'wall', year: year.value, column: column.value })
  if (view === 'chat' || view === 'admin') trail.push({ page: view })
  if (selected.value) trail.push({ dialog: 'preview', mediaId: selected.value.id })
  if (uploadOpen.value) trail.push({ dialog: 'upload' })
  if (passwordOpen.value && view !== 'password') trail.push({ dialog: 'password' })
  if (themeOpen.value) trail.push({ dialog: 'theme' })
  if (helpOpen.value) trail.push({ dialog: 'help' })
  return trail
})

function restoreNavigation(trail) {
  const view = trail.filter(item => item.page).at(-1)
  const dialogs = trail.filter(item => item.dialog)
  const previewId = dialogs.find(item => item.dialog === 'preview')?.mediaId
  if (selected.value && selected.value.id !== previewId) closePreview()
  if (view.page === 'login') {
    const mode = view.mode ?? 'login'
    if (authMode.value !== mode) setAuthMode(mode)
  } else if (view.page === 'wall') {
    if (page.value !== 'wall' || year.value !== view.year || column.value !== view.column) {
      chooseYear(view.year)
      chooseColumn(view.column)
    }
  } else if (view.page === 'columns') {
    chooseYear(view.year)
  } else if (view.page !== 'admin' || admin.value) {
    page.value = view.page
  }
  if (previewId && !selected.value && lastPreview?.id === previewId) void preview(lastPreview)
  if (view.page !== 'password') passwordOpen.value = dialogs.some(item => item.dialog === 'password')
  uploadOpen.value = dialogs.some(item => item.dialog === 'upload')
  themeOpen.value = dialogs.some(item => item.dialog === 'theme')
  helpOpen.value = dialogs.some(item => item.dialog === 'help')
}

useSiteBack(navigationTrail, restoreNavigation, () => !authBusy.value && !passwordBusy.value &&
  !uploadDialog.value?.active && !help.value?.sending && page.value !== 'password')

const galleryGrid = ref(null), galleryHeading = ref(null)
const mediaFilters = [
  { id: 'image', label: '照片', icon: Picture },
  { id: 'video', label: '视频', icon: VideoCamera },
  { id: 'audio', label: '音频', icon: Headset },
]
const mediaLabels = { image: '照片', video: '视频', audio: '音频' }

watch(galleryGrid, (grid, _, onCleanup) => {
  if (!grid) return
  const measure = () => {
    const gap = parseFloat(getComputedStyle(grid).columnGap)
    const minCardWidth = 92
    if (grid.clientWidth) resizeGallery(Math.floor((grid.clientWidth + gap) / (minCardWidth + gap)))
  }
  measure()
  const observer = new ResizeObserver(measure)
  observer.observe(grid)
  onCleanup(() => observer.disconnect())
}, { flush: 'post' })

async function turnGalleryPage(direction) {
  if (!await changeGalleryPage(direction)) return
  await nextTick()
  galleryHeading.value?.focus({ preventScroll: true })
  galleryHeading.value?.scrollIntoView({ block: 'start' })
}
const featuredYear = computed(() => memberArchive.value?.year ?? archiveYears.value?.[0])
const acknowledgements = [
  { year: 2025, label: '25读书时间 李陈皓' },
  { year: 2024, label: '24新闻纵天下 郭铖焘' },
  { year: 2024, label: '24英语沙龙 沈巧' },
  { year: 2025, label: '25读书时间 李雨虹' },
  { year: 2025, label: '25人物访谈 张洵' },
]
const visibleAcknowledgements = computed(() =>
  acknowledgements.filter(item => archiveYears.value?.includes(item.year)))
const communityParams = computed(() => {
  if (page.value === 'years') return { zone: 'home' }
  if (page.value === 'columns') return { zone: 'selection', year: year.value }
  if (page.value === 'wall') return { zone: 'column', year: year.value, column: column.value }
  return null
})
const activeScope = computed(() => communityParams.value ? communityScope(communityParams.value) : page.value)
const mediaParams = computed(() => selected.value ? { zone: 'media', media_id: selected.value.id } : null)
const pull = ref(0)
let gesture = null, lastRefresh = 0
async function refreshPage() {
  if (refreshing.value || Date.now() - lastRefresh < 900) return
  lastRefresh = Date.now()
  await Promise.all([syncView(), community.value?.refresh(true), moderator.value?.refresh()])
}

function pullStart(event) {
  if (event.touches.length !== 1 || selected.value || uploadOpen.value || window.scrollY > 0) return
  const target = event.target.closest('input, textarea, button, .media-wall, .community, .chat-room, .el-dialog')
  if (!target) gesture = { x: event.touches[0].clientX, y: event.touches[0].clientY }
}

function pullMove(event) {
  if (!gesture || event.touches.length !== 1 || window.scrollY > 0) return
  const dy = event.touches[0].clientY - gesture.y
  const dx = event.touches[0].clientX - gesture.x
  if (dy < 0 || Math.abs(dx) > dy) { gesture = null; pull.value = 0; return }
  pull.value = Math.min(96, dy)
}

function pullEnd() {
  if (pull.value >= 72) void refreshPage()
  cancelPull()
}

function cancelPull() {
  gesture = null
  pull.value = 0
}
</script>

<style scoped>
.registered-count {
  color: var(--ink-muted);
  font-size: 12px;
  white-space: nowrap;
}
.mobile-navigation {
  display: none;
}
@media (max-width: 760px) {
  .mobile-navigation {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 14px;
    padding: 3px 20px;
    border-bottom: 1px solid var(--border-default);
  }
  .mobile-navigation button {
    min-height: 38px;
  }
  .mobile-navigation [aria-current] {
    font-weight: 700;
  }
}
.remember-account {
  display: flex;
  align-items: center;
  gap: 8px;
  width: fit-content;
  min-height: 44px;
  margin: -8px 0 10px;
  font-size: 14px;
  cursor: pointer;
}
.remember-account input {
  width: 17px;
  height: 17px;
  margin: 0;
  accent-color: var(--el-color-primary);
}
.auth-footer {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  padding: 8px 0 0;
}
.auth-admin-link {
  min-height: 36px;
  font-size: 11px;
}
.member-footer {
  flex-wrap: wrap;
  align-items: center;
  column-gap: 20px;
}
.main-header-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.theme-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 44px;
  padding: 0 4px;
  white-space: nowrap;
}
.theme-trigger .el-icon {
  font-size: 15px;
}
@media (max-width: 420px) {
  .main-header-actions {
    gap: 4px;
  }
  .main-header-actions .theme-trigger {
    width: 44px;
    font-size: 0;
    gap: 0;
  }
}
.member-archive {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 14px;
  margin-block: 18px 20px;
  padding: 13px 16px;
  border: 1px solid var(--border-default);
  border-radius: 9px;
  background: var(--bg-panel);
  color: var(--ink-deep);
  text-align: left;
}
.member-archive:hover {
  border-color: var(--gold-bright);
  background: var(--gold-soft);
}
.member-archive-icon {
  width: 36px;
  height: 36px;
  flex: 0 0 36px;
  border-radius: 7px;
  background: var(--gold-soft);
  color: var(--gold-primary);
  border: 1px solid var(--border-default);
  font-size: 18px;
}
.member-archive-copy {
  display: grid;
  gap: 4px;
  flex: 1;
  min-width: 0;
  font-size: 14px;
  overflow-wrap: anywhere;
}
.member-archive-copy small {
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
}
</style>

<template>
 <ThemeSettings v-model="themeOpen" />
 <el-dialog v-model="passwordOpen" :title="page === 'password' ? '请修改重置后的密码' : '修改密码'"
    width="min(92vw, 420px)" :close-on-click-modal="!passwordBusy && page !== 'password'"
    :close-on-press-escape="!passwordBusy && page !== 'password'"
    :show-close="!passwordBusy && page !== 'password'" @closed="clearPasswordForm">
   <p v-if="page === 'password'">管理员已重置你的密码。设置新密码后，请重新登录。</p>
   <p v-else>密码更新后，所有设备都需要重新登录。</p>
   <el-form label-position="top" :disabled="passwordBusy" @submit.prevent="changePassword">
     <el-form-item label="当前密码">
       <el-input v-model="passwordForm.current_password" type="password" autocomplete="current-password" show-password/>
     </el-form-item>
     <el-form-item label="新密码">
       <el-input v-model="passwordForm.new_password" type="password" autocomplete="new-password" show-password maxlength="128"/>
     </el-form-item>
     <el-button type="primary" native-type="submit" :loading="passwordBusy">更新密码</el-button>
     <el-button v-if="page === 'password'" native-type="button" @click="logout">退出登录</el-button>
   </el-form>
 </el-dialog>
 <div v-if="page === 'password'" class="session-loading">请先修改密码</div>
 <div v-else-if="page==='boot'" class="session-loading">
  <template v-if="connectionError">
   <el-alert :title="connectionError" type="error" :closable="false" />
   <el-button @click="bootstrap()">重新连接</el-button>
  </template>
  <p v-else role="status">正在加载声影…</p>
 </div>
 <div v-else-if="page==='login'" class="auth-shell">
  <div class="auth-story"><div><div class="brand"><span class="brand-icon">声</span><div>声影<span>播音中心 · 影像纪念馆</span></div></div><p class="registered-count">注册人数 {{ registered ?? '…' }}</p></div><div class="auth-copy"><div class="eyebrow">OUR VOICES. OUR STORIES.</div><h1>有些声音，<br>值得被一直记得。</h1><p>从第一次试音，到最后一次说再见。<br>把我们的故事，留在这里。</p><img src="/art/studio.svg" alt="播音室插画"><span class="caption">每一帧，都是青春的回响。 / EST. 1999</span></div></div>
  <div class="auth-panel">
   <div class="auth-top">
    <span>播音中心内部成员空间</span>
    <button type="button" class="text-button theme-trigger" aria-haspopup="dialog" @click="themeOpen = true">
     <el-icon aria-hidden="true"><Brush /></el-icon> 页面主题
    </button>
   </div>
   <div class="auth-form"><div class="eyebrow">WELCOME BACK</div><h2>{{authMode==='register'?'让故事，有你的名字':authMode==='admin'?'管理我们的共同记忆':'好久不见，老朋友。'}}</h2><p>登录声影，重逢那些闪闪发光的日子。</p><el-form label-position="top" :disabled="authBusy" @submit.prevent="login()"><div class="form-row" v-if="authMode==='register'"><el-form-item label="所属年级"><el-select v-model="form.year" placeholder="请选择所属年级"><el-option v-for="y in registrationYears" :key="y" :value="y" :label="y+' 级'"/></el-select></el-form-item><el-form-item label="所属栏目"><el-select v-model="form.column" placeholder="请选择栏目"><el-option v-for="c in registrationColumns.filter(item=>item!=='总')" :key="c" :value="c"/></el-select></el-form-item></div><el-form-item :label="authMode==='admin'?'管理员账号':'姓名'"><el-input v-model="form.name" autocomplete="username" placeholder="请输入你的姓名 / 账号" size="large"/></el-form-item><el-form-item label="密码"><el-input v-model="form.password" type="password" :autocomplete="authMode==='register'?'new-password':'current-password'" show-password placeholder="请输入密码" size="large"/></el-form-item>
    <label v-if="authMode==='login'" class="remember-account">
      <input type="checkbox" :checked="rememberAccount" :disabled="authBusy"
        @change="updateRememberedAccount($event.target.checked)">
      记住该账号
    </label>
    <el-button native-type="submit" :loading="authBusy" type="primary" size="large" class="full">{{authMode==='register'?'提交注册申请':'进入声影'}} <el-icon><ArrowRight/></el-icon></el-button></el-form><button class="text-button auth-switch" :disabled="authBusy" @click="setAuthMode(authMode==='register'?'login':'register')">{{authMode==='register'?'已有账号？返回登录':'还没加入？注册成为成员 →'}}</button>
    <div class="demo-entry"><span>播音中心成员与校友的照片、节目视频和录音馆藏。</span><small>新成员注册后，需由管理员审核通过方可登录。</small></div>
   </div>
   <footer class="auth-footer">
    <SiteHelp ref="help" v-model="helpOpen" login-page />
    <button type="button" class="text-button auth-admin-link" :disabled="authBusy"
      @click="setAuthMode(authMode==='admin'?'login':'admin')">
      {{ authMode==='admin' ? '返回成员登录' : '管理员入口 ↗' }}
    </button>
   </footer>
  </div>
 </div>
 <div v-else class="app-shell">
  <aside class="sidebar"><div class="brand"><span class="brand-icon">声</span><div>声影<span>播音中心影像纪念馆</span></div></div><div class="nav-label">我们的记忆 / MEMORIES</div><button class="nav-item" :class="{active:!['admin', 'chat'].includes(page)}" @click="page='years'"><el-icon><FolderOpened/></el-icon> 影像纪念馆 <span>↗</span></button><button class="nav-item" :class="{active:page==='chat'}" @click="page='chat'"><el-icon><ChatDotRound/></el-icon> 聊天室</button><button v-if="admin" class="nav-item" :class="{active:page==='admin'}" @click="page='admin'"><el-icon><User/></el-icon> 管理工作台 <b>{{pending}}</b></button><div class="side-note"><p>让声音有迹可循，<br>让青春有处安放。</p><div class="line-art" aria-hidden="true"><i v-for="(height,index) in [8,16,11,22,13,27,19,12,24,15,9,18]" :key="index" :style="{height:height+'px'}"></i></div><small>始于 1999，故事仍在继续</small></div><div class="sidebar-bottom"><div class="avatar">{{user.name.slice(-2)}}</div><div><strong>{{user.name}}</strong><small>{{admin?'管理员':'播音中心 · 成员'}}</small></div><button v-if="!admin" class="icon-button" @click="passwordOpen=true" aria-label="修改密码" title="修改密码"><el-icon><Lock/></el-icon></button><button class="icon-button" @click="logout" aria-label="退出登录"><el-icon><SwitchButton/></el-icon></button></div></aside>
  <nav class="mobile-navigation" aria-label="站点导航">
   <button type="button" class="text-button" :aria-current="!['admin', 'chat'].includes(page) ? 'page' : undefined" @click="page='years'">影像纪念馆</button>
   <button type="button" class="text-button" :aria-current="page==='chat' ? 'page' : undefined" @click="page='chat'">聊天室</button>
   <button v-if="admin" type="button" class="text-button" :aria-current="page==='admin' ? 'page' : undefined" @click="page='admin'">管理工作台</button>
  </nav>
  <main @touchstart.passive="pullStart" @touchmove.passive="pullMove" @touchend.passive="pullEnd" @touchcancel="cancelPull">
   <header>
    <div class="breadcrumb"><span @click="page='years'">影像纪念馆</span><template v-if="page==='columns'||page==='wall'"> <i>/</i> <span @click="page='columns'">{{year}} 级</span></template><template v-if="page==='wall'"><i>/</i><b>{{column==='总'?'年级总览':column}}</b></template><template v-if="page==='admin'"><i>/</i>管理工作台</template><template v-if="page==='chat'"><i>/</i><b>聊天室</b></template></div>
    <div class="main-header-actions">
     <button type="button" class="text-button theme-trigger" aria-haspopup="dialog" @click="themeOpen = true">
      <el-icon aria-hidden="true"><Brush /></el-icon> 页面主题
     </button>
     <div class="header-right">
      <div class="header-status">
       <span class="header-motto"><span class="live-dot" aria-hidden="true"></span>青春永不散场</span>
       <span v-if="registered !== null" class="registered-count">注册人数 {{ registered }}</span>
      </div>
      <el-button text :loading="refreshing" @click="refreshPage">刷新页面数据</el-button>
     </div>
    </div>
   </header>
  <div v-if="pull || refreshing" class="refresh-status" role="status">{{ refreshing ? "正在刷新…" : pull >= 72 ? "松开刷新" : "下拉刷新" }}</div>
  <div class="content">
   <ChatRoom v-if="page === 'chat'" :key="user.id" :user-id="user.id" :admin="admin" />
   <template v-else>
   <component :is="communityParams ? DanmakuChannel : 'div'" :key="activeScope"
     v-bind="communityParams ? { params: communityParams, update: liveUpdate, admin } : {}">
   <section class="page-heading"><div><div class="eyebrow">{{page==='years'?'THE YEARS WE SHARED':page==='columns'?'FIND YOUR FREQUENCY':page==='admin'?'MEMORY KEEPERS':'THE MEMORY COLLECTION'}}</div><h1>{{page==='years'?'每一届，都有自己的回响。':page==='columns'?year+' 级，找到我们的频道。':page==='admin'?'共同记忆，用心守护。':'那年，我们在播音中心。'}}</h1><p>{{page==='years'?'选择年级，打开对应的纪念册。':page==='columns'?'选择栏目，重逢熟悉的声音。':page==='admin'?'审核新成员，整理旧时光。':'那些关于热爱、陪伴与成长的瞬间，都在这里。'}}</p></div><el-button v-if="page==='wall'" type="primary" size="large" :icon="Plus" @click="uploadOpen=true">上传我们的回忆</el-button></section>
   </component>
   <button v-if="page === 'years' && memberArchive" type="button" class="member-archive" @click="openMemberArchive">
     <el-icon class="member-archive-icon" aria-hidden="true"><FolderOpened /></el-icon>
     <span class="member-archive-copy">
       <strong>回到属于你的那段时光</strong>
       <small>{{ memberArchive.year }} 级<span v-if="memberArchive.column"> · {{ memberArchive.column === '总' ? '年级总览' : memberArchive.column }}</span></small>
     </span>
     <el-icon aria-hidden="true"><ArrowRight /></el-icon>
   </button>
   <section v-if="page === 'years' && visibleAcknowledgements.length" class="acknowledgements">
     <h3>特别鸣谢</h3>
     <ul><li v-for="item in visibleAcknowledgements" :key="item.label">{{ item.label }}</li></ul>
   </section>
   <div :class="{ 'community-layout': communityParams }">
   <CommunityWall v-if="communityParams" :key="activeScope" ref="community" :params="communityParams" :archive-years="archiveYears" :update="liveUpdate" :admin="admin" />
   <div class="archive-content">
   <template v-if="page === 'years'">
    <div v-if="featuredYear" class="year-feature" @click="chooseYear(featuredYear)">
     <div>
      <span class="tag">重逢记忆 · 时光馆藏</span>
      <h2>{{ featuredYear }}<br><span>声音相遇的那一年</span></h2>
      <p>推开播音室的门，故事从这里开始。</p>
      <el-button round>翻开这本纪念册 →</el-button>
     </div>
     <HomeCoverCarousel :selection="homeCovers" />
    </div>
    <div class="section-title"><h3>时光索引</h3></div>
    <div v-if="archiveYears?.length" class="year-grid"><button v-for="y in archiveYears" :key="y" @click="chooseYear(y)"><strong>{{y}}</strong><span>级 <i>↗</i></span><small>{{totals[y] || 0}} 份记忆</small></button></div>
    <el-empty v-else-if="archiveYears" description="暂无已通过审核的成员" />
   </template>
   <template v-if="page==='columns'"><div class="section-title"><h3>选择一个栏目</h3><el-button text @click="page='years'">← 重新选择年级</el-button></div><div class="column-grid"><button v-for="(c,i) in columnChoices" :key="c" @click="chooseColumn(c)"><span class="column-number">{{String(i+1).padStart(2,'0')}} /</span><h2>{{c==='总'?'年级总览':c}}</h2><p>{{totals[c] || 0}} 份记忆 <span>{{ historicColumns.includes(c) ? "历史归档" : "进入频道" }} ↗</span></p></button></div></template>
   <template v-if="page === 'wall'">
    <div class="collection-banner">
     <div>
      <span class="tag">{{ year }} 级 · {{ column === '总' ? '年级总览' : column }}</span>
      <h2>青春有声，记忆有影。</h2>
      <p>把转瞬即逝的日常，变成来日方长的珍藏。</p>
      <div class="collection-meta"><span>我们一起，记录了 {{ counts }} 个瞬间</span></div>
     </div>
     <div class="banner-art"><span>ON AIR</span><div>1999<span>—</span>{{ year }}</div><small>THE VOICES STAY. THE STORIES GO ON.</small></div>
    </div>
    <div class="toolbar">
     <nav class="filters" aria-label="媒体分类">
      <button v-for="f in mediaFilters" :key="f.id" type="button" :class="{ selected: filter === f.id }"
       :aria-current="filter === f.id ? 'page' : undefined" @click="filter = f.id">
       <el-icon><component :is="f.icon" /></el-icon>{{ f.label }} <span>{{ kindCounts[f.id] || 0 }}</span>
      </button>
     </nav>
     <el-input v-model="query" placeholder="寻找某个瞬间…" aria-label="搜索素材" maxlength="120"
      :prefix-icon="Search" clearable class="search" />
    </div>
    <div class="section-title">
     <h3 ref="galleryHeading" class="gallery-heading" tabindex="-1">
      {{ galleryTitle }} <span v-if="items.length"> / 本页 {{ items.length }} 个瞬间</span>
     </h3>
    </div>
    <div ref="galleryGrid" class="media-wall" :style="{ '--gallery-columns': galleryColumns }" :aria-busy="galleryLoading">
     <button v-for="m in items" :key="m.id" type="button" class="memory-card" @click="preview(m)">
      <div class="memory-image">
       <img v-if="m.url" :src="m.url" alt="" loading="lazy" decoding="async">
       <div v-else class="media-placeholder" aria-hidden="true">
        <el-icon><component :is="m.type === 'video' ? VideoCamera : m.type === 'audio' ? Headset : Picture" /></el-icon>
       </div>
       <span class="media-type">{{ mediaLabels[m.type] }}</span>
       <span class="photo-author" :title="m.name">{{ m.name }}</span>
      </div>
      <div class="card-caption">
       <h4 :title="m.title">{{ m.title }}</h4>
       <small>{{ m.date }}</small>
      </div>
     </button>
     <p v-if="!items.length" class="empty-category" role="status">
      {{ galleryLoading ? '正在加载素材…' : query.trim() ? '没有找到相关' + selectedTypeLabel : '暂无' + selectedTypeLabel }}
     </p>
    </div>
    <nav v-if="galleryPage > 1 || galleryHasNext" class="gallery-pagination" aria-label="素材分页">
     <el-button :disabled="galleryPage === 1 || galleryLoading" @click="turnGalleryPage(-1)">上一页</el-button>
     <span role="status">第 {{ galleryPage }} 页</span>
     <el-button :disabled="!galleryHasNext || galleryLoading" @click="turnGalleryPage(1)">下一页</el-button>
    </nav>
    <div class="wall-footer"><span>✳ 每一个平凡瞬间，都值得被珍藏。</span><span>COLLECT MOMENTS, KEEP MEMORIES.</span></div>
   </template>
   <template v-if="page==='admin'">
     <div class="admin-tabs">
       <el-button :type="adminTab==='users'?'primary':'default'" @click="adminTab='users'">成员审核 · {{pending}} 待处理</el-button>
       <el-button :type="adminTab==='media'?'primary':'default'" @click="adminTab='media'">全部媒体</el-button>
       <el-button :type="adminTab==='community'?'primary':'default'" @click="adminTab='community'">内容管理</el-button>
       <el-button :type="adminTab==='covers'?'primary':'default'" @click="adminTab='covers'">首页封面</el-button>
     </div>
     <el-table v-if="adminTab==='users'" :data="data.users"><el-table-column prop="name" label="姓名"/><el-table-column prop="year" label="年级"/><el-table-column prop="column" label="栏目"/><el-table-column label="状态"><template #default="{row}"><el-tag :type="row.status==='pass'?'success':row.status==='pending'?'warning':'danger'">{{{pass:'已通过',pending:'待审核',rejected:'登录受限'}[row.status]}}</el-tag>
      <el-tag v-if="row.must_change_password" type="warning">待改密</el-tag>
    </template></el-table-column><el-table-column label="操作" width="290"><template #default="{row}">
      <template v-if="row.status==='pending'">
        <el-button text type="primary" @click="audit(row,'pass')">通过</el-button>
        <el-button text type="danger" @click="audit(row,'rejected')">拒绝</el-button>
      </template>
      <template v-else-if="row.status==='pass'">
        <el-button text @click="updateMemberAccess(row,'revoke')">撤销会话</el-button>
        <el-button text type="danger" @click="updateMemberAccess(row,'disable')">停用登录</el-button>
      </template>
      <el-button v-else text type="primary" @click="updateMemberAccess(row,'enable')">允许登录</el-button>
      <el-button text type="danger" @click="updateMemberAccess(row,'reset-password')">重置密码</el-button>
    </template></el-table-column></el-table><el-table v-else-if="adminTab==='media'" :data="data.media"><el-table-column prop="title" label="影像名称"/><el-table-column prop="name" label="上传人"/><el-table-column prop="year" label="年级"/><el-table-column label="操作"><template #default="{row}"><el-button text @click="preview(row)">预览</el-button><el-button text type="danger" @click="removeMedia(row)">删除</el-button></template></el-table-column></el-table>
     <el-button v-if="adminTab==='media' && mediaHasMore" :loading="refreshing" @click="loadMore">加载更多</el-button>
     <AdminCommunity v-if="adminTab==='community'" ref="moderator" :years="registrationYears" :column-config="columnConfig" />
     <AdminHomeCovers v-if="adminTab==='covers'" />
   </template>
   </div>
   </div>
   </template>
  </div>
  <footer class="member-footer">
   <span>声影 © {{registrationYears[0]}} · 播音中心</span>
   <SiteHelp ref="help" v-model="helpOpen" :username="user.name" />
   <span>把我们的故事，留在这里。</span>
  </footer>
  </main>
  <div class="music-widget">
   <button type="button" class="music-disc" @click="toggleMusic" :aria-label="music ? '暂停背景音乐' : '播放背景音乐'">
    <el-icon><component :is="music ? VideoPause : VideoPlay" /></el-icon>
   </button>
   <div><strong>广播之花</strong><small aria-live="polite">{{ musicStatus }}</small></div>
   <button type="button" class="text-button" @click="mute">{{ muted ? '取消静音' : '静音' }}</button>
  </div>
 </div>
 <UploadDialog v-if="uploadOpen && user" ref="uploadDialog" v-model="uploadOpen" :year="year" :column="column"
   :limits="uploadLimits" :batch-limit="uploadBatchLimit" @uploaded="uploaded" />
 <el-dialog :model-value="!!selected" @close="closePreview" width="min(1050px, 95vw)" class="preview-dialog" :show-close="false"><template v-if="selected"><div class="preview-layout"><DanmakuChannel :key="selected.id" :params="mediaParams" :update="liveUpdate" :admin="admin" :media-type="selected.type" :player="previewPlayer" media>
  <button class="preview-close" @click="closePreview" aria-label="关闭预览"><el-icon><Close/></el-icon></button>
  <img v-if="selected.type==='image'" :src="selected.mime === 'image/gif' ? mediaUrl : selected.url || mediaUrl"
    :alt="selected.title" decoding="async" @error="mediaError">
  <EmbeddedVideoPlayer v-else-if="selected.type==='video'" :src="mediaUrl" :poster="selected.url || undefined"
    :title="selected.title" :playback="selected.playback" :hls-url="selected.hls_url" @player="previewPlayer = $event" />
  <div v-else class="audio-preview"><el-icon><Headset/></el-icon><h2>{{selected.title}}</h2><audio ref="previewPlayer" :src="mediaUrl" preload="metadata" controls @error="mediaError"/></div>
</DanmakuChannel><div class="comment-panel"><span class="eyebrow">A MOMENT TO REMEMBER</span><h2>{{selected.title}}</h2><p>{{selected.name}} · {{selected.date}}</p><div class="preview-actions"><a :href="selected.download_url" :download="selected.filename">↓ 下载原文件</a><el-button v-if="admin||selected.owner===user?.id" text type="danger" @click="removeMedia(selected)">删除</el-button></div><h4>记忆留言 · {{comments.filter(c=>!c.deleted).length}}</h4><div class="comment-list"><p v-if="!comments.length" class="muted">写下第一句留言，让记忆有回响。</p><article v-for="c in comments.filter(c=>!c.parent)" :key="c.id"><strong>{{c.name}}</strong><p>{{c.text}}</p><div><button class="text-button" @click="reply=c">回复</button><button v-if="!c.deleted && (admin || c.user === user?.id)" class="text-button" @click="deleteComment(c)">删除</button><button v-if="comments.some(x=>x.parent===c.id)" class="text-button" @click="expanded[c.id]=!expanded[c.id]">{{expanded[c.id]?'收起':'展开'}}回复</button></div><div v-if="expanded[c.id]" class="replies"><article v-for="r in comments.filter(x=>x.parent===c.id)" :key="r.id"><strong>{{r.name}}</strong><p>{{r.text}}</p><button v-if="!r.deleted && (admin || r.user === user?.id)" class="text-button" @click="deleteComment(r)">删除</button></article></div></article></div><div class="comment-compose"><small v-if="reply">回复 {{reply.name || '已删除的评论'}} <button class="text-button" @click="reply=null">取消</button></small><el-input v-model="comment" type="textarea" :rows="3" maxlength="500" placeholder="那时候的你，还记得吗？"/><el-button type="primary" :loading="posting" @click="post" :disabled="!comment.trim()">留下这句话 ↗</el-button></div></div></div></template></el-dialog>
</template>
