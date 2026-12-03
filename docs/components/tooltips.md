---
title: Tooltips in Python
description: Configure hover fields, title templates, numeric formats, and replacements.
components:
  - xy.tooltip
---

# Tooltips in Python

XY shows a built-in hover tooltip by default. With no tooltip component it
leads with the hovered series name when one is available, then reports the
available x/y values and encoded color or size values. Polar charts label the
radial row `r` and drop the numeric angle, which is layout rather than data.
Add `tooltip()` to choose fields, give source columns
readable labels, format values, supply a title template, hide the tooltip, or
register framework-rendered content.

## Default Hover Tooltip

With a bare `xy.tooltip()` (or none at all), hovering a point reports its x and
y values without any further configuration. A named mark uses its series name
as the tooltip title. On a polar chart the readout reports the values — series
name, radial value, and any color or size encoding — and leaves the numeric
angle out, since the cursor is already sitting on it. An authored spoke label
survives, so a radar category reads `power` rather than a number, and
`labels={"x": ...}` opts the angle back in formatted through the theta axis.
Explicit `title=` and `fields=` continue to control a customized readout.

~~~python demo exec
import reflex_xy
import xy

default_tooltip_chart = xy.scatter_chart(
    xy.scatter(
        [1, 2, 3, 4, 5, 6],
        [3.2, 4.1, 2.8, 5.0, 4.4, 5.6],
        color="#6e56cf",
        size=8,
    ),
    xy.tooltip(),
    xy.x_axis(label="trial"),
    xy.y_axis(label="score"),
    title="Hover any point",
)


def default_tooltip_demo():
    return reflex_xy.chart(default_tooltip_chart, height="320px")
~~~

## Choose Fields and Formats

Named source columns that feed x, y, color, size, or heatmap-value channels can
be used as tooltip fields:

~~~python demo exec
import reflex_xy
import xy

tooltip_fields_data = {
    "month": [1, 2, 3, 4],
    "revenue": [42_000, 47_000, 45_000, 53_000],
    "growth": [0.04, 0.12, 0.01, 0.18],
}

tooltip_fields_chart = xy.scatter_chart(
    xy.scatter(
        x="month",
        y="revenue",
        size="growth",
        data=tooltip_fields_data,
    ),
    xy.tooltip(
        fields=["revenue", "growth"],
        title="Month {month}",
        format={"revenue": ",.0f", "growth": ".1%"},
        labels={"revenue": "Revenue", "growth": "Growth"},
    ),
)


def tooltip_fields_demo():
    return reflex_xy.chart(tooltip_fields_chart, height="320px")
~~~

Braced field names in `title` are replaced from the hovered row. `format` maps
source field names to the client's numeric format strings, while `labels` maps
those same source names to presentation text. Labels never change title
placeholder lookup or the event payload. When `fields` is omitted, `labels`
renames the matching default x/y/color/size rows; direct array channels can use
the channel names `"x"`, `"y"`, `"color"`, and `"size"`. A source column that
is not bound to a rendered channel is not shipped merely because its name
appears in `fields`.

### Title Templates Across Multiple Series

One tooltip configuration serves every mark in the chart: the braced `{day}`
title, the field selection, and the per-field number formats apply to both the
dashed forecast line and the margin-sized revenue points below.

~~~python demo exec
import reflex_xy
import xy

tooltip_title_data = {
    "day": [1, 2, 3, 4, 5],
    "revenue": [1450, 1720, 1610, 1980, 2240],
    "forecast": [1500, 1650, 1750, 1900, 2100],
    "margin": [0.21, 0.24, 0.19, 0.27, 0.31],
}

tooltip_title_chart = xy.line_chart(
    xy.line(
        x="day",
        y="forecast",
        data=tooltip_title_data,
        name="Forecast",
        color="#94a3b8",
        dash="dashed",
    ),
    xy.scatter(
        x="day",
        y="revenue",
        size="margin",
        data=tooltip_title_data,
        name="Revenue",
        color="#6e56cf",
    ),
    xy.tooltip(
        title="Day {day}",
        fields=["revenue", "forecast", "margin"],
        format={"revenue": ",.0f", "forecast": ",.0f", "margin": ".1%"},
    ),
    xy.legend(loc="upper left"),
    title="Daily revenue vs forecast",
)


def tooltip_title_demo():
    return reflex_xy.chart(tooltip_title_chart, height="320px")
~~~

## Show Every Series at One X

