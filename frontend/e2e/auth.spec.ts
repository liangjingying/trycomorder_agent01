import { expect, test } from "@playwright/test";

test("viewer can query but receives a clear denial for after-sales writes", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "只读访客 viewer" }).click();
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByLabel("当前用户：只读访客")).toBeVisible();

  await page.getByLabel("任务目标").fill("SO-1001");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByText("订单查询已完成", { exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole("button", { name: "转人工", exact: true })).toHaveCount(0);

  await page.getByLabel("任务目标").fill("查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报");
  await page.getByRole("button", { name: "创建任务" }).click();
  await expect(page.getByRole("alert")).toContainText("只读角色不能创建需要退货写操作的售后任务");
});

test("mobile login recovers from wrong password without overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByLabel("密码").fill("wrong-password");
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("alert")).toContainText("用户名或密码错误");
  await page.screenshot({ path: "../visual-evidence/mobile-login.png", fullPage: true });
  const hasHorizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(hasHorizontalOverflow).toBe(false);

  await page.getByRole("button", { name: "业务专员 operator" }).click();
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
});


test("http-only refresh cookie restores a session without persistent access tokens", async ({ page, context }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();

  const refreshCookie = (await context.cookies()).find((cookie) => cookie.name === "proposal_one_refresh");
  expect(refreshCookie?.httpOnly).toBe(true);
  expect(refreshCookie?.sameSite).toBe("Strict");
  expect(refreshCookie?.path).toBe("/v1/auth");
  const originalAccess = await page.evaluate(() => sessionStorage.getItem("proposal-one-access-token"));
  expect(originalAccess).toBeTruthy();
  expect(await page.evaluate(() => localStorage.getItem("proposal-one-access-token"))).toBeNull();

  await page.evaluate(() => sessionStorage.setItem("proposal-one-access-token", "invalid-access-token"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
  const restoredAccess = await page.evaluate(() => sessionStorage.getItem("proposal-one-access-token"));
  expect(restoredAccess).toBeTruthy();
  expect(restoredAccess).not.toBe("invalid-access-token");
  expect(restoredAccess).not.toBe(originalAccess);

  await page.getByRole("button", { name: "退出", exact: true }).click();
  await expect(page.getByRole("button", { name: "安全登录" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "安全登录" })).toBeVisible();
});


test("multiple tabs coordinate refresh and share logout without replay", async ({ page, context }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "安全登录" }).click();
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();

  const second = await context.newPage();
  await Promise.all([page.reload(), second.goto("/")]);
  await expect(page.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
  await expect(second.getByRole("heading", { name: "今天需要处理什么？" })).toBeVisible();
  await expect(page.getByRole("button", { name: "安全登录" })).toHaveCount(0);
  await expect(second.getByRole("button", { name: "安全登录" })).toHaveCount(0);

  await page.getByRole("button", { name: "退出", exact: true }).click();
  await expect(second.getByRole("button", { name: "安全登录" })).toBeVisible();
  await second.close();
});
