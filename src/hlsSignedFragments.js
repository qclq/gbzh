function expiresSoon(url) {
  const date = url.searchParams.get('X-Amz-Date')
  const lifetime = Number(url.searchParams.get('X-Amz-Expires'))
  const parts = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(date ?? '')
  if (!parts || !lifetime) return false
  const [year, month, day, hour, minute, second] = parts.slice(1).map(Number)
  return Date.UTC(year, month - 1, day, hour, minute, second) + lifetime * 1000 <= Date.now() + 60_000
}

export function signedFragmentLoader(Loader) {
  const refreshed = new Map()

  return class SignedFragmentLoader {
    constructor(config) {
      this.config = config
      this.loader = new Loader(config)
    }

    get stats() { return this.loader.stats }
    get context() { return this.loader.context }
    getCacheAge() { return this.loader.getCacheAge?.() ?? null }
    getResponseHeader(name) { return this.loader.getResponseHeader?.(name) ?? null }

    abort() {
      this.pending?.abort()
      if (this.context) this.loader.abort()
      const abortBeforeLoad = this.abortBeforeLoad
      this.abortBeforeLoad = null
      abortBeforeLoad?.()
    }

    destroy() {
      this.pending?.abort()
      this.loader.destroy()
      this.abortBeforeLoad = null
    }

    async renew(playlist, original) {
      const controller = this.pending = new AbortController()
      const timeout = setTimeout(() => controller.abort(), 5000)
      try {
        const response = await fetch(playlist, { signal: controller.signal, cache: 'no-store' })
        if (!response.ok) return null
        const lines = (await response.text()).split(/\r?\n/)
        const uri = lines.find(line => line && !line.startsWith('#'))
        if (!uri) return null
        const url = new URL(uri, playlist)
        // An updated recording can have different byte ranges. Only retry the same object.
        if (url.origin !== original.origin || url.pathname !== original.pathname ||
            !url.searchParams.has('X-Amz-Signature') || expiresSoon(url) || url.href === original.href) return null
        refreshed.set(original.origin + original.pathname, url)
        return url
      } catch {
        return null
      } finally {
        clearTimeout(timeout)
        this.pending = null
      }
    }

    async load(context, config, callbacks) {
      const original = new URL(context.url, location.href)
      const playlist = new URL(context.frag.baseurl, location.href)
      if (playlist.origin !== location.origin || !original.searchParams.has('X-Amz-Signature')) {
        this.loader.load(context, config, callbacks)
        return
      }

      const object = original.origin + original.pathname
      let url = refreshed.get(object) ?? original
      let renewed = false
      this.abortBeforeLoad = () => callbacks.onAbort?.(this.stats, context, null)
      if (expiresSoon(url)) {
        renewed = true
        url = await this.renew(playlist, url) ?? url
        if (!this.abortBeforeLoad) return
      }
      this.abortBeforeLoad = null

      this.loader.load({ ...context, url: url.href }, config, {
        ...callbacks,
        onError: async (error, failedContext, networkDetails, stats) => {
          if (!renewed && [401, 403, 410].includes(error.code)) {
            const previous = this.loader
            const replacement = await this.renew(playlist, url)
            if (!previous.context) return
            if (replacement) {
              previous.destroy()
              this.loader = new Loader(this.config)
              this.stats.retry = stats.retry
              context.frag.stats = this.stats
              if (context.part) context.part.stats = this.stats
              this.loader.load({ ...context, url: replacement.href }, config, callbacks)
              return
            }
          }
          callbacks.onError(error, failedContext, networkDetails, stats)
        },
      })
    }
  }
}
