/** 9.5：身份证/手机号展示脱敏，原文不落到前端消息里 */

export function maskIdCard(id) {
  if (!id) return ''
  const s = String(id)
  if (s.length < 8) return s
  return `${s.slice(0, 3)}${'*'.repeat(Math.max(s.length - 7, 4))}${s.slice(-4)}`
}

export function maskPhone(phone) {
  if (!phone) return ''
  const s = String(phone)
  if (s.length !== 11) return s
  return `${s.slice(0, 3)}****${s.slice(-4)}`
}
