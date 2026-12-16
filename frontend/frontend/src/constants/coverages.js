/**
 * 险种代码字典（契约 5.3 / 9.2）
 * 单一来源在 C 的 backend/app/shared/coverage_codes.py，前端镜像一份用于渲染；
 * TODO(联调)：改为从 /api/insurers 或 C 暴露的字典接口拉取，避免手抄漂移。
 */
export const COVERAGES = {
  jqx: { name: '交强险', kind: 'fixed', note: '法定强制' },
  szx: {
    name: '商业三者险',
    kind: 'amount',
    defaultAmount: 2000000,
    options: [500000, 1000000, 2000000, 3000000, 5000000],
    unit: '元',
  },
  csx: { name: '车损险', kind: 'amount', defaultAmount: 120000, options: [80000, 120000, 180000, 250000] },
  zwx: { name: '座位险(每座)', kind: 'amount', defaultAmount: 20000, options: [10000, 20000, 50000, 100000] },
  jcx_person: { name: '驾乘险(跟人)', kind: 'amount', defaultAmount: 100000, options: [100000, 200000] },
  jcx_vehicle: { name: '驾乘险(跟车)', kind: 'amount', defaultAmount: 100000, options: [100000, 200000] },
  ybw_szx: { name: '医保外(三者)', kind: 'amount', defaultAmount: 10000, options: [10000, 20000, 50000] },
  ybw_zw: { name: '医保外(座位)', kind: 'amount', defaultAmount: 10000, options: [10000, 20000] },
  jjr_fb: { name: '节假日翻倍', kind: 'fixed' },
  hhx: { name: '划痕险', kind: 'amount', defaultAmount: 5000, options: [2000, 5000, 10000] },
  dbx: { name: '代步/停驶补偿', kind: 'fixed' },
  jsfwj: { name: '精神抚慰金', kind: 'amount', defaultAmount: 50000, options: [50000, 100000] },
  zdxlc: { name: '指定修理厂', kind: 'fixed' },
  czhwx: { name: '车上货物', kind: 'amount', defaultAmount: 20000, options: [20000, 50000] },
  zzfw: { name: '增值救援包', kind: 'fixed' },
  cct: { name: '车船税', kind: 'fixed', note: '代缴税费' },
}

export function coverageName(code, fallback) {
  return COVERAGES[code]?.name || fallback || code
}

/** 保额展示：2000000 → 200万；20000 → 2万 */
export function amountLabel(amount) {
  if (!amount) return ''
  if (amount >= 10000) {
    const wan = amount / 10000
    return `${Number.isInteger(wan) ? wan : wan.toFixed(1)}万`
  }
  return `${amount}元`
}
