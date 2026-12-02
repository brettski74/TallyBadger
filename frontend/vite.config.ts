import { fileURLToPath } from "node:url";
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

import { DEV_SERVER_API_PROXY_PREFIXES } from "./src/devServerApiProxyPrefixes";

const REPO_ROOT = fileURLToPath(new URL("..", import.meta.url));

export default defineConfig(({ mode }) => {
  // Same TALLYBADGER_* settings as the API: process environment first, then the repo-root .env.
  const env = loadEnv(mode, REPO_ROOT, "TALLYBADGER_");
  for (const legacy of ["TALLYBADGER_PORT", "TALLYBADGER_FRONTEND_PORT", "TALLYBADGER_DB_PORT"]) {
    if (legacy in env) {
      throw new Error(`Remove ${legacy} and set TALLYBADGER_BASE_PORT instead.`);
    }
  }
  const base = env.TALLYBADGER_BASE_PORT ?? "9080";
  const frontendPort = Number(base);
  if (!/^[0-9]+$/.test(base) || frontendPort < 1 || frontendPort > 65526) {
    throw new Error("TALLYBADGER_BASE_PORT must be an integer from 1 to 65526.");
  }
  const apiPort = frontendPort + 1;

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
      strictPort: true,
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
