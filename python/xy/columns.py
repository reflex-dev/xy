"""The column store: canonical, typed, single-copy (§4).

Phase 0 contract:
- Canonical data lives CPU-side as contiguous NumPy float64; every encoded /
  decimated buffer is a *derived cache*, recomputable from here (§27 rule 1).
- Time columns (datetime64 / pandas datetime) are canonicalized to **ms since
  epoch as f64** — exact for |t| < 2^53, i.e. every real-world ms timestamp.
- pyarrow Arrays / ChunkedArrays ingest **zero-copy** when null-free and
  primitive (see `_arrow_to_numpy`); nulls/chunking pay counted copies.
  i64-nanosecond end-to-end fidelity (§16) is still a later milestone.
- Zone maps (§22) are computed once and reused for autorange, offset selection,
  and (later) Tier-3 pruning. Explicit-domain heatmap grids defer that scan
  until a statistics consumer actually asks for it; their render path already
  has all policy inputs and never needs the maps.
- Ingest copy count is recorded, not hidden (§29: copies are counted, reported,
  never folklore).
"""

from __future__ import annotations

import datetime as dt
import os as _os
import struct as _struct
import tempfile
import weakref
from contextlib import suppress
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

import numpy as np
import numpy.typing as npt

from . import _ooc, kernels

ColumnStoreCheckpoint = tuple[int, dict[tuple[int, int, int], int]]

# Zone-map chunk size — must match the kernels' default (§22) so incremental
# appends splice tail chunks that align with a from-scratch recompute.
ZONE_CHUNK = 65_536


@dataclass
class ZoneMaps:
    """Per-chunk column statistics (min/max/counts; design dossier §22)."""

    mins: npt.NDArray[np.float64]
    maxs: npt.NDArray[np.float64]
    counts: npt.NDArray[np.uint64]
    null_counts: npt.NDArray[np.uint64]
    sums: npt.NDArray[np.float64]
    sum_sqs: npt.NDArray[np.float64]
    positive_mins: npt.NDArray[np.float64]
    positive_maxs: npt.NDArray[np.float64]

    # The folded reductions are cached: instances are replaced wholesale when a
    # column changes (`Column.append` builds a fresh ZoneMaps), never mutated in
    # place, so the fold is a pure function of construction-time state. Autorange
    # and offset selection read min/max several times per payload build.

    @cached_property
    def min(self) -> float:
        """Column-wide minimum over non-empty zones (NaN when all-null)."""
        if len(self.counts) == 1:
            return float(self.mins[0]) if self.counts[0] else float("nan")
        valid = self.mins[self.counts > 0]
        return min(valid.tolist()) if len(valid) else float("nan")

    @cached_property
    def max(self) -> float:
        """Column-wide maximum over non-empty zones (NaN when all-null)."""
        if len(self.counts) == 1:
            return float(self.maxs[0]) if self.counts[0] else float("nan")
        valid = self.maxs[self.counts > 0]
        return max(valid.tolist()) if len(valid) else float("nan")

    @cached_property
    def positive_min(self) -> float:
        """Smallest strictly-positive value (for log-scale domains)."""
        valid = self.positive_mins[np.isfinite(self.positive_mins)]
        return min(valid.tolist()) if len(valid) else float("nan")

    @cached_property
    def positive_max(self) -> float:
        """Largest strictly-positive value (for log-scale domains)."""
        valid = self.positive_maxs[np.isfinite(self.positive_maxs)]
        return max(valid.tolist()) if len(valid) else float("nan")

    @cached_property
    def count(self) -> int:
        """Total finite-value count across zones."""
        if len(self.counts) == 1:
            return int(self.counts[0])
        return int(self.counts.sum())

    @cached_property
    def null_count(self) -> int:
        """Total NaN/null count across zones."""
        if len(self.null_counts) == 1:
            return int(self.null_counts[0])
        return int(self.null_counts.sum())


