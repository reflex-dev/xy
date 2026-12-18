"""Capture the current built checkout's native exports and browser charts."""

import base64
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

import xy

OUT = Path(__file__).resolve().parent


def chart(*items):
    return xy.chart(*items, width=445, height=218)


def axis(lo, hi, **options):
    return chart(xy.line([lo, hi], [0, 1]), xy.x_axis(domain=(lo, hi), **options))


def colorbar():
    return chart(
        xy.scatter([0, 1, 2], [0, 1, 2], color=[1, 1.0000005, 1.000001], size=18),
        xy.colorbar(ticks=[1, 1.000001]),
    )


def area(log=True):
    options = (
        {"type_": "log", "domain": (0.1, 150), "nonpositive": "clip"} if log else {"margin": 0.05}
    )
    return chart(
        xy.area([1, 2, 3], [1, 10, 100], color="#257dba", opacity=0.8),
        xy.y_axis(**options),
    )


def masked(mark):
    return chart(
        mark([1, 2, 3], [1, 10, 100], **({"yerr": 1} if mark is xy.errorbar else {})),
        xy.y_axis(type_="log", domain=(0.1, 150), nonpositive="mask"),
    )


def encode(data):
    return base64.b64encode(data).decode()


def render(title, example, mode="svg"):
    item = {"title": title}
    try:
        c = example()
        if mode == "browser":
            spec, data = c.figure().build_payload()
            item.update(spec=spec, data=encode(data))
        elif mode == "png":
            item["src"] = "data:image/png;base64," + encode(c.to_png(scale=1))
        else:
            svg = c.to_svg()
            item["src"] = "data:image/svg+xml;base64," + encode(svg.encode())
            if mode == "mask":
                count = sum(
                    v.lower() == "nan"
                    for node in ET.fromstring(svg).iter()
                    for v in node.attrib.values()
                )
                item["title"] += f" · {count} NaN attributes"
            elif mode == "baseline":
                item["title"] += f" · y range {c.figure().y_range()}"
    except Exception as exc:
        item["error"] = f"{type(exc).__name__}\n{exc}"
    return item


def capture(stage):
    dates = np.array(["9997-01-01", "9999-12-01"], dtype="datetime64[ms]")
    sheets = {
        "precision": [
            render(
                "Fractional tick origin · SVG", lambda: axis(0, 3, tick_values=[0.25, 1.25, 2.25])
            ),
            render(
                "Currency on a log axis · SVG",
                lambda: axis(0.001, 0.1, type_="log", format="EUR .0f"),
            ),
            render("Billionth-wide view · SVG", lambda: axis(1, 1 + 1e-9, tick_count=4)),
            render(
                "Round half steps · WebGL",
                lambda: axis(-3, 3, tick_values=[-2.5, -1.5, -0.5, 0.5, 1.5, 2.5], format=",.0f"),
                "browser",
            ),
        ],
        "area": [
            render("Log area · native PNG", area, "png"),
            render("Log area · WebGL", area, "browser"),
            render("Area with margin · SVG", lambda: area(False), "baseline"),
            render("Area with margin · WebGL", lambda: area(False), "browser"),
        ],
        "mask": [
            render("Bar", lambda: masked(xy.bar), "mask"),
            render("Stem", lambda: masked(xy.stem), "mask"),
            render("Error bars", lambda: masked(xy.errorbar), "mask"),
            render(
                "Horizontal bar",
                lambda: chart(
                    xy.bar([1, 2, 3], [1, 10, 100], orientation="horizontal"),
                    xy.x_axis(type_="log", domain=(0.1, 150), nonpositive="mask"),
                ),
                "mask",
            ),
        ],
        "bounds": [
            render(
                "Calendar through 9999 · SVG",
                lambda: chart(xy.line(dates, [1, 2]), xy.x_axis(domain=tuple(dates.astype(float)))),
            ),
            render("Upper log decade · SVG", lambda: axis(1e307, 1.1e308, type_="log")),
            render("Colorbar endpoints · SVG", colorbar),
            render("Colorbar endpoints · WebGL", colorbar, "browser"),
        ],
    }
    jobs = [[str(OUT / f"{name}-{stage}.png"), items] for name, items in sheets.items()]
    subprocess.run(
        [
            "node",
            "-e",
            """
const { chromium } = require("playwright");
const jobs = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({args:["--enable-unsafe-swiftshader"]});
  try {
    for (const [path, items] of jobs) {
      const page = await browser.newPage({viewport:{width:929,height:553}});
      await page.setContent(`<style>
        body{background:#e2e6eb;margin:0;padding:1px;display:grid;grid-template-columns:1fr 1fr;
          gap:1px;font:17px Arial;color:#162536;text-align:center}
        section{height:275px;background:white} b{display:block;line-height:44px}
        section>div{width:445px;height:218px;margin:auto;position:relative}
        pre{padding:20px;white-space:pre-wrap;color:#b13237}
      </style>`);
      await page.addScriptTag({path:"python/xy/static/standalone.js"});
      await page.evaluate(async items => {
        for (const {title, src, error, spec, data} of items) {
          const section = document.createElement("section");
          const heading = document.createElement("b");
          heading.textContent = title;
          const box = document.createElement("div");
          section.append(heading, box);
          document.body.appendChild(section);
          if (error) {
            const pre = document.createElement("pre");
            pre.textContent = error;
            box.appendChild(pre);
          } else if (src) {
            const img = new Image();
            img.src = src;
            box.appendChild(img);
            await img.decode();
          } else {
            const view = window.xy.renderStandalone(box, spec, Uint8Array.from(atob(data), c => c.charCodeAt(0)));
            view._drawNow();
          }
        }
        await document.fonts.ready;
        await new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok)));
      }, items);
      await page.screenshot({path});
      await page.close();
    }
  } finally { await browser.close(); }
})();
""",
        ],
        input=json.dumps(jobs),
        text=True,
        check=True,
    )


if __name__ == "__main__":
    if sys.argv[1:] not in (["before"], ["after"]):
        raise SystemExit("Pass before or after")
    capture(sys.argv[1])
