// 12.4/12.5：地址读环境变量；若页面以局域网 IP 打开（hostname 非 localhost），
// 运行时把 API/WS 对齐到同主机:8000，使同一份 dist 同时服务本机答辩与内网任意节点。
function adapt(raw) {
  try {
    const h = window.location.hostname
    if (!h || h === '127.0.0.1' || h === 'localhost') return raw
    const u = new URL(raw)
    if (u.hostname === '127.0.0.1' || u.hostname === 'localhost') {
      u.hostname = h
      u.port = '8000'
      return u.toString().replace(/\/$/, '')
    }
  } catch (e) { /* 解析失败回落原值 */ }
  return raw
}
export const API_BASE = adapt(import.meta.env.VITE_API_BASE || 'http://127.0.0.1:8000/api')
export const WS_BASE = adapt(import.meta.env.VITE_WS_BASE || 'ws://127.0.0.1:8000')

// crypto.randomUUID 仅在安全上下文(https/localhost)可用；局域网 http 源下为 undefined，
// 会让请求拦截器同步抛错、请求根本发不出去（表现为"无法连接后端"且 Network 无条目）。
export function rid() {
  if (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function') return globalThis.crypto.randomUUID()
  return 'r-' + Date.now().toString(16) + '-' + Math.random().toString(16).slice(2, 10) + Math.random().toString(16).slice(2, 6)
}
