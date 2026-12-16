import http from './http'

/** 3 号接口：GET /sessions 会话列表（含标题车牌、阶段、未读数） */
export function listSessions(params) {
  return http.get('/sessions', { params })
}

/** 4 号接口：POST /sessions {insurance_type:"auto"} → {session_id, ws_url} */
export function createSession(insuranceType = 'auto') {
  return http.post('/sessions', { insurance_type: insuranceType })
}

/** 5 号接口：GET /sessions/{id} 会话详情+历史消息（分页） */
export function fetchSessionDetail(id, params) {
  return http.get(`/sessions/${id}`, { params })
}

/** 历史消息：GET /sessions/{id}/messages?limit= */
export function fetchSessionMessages(id, params) {
  return http.get(`/sessions/${id}/messages`, { params })
}

/** 用户侧人工接管状态 + 客服在线（前端 5 秒轮询） */
export function fetchHandoffStatus(id) {
  return http.get(`/sessions/${id}/handoff`)
}

/** 38 号接口：GET /sessions/{id}/state 当前阶段+已收集字段+待办动作 */
export function fetchSessionState(id) {
  return http.get(`/sessions/${id}/state`)
}

/** 6 号接口：DELETE /sessions/{id} 归档会话（数据保留在库，前端不再可见） */
export function deleteSession(id) {
  return http.delete(`/sessions/${id}`)
}

/** 批量归档：POST /sessions/archive {ids:[...]} → {archived, skipped, count} */
export function archiveSessions(ids) {
  return http.post('/sessions/archive', { ids })
}
