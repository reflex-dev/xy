"""Regression tests for the wheel build hook's native-artifact resolution.

The hook packs a prebuilt Rust cdylib into the wheel. Two cross-compile failure
modes bit us in a real release dry-run and are guarded here:

- `wasm32-unknown-emscripten` doesn't emit a `.so`, so a filename guessed from
  the *build host* platform never matches — the target's release dir must be
  scanned for whatever `xy_core.*` artifact cargo actually produced.
- A scan must not grab the wrong file (an `.rlib`, or an unrelated `.wasm`).

It also must not turn a missing toolchain or a failed build into a wheel without
the core: that install looks fine and fails on the first chart.

`hatch_build.py` imports hatchling (a build-time-only dependency absent from the
runtime venv), so we stub it before loading the module to test the pure helpers.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_hatch_build():
    for name in (
        "hatchling",
        "hatchling.builders",
        "hatchling.builders.hooks",
        "hatchling.builders.hooks.plugin",
        "hatchling.builders.hooks.plugin.interface",
    ):
        sys.modules.setdefault(name, types.ModuleType(name))
    iface = sys.modules["hatchling.builders.hooks.plugin.interface"]
    if not hasattr(iface, "BuildHookInterface"):
        iface.BuildHookInterface = type("BuildHookInterface", (), {})
    spec = importlib.util.spec_from_file_location("hatch_build", ROOT / "hatch_build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hb = _load_hatch_build()


def test_emscripten_destination_uses_pyodide_loader_suffix(monkeypatch) -> None:
    # The wheel must contain libxy_core.so even when cibuildwheel runs on macOS;
    # Pyodide's ctypes loader does not look for the build host's `.dylib`.
    monkeypatch.setattr(hb.sys, "platform", "darwin")
    assert hb._lib_filename("wasm32-unknown-emscripten") == "libxy_core.so"
    assert hb._lib_filename() == "libxy_core.dylib"


def _release_dir(base: Path, triple: str) -> Path:
    d = base / "target" / triple / "release"
    d.mkdir(parents=True)
    return d


def test_resolve_prefers_host_guess_when_present(tmp_path: Path) -> None:
    rel = _release_dir(tmp_path, "x86_64-unknown-linux-musl")
    so = rel / "libxy_core.so"
    so.write_bytes(b"\x7fELF")
    assert hb._resolve_built(so, "x86_64-unknown-linux-musl") == so


def test_resolve_scans_for_wasm_artifact_the_host_guess_misses(tmp_path: Path) -> None:
    rel = _release_dir(tmp_path, "wasm32-unknown-emscripten")
    wasm = rel / "libxy_core.wasm"
    wasm.write_bytes(b"\0asm")
    # The host-derived guess (.so) does not exist; the scan must find the .wasm.
    assert hb._resolve_built(rel / "libxy_core.so", "wasm32-unknown-emscripten") == wasm


def test_resolve_ignores_wrong_suffix_and_wrong_stem(tmp_path: Path) -> None:
    rel = _release_dir(tmp_path, "wasm32-unknown-emscripten")
    (rel / "libxy_core.rlib").write_bytes(b"x")  # right stem, wrong suffix
    (rel / "something_else.wasm").write_bytes(b"x")  # right suffix, wrong stem
    assert hb._resolve_built(rel / "libxy_core.so", "wasm32-unknown-emscripten") is None


def test_resolve_does_not_scan_for_native_builds(tmp_path: Path) -> None:
    # target is None (a plain host build): a missing guess is just missing, no
    # scanning of the release dir for a mystery artifact.
    rel = tmp_path / "target" / "release"
    rel.mkdir(parents=True)
    stray = rel / "libxy_core.wasm"
    stray.write_bytes(b"x")
    assert hb._resolve_built(rel / "libxy_core.so", None) is None


@pytest.mark.parametrize("suffix", [".so", ".dylib", ".dll", ".wasm"])
def test_resolve_accepts_every_cdylib_suffix(tmp_path: Path, suffix: str) -> None:
    rel = _release_dir(tmp_path, "some-cross-triple")
    lib = rel / f"libxy_core{suffix}"
    lib.write_bytes(b"x")
    assert hb._resolve_built(rel / "libxy_core.so", "some-cross-triple") == lib


def _wheel_hook(root: Path, monkeypatch, *, cargo: str | None = None, **env: str):
    for name in ("XY_SKIP_CARGO", "XY_REQUIRE_CARGO", "XY_CARGO_TARGET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XY_SKIP_NODE", "1")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(hb.shutil, "which", lambda name: cargo if name == "cargo" else None)
    hook = hb.CustomBuildHook.__new__(hb.CustomBuildHook)
    monkeypatch.setattr(hb.CustomBuildHook, "root", str(root), raising=False)
    monkeypatch.setattr(hb.CustomBuildHook, "target_name", "wheel", raising=False)
    return hook


def test_wheel_without_cargo_fails_with_remediation(tmp_path: Path, monkeypatch) -> None:
    hook = _wheel_hook(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="cargo is not on PATH") as err:
        hook.initialize("standard", {})
    assert "rustup.rs" in str(err.value)
    assert "Prebuilt wheels" in str(err.value)


def test_wheel_with_failed_cargo_build_fails(tmp_path: Path, monkeypatch) -> None:
    hook = _wheel_hook(tmp_path, monkeypatch, cargo="cargo")

    def fail(cmd, **kwargs):
        raise hb.subprocess.CalledProcessError(101, cmd)

    monkeypatch.setattr(hb.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="cargo build failed"):
        hook.initialize("standard", {})


def test_wheel_fails_when_cargo_produces_no_library(tmp_path: Path, monkeypatch) -> None:
    hook = _wheel_hook(tmp_path, monkeypatch, cargo="cargo")
    monkeypatch.setattr(hb.subprocess, "run", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="cargo build succeeded but"):
        hook.initialize("standard", {})


def test_skip_cargo_is_the_explicit_coreless_opt_out(tmp_path: Path, monkeypatch) -> None:
    build_data: dict = {}
    _wheel_hook(tmp_path, monkeypatch, XY_SKIP_CARGO="1").initialize("standard", build_data)
    assert build_data == {"pure_python": True, "tag": "py3-none-any"}


def test_require_cargo_wins_over_skip_cargo(tmp_path: Path, monkeypatch) -> None:
    hook = _wheel_hook(tmp_path, monkeypatch, XY_SKIP_CARGO="1", XY_REQUIRE_CARGO="1")
    with pytest.raises(RuntimeError, match="prebuild the core"):
        hook.initialize("standard", {})


def test_skip_cargo_reuses_a_prebuilt_library(tmp_path: Path, monkeypatch) -> None:
    hook = _wheel_hook(tmp_path, monkeypatch, XY_SKIP_CARGO="1")
    lib = tmp_path / "target" / "release" / hb._lib_filename()
    lib.parent.mkdir(parents=True)
    lib.write_bytes(b"x")
    build_data: dict = {}
    hook.initialize("standard", build_data)
    assert build_data["pure_python"] is False
    assert str(lib) in build_data["force_include"]
