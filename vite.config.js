import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
const __dirname = dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  root: resolve(__dirname, 'frontend'),
  plugins: [react(), tailwindcss()],
  base: '/static/react/',
  build: {
    outDir: resolve(__dirname, 'app/static/react'),
    emptyOutDir: true,
    assetsDir: 'assets',
    sourcemap: false,
    rolldownOptions: {
      output: {
        codeSplitting: {
          minSize: 20000,
          groups: [
            { name: 'react-vendor', test: /node_modules\/(?:react|react-dom|scheduler|react-router|react-router-dom)\// },
            { name: 'three-vendor', test: /node_modules\/three\// },
            { name: 'markdown-vendor', test: /node_modules\/(?:react-markdown|remark-[^/]+|rehype-[^/]+|katex|hast-util-[^/]+|micromark[^/]*)\// },
            { name: 'icons-vendor', test: /node_modules\/lucide-react\// },
            { name: 'vendor', test: /node_modules\// }
          ]
        }
      }
    }
  },
  resolve: { alias: { '@': resolve(__dirname, 'frontend/src') } }
});
