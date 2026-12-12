import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

test("security headers are present and task content is rendered as inert text", async ({ page }) => {
  const response = await page.goto("/");
  const csp = response?.headers()["content-security-policy"] ?? "";
  expect(csp).toContain("default-src 'self'");
  expect(csp).toContain("object-src 'none'");
  expect(csp).toContain("frame-ancestors 'none'");
  expect(csp).not.toContain("unsafe-eval");
  expect(response?.headers()["x-content-type-options"]).toBe("nosniff");
  expect(response?.headers()["referrer-policy"]).toBe("no-referrer");

  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
  const payload = `<img src=x onerror="window.__xss = true"> SO-9999`;
  await page.getByLabel("任务目标").fill(payload);
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText(payload, { exact: true }).first()).toBeVisible();
  await expect(page.locator("img[onerror]")).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { __xss?: boolean }).__xss)).toBeUndefined();
});

test("production nginx uses a strict script policy", () => {
  const config = readFileSync(new URL("../nginx.conf", import.meta.url), "utf8");
  expect(config).toContain("script-src 'self';");
  expect(config).toContain("object-src 'none';");
  expect(config).toContain("frame-ancestors 'none';");
  expect(config).not.toContain("script-src 'self' 'unsafe-inline'");
  expect(config).not.toContain("unsafe-eval");
  expect(config).toContain("server_tokens off;");
});

test("production nginx dynamically resolves the API container", () => {
  const config = readFileSync(new URL("../nginx.conf", import.meta.url), "utf8");
  expect(config).toContain("resolver 127.0.0.11 valid=10s ipv6=off;");
  expect(config.match(/proxy_pass \$api_upstream;/g)).toHaveLength(2);
});
