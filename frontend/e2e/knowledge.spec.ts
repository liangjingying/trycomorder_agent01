import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

async function signIn(page: Page, username = "operator", password = "Demo123!") {
  await page.goto("/");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码").fill(password);
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
}

test("office can publish, preview and roll back a knowledge version", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "知识库", exact: true }).click();
  await expect(page.getByRole("heading", { name: "知识库运营" })).toBeVisible();
  await page.getByRole("button", { name: "新建文档", exact: true }).click();
  await page.getByLabel("文档标识", { exact: true }).fill("quality-exception");
  await page.getByLabel("标题", { exact: true }).fill("质量问题处理说明");
  await page.locator(".knowledge-editor").getByLabel("文档类型").selectOption("product_manual");
  await page.getByLabel("版本", { exact: true }).fill("1.0");
  await page.locator(".knowledge-editor textarea").fill("质量问题需要先联系人工客服，不得直接创建退货预约。");
  await page.getByRole("button", { name: "保存文档", exact: true }).click();
  await expect(page.locator(".document-detail")).toContainText("质量问题需要先联系人工客服");
  await expect(page.locator(".document-detail")).toContainText("当前生效");

  await page.getByLabel("检索问题", { exact: true }).fill("质量问题如何处理");
  await page.getByLabel("文档类型", { exact: true }).selectOption("product_manual");
  await page.getByRole("button", { name: "执行检索", exact: true }).click();
  await expect(page.locator(".search-results")).toContainText("质量问题处理说明");
  await expect(page.locator(".search-results")).toContainText("人工客服");

  await page.getByRole("button", { name: "新建版本", exact: true }).click();
  await page.getByLabel("版本", { exact: true }).fill("2.0");
  await page.locator(".knowledge-editor textarea").fill("质量问题统一由办公角色复核，不再由人工客服处理。");
  await page.getByRole("button", { name: "保存文档", exact: true }).click();
  await expect(page.locator(".document-detail")).toContainText("质量问题统一由办公角色复核");
  await expect(page.locator(".document-detail")).toContainText("版本 2.0");

  await page.locator(".document-list .document-row").filter({ hasText: "quality-exception · 1.0" }).click();
  await page.getByRole("button", { name: "启用此版本 / 回滚", exact: true }).click();
  await expect(page.locator(".document-detail")).toContainText("版本 1.0");
  await expect(page.locator(".document-detail")).toContainText("当前生效");
  await page.getByRole("button", { name: "执行检索", exact: true }).click();
  await expect(page.locator(".search-results")).toContainText("1.0");
  await expect(page.locator(".search-results")).toContainText("人工客服");
  await expect(page.locator(".search-results")).not.toContainText("不再由人工客服处理");
  await page.screenshot({ path: "../visual-evidence/desktop-knowledge-admin.png", fullPage: true });
});

test("viewer gets read-only knowledge access without mobile overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await signIn(page, "viewer", "Viewer123!");
  await page.getByRole("button", { name: "知识库", exact: true }).click();
  await expect(page.getByRole("heading", { name: "知识库运营" })).toBeVisible();
  await expect(page.getByRole("button", { name: "新建文档", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "新建版本", exact: true })).toHaveCount(0);
  await page.getByLabel("检索问题", { exact: true }).fill("七天无理由退货政策");
  await page.getByRole("button", { name: "执行检索", exact: true }).click();
  await expect(page.locator(".search-results")).toContainText("2026.1");
  const hasHorizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(hasHorizontalOverflow).toBe(false);
  await page.screenshot({ path: "../visual-evidence/mobile-knowledge.png", fullPage: true });
});
