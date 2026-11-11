const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const baseUrl = process.env.DLER_WEB_URL || "http://127.0.0.1:4173";

(async () => {
  const browser = await chromium.launch({
    executablePath: "/usr/bin/chromium",
    headless: true,
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  const errors = [];
  const externalRequests = [];

  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.origin !== new URL(baseUrl).origin) externalRequests.push(request.url());
  });

  try {
    await page.goto(baseUrl, { waitUntil: "networkidle" });
    await page.waitForSelector("#playground");

    const disclaimer = page.locator("#playground .playground-notice");
    assert.match(await disclaimer.textContent(), /会模拟 URL 解析和下载进度/);
    assert.match(await disclaimer.textContent(), /不会实际下载或保存文件/);
    assert.equal(await page.getByText(/不会连接 yt-dlp/).count(), 1);
    assert.equal(await page.locator('a[href*="github"]').count(), 0);
    assert.equal(await page.locator('a[href="mailto:2652077656@qq.com"]').count() >= 2, true);
    assert.match(await page.locator("#source").textContent(), /源码通过邮件申请获取/);
    assert.match(await page.locator("#source").textContent(), /2652077656@qq\.com/);
    assert.equal(await page.locator(".demo-media video").count(), 3);
    assert.equal(await page.locator("#interface").count(), 0);
    assert.equal(await page.locator(".tui-header strong").textContent(), "dler 0.7.1");
    assert.match(await page.locator("#tui-status-message").textContent(), /Ready\. Type a URL/);
    assert.match(await page.locator("#tui-empty").textContent(), /No downloads yet/);
    assert.match(await page.locator("#tui-empty").textContent(), /set download quality/);

    const input = page.getByLabel("输入 URL 或命令");
    await input.fill("/help");
    await input.press("Enter");
    assert.match(await page.locator("#tui-status-message").textContent(), /\/quality/);

    await input.fill("/");
    await page.waitForSelector("#web-tui-palette:not([hidden])");
    assert.ok((await page.locator(".command-suggestion").count()) >= 10);
    await input.fill("/quality audio-best");
    await input.press("Enter");
    assert.match(await page.locator("#tui-footer-left").textContent(), /audio only/);

    await input.fill("https://example.com/demo/rain-cabin.mp4");
    await input.press("Enter");
    await page.waitForTimeout(1300);
    assert.match(await page.locator("#web-tui-count").textContent(), /1 total · 1 active/);
    assert.equal(await page.locator(".tui-task").count(), 1);
    assert.match(await page.locator(".tui-task-title").textContent(), /rain cabin/i);
    assert.match(await page.locator(".tui-task-state").textContent(), /%|done/);
    assert.match(await page.locator(".tui-task-meta").textContent(), /MiB\/s|completed/);
    assert.match(await page.locator(".tui-task-meta").textContent(), /size \d+\.\d+MiB/);
    await page.locator("#playground").screenshot({
      path: "/tmp/dler-web-demo-desktop.png",
    });

    await input.fill("/queue");
    await input.press("Enter");
    assert.equal(await page.locator("#tui-section-title").textContent(), "QUEUE");
    await input.press("s");
    assert.match(await page.locator(".tui-task-state").textContent(), /paused/);
    await page.locator("#playground").screenshot({
      path: "/tmp/dler-web-demo-paused-desktop.png",
    });

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    assert.ok(overflow <= 1, `desktop horizontal overflow: ${overflow}px`);
    await page.screenshot({
      path: "/tmp/dler-web-full-desktop.png",
      fullPage: true,
    });

    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector("#web-tui-input");
    const mobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    assert.ok(mobileOverflow <= 1, `mobile horizontal overflow: ${mobileOverflow}px`);
    await page.getByLabel("输入 URL 或命令").fill("/help");
    await page.getByLabel("输入 URL 或命令").press("Enter");
    assert.match(await page.locator("#tui-status-message").textContent(), /\/quality/);
    await page.locator("#playground").screenshot({
      path: "/tmp/dler-web-demo-mobile.png",
    });
    await page.screenshot({
      path: "/tmp/dler-web-full-mobile.png",
      fullPage: true,
    });

    assert.deepEqual(errors, []);
    assert.deepEqual(externalRequests, []);
    console.log(
      JSON.stringify({
        ok: true,
        disclaimerVisible: true,
        commands: true,
        commandPalette: true,
        simulatedQueue: true,
        pause: true,
        externalRequests: externalRequests.length,
        consoleErrors: errors.length,
        desktopOverflow: overflow,
        mobileOverflow,
      }),
    );
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
