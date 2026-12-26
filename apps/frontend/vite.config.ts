import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import tailwind from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwind()],
  server: {
    proxy: {
      '/health': { target: 'https://localhost:8443', changeOrigin: true, secure: false },
    },
  },
  test: { environment: 'jsdom' },
})
