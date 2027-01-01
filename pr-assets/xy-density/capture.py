"""Capture real XY density responses from each prepared revision with Python Playwright."""

from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from playwright.sync_api import sync_playwright

import xy
from xy import kernels
from xy._payload import _PayloadWriter

CSS = """<meta charset=utf-8><style>
body {margin:0;background:#eff2f6;font:14px system-ui;color:#163756}
main {display:grid;grid-template-columns:repeat(2, 440px);gap:12px;padding:12px}
section {background:white;border-radius:8px;padding:10px}
b,footer {display:block;margin:3px 4px}
footer {color:#185a91;font:13px ui-monospace,monospace}
</style><main></main>"""
MOUNT = """({title, caption, spec, blob, update}) => {
 const decode = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
 const section = document.querySelector('main').appendChild(document.createElement('section'));
 section.appendChild(document.createElement('b')).textContent = title;
 const host = section.appendChild(document.createElement('div'));
 section.appendChild(document.createElement('footer')).textContent = caption;
 const v = new xy.ChartView(host, spec, decode(blob), {send() {}, onMessage() {}});
 if (update) {
   const d = update.traces[0].density;
   v.root.xy.applyState({ranges:{x:d.x_range,y:d.y_range}}, {animate:false});
 }
 v._drawNow();
}"""


def b64(blob):
    return base64.b64encode(blob).decode()


def chart(*parts):
    return xy.chart(*parts, xy.modebar(show=False), width=420, height=215).figure()


def display(page, title, f, window=None, *, axis=0, caption=None):
    spec, blob = f.build_payload()
    update, buffers = None, []
    if window:
        update, buffers = f.density_view(0, *window, 512, 384)
        entry = update["traces"][0]
        d = entry["density"]
        raw = buffers[d["buf"]]
        # Repack just this reply as a first frame. This prevents an older
        # overview or point sample from covering the grid under test.
        pw = _PayloadWriter()
        texture = dict(d, buf=pw.ship_u8(np.frombuffer(raw, np.uint8)))
        if "rgba" in d:
            texture["rgba"] = pw.ship_u8(np.frombuffer(buffers[d["rgba"]], np.uint8))
        spec["columns"] = pw.columns
        spec["traces"][0]["density"] = texture
        blob = pw.blob()
    elif caption is None:
        entry = spec["traces"][0]
        d = entry["density"]
        col = spec["columns"][d["buf"]]
        offset = col["byte_offset"]
        raw = blob[offset : offset + col["len"]]
    if caption is None:
        grid = np.frombuffer(raw, np.uint8).reshape(d["h"], d["w"])
        n = np.count_nonzero(grid.any(axis=axis))
        caption = f"{entry['visible']:,} visible · {n} occupied {'rows' if axis else 'columns'}"
    print(title, caption)
    page.evaluate(
        MOUNT,
        dict(
            title=title,
            caption=caption,
            spec=spec,
            blob=b64(blob),
            update=update,
        ),
    )


def zoom(page):
    i = np.arange(2_000_000)
    x = 0.2405 + (i // 32 % 80) * 0.019 / 79
    y = 0.0001 + (i % 32) / 32
    x[:2] = y[:2] = [0, 1]
    xr, yr = (0.24, 0.26), (0, 1)
    for axis in ("x", "y"):
        for name, color in [("Counts", "#1961aa"), ("Mean color", i % 32 / 31)]:
            f = chart(
                xy.scatter(x, y, density=True, color=color),
                xy.x_axis(domain=xr),
                xy.y_axis(domain=yr),
            )
            display(page, f"{name} · zoom on {axis}", f, (*xr, *yr), axis=int(axis == "x"))
        x, y, xr, yr = y, x, yr, xr


def coordinates(page):
    y = np.tile(np.linspace(0.1, 0.9, 150000), 2)
    x = np.repeat([0.0, 1.0], 150000)
    display(
        page,
        "Fixed limits · x = 0 and 1",
        chart(xy.scatter(x, y, density=True), xy.x_axis(domain=(0, 1)), xy.y_axis(domain=(0, 1))),
    )
    origin = 1700000000.0
    f = chart(
        xy.scatter(
            np.repeat([origin, origin + 1], 1000000), np.linspace(0.0, 1.0, 2000000), density=True
        ),
        xy.x_axis(
            domain=(origin - 1, origin + 2),
            tick_values=[origin, origin + 1],
            tick_labels=["t", "t + 1 s"],
        ),
    )
    display(page, "Epoch timestamps · one second apart", f, (origin - 1, origin + 2, -0.1, 1.1))
    with tempfile.TemporaryDirectory() as temp:
        disk = np.memmap(Path(temp) / "x", np.float64, mode="w+", shape=(300000,))
        disk[:] = np.repeat([1.0, 10.0, 100.0], 100000)
        for title, values in [("Memory · log x", np.array(disk)), ("Disk · log x", disk)]:
            f = chart(xy.scatter(values, y, density=True), xy.x_axis(type_="log"))
            display(page, title, f, (0.5, 500, 0, 1))


def edges(page):
    x = np.array([0.125])
    p = kernels.pyramid_build(x, x, 0, 1, 0, 1, 4)
    try:
        for label, window, w, h in [
            ("Outside the left edge", (-0.25, 0.75, 0, 1), 6, 4),
            ("Outside the bottom edge", (0, 1, -0.25, 0.75), 4, 6),
        ]:
            grid, _ = kernels.pyramid_compose(p, *window, w, h)
            f = chart(xy.heatmap(grid.reshape(h, w)))
            display(
                page, label, f, caption=f"{np.count_nonzero(grid)} lit cells from one source cell"
            )
    finally:
        kernels.pyramid_free(p)


def main(label):
    if label not in {"before", "after"}:
        raise ValueError("Specify before or after")
    exe = subprocess.check_output(
        ["node", "-p", "require('playwright').chromium.executablePath()"], text=True
    )
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=exe.strip(), args=["--enable-unsafe-swiftshader"])
        for group in (zoom, coordinates, edges):
            page = b.new_page(viewport=dict(width=916, height=750))
            page.set_content(CSS)
            page.add_script_tag(path="python/xy/static/standalone.js")
            group(page)
            page.wait_for_timeout(600)
            page.locator("main").screenshot(
                path=Path(__file__).with_name(f"{group.__name__}-{label}.png")
            )
            page.close()
        b.close()


if __name__ == "__main__":
    main(sys.argv[1])
