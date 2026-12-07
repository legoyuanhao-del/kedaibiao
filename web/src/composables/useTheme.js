import { readonly, ref } from 'vue'

const storageKey = 'kedaibiao.theme'
const normalize = value => value === 'classic' ? 'classic' : 'warm-paper'
function savedTheme() {
  try { return normalize(localStorage.getItem(storageKey)) }
  catch { return 'warm-paper' }
}

const theme = ref(savedTheme())

function setTheme(value) {
  theme.value = normalize(value)
  document.documentElement.dataset.theme = theme.value
  try { localStorage.setItem(storageKey, theme.value) } catch { /* 本次页面仍可切换 */ }
}

export function useTheme() {
  return { theme: readonly(theme), setTheme }
}
