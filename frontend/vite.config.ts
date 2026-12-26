import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'DISPATCH_')
  return {
    plugins: [react(), tailwind()],
    server: {
      host: '127.0.0.1',
      strictPort: true,
      proxy: {
        '/api': {
          target: env.DISPATCH_API_URL || 'http://127.0.0.1:8000',
          ws: true,
          changeOrigin: false,
          rewrite: path => path.replace(/^\/api/, ''),
          configure(proxy) {
            proxy.on('proxyRes', response => {
              // Preserve the order scope at the browser-visible URL.
              const cookies = response.headers['set-cookie']
              if (cookies) response.headers['set-cookie'] = cookies.map(cookie =>
                cookie.replace(/(;\s*Path=)(\/orders\/\d+\/tracking)(?=;|$)/i, '$1/api$2'))
            })
          },
        },
      },
    },
  }
})
