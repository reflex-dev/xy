const { chromium } = require("playwright");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const groups = JSON.parse(readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] });
  try {
    for (const [name, panels] of Object.entries(groups)) {
      const page = await browser.newPage({ viewport: { width: 888, height: 730 } });
      page.on("pageerror", e => {throw e;});
      await page.setContent(`<!doctype html><style>
        body {margin:0; font:16px system-ui; color:#17364b}
        section {padding:16px; display:grid; gap:16px; grid-template-columns:repeat(2, 1fr); background:#edf2f5}
        article {padding:8px; background:white; border-radius:8px}
        footer {font:14px monospace; color:#144e76; text-align:center; min-height:17px;}
        h3 {margin:4px 0 10px; font-size:16px; text-align:center}
        pre {color:#84251b; white-space:pre-wrap; width:355px; margin:90px auto 0; font:15px/1.6 monospace}
      </style><section></section>`);
      await page.addScriptTag({ path:"python/xy/static/standalone.js" });
      await page.evaluate(inputs => {
        for (const panel of inputs) {
          const card = document.createElement("article");
          document.querySelector("section").append(card);
          card.append(document.createElement("h3"));
          card.firstElementChild.textContent = panel.title;
          if (panel.error) {
            card.append(document.createElement("pre"));
            card.lastElementChild.textContent = "ValueError: " + panel.error;
            continue;
          }
          const host = document.createElement("div");
          host.style = "width:404px;height:254px";
          card.append(host, document.createElement("footer"));
          const view = xy.renderStandalone(host, panel.spec,
            Uint8Array.from(atob(panel.buf),c => c.charCodeAt(0)));
          view._drawNow();
          let caption = panel.caption;
          if (panel.probe === "local" || panel.probe === "exact") {
            const [x, y] = view._polarProject(0, 2.5);
            const rect = view.canvas.getBoundingClientRect();
            view._hover({clientX: rect.left + x - view.plot.x, clientY: rect.top + y - view.plot.y});
            if (panel.reply) view._onKernelMsg({...panel.reply, seq: view._pickSeq}, []);
            const radius = view._tooltipAnchor.y;
            caption = "Band spans 2 to 3    Tooltip radius " + radius;
          }
          if (panel.probe === "rose") {
            const counts = view.gpuTraces.map((g,i) => {
              const hit = view._barHover(g,0,i === 0 ? 1 : 2.5);
              return view._tooltipItems(view._localRow(hit)).find(item=>item.label === "count").value;
            });
            caption = "Tooltip counts    slow " + counts[0] + "    fast " + counts[1];
          }
          if (panel.probe === "hover") {
            view._hoverTarget = {g:view.gpuTraces[0],index:1};
            view._drawNow();
          }
          card.lastElementChild.textContent = caption;
        }
      }, panels);
      await page.locator("section").screenshot({path:join(__dirname,name+"-"+process.argv[2]+".png")});
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