# --- Zone-map disk cache (out-of-core figure build, §22/§27) -----------------
# Folding zone maps over a disk-backed column is a full sequential scan of the
# file (172 GB for planet OSM → ~50 s, NVMe-bound). The maps are a derived cache
# (§27), so persist them next to the memmap and reload on the next build instead
# of rescanning: first build pays the scan, every later build (each viewer
# restart) loads a ~10 MB sidecar in well under a second. The cache self-
# invalidates if file identity, timestamps, size or chunk layout changes.
# Generic and private memmaps remain disk-backed but skip the sidecar.
_ZONE_CACHE_MAGIC = b"XYZONEC2"
_ZONE_HEADER = _struct.Struct("<8sQQQQQqqQ")
_ZONE_CACHE_SUFFIX = ".xyzones"
# 6 f64 planes + 2 u64 planes per chunk (mirrors ZoneMaps' fields, in order).
_ZONE_F64_FIELDS = ("mins", "maxs", "sums", "sum_sqs", "positive_mins", "positive_maxs")
_ZONE_U64_FIELDS = ("counts", "null_counts")


def _mapping_stamp(arr: Any) -> tuple[int, ...] | None:
    while isinstance(getattr(arr, "base", None), np.ndarray):
        arr = arr.base
    return getattr(arr, "_xy_file_stamp", None)


def _zone_cache_path(arr: Any) -> str | None:
    # A path alone cannot identify a mapping. Only whole, read-only views
    # with a stamp captured from the actual descriptor qualify for caching.
    root = arr
    while isinstance(getattr(root, "base", None), np.ndarray):
        root = root.base
    stamp = _mapping_stamp(root)
    if (
        not isinstance(root, np.memmap)
        or root.mode != "r"
        or stamp is None
        or arr.dtype != np.float64
        or not arr.flags.c_contiguous
        or arr.ndim != 1
        or arr.nbytes != stamp[2]
        or root.offset
        or arr.ctypes.data != root.ctypes.data
    ):
        return None
    source = _ooc.backing_path(root)
    if source is None:
        return None
    try:
        if _ooc.file_stamp(_os.stat(source)) != stamp:
            return None
    except OSError:
        return None
    return source + _ZONE_CACHE_SUFFIX


def _load_zone_cache(arr: Any) -> ZoneMaps | None:
    """Return persisted zone maps for a memmapped column, or None on miss/stale."""
    path = _zone_cache_path(arr)
    if path is None or not _os.path.exists(path):
        return None
    try:
        with open(path, "rb") as f:
            magic, chunk, n, *stamp, n_chunks = _ZONE_HEADER.unpack(f.read(_ZONE_HEADER.size))
            if magic != _ZONE_CACHE_MAGIC or chunk != ZONE_CHUNK or n != len(arr):
                return None
            if tuple(stamp) != _mapping_stamp(arr):
                return None
            expected = int((len(arr) + ZONE_CHUNK - 1) // ZONE_CHUNK) if len(arr) else 0
            if n_chunks != expected:
                return None
            f64 = np.fromfile(f, dtype=np.float64, count=n_chunks * len(_ZONE_F64_FIELDS))
            u64 = np.fromfile(f, dtype=np.uint64, count=n_chunks * len(_ZONE_U64_FIELDS))
        if len(f64) != n_chunks * len(_ZONE_F64_FIELDS) or len(u64) != n_chunks * len(
            _ZONE_U64_FIELDS
        ):
            return None
        # Planes are stored in _ZONE_F64_FIELDS / _ZONE_U64_FIELDS order.
        fp = f64.reshape(len(_ZONE_F64_FIELDS), n_chunks)
        up = u64.reshape(len(_ZONE_U64_FIELDS), n_chunks)
        return ZoneMaps(
            mins=np.asarray(fp[0], dtype=np.float64),
            maxs=np.asarray(fp[1], dtype=np.float64),
            sums=np.asarray(fp[2], dtype=np.float64),
            sum_sqs=np.asarray(fp[3], dtype=np.float64),
            positive_mins=np.asarray(fp[4], dtype=np.float64),
            positive_maxs=np.asarray(fp[5], dtype=np.float64),
            counts=np.asarray(up[0], dtype=np.uint64),
            null_counts=np.asarray(up[1], dtype=np.uint64),
        )
    except (OSError, ValueError, _struct.error):
        return None


def _store_zone_cache(arr: Any, zm: ZoneMaps) -> None:
    """Best-effort persist of zone maps beside a memmapped column (silent on
    any failure — a read-only or full filesystem must not break ingest)."""
    path = _zone_cache_path(arr)
    stamp = _mapping_stamp(arr)
    if path is None or stamp is None:
        return
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=_os.path.dirname(path), delete=False) as f:
            tmp = f.name
            f.write(
                _ZONE_HEADER.pack(_ZONE_CACHE_MAGIC, ZONE_CHUNK, len(arr), *stamp, len(zm.mins))
            )
            for name in _ZONE_F64_FIELDS:
                np.ascontiguousarray(getattr(zm, name), dtype=np.float64).tofile(f)
            for name in _ZONE_U64_FIELDS:
                np.ascontiguousarray(getattr(zm, name), dtype=np.uint64).tofile(f)
        if path == _zone_cache_path(arr):
            _os.replace(tmp, path)
            tmp = None
    except (OSError, _struct.error):
        return
    finally:
        if tmp is not None:
            with suppress(OSError):
                _os.unlink(tmp)


