// node pr-assets/xy-series/capture.cjs before|after
const { chromium } = require("playwright");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const label = process.argv[2];
if (!["before", "after"].includes(label)) throw Error("Specify before or after");

(async () => {
  const document = execFileSync(".venv/bin/python", [
    path.resolve(__dirname, "../../tests/test_live_colorbar.py"),
  ], {encoding:"utf8", maxBuffer: 4 * 1024 * 1024});
  const browser = await chromium.launch({args: ["--enable-unsafe-swiftshader"]});
  try {
    const page = await browser.newPage({viewport: {width: 1340, height: 380}});
    await page.setContent(document);
    await page.waitForFunction(() => document.body.dataset.guides || document.body.dataset.guidesError);
    const result = await page.evaluate(() => ({...document.body.dataset}));
    if (result.guidesError) throw Error(result.guidesError);
    console.log(result.guides);
    await page.locator("main").screenshot({path: path.join(__dirname, "live-" + label + ".png")});
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
