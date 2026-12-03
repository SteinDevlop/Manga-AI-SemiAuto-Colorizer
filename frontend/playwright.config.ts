import { defineConfig } from "@playwright/test";

/**
 * Pruebas E2E de conexión a la API del backend.
 *
 * Usan la fixture `request` (APIRequestContext) de Playwright para hacer
 * peticiones HTTP directas a http://127.0.0.1:8000 sin lanzar navegador ni
 * servidor de Vite. Sirven para detectar regresiones de conexión, auth y
 * contratos de error en cada push/PR.
 */
export default defineConfig({
  testDir: "./tests",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: "http://127.0.0.1:8000",
    trace: "on-first-retry",
  },
});
