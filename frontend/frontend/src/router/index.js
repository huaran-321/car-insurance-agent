import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { public: true },
    },
    {
      path: '/',
      name: 'insurance',
      component: () => import('@/views/InsuranceSelectView.vue'),
    },
    {
      path: '/chat',
      name: 'chat',
      component: () => import('@/views/ChatView.vue'),
    },
    {
      path: '/chat/:sessionId',
      name: 'chat-session',
      component: () => import('@/views/ChatView.vue'),
    },
    {
      path: '/pay/:orderId',
      name: 'pay',
      component: () => import('@/views/PayView.vue'),
    },
    {
      path: '/policy/:orderId',
      name: 'policy',
      component: () => import('@/views/PolicyView.vue'),
    },
    {
      path: '/handoff',
      name: 'handoff',
      component: () => import('@/views/HandoffView.vue'),
      meta: { roles: ['operator'] },
    },
    {
      path: '/batch',
      name: 'batch',
      component: () => import('@/views/BatchView.vue'),
      meta: { roles: ['agent'] },
    },
    {
      path: '/admin',
      name: 'admin',
      component: () => import('@/views/AdminView.vue'),
      meta: { roles: ['agent', 'operator'] },
    },
  ],
})

// 第11节角色权限：meta.roles 为空表示登录即可访问
router.beforeEach((to) => {
  const auth = useAuthStore()
  if (!to.meta.public && !auth.isLoggedIn) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.meta.public && auth.isLoggedIn && to.name === 'login') {
    return { name: 'insurance' }
  }
  if (to.meta.roles && !to.meta.roles.includes(auth.role)) {
    return { name: 'insurance' }
  }
  return true
})

export default router
