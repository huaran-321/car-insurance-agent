import http from './http'

/** 1 号接口：POST /auth/login {username,password,role,agent_id?} → {token,user} */
export function login(payload) {
  return http.post('/auth/login', payload)
}

/** 2 号接口：GET /auth/me */
export function fetchMe() {
  return http.get('/auth/me')
}
