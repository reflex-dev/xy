import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const arguments_ = process.argv.slice(2);
const executablePath = arguments_.shift();
const resultAttribute = arguments_.pop();
const pageUrl = arguments_.pop();
const extraArgs = arguments_;
const forcedScaleArgument = extraArgs.find((argument) =>
  argument.startsWith("--force-device-scale-factor="),
);
const forcedScale = Number(forcedScaleArgument?.split("=", 2)[1]);
if (!executablePath || !pageUrl || !resultAttribute) {
  throw new Error(
    "usage: node browser_probe_runner.mjs CHROMIUM PAGE_URL RESULT_ATTRIBUTE",
  );
}

const browser = await chromium.launch({
  executablePath,
  timeout: 15_000,
  headless: true,
  args: [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--allow-file-access-from-files",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    ...extraArgs,
  ],
});

// Serve probe documents over loopback: managed Chromium can allow HTTP while
// prohibiting file:// navigation. Sibling fixtures support relative imports.
let documentServer;
let targetUrl = pageUrl;
if (pageUrl.startsWith("file:")) {
  const document = await readFile(new URL(pageUrl));
  const directory = dirname(fileURLToPath(pageUrl));
  documentServer = createServer(async (request, response) => {
    let name;
    try {
      name = decodeURIComponent(new URL(request.url, "http://localhost").pathname.slice(1));
    } catch {
      response.writeHead(404); response.end(); return;
    }
    // Only direct sibling files, never parent paths or a directory listing.
    if (name.includes("/") || name.includes("\\") || name === "..") {
      response.writeHead(404); response.end(); return;
    }
    try {
      const content = name ? await readFile(join(directory, name)) : document;
      const type = name.endsWith(".js") ? "text/javascript" : "text/html";
      response.writeHead(200, { "Content-Type": `${type}; charset=utf-8` });
      response.end(content);
    } catch {
      response.writeHead(404); response.end();
    }
  });
  await new Promise(resolve => documentServer.listen(0, "127.0.0.1", resolve));
  targetUrl = `http://127.0.0.1:${documentServer.address().port}/`;
}

try {
  const pageOptions = { viewport: { width: 640, height: 480 } };
  if (Number.isFinite(forcedScale) && forcedScale > 0) {
    // Playwright's context emulation otherwise pins devicePixelRatio to 1,
    // overriding Chromium's --force-device-scale-factor launch argument.
    pageOptions.deviceScaleFactor = forcedScale;
  }
  const page = await browser.newPage(pageOptions);
  try {
    await page.goto(targetUrl, { waitUntil: "load", timeout: 15_000 });
  } catch {
    // A navigation timeout still leaves useful DOM diagnostics to capture.
  }
  const errorAttribute = `${resultAttribute}-error`;
  try {
    await page.waitForFunction(
      ([result, error]) =>
        Boolean(
          document.body?.hasAttribute(result) || document.body?.hasAttribute(error),
        ),
      [resultAttribute, errorAttribute],
      { timeout: 20_000 },
    );
  } catch {
    // Return the current DOM.  The Python harness reports the missing result
    // and retains its bounded retry policy, with none of Chromium CLI's
    // first-profile `--dump-dom` shutdown hangs.
  }
  process.stdout.write(await page.content());
} finally {
  await browser.close();
  if (documentServer) await new Promise(resolve => documentServer.close(resolve));
}
