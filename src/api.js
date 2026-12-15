let sessionUser = null
const sessionCookiePaths = new Set(['/auth/me', '/auth/login', '/admin/login', '/auth/logout', '/auth/password'])

export function bindSession(userId) {
  sessionUser = userId
}

export async function api(path, options = {}) {
  const headers = { 'X-Requested-With': 'Shengying', ...options.headers }
  if (sessionUser && !['/auth/me', '/auth/login', '/auth/register', '/admin/login'].includes(path)) {
    headers['X-Session-User'] = sessionUser
  }
  let { body } = options
  if (body && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(body)
  }
  let response
  try {
    const send = () => fetch(`/api${path}`, { ...options, body, headers, credentials: 'same-origin' })
    // Serialize cookie-changing requests across tabs so an older response cannot clear a new login.
    response = sessionCookiePaths.has(path) && navigator.locks
      ? await navigator.locks.request('shengying-session-cookie', { signal: options.signal }, send)
      : await send()
  }
  catch (error) {
    if (error.name === 'AbortError') throw error
    throw new Error('无法连接服务器，请检查网络后重试')
  }
  const result = await response.json().catch(() => ({}))
  if (!response.ok) {
    const message = Array.isArray(result.detail)
      ? result.detail.map(item => `${item.loc.at(-1)}：${item.msg}`).join('；')
      : result.detail
    const error = new Error(message || `请求失败（${response.status}）`)
    error.status = response.status
    error.retryAfter = Number(response.headers.get('Retry-After')) || 0
    throw error
  }
  return result
}

const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

export async function uploadMedia(file, metadata, { signal, onProgress, onTask, onStage }) {
  const [{ sha256 }, { bytesToHex }] = await Promise.all([
    import('@noble/hashes/sha2.js'), import('@noble/hashes/utils.js'),
  ])
  const digest = sha256.create()
  const hashBlockSize = 5 * 1024 ** 2
  onStage('校验文件')
  for (let offset = 0; offset < file.size; offset += hashBlockSize) {
    signal.throwIfAborted()
    digest.update(new Uint8Array(await file.slice(offset, offset + hashBlockSize).arrayBuffer()))
    onProgress(Math.floor(5 * Math.min(1, (offset + hashBlockSize) / file.size)))
  }

  signal.throwIfAborted()
  const task = await api('/uploads', {
    method: 'POST', body: { ...metadata, filename: file.name, size: file.size, sha256: bytesToHex(digest.digest()) },
  })
  onTask(task.id)
  signal.throwIfAborted()
  const url = `/uploads/${task.id}`
  if (!task.completed_media && !['queued', 'processing'].includes(task.status)) {
    onStage('正在上传')
    const received = new Set(task.received)
    const showProgress = () => onProgress(Math.floor(5 + received.size / task.parts * 90))
    showProgress()
    for (let part = 0; part < task.parts; part++) {
      signal.throwIfAborted()
      if (received.has(part)) continue
      const chunk = file.slice(part * task.chunk_size, (part + 1) * task.chunk_size)
      const checksum = bytesToHex(sha256(new Uint8Array(await chunk.arrayBuffer())))
      const form = new FormData()
      form.append('file', chunk, 'chunk')
      for (let attempt = 0; ; attempt++) {
        signal.throwIfAborted()
        try {
          await api(`${url}/parts/${part}`, {
            method: 'PUT', body: form, signal, headers: { 'X-Part-SHA256': checksum },
          })
          break
        } catch (error) {
          if (signal.aborted || attempt >= 2 || (error.status && error.status < 500 && error.status !== 429)) throw error
          await wait(Math.max(error.retryAfter * 1000, 500 * (attempt + 1)))
        }
      }
      received.add(part)
      showProgress()
    }
  }

  onStage('等待文件处理')
  onProgress(95)
  let media = ['queued', 'processing'].includes(task.status)
    ? task : await api(`${url}/complete`, { method: 'POST', signal })
  while (['queued', 'processing'].includes(media.status)) {
    onStage(media.status === 'processing' ? '正在处理文件' : '等待文件处理')
    await wait(1400)
    signal.throwIfAborted()
    media = await api(url, { signal })
    if (media.status === 'failed') throw new Error(media.error)
    if (media.completed_media) media = await api(`${url}/complete`, { method: 'POST', signal })
  }
  onProgress(100)
  return media
}