def _zone_maps_for(arr: Any) -> ZoneMaps:
    """Zone maps for one column, served from the disk cache when the column is
    memmapped and a fresh sidecar exists, else folded and (best-effort) cached."""
    if _ooc.is_memmapped(arr):
        cached = _load_zone_cache(arr)
        if cached is not None:
            return cached
        zm = ZoneMaps(*kernels.zone_maps(arr))
        _store_zone_cache(arr, zm)
        return zm
    return ZoneMaps(*kernels.zone_maps(arr))


@dataclass
class Column:
    """A canonical column: values + zone maps + provenance."""

    id: int
    values: npt.NDArray[np.float64]  # contiguous f64, the single source of truth
    kind: str  # "float" | "time_ms"
    _zone: ZoneMaps | None
    ingest_copies: int  # copies paid at ingest (§29 accounting)
    # Last full-payload encode offset (§4). Sticky across streaming appends so
    # consecutive append payloads keep byte-identical prefixes — the client's
    # tail-only GPU upload depends on it (wire-protocol §4).
    _ship_offset: float | None = field(default=None, init=False, repr=False, compare=False)

    _source: weakref.ReferenceType | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __getstate__(self) -> dict[str, Any]:
        # Object identities are only useful in the originating process.
        return {**vars(self), "_source": None}

    def __len__(self) -> int:
        return len(self.values)

    @property
    def capacity_bytes(self) -> int:
        """Bytes this column actually holds, slack included.

        `append` keeps values as a prefix view of a capacity-doubling buffer, so
        after a stream of appends the allocation can be up to twice
        `values.nbytes`. The memory report needs the real number (§27).
        """
        grow = getattr(self, "_grow", None)
        return int(grow.nbytes if grow is not None else self.values.nbytes)

    @property
    def zone(self) -> ZoneMaps:
        """Materialize deferred statistics at most once."""
        if self._zone is None:
            self._zone = ZoneMaps(*kernels.zone_maps(self.values))
        return self._zone

    @property
    def min(self) -> float:
        """Column minimum, materializing zone maps on first use."""
        return self.zone.min

    @property
    def max(self) -> float:
        """Column maximum, materializing zone maps on first use."""
        return self.zone.max

    def suggest_offset(self) -> float:
        """Midpoint offset for relative-f32 encoding (design dossier §4).
        Re-centering on deep zoom (§16 there) picks a new offset at the
        viewport center instead.

        The offset is sticky across domain growth: once shipped, it is kept
        while every value stays within one full span of it, i.e. at most one
        f32 mantissa bit worse than a fresh midpoint (a right-growing stream
        never exceeds that bound). A stable offset keeps consecutive append
        payload prefixes byte-identical, which is what lets the client upload
        only the appended tail instead of re-uploading the whole column.
        """
        lo, hi = self.min, self.max
        if np.isnan(lo) or np.isnan(hi):
            return 0.0
        mid = (lo + hi) / 2.0
        prev = self._ship_offset
        if prev is not None and np.isfinite(prev):
            span = hi - lo
            if max(abs(lo - prev), abs(hi - prev)) <= (span if span > 0 else 0.0):
                return prev
        self._ship_offset = mid
        return mid

    def append(self, data: Any) -> None:
        """Streaming append (design dossier §5, Phase-0 Python-side).

        Canonicalizes `data` like ingest and extends this column in place:

        - **Amortized growth buffer**: values live in a capacity-doubling
          backing array, so a long append stream pays O(N) total copies, not
          O(N) per append. Migrations are counted in `ingest_copies`;
          the tail write itself is inherent to appending, not a copy on the
          books. (Zero-copy Arrow views migrate on first append — the read-only
          Arrow buffer cannot be grown in place.)
        - **Incremental zone maps**: only chunks at or after the old
          length are recomputed; the splice is bitwise identical to a
          from-scratch recompute because chunks fold serially either way.
        - Kind is sticky: appending floats to a `time_ms` column (or vice
          versa) raises rather than silently mixing units.
        """
        arr, kind, _copies = _canonicalize(data)
        if kind != self.kind:
            raise ValueError(f"appended values are {kind!r}, column is {self.kind!r}")
        if len(arr) == 0:
            return
        n_old = len(self.values)
        n_new = n_old + len(arr)
        grow = getattr(self, "_grow", None)
        if grow is None or grow.shape[0] < n_new:
            cap = max(n_new, n_old * 2, 1024)
            new_buf = np.empty(cap, dtype=np.float64)
            new_buf[:n_old] = self.values
            self._grow = new_buf
            self.ingest_copies += 1  # the migration is the O(N) event
        self._grow[n_old:n_new] = arr
        self.values = self._grow[:n_new]
        # Recompute only the tail: the last (possibly partial) old chunk plus
        # everything new. Slicing at a chunk boundary keeps alignment with a
        # full recompute, so autorange/pruning consumers see identical maps.
        k = n_old // ZONE_CHUNK
        tail = ZoneMaps(*kernels.zone_maps(self.values[k * ZONE_CHUNK :]))
        z = self.zone
        self._zone = ZoneMaps(
            mins=np.concatenate([z.mins[:k], tail.mins]),
            maxs=np.concatenate([z.maxs[:k], tail.maxs]),
            counts=np.concatenate([z.counts[:k], tail.counts]),
            null_counts=np.concatenate([z.null_counts[:k], tail.null_counts]),
            sums=np.concatenate([z.sums[:k], tail.sums]),
            sum_sqs=np.concatenate([z.sum_sqs[:k], tail.sum_sqs]),
            positive_mins=np.concatenate([z.positive_mins[:k], tail.positive_mins]),
            positive_maxs=np.concatenate([z.positive_maxs[:k], tail.positive_maxs]),
        )


