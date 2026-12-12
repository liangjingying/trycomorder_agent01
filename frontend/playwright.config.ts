import { defineConfig } from "@playwright/test";
import path from "node:path";
import { fileURLToPath } from "node:url";

const backendPython = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
const configDir = path.dirname(fileURLToPath(import.meta.url));
const runId = `${Date.now().toString(36)}-${process.pid.toString(36)}`;
const e2eDataDir = path.resolve(configDir, `../backend/.e2e/run-${runId}`).replaceAll("\\", "/");
const apiBase = "http://127.0.0.1:8001";
const backendEnv = {
  AGENT_WORKER_MODE: "external",
  AGENT_DATABASE_URL: `sqlite:///${e2eDataDir}/e2e.db`,
  AGENT_CHECKPOINT_DATABASE_URL: `sqlite:///${e2eDataDir}/checkpoints.db`,
};

export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:5174",
    viewport: { width: 1440, height: 900 },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: `${backendPython} -m uvicorn app.main:app --host 127.0.0.1 --port 8001`,
      cwd: "../backend",
      url: `${apiBase}/health`,
      env: backendEnv,
      reuseExistingServer: !process.env.CI,
    },
    {
      command: `${backendPython} -m app.worker_main`,
      cwd: "../backend",
      env: backendEnv,
      name: "Agent Worker",
      wait: { stdout: /Persistent worker .+ ready/ },
      stdout: "pipe",
    },
    {
      command: "npm run dev -- --host 127.0.0.1 --port 5174",
      url: "http://127.0.0.1:5174",
      env: { VITE_API_BASE_URL: apiBase },
      reuseExistingServer: !process.env.CI,
    },
  ],
});
