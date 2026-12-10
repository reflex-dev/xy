---
title: Clickable Dashboard Charts
description: Build dashboard bar charts with value labels, percentage labels on stacked segments, per-bar links, accessible names, and click events that carry each bar's key.
components:
  - xy.bar
  - xy.tooltip
---

# Clickable Dashboard Charts

Dashboards often draw their bar charts by hand: a `<button>` per bar, a
`width: 42%` fill, a number beside it, and an `on_click` that opens a
drill-down. XY covers the same card with real chart marks, so the bars keep
pan, zoom, hover, keyboard navigation, and static export — and each bar still
tells your app which record it is.

This guide builds a card with two charts:

- a **horizontal ranking** with the value printed past each bar, and
- a **100%-stacked composition** with percentages printed inside the segments
  that are large enough to hold them.

Every bar is clickable, and the Reflex handler receives that bar's `key`.

## Ranking with value labels

`labels=True` prints each bar's value. For a single series the label sits
past the end of the bar (`label_position="outside"`), and XY reserves a little
room on the value axis so it is not clipped. `key=` names the row each bar
stands for; it comes back on every click and hover.

~~~python demo exec
import reflex as rx
import reflex_xy
import xy

ranking_data = {
    "region": ["North", "East", "South", "West", "Central"],
    "accounts": [48, 41, 33, 27, 12],
    "region_id": ["r-north", "r-east", "r-south", "r-west", "r-central"],
    "lead": ["Avery", "Blake", "Casey", "Devon", "Emery"],
}

ranking_chart = xy.bar_chart(
    xy.bar(
        "region",
        "accounts",
        data=ranking_data,
        orientation="horizontal",
        color="#6e56cf",
        corner_radius=3,
        labels=True,
        key="region_id",
        event_fields=["lead"],
        aria_label=[
            f"{region}: {count} active accounts"
            for region, count in zip(ranking_data["region"], ranking_data["accounts"])
        ],
    ),
    xy.y_axis(reverse=True),
    xy.tooltip(fields=["accounts", "lead"], footer="Click to open {region}"),
    xy.interaction_config(navigation=False),
    title="Active accounts by region",
)
ranking_token = reflex_xy.inline(ranking_chart)


class RankingState(rx.State):
    opened: str = ""

    @rx.event
    def open_region(self, event: reflex_xy.PointClickEvent):
        lead = event["fields"].get("lead", "")
        self.opened = f"{event['key']} (lead: {lead})"


def region_ranking():
    return rx.vstack(
        reflex_xy.chart(
            figure=ranking_token,
            on_point_click=RankingState.open_region,
            height="280px",
        ),
        rx.text("Opened: ", RankingState.opened),
        width="100%",
    )
~~~

`event["key"]` is the clicked bar's `key=` value and `event["fields"]` holds
the `event_fields=` columns — use either to open the matching detail view.
`tooltip(fields=[...])` can name `lead` even though no axis or color uses it:
any column of the mark's `data=` can appear in the tooltip, inserted as plain
text. The `footer=` line takes the same `{column}` placeholders as `title=`.

## Composition with inside labels

A normalized bar (`mode="normalized"`) stacks each category to 100%. With
`labels=True` the segments print their share as a percentage in the middle of
the segment, in a color that contrasts with the fill. `label_min_share=0.1`
hides the label on any segment below 10% of its bar, where the text would not
fit.

~~~python demo exec
import reflex as rx
import reflex_xy
import xy

segments = ["Enterprise", "Mid-market", "Small business", "Public sector"]
won = [42, 18, 9, 6]
in_progress = [21, 30, 12, 2]
lost = [7, 12, 19, 1]

