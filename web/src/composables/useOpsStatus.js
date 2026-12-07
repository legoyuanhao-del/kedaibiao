import { ref, onMounted, onUnmounted } from 'vue'
import { get } from '@/api/client.js'
export function useOpsStatus() {
  const ops = ref(null), opsError = ref('')
  let timer, alive = true
  async function refreshOps() {
    try { const value = await get('/ops-status'); if (alive) { ops.value = value; opsError.value = '' } }
    catch (e) { if (alive) opsError.value = e.message }
  }
  onMounted(() => { refreshOps(); timer = setInterval(refreshOps, 15000) })
  onUnmounted(() => { alive = false; clearInterval(timer) })
  return { ops, opsError, refreshOps }
}
