"""Run from each built checkout using its own XY installation and bundles.

.venv/bin/python /path/to/capture.py before
.venv/bin/python /path/to/capture.py after
"""

import base64
import json
import subprocess
import sys
from pathlib import Path

import xy

HERE = Path(__file__).resolve().parent
AXES = (xy.x_axis(domain=(0, 7)), xy.y_axis(domain=(0, 7)))
DATA = {
    "x": [1, 2, 3, 4, 5, 6],
    "y": [1, 3, 2, 5, 4, 6],
    "group": ["East", "West"] * 3,
    "id": list("ABCDEF"),
}


def panel(fig, caption):
    spec, buf = fig.build_payload()
    return dict(spec=spec, buf=base64.b64encode(buf).decode(), caption=caption)


def membership():
    rows = {"x": range(1, 7), "y": range(1, 7), "group": DATA["group"]}
    grid = xy.facet_chart(
        xy.scatter("x", "y", size=13), *AXES, data=rows, by="group", cols=2, width=752, height=204
    ).figure()
    return [panel(fig, f"x = {fig.traces[0].x.values.tolist()}") for fig in grid.figures]


def events():
    calls = []
    mark = xy.scatter("x", "y", key="id", animation=False, data=DATA, size=13)
    grid = xy.facet_chart(
        mark, *AXES, by=DATA["group"], on_click=calls.append, cols=2, width=752, height=204
    ).figure()
    results = []
    for fig, widget in zip(grid.figures, grid.widget(), strict=True):
        try:
            calls.clear()
            widget._on_custom_msg(widget, dict(type="click", trace=0, index=0), [])
            key = fig.pick(0, 0).get("key")
            results.append(
                panel(
                    fig,
                    f"Key {key}   Clicks {len(calls)}   Panel "
                    + (calls[0]["facet"] if calls else "—"),
                )
            )
        finally:
            widget.close()
    return results


def plugin():
    mark = xy.scatter("x", "y", key="id", aria_label="id", event_fields=["id"], size=13)
    xy.register_mark(xy.MarkPlugin(name="sample", build=lambda ctx: [mark]))
    try:
        results = []
        for child, name in ((mark, "Direct"), (xy.mark("sample"), "Plugin")):
            fig = xy.chart(child, *AXES, data=DATA, title=name, width=370, height=204).figure()
            row = fig.pick(0, 0)
            names = fig.build_payload()[0]["traces"][0].get("aria_label", [])
            results.append(
                panel(
                    fig,
                    f"Key {row.get('key')}   ID {row.get('fields', {}).get('id')}   "
                    f"Labels {len(names)}",
                )
            )
        return results
    finally:
        xy.unregister_mark("sample")


def linking():
    try:
        grid = xy.facet_chart(
            xy.scatter("x", "y", size=13),
            *AXES,
            data=DATA,
            by="group",
            link=None,
            link_select=True,
            cols=2,
            width=752,
            height=204,
        ).figure()
    except ValueError as exc:
        return str(exc)
    return [panel(fig, "") for fig in grid.figures]


subprocess.run(
    ["node", HERE / "capture.cjs", sys.argv[1]],
    input=json.dumps(
        [
            ["membership", "Facet a range column by alternating rows", membership()],
            ["events", "Click the first point in each panel", events()],
            ["plugin", "Read the first point and count accessible labels", plugin()],
            ["link", "Zoom the first panel, then share a selection", linking()],
        ]
    ),
    text=True,
    check=True,
)
