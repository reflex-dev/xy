"""What may be reused by a caller, a mount and the published generation."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

import reflex_xy as rxy
import xy
from reflex_xy.namespace import XYNamespace
from reflex_xy.plan import build_plan
from reflex_xy.tokens import build_data_token, build_plan_token
from xy.channel import decode_frame


def _chart(x, y):
    return xy.chart(xy.scatter(x, y))


def test_inline_uses_kernel_rows_and_their_exact_values(_fresh_registry):
    def handle(customer="A", middle=0.25, key="order"):
        return rxy.inline(
            xy.chart(
                xy.scatter("x", "y", key="order", event_fields=["customer"]),
                data={
                    "x": [0.0, middle, 1.0],
                    "y": [0.0, 0.2, 1.0],
                    "order": ["a", key, "c"],
                    "customer": [customer] * 3,
                },
            )
        )

    # All four render to the same f32 positions.
    original = handle()
    assert handle() == original
    assert (
        len(
            {
                original.token,
                handle("B").token,
                handle(middle=0.25 + 1e-10).token,
                handle(key="b").token,
            }
        )
        == 4
    )
    row = _fresh_registry.get(original.token).figure.pick(0, 1)
    assert (row["key"], row["fields"], row["x"]) == ("order", {"customer": "A"}, 0.25)


@pytest.mark.parametrize("compiled", [True, False])
def test_independent_handles_never_share_mutable_storage(_fresh_registry, compiled):
    chart = _chart([1.0], [2.0])
    value = chart.figure() if compiled else chart
    first, second = rxy.register(value), rxy.register(value)
    rxy.append(first, x=[3.0], y=[4.0])
    for handle, n in [(first, 2), (second, 1)]:
        entry = _fresh_registry.get(handle.token)
        assert entry.version == n
        assert entry.figure.traces[0].n_points == n
        assert entry.figure.traces[0].x is entry.figure.store.columns[0]
    assert chart.figure().traces[0].n_points == 1


@pytest.mark.parametrize("replacement", [True, False])
def test_queued_appends_own_inputs_and_target_generation(_fresh_registry, replacement):
    async def run():
        registry = _fresh_registry
        token = registry.register(_chart([0.0], [10.0]).figure())
        registry.attach_loop(asyncio.get_running_loop())
        pushed = AsyncMock()
        registry.on_push(pushed)
        x, y = np.array([1.0]), [11.0]
        previous = asyncio.all_tasks()
        rxy.append(token, x=x, y=y)
        x[0], y[0] = 2, 12
        rxy.append(token, x=x, y=y)
        x[0], y[0] = 9, 19
        if replacement:
            registry.publish(token, _chart([42.0], [52.0]).figure(), broadcast=False)
        await asyncio.gather(*(asyncio.all_tasks() - previous))
        entry = registry.get(token)
        trace = entry.figure.traces[0]
        assert trace.x.values.tolist() == ([42] if replacement else [0, 1, 2])
        assert trace.y.values.tolist() == ([52] if replacement else [10, 11, 12])
        assert [call.args[-1] for call in pushed.await_args_list] == ([] if replacement else [2, 3])
        assert entry.version == (2 if replacement else 3)

    asyncio.run(run())


def test_input_and_bound_mark_mutation_cannot_change_later_plan_binds(_fresh_registry):
    plan = build_plan("scatter_chart", (xy.scatter("x", "y", size=4),), {})
    data = {"x": [1.0], "y": np.array([2.0])}
    token = build_data_token("client", "state", "points")
    entry = _fresh_registry.publish_columns(token, data)
    bound = plan.bind(entry.columns)
    bound.children[0].props["size"] = 19
    data["x"][0] = 9
    data["y"][0] = 99
    fig = plan.bind(_fresh_registry.get_columns(token).columns).figure()
    assert (fig.pick(0, 0)["x"], fig.pick(0, 0)["y"]) == (1, 2)
    assert fig.build_payload()[0]["traces"][0]["size"]["size"] == 4


@pytest.mark.parametrize("outcome", ["recover", "fail", "unmounted"])
def test_deferred_bind_failure_belongs_to_one_column_generation(_fresh_registry, outcome):
    async def run():
        registry = _fresh_registry
        token = build_data_token("client", "state", "points")
        plan = build_plan("scatter_chart", (xy.scatter("x", "y"),), {})
        composite = build_plan_token(plan.digest, token)
        data = dict(x=[1.0], y=[2.0])
        registry.publish_columns(token, data)
        registry.publish(composite, plan.bind(data).figure(), broadcast=False)
        registry.bind_plan(token, plan.digest)
        registry.subscribe(composite, "tab", rebuildable=True)
        if outcome == "unmounted":
            registry.unsubscribe(composite, "tab")
        error, published = AsyncMock(), AsyncMock()
        registry.attach_loop(asyncio.get_running_loop())
        registry.on_error(error)
        registry.on_publish(published)
        previous = asyncio.all_tasks()
        registry.publish_columns(token, {"x": [3.0]})
        if outcome == "recover":
            registry.publish_columns(token, data)
        if outcome == "unmounted":
            registry.sweep(now=float("inf"))
            assert token not in registry._digests_by_data_token
        await asyncio.gather(*(asyncio.all_tasks() - previous))
        assert error.await_count == int(outcome == "fail")
        assert published.await_count == int(outcome == "recover")

    asyncio.run(run())


def test_setup_is_idempotent_only_for_the_same_app():
    def app():
        return SimpleNamespace(sio=Mock(), register_lifespan_task=Mock())

    first = app()
    ns = rxy.setup(first)
    assert rxy.setup(first) is ns
    first.sio.register_namespace.assert_called_once_with(ns)
    first.register_lifespan_task.assert_called_once()
    with pytest.raises(RuntimeError, match="different app"):
        rxy.setup(app())


def test_largest_valid_composite_subscribes_but_opaque_cap_is_unchanged(_fresh_registry):
    client = "a" * 256
    token = build_plan_token("b" * 64, build_data_token(client, "s" * 512, "v" * 256))
    _fresh_registry.publish(token, _chart([1], [2]).figure(), broadcast=False)
    ns = XYNamespace(_fresh_registry)
    ns.get_session = AsyncMock(return_value={"client_token": client})
    ns._is_connected = lambda sid: True
    ns.enter_room = AsyncMock()
    ns.emit = AsyncMock()
    asyncio.run(ns.on_sub("tab", {"fig": token, "mid": "m1"}))
    assert ns.emit.await_args.args[0] == "payload"
    assert ns._token_of({"fig": "a" * 513}) is None
    assert ns._token_of({"fig": token + "x"}) is None


def test_filter_is_local_to_the_request_and_resolved_selection(_fresh_registry):
    async def run():
        chart = xy.chart(xy.scatter([1, 2, 3], [1, 2, 3], color=["a", "b", "a"]))
        token = rxy.register(chart).token
        ns = XYNamespace(_fresh_registry)
        ns.emit = AsyncMock()
        bounds = dict(x0=0, x1=4, y0=0, y1=4)

        async def select(mid, hidden):
            ns.emit.reset_mock()
            msg = dict(type="select", include_rows=True, **bounds)
            await ns.on_msg("tab", {"fig": token, "mid": mid, "hidden": hidden, "m": msg})
            if ns.emit.await_count == 0:
                return None
            return ns.emit.await_args.args[1]["message"]

        all_off = [{"trace": 0}]
        assert (await select("first", all_off))["total"] == 0
        assert (await select("second", []))["total"] == 3
        reply = await select("first", [{"trace": 0, "category": 0}])
        assert reply["total"] == 1
        event = {
            "type": "select_end",
            "token": token,
            "selection": {**reply, "data_bounds": bounds},
        }
        assert rxy.resolve_selection(event).index.tolist() == [1]
        assert await select("first", [*all_off, {"trace": 99}]) is None
        assert (await select("remounted", None))["total"] == 3

    asyncio.run(run())


def test_large_selection_reply_and_push_pack_all_traces(_fresh_registry):
    async def run():
        chart = xy.chart(*(xy.scatter([0, 1], [0, 1], color="blue") for _ in range(11)))
        token = _fresh_registry.register(chart.figure())
        ns = XYNamespace(_fresh_registry)
        ns.emit = AsyncMock()

        def check(kind):
            event, data = ns.emit.await_args.args
            assert event == "msg" and data["message"]["type"] == kind
            assert data["buffer_layout"] == "xybf" and len(data["buffers"]) == 1
            buffers = decode_frame(data["buffers"][0]).buffers
            assert len(buffers) == len(data["message"]["traces"]) == 11
            for trace in data["message"]["traces"]:
                assert np.frombuffer(buffers[trace["buf"]], np.uint32).tolist() == [1]

        msg = dict(type="select", x0=0.5, x1=2, y0=0.5, y1=2)
        await ns.on_msg("tab", {"fig": token, "mid": "a", "m": msg})
        check("selection")
        message, buffers = chart.figure().selection_rows_message({i: [1] for i in range(11)})
        await ns.broadcast_message(token, message, buffers, version=1)
        check("selection_rows")

    asyncio.run(run())


def test_repeating_inline_keeps_original_mount_live(_fresh_registry):
    async def run():
        chart = _chart([1, 2], [3, 4])
        token = rxy.inline(chart).token
        ns = XYNamespace(_fresh_registry)
        ns.get_session = AsyncMock(return_value={"client_token": "client"})
        ns._is_connected = lambda sid: True
        ns.enter_room = AsyncMock()
        ns.emit = AsyncMock()
        await ns.on_sub("tab", {"fig": token, "mid": "first"})
        version = ns.emit.await_args.args[1]["version"]
        ns.emit.reset_mock()
        assert rxy.inline(_chart([1, 2], [3, 4])).token == token
        request = dict(type="pick", trace=0, index=1)
        await ns.on_msg("tab", dict(fig=token, mid="first", v=version, m=request))
        ns.emit.assert_awaited_once()
        event, reply = ns.emit.await_args.args
        assert event == "msg" and reply["version"] == version
        assert reply["mid"] == "first" and reply["message"]["row"]["y"] == 4

    asyncio.run(run())


def test_fixed_registration_does_not_inherit_a_callers_drill_epoch(_fresh_registry):
    x = np.arange(300000.0)
    fig = xy.chart(xy.scatter(x, np.sin(x), density=True)).figure()
    initial = rxy.inline(fig)

    def first_drill(figure):
        update, _ = figure.density_view(0, 100, 200, -1, 1, 512, 384)
        return update["traces"][0]["drill_seq"]

    first = first_drill(fig)
    assert rxy.inline(fig) == initial
    fresh = _fresh_registry.get(rxy.register(fig).token).figure
    assert first_drill(fresh) == first


def test_inline_address_is_independent_of_past_m4_views():
    x = np.arange(12000.0)
    fig = xy.chart(xy.line(x, x)).figure()
    initial = rxy.inline(fig)
    fig.build_payload(8192)
    fig.decimate_view(0, 100, 320)
    assert rxy.inline(fig) == initial
