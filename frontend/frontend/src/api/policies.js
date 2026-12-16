import http from './http'

/** 21 号接口：GET /policies/{order_id} 保单明细 JSON */
export function fetchPolicy(orderId) {
  return http.get(`/policies/${orderId}`)
}

/**
 * 22 号接口：GET /policies/{order_id}/pdf
 * 走 Authorization 头取二进制，再由浏览器打开 blob:
 * 不再把 JWT 拼进 URL（URL 会进访问日志、Referer、聊天记录）
 */
export async function openPolicyPdf(orderId) {
  const blob = await http.get(`/policies/${orderId}/pdf`, { responseType: 'blob' })
  const file = blob instanceof Blob ? blob : new Blob([blob], { type: 'application/pdf' })
  const url = URL.createObjectURL(file)
  window.open(url, '_blank', 'noopener')
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}
