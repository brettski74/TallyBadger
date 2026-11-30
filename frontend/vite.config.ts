import { fileURLToPath } from "node:url";
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

import { DEV_SERVER_API_PROXY_PREFIXES } from "./src/devServerApiProxyPrefixes";

const REPO_ROOT = fileURLToPath(new URL("..", import.meta.url));

export default defineConfig(({ mode }) => {
  // Same TALLYBADGER_* settings as the API: process environment first, then the repo-root .env.
  const env = loadEnv(mode, REPO_ROOT, "TALLYBADGER_");
  const apiPort = env.TALLYBADGER_PORT || "8080";
  const frontendPort = Number(env.TALLYBADGER_FRONTEND_PORT || "5173");

  /** FastAPI (tbad / uvicorn) — proxied in dev so the browser only talks to the Vite origin (no loopback/CORS issues). */
  const apiDevTarget = `http://127.0.0.1:${apiPort}`;

  const devProxy = Object.fromEntries(
    DEV_SERVER_API_PROXY_PREFIXES.map((prefix) => [
      `/${prefix}`,
      { target: apiDevTarget, changeOrigin: true },
    ]),
  );

  return {
    plugins: [react()],
    server: {
      host: "127.0.0.1",
      port: frontendPort,
      proxy: devProxy,
    },
    test: {
      environment: "jsdom",
      setupFiles: "./src/test/setup.ts",
      reporters: ["default", "junit"],
      outputFile: {
        junit: "../test-results/frontend-vitest.xml",
      },
    },
  };
});
