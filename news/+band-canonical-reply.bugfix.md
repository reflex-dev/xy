A shared-axis tooltip (`mode="x"` or `"y"`) now turns exact on a scatter series
with missing (NaN) values. The chart discarded the server's reply for every row
after a gap, so the tooltip kept its approximate values and `xy:hover` never
reported `exact: true`.
