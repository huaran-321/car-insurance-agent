import axios from 'axios'
import { ElMessage } from 'element-plus'
import { API_BASE, rid } from '@/config/base'

// 9.4：axios 全局超时 15s；baseURL 读环境变量（12.4），不写死
const http = axios.create({
  baseURL: API_BASE,
  timeout: 15000,
})

let onUnauthorized = null
/** main.js 注入 401 跳转逻辑，避免 http ↔ router 循环依赖 */
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn
}

// 9.1 错误码表：全局 toast 文案
const CODE_MSGS = {
  40101: '登录已过期，请重新登录',
  40301: '当前角色无权访问',
  40401: '资源不存在',
  40901: '操作冲突，状态已变化，请刷新后重试',
  42901: '操作过于频繁，请稍后再试',
  50001: '服务内部错误',
  50201: '系统繁忙，请稍后再试',
  50301: '服务维护中',
}

// 40001 参数错误 / 42201 业务校验失败：由表单、卡片内联提示，不弹全局 toast
const SILENT_CODES = new Set([40001, 42201])

function handleBizError(code, msg) {
  // 有的路径只回 HTTP 401（无信封），必须和 40101 一样清登录态，否则会留在"假登录"状态
  if (code === 40101 || code === 401) {
    localStorage.removeItem('token')
    localStorage.removeItem('user')
    onUnauthorized?.()
  }
  if (!SILENT_CODES.has(code)) {
    ElMessage.error(msg || CODE_MSGS[code] || `请求失败（${code}）`)
  }
  const err = new Error(msg || CODE_MSGS[code] || `请求失败（${code}）`)
  err.code = code
  return Promise.reject(err)
}

http.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  // 第10节：X-Request-Id 透传，三端日志串链
  config.headers['X-Request-Id'] = rid()
  return config
})

http.interceptors.response.use(
  (res) => {
    const body = res.data
    // 统一响应 {code, msg, data}
    if (body && typeof body.code === 'number') {
      if (body.code !== 0) return handleBizError(body.code, body.msg)
      return body.data
    }
    return body
  },
  (error) => {
    if (error.response) {
      const data = error.response.data
      const code = data?.code ?? error.response.status
      return handleBizError(code, data?.msg)
    }
    if (error.code === 'ECONNABORTED') {
      ElMessage.error('请求超时，请稍后重试')
    } else {
      ElMessage.error('无法连接后端服务，请确认后端已启动且 VITE_API_BASE 配置正确')
    }
    const err = new Error('网络错误')
    err.code = -1
    return Promise.reject(err)
  },
)

export default http