class ColumnStore:
    """Owns canonical columns for one figure. Deduplicates by array identity
    so N traces over the same array hold the data once (the design dossier's
    §18 shared-columns win; per-figure scope in Phase 0)."""

    def __init__(self) -> None:
        self._columns: list[Column] = []
        self._by_key: dict[tuple[int, int, int], int] = {}  # (id(base), data_ptr, nbytes)

    def __len__(self) -> int:
        return len(self._columns)

    def __getitem__(self, col_id: int) -> Column:
        return self._columns[col_id]

    @property
    def columns(self) -> list[Column]:
        """All ingested columns, in id order."""
        return self._columns

    def checkpoint(self) -> ColumnStoreCheckpoint:
        """Capture a cheap rollback point for multi-column trace builders."""
        return (len(self._columns), dict(self._by_key))

    def rollback(self, checkpoint: ColumnStoreCheckpoint) -> None:
        """Restore a checkpoint captured before speculative ingests."""
        length, by_key = checkpoint
        del self._columns[length:]
        self._by_key = dict(by_key)

    @staticmethod
    def _array_key(arr: np.ndarray) -> tuple[int, int, int]:
        base = arr.base if arr.base is not None else arr
        return (id(base), int(arr.__array_interface__["data"][0]), arr.nbytes)

    def _lookup(self, arr: np.ndarray, key: tuple[int, int, int]) -> Column | None:
        hit = self._by_key.get(key)
        if hit is not None:
            previous = self._columns[hit]
            if np.shares_memory(previous.values, arr):
                return previous
            # A writable source may have changed between chart additions.
            if (
                previous._source is not None
                and previous._source() is (arr.base if arr.base is not None else arr)
                # Preserve signed zero and NaN payloads. Integer views cost no
                # copy and compare all bits without constructing NaN masks.
                and np.array_equal(previous.values.view(np.uint64), arr.view(np.uint64))
            ):
                return previous
        return None

    def _shared_channel(self, values: np.ndarray) -> np.ndarray | None:
        """Return stable backing storage if the channel can borrow it."""
        if not values.flags.writeable or _ooc.is_memmapped(values):
            return values
        # Only canonical coordinates can share this cache key. A strided
        # channel can start at the same byte but sample different rows.
        if values.ndim != 1 or values.dtype != np.float64 or not values.flags.c_contiguous:
            return None
        column = self._lookup(values, self._array_key(values))
        return column.values if column is not None else None

    def snapshot_channel(self, values: np.ndarray) -> np.ndarray:
        """Capture a channel whose domain is already known."""
        shared = self._shared_channel(values)
        return shared if shared is not None else values.copy()

    def continuous_channel(
        self, values: npt.NDArray[np.float64]
    ) -> tuple[npt.NDArray[np.float64], tuple[float, float] | None]:
        """Resolve ownership before scanning for the automatic domain."""
        shared = self._shared_channel(values)
        if shared is not None:
            return shared, kernels.min_max(shared)
        return kernels._snapshot_bounds(values)

    @staticmethod
    def _needs_snapshot(arr: np.ndarray, copies: int) -> bool:
        return copies == 0 and arr.flags.writeable and not _ooc.is_memmapped(arr)

    def _append_canonical(
        self,
        arr: npt.NDArray[np.float64],
        kind: str,
        copies: int,
        key: tuple[int, int, int],
        zone: ZoneMaps | None,
        snapshot: npt.NDArray[np.float64] | None = None,
    ) -> Column:
        source = None
        if snapshot is not None or self._needs_snapshot(arr, copies):
            owner = arr.base if arr.base is not None else arr
            if isinstance(owner, np.ndarray):
                source = weakref.ref(owner)
            arr = arr.copy() if snapshot is None else snapshot
            copies += 1
        col = Column(
            id=len(self._columns),
            values=arr,
            kind=kind,
            _zone=zone,
            ingest_copies=copies,
        )
        col._source = source
        self._columns.append(col)
        self._by_key[key] = col.id
        if source is not None:
            self._by_key[self._array_key(arr)] = col.id
        return col

    def _ingest_canonical(
        self,
        arr: npt.NDArray[np.float64],
        kind: str,
        copies: int,
        *,
        defer_zone_maps: bool,
    ) -> Column:
        key = self._array_key(arr)
        col = self._lookup(arr, key)
        if col is not None:
            if not defer_zone_maps:
                _ = col.zone
            return col
        zone = None if defer_zone_maps else _zone_maps_for(arr)
        return self._append_canonical(arr, kind, copies, key, zone)

    def ingest(self, data: Any, *, defer_zone_maps: bool = False) -> Column:
        """Canonicalize ``data`` to an f64 `Column`, deduplicating repeats.

        ``defer_zone_maps=True`` postpones the statistics fold until first
        use (streaming builders re-fold anyway).
        """
        arr, kind, copies = _canonicalize(data)
        return self._ingest_canonical(
            arr,
            kind,
            copies,
            defer_zone_maps=defer_zone_maps,
        )

    def ingest_pair(self, x: Any, y: Any) -> tuple[Column, Column]:
        """Ingest equal-length x/y columns with one paired statistics call.

        The fused path applies only when both canonical arrays are new and
        distinct. Existing/shared columns retain the ordinary deduplication
        behavior, including deferred-zone materialization.
        """
        x_arr, x_kind, x_copies = _canonicalize(x)
        y_arr, y_kind, y_copies = _canonicalize(y)
        if len(x_arr) != len(y_arr):
            raise ValueError(f"x and y must have equal length, got {len(x_arr)} and {len(y_arr)}")
        x_key = self._array_key(x_arr)
        y_key = self._array_key(y_arr)
        if x_key == y_key and np.shares_memory(x_arr, y_arr):
            shared = self._ingest_canonical(x_arr, x_kind, x_copies, defer_zone_maps=False)
            return shared, shared
        x_hit = self._lookup(x_arr, x_key)
        y_hit = self._lookup(y_arr, y_key)
        if x_hit is not None or y_hit is not None:
            # Looking up a writable source compares the entire snapshot.
            # Reuse the result even when its partner needs a new column.
            if x_hit is None:
                x_hit = self._append_canonical(
                    x_arr, x_kind, x_copies, x_key, _zone_maps_for(x_arr)
                )
            if y_hit is None:
                y_hit = self._append_canonical(
                    y_arr, y_kind, y_copies, y_key, _zone_maps_for(y_arr)
                )
            _ = x_hit.zone, y_hit.zone
            return x_hit, y_hit
        # Disk-backed columns reuse a persisted sidecar when fresh, skipping the
        # scan entirely (§22/§27 zone-map cache); otherwise the fused pair fold
        # does both columns in a single pass, and each result is cached.
        x_zone = _load_zone_cache(x_arr) if _ooc.is_memmapped(x_arr) else None
        y_zone = _load_zone_cache(y_arr) if _ooc.is_memmapped(y_arr) else None
        x_snapshot = y_snapshot = None
        if x_zone is None or y_zone is None:
            # Populate owned snapshots from the same loads as the statistics.
            x_zone_raw, y_zone_raw, x_snapshot, y_snapshot = kernels._zone_maps_pair_snapshot(
                x_arr,
                y_arr,
                copy_x=self._needs_snapshot(x_arr, x_copies),
                copy_y=self._needs_snapshot(y_arr, y_copies),
            )
            if x_zone is None:
                x_zone = ZoneMaps(*x_zone_raw)
                if _ooc.is_memmapped(x_arr):
                    _store_zone_cache(x_arr, x_zone)
            if y_zone is None:
                y_zone = ZoneMaps(*y_zone_raw)
                if _ooc.is_memmapped(y_arr):
                    _store_zone_cache(y_arr, y_zone)
        x_col = self._append_canonical(x_arr, x_kind, x_copies, x_key, x_zone, x_snapshot)
        y_col = self._append_canonical(y_arr, y_kind, y_copies, y_key, y_zone, y_snapshot)
        return x_col, y_col

    def memory_report(self) -> dict[str, Any]:
        """Canonical bytes per column — if a number isn't in the report, it
        isn't real (design dossier §27). Derived/GPU classes are added as
        those caches land.

        Out-of-core columns (disk-backed ``np.memmap``, §27's "mmap (native)"
        row) are counted under ``canonical_mapped_bytes``, *not*
        ``canonical_bytes``: their bytes live on disk and are paged in by the
        OS as a reclaimable cache, so they do not sit in the process's resident
        set the way an in-RAM column does. ``canonical_bytes`` therefore stays
        the honest RAM-resident canonical figure (unchanged for all-RAM
        figures, where ``canonical_mapped_bytes`` is 0).

        A streamed column's values are a prefix *view* of its capacity-doubling
        growth buffer (`Column.append`), so up to half of what it holds is slack
        that `values.nbytes` cannot see. That slack is resident RAM like any
        other allocation, so each column also reports ``capacity_bytes`` and the
        report totals them as ``canonical_capacity_bytes`` — equal to
        ``canonical_bytes`` for every never-appended figure, and the number the
        resident total is built from (channels already report their own growth
        buffers this way)."""
        resident = 0
        resident_capacity = 0
        mapped = 0
        columns = []
        for c in self._columns:
            nbytes = int(c.values.nbytes)
            capacity = int(c.capacity_bytes)
            memmapped = _ooc.is_memmapped(c.values)
            if memmapped:
                mapped += nbytes
            else:
                resident += nbytes
                resident_capacity += capacity
            columns.append(
                {
                    "id": c.id,
                    "kind": c.kind,
                    "len": len(c),
                    "bytes": nbytes,
                    "capacity_bytes": capacity,
                    "backing": "memmap" if memmapped else "ram",
                    "ingest_copies": c.ingest_copies,
                    "null_count": c.zone.null_count,
                }
            )
        return {
            "canonical_bytes": resident,
            "canonical_capacity_bytes": resident_capacity,
            "canonical_mapped_bytes": mapped,
            "columns": columns,
        }


