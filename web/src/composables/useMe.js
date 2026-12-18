import { reactive, ref, computed } from 'vue'
import { useAuthStore } from '@/stores/auth.js'
import { getMyResources, updateDisplayPref, updateNickname, getMyJobs } from '@/api/me.js'

const COVER_PREF_KEY = 'bili-v2-cover-default'

function readCoverDefault() {
  try {
    const v = localStorage.getItem(COVER_PREF_KEY)
    return v === 'true'
  } catch {
    return false
  }
}

function writeCoverDefault(v) {
  try {
    localStorage.setItem(COVER_PREF_KEY, String(v))
  } catch {}
}

export function useCoverPreference() {
  const coverDefault = ref(readCoverDefault())
  function setCoverDefault(value) {
    coverDefault.value = Boolean(value)
    writeCoverDefault(coverDefault.value)
  }
  return { coverDefault, setCoverDefault }
}

export function useMe() {
  const auth = useAuthStore()

  const loading = ref(false)
  const error = ref('')
  const resources = ref(null)
  const activeTab = ref('analyses')

  const myJobs = ref([])
  const jobsLoading = ref(false)
  const { coverDefault, setCoverDefault } = useCoverPreference()
  const passwordForm = ref({ old: '', new: '', confirm: '' })
  const passwordMessage = ref('')

  const nicknameForm = ref('')
  const nicknameMessage = ref('')

  const displayPref = computed(() => resources.value?.user?.display_pref || 'register')
  const nickname = computed(() => resources.value?.user?.nickname || '')

  async function loadResources() {
    if (!auth.isLoggedIn) return
    loading.value = true
    try {
      resources.value = await getMyResources()
    } catch (e) {
      error.value = e.message
    } finally {
      loading.value = false
    }
  }

  async function saveDisplayPref(pref) {
    await updateDisplayPref(pref)
    await loadResources()
    await auth.restore()
  }

  async function saveNickname() {
    nicknameMessage.value = ''
    const name = nicknameForm.value.trim()
    if (!name) {
      nicknameMessage.value = '昵称不能为空'
      return
    }
    if (name.length > 32) {
      nicknameMessage.value = '昵称最多 32 个字符'
      return
    }
    try {
      await updateNickname(name)
      await loadResources()
      await auth.restore()
      nicknameMessage.value = '保存成功'
    } catch (e) {
      nicknameMessage.value = '保存失败：' + e.message
    }
  }

  async function submitPassword() {
    passwordMessage.value = '请在登录页使用“忘记密码”发送重置邮件；旧密码不会被前端或服务端迁入新账号体系。'
  }

  async function loadMyJobs() {
    if (!auth.isLoggedIn) return
    jobsLoading.value = true
    try {
      const data = await getMyJobs(50)
      myJobs.value = data.items || data || []
    } catch (e) {
      console.error(e)
      myJobs.value = []
    } finally {
      jobsLoading.value = false
    }
  }

  loadResources()
  loadMyJobs()
  return reactive({ auth, loading, error, resources, myJobs, jobsLoading, coverDefault,
    passwordForm, passwordMessage, displayPref, nickname, nicknameForm, nicknameMessage,
    loadResources, loadMyJobs, setCoverDefault, saveDisplayPref, saveNickname, submitPassword })
}