Line and area charts use unified hover by default (`hover_mode="x unified"`,
Plotly's `hovermode` spelling): the cursor only has to be somewhere over the
plot. It snaps to the nearest x, a vertical spike line marks it, and one
tooltip lists each series with a point within 20 px of that x, under the x
value as its heading. Other charts report the mark under the cursor (`"closest"`); pass
`hover_mode="x unified"` to opt them in, or `hover_mode="closest"` to opt a
line or area chart out. A line or area chart whose tooltip sets `title=`,
`fields=`, or `render=` also keeps `"closest"`.
Plotly's per-series `"x"`/`"y"` modes are not available; passing either raises
an error naming `"x unified"`/`"y unified"`.

~~~python demo exec
import reflex_xy
import xy

unified_days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

unified_hover_chart = xy.line_chart(
    xy.line(unified_days, [5, 5, 5, 11, 0, 0, 0], name="Booked"),
    xy.line(unified_days, [0, 2, 5, 5, 0, 0, 0], name="Held"),
    xy.line(unified_days, [0, 1, 4, 3, 0, 0, 0], name="Qualified held"),
    xy.legend(),
    title="Weekly momentum",
)


def unified_hover_demo():
    return reflex_xy.chart(unified_hover_chart, height="320px")
~~~

- `"x unified"` snaps along x; `"y unified"` snaps along y and draws a
  horizontal spike. `"closest"` reports only the mark under the cursor.
- Line, scatter, area, and bar/column series take part. A series whose nearest
  point is more than 20 px from the snapped position along the hover dimension
  (x for `"x unified"`, y for `"y unified"`) is left out rather than reported
  at the wrong coordinate. Charts with no such series, and polar charts, keep
  closest-point hover.
- Each row shows a color chip (`tooltip_swatch` slot), the series name
  (`tooltip_label`), and its value (`tooltip_value`). `tooltip(format=...)`
  formats the heading and values. A series' name labels its row; for an
  unnamed series, `labels=` supplies the label from the other axis
  (`labels["y"]` under `"x unified"`, `labels["x"]` under `"y unified"`). Both
  accept the channel name or the source column, e.g.
  `xy.tooltip(labels={"revenue": "Revenue"}, format={"revenue": ".1f"})`. A
  source-column key applies only to the series drawn from that column.
  `title=` and `fields=` templates and a custom `render=` describe one hovered
  row and are not used by the unified readout, so a line or area chart with
  any of them keeps `"closest"` unless you set `hover_mode` yourself.
- The spike line is the crosshair line, so the `crosshair_x`/`crosshair_y`
  slots and the `--chart-crosshair` token style it.
- The `xy:hover` event lists every reported series in `points`. Python
  `on_hover` still fires once per hover, with the row that set the snapped
  position (the one nearest the cursor along the hover dimension).

The same setting is available as `xy.interaction_config(hover_mode=...)`.

## Exact and Resident Readout

Standalone HTML composes tooltips from the values resident in its payload.
With a live notebook or framework transport, an immediate client readout can be
replaced by exact canonical f64 values from Python. The `on_hover` callback
receives that exact row rather than tooltip text.

## Hide, Style, or Replace

Use `show=False` to disable built-in tooltips. `class_name` and `style` target
the tooltip container. Chart-level `class_names` and `styles` can target the
container plus `tooltip_title`, `tooltip_row`, `tooltip_label`, and
`tooltip_value`, so field labels and values can be aligned or styled
independently:

~~~python
chart = xy.scatter_chart(
    xy.scatter(x="month", y="revenue", data=tooltip_fields_data),
    xy.tooltip(
        fields=["revenue"],
        labels={"revenue": "Revenue"},
        format={"revenue": "$,.0f"},
    ),
    styles={
        "tooltip_row": {
            "display": "grid",
            "grid_template_columns": "7rem 1fr",
            "gap": 8,
        },
        "tooltip_label": {"color": "#94a3b8"},
        "tooltip_value": {"font_weight": 700, "text_align": "right"},
    },
)
~~~

All label and value strings are inserted as text, never parsed as HTML. The
last tooltip component supplies the effective configuration.

A positional child or `render=` object is kept opaque to the core renderer and
can be retrieved through `chart.chrome_components()`. It is not embedded into
standalone HTML. For a Chart source, the shipped `reflex_xy.chart` adapter
mounts `xy.tooltip(render=...)` automatically in the renderer-owned tooltip
slot; for a live figure token, pass the Reflex component through
`reflex_xy.chart(..., tooltip=...)`. The adapter suppresses the built-in
tooltip while the component is mounted and supplies hover data through the
normal event path. See
[Customize Each Part](/docs/xy/styling/customize/#tooltip) for the complete
integration boundary.

See [Events and callbacks](/docs/xy/api-reference/events-and-callbacks/) for
hover payloads and [Marks and components reference](/docs/xy/api-reference/marks-and-components/)
for the exact tooltip signature.

## FAQ

### How do I show values on hover in a Python chart?

XY shows a built-in hover tooltip by default — with no configuration it reports
the available x/y values plus any encoded color or size values. Add
`xy.tooltip()` as a chart child only when you want to choose fields, formats,
or a title template.

### How do I customize which fields a tooltip shows and how numbers are formatted?

Pass `fields=` and `format=` to `xy.tooltip()`, e.g.
`xy.tooltip(fields=["revenue", "growth"], labels={"revenue": "Revenue", "growth": "Growth"}, format={"revenue": ",.0f", "growth": ".1%"})`.
Only source columns bound to a rendered channel (x, y, color, size, or
heatmap value) can be used as tooltip fields.

### How do I put data values in the tooltip title?

Use braced field names in `title=`, e.g. `xy.tooltip(title="Month {month}")` —
each placeholder is replaced with the value from the hovered row.

### How do I show all series values at the hovered x, like Plotly's unified hover?

Line and area charts already do this by default, unless their tooltip sets
`title=`, `fields=`, or `render=`. For those, and for other charts, pass
`hover_mode="x unified"`, e.g. `xy.scatter_chart(..., hover_mode="x unified")`.
The cursor snaps to the nearest x anywhere over the plot and one tooltip lists
each series whose nearest point is within 20 px of that x. Pass `hover_mode="closest"` to turn it
off on a line or area chart.

### How do I disable tooltips on a chart?

Add `xy.tooltip(show=False)` to the chart. When several tooltip components are
present, the last one supplies the effective configuration, so a final
`show=False` wins.
