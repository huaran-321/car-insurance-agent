import Decimal from 'decimal.js'

/** 9.2：保费一律字符串、2 位小数；禁止浮点累加 */
export function toYuan(value) {
  if (value === null || value === undefined || value === '') return '0.00'
  try {
    return new Decimal(value).toFixed(2)
  } catch {
    return '0.00'
  }
}

export function sumYuan(list) {
  return list
    .reduce((acc, v) => acc.plus(new Decimal(v || 0)), new Decimal(0))
    .toFixed(2)
}

/** 倒计时文本：返回 { text, expired } */
export function countdown(iso) {
  const end = new Date(iso).getTime()
  if (Number.isNaN(end)) return { text: '', expired: false }
  const diff = end - Date.now()
  if (diff <= 0) return { text: '已过期', expired: true }
  const h = Math.floor(diff / 3600000)
  const m = Math.floor((diff % 3600000) / 60000)
  const s = Math.floor((diff % 60000) / 1000)
  return { text: `${h}小时${String(m).padStart(2, '0')}分${String(s).padStart(2, '0')}秒`, expired: false }
}
