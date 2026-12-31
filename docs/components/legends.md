---
title: Legends in Python
description: Label named series and configure built-in or framework-rendered legends.
components:
  - xy.legend
---

# Legends in Python

Marks with a `name=` participate in the chart legend. Add `legend()` to control
the built-in legend's placement, columns, title, visibility, and DOM styling.

~~~python demo exec
import reflex_xy
import xy

legend_intro_chart = xy.line_chart(
    xy.line([1, 2, 3], [4, 7, 6], name="Actual"),
    xy.line([1, 2, 3], [3, 5, 7], name="Plan"),
    xy.legend(
        loc="upper right",
        ncols=2,
        title="Series",
        class_name="rounded-lg shadow-sm",
    ),
)


def legend_intro_demo():
    return reflex_xy.chart(legend_intro_chart, height="320px")
~~~

The legend is available by default when the chart contains named series.
Use `show=False` to suppress it. If more than one legend component is present,
the last one supplies the effective built-in configuration.

## Basic Legend from Named Series

Giving each mark a `name=` is all it takes — a bare `xy.legend()` simply opts
into the default placement for the named series.

~~~python demo exec
import reflex_xy
import xy

basic_legend_chart = xy.line_chart(
    xy.line([0, 1, 2, 3, 4], [12, 15, 14, 18, 21], name="North", color="#6e56cf"),
    xy.line([0, 1, 2, 3, 4], [9, 11, 13, 12, 16], name="South", color="#2563eb"),
    xy.legend(),
    xy.x_axis(label="quarter"),
    xy.y_axis(label="sales"),
    title="Regional sales",
)


def basic_legend_demo():
    return reflex_xy.chart(basic_legend_chart, height="320px")
~~~

## Position and Title the Legend

`loc=` moves the legend to a corner such as `"upper left"`, and `title=` adds a
heading above the entries.

~~~python demo exec
import reflex_xy
import xy

positioned_legend_chart = xy.line_chart(
    xy.line([0, 1, 2, 3, 4], [3, 6, 5, 9, 12], name="Alpha", color="#6e56cf"),
    xy.line([0, 1, 2, 3, 4], [2, 4, 7, 8, 10], name="Beta", color="#2563eb"),
    xy.line([0, 1, 2, 3, 4], [1, 3, 2, 5, 7], name="Gamma", color="#16a34a"),
    xy.legend(loc="upper left", title="Release train"),
    xy.x_axis(label="sprint"),
    xy.y_axis(label="features shipped"),
    title="Positioned, titled legend",
)


def positioned_legend_demo():
    return reflex_xy.chart(positioned_legend_chart, height="320px")
~~~

## Automatically Avoid Plotted Data

Use `loc="best"` for an unanchored Cartesian legend that should choose the
least-overlapping standard in-plot position, or move above the plot when every
inside position would cover data (see *Legend Above the Plot*). The browser scores the marks and
important annotations it actually rendered, then rechecks the choice after a
responsive resize or a settled pan/zoom. A concrete location such as
`"upper left"`, an explicit `anchor=`, and polar legend placement remain fixed.

The initial static choice and the browser's first settled choice take the exact
least-occupied candidate, using the canonical location order to break a tie.
After that, the browser keeps its settled winner across view, resize, and LOD
rechecks unless another candidate improves the normalized occupied fraction by
at least 5 percentage points. An empty challenger always replaces an occupied
winner, even when that improvement is smaller. This keeps near-uniform plots
stable without hiding a clearly open corner.

~~~python demo exec
import reflex_xy
import xy

