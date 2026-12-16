import http from './http'

/** 18 号接口：POST /orders/{id}/pay → {payment_url} */
export function payOrder(orderId) {
  return http.post(`/orders/${orderId}/pay`)
}

/** 19 号接口：GET /orders/{id}/status */
export function fetchOrderStatus(orderId) {
  return http.get(`/orders/${orderId}/status`)
}

/** 20 号接口：POST /payment/callback {order_id,status,token} 幂等 */
export function paymentCallback(payload) {
  return http.post('/payment/callback', payload)
}

/** 37 号接口：POST /orders/{id}/cancel */
export function cancelOrder(orderId) {
  return http.post(`/orders/${orderId}/cancel`)
}
