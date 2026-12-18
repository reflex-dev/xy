// Run from a prepared checkout with the same script at both revisions.
// node /path/to/pr-assets/xy-views/capture.cjs before|after
const { chromium } = require("playwright");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const label = process.argv[2];
if (!["before", "after"].includes(label)) throw Error("Specify before or after");

(async () => {
  const browser = await chromium.launch({args: ["--enable-unsafe-swiftshader"]});
  try {
    const groups = process.argv.slice(3);
    for (const group of groups.length ? groups : ["append", "selection", "history", "links", "refine", "navigation"]) {
      const document = execFileSync(".venv/bin/python", [
        path.resolve(__dirname, "../../tests/test_live_refresh.py"), group,
      ], {encoding: "utf8", maxBuffer: 16 * 1024 * 1024});
      const page = await browser.newPage({viewport: {width: 800, height: 640}});
      page.on("pageerror", e => console.error(e.message));
      await page.route("http://xy.test/", r => r.fulfill({contentType: "text/html", body: document}));
      await page.goto("http://xy.test/");
      await page.waitForFunction(() => document.body.dataset.live || document.body.dataset.liveError);
      const result = await page.evaluate(() => ({...document.body.dataset}));
      if (result.liveError) throw Error(result.liveError);
      console.log(group, result.live);
      await page.locator("main").screenshot({path: path.join(__dirname, group + "-" + label + ".png")});
      await page.close();
    }
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
