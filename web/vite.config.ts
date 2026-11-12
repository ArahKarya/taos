import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig, type PluginOption } from "vite";
import { mockApiPlugin } from "./mock/vite-plugin";

const OUT_DIR = fileURLToPath(new URL("../src/taos/dashboard/webapp", import.meta.url));
const API_TARGET = process.env.TAOS_API ?? "http://127.0.0.1:8787";

export default defineConfig(({ mode }) => {
  // The mock API is served by the dev/preview server itself, never bundled into the app.
  const useMock = mode === "mock" || process.env.TAOS_MOCK === "1";
  const plugins: PluginOption[] = [react(), tailwindcss()];
  if (useMock) plugins.push(mockApiPlugin());
  return {
    base: "/app/",
    plugins,
    build: {
      outDir: OUT_DIR,
      emptyOutDir: true,
      // CSP is `default-src 'self'`: data: URIs (inlined fonts/images) would be blocked.
      assetsInlineLimit: 0,
      sourcemap: false,
      target: "es2022",
      chunkSizeWarningLimit: 400,
    },
    server: useMock ? {} : { proxy: { "/api": { target: API_TARGET, changeOrigin: false } } },
  };
});
