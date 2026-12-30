// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
// SPDX-License-Identifier: MIT
// Run with Playwright and Chromium installed: node --test tests/nodes/node_factory_floor_publish_effect/publisher_browser.cjs
// All requests are intercepted. Exercise the published URLs, including the separate /floor/ entrypoint.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { chromium } = require("playwright");

const root = join(
  __dirname,
  "../../../src/omnimarket/nodes/node_factory_floor_publish_effect",
);
const now = Date.parse("2026-12-17T13:30:00Z");
const ago = (seconds) => new Date(now - seconds * 1000).toISOString();
const clean = {
  published_at: ago(60),
  steps: [{ name: "factory_floor", status: "ok" }],
};
const refusal = {
  step: "factory_floor",
  since: ago(45),
  at: ago(15),
  detail: "<img id=unsafe>",
};
let browser;
before(async () => {
  browser = await chromium.launch();
});
after(async () => {
  await browser?.close();
});

for (const [url, file, warning] of [
  ["/", "simple.html", "#app"],
  ["/detail.html", "detail.html", "#banner"],
  ["/floor/", "floor/index.html", "#banner"],
]) {
  test(
    url +
      " distinguishes a failed publication from old data, missing status and recovery",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 390, height: 844 },
      });
      t.after(() => page.close());
      const errors = [];
      page.on("pageerror", (err) => errors.push(err.message));
      await page.clock.setFixedTime(new Date(now));
      const record = JSON.parse(
        readFileSync(join(__dirname, "floor_p0_record.json")),
      );
      record.lines = record.lines.slice(0, 1);
      record.floor.lanes = [];
      record.floor.machines = [];
      record.generated_at = ago(60);
      const simple = JSON.parse(
        readFileSync(
          join(
            root,
            "tests/fixtures/floor_simple_served_2026-11-06T1838Z.json",
          ),
        ),
      );
      simple.generated_at = ago(60);
      simple.freshness_max_age_s = 900;
      const files = {
        "/factory-floor.json": record,
        "/floor-simple.json": simple,
        "/publish-status.json": { ...clean, refused: refusal },
      };
      await page.route("**/*", (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === url)
          return route.fulfill({
            contentType: "text/html",
            body: readFileSync(join(root, "page", file)),
          });
        return files[path]
          ? route.fulfill({ json: files[path] })
          : route.fulfill({ status: 404 });
      });
      await page.goto("http://floor.test" + url);
      const refresh = () => page.evaluate(() => load());
      const message = () => page.locator(warning).innerText();
      const checkCaution = async () => {
        if (url === "/detail.html")
          assert.notEqual(
            await page.locator("#word-floor").textContent(),
            "Running",
          );
        if (url === "/floor/")
          assert.equal(await page.locator("#verdict.c-ok").count(), 0);
      };

      await refresh();
      assert.deepEqual(errors, []);
      assert.match(await message(), /factory_floor/);
      assert.match(await message(), /since/i);
      assert.equal(await page.locator("#unsafe").count(), 0);
      await checkCaution();

      if (url === "/") {
        const tab = await page.locator("#tab-delegation").boundingBox();
        assert.ok(
          tab && tab.x + tab.width <= 390,
          "navigation must fit a phone",
        );
        assert.match(
          await page.locator("#machines").textContent(),
          /factory_floor/,
        );
        files["/cost-throughput.json"] = {
          schema_id: "omnimarket.floor_cost_throughput.v1",
          engines: [{}],
        };
        await refresh();
        assert.match(await message(), /cost and throughput: not read/i);
        assert.match(await message(), /factory_floor/);
      }
      files["/publish-status.json"] = null;
      await refresh();
      assert.match(await message(), /publisher status unavailable/i);
      await checkCaution();

      files["/publish-status.json"] = clean;
      simple.generated_at = record.generated_at = ago(960);
      await refresh();
      assert.match(await message(), /16 min/);
      await checkCaution();

      simple.generated_at = record.generated_at = ago(60);
      await refresh();
      if (url === "/")
        assert.equal(await page.locator("#app .frozen").count(), 0);
      else assert.equal(await page.locator("#banner").isVisible(), false);
      if (url === "/detail.html")
        assert.equal(
          await page.locator("#word-floor").textContent(),
          "Running",
        );
      if (url === "/floor/")
        assert.equal(await page.locator("#verdict.c-ok").count(), 1);
      const primary =
        url === "/" ? "/floor-simple.json" : "/factory-floor.json";
      const saved = files[primary];
      files[primary] = null;
      await refresh();
      assert.match(
        await message(),
        /last refresh failed|record could not be read/i,
      );
      files[primary] = saved;
      await refresh();
      if (url !== "/")
        assert.equal(await page.locator("#banner").isVisible(), false);
      if (url === "/detail.html")
        assert.equal(
          await page.locator("#word-floor").textContent(),
          "Running",
        );
      if (url === "/floor/")
        assert.equal(await page.locator("#verdict.c-ok").count(), 1);
      assert.deepEqual(errors, []);
    },
  );
}

