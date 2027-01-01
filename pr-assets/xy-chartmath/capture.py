"""Use the same script from each checkout after building native and JS artifacts.

.venv/bin/python /path/to/capture.py before
.venv/bin/python /path/to/capture.py after

Append "anchor" to either command to capture only wind rose placement.
Use 6d154e59 for the pre-fix placement.
"""

import base64
import contextlib
import json
import subprocess
import sys
from pathlib import Path
from typing import TypedDict

import numpy as np

import xy
from xy.channel import handle_message


class ChartSize(TypedDict):
    width: int
    height: int


HERE = Path(__file__).resolve().parent
SIZE: ChartSize = {"width": 404, "height": 254}
DATA = [11, 14, 18, 23, 25, 31, 42, 44, 46, 48, 54, 60]
GROUP = ["East"] * 6 + ["West"] * 6
SECTIONS = {}


def card(section, title, build, caption=lambda _: "", probe=None):
    panel = dict(title=title, probe=probe)
    try:
        fig = build().figure()
        spec, buf = fig.build_payload()
        panel.update(spec=spec, buf=base64.b64encode(buf).decode(), caption=caption(fig))
        if probe == "exact":
            response = handle_message(fig, dict(type="pick", trace=1, index=0))
            assert response is not None
            panel["reply"] = response[0]
    except ValueError as exc:
        panel["error"] = str(exc)
    SECTIONS.setdefault(section, []).append(panel)


def rose(*children):
    return xy.wind_rose(
        [0, 0, 0, 90], [1, 1, 9, 1], *children, sectors=4, speed_bins=[2, 10], **SIZE
    )


def retry():
    chart = xy.chart(xy.line([0, 1, 2], [2, 1, 2], width=5), **SIZE)
    with contextlib.suppress(ValueError):
        chart.figure().line([1], [1, 2])
    chart.figure().line([0, 1, 2], [3, 4, 3], width=5)
    return chart


def hover():
    chart = xy.chart(
        xy.scatter([0, 1, 2], [2, 1, 2], size=16), xy.y_axis(domain=(0.5, 2.5)), **SIZE
    )
    chart.figure().set_mark_style(hover={"color": "blue"})
    with contextlib.suppress(ValueError):
        chart.figure().set_mark_style(hover={"color": "red"}, selected={"color": "#f9731"})
    return chart


card(
    "polar",
    "Equal slices with an angular label",
    lambda: xy.pie_chart(["East", "West"], [1, 1], xy.theta_axis(label="Bearing"), **SIZE),
    lambda fig: "Angular range " + str(fig.build_payload()[0]["x_axis"]["range"]),
)
card(
    "polar",
    "North and east with an angular label",
    lambda: rose(xy.theta_axis(label="Bearing")),
    lambda fig: "Zero at " + fig.build_payload()[0]["x_axis"]["theta_zero"],
)
card("polar", "North with two slow and one fast sample", rose, probe="rose")
card("anchor", "Local tooltip for the outer band", rose, probe="local")
card("anchor", "After the exact count arrives", rose, probe="exact")
card(
    "polar",
    "Three spokes, three keys and three baselines",
    lambda: xy.radar_chart(
        ["Wind", "Rain", "Sun"],
        xy.area([2, 3, 4], base=[0.1, 0.2, 0.3], key=["W", "R", "S"]),
        xy.animation(match="key", duration=0),
        **SIZE,
    ),
    lambda fig: "Spoke keys " + str(fig.traces[0].row_keys),
)
card(
    "distributions",
    "Horizontal box plot",
    lambda: xy.chart(xy.box(DATA, group=GROUP, orientation="horizontal"), **SIZE),
)
card(
    "distributions",
    "Horizontal violin plot",
    lambda: xy.chart(xy.violin(DATA, group=GROUP, orientation="horizontal", bins=12), **SIZE),
)
card("distributions", "Four-bin violin", lambda: xy.chart(xy.violin(DATA, bins=4), **SIZE))
card(
    "distributions",
    "One series named Actual",
    lambda: xy.chart(
        xy.bar(["Apr", "May", "Jun"], [[5, 8, 6]], series=["Actual"]), xy.legend(), **SIZE
    ),
    lambda fig: "Series " + str(fig.traces[0].name),
)
card(
    "histograms",
    "Three samples at 0.29 with bin width 0.01",
    lambda: xy.chart(
        xy.histogram([0.29] * 3, bins=100, range=(0, 1)),
        xy.x_axis(domain=(0.27, 0.31), tick_values=[0.27, 0.28, 0.29, 0.30, 0.31], format=".2f"),
        **SIZE,
    ),
    lambda fig: (
        "Left edge of occupied bin "
        + str(fig.traces[0].x0.values[fig.traces[0].y1.values.argmax()])
    ),
)
card(
    "histograms",
    "Density with no samples inside the range",
    lambda: xy.chart(xy.histogram([5], bins=2, range=(0, 1), density=True), **SIZE),
)
card(
    "weights",
    "Equal pie weights of 1e308",
    lambda: xy.pie_chart(["A", "B"], [1e308, 1e308], show_values=False, **SIZE),
)
card(
    "weights",
    "Normalized stacks with two equal weights",
    lambda: xy.chart(
        xy.bar(["1e308", "1"], [[1e308, 1], [1e308, 1]], mode="normalized"),
        xy.legend(show=False),
        **SIZE,
    ),
)
for weight in (1e308, 1e-320):
    card(
        "weights",
        f"Two equal flows of {weight}",
        lambda w=weight: xy.sankey_chart([("A", "C", w), ("B", "D", w)], **SIZE),
    )
for mode in ("stacked", "normalized"):
    card(
        "segments",
        f"Missing first segment in a {mode} bar",
        lambda m=mode: xy.chart(
            xy.bar(["Missing", "Complete"], [[np.inf, 1], [1, 1], [2, 4]], mode=m),
            xy.legend(show=False),
            **SIZE,
        ),
    )
for width in (0.2, 0.4):
    card(
        "segments",
        f"Three layers with node width {width}",
        lambda w=width: xy.sankey_chart([("A", "B", 2), ("B", "C", 2)], node_width=w, **SIZE),
    )
card(
    "recovery",
    "Add a second line after an invalid attempt",
    retry,
    lambda fig: "Second color " + fig.traces[1].style["color"],
)
card(
    "recovery",
    "Keep blue hover after a rejected update",
    hover,
    lambda fig: "Hover color " + fig.mark_style["hover"]["color"],
    probe="hover",
)

if len(sys.argv) == 3:
    SECTIONS = {sys.argv[2]: SECTIONS[sys.argv[2]]}
subprocess.run(
    ["node", HERE / "capture.cjs", sys.argv[1]],
    input=json.dumps(SECTIONS, allow_nan=False),
    check=True,
    text=True,
)
