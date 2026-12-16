import http from './http'

/** 24 号接口：客服待接管队列 */
export function fetchHandoffQueue() {
  return http.get('/handoff/queue')
}

/** 25 号接口：人工回复，注入会话 */
export function handoffReply(id, text) {
  return http.post(`/handoff/${id}/reply`, { text })
}

/** 26 号接口：结束接管，会话归还智能体 */
export function closeHandoff(id, resolution = '已人工处理完毕') {
  return http.post(`/handoff/${id}/close`, { resolution })
}

/** 客服在线心跳（5 秒一次）：首次调用自动认领 waiting→active */
export function handoffPresence(id) {
  return http.post(`/handoff/${id}/presence`, {})
}

/** 客服离开面板：广播「暂时离开」，接管关系保留 */
export function handoffLeave(id) {
  return http.post(`/handoff/${id}/leave`, {})
}
