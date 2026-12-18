"""Differential tests for weighted distributions and real-valued signals."""

import json
import platform
from collections import Counter

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as mpl  # noqa: E402

import xy.pyplot as xy  # noqa: E402

xy.set_mode("native")
SEED = 121803


def distributions():
    rng = np.random.default_rng(SEED)
    result = {}
    pairs = {}
    edges = [-0.5, 0.5, 1.5, 2.5, 3.5]
    for layout in ("square", "tall", "wide"):
        for form in ("matrix", "list"):
            rows = []
            for n in (2, 3, 5, 8):
                shape = {"square": (n, n), "tall": (n + 2, n), "wide": (n, n + 2)}[layout]
                for index in range(8):
                    if form == "matrix":
                        data = rng.integers(4, size=shape).astype(float)
                        weights = rng.integers(1, 100, size=shape).astype(float)
                        pairs[layout, n, index] = (data, weights)
                    else:
                        data, weights = pairs[layout, n, index]
                    expected = np.stack(
                        [
                            np.histogram(x, bins=edges, weights=w)[0]
                            for x, w in zip(data.T, weights.T, strict=True)
                        ]
                    )
                    params = (
                        (data, weights) if form == "matrix" else (list(data.T), list(weights.T))
                    )
                    entry = {}
                    for engine, backend in (("agg", mpl), ("xy", xy)):
                        fig, ax = backend.subplots()
                        try:
                            actual = ax.hist(params[0], weights=params[1], bins=edges)[0]
                            entry[engine] = (
                                "matched" if np.array_equal(actual, expected) else "wrong"
                            )
                        except ValueError:
                            entry[engine] = "rejected"
                        finally:
                            backend.close(fig)
                    rows.append(entry)
            result[f"{layout}_{form}"] = {
                engine: Counter(item[engine] for item in rows) for engine in ("agg", "xy")
            }
    return result


def spectrum():
    results = {}
    for kind in (
        "psd",
        "csd",
        "cohere",
        "specgram",
        "magnitude_spectrum",
        "angle_spectrum",
        "phase_spectrum",
    ):
        for padding in (1, 2) if "spectrum" in kind else (1,):
            cases = []
            for n in (8, 15, 19, 32):
                for seed in range(4):
                    a, b = np.random.default_rng([SEED, n, seed]).normal(size=(2, 130))
                    args = (a, b) if kind in ("csd", "cohere") else (a,)
                    options = dict(NFFT=n, noverlap=n // 2)
                    if "spectrum" in kind:
                        args = (a[:n],)
                        options = dict(pad_to=padding * n)
                    outputs = []
                    for backend in (mpl, xy):
                        fig, ax = backend.subplots()
                        try:
                            value, freq, *_ = getattr(ax, kind)(*args, **options)
                        finally:
                            backend.close(fig)
                        outputs.append((np.asarray(value), np.asarray(freq)))
                    (ref, base), (actual, frequency) = outputs
                    np.testing.assert_allclose(frequency, base, atol=1e-10)
                    if kind in ("angle_spectrum", "phase_spectrum"):
                        # Treat wrapping by whole turns as equivalent.
                        diff = np.angle(np.exp(1j * (actual - ref)))
                    else:
                        diff = actual - ref
                    cases.append(float(np.max(np.abs(diff))))
            results[f"{kind}_{padding}x"] = dict(
                cases=len(cases), failed=sum(x > 1e-8 for x in cases), max_abs_error=max(cases)
            )
    return results


if __name__ == "__main__":
    print(
        json.dumps(
            dict(
                seed=SEED,
                python=platform.python_version(),
                system=platform.system(),
                machine=platform.machine(),
                numpy=np.__version__,
                matplotlib=matplotlib.__version__,
                weighted_hist=distributions(),
                spectra=spectrum(),
            ),
            indent=2,
        )
    )
