"""Run with the target checkout's Python from its root after both builds.

Pass before or after to save that checkout's renders beside this script.
"""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

import xy.pyplot as plt

plt.set_mode("native")
OUT = Path(__file__).resolve().parent
(STAGE,) = sys.argv[1:]
if STAGE not in {"before", "after"}:
    raise ValueError("Choose before or after")


def save(fig, name):
    fig.subplots_adjust(
        left=0.1,
        right=0.96,
        top=0.86 if name == "validation" else 0.91,
        bottom=0.09,
        hspace=0.44,
        wspace=0.32,
    )
    fig.savefig(OUT / f"{name}-{STAGE}.png")
    plt.close(fig)


class Shift:
    def transform(self, points):
        return points + [6.0, 4.0]


def hexbins(ax):
    ax.hexbin(
        [1, 10, 100, 1000],
        [1] * 4,
        C=[1, 2, 3, 4],
        gridsize=(3, 2),
        xscale="log",
        cmap="plasma",
    )
    ax.set_xlim(0.25, 4000)
    ax.set_ylim(0.96, 1.04)
    ax.set_title("One sample per decade")


def distributions():
    fig, axes = plt.subplots(2, 2, figsize=(8, 5.5))
    ax = axes[0, 0]
    ax.hist(
        np.array([[0, 1], [1, 0]]),
        weights=np.array([[1, 2], [8, 4]]),
        bins=[-0.5, 0.5, 1.5],
    )
    ax.set_ylim(0, 9)
    ax.set_title("Weights by column")
    ax = axes[0, 1]
    ax.ecdf([1, 4, 9], weights=[1, 2, 3], orientation="horizontal", linewidth=2.5)
    ax.set_title("Horizontal ECDF")
    hexbins(axes[1, 0])
    ax = axes[1, 1]
    ax.scatter([1, 2, 3], [1, 2, 1], c=[0, 1, 2], s=150, transform=Shift())
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 7)
    ax.set_title("Translate points by (6, 4)")
    save(fig, "distributions")


def colors():
    fig, axes = plt.subplots(2, 2, figsize=(8, 5.5))
    axes[0, 0].imshow(np.arange(9).reshape(3, 3), vmin=-8, aspect="auto")
    axes[0, 0].set_title("Image with lower limit -8")
    axes[0, 1].specgram(
        np.random.default_rng(0).normal(size=256),
        NFFT=16,
        noverlap=8,
        vmax=35,
    )
    axes[0, 1].set_title("Spectrogram with upper limit 35")
    for ax, options, title in (
        (axes[1, 0], dict(vmax=5), "Mesh with upper limit 5"),
        (axes[1, 1], dict(shading="gouraud"), "Gouraud shading"),
    ):
        ax.tripcolor(
            [0, 1, 0, 1], [0, 0, 1, 1], [0, 1, 2, 3], triangles=[[0, 1, 2], [1, 2, 3]], **options
        )
        ax.set_title(title)
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)
    save(fig, "color")


def spectra():
    fig, axes = plt.subplots(2, 2, figsize=(8, 5.5))
    for ax, n in zip(axes[0], [16, 64], strict=True):
        ax.magnitude_spectrum(np.ones(16), pad_to=n, linewidth=2.5)
        ax.set_title(f"Unit signal with FFT length {n}")
        ax.set_ylim(-0.03, 1.08)
    signal = np.random.default_rng(12).normal(size=16)
    for ax, plot, label in (
        (axes[1, 0], axes[1, 0].angle_spectrum, "Angle"),
        (axes[1, 1], axes[1, 1].phase_spectrum, "Phase"),
    ):
        plot(signal, pad_to=32, linewidth=2.0)
        ax.set_title(f"{label} with 2x padding")
    save(fig, "spectrum")


def validation():
    fig, axes = plt.subplots(1, 2, figsize=(9, 2.8))
    x, y = np.random.default_rng(13).normal(size=(2, 128))
    complex_signal = np.exp(2j * np.pi * np.arange(16) / 4)
    for ax, plot, signal, nfft, title in (
        (axes[0], axes[0].cohere, (x, y), 128, "Coherence from one window"),
        (axes[1], axes[1].psd, (complex_signal,), 8, "Power of a complex signal"),
    ):
        ax.set_title(title)
        try:
            plot(*signal, NFFT=nfft)
        except (ValueError, NotImplementedError) as exc:
            # Display the raised exception in place of the rejected curve.
            ax.text(0.5, 0.58, type(exc).__name__, ha="center", color="#ad3115")
            msg = str(exc).split(". Try")[0]
            ax.text(0.5, 0.4, msg, ha="center", fontsize=9)
            ax.set_xlim(0, 1)
            ax.set_ylim(0, 1)
            ax.set_axis_off()
        else:
            if nfft == 128:
                ax.set_ylim(0, 1.1)
    save(fig, "validation")


def browser():
    _, ax = plt.subplots()
    hexbins(ax)
    article = ax._build_chart(500, 260).to_html()
    subprocess.run(
        [
            "node",
            "-e",
            """
const {chromium} = require("playwright");
const [html, path] = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
(async () => {
  const browser = await chromium.launch({args:["--enable-unsafe-swiftshader"]});
  try {
    const page = await browser.newPage({viewport:{width:500,height:260}});
    await page.setContent(html);
    await page.waitForSelector("canvas", {timeout:5000});
    await page.evaluate(() => document.fonts.ready);
    await page.evaluate(() => new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok))));
    await page.screenshot({path});
  } finally { await browser.close(); }
})();
""",
        ],
        input=json.dumps([article, str(OUT / f"browser-{STAGE}.png")]),
        text=True,
        check=True,
    )


if __name__ == "__main__":
    distributions()
    colors()
    spectra()
    validation()
    browser()
