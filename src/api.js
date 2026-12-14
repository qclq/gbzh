export async function api(path, options = {}) {
  const headers = { 'X-Requested-With': 'Shengying', ...options.headers }
  if (options.body && !(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(options.body)
  }
  let response
  try { response = await fetch(`/api${path}`, { ...options, headers, credentials: 'same-origin' }) }
  catch { throw new Error('无法连接服务器，请检查网络后重试') }
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    const message = Array.isArray(body.detail) ? body.detail.map(item => `${item.loc.at(-1)}：${item.msg}`).join('；') : body.detail
    const error = new Error(message || `请求失败（${response.status}）`)
    error.status = response.status
    throw error
  }
  return body
}

export async function uploadMedia(file, metadata, onProgress, onTask) {
  const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
  const sha256 = Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2, '0')).join('')
  const task = await api('/uploads', { method: 'POST', body: { ...metadata, filename: file.name, size: file.size, sha256 } })
  onTask(task.id)
  if (task.completed_media) {
    onProgress(100)
    return api(`/uploads/${task.id}/complete`, { method: 'POST' })
  }
  const received = new Set(task.received)
  onProgress(Math.round(received.size / task.parts * 95))
  for (let part = 0; part < task.parts; part++) {
    if (received.has(part)) continue
    for (let attempt = 0; ; attempt++) {
      const form = new FormData()
      form.append('file', file.slice(part * task.chunk_size, (part + 1) * task.chunk_size), 'chunk')
      try { await api(`/uploads/${task.id}/parts/${part}`, { method: 'PUT', body: form }); break }
      catch (error) {
        if (attempt >= 2 || (error.status && error.status < 500)) throw error
        await new Promise(resolve => setTimeout(resolve, 500 * (attempt + 1)))
      }
    }
    received.add(part)
    onProgress(Math.round(received.size / task.parts * 95))
  }
  const media = await api(`/uploads/${task.id}/complete`, { method: 'POST' })
  onProgress(100)
  return media
}
