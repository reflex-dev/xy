`reflex_xy`: under a shared-axis tooltip (`mode="x"` or `"y"`) with several
series, `on_point_hover` fires once per band with the band's primary row, as
`on_hover` does outside Reflex. Previously it received the row of whichever
series the server answered last.
