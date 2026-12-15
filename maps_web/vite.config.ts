/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Ports published by docker-compose.yml
const TILESERVER = 'http://localhost:7080'
const BACKEND = 'http://localhost:7800'

export default defineConfig({
  plugins: [react()],
  // MapLibre loads its worker as an ES module
  worker: { format: 'es' },
  build: {
    rolldownOptions: {
      output: {
        // Libraries get their own chunks so a deploy that only changes app code
        // doesn't make returning visitors re-download them
        codeSplitting: {
          groups: [
            { name: 'maplibre', test: /node_modules[\\/]maplibre-gl/, priority: 2 },
            { name: 'vendor', test: /node_modules/, priority: 1 },
          ],
        },
      },
    },
    // MapLibre alone is ~1 MB minified (~280 kB gzipped) and is needed on first load anyway
    chunkSizeWarningLimit: 1100,
  },
  // Unit tests (npm test) sit next to the code they test; e2e/ is Playwright's (npm run test:e2e)
  test: { include: ['src/**/*.test.{ts,tsx}'] },
  server: {
    // Mirrors nginx.conf so the app can talk to the containers in development
    proxy: {
      '/api': { target: BACKEND },
      // Terrain tiles are built locally and served by the web container's nginx
      '^/terrain/': { target: 'http://localhost:7000' },
      // Tileserver builds tile URLs from the Host header, so keep it pointing at this dev server
      '^/(styles/[\\w-]+/(style\\.json|sprite[\\w/@-]*\\.(json|png))|fonts/[^/]+/\\d+-\\d+\\.pbf|data/[\\w-]+(\\.json|/\\d+/\\d+/\\d+\\.pbf))$':
        { target: TILESERVER },
    },
  },
})
