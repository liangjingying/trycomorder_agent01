import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("用户名").fill("operator");
  await page.getByLabel("密码").fill("Demo123!");
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
});

test("eligible order requires confirmation and produces a downloadable report", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
  await expect(page.locator(".mode-label")).toHaveText("售后 Skill · 1.0.0");
  await page.locator(".sample-orders").getByRole("button", { name: /SO-1001/ }).click();
  await expect(page.getByLabel("任务目标")).toHaveValue(/SO-1001/);
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("需要你的确认", { exact: true })).toBeVisible();
  await expect(page.getByText("确认前不会创建退货预约。", { exact: false })).toBeVisible();
  await page.screenshot({ path: "../visual-evidence/desktop-confirmation.png", fullPage: true });

  await page.getByRole("button", { name: "确认并预约" }).click();
  await expect(page.getByText("退货预约已完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText(/售后周报-SO-1001/)).toBeVisible();
  const summary = page.getByLabel("运行摘要");
  await expect(summary).toContainText("审计记录");
  await expect(summary).toContainText("未计量");
  await expect(summary).toContainText("Trace ID");
  await page.locator(".activity-log summary").click();
  await expect(page.locator(".activity-log")).toContainText("运行已结束");
  await page.locator(".trace-panel summary").click();
  const tracePanel = page.locator(".trace-panel");
  await expect(tracePanel.getByText("create_return_appointment", { exact: true })).toBeVisible();
  await expect(tracePanel.getByText("generate_after_sales_report", { exact: true })).toBeVisible();
  await expect(tracePanel.locator(".trace-audit")).toContainText(/审计 \d+ 条/);
  await page.getByRole("button", { name: "刷新指标" }).click();
  const overview = page.getByLabel("运行观测");
  await expect(overview).toContainText("P95 延迟");
  await expect(overview.locator(".metric-grid")).toContainText("完成率");
  await page.screenshot({ path: "../visual-evidence/desktop-completed.png", fullPage: true });

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "下载售后周报-SO-1001" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.md$/);
});

test("waiting task can be handed off to a human operator", async ({ page }) => {
  await page.goto("/");
  await page.locator(".sample-orders").getByRole("button", { name: /SO-1001/ }).click();
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("需要你的确认", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "转人工", exact: true }).click();
  await page.getByLabel("接管说明").fill("客户要求人工专员继续跟进");
  await page.getByRole("button", { name: "确认转人工" }).click();
  await expect(page.getByText("已转人工处理", { exact: true })).toBeVisible();
  await expect(page.locator(".outcome-handoff")).toContainText("客户要求人工专员继续跟进");
  await expect(page.getByText("需要你的确认", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "确认并预约" })).toHaveCount(0);
  await page.screenshot({ path: "../visual-evidence/desktop-handoff.png", fullPage: true });
});

test("ineligible order completes without confirmation on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.locator(".sample-orders").getByRole("button", { name: /SO-1002/ }).click();
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("已完成售后核查", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText("需要你的确认", { exact: true })).toHaveCount(0);
  await expect(page.locator(".outcome-card").getByText(/超过七天退货期限/)).toBeVisible();
  const hasHorizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(hasHorizontalOverflow).toBe(false);
  await page.screenshot({ path: "../visual-evidence/mobile-ineligible.png", fullPage: true });
});

test("missing order shows a recoverable failure", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("任务目标").fill("查询订单 SO-9999 并预约退货");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("任务未完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(".outcome-card").getByText("订单 SO-9999 不存在。", { exact: true })).toBeVisible();
  await expect(page.locator(".failure-location")).toContainText("tool:get_order");
  const overviewResponse = page.waitForResponse((response) => response.url().includes("/v1/trace/overview"));
  await page.getByRole("button", { name: "刷新指标" }).click();
  await overviewResponse;
  const overview = page.getByLabel("运行观测");
  await expect(overview.locator(".component-failures")).toContainText("tool:get_order");
  await overview.locator(".recent-failures button").first().click();
  await expect(page.locator(".failure-location")).toContainText("tool:get_order");
  await page.locator(".trace-panel summary").click();
  const tracePanel = page.locator(".trace-panel");
  await expect(tracePanel.getByText("get_order", { exact: true })).toBeVisible();
  await expect(tracePanel.locator(".trace-span.trace-error").first()).toContainText("订单 SO-9999 不存在。");
  await expect(tracePanel.getByText("任务执行失败", { exact: true })).toBeVisible();
  await page.screenshot({ path: "../visual-evidence/desktop-failed-trace.png", fullPage: true });
  const lineage = page.locator(".retry-lineage");
  const previousAttempt = await lineage.count()
    ? Number((await lineage.innerText()).match(/第 (\d+) 次人工重试/)?.[1])
    : 1;
  await page.getByRole("button", { name: "重试任务" }).click();
  await expect(page.locator(".retry-lineage")).toContainText(`第 ${previousAttempt + 1} 次人工重试`);
  await expect(page.getByText("任务未完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await page.getByLabel("任务目标").fill("查询订单 SO-1001 并预约退货");
  await expect(page.getByRole("button", { name: "创建任务" })).toBeEnabled();
});


test("plain order id completes a read-only query", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("任务目标").fill("SO-1001");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.locator(".outcome-card").getByText("订单查询已完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(".evidence-section").getByText("便携式显示器", { exact: true })).toBeVisible();
  await expect(page.getByText("需要你的确认", { exact: true })).toHaveCount(0);
});

test("order id adjacent to Chinese text keeps the after-sales flow working", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("任务目标").fill("查询订单SO-1002的进度，符合条件则预约退货，并生成售后周报");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("已完成售后核查", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(".outcome-card").getByText(/超过七天退货期限/)).toBeVisible();
});


test("FAQ returns an evidence-backed current policy answer", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("任务目标").fill("七天无理由退货政策是什么？");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.locator(".outcome-card").getByText("知识回答已生成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(".outcome-card").getByText(/商品签收后七天内/)).toBeVisible();
  await expect(page.locator(".evidence-section").getByText("2026.1", { exact: true })).toBeVisible();
  await expect(page.getByText("需要你的确认", { exact: true })).toHaveCount(0);
  await page.screenshot({ path: "../visual-evidence/faq-answer.png" });
});
