const { chromium } = require("playwright");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const sections = JSON.parse(readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] });
  try {
    const page = await browser.newPage({ viewport: { width: 824, height: 400 } });
    page.on("pageerror", (e) => { throw e; });
    await page.route("http://xy.test/", route => route.fulfill({ body: "<!doctype html>", contentType: "text/html" }));
    await page.goto("http://xy.test/");
    await page.addStyleTag({ content: `
      body { margin:0; font:16px system-ui; color:#17364b; background:#edf2f5; }
      section { padding:16px; display:grid; gap:16px; grid-template-columns:repeat(2, 1fr) }
      article { padding:9px; background:white; border-radius:8px }
      footer { font:15px monospace; color:#144e76; margin-top:6px; text-align:center }
      h3 { margin:0; font-size:18px; grid-column:1/3 }
      pre { grid-column:1/3; color:#84251b; margin:0; padding:100px 20px; background:white; border-radius:8px }
    ` });
    await page.addScriptTag({ path: "python/xy/static/standalone.js" });
    for (const data of sections) {
      await page.evaluate(async ([id, title, panels]) => {
        const section = document.createElement("section");
        document.body.append(section);
        section.append(document.createElement("h3"));
        section.firstElementChild.textContent = title;
        if (typeof panels === "string") {
          section.append(document.createElement("pre"));
          section.lastElementChild.textContent = "ValueError: " + panels;
          return;
        }
        const views = panels.map(({spec, buf, caption}) => {
          const card = document.createElement("article");
          section.append(card);
          const host = document.createElement("div");
          host.style = "width:370px;height:204px";
          card.append(host, document.createElement("footer"));
          host.nextSibling.textContent = caption;
          const view = xy.renderStandalone(host, spec, Uint8Array.from(atob(buf), c => c.charCodeAt(0)));
          view._drawNow();
          return view;
        });
        if (id === "link") {
          const [source, peer] = views;
          const initial = peer._eventView().ranges;
          const selection = {range:{x0:1.7, x1:3.4, y0:1.5, y1:3.5}};
          const linked = new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(Error("No linked selection")), 3000);
            peer._linkChannel.addEventListener("message", e => {
              if (e.data.selection) {clearTimeout(timer); resolve();}
            });
          });
          source.setView({x:[0,4], y:[0,4]}, {animate:false});
          source._emitViewChange("api", {axes:["x", "y"]});
          source.root.xy.applyState({v:1, selection});
          source._broadcastLinkedSelection(selection);
          await linked;
          if (!peer.root.xy.state().selection || JSON.stringify(initial) !== JSON.stringify(peer._eventView().ranges)) {
            throw Error("Selection-only linking changed the peer ranges or failed to select");
          }
          const footers = section.querySelectorAll("footer");
          views.forEach((view,i) => {
            view._drawNow();
            const {x,y} = view._eventView().ranges;
            footers[i].textContent = "x = [" + x + "]   y = [" + y + "]";
          });
        }
        window.active = views;
      }, data);
      await page.locator("section").screenshot({path:join(__dirname, data[0] + "-" + process.argv[2] + ".png")});
      await page.evaluate(() => {
        for (const v of window.active || []) v.destroy();
        window.active = [];
        document.querySelector("section").remove();
      });
    }
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
