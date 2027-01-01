"""Data captured at ingest must match axes, events and derived statistics."""

import datetime as dt
import warnings

import numpy as np
import pytest

import xy
from xy import _ooc, columns


def scatter(x):
    return xy.chart(xy.scatter(x, [1, 2, 3]))


def check_disk(chart, start):
    lo, hi = chart.figure().x_range()
    got = chart.select_range(start - 1, start + 3, 0, 4).index.tolist()
    picked = [chart.pick(0, i)["x"] for i in range(3)]
    assert picked == [start, start + 1, start + 2]
    assert (got, lo <= start and hi >= start + 2) == ([0, 1, 2], True), (lo, hi, picked, got)


@pytest.mark.parametrize(
    "mode", ["independent", "private_first", "disk_first", "replaced", "offset"]
)
def test_zone_cache_matches_actual_bytes(tmp_path, mode):
    path = tmp_path / "data"
    values = np.arange(3, dtype="d")
    np.r_[values, values + 100].tofile(path)

    def read(offset=0):
        return np.memmap(path, mode="r", dtype="d", shape=(3,), offset=offset)

    if mode == "offset":
        check_disk(scatter(read()), 0)
        check_disk(scatter(read(values.nbytes)), 100)
    elif mode == "replaced":
        old = read()
        new = tmp_path / "next"
        np.r_[values + 100, values].tofile(new)
        new.replace(path)
        check_disk(scatter(old), 0)
        check_disk(scatter(read()), 100)
    else:
        private = (
            np.array(read())
            if mode == "independent"
            else np.memmap(path, mode="c", dtype="d", shape=(3,))
        )
        private += 100
        assert read().tolist() == [0, 1, 2]
        if mode == "disk_first":
            check_disk(scatter(read()), 0)
            check_disk(scatter(private), 100)
        else:
            check_disk(scatter(private), 100)
            check_disk(scatter(read()), 0)


@pytest.mark.parametrize("kind", ["float", "masked", "timestamp", "duration"])
def test_missing_row_does_not_become_a_point(kind):
    data = {
        "float": [1.0, np.nan, 3.0],
        "masked": np.ma.array([1.0, 9.0, 3.0], mask=[False, True, False]),
        "timestamp": np.array([1, "NaT", 3], dtype="datetime64[s]"),
        "duration": np.array([1, "NaT", 3], dtype="timedelta64[s]"),
    }[kind]
    chart = scatter(data)
    fig = chart.figure()
    count = fig.build_payload()[0]["traces"][0]["n_marks"]
    selected = chart.select_range(-1e20, 1e20, 0, 4).index.tolist()
    assert (count, selected) == (2, [0, 2]), (count, selected, fig.x_range())


@pytest.mark.parametrize("dtype", [np.int64, np.float64, "timedelta64[s]"])
def test_masked_numeric_column_owns_one_copy(dtype):
    data = np.ma.array([1, 99, 3], dtype=dtype, mask=[False, True, False])
    original = data.data.copy()
    column = columns.ColumnStore().ingest(data)
    assert column.ingest_copies == 1
    assert not np.shares_memory(column.values, data)
    np.testing.assert_equal(column.values, [1, np.nan, 3])
    np.testing.assert_equal(data.data, original)


@pytest.fixture(params=["masked", "duration", "masked_duration"])
def missing_values(request):
    if request.param == "duration":
        return np.array([1, "NaT", 3], dtype="timedelta64[s]")
    dtype = "timedelta64[s]" if request.param == "masked_duration" else np.int64
    return np.ma.array([1, 99, 3], dtype=dtype, mask=[False, True, False])


@pytest.mark.parametrize("mark", [xy.bar, xy.column])
@pytest.mark.parametrize("axis", ["x", "y"])
def test_missing_bar_coordinates_are_not_drawn(mark, axis, missing_values):
    other = [4, 5, 6]
    values = (missing_values, other) if axis == "x" else (other, missing_values)
    chart = xy.chart(mark(*values))
    assert chart.figure().build_payload()[0]["traces"][0]["n_marks"] == 2
    assert [chart.pick(0, i)[axis] for i in range(2)] == [1, 3]