automatic_legend_chart = xy.line_chart(
    xy.line(
        [0.5, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
        [2, 120, 80, 118, 100, 115, 110, 116, 114, 120, 112, 119],
        name="Actual",
        color="#2563eb",
        width=2.5,
    ),
    xy.x_axis(domain=(0, 11), label="period"),
    xy.y_axis(domain=(0, 120), label="value"),
    xy.legend(loc="best"),
    title="Automatic least-overlap legend",
)


def automatic_legend_demo():
    return reflex_xy.chart(automatic_legend_chart, height="320px")
~~~

## Legend Above the Plot

`loc="outside top"` moves the legend into a band of its own between the title
and the plot. The plot shrinks to make room, so the legend never covers a mark.
Entries use as many columns as fit the width available to the title and wrap
into more rows as it narrows; `ncols` is ignored. A very long legend is capped
at 30% of the chart's height and scrolls past that. Matplotlib's `"outside upper center"` is
accepted as the same placement.

`loc="best"` uses this band on its own when no position inside the plot is
free: stacked bars or areas, many series, or bars that reach the axis maximum.
It stays inside whenever a corner is empty. The inside-or-outside choice is
made when the chart is built; later pans, zooms and resizes only move an inside
legend between inside positions, so the plot never jumps. Use
`loc="outside top"` to always get the band, or a concrete location such as
`"upper right"` to always stay inside.

~~~python demo exec
import reflex_xy
import xy

outside_legend_chart = xy.chart(
    xy.bar(
        ["Bismarck", "Fargo", "Grand Forks", "Jamestown", "Minot", "West Fargo"],
        [[4, 4, 4, 8]] * 6,
        series=["Waiting Parts", "In Progress", "Waiting Approval", "Complete"],
        colors=["#f2c12e", "#7a8899", "#ddd8d6", "#2e8b57"],
        mode="stacked",
        orientation="horizontal",
    ),
    xy.x_axis(label="Work orders"),
    xy.y_axis(label="Store"),
    xy.legend(loc="outside top"),
    title="Work orders by store",
)


def outside_legend_demo():
    return reflex_xy.chart(outside_legend_chart, height="360px")
~~~

## Multi-Column Layout and Unnamed Series

With many series, `ncols=2` lays the entries out in two columns; the dashed
baseline mark has no `name=`, so it stays out of the legend entirely.

~~~python demo exec
import reflex_xy
import xy

multi_column_legend_chart = xy.line_chart(
    xy.line([0, 1, 2, 3, 4, 5], [10, 12, 15, 14, 18, 22], name="us-east", color="#6e56cf"),
    xy.line([0, 1, 2, 3, 4, 5], [8, 9, 12, 13, 15, 17], name="us-west", color="#2563eb"),
    xy.line([0, 1, 2, 3, 4, 5], [6, 8, 7, 10, 12, 14], name="eu-central", color="#16a34a"),
    xy.line([0, 1, 2, 3, 4, 5], [4, 5, 7, 8, 9, 11], name="ap-south", color="#f59e0b"),
    xy.line([0, 1, 2, 3, 4, 5], [7, 7, 7, 7, 7, 7], color="#94a3b8", dash="dashed", width=1.0),
    xy.legend(ncols=2, title="Regions", loc="upper left"),
    xy.x_axis(label="hour"),
    xy.y_axis(label="requests/s"),
    title="Two-column legend",
)


def multi_column_legend_demo():
    return reflex_xy.chart(multi_column_legend_chart, height="320px")
~~~

## Style the Built-in Legend

`class_name` and `style` apply to the legend container. Chart-level
`class_names` and `styles` can separately target `legend`, `legend_title`,
`legend_item`, `legend_swatch`, and `legend_label` slots. Those are browser DOM
hooks; native SVG and PNG use the legend options and renderable style values
carried in the chart specification.

See [Customize Each Part](/docs/xy/styling/customize/#legend) for the stable
legend-slot contract.

## Supply Framework Content

The positional child or `render=` value is an opaque replacement object for a
framework adapter:

~~~python
import reflex as rx
import xy

my_framework_legend = rx.hstack(
    rx.box(width="0.75rem", height="0.75rem", background="#6e56cf"),
    rx.text("Actual"),
    align="center",
    spacing="2",
)

chart = xy.line_chart(
    xy.line([1, 2, 3], [4, 7, 6], name="Actual"),
    xy.legend(render=my_framework_legend),
)

replacement = chart.chrome_components()["legend"]
assert replacement is my_framework_legend
~~~

Core XY neither imports nor serializes that object. The example is complete,
but it only demonstrates storage: the shipped `reflex_xy.chart` adapter does
not currently mount custom legend content. A custom adapter can read
`chrome_components()` and mount the returned component. Standalone HTML keeps
using safe built-in chrome, and the same object is also available through
`reflex_components()`.

Exact parameters and defaults are in
[Marks and components reference](/docs/xy/api-reference/marks-and-components/).

## Toggle and Isolate Series

Legend rows backed by live series are interactive in the browser; static
exports are unaffected. Hovering a row emphasizes its series by dimming the
others. A single click hides or shows that series or category. A double-click
isolates it — every other row goes hidden — and double-clicking the same row
again brings everything back. With many data-driven categories, isolating is the
one-gesture way to inspect a single series instead of clicking the rest off one
by one.

Each behavior has its own opt-out: `highlight=False`, `toggle=False`, and
`isolate=False`. They are independent — `toggle=False` with the default
`isolate=True` leaves single clicks inert while double-click still isolates.

~~~python demo exec
import reflex_xy
import xy

interactive_legend_chart = xy.line_chart(
    xy.line([0, 1, 2, 3, 4], [3, 6, 5, 9, 12], name="Alpha", color="#6e56cf"),
    xy.line([0, 1, 2, 3, 4], [2, 4, 7, 8, 10], name="Beta", color="#2563eb"),
    xy.line([0, 1, 2, 3, 4], [1, 3, 2, 5, 7], name="Gamma", color="#16a34a"),
    xy.line([0, 1, 2, 3, 4], [4, 2, 6, 3, 8], name="Delta", color="#d97706"),
    xy.legend(loc="upper right", title="Click to toggle, double-click to isolate"),
    xy.x_axis(label="sprint"),
    xy.y_axis(label="features shipped"),
    title="Interactive legend",
)


def interactive_legend_demo():
    return reflex_xy.chart(interactive_legend_chart, height="320px")
~~~

A legend row backed by live traces, with at least one of these gestures
enabled, is a focusable button: Enter or Space toggles when `toggle` is on,
Shift+Enter or Shift+Space isolates when `isolate` is on. `extra_legends` rows
and rows with both gestures off are not focusable.

In the browser the chart root dispatches `xy:legendtoggle` for every row whose
visibility changed, plus (with `toggle=True`) the transient toggle of the
double-clicked row from the gesture's first click (single clicks commit
immediately, so that row usually reports a hidden/shown pair), and
`xy:legendisolate` once per double-click gesture that changed something (a
visible lone linked row with `toggle=False` changes nothing and fires nothing,
while a hidden one is shown and reports the isolate; with
`toggle=True` the first click's toggle counts, so double-clicking a hidden row
while everything else is hidden still reports the isolate).

## FAQ

### How do I add a legend to a chart in Python?

Give each mark a `name=`, e.g. `xy.line(x, y, name="Actual")` — a chart with
named series shows the built-in legend by default. Add `xy.legend()` only when
you want to configure placement, columns, title, visibility, or styling.

### How do I change where the legend appears?

Pass `loc=` to `xy.legend()`, e.g. `xy.legend(loc="upper right")`, or use
`xy.legend(loc="best")` for content-aware automatic placement. The compatible
`loc=None` default and every concrete location stay fixed. Use
`xy.legend(loc="outside top")` when the legend must never cover data: it sits
in its own band above the plot. If more than one
`legend()` component is present, the last one supplies the effective
configuration.

### How do I arrange legend entries in multiple columns?

Set `ncols=` on the legend, e.g. `xy.legend(ncols=2, title="Series")`, which
lays the entries out in two columns under an optional legend title.

### How do I hide the legend or keep a series out of it?

Use `xy.legend(show=False)` to suppress the legend entirely. Only marks with a
`name=` participate in the legend, so omitting `name=` on a mark keeps that
series out.
