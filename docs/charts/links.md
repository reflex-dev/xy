---
title: Curved Links and Lane Timelines in Python
description: Draw curved links between points in Python with xy, and build lane timelines with dated markers that dodge instead of overlapping.
components:
  - xy.links_chart
---

# Curved Links and Lane Timelines in Python

`xy.links` draws one curve per row, from `(x0, y0)` to `(x1, y1)`. Use it to
connect a point in one lane of a timeline to a point in another, or any two
related points. Endpoints can be numbers, dates, or category labels, and each
link can have its own color, width, and opacity. Links are interactive like
every other mark: hovering a curve reports its row. They draw identically in
the browser, in SVG and PDF export, and in the native PNG renderer.

Jump to [the account timeline](#build-an-account-timeline),
[curve shapes](#choose-a-curve-shape), or [the options](#link-options).

## Build an Account Timeline

A lane timeline puts each kind of event on its own categorical lane against a
date axis. This example has four lanes: a shaded window before the first deal,
a "today" rule, pipeline ranges that run to today, sized deal markers that
`dodge` apart when they fall close together, diamond meeting markers, and
curved links from each meeting to the deal it led to. A link that ends exactly
on a dodged marker moves with it.

~~~python demo exec
import numpy as np
import reflex_xy
import xy


def days(*values):
    return np.array(values, dtype="datetime64[D]")


today = days("2026-06-15")[0]
events = days("2024-02-12", "2024-05-20", "2024-09-09", "2025-01-27",
              "2025-04-14", "2025-06-02", "2025-10-06", "2026-02-23", "2026-05-11")
meetings = days("2024-05-21", "2025-01-28", "2025-06-03", "2026-02-24")
pipeline = days("2025-10-07", "2026-02-24")
deals = days("2025-11-03", "2025-11-20", "2025-12-01", "2026-04-20")
deal_value = [12.0, 4.5, 30.0, 8.0]

account_timeline = xy.chart(
    xy.x_band(deals.min() - np.timedelta64(730, "D"), deals.min(),
              text="24 months before the first deal"),
    xy.vline(today, text="Today", color="#d92d20"),
    xy.scatter(events, ["Events"] * len(events), size=12, color="#2e90fa", name="Events"),
    xy.scatter(meetings, ["Meetings"] * len(meetings), size=13, symbol="diamond",
               color="#f79009", name="Meetings"),
    xy.links(pipeline, ["Pipeline"] * 2, [today] * 2, ["Pipeline"] * 2,
             curve="straight", width=6, opacity=0.35, color="#7a5af8", name="Open pipeline"),
    xy.scatter(pipeline, ["Pipeline"] * 2, size=11, color="#7a5af8", name="Pipeline"),
    xy.links(meetings, ["Meetings"] * 4, deals, ["Deals"] * 4,
             color="#98a2b3", width=1.5, name="Meeting to deal"),
    xy.scatter(deals, ["Deals"] * 4, size=deal_value, size_range=(10, 30), dodge="y",
               color="#12b76a", opacity=0.85, name="Deals"),
    xy.y_axis(reverse=True),
    xy.legend(loc="outside top", ncols=6),
    title="Account timeline",
)


def account_timeline_demo():
    return reflex_xy.chart(account_timeline, height="360px")
~~~

Lanes appear in the order their labels first occur, and `reverse=True` puts
the first lane at the top. Marks paint in the order you list them, so draw
links before the markers they connect.

## Choose a Curve Shape

`curve="vertical"` (the default) leaves and arrives vertically, which suits
links between horizontal lanes. `curve="horizontal"` leaves and arrives
horizontally, which suits links between vertical columns. `curve="straight"`
draws a straight line. `bend` sets how far the curve reaches toward the other
end before turning: `0` is a straight line and `1` is the strongest curve.

~~~python demo exec
import reflex_xy
import xy

curve_shapes_chart = xy.links_chart(
    xy.links([0, 0, 0], [0, 0, 0], [3, 3, 3], [1, 2, 3], name="vertical",
             color="#2563eb", width=2),
    xy.links([4, 4, 4], [0, 0, 0], [7, 7, 7], [1, 2, 3], curve="horizontal",
             name="horizontal", color="#dc2626", width=2),
    xy.links([8, 8, 8], [0, 0, 0], [11, 11, 11], [1, 2, 3], curve="straight",
             name="straight", color="#16a34a", width=2),
    xy.legend(loc="outside top", ncols=3),
    title="Curve shapes",
)


def curve_shapes_demo():
    return reflex_xy.chart(curve_shapes_chart, height="300px")
~~~

The curve is computed after the axis transform. On a log axis it bends the
same way on screen as it would on a linear axis.

## Dodge Overlapping Markers

Markers close together on the same lane hide each other. Pass `dodge="y"` to
`xy.scatter` to spread each cluster across its lane, or `dodge="x"` for a
categorical x axis. The spread accounts for each marker's size: neighbors move
apart just enough to stop overlapping, and a large cluster is squeezed so it
stays inside `dodge_spread` of the lane (80% by default). The layout depends
only on the data and the chart size, so the browser and every export draw it
the same way. See [scatter](/docs/xy/charts/scatter/#dodge-overlapping-markers)
for more.

## Link Options

| Option | Purpose |
| --- | --- |
| `x0` / `y0` | Start of each link: numbers, dates, or category labels. |
| `x1` / `y1` | End of each link. |
| `curve` | `"vertical"` (default), `"horizontal"`, or `"straight"`. |
| `bend` | How far each control point reaches toward the other end, 0 to 1 (default 0.5). |
| `color` | Constant color, or a per-link channel mapped through `colormap`. |
| `width` | Stroke width in pixels, one value or one per link. |
| `opacity` | Stroke opacity from 0 to 1, one value or one per link. |
| `dash` | Optional dash pattern. |

Pass column names with `data=` instead of arrays when your endpoints live in a
table.

## Related Charts

- [Segments](/docs/xy/charts/segments/) — straight, independent segments for
  numeric ranges and vector fields.
- [Sankey](/docs/xy/charts/sankey/) — curved bands whose width carries a flow
  value.
- [Scatter](/docs/xy/charts/scatter/) — the markers a timeline's links connect.

## FAQ

### How do I draw a curved line between two points in Python?

Call `xy.links(x0=..., y0=..., x1=..., y1=...)` inside `xy.links_chart(...)` or
`xy.chart(...)`. Each row of endpoints becomes one curve.

### Can links use dates and categories?

Yes. Use dates on either axis and category labels on either axis. A link's two
ends on the same axis must be the same kind: both dates, both numbers, or both
category labels.

### How do I stop timeline markers from overlapping?

Pass `dodge="y"` to `xy.scatter` when the y axis holds the lanes. Markers that
would overlap spread out across their lane, ordered by date, earliest at the
top.

### Do links print and export?

Yes. SVG and PDF export draw each link as a true curve, the native PNG renderer
draws the same curve, and printing the browser page prints the chart as shown.