composition_chart = xy.bar_chart(
    xy.bar(
        segments,
        [won, in_progress, lost],
        series=["Won", "In progress", "Lost"],
        colors=["#2f9e75", "#6e56cf", "#d9485f"],
        mode="normalized",
        orientation="horizontal",
        labels=True,
        label_min_share=0.1,
        key=["seg-ent", "seg-mid", "seg-smb", "seg-pub"],
    ),
    xy.x_axis(format=".0%"),
    xy.y_axis(reverse=True),
    xy.legend(loc="outside top"),
    xy.interaction_config(navigation=False),
    title="Deal outcomes by segment",
)
composition_token = reflex_xy.inline(composition_chart)


class CompositionState(rx.State):
    opened: str = ""

    @rx.event
    def open_segment(self, event: reflex_xy.PointClickEvent):
        # Segments of one bar share its key; `series` says which segment.
        self.opened = f"{event['key']} / {event['series']}"


def deal_composition():
    return rx.vstack(
        reflex_xy.chart(
            figure=composition_token,
            on_point_click=CompositionState.open_segment,
            height="300px",
        ),
        rx.text("Opened: ", CompositionState.opened),
        width="100%",
    )
~~~

A stacked or normalized bar emits one series per segment, and all segments of
one bar share that bar's `key`; `event["series"]` names the segment. When each
segment needs its own identifier, pass one list per series — for example
`event_fields=["cell"]` with a `cell` column holding a list of lists — and read
`event["fields"]["cell"]`.

## Label options

| Option | Values | Default |
| --- | --- | --- |
| `labels` | `True` (the bar's value), a number format (`".0%"`, `",.0f"`, `"$,.1f"`), a column name, or a list of strings | off |
| `label_position` | `"outside"`, `"inside"` (inside the end), `"center"`, `"auto"` | `"auto"`: center for stacked/normalized series, outside otherwise |
| `label_min_share` | Hide labels on bars below this fraction of their category total | `0` |
| `label_color` | Any CSS color | contrast with the fill inside; theme text outside |
| `label_size` | Font size in pixels | `11` |

Labels are text annotations, so they render the same in the browser, in SVG,
and in native PNG exports (`chart.to_svg()`, `chart.to_png()`), and a legend
toggle hides a series' labels with its bars.

## Links without a callback

`href=` turns each mark into a link: click it, or focus it with the keyboard
and press Enter, and the URL opens in a new tab (`rel=noreferrer`). Links are
part of the chart itself, so they also work in a standalone HTML export with no
Python process behind it. Use `href_target="_self"` to navigate the current
page instead. Only `http(s)`, `mailto`, `tel`, and relative URLs are accepted.

~~~python demo exec
import reflex_xy
import xy

link_chart = xy.bar_chart(
    xy.bar(
        ["Charts", "Components", "Guides"],
        [120, 45, 30],
        orientation="horizontal",
        color="#6e56cf",
        labels=True,
        href=["/docs/xy/charts/bar-chart/", "/docs/xy/components/", "/docs/xy/guides/"],
        aria_label=["Charts: 120 visits", "Components: 45 visits", "Guides: 30 visits"],
    ),
    xy.y_axis(reverse=True),
    xy.interaction_config(navigation=False),
    title="Docs sections by visits",
)


def linked_bars():
    # A static chart: no Python behind it, yet every bar is a link.
    return reflex_xy.chart(link_chart, height="240px")
~~~

The same chart exported with `link_chart.to_html()` keeps its links offline.

## Keyboard and screen readers

Focus a chart and use the arrow keys, Home, and End to walk its bars. The live
region announces each bar — "Bar 2 of 5. East: 41 active accounts. Link" —
using its `aria_label` when you set one and the tooltip text otherwise. Enter
or Space activates the focused bar exactly like a click: it fires
`on_point_click` (and core `on_click`) and follows the bar's `href`.

## Related

- [Bar charts](/docs/xy/charts/bar-chart/) for grouped, stacked, and column
  variations.
- [Tooltips](/docs/xy/components/tooltips/) for fields, formats, and footers.
- [Events and callbacks](/docs/xy/api-reference/events-and-callbacks/) for the
  full payload reference.
- [Dashboards and linked views](/docs/xy/guides/dashboards-and-linked-views/)
  for synchronized ranges and cross-filtering.
