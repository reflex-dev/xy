"""Charts rendering in a real browser over the Reflex channel transport.

The rest of the adapter suite drives the data plane from Python. This one
proves the things that only a browser can: the wrapper opens no connection of
its own, the app's single websocket carries the chart's binary columns, the
WebGL view paints from them, a state-backed chart loads under the client token
Reflex mints for the tab's browser session, React unmounting a chart drops
its view from the `window.__xy_views` registry, and `on_point_hover` gets one
row per shared-tooltip band, its primary one. It runs under both session
modes that bind client tokens to the browser session: `warn`, where no
unauthorized state access may be logged, and the default `enforce`, where it
would fail.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from collections.abc import Generator, Iterator
from pathlib import Path
from typing import Any

import pytest

# This is the only check of the single-shared-websocket claim, so a missing
# browser must not quietly turn it into a pass. `XY_REQUIRE_BROWSER` — which CI
# sets — makes both the Python package and the browser binary hard
# requirements; without it a bare checkout still skips. Read for truthiness,
# not for the literal "1", so this gate opens on exactly the same values as the
# sibling one in tests/conftest.py: a mismatch there would fail every other
# browser probe while leaving this one skipping.
REQUIRE_BROWSER = bool(os.environ.get("XY_REQUIRE_BROWSER"))
if not REQUIRE_BROWSER:
    pytest.importorskip("playwright")

from PIL import Image  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import Page, WebSocket, sync_playwright  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError  # noqa: E402
from reflex.testing import AppHarness  # noqa: E402
from reflex_base.registry import RegistrationContext  # noqa: E402
from reflex_base.utils import console  # noqa: E402

from reflex_xy.data_plane import XY_PLANE  # noqa: E402

# The app's event websocket, the one the chart has to share.
EVENT_PATH = "/_event"

# Headless chromium has no GPU; xy's own browser probes use the same pair.
CHROMIUM_ARGS = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader")

# Where to keep the painted-chart screenshot. CI points this at an uploaded
# artifact directory so the evidence outlives the run; locally it defaults to
# pytest's tmp_path.
EVIDENCE_DIR = os.environ.get("XY_BROWSER_EVIDENCE")

# The deprecation `warn` mode logs for client state read without its session.
UNAUTHORIZED_STATE_ACCESS = "State access without an authorized session"

# A cold dev server still has xy's WebGL client bundle to transform when the
# first chart mounts, which outlasts playwright's default wait by a wide margin.
PAINT_TIMEOUT_MS = 120_000

# The mounts that stay on the page throughout, by element id.
STEADY_VIEWS = ["orbits", "state-chart"]

# Where the states the other test modules define live.
TESTS_DIR = Path(__file__).resolve().parents[1]

# The keys of the `window.__xy_views` registry, sorted.
VIEW_KEYS = "Array.from(window.__xy_views?.keys() ?? []).sort()"

# Past the wrapper's 120 ms hover throttle, with room for the backend round trip
# and the state delta that renders the handler's rows.
SETTLE_MS = 1_000

# Where Page B sits on the `band` chart, in viewport pixels, near the plot's top
# edge: a shared-x band lists both series however far the pointer is from them.
BAND_POINTER = """() => {
  const view = window.__xy_views.get("band");
  const g = view.gpuTraces[0];
  const [x] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 0);
  const rect = view.canvas.getBoundingClientRect();
  return [rect.left + x - view.plot.x, rect.top + 4];
}"""


def ChannelChartApp():
    """A Reflex app with live xy charts served over a channel.

    `orbits` is fixed data (`inline`) and `state-chart` a `@reflex_xy.figure`
    var, whose token embeds the tab's client token. The `rx.cond` holds a named
    and an anonymous live mount and a static `src` mount for the unmount test.
    `/band` is a two-series line chart, a shared-x band by default, whose
    `on_point_hover` rows the page lists.
    """
    import numpy as np
    import reflex as rx

    import reflex_xy
    import xy

    def orbits(count: int = 20_000, height: int = 240) -> "xy.Chart":
        rng = np.random.default_rng(3)
        theta = rng.uniform(0.0, 2.0 * np.pi, count)
        radius = rng.normal(1.0, 0.05, count)
        return xy.scatter_chart(
            xy.scatter(radius * np.cos(theta), radius * np.sin(theta), opacity=0.6),
            xy.x_axis(label="x"),
            xy.y_axis(label="y"),
            width="100%",
            height=height,
        )

    token = reflex_xy.inline(orbits())
    pages = ["Page A", "Page B", "Page C", "Page D"]
    band = reflex_xy.inline(
        xy.line_chart(
            xy.line(pages, [2400.0, 1398.0, 9800.0, 3908.0], name="pv"),
            xy.line(pages, [4000.0, 3000.0, 2000.0, 2780.0], name="uv"),
            width="100%",
            height=240,
        )
    )

    class ChartState(rx.State):
        shown: bool = True
        hovered: list[dict] = []

        @reflex_xy.figure
        def ring(self) -> xy.Chart:
            return orbits(2_000)

        @rx.event
        def toggle(self):
            self.shown = not self.shown

        @rx.event
        def point_hovered(self, event: dict):
            self.hovered.append(event)

    @rx.page("/")
    def index():
        return rx.box(
            reflex_xy.chart(figure=token, height="240px", id="orbits"),
            reflex_xy.chart(figure=ChartState.ring, height="240px", id="state-chart"),
            rx.cond(
                ChartState.shown,
                rx.box(
                    reflex_xy.chart(figure=token, height="120px", id="toggled"),
                    reflex_xy.chart(figure=ChartState.ring, height="120px"),
                    reflex_xy.chart(orbits(500, 120), height="120px"),
                ),
            ),
            rx.button("toggle", id="toggle", on_click=ChartState.toggle),
            rx.text("ready", id="ready"),
        )

    @rx.page("/band")
    def band_page():
        return rx.box(
            reflex_xy.chart(
                figure=band, height="240px", id="band", on_point_hover=ChartState.point_hovered
            ),
            rx.text(ChartState.hovered.to_string(), id="hovered"),
        )

    app = rx.App()
    reflex_xy.setup(app)


@pytest.fixture
def _fresh_registry():
    """Keep the registry across this module's tests.

    The package-wide autouse fixture resets it between tests, but this app
    registers its figure once, when the harness imports it — a reset would
    leave the subscribe with no figure to serve.

    Yields:
        None; this only shadows the resetting fixture.
    """
    yield


@pytest.fixture(scope="module")
def unauthorized_state_access() -> Iterator[list[str]]:
    """Record every unauthorized state access the backend logs.

    AppHarness serves the backend in this process, so the recording sees it.

    Yields:
        The reasons logged, one per access.
    """
    recorded: list[str] = []
    deprecate = console.deprecate

    def recording_deprecate(*, feature_name: str, **kwargs: Any) -> None:
        if feature_name == UNAUTHORIZED_STATE_ACCESS:
            recorded.append(kwargs.get("reason", ""))
        deprecate(feature_name=feature_name, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(console, "deprecate", recording_deprecate)
        yield recorded


@pytest.fixture(params=["warn", "enforce"])
def session_mode(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    unauthorized_state_access: list[str],
) -> str:
    """Serve one test under a session token mode.

    Reflex reads the mode on every connect and state access, so one running
    app serves both; each test opens a new browser, and so a new session.

    Args:
        request: Carries the mode.
        monkeypatch: Sets the mode in the environment the backend reads.
        unauthorized_state_access: Emptied, so each test sees its own.

    Returns:
        The mode.
    """
    monkeypatch.setenv("REFLEX_SESSION_TOKEN_MODE", request.param)
    unauthorized_state_access.clear()
    return request.param


def _defined_by_a_test(state: type) -> bool:
    module = sys.modules.get(state.__module__)
    path = getattr(module, "__file__", None)
    return path is not None and Path(path).resolve().is_relative_to(TESTS_DIR)


@pytest.fixture(scope="module")
def registrations_without_test_states() -> Iterator[None]:
    """Build the app without the states other test modules registered.

    AppHarness forks the process's registrations for its app, and those hold
    every state a collected test module defined, some of which raise when
    evaluated on purpose. One raising during hydration would leave the page's
    state-backed chart without its token.

    Yields:
        None, while the harness forks the filtered registrations.
    """
    context = RegistrationContext.ensure_context().fork()
    for name, state in list(context.base_states.items()):
        if _defined_by_a_test(state):
            del context.base_states[name]
    for substates in context.base_state_substates.values():
        substates.difference_update({state for state in substates if _defined_by_a_test(state)})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AppHarness, "_base_registration_context", context)
        yield


@pytest.fixture(scope="module")
def chart_app(
    registrations_without_test_states: None, unauthorized_state_access: list[str]
) -> Generator[AppHarness, None, None]:
    """Build and serve the chart app.

    The root is a self-deleting temp dir rather than `tmp_path_factory`: a
    compiled Reflex app is ~200 MB of `node_modules` and `.web`, and pytest
    keeps its last three runs, so borrowing that retention would leave most of
    a gigabyte behind per run — enough to fill a tmpfs `/tmp` after an
    afternoon of local runs and make every *other* browser probe fail for want
    of space. CI gets one run per job either way.

    Args:
        registrations_without_test_states: Applied before the app is built.
        unauthorized_state_access: Installed before the backend starts.

    Yields:
        The running harness.
    """
    with (
        tempfile.TemporaryDirectory(prefix="xy-channel-chart-app-") as root,
        AppHarness.create(root=Path(root), app_source=ChannelChartApp) as harness,
    ):
        assert harness.app_instance is not None, "app is not running"
        yield harness


def wait_until_painted(page: Page, chart_id: str) -> str:
    """Wait until a chart has applied a payload and return its accessible summary.

    Args:
        page: The page holding the chart.
        chart_id: The element id of the chart.

    Returns:
        The summary, which is computed from the decoded columns.
    """
    page.locator(f'#{chart_id} [data-xy-slot="root"]').wait_for(
        state="visible", timeout=PAINT_TIMEOUT_MS
    )
    page.wait_for_function(
        f"""!!document.querySelector('#{chart_id} [data-xy-context-state="ready"]')""",
        timeout=PAINT_TIMEOUT_MS,
    )
    return page.locator(f'#{chart_id} [id$="-summary"]').inner_text()


def view_keys_once(page: Page, count: int, timeout_ms: int) -> list[str]:
    """Read the view registry's keys once it holds `count` of them, or at the timeout.

    Args:
        page: The page holding the charts.
        count: How many views to wait for.
        timeout_ms: How long to wait before reading anyway.

    Returns:
        The keys, sorted; the caller's assertion names them if the count was
        never reached.
    """
    with contextlib.suppress(PlaywrightTimeoutError):
        page.wait_for_function(f"{VIEW_KEYS}.length === {count}", timeout=timeout_ms)
    return page.evaluate(VIEW_KEYS)


def test_chart_paints_from_channel_binary(
    chart_app: AppHarness,
    unauthorized_state_access: list[str],
    session_mode: str,
    tmp_path: Path,
):
    """The charts paint, and their columns arrive on the app's own websocket.

    Args:
        chart_app: The running harness.
        unauthorized_state_access: What the backend logged as such.
        session_mode: The session token mode the backend runs under.
        tmp_path: Where to drop a screenshot of the painted chart.
    """
    assert chart_app.frontend_url is not None
    sockets: list[WebSocket] = []
    binary_frames: list[int] = []

    shot = Path(EVIDENCE_DIR or tmp_path) / f"chart-{session_mode}.png"
    shot.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(args=list(CHROMIUM_ARGS))
        except PlaywrightError as error:  # no browser binary installed
            if REQUIRE_BROWSER:
                raise
            pytest.skip(f"chromium is not installed for playwright: {error}")
        # Explicitly, rather than by leaving it to the sync_playwright exit: a
        # failing assertion inside the block would otherwise leave the Chromium
        # process up until the whole context unwinds, and those accumulate.
        try:
            page = browser.new_page(viewport={"width": 1024, "height": 768})

            def watch(socket: WebSocket) -> None:
                sockets.append(socket)
                if EVENT_PATH not in socket.url:
                    return  # the dev server's hot-reload channel
                socket.on(
                    "framereceived",
                    lambda payload: (
                        binary_frames.append(len(payload)) if isinstance(payload, bytes) else None
                    ),
                )

            page.on("websocket", watch)
            page.goto(chart_app.frontend_url)
            page.wait_for_selector("#ready")
            summary = wait_until_painted(page, "orbits")
            page.locator('#orbits [data-xy-slot="root"]').screenshot(path=str(shot))
            # A state-backed chart's token embeds the client token Reflex
            # minted for this tab's browser session, so it loads only if the
            # data plane takes that token as it is.
            state_summary = wait_until_painted(page, "state-chart")
        finally:
            browser.close()

    # The chart opened nothing of its own. Checked first and by name, because
    # the count below cannot see it: a self-opened data plane would land on
    # some other URL and simply drop out of the filter.
    own_sockets = [socket.url for socket in sockets if XY_PLANE in socket.url]
    assert not own_sockets, f"the chart opened its own data plane socket: {own_sockets}"
    # One connection to the backend for the whole page: the chart multiplexes
    # onto the app's event websocket. (The other socket is the dev server's
    # hot-reload channel, which a built app does not have.)
    backend_sockets = [socket.url for socket in sockets if EVENT_PATH in socket.url]
    assert len(backend_sockets) == 1, backend_sockets
    # Columns travelled as binary frames on that socket, not as JSON numbers
    # or base64.
    assert binary_frames, "no binary frame arrived on the app websocket"
    assert max(binary_frames) > 10_000, (
        f"binary frames look too small for 20k points: {sorted(binary_frames)[-3:]}"
    )
    # Axis ranges in the accessible summary are derived from the columns, so
    # they only exist if the binary payload decoded into real data.
    assert "ranges from" in summary, summary
    assert "ranges from" in state_summary, state_summary
    assert not unauthorized_state_access, unauthorized_state_access
    # And the chart actually painted: a blank mount is one flat colour.
    with Image.open(shot) as image:
        colours = len(image.convert("RGB").getcolors(maxcolors=1 << 20) or [])
    assert colours > 50, f"chart looks blank: {colours} distinct colours"
    print(
        json.dumps(
            {
                "session_mode": session_mode,
                "summary": summary.replace("\n", " ")[:120],
                "colours": colours,
                "binary_frames": binary_frames,
                "screenshot": str(shot),
            }
        )
    )


def test_unmounted_charts_leave_the_view_registry(
    chart_app: AppHarness, unauthorized_state_access: list[str], session_mode: str
):
    """Charts an `rx.cond` removes drop their views; the app socket stays up.

    React detaches DOM refs before it runs effect cleanups, so a wrapper that
    looked its registry key up again at cleanup would leave the id-keyed view
    behind. Named, anonymous and static mounts are all removed here, then
    mounted again.

    Args:
        chart_app: The running harness.
        unauthorized_state_access: What the backend logged as such.
        session_mode: The session token mode the backend runs under.
    """
    assert chart_app.frontend_url is not None
    sockets: list[WebSocket] = []
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(args=list(CHROMIUM_ARGS))
        except PlaywrightError as error:  # no browser binary installed
            if REQUIRE_BROWSER:
                raise
            pytest.skip(f"chromium is not installed for playwright: {error}")
        try:
            page = browser.new_page(viewport={"width": 1024, "height": 768})
            page.on(
                "websocket",
                lambda socket: sockets.append(socket) if EVENT_PATH in socket.url else None,
            )
            page.goto(chart_app.frontend_url)
            page.wait_for_selector("#ready")
            for chart_id in (*STEADY_VIEWS, "toggled"):
                wait_until_painted(page, chart_id)
            # The anonymous live mount registers under its mount id and the
            # static one under its payload URL, each once it has painted.
            mounted = view_keys_once(page, 5, PAINT_TIMEOUT_MS)

            page.click("#toggle")
            unmounted = view_keys_once(page, len(STEADY_VIEWS), 30_000)

            page.click("#toggle")
            wait_until_painted(page, "toggled")
            remounted = view_keys_once(page, 5, PAINT_TIMEOUT_MS)
            socket_closed = [socket.is_closed() for socket in sockets]
        finally:
            browser.close()

    assert len(mounted) == 5, mounted
    assert {"toggled", *STEADY_VIEWS} <= set(mounted), mounted
    assert any(key.startswith("m") and key[1:].isdigit() for key in mounted), mounted
    assert any(key.startswith("src:") for key in mounted), mounted
    assert unmounted == STEADY_VIEWS, unmounted
    assert len(remounted) == 5, remounted
    assert {"toggled", *STEADY_VIEWS} <= set(remounted), remounted
    # The unmounts left the one app websocket open.
    assert socket_closed == [False], socket_closed
    assert not unauthorized_state_access, unauthorized_state_access


def test_point_hover_is_the_bands_primary_row(
    chart_app: AppHarness, unauthorized_state_access: list[str], session_mode: str
):
    """One `on_point_hover` per band, with its primary row, not each series' pick reply.

    The band sends one pick per series and the kernel answers each over the
    channel; the view then re-dispatches `xy:hover` once, `exact`, for the
    band's primary row (interaction spec 7.3). A wrapper that raised the handler
    from the pick replies would hand it whichever series answered last.

    Args:
        chart_app: The running harness.
        unauthorized_state_access: What the backend logged as such.
        session_mode: The session token mode the backend runs under.
    """
    assert chart_app.frontend_url is not None
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(args=list(CHROMIUM_ARGS))
        except PlaywrightError as error:  # no browser binary installed
            if REQUIRE_BROWSER:
                raise
            pytest.skip(f"chromium is not installed for playwright: {error}")
        try:
            page = browser.new_page(viewport={"width": 1024, "height": 768})
            page.goto(chart_app.frontend_url.rstrip("/") + "/band")
            wait_until_painted(page, "band")
            x, y = page.evaluate(BAND_POINTER)
            page.mouse.move(x, y)
            page.wait_for_function(
                "document.querySelector('#hovered').innerText !== '[]'", timeout=30_000
            )
            page.wait_for_timeout(SETTLE_MS)
            hovered = json.loads(page.locator("#hovered").inner_text())
        finally:
            browser.close()

    assert [{**event, "token": "<token>"} for event in hovered] == [
        {
            "version": 1,
            "type": "point_hover",
            "token": "<token>",
            "trace": 0,
            "canonical_row_id": 1,
            "data": {"x": "Page B", "y": 1398},
            "datum": {"y_kind": "float"},
        }
    ], hovered
    assert not unauthorized_state_access, unauthorized_state_access
