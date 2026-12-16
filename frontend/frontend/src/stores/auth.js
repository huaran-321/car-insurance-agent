import { defineStore } from 'pinia'
import { login as loginApi } from '@/api/auth'

/** 同一浏览器多账号数据隔离：本地存储键统一带用户 id 前缀（业务员/用户不共享缓存） */
export function storageUid() {
  try {
    return JSON.parse(localStorage.getItem('user') || 'null')?.id || 'anon'
  } catch {
    return 'anon'
  }
}

/** 清掉所有账号的聊天缓存/会话记忆（退出登录时调用） */
export function wipeScopedStorage() {
  for (const st of [localStorage, sessionStorage]) {
    for (const k of Object.keys(st)) {
      if (/^(chat_cache_|last_message_id_|current_session_id)/.test(k)) st.removeItem(k)
    }
  }
}

export const useAuthStore = defineStore('auth', {
  state: () => ({
    token: localStorage.getItem('token') || '',
    user: JSON.parse(localStorage.getItem('user') || 'null'),
  }),
  getters: {
    isLoggedIn: (s) => !!s.token,
    role: (s) => s.user?.role || '',
  },
  actions: {
    async login({ username, password, role, agent_id }) {
      const data = await loginApi({ username, password, role, agent_id })
      this.setAuth(data.token, data.user)
      return data
    },
    setAuth(token, user) {
      this.token = token
      this.user = user
      localStorage.setItem('token', token)
      localStorage.setItem('user', JSON.stringify(user))
    },
    logout() {
      this.token = ''
      this.user = null
      localStorage.removeItem('token')
      localStorage.removeItem('user')
      wipeScopedStorage()
    },
  },
})
