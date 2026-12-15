import { onUnmounted, watch } from 'vue'
import { api } from './api'

export function communityScope(params) {
  if (params.zone === 'media') return `media:${params.media_id}`
  if (params.zone === 'column') return `column:${params.year}:${params.column}`
  if (params.zone === 'selection') return `selection:${params.year}`
  return 'home'
}

export function compareEntries(a, b) {
  return a.rank - b.rank || b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id)
}

export function useCommunityFeed(params, update, { wantsKind, onChanges, onResync, onError }) {
  const controller = new AbortController()
  const scope = communityScope(params)
  const pending = new Set()
  const observed = new Set()
  let work = Promise.resolve()
  let needsResync = false, featured = false, timer

  function read(extra = {}) {
    const query = new URLSearchParams({ ...params, ...extra })
    return api(`/community?${query}`, { signal: controller.signal })
  }

  function getChanges(ids, includeFeatured = false) {
    const query = new URLSearchParams(params)
    for (const id of ids) query.append('id', id)
    if (includeFeatured) query.set('include_featured', 'true')
    return api(`/community/changes?${query}`, { signal: controller.signal })
  }

  function run(action) {
    work = work.then(() => {
      if (!controller.signal.aborted) return action()
    }).catch(error => {
      if (!controller.signal.aborted) onError(error.message)
    })
    return work
  }

  watch(update, batch => {
    if (!batch) return
    needsResync ||= batch.resync
    for (const change of batch.changes) {
      if (change.scope !== scope || (change.kinds && !change.kinds.some(wantsKind))) continue
      pending.add(change.subject)
      observed.add(change.subject)
      if (observed.size > 250) observed.delete(observed.values().next().value)
      featured ||= Boolean(change.featured)
    }
    if (timer || (!needsResync && !pending.size)) return
    timer = setTimeout(() => {
      timer = undefined
      void run(async () => {
        const ids = [...pending]
        const refresh = needsResync || ids.length > 32
        const includeFeatured = featured
        pending.clear()
        needsResync = featured = false
        if (refresh) await onResync()
        else if (ids.length) {
          try { onChanges(ids, await getChanges(ids, includeFeatured)) }
          catch { await onResync() }
        }
      })
    }, 500)
  })

  onUnmounted(() => {
    controller.abort()
    clearTimeout(timer)
  })
  function showCreated(entry) {
    void run(() => {
      if (!observed.has(entry.id)) onChanges([entry.id], { entries: [entry] })
    })
  }

  return { read, getChanges, run, showCreated, signal: controller.signal }
}
