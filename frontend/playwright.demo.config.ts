import { defineConfig } from "@playwright/test";
import baseConfig from "./playwright.config";

export default defineConfig({
  ...baseConfig,
  testMatch: "**/*.recording.ts",
  outputDir: "test-results/demo-recording",
  timeout: 120000,
  use: {
    ...baseConfig.use,
    screenshot: "off",
    trace: "off",
    video: {
      mode: "on",
      size: { width: 1440, height: 900 },
    },
  },
});
