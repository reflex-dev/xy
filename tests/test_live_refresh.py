"""Exercise the shipped renderer with local widget, linked and standalone updates."""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

import xy
from xy.channel import handle_message
from xy.export import find_chromium


def _pack(c):
    spec, data = c.figure().build_payload()
    return dict(spec=spec, data=base64.b64encode(data).decode())


def _frames(*, animate=False, link_group=None):
    parts = [
        xy.scatter([1, 2], [1, 2], size=13, color="#0057ab"),
        xy.scatter([1, 2], [16, 11], size=13, color="#dd6011", y_axis="y2"),
        xy.y_axis(id="y2", side="right", domain=(10, 20) if link_group else None),
    ]
    if animate:
        parts.append(xy.animation(match="append", duration=40))
    if link_group:
        parts.extend(
            [
                xy.x_axis(domain=(0, 5)),
                xy.y_axis(domain=(0, 4)),
            ]
        )
    widget = xy.chart(*parts, width=360, height=220, link_group=link_group).widget()
    frames = []

    def capture(key=None):
        frames.append(
            dict(spec=widget.spec, buffers=[base64.b64encode(v).decode() for v in widget.buffers])
        )

    try:
        capture()
        widget.send_state = capture
        with widget.hold_sync():
            widget.append(0, [4], [3])
            widget.append(1, [3], [15])
        if link_group:
            widget.append(0, [3], [2])
    finally:
        widget.close()
    return frames


def _chart(*children, **opts):
    return xy.chart(*children, width=360, height=220, **opts)


def _points(start=0, step=1):
    x = start + np.arange(1, 4) * step
    return _pack(
        _chart(
            xy.scatter(x, x, size=13),
            xy.x_axis(domain=(start, start + 4)),
            xy.y_axis(domain=(start, start + 4)),
        )
    )


def _density(center):
    rng = np.random.default_rng(17)
    x, y = rng.normal(center, 0.11, (2, 5000))
    return _pack(
        _chart(
            xy.scatter(x, y, density=True),
            xy.x_axis(domain=(0, 10)),
            xy.y_axis(domain=(0, 10)),
        )
    )


def _line(*, secondary=False):
    axis = "x2" if secondary else "x"
    x = np.arange(100_000.0)
    children = [xy.line(x, np.sin(x / 5), x_axis=axis, color="#0057ab"), xy.tooltip(mode="x")]
    if secondary:
        children += [xy.x_axis(id="x2", side="top"), xy.x_axis(domain=(0, 1))]
    chart = _chart(*children)
    data = _pack(chart)
    lo, hi = (0, 1) if secondary else (90000, 90010)
    message, buffers = handle_message(
        chart.figure(),
        dict(type="view", x0=lo, x1=hi, ranges={axis: [90000, 90010]}, px=300),
    )
    data.update(reply=message, buffers=[base64.b64encode(v).decode() for v in buffers])
    return data


def _inputs(group):
    if group == "navigation":
        return dict(
            direct=_frames(link_group="direct"),
            animated=_frames(animate=True, link_group="animated"),
        )
    if group == "append":
        return dict(batch=_frames(), animated=_frames(animate=True))
    if group == "selection":
        x = [1, 2, 3, 4]
        return dict(
            initial=_points(),
            changed=_points(step=0.25),
            cats=_pack(_chart(xy.scatter(x, x, color=["A", "B", "A", "B"], size=14), xy.legend())),
            mixed=_pack(_chart(xy.scatter(x, x, size=14), xy.line(x, x))),
        )
    if group == "history":
        return dict(initial=_points(), replaced=_points(100))
    if group == "links":
        from xy import pyplot as plt

        fig, axes = plt.subplots(2, 2, sharex="col", sharey="row")
        try:
            for ax in axes.ravel():
                ax.plot([0, 1, 2, 3], [0, 1, 2, 3])
            panels = [_pack(c) for c in fig._charts()]
            for panel in panels:
                panel["spec"].update(width=360, height=220)
            return dict(panels=panels)
        finally:
            plt.close(fig)
    return dict(
        old=_density(2.5),
        new=_density(7.5),
        line=_line(),
        secondary=_line(secondary=True),
        linked=_pack(
            _chart(
                xy.scatter([1, 2, 3], [10, 16, 20], size=13, y_axis="y2"),
                xy.y_axis(id="y2", side="right"),
                link_group="test",
                link_axes=("x", "y2"),
            )
        ),
    )


def document(group):
    from xy.widget import bundled_js

    js = Path(__file__).with_name("live_refresh.js").read_text()
    return f"""<!DOCTYPE html><meta charset="utf-8"><body><style>
        body {{margin:0; background:#eff2f6; font:14px system-ui; color:#143451}}
        main {{display:grid;grid-template-columns:repeat(2, 380px);gap:12px;width:max-content;padding:12px}}
        section {{background:white; border-radius:8px; padding:10px;}}
        b {{display:block; margin:2px 4px 6px}}
        .host {{width:360px; height:220px}}
    </style><main></main><script>{bundled_js("standalone")}</script><script>
    {js}
    run({json.dumps(group)}, {json.dumps(_inputs(group))})
      .then(result => document.body.dataset.live = JSON.stringify(result))
      .catch(e => document.body.dataset.liveError = e.stack || e.message);
    </script>"""


@pytest.mark.parametrize(
    "group", ["append", "navigation", "selection", "history", "links", "refine"]
)
def test_live_refresh(tmp_path, group):
    from conftest import run_browser_probe

    chrome = find_chromium()
    if chrome is None:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("XY_REQUIRE_BROWSER is set but no Chromium installation was found")
        pytest.skip("Chromium unavailable")
    result = run_browser_probe(
        chrome, document(group), tmp_path / "live.html", "data-live", label=group
    )
    assert result and all(result.values()), result


if __name__ == "__main__":
    print(document(sys.argv[1]))
