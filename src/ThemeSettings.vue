<script setup>
import { computed, ref, watch } from 'vue'
import { applyTheme, defaultColors, getSavedTheme, normalizeTheme, saveTheme } from './theme'

const open = defineModel({ type: Boolean, required: true })
const presets = [
  { label: '默认宣纸', theme: null },
  { label: '晴空蓝', theme: { accent: '#3065a0', background: '#6fabe0' } },
  { label: '松林绿', theme: { accent: '#326950', background: '#77af91' } },
  { label: '暮霞紫', theme: { accent: '#79558d', background: '#bb95cd' } },
]
const fields = [
  { key: 'accent', label: '强调色' },
  { key: 'background', label: '页面底色' },
]
const draft = ref(null)
const error = ref('')
const colors = computed(() => draft.value ?? defaultColors)

watch(open, (visible) => {
  if (visible) {
    draft.value = getSavedTheme()
    error.value = ''
  } else {
    applyTheme()
  }
})

function matches(theme) {
  if (!theme || !draft.value) return theme === draft.value
  return theme.accent === draft.value.accent && theme.background === draft.value.background
}

function preview(theme) {
  draft.value = theme
  applyTheme(theme)
}

function updateColor(key, value) {
  const theme = normalizeTheme({ ...colors.value, [key]: value })
  if (theme) preview(theme)
}

function save() {
  try {
    saveTheme(draft.value)
    open.value = false
  } catch {
    error.value = '浏览器无法保存主题。请允许此网站使用本地存储后重试。'
  }
}
</script>

<template>
  <el-dialog v-model="open" title="页面主题" width="min(92vw, 460px)" append-to-body>
    <div class="theme-settings">
      <p>修改时可即时预览。保存后，此浏览器会记住你的配色。</p>
      <fieldset>
        <legend>预设主题</legend>
        <div class="theme-presets">
          <button v-for="{ label, theme } in presets" :key="label" type="button"
            :aria-pressed="matches(theme)" @click="preview(theme)">
            <span class="theme-swatch" :style="{ backgroundColor: (theme ?? defaultColors).accent }"
              aria-hidden="true" />
            {{ label }}
          </button>
        </div>
      </fieldset>
      <fieldset>
        <legend>自定义配色</legend>
        <div class="theme-colors">
          <label v-for="{ key, label } in fields" :key="key">
            {{ label }}
            <input type="color" :value="colors[key]" @input="updateColor(key, $event.target.value)">
          </label>
        </div>
        <p class="theme-hint">底色会自动调浅，便于阅读。</p>
      </fieldset>
      <p v-if="error" class="theme-error" role="alert">{{ error }}</p>
    </div>
    <template #footer>
      <el-button @click="open = false">取消</el-button>
      <el-button type="primary" @click="save">保存主题</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.theme-settings {
  display: grid;
  gap: 18px;
  max-height: 55dvh;
  overflow-y: auto;
  margin: -4px;
  padding: 4px;
  color: var(--ink-secondary);
  line-height: 1.6;
}

.theme-settings p {
  margin: 0;
}

.theme-settings fieldset {
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}

.theme-settings legend {
  margin-bottom: 8px;
  padding: 0;
  color: var(--ink-deep);
  font-weight: 600;
}

.theme-presets,
.theme-colors {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.theme-presets button,
.theme-colors label {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  padding: 6px 9px;
  border: 1px solid var(--border-default);
  border-radius: 7px;
  background: var(--bg-input);
  color: var(--ink-primary);
  text-align: left;
}

.theme-presets button:hover,
.theme-presets button[aria-pressed="true"] {
  border-color: var(--gold-primary);
  background: var(--gold-soft);
}

.theme-presets button[aria-pressed="true"] {
  box-shadow: inset 0 0 0 1px var(--gold-primary);
}

.theme-swatch {
  flex: 0 0 14px;
  height: 14px;
  border-radius: 50%;
}

.theme-colors label {
  justify-content: space-between;
  cursor: pointer;
}

.theme-colors input {
  width: 36px;
  height: 30px;
  padding: 2px;
  border: 1px solid var(--border-default);
  border-radius: 5px;
  background: var(--bg-surface);
  cursor: pointer;
}

.theme-settings .theme-hint {
  margin-top: 6px;
  font-size: 12px;
}

.theme-error {
  color: var(--accent-danger);
}
</style>
