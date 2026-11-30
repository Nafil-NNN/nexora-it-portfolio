import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Fixed port, because the API will accept exactly one browser origin.
    port: 5173,
    strictPort: true,
    // The browser sees one origin; /api is forwarded to the local API.
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
})
