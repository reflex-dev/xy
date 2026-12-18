"""Run from each checkout, including the shared baseline, with its own .venv.

    .venv/bin/python /path/to/capture.py before
    .venv/bin/python /path/to/capture.py after

For the callback regression, run with lifecycle-before on a25a30b4
and lifecycle-after on the fixed checkout.

Output files sit beside this script. Build XY and install npm dependencies first.
"""

import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import numpy as np

import reflex_xy as rxy
import xy
from reflex_xy.namespace import XYNamespace
from reflex_xy.plan import build_plan
from reflex_xy.registry import registry

HERE = Path(__file__).resolve().parent
AXES = (xy.x_axis(domain=(0, 4)), xy.y_axis(domain=(0, 4)))


def chart(x, y):
    return xy.chart(xy.scatter(x, y, color="#1169ba", size=12), *AXES, width=330, height=172)


def frame(body):
    return {
        **body,
        "buffers": [base64.b64encode(buf).decode("ascii") for buf in body.get("buffers", [])],
    }


async def run():
    if sys.argv[1].startswith("lifecycle-"):
        animated = xy.chart(
            xy.scatter([1, 2, 3], [4, 5, 6]), xy.animation(duration=70, enabled=True)
        )
        spec, blob = animated.figure().build_payload()
        payload = frame(dict(fig="live", spec=spec, buffers=[blob], version=1))
        capture(dict(cards=[], payload=payload, lifecycle=True))
        return
    cards = []

    def card(title, figure, caption=None):
        spec, buf = figure.build_payload()
        x = figure.traces[0].x.values.tolist()
        cards.append([title, frame(dict(spec=spec, buffers=[buf])), caption or f"x = {x}"])

    original = chart([0.5], [1])
    first, peer = rxy.register(original), rxy.register(original)
    registry.attach_loop(asyncio.get_running_loop())
    pending = asyncio.all_tasks()
    x, y = [2], [3]
    rxy.append(first, x=x, y=y)
    x[0], y[0] = 3.5, 1
    rxy.append(first, x=x, y=y)
    other = rxy.register(chart([0.5], [1]))
    rxy.append(other, x=[1], y=[2])
    registry.publish(other.token, chart([3.5], [3]).figure(), broadcast=False)
    await asyncio.gather(*(asyncio.all_tasks() - pending))
    card("Two queued samples", registry.get(first.token).figure)
    card("Untouched second handle", registry.get(peer.token).figure)
    card("Replacement chart", registry.get(other.token).figure)

    plan = build_plan(
        "scatter_chart", (xy.scatter("x", "y", size=12), *AXES), {"width": 330, "height": 172}
    )
    values = {"x": [0.5, 2, 3.5], "y": [1, 3, 1]}
    columns = registry.publish_columns("demo", values).columns
    values["x"][0] = 2.5
    card("Published columns", plan.bind(columns).figure())
    plan.bind(columns).children[0].props["size"] = 32
    next_bind = plan.bind(values).figure()
    size = next_bind.build_payload()[0]["traces"][0]["size"]["size"]
    card("Later plan binding", next_bind, f"Marker size = {size}")

    def customer(name):
        data = {"x": [0.5, 2, 3.5], "y": [1, 3, 1], "account": [name] * 3}
        return rxy.inline(
            xy.chart(
                xy.scatter("x", "y", event_fields=["account"], size=12),
                *AXES,
                data=data,
                width=330,
                height=172,
            )
        )

    token = customer("A").token
    customer("B")
    entry = registry.get(token)
    customer_id = entry.figure.pick(0, 1)["fields"]["account"]
    ns = XYNamespace(registry)
    ns.emit = AsyncMock()
    ns.enter_room = ns.leave_room = AsyncMock()
    ns._is_connected = lambda sid: True
    mount = dict(fig=token, mid="first")
    await ns.on_sub("visitor", mount)
    await ns.on_msg("visitor", dict(**mount, m=dict(type="legend_toggle", trace=0, hidden=True)))
    await ns.on_unsub("visitor", mount)
    mount["mid"] = "second"
    await ns.on_sub("visitor", mount)
    await ns.on_msg("visitor", dict(**mount, m=dict(type="select", x0=0, x1=4, y0=0, y1=4)))
    count = ns.emit.await_args.args[1]["message"]["total"]
    card(
        "Account A after remount",
        entry.figure,
        f"Pick = {customer_id}   /   Selected = {count} of 3",
    )

    xs = np.arange(20_000, dtype=float)
    lines = [xy.line(xs, n * 2 + np.sin(xs / 3 + n)) for n in range(6)]
    token = registry.register(xy.line_chart(*lines, width=700, height=315).figure())
    await ns._send_payload("visitor", token, registry.get(token), px=700)
    payload = frame(ns.emit.await_args.args[1])
    await ns.on_msg("visitor", dict(fig=token, m=dict(type="view", seq=1, x0=30, x1=100, px=700)))
    kind, body = ns.emit.await_args.args
    capture(dict(cards=cards, payload=payload, event=kind, body=frame(body)))


def capture(result):
    subprocess.run(
        ["node", HERE / "capture.cjs", sys.argv[1]], input=json.dumps(result), text=True, check=True
    )


if __name__ == "__main__":
    asyncio.run(run())
