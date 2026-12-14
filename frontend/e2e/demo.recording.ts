import { expect, test, type Page } from "@playwright/test";
import { mkdir, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const configDir = path.dirname(fileURLToPath(import.meta.url));
const evidenceDir = path.resolve(configDir, "../../visual-evidence");

async function caption(page: Page, text: string) {
  await page.evaluate((content) => {
    let overlay = document.getElementById("demo-caption");
    if (!overlay) {
      overlay = document.createElement("div");
      overlay.id = "demo-caption";
      overlay.style.position = "fixed";
      overlay.style.left = "24px";
      overlay.style.bottom = "24px";
      overlay.style.zIndex = "10000";
      overlay.style.maxWidth = "720px";
      overlay.style.padding = "12px 18px";
      overlay.style.borderRadius = "10px";
      overlay.style.background = "rgba(15, 23, 42, 0.92)";
      overlay.style.color = "white";
      overlay.style.font = "600 16px/1.5 sans-serif";
      overlay.style.boxShadow = "0 8px 30px rgba(15, 23, 42, 0.25)";
      overlay.style.pointerEvents = "none";
      document.body.appendChild(overlay);
    }
    overlay.textContent = content;
  }, text);
}

async function pause(page: Page, milliseconds = 1400) {
  await page.waitForTimeout(milliseconds);
}

test("record the verified after-sales product journey", async ({ page }) => {
  await page.goto("/");
  await caption(page, "协同 Agent 工作台 · 真实登录与可验证售后闭环");
  await pause(page);
  await page.getByRole("button", { name: "业务专员 operator" }).click();
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
  await caption(page, "1 / 4 · 单订单查询：业务事实来自订单工具");
  await pause(page);

  await page.getByLabel("任务目标").fill("SO-1001");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.locator(".outcome-card").getByText("订单查询已完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(".evidence-section").getByText("便携式显示器", { exact: true })).toBeVisible();
  await pause(page, 2200);

  await caption(page, "2 / 4 · 企业知识 FAQ：回答附当前政策版本与引用");
  await page.getByLabel("任务目标").fill("七天无理由退货政策是什么？");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.locator(".outcome-card").getByText("知识回答已生成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(".outcome-card").getByText(/商品签收后七天内/)).toBeVisible();
  await expect(page.locator(".evidence-section").getByText("2026.1", { exact: true })).toBeVisible();
  await pause(page, 2400);

  await caption(page, "3 / 4 · 高风险写操作：资格校验后必须人工确认");
  await page.locator(".sample-orders").getByRole("button", { name: /SO-1001/ }).click();
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("需要你的确认", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText("确认前不会创建退货预约。", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "确认并预约" }).scrollIntoViewIfNeeded();
  await pause(page, 2400);

  await caption(page, "4 / 4 · 确认后预约、生成周报，并保留 Trace 与审计");
  await page.getByRole("button", { name: "确认并预约" }).click();
  await expect(page.getByText("退货预约已完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText(/售后周报-SO-1001/)).toBeVisible();
  await page.locator(".trace-panel summary").click();
  const tracePanel = page.locator(".trace-panel");
  await expect(tracePanel.getByText("create_return_appointment", { exact: true })).toBeVisible();
  await expect(tracePanel.getByText("generate_after_sales_report", { exact: true })).toBeVisible();
  await expect(tracePanel.locator(".trace-audit")).toContainText(/审计 \d+ 条/);
  await page.getByRole("button", { name: "刷新指标" }).click();
  await expect(page.getByLabel("运行观测")).toContainText("P95 延迟");
  await pause(page, 2600);

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "下载售后周报-SO-1001" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.md$/);
  const downloadPath = await download.path();
  expect(downloadPath).not.toBeNull();
  const report = await readFile(downloadPath!, "utf-8");
  expect(report).toContain("SO-1001");
  expect(report).toContain("政策依据");
  await caption(page, "完成 · 预约回执、政策证据、运行链路、审计与 Markdown 周报均已核验");
  await pause(page, 3000);

  const video = page.video();
  if (!video) {
    throw new Error("演示视频未启用。");
  }
  await page.context().close();
  await mkdir(evidenceDir, { recursive: true });
  await video.saveAs(path.join(evidenceDir, "after-sales-demo.webm"));
});
