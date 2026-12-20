const storageKey = 'gbzh:page-theme'
const hexColor = /^#[0-9a-f]{6}$/i

export const defaultColors = { accent: '#856229', background: '#f6f1e7' }

export function normalizeTheme(value) {
  if (typeof value?.accent !== 'string' || typeof value?.background !== 'string'
    || !hexColor.test(value.accent) || !hexColor.test(value.background)) return null
  return { accent: value.accent.toLowerCase(), background: value.background.toLowerCase() }
}

let savedTheme = null
try {
  savedTheme = normalizeTheme(JSON.parse(localStorage.getItem(storageKey)))
} catch { /* Use the default when browser storage is unavailable. */ }

export function getSavedTheme() {
  return savedTheme
}

export function applyTheme(theme = savedTheme) {
  const root = document.documentElement
  root.toggleAttribute('data-custom-theme', Boolean(theme))
  if (theme) {
    root.style.setProperty('--theme-accent', theme.accent)
    root.style.setProperty('--theme-background', theme.background)
  } else {
    root.style.removeProperty('--theme-accent')
    root.style.removeProperty('--theme-background')
  }
}

export function saveTheme(theme) {
  if (theme) localStorage.setItem(storageKey, JSON.stringify(theme))
  else localStorage.removeItem(storageKey)
  savedTheme = theme
  applyTheme()
}
