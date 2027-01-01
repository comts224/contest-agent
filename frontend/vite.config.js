import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 화면은 /api로만 요청하고, 개발 서버가 백엔드(8200)로 넘긴다.
const server = {
  host: '127.0.0.1',
  port: 5273,
  strictPort: true,
  proxy: { '/api': process.env.API_TARGET || 'http://127.0.0.1:8200' },
}

export default defineConfig({ plugins: [react()], server, preview: server })
