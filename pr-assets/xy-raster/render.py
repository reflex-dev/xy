"""Run against each checkout's native release build with before or after."""

import sys
from pathlib import Path

import xy


def examples():
    yield (
        "markers",
        xy.chart(
            *(
                xy.scatter(
                    [i], [1], symbol=s, color="#1e6091", size=56, stroke="#1e6091", stroke_width=6
                )
                for i, s in enumerate(["plus_line", "horizontal_line", "vertical_line", "x_line"])
            ),
            xy.scatter(
                [4],
                [1],
                color="#e2653c",
                size=56,
                stroke_width=14,
                stroke="#225e91",
                style={"stroke-opacity": 0},
            ),
            xy.x_axis(domain=(-0.65, 4.65)),
            xy.y_axis(domain=(0, 2)),
            width=480,
            height=184,
        ),
    )
    yield (
        "bars",
        xy.chart(
            xy.bar(
                ["Loss", "Gain"],
                [-8, 6],
                orientation="horizontal",
                color="#177762",
                corner_radius=(24, 0),
            ),
            xy.x_axis(domain=(-10, 10)),
            width=480,
            height=240,
        ),
    )
    yield (
        "reversed",
        xy.chart(
            xy.bar(["A", "B", "C"], [4, 8, 6], color="#177762", corner_radius=(20, 0)),
            xy.y_axis(domain=(0, 10), reverse=True),
            width=480,
            height=240,
        ),
    )
    yield (
        "curve",
        xy.chart(
            xy.line([1, 2, 4, 8], [1, 9, 1, 4], color="#b84222", width=5, curve="smooth"),
            xy.x_axis(type_="log"),
            width=480,
            height=240,
        ),
    )


if __name__ == "__main__":
    (side,) = sys.argv[1:]
    assert side in ("before", "after")
    for name, chart in examples():
        Path(__file__).with_name(f"{name}-{side}.png").write_bytes(chart.to_png(scale=1))