def test_grouped_bar_masks_are_per_series():
    values = np.ma.array([[1, 99, 3], [4, 5, 99]], mask=[[0, 1, 0], [0, 0, 1]])
    chart = xy.chart(xy.bar([1, 2, 3], values))
    traces = chart.figure().build_payload()[0]["traces"]
    assert [trace["n_marks"] for trace in traces] == [2, 2]
    assert [chart.pick(i, 1)["y"] for i in range(2)] == [3, 5]


def test_histogram_omits_missing_values_from_counts_and_extent(missing_values):
    chart = xy.chart(xy.histogram(missing_values, bins=2))
    bins = [chart.pick(0, i) for i in range(2)]
    assert [(row["x"], row["y"]) for row in bins] == [(1.5, 1), (2.5, 1)]


@pytest.mark.parametrize("source", ["pandas_naive", "arrow", "pandas_utc", "pandas_pacific"])
def test_timezone_and_nat(source):
    pd = pytest.importorskip("pandas")
    pa = pytest.importorskip("pyarrow")
    tz = {"pandas_naive": None, "pandas_pacific": "America/Los_Angeles"}.get(source, "UTC")
    dates = pd.DatetimeIndex(["2026-01-01", "2026-01-02", None], tz=tz)
    data = (
        pa.array(
            [v.to_pydatetime() if not pd.isna(v) else None for v in dates],
            type=pa.timestamp("us", tz="UTC"),
        )
        if source == "arrow"
        else pd.Series(dates)
    )
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="no explicit representation of timezones.*")
        fig = scatter(data).figure()
    assert fig.traces[0].x.kind == "time_ms"
    expected = [v.value // 1_000_000 for v in dates[:2]]
    np.testing.assert_equal(fig.traces[0].x.values, [*expected, np.nan])
    assert fig.build_payload()[0]["traces"][0]["n_marks"] == 2


def test_object_timestamps_match_zoned_series_with_missing_row():
    pd = pytest.importorskip("pandas")
    dates = pd.Series(
        pd.DatetimeIndex(
            ["1969-12-31 15:59:59.999999999", None, "2026-07-01 00:00:00.123999999"],
            tz="America/Los_Angeles",
        )
    )
    values = dates.to_numpy()
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        chart = scatter(values)
        fig = chart.figure()
    spec, _ = fig.build_payload()
    assert spec["x_axis"]["kind"] == "time"
    assert spec["traces"][0]["n_marks"] == 2
    np.testing.assert_equal(fig.traces[0].x.values, scatter(dates).figure().traces[0].x.values)
    assert [chart.pick(0, i)["x"] for i in range(2)] == [-1, 1782889200123]
    assert values[1] is pd.NaT


def test_object_timestamps_keep_missing_values_and_offsets():
    east = dt.timezone(dt.timedelta(hours=5, minutes=30))
    date = dt.datetime(1970, 1, 1, 5, 29, 59, 999999, tzinfo=east)
    values = np.array([np.float32("nan"), date, None, np.datetime64("NaT", "ms")], dtype=object)
    column = columns.ColumnStore().ingest(values)
    assert column.kind == "time_ms"
    np.testing.assert_equal(column.values, [np.nan, -1, np.nan, np.nan])


def test_all_missing_object_timestamps_keep_time_kind():
    pd = pytest.importorskip("pandas")
    column = columns.ColumnStore().ingest(np.array([pd.NaT, None, pd.NA], dtype=object))
    assert column.kind == "time_ms"
    assert column.zone.null_count == 3


@pytest.mark.parametrize("unit", ["ms", "D", "ns"])
def test_bar_and_line_on_same_date_have_same_position(unit):
    dates = np.arange("2026-01-01", "2026-01-04", dtype="datetime64[D]").astype(
        f"datetime64[{unit}]"
    )
    chart = xy.chart(xy.bar(dates, [1, 2, 3]), xy.line(dates, [4, 5, 6]))
    spec, _ = chart.figure().build_payload()
    assert spec["x_axis"]["kind"] == "time"
    expected = dates.astype("datetime64[ms]").astype(int).tolist()
    assert [chart.pick(1, i)["x"] for i in range(3)] == expected
    assert [chart.pick(0, i)["x"] for i in range(3)] == expected
    assert spec["traces"][0]["bar"]["width"] == 0.8 * 86_400_000


@pytest.mark.parametrize(
    ("factory", "mark"), [(xy.bar_chart, xy.bar), (xy.column_chart, xy.column)]
)
@pytest.mark.parametrize(
    ("orientation", "axis"), [("horizontal", "y_axis"), ("vertical", "x_axis")]
)
def test_date_bar_width_uses_shortest_distinct_interval(factory, mark, orientation, axis):
    dates = np.array(
        ["2026-01-01T03", "NaT", "2026-01-01T00", "2026-01-01T00", "2026-01-01T01"],
        dtype="datetime64[h]",
    )
    chart = factory(
        mark("dates", "values", orientation=orientation),
        data={"dates": dates, "values": [1, 2, 3, 4, 5]},
    )
    spec, _ = chart.figure().build_payload()
    assert spec[axis]["kind"] == "time"
    assert spec["traces"][0]["n_marks"] == 4
    assert spec["traces"][0]["bar"]["width"] == 0.8 * 3_600_000


def test_single_distinct_date_uses_one_day_spacing():
    dates = np.array(["NaT", "2026-01-01", "2026-01-01"], dtype="datetime64[ns]")
    spec, _ = xy.chart(xy.bar(dates, [1, 2, 3])).figure().build_payload()
    assert spec["traces"][0]["bar"]["width"] == 0.8 * 86_400_000


@pytest.mark.parametrize("mark", [xy.bar, xy.column])
def test_explicit_date_widths_are_milliseconds(mark):
    dates = np.arange("1970-01-01", "1970-01-04", dtype="datetime64[D]")
    spec, _ = xy.chart(mark(dates, [1, 2, 3], width=0.8)).figure().build_payload()
    assert spec["traces"][0]["bar"]["width"] == pytest.approx(0.8)
    widths = [0, 1_000_000, 2_000_000]
    trace = (
        xy.chart(mark(dates, [1, 2, 3], width=widths, orientation="horizontal")).figure().traces[0]
    )
    np.testing.assert_equal(trace.y1.values - trace.y0.values, widths)


@pytest.mark.parametrize("positions", [[1, 10], ["first", "second"]])
def test_regular_bar_width_is_in_category_units(positions):
    spec, _ = xy.chart(xy.bar(positions, [1, 2])).figure().build_payload()
    assert spec["traces"][0]["bar"]["width"] == pytest.approx(0.8)


def test_replaced_file_keeps_its_own_cache_even_if_old_mapping_is_scanned(tmp_path):
    path = tmp_path / "x"
    np.arange(3.0).tofile(path)
    old = _ooc.open_f64(path)
    columns._zone_maps_for(old)
    replacement = tmp_path / "new"
    np.arange(100.0, 103.0).tofile(replacement)
    replacement.replace(path)
    new = _ooc.open_f64(path)
    assert columns._load_zone_cache(new) is None
    assert columns._zone_maps_for(new).min == 100
    assert columns._zone_maps_for(old).min == 0
    assert columns._load_zone_cache(new).min == 100
    assert columns._zone_cache_path(new[1:]) is None


def test_writable_array_snapshot_keeps_coordinate_color_and_size_together():
    data = np.arange(1.0, 4.0)
    chart = xy.chart(xy.scatter(data, data, color=data, size=data))
    fig = chart.figure()
    trace = fig.traces[0]
    data[:] = [50, np.nan, 100]
    assert trace.x is trace.y
    assert trace.color_ch.values is trace.size_ch.values is trace.x.values
    assert chart.pick(0, 1)["x"] == 2
    assert chart.select_range(1, 3, 1, 3).index.tolist() == [0, 1, 2]
    assert fig.build_payload()[0]["traces"][0]["n_marks"] == 3
    assert fig.store.ingest(data) is not trace.x
    assert trace.x.ingest_copies == 1
    immutable = np.arange(3.0)
    immutable.flags.writeable = False
    assert fig.store.ingest(immutable).ingest_copies == 0


@pytest.mark.parametrize("n", [9, 2 * columns.ZONE_CHUNK + 9])
@pytest.mark.parametrize("write_x", [True, False])
@pytest.mark.parametrize("write_y", [True, False])
def test_pair_snapshots_preserve_bits_ranges_and_borrowing(n, write_x, write_y):
    x = np.arange(n, dtype=np.float64)
    y = np.sin(x)
    x[:3] = [-0.0, np.inf, -np.inf]
    y.view(np.uint64)[-1] = 0x7FF8000000000123
    x.flags.writeable = write_x
    y.flags.writeable = write_y
    store = columns.ColumnStore()
    x_col, y_col = store.ingest_pair(x, y)
    for src, col in ((x, x_col), (y, y_col)):
        assert col.ingest_copies == int(src.flags.writeable)
        assert np.shares_memory(src, col.values) == (not src.flags.writeable)
        assert store.ingest(src) is col
        original = src.tobytes()
        expected = columns.ZoneMaps(*columns.kernels.zone_maps(src))
        if src.flags.writeable:
            src[:] = 0
            assert store.ingest(src) is not col
        assert col.values.tobytes() == original
        for field, values in vars(expected).items():
            assert getattr(col.zone, field).tobytes() == values.tobytes()


def test_unaligned_byte_view_becomes_one_aligned_owned_column():
    data = np.ndarray(4, np.float64, buffer=bytearray(33), offset=1)
    data[:] = [0, 1, 2, 3]
    assert not data.flags.aligned
    x, y = columns.ColumnStore().ingest_pair(data, np.arange(4, dtype=np.int32))
    data[:] = 99
    for col in (x, y):
        assert col.values.flags.aligned
        assert col.ingest_copies == 1
        assert col.values.tolist() == [0, 1, 2, 3]
        assert col.zone.max == 3


def test_shared_pair_verifies_each_writable_source_once(monkeypatch):
    x, y = np.arange(8.0), np.arange(8.0) + 10
    x[1] = np.nan
    store = columns.ColumnStore()
    xc = store.ingest(x, defer_zone_maps=True)
    yc = store.ingest(y, defer_zone_maps=True)
    original_equal = np.array_equal
    checks = []

    def count_checks(a, b, **kwargs):
        checks.append(b.ctypes.data)
        return original_equal(a, b, **kwargs)

    monkeypatch.setattr(np, "array_equal", count_checks)
    first, second = store.ingest_pair(x, y)
    assert first is xc and second is yc
    assert first._zone is not None and second._zone is not None
    assert checks == [x.ctypes.data, y.ctypes.data]

    checks.clear()
    first, second = store.ingest_pair(x, x)
    assert first is second is xc
    assert checks == [x.ctypes.data]

    checks.clear()
    y[0] = 123
    first, second = store.ingest_pair(x, y)
    assert checks == [x.ctypes.data, y.ctypes.data]
    assert first is xc and second is not yc
    assert second.max == 123 and yc.max == 17
    y[0] = 456
    assert second.values[0] == 123


@pytest.mark.parametrize("cap_size", [0.0, 0.25])
def test_errorbar_owns_computed_coordinates_without_copying_again(cap_size):
    x, y, err = np.arange(4.0), np.arange(4.0) + 10, np.ones(4)
    fig = xy.chart(xy.errorbar(x, y, xerr=err, yerr=err, cap_size=cap_size)).figure()
    before = fig.build_payload()
    for source in (x, y, err):
        assert source.flags.writeable
        source[:] = 30
    assert fig.build_payload() == before
    generated = fig.store.columns[2:]
    assert len(generated) == (8 if cap_size else 4)
    assert all(column.ingest_copies == 0 for column in generated)
    vertical, horizontal = fig.traces
    np.testing.assert_equal(vertical.y0.values[:4], np.arange(4.0) + 9)
    np.testing.assert_equal(horizontal.x1.values[:4], np.arange(4.0) + 1)


def test_area_skips_only_the_generated_baseline_copy():
    x, y, base = np.arange(4.0), np.arange(4.0) + 10, np.full(4, -2.0)
    scalar, supplied = xy.chart(xy.area(x, y, base=-2), xy.area(x, y, base=base)).figure().traces
    base[:] = 123
    np.testing.assert_equal(scalar.base.values, supplied.base.values)
    assert supplied.base.ingest_copies == 1
    assert scalar.base.ingest_copies == 0


def test_single_zone_bounds_and_nulls_survive_snapshot_mutation():
    x, y = np.array([np.nan, np.inf]), np.array([-2.0, 0.0])
    store = columns.ColumnStore()
    xc, yc = store.ingest_pair(x, y)
    x[:] = 42
    y[:] = np.nan
    assert np.isnan(xc.min) and np.isnan(xc.max)
    assert (xc.zone.count, xc.zone.null_count) == (0, 2)
    assert (yc.min, yc.max, yc.zone.count, yc.zone.null_count) == (-2, 0, 2, 0)
    assert store.ingest(y) is not yc


@pytest.mark.parametrize("row,bits", [(0, 0x8000000000000000), (1, 0x7FF8000000000042)])
def test_reingest_detects_changes_to_equal_float_bits(row, bits):
    x = np.array([0.0, np.nan, 2.0])
    original = x.tobytes()
    store = columns.ColumnStore()
    old = store.ingest(x)
    assert store.ingest(x) is old
    x.view(np.uint64)[row] = bits
    new = store.ingest(x)
    assert new is not old
    assert new.values.tobytes() == x.tobytes()
    x[:] = 42
    assert old.values.tobytes() == original
    assert new.values.view(np.uint64)[row] == bits


def test_reusing_a_strided_channel_does_not_alias_a_contiguous_coordinate():
    x = np.arange(6.0)
    coordinate = x[:3]
    coordinate.flags.writeable = False
    # The same starting address and byte count can describe different rows.
    chart = xy.chart(xy.scatter(coordinate, [1, 2, 3], color=x[::2]))
    trace = chart.figure().traces[0]
    x[4] = 99
    np.testing.assert_array_equal(trace.x.values, [0, 1, 2])
    np.testing.assert_array_equal(trace.color_ch.values, [0, 2, 4])
    assert not np.shares_memory(trace.color_ch.values, trace.x.values)


def test_scatter_payload_survives_caller_edits_before_first_render_and_on_reuse():
    x = np.arange(128.0)
    y, paint, sizes = np.cos(x), np.sin(x), 1 + x
    inputs = (x, y, paint, sizes)
    baseline = tuple(a.copy() for a in inputs)
    chart = xy.chart(xy.scatter(x, y, color=paint, size=sizes))
    fig = chart.figure()
    for a in inputs:
        a[:] = np.nan

    trace = fig.traces[0]
    for column, original in zip(
        (trace.x, trace.y, trace.color_ch, trace.size_ch), baseline, strict=True
    ):
        assert column.values.tobytes() == original.tobytes()
    expected = xy.chart(
        xy.scatter(baseline[0], baseline[1], color=baseline[2], size=baseline[3])
    ).figure()
    expected_buffers = [bytes(b) for b in expected.build_payload_split(2048)[1]]
    assert len(expected_buffers) == 4
    for changed in (0.0, -1.0):
        for a in inputs:
            a[:] = changed
        assert [bytes(b) for b in fig.build_payload_split(2048)[1]] == expected_buffers


@pytest.mark.parametrize("n", [0, 1, 7, 8, 9, 31, 131_079])
def test_channel_snapshot_matches_bounds_and_bytes(n):
    x = np.resize(np.array([-0.0, 0.0, 1e-320, np.inf, np.nan, -np.inf, -5.0, 8.0]), n)
    for source in (x, x[::2], np.full(n, np.nan)):
        copied, bounds = columns.kernels._snapshot_bounds(source)
        assert not np.shares_memory(copied, source)
        assert copied.tobytes() == source.tobytes()
        assert bounds == columns.kernels.min_max(source)


def test_color_and_size_are_captured_once_even_for_a_pinned_domain(monkeypatch):
    color = np.array([2.0, 3.0, np.nan])
    size = np.array([4.0, 5.0, 6.0])
    original = columns.kernels._snapshot_bounds
    captured = []

    def record(values):
        captured.append(values)
        return original(values)

    monkeypatch.setattr(columns.kernels, "_snapshot_bounds", record)
    fig = xy.chart(
        xy.scatter([0, 1, 2], [2, 1, 3], color=color, color_domain=(0, 10), size=size)
    ).figure()
    assert len(captured) == 1 and captured[0] is size
    color[:] = 11
    size[:] = 11
    trace = fig.traces[0]
    assert trace.color_ch.domain == (0, 10)
    assert trace.size_ch.domain == (4, 6)
    np.testing.assert_equal(trace.color_ch.values, [2, 3, np.nan])
    np.testing.assert_equal(trace.size_ch.values, [4, 5, 6])


@pytest.mark.parametrize("unit", ["D", "ms", "ns"])
def test_masked_timestamp_matches_typed_nat(unit):
    dates = np.array(["2026-01-01", "2026-01-02", "2026-01-03"], dtype=f"datetime64[{unit}]")
    masked = np.ma.array(dates, mask=[False, True, False])
    chart = scatter(masked)
    expected = scatter(masked.filled(np.datetime64("NaT", unit)))
    assert chart.figure().build_payload()[0]["traces"][0]["n_marks"] == 2
    np.testing.assert_equal(chart.figure().traces[0].x.values, expected.figure().traces[0].x.values)
    assert not np.isnat(dates).any()


def test_copy_of_memmap_is_a_writable_ram_input(tmp_path):
    path = tmp_path / "values.npy"
    np.save(path, np.arange(3.0))
    data = np.load(path, mmap_mode="r").copy()
    chart = xy.chart(xy.scatter(data, [1, 2, 3], color=data, size=data))
    fig = chart.figure()
    data[1] = 100.0
    row = chart.pick(0, 1)
    assert (row["x"], row["color_value"], row["size_value"]) == (1, 1, 1)
    assert fig.traces[0].x.max == 2
    assert chart.memory_report()["canonical_mapped_bytes"] == 0


@pytest.mark.parametrize("dtype", [np.int64, np.float64])
def test_masked_channels_match_missing_values(dtype):
    values = np.ma.array([1, 900, 3], mask=[False, True, False], dtype=dtype)
    chart = xy.chart(xy.scatter([1, 2, 3], [1, 2, 3], color=values, size=values))
    trace = chart.figure().build_payload()[0]["traces"][0]
    row = chart.pick(0, 1)
    assert trace["color"]["domain"] == trace["size"]["domain"] == [1, 3]
    assert row["color_value"] is row["size_value"] is None
    assert values.data[1] == 900
