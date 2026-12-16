import http from './http'
import { compressImage } from '@/utils/image'

/**
 * 7 号接口：POST /files/upload（multipart）→ {file_id,url}
 * 上传前自动压缩；onProgress 回调 0~100
 */
export async function uploadFile(file, onProgress) {
  const compressed = await compressImage(file)
  const fd = new FormData()
  fd.append('file', compressed)
  // 不手动设置 Content-Type，交给浏览器补 boundary
  return http.post('/files/upload', fd, {
    onUploadProgress: (e) => {
      if (e.total && onProgress) onProgress(Math.round((e.loaded / e.total) * 100))
    },
  })
}
