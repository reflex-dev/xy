"""Run the same script with 'before' and 'after' from each checkout's root.

Use its editable XY environment, Python Playwright and the bundled Chromium.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from playwright.sync_api import sync_playwright

import xy
from xy.channel import ChannelCallbacks, handle_message

CSS = """<meta charset=utf-8><style>
body {margin:0;background:#eff2f6;font:14px system-ui;color:#163756}
main {display:grid;grid-template-columns:repeat(2, 380px);gap:12px;padding:12px}
section {background:white;border-radius:8px;padding:10px}
b,footer {display:block;margin:3px 4px}
footer {color:#185a91;font:13px ui-monospace,monospace}
</style><main></main>"""
MOUNT = """({title, spec, blob, reply, buffers}) => {
 const decode = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
 const section = document.querySelector('main').appendChild(document.createElement('section'));
 section.appendChild(document.createElement('b')).textContent = title;
 const host = section.appendChild(document.createElement('div'));
 window.footer = section.appendChild(document.createElement('footer'));
 window.calls = [];
 const comm = {send: m => calls.push(m), onMessage() {}};
 const v = window.view = new xy.ChartView(host, spec, decode(blob), comm);
 if (reply) {
   v.root.xy.applyState({ranges:{x:reply.traces[0].x_range}}, {animate:false});
   v._onKernelMsg({...reply, seq:v.seq}, buffers.map(decode));
 }
 v._drawNow();
}"""


def b64(blob):
    return base64.b64encode(blob).decode()


def chart(*children, **kwargs):
    return xy.chart(*children, xy.modebar(show=False), width=360, height=190, click=True, **kwargs)


def mount(page, title, c, window=None):
    f = c.figure()
    spec, blob = f.build_payload(px_width=320)
    reply, buffers = None, []
    if window:
        reply, buffers = handle_message(f, dict(type="view", x0=window[0], x1=window[1], px=320))
    page.evaluate(
        MOUNT,
        dict(title=title, spec=spec, blob=b64(blob), reply=reply, buffers=list(map(b64, buffers))),
    )
    return f


def caption(page, text):
    print(text)
    page.evaluate("s => footer.textContent = s", text)


def click(page, f, x, y):
    page.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))"
    )
    target = page.evaluate(
        """p => {
      const [x,y] = view._projectDataPoint('x','y',...p);
      const r = view.root.getBoundingClientRect();
      return [x+r.left, y+r.top];
    }""",
        [x, y],
    )
    page.mouse.click(*target)
    msg = page.evaluate("calls.find(m => m.type === 'click')")
    rows = []
    if msg:
        handle_message(f, msg, callbacks=ChannelCallbacks(on_click=rows.append))
    caption(page, f"Click returned key {rows[0]['key']}" if rows else "No callback")


def windows(page):
    x = np.linspace(0, 1, 10001)
    y = np.sin(20 * x)
    y[-1] = 9
    log = np.arange(-11000.0, 1000.0)
    for title, xs, ys, limits, scale in [
        ("Right-edge peak", x * 10000, y, (0, 10000), "linear"),
        ("Positive log interval", log, log, (1, 100), "log"),
        ("Narrow span", x * 1e-19, np.sin(20 * x), (0, 1e-19), "linear"),
    ]:
        for stage in ("Initial", "Refined"):
            parts = [xy.line(xs, ys, width=2), xy.x_axis(type_=scale, domain=limits)]
            if scale == "log":
                parts.append(xy.y_axis(domain=(0, 100)))
            mount(page, f"{title} · {stage}", chart(*parts), limits if stage == "Refined" else None)
            caption(page, f"{page.evaluate('view.gpuTraces[0].n')} vertices")


def clicks(page):
    for title, n, cap in [
        ("Missing first row", 3, 0),
        ("Upper cap", 3, 0.3),
        ("Sampled bars", 5000, 0),
    ]:
        x, y = np.arange(n), np.full(n, 5.0)
        if title.startswith("Missing"):
            y[0] = np.nan
        c = chart(
            xy.errorbar(x, y, yerr=1, key=x, cap_size=cap, width=3),
            xy.x_axis(domain=(n - 21, n) if n > 3 else (-0.5, 2.5)),
            xy.y_axis(domain=(3, 7)),
        )
        i = 1 if np.isnan(y[0]) else n - 1
        f = mount(page, f"{title} · key {i}", c)
        click(page, f, i + 0.2 if cap else i, 6 if cap else 5)
    x = np.arange(30000.0)
    c = chart(xy.line(x, np.sin((x - 20005) / 5), key=x))
    f = mount(page, "Refined line · key 20005", c, (20000, 20010))
    click(page, f, 20005, 0)


def rows(page):
    xs, ys = [0, 1, 2, 3], [np.nan, 4, 1, 3]
    charts = [
        ("Line", chart(xy.line(xs, ys))),
        ("Area", chart(xy.area(xs, ys))),
        ("Error band", chart(xy.error_band(xs, ys, [6, 6, 3, 5]))),
        ("Stem", chart(xy.stem(xs, ys))),
        ("Ribbon", chart(xy.ribbon([np.nan, 2], [3, 4], [1, 2], [2, 4], [5, 6], [10, 11]))),
        (
            "Polar scatter",
            xy.polar_chart(
                xy.scatter([0, 1, 2], [1, 2, 3], density=True, size=10), width=360, height=190
            ),
        ),
    ]
    for title, c in charts:
        i = int(title == "Polar scatter")
        f = mount(page, title + " · source row 1", c)
        row = f.pick(0, i)
        caption(
            page,
            f"pick(0, {i}) returned row {row['index']}" if row else f"pick(0, {i}) returned None",
        )


def semantics(page):
    c = chart(
        xy.scatter([-2, 0, 10, 100], [1, 2, 3, 4], size=12),
        xy.x_axis(type_="log", domain=(5, 180)),
        xy.y_axis(domain=(2.5, 4.5)),
    )
    index = c.figure().pick(0, 0)["index"]
    mount(page, "Log scatter · source row 2", c)
    caption(page, f"Before display, pick returned row {index}")
    data = dict(x=[0, 1], y=[2, 3], customer=[2**53, 2**53 + 1])
    f = mount(
        page,
        "Two distinct customer IDs",
        chart(
            xy.scatter("x", "y", key="customer", event_fields=["customer"], data=data, size=10),
            xy.x_axis(domain=(-0.2, 1.2)),
            xy.y_axis(domain=(1.8, 3.2)),
        ),
    )
    msg, _ = handle_message(f, dict(type="select", x0=-1, x1=2, y0=1, y1=4, include_rows=True))
    n = page.evaluate("s => new Set(JSON.parse(s).rows.map(r=>r.key)).size", json.dumps(msg))
    caption(page, f"Unique IDs parsed in Chromium = {n}")
    x = np.arange(300000.0)
    for action in ["SVG export", "unrelated append"]:
        c = chart(xy.scatter(x, np.sin(x / 12), density=True, size=6), xy.scatter([1, 2], [1, 2]))
        f = mount(page, "Active drill after " + action, c)
        msg, bufs = handle_message(
            f, dict(type="density_view", trace=0, x0=100123, x1=100223, y0=-1, y1=1, w=512, h=384)
        )
        page.evaluate(
            """([msg, bufs]) => {
            view.root.xy.applyState({ranges:{x:[100123,100223],y:[-1,1]}},{animate:false});
            view._onKernelMsg({...msg,seq:view.seq},bufs.map(s=>Uint8Array.from(atob(s), c=>c.charCodeAt(0))));
            view._drawNow();
        }""",
            [msg, list(map(b64, bufs))],
        )
        seq = msg["traces"][0]["drill_seq"]
        row = f.pick(0, 0, seq)
        if action == "SVG export":
            c.to_svg()
        else:
            c.append(1, [4], [6])
        current = f.pick(0, 0, seq)
        caption(page, f"Row {row['index']} → {current['index'] if current else 'None'}")


def main(label):
    if label not in {"before", "after"}:
        raise ValueError("Specify before or after")
    exe = subprocess.check_output(
        ["node", "-p", "require('playwright').chromium.executablePath()"], text=True
    )
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe.strip(), args=["--enable-unsafe-swiftshader"])
        for group in (windows, clicks, rows, semantics):
            page = b.new_page(viewport=dict(width=796, height=880))
            page.set_content(CSS)
            page.add_script_tag(path="python/xy/static/standalone.js")
            group(page)
            page.wait_for_timeout(500)  # Finish density handoff before taking the screenshot.
            page.locator("main").screenshot(
                path=Path(__file__).with_name(f"{group.__name__}-{label}.png")
            )
            page.close()
        b.close()


if __name__ == "__main__":
    main(sys.argv[1])
