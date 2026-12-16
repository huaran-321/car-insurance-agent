import http from './http'

/** 39 号接口：全量会话监控列表（agent 仅自己名下） */
export function fetchAdminSessions(params) {
  return http.get('/admin/sessions', { params })
}

/** 40 号接口：单会话审计事件流（增量拉取） */
export function fetchTimeline(id, params) {
  return http.get(`/admin/sessions/${id}/timeline`, { params })
}

/** 41 号接口：运营统计 */
export function fetchAdminStats() {
  return http.get('/admin/stats')
}
