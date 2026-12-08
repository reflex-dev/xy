A shared-axis tooltip (`mode="x"` or `"y"`) now turns exact on a scatter series
with missing (NaN) values. The chart discarded the server's reply for every row
of that series after a gap, so its tooltip row kept the approximate value, and
`xy:hover` reported `exact: true` with that approximate row or not at all.
