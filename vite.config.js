import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    // 5173/8000/8001 belong to the PF Performance apps on the same PC; fail
    // loudly instead of silently moving to whatever port is free.
    port: 5190,
    strictPort: true,
    open: true,
  },
  build: {
    chunkSizeWarningLimit: 2000,
    rollupOptions: {
      output: {
        manualChunks: {
          'vendor-react':  ['react', 'react-dom'],
          'vendor-charts': ['recharts'],
          'vendor-xlsx':   ['xlsx'],
          'vendor-utils':  ['date-fns', 'lucide-react'],
          'vendor-dnd':    ['@dnd-kit/core', '@dnd-kit/sortable', '@dnd-kit/utilities'],
        },
      },
    },
  },
})