def _arrow_to_numpy(data: Any) -> tuple[npt.NDArray[Any], int] | None:
    """Ingest a pyarrow Array/ChunkedArray, zero-copy when possible.

    Detected by module name so xy itself never imports pyarrow (it
    stays an optional input format, not a dependency). The contract, with
    copies counted honestly (§29):

    - null-free primitive numeric Array — the shape Arrow-native pipelines
      ship — becomes a **zero-copy** (read-only) NumPy view of the Arrow
      buffer; canonical columns are never written in place, so read-only is
      safe.
    - nulls force one counted copy: numerics are cast to float64 so nulls
      materialize as NaN (the engine-wide null encoding, §19); temporal
      arrays convert to datetime64 with NaT and take the existing time path.
    - a multi-chunk ChunkedArray (a Table column) pays one counted
      concatenation first; single-chunk is unwrapped for free.

    Returns None when `data` is not a pyarrow value.
    """
    if (type(data).__module__ or "").split(".", 1)[0] != "pyarrow":
        return None
    copies = 0
    if hasattr(data, "combine_chunks"):  # ChunkedArray
        if data.num_chunks == 1:
            data = data.chunk(0)
        else:
            data = data.combine_chunks()
            copies += 1
    if not (hasattr(data, "null_count") and hasattr(data, "to_numpy")):
        return None  # a Table/scalar/etc. — let the generic error path speak
    if data.null_count == 0:
        try:
            return data.to_numpy(), copies  # zero_copy_only=True by default
        except Exception:
            pass  # non-primitive layout (strings, dictionaries…): fall through
    kind = str(data.type)
    if not (kind.startswith("timestamp") or kind.startswith("date")):
        try:
            cast = data.cast("float64")
        except Exception as e:
            raise ValueError("columns must be real numeric or datetime-like") from e
        if cast is not data:
            copies += 1
        data = cast
    return data.to_numpy(zero_copy_only=False), copies + 1