for (const [url, file, ready] of [
  ["/", "simple.html", "#app .rebuild"],
  ["/detail.html", "detail.html", "#dash .verdict"],
  ["/floor/", "floor/index.html", "#lines .line"],
]) {
  test(
    url + " paints its primary record while optional HTTP reads hang",
    async (t) => {
      const p = await browser.newPage();
      t.after(() => p.close());
      const errors = [];
      p.on("pageerror", (e) => errors.push(e.message));
      await p.clock.setFixedTime(new Date(now));
      const record = JSON.parse(
        readFileSync(join(__dirname, "floor_p0_record.json")),
      );
      record.generated_at = ago(60);
      record.floor.host_status = [{}];
      const simple = JSON.parse(
        readFileSync(
          join(
            root,
            "tests/fixtures/floor_simple_served_2026-11-06T1838Z.json",
          ),
        ),
      );
      simple.generated_at = ago(60);
      simple.level = "green";
      let release;
      const stalled = new Promise((resolve) => {
        release = resolve;
      });
      await p.route("**/*", async (r) => {
        const path = new URL(r.request().url()).pathname;
        if (path === url)
          return r.fulfill({
            contentType: "text/html",
            body: readFileSync(join(root, "page", file)),
          });
        if (path === "/factory-floor.json") return r.fulfill({ json: record });
        if (path === "/floor-simple.json") return r.fulfill({ json: simple });
        if (path === "/favicon.svg")
          return r.fulfill({
            contentType: "image/svg+xml",
            body: '<svg fill="#2b6cb0"></svg>',
          });
        if (path.endsWith(".json")) await stalled;
        return r.fulfill({ status: 404 });
      });
      try {
        await p.goto("http://floor.test" + url, {
          waitUntil: "domcontentloaded",
        });
        await p.locator(ready).first().waitFor({ timeout: 1500 });
        if (url === "/") assert.equal(await p.locator(".now.green").count(), 0);
      } finally {
        release();
      }
      if (url === "/") {
        await p.evaluate(() => load());
        assert.match(
          await p.locator("#machines").textContent(),
          /machine record is malformed/,
        );
        assert.match(
          await p.locator("#app").textContent(),
          /Publisher status unavailable/,
        );
        assert.equal(await p.locator(".now.green").count(), 0);
        const tint = () =>
          p.evaluate(() =>
            decodeURIComponent(document.getElementById("icon-svg").href),
          );
        assert.doesNotMatch(await tint(), /#1f7a4d/);
        simple.level = "red";
        simple.sentence = "A real stop";
        await p.evaluate(() => load());
        assert.equal(
          await p.locator(".now.red h1").textContent(),
          "A real stop",
        );
        assert.match(await tint(), /#b3261e/);
      }
      assert.deepEqual(errors, []);
    },
  );
}
