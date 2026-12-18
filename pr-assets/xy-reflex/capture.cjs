// Draw actual XY charts and deliver captured namespace messages through the
// shipped wrapper, using local React hooks and a socket event emitter.
const { chromium } = require("playwright");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const input = JSON.parse(readFileSync(0, "utf8"));
const wrapper = readFileSync("python/reflex_xy/assets/XYChart.jsx", "utf8")
  .replace(/^import[\s\S]*?;\s*$/gm, "")
  .replace("export function XYChart", "function XYChart");
(async () => {
  const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] });
  try {
    const page = await browser.newPage({ viewport: { width: 784, height: 1310 } });
    page.on("pageerror", (e) => { throw e; });
    await page.route("http://xy.test/", route => route.fulfill({ body: "<!doctype html>", contentType: "text/html" }));
    await page.goto("http://xy.test/");
    await page.setContent(`<style>
      body { margin:0; font:16px system-ui; color:#17364b }
      section { padding:15px; background:#edf2f5; display:grid; gap:14px }
      #registry { grid-template-columns:repeat(2,1fr) }
      article { padding:12px 16px; background:white; border-radius:8px }
      footer { font:14px monospace; color:#144e76; margin-top:6px }
      h3 { margin:0 0 8px; font-size:17px }
    </style><section id="registry"></section><section id="zoom"></section>`);
    await page.addScriptTag({ path: "python/xy/static/standalone.js" });
    const status = await page.evaluate(async ({ wrapper, d }) => {
      const unpack = (f) => ({
        ...f, buffers: f.buffers.map(b => Uint8Array.from(atob(b), c => c.charCodeAt(0)).buffer),
      });
      function card(target, title, caption) {
        const a = document.createElement("article");
        a.innerHTML = "<h3></h3><div></div><footer></footer>";
        a.firstChild.textContent = title;
        a.lastChild.textContent = caption;
        document.getElementById(target).append(a);
        return a.children[1];
      }
      for (const [title, f, caption] of d.cards) {
        const el = card("registry", title, caption);
        const view = xy.renderStandalone(el, f.spec, new Uint8Array(unpack(f).buffers[0]));
        view._drawNow();
      }
      const effects = [], handlers = {};
      const socket = {
        connected: true, active: true, io: { _readyState: "open" },
        on: (name, fn) => { handlers[name] = fn; }, emit() {},
      };
      function jsx(tag, props, ...children) {
        const el = document.createElement(tag);
        if (props.id) el.id = props.id;
        Object.assign(el.style, props.style);
        el.append(...children.filter(Boolean));
        if (typeof props.ref === "function") props.ref(el);
        else if (props.ref) props.ref.current = el;
        return el;
      }
      const stubs = {
        io: () => socket, env: { EVENT:"http://xy.test/_event" },
        reflexEnvironment: { version:"test" }, getBackendURL: s => new URL(s),
        getToken: () => "tab", useEffect: f => effects.push(f),
        useRef: current => ({ current }), useState: value => [value, () => {}],
        jsx, ChartView: xy.ChartView, decodeFrame: xy.decodeFrame,
      };
      const mount = new Function(...Object.keys(stubs), wrapper + "\nreturn XYChart;")(...Object.values(stubs));
      const el = card("zoom", "Zoom into six lines with 20,000 samples each", "");
      const points = [], hover = [], viewChanges = [], callbacks = [], dom = [];
      const record = (list, stage, event) => list.push(
        event.phase + " " + stage + (event.cancelled ? " (cancelled)" : ""),
      );
      for (const stage of ["start", "end"]) {
        el.addEventListener("xy:animation_" + stage, e => record(dom, stage, e.detail));
      }
      el.append(mount({
        id: "probe", figure: { token: d.payload.fig }, style: { width:"700px", height:"315px" },
        onPointHover: e => points.push(e.key), onHover: e => e.active && hover.push(e.points[0].key),
        onViewChange: e => viewChanges.push(e.x_domain),
        onAnimationStart: e => record(callbacks, "start", e),
        onAnimationEnd: e => record(callbacks, "end", e),
      }));
      effects.forEach(f => f());
      if (d.lifecycle) {
        const settled = () => new Promise(resolve => el.addEventListener(
          "xy:animation_end", resolve, { once: true },
        ));
        const enter = settled();
        handlers.payload(unpack(d.payload));
        await enter;
        handlers.payload({ ...unpack(d.payload), version: 2 });
        handlers.payload({ ...unpack(d.payload), version: 3 });
        await settled();
        const log = card("registry", "Animation events", "Mount and two consecutive updates");
        document.querySelector("#registry").style.gridTemplateColumns = "1fr";
        log.style.cssText = "display:grid;grid-template-columns:1fr 1fr;gap:12px";
        for (const [label, events] of [["Chart DOM", dom], ["Reflex callbacks", callbacks]]) {
          const column = log.appendChild(document.createElement("div"));
          column.style.cssText = "white-space:pre; font:16px/1.6 monospace";
          column.textContent = [label, ...events.map((text, i) => (i + 1) + ". " + text)].join("\n");
        }
        return { dom, callbacks };
      }
      handlers.payload(unpack(d.payload));
      const view = window.__xy_views.get("probe");
      view.setView({ x: [30, 100] });
      await new Promise(resolve => setTimeout(resolve, 220));
      const body = unpack(d.body);
      if (body.message) body.message.seq = view.seq;
      handlers[d.event](body);
      view._drawNow();
      const n = view.gpuTraces.filter(t => t._decimatedRefined).length;
      el.nextSibling.textContent = body.error || n + " lines refined";
      window.captureEvents = async () => {
        await new Promise(resolve => setTimeout(resolve, 400));
        const stale = () => document.querySelector("#probe > div").dispatchEvent(new CustomEvent("xy:hover", {
          bubbles: true, detail: { exact:true, cursor:{}, points:[{ key:"retired" }],
            row:{ trace:0, index:1, key:"retired" } },
        }));
        const move = x0 => view.comm.send({ type:"view_change", x0, x1:x0+10, y0:0, y1:10, phase:"end" });
        points.length = hover.length = viewChanges.length = 0;
        stale();
        move(1);
        move(2);
        handlers.payload({ ...unpack(d.payload), version:2 });
        await new Promise(resolve => setTimeout(resolve, 220));
        socket.connected = false;
        handlers.disconnect();
        socket.connected = true;
        handlers.connect();
        hover.length = 0;
        stale();
        const item = card("events", "Callback log after replacing a chart", "");
        item.style.cssText = "font:16px/1.85 monospace; white-space:pre; color:#144e76";
        item.textContent = [
          "Deferred point hover         " + (points.join(", ") || "none"),
          "View ranges sent             " + JSON.stringify(viewChanges),
          "Hover while reconnecting     " + (hover.join(", ") || "none"),
        ].join("\n");
      };
      return { refined: n, event: d.event };
    }, { wrapper, d: input });
    console.log(status);
    if (input.lifecycle) {
      await page.locator("#registry").screenshot({ path: join(__dirname, process.argv[2] + ".png") });
      if (process.argv[2] === "lifecycle-after" &&
          (status.dom.length !== 6 || JSON.stringify(status.dom) !== JSON.stringify(status.callbacks))) {
        throw Error("Animation lifecycle events differ");
      }
      return;
    }
    if (status.event === "msg" && status.refined !== 6) throw Error("Refinement did not reach all six lines");
    await page.evaluate(() => {
      const events = document.createElement("section");
      events.id = "events";
      document.body.append(events);
    });
    for (const id of ["registry", "zoom", "events"]) {
      if (id === "events") await page.evaluate(() => window.captureEvents());
      await page.locator("#" + id).screenshot({ path: join(__dirname, id + "-" + process.argv[2] + ".png") });
    }
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
