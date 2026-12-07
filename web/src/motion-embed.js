// Deliberately separate from website account/router bootstrap. Public read-only.
import { createApp } from 'vue'
import MotionPluginView from './views/MotionPluginView.vue'
let data = null
try { data = JSON.parse(document.getElementById('motion-embed-data')?.textContent || 'null') } catch { /* fail closed */ }
createApp(MotionPluginView, { data }).mount('#app')