def _numpy_with_missing(data: Any) -> tuple[np.ndarray, int]:
    """Preserve NumPy masks and missing durations before numeric coercion (§19)."""
    arr = np.asarray(data)
    mask = np.ma.getmask(data)
    if arr.dtype.kind == "m":
        values = arr.astype(np.float64)
        values[np.isnat(arr)] = np.nan
        if mask is not np.ma.nomask:
            values[mask] = np.nan
        return values, 1
    if mask is np.ma.nomask or not np.any(mask):
        return arr, 0
    if arr.dtype.kind == "M":
        return data.filled(np.array("NaT", dtype=arr.dtype)[()]), 1
    if arr.dtype.kind not in "iuf":
        raise ValueError("masked columns must be real numeric or datetime-like")
    values = arr.astype(np.float64)
    values[mask] = np.nan
    return values, 1


def _canonicalize(data: Any) -> tuple[npt.NDArray[np.float64], str, int]:
    """To contiguous f64 (+ time detection), counting copies honestly (§29)."""
    # Only a plain ndarray can skip the missing-value and type adapters.
    # Subclasses can carry masks or mapping metadata. The ownership check
    # still runs in the store, including for writable canonical inputs.
    if (
        type(data) is np.ndarray
        and data.ndim == 1
        and data.dtype == np.float64
        and data.flags.c_contiguous
        and data.flags.aligned
    ):
        return data, "float", 0
    arrow_copies = 0
    arrow = _arrow_to_numpy(data)
    if arrow is not None:
        data, arrow_copies = arrow
    # pandas Series / Index / Arrow-backed things all expose to_numpy.
    elif hasattr(data, "to_numpy"):
        if getattr(getattr(data, "dtype", None), "tz", None) is not None:
            data = data.to_numpy(dtype="datetime64[ms]")
            arrow_copies = 1
        else:
            data = data.to_numpy()
    arr, copies = _numpy_with_missing(data)
    copies += arrow_copies
    if arr.ndim != 1:
        raise ValueError(f"columns must be 1-D, got shape {arr.shape}")

    kind = "float"
    if np.issubdtype(arr.dtype, np.datetime64) or _is_datetime_object_array(arr):
        arr, copies = _datetime_to_float_ms(arr, copies)
        kind = "time_ms"
    else:
        if np.issubdtype(arr.dtype, np.bool_):
            raise ValueError("columns must be real numeric or datetime-like, not boolean")
        if np.issubdtype(arr.dtype, np.complexfloating):
            raise ValueError("columns must be real numeric or datetime-like")
        if arr.dtype == object and any(isinstance(value, (bool, np.bool_)) for value in arr):
            raise ValueError("columns must be real numeric or datetime-like, not boolean")
        try:
            arr, copies = _astype_counted(arr, np.float64, copies)
        except (TypeError, ValueError) as e:
            raise ValueError("columns must be real numeric or datetime-like") from e
    if not arr.flags.c_contiguous or not arr.flags.aligned:
        arr = arr.copy(order="C")
        copies += 1
    return arr, kind, copies


