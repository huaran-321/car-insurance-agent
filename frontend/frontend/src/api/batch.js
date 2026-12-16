import http from './http'

/** 35 号接口：批量导入模板（xlsx） */
export function downloadBatchTemplate() {
  return http.get('/batch/template', { responseType: 'blob' })
}

/** 27 号接口：Excel 车辆清单 → {batch_id, sessions[]} */
export function importBatch(file) {
  const fd = new FormData()
  fd.append('file', file)
  return http.post('/batch/import', fd, { timeout: 60000 })
}

/** 28 号接口：批次状态汇总 */
export function fetchBatch(id) {
  return http.get(`/batch/${id}`)
}

/** 29 号接口：批量推进同一动作 */
export function advanceBatch(id, action) {
  return http.post(`/batch/${id}/advance`, { action }, { timeout: 120000 })
}

/** 30 号接口：批量报价 */
export function quoteBatch(id) {
  return http.post(`/batch/${id}/quote`, {}, { timeout: 120000 })
}
