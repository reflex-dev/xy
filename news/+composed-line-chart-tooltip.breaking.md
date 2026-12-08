`reflex_xy.chart(...)` composed from only line and area marks now uses the
shared-x tooltip by default, as `xy.line_chart` does: hovering anywhere over the
plot lists every series at the nearest x. Previously it kept the nearest-point
tooltip, so a multi-line Reflex chart showed a tooltip only with the pointer on
a point. `on_point_hover` now fires once per band with the band's primary row,
and `on_hover`'s `points` lists every series in it. Pass
`reflex_xy.tooltip(mode="nearest")` to keep the previous behavior. A composed
chart holding any other mark, a polar one, one whose tooltip has a custom
`render`, and `xy.chart(...)` outside Reflex, are unchanged.
