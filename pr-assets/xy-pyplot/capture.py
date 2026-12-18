"""Run from either built checkout with 'before' or 'after' as argument.

Each example exports the live XY Figure as SVG. Chromium renders four exports,
their observed return values and any raised exceptions on each page.
"""

import base64
import html
import json
import subprocess
import sys
from contextlib import suppress
from io import BytesIO
from pathlib import Path

import xy.pyplot as plt

plt.set_mode("native")
OUT = Path(__file__).resolve().parent
SIZE = (4.1, 2.45)
BLUE, RED = "#126aa2", "#dd3851"


def stale_close():
    old = plt.figure(7, figsize=SIZE)
    plt.close(old)
    current = plt.figure(7, figsize=SIZE)
    current.gca().plot([1, 3, 2], color=BLUE)
    plt.close(old)
    opened = plt.get_fignums()
    return plt.gcf(), f"Open figures {opened}"


def activation():
    for num in (1, 2, 3, 1, 2):
        plt.figure(num, figsize=SIZE)
    plt.close()
    plt.plot([1, 3, 2], color=BLUE)
    return plt.gcf(), f"Plotted on figure {plt.gcf().number}"


def invalid():
    plt.figure(1, figsize=SIZE)
    plt.plot([1, 3, 2], color=BLUE)
    rejected = 0
    for _ in range(2):
        try:
            plt.figure(7, layout="typo", figsize=SIZE)
        except ValueError:
            rejected += 1
    return plt.gcf(), f"{rejected}/2 rejected. Open figures {plt.get_fignums()}"


def clear_numbered():
    original = plt.figure(7, figsize=SIZE)
    plt.plot([1, 3, 2], color=RED)
    fig, ax = plt.subplots(num=7, clear=True)
    ax.plot([2, 1, 4], color=BLUE)
    return fig, f"Same figure = {original is fig}. Lines = {len(ax.lines)}"


def twin(remove=False):
    fig, ax = plt.subplots(figsize=SIZE)
    ax.plot([1, 2, 1], color=BLUE)
    other = ax.twinx()
    other.plot([103, 101, 102], color=RED)
    counts = len(ax.lines), len(other.lines)
    if remove:
        other.remove()
    else:
        other.clear()
    return fig, f"Initial line counts {counts}"


def active_image():
    fig, (left, right) = plt.subplots(1, 2, figsize=SIZE)
    fig.subplots_adjust(wspace=0.4)
    plt.sca(left)
    first = plt.imshow([[0, 1], [2, 3]])
    plt.sca(right)
    plt.imshow([[10, 11], [12, 13]])
    plt.sca(left)
    plt.clim(0, 2)
    return fig, f"Color limits applied to {'left' if plt.gci() is first else 'right'} image"


def clear_image():
    plt.figure(figsize=SIZE)
    plt.imshow([[0, 1], [2, 3]])
    plt.cla()
    return plt.gcf(), f"Current image = {'none' if plt.gci() is None else 'removed image'}"


def offsets():
    fig, ax = plt.subplots(figsize=SIZE)
    points = ax.scatter([1, 2], [3, 4], color=BLUE, s=80)
    ax.set_xlim(0, 10)
    with suppress(IndexError, ValueError):
        points.set_offsets([[9], [8]])
    return fig, f"Original x = [1, 2]. Now {points.get_offsets()[:, 0].tolist()}"


def shared_axes():
    fig, (removed, left, right) = plt.subplots(1, 3, figsize=SIZE, sharex=True)
    fig.subplots_adjust(wspace=0.55)
    for ax in (left, right):
        ax.plot([0, 1, 2, 3], [2, 1, 3, 2], color=BLUE)
    removed.set_xlim(0, 3)
    removed.remove()
    removed.set_xlim(90, 110)
    return fig, f"Live x limits {left.get_xlim()}"


def inset():
    fig, ax = plt.subplots(figsize=SIZE)
    child = ax.inset_axes([0.35, 0.5, 0.5, 0.4])
    child.plot([2, 1, 4], color=RED)
    ax.clear()
    ax.plot([3, 1, 2], color=BLUE)
    return fig, f"Remaining panels = {len(fig.axes)}"


def grid():
    fig, (removed, live) = plt.subplots(1, 2, figsize=SIZE)
    live.plot([3, 1, 2], color=BLUE)
    removed.remove()
    return fig, f"Horizontal plot origin = {live.get_position().x0:.2f}"


def card(title, example):
    plt.close("all")
    try:
        fig, observation = example()
        svg = BytesIO()
        fig.savefig(svg, format="svg")
        source = base64.b64encode(svg.getvalue()).decode()
        content = (
            f'<img src="data:image/svg+xml;base64,{source}"><div>{html.escape(observation)}</div>'
        )
    except Exception as exc:
        content = f"<pre>{type(exc).__name__}\n{html.escape(str(exc))}</pre>"
    return f"<section><b>{html.escape(title)}</b>{content}</section>"


def capture(stage):
    pages = {
        "figures": [
            ("Close an old figure after reusing 7", stale_close),
            ("Activate 1, 2, 3, 1, 2 and close 2", activation),
            ("Request invalid layout twice", invalid),
            ("Clear figure 7 and draw a fresh line", clear_numbered),
        ],
        "ownership": [
            ("Clear the red right axis", twin),
            ("Remove the red right axis", lambda: twin(True)),
            ("Select the left image and set its limits", active_image),
            ("Clear the only image", clear_image),
        ],
        "mutation": [
            ("Reject a single-column scatter update", offsets),
            ("Set limits on a removed shared panel", shared_axes),
            ("Clear the parent of a red inset", inset),
            ("Export after removing the left panel", grid),
        ],
    }
    style = """<style>
    body{background:#e5e7eb;margin:0;padding:1px;display:grid;grid-template-columns:1fr 1fr;
         gap:1px;font:17px Arial;color:#162536;text-align:center}
    section{height:320px;background:white} b{display:block;line-height:40px}
    img{width:410px;height:245px;display:block;margin:auto}
    div{line-height:35px;color:#485564} pre{padding:20px;white-space:pre-wrap;color:#b13237}
    </style>"""
    renders = [
        [style + "".join(card(*item) for item in items), str(OUT / f"{name}-{stage}.png")]
        for name, items in pages.items()
    ]
    subprocess.run(
        [
            "node",
            "-e",
            """
const { chromium } = require("playwright");
const renders = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:865,height:643}});
    for (const [html, path] of renders) {
      await page.setContent(html);
      await page.evaluate(() => Promise.all(Array.from(document.images, img => img.decode())));
      await page.screenshot({path});
    }
  } finally { await browser.close(); }
})();
""",
        ],
        input=json.dumps(renders),
        text=True,
        check=True,
    )


if __name__ == "__main__":
    if sys.argv[1:] not in (["before"], ["after"]):
        raise SystemExit("Pass before or after")
    capture(sys.argv[1])