def _datetime_to_float_ms(
    arr: npt.NDArray[Any], copies: int
) -> tuple[npt.NDArray[np.float64], int]:
    """Canonicalize datetime-like columns to f64 ms, preserving nulls as NaN."""
    try:
        if arr.dtype == object:
            # NumPy cannot cast pandas NaT directly. Keep integer units all
            # the way to milliseconds so sub-ms pre-epoch values round down.
            dt_ms = np.fromiter(
                map(_datetime_scalar, arr.flat), dtype="datetime64[ms]", count=arr.size
            ).reshape(arr.shape)
            copies += 1
        else:
            dt_ms, copies = _astype_counted(arr, "datetime64[ms]", copies)
    except (TypeError, ValueError) as e:
        raise ValueError("columns must be real numeric or datetime-like") from e
    nat = np.isnat(dt_ms)
    out, copies = _astype_counted(dt_ms.view(np.int64), np.float64, copies)
    if np.any(nat):
        out[nat] = np.nan
    return out, copies


def _astype_counted(arr: npt.NDArray[Any], dtype: Any, copies: int) -> tuple[npt.NDArray[Any], int]:
    out = arr.astype(dtype, copy=False)
    if out is not arr and not np.shares_memory(out, arr):
        copies += 1
    return out, copies


_EPOCH = dt.datetime(1970, 1, 1)
_UTC_EPOCH = _EPOCH.replace(tzinfo=dt.UTC)
_MILLISECOND = dt.timedelta(milliseconds=1)


def _datetime_scalar(value: Any) -> Any:
    """Return a scalar suitable for datetime64[ms], without a float timestamp."""
    if isinstance(value, dt.datetime):
        if hasattr(value, "to_datetime64"):
            # pandas Timestamp supplies the UTC instant, and NaT stays NaT.
            return value.to_datetime64()
        epoch = _EPOCH if value.tzinfo is None else _UTC_EPOCH
        return (value - epoch) // _MILLISECOND
    if isinstance(value, dt.date):
        return (value.toordinal() - _EPOCH.toordinal()) * 86_400_000
    return None if _is_object_missing(value) else value


def _is_datetime_object_array(arr: npt.NDArray[Any]) -> bool:
    """Detect Python datetime/date object arrays without classifying strings."""
    if arr.dtype != object:
        return False
    has_nat = False
    for value in arr:
        if _is_object_missing(value):
            has_nat |= value.__class__.__name__ == "NaTType"
            continue
        return isinstance(value, (dt.date, np.datetime64))
    return has_nat


def _is_object_missing(value: Any) -> bool:
    if value is None:
        return True
    if value.__class__.__name__ in {"NAType", "NaTType"}:
        return True
    if isinstance(value, (float, np.floating)):
        return bool(np.isnan(value))
    return False
