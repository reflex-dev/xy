"""Public chart keyword discovery, interaction forwarding and eager callback checks."""

import inspect
from dataclasses import fields
from functools import partial
from typing import Unpack, get_args, get_origin, get_type_hints

import pytest

import xy
from xy.components import Chart, Interaction


def test_chart_signatures_and_type_hints_cover_the_same_options():
    chart_hints = get_type_hints(Chart.__init__)
    shared = {
        key: chart_hints[key]
        for key, param in inspect.signature(Chart.__init__).parameters.items()
        if param.kind == param.KEYWORD_ONLY
    }
    for name in xy.__all__:
        if name not in ("chart", "wind_rose") and not name.endswith("_chart"):
            continue
        factory = getattr(xy, name)
        signature = inspect.signature(factory)
        props = get_type_hints(factory)["props"]
        assert get_origin(props) is Unpack
        typed = get_type_hints(get_args(props)[0])
        assert shared.items() <= typed.items(), name
        assert typed.keys() <= signature.parameters.keys(), name
        assert signature.parameters["width"].default == 900
        docstring = inspect.getdoc(factory)
        for option in signature.parameters:
            assert f"{option}:" in docstring, (name, option)
        with pytest.raises(TypeError):
            signature.bind_partial(wdith=300)
    assert "node_width" in inspect.signature(xy.sankey_chart).parameters
    assert "show_dropoff" in inspect.signature(xy.funnel_chart).parameters
    assert inspect.signature(xy.polar_chart).parameters["coords"].default == "polar"


def test_every_interaction_option_works_alone_and_with_a_sibling():
    values = dict.fromkeys((field.name for field in fields(Interaction)), False)
    values.update(
        pan_axes=("x",),
        zoom_axes=("x",),
        reset_axes=("x",),
        link_axes=("x",),
        link_group="test",
        zoom_limits=(1, 2),
        default_drag_action="pan",
    )
    assert values.keys() == inspect.signature(xy.interaction_config).parameters.keys()
    for name, value in values.items():
        mark = xy.scatter([1], [1])
        options = {name: value}
        expected = xy.chart(mark, xy.interaction_config(**options)).figure().interaction
        assert name in expected
        assert xy.chart(mark, **options).figure().interaction == expected
        unrelated = "hover" if name == "click" else "click"
        assert xy.chart(mark, **options, **{unrelated: True}).figure().interaction == {
            **expected,
            unrelated: True,
        }


def test_link_axes_with_group_child_and_handler_precedence():
    mark = xy.scatter([1], [1])
    group = xy.interaction_config(link_group="test", history=False, click=False)
    with pytest.raises(ValueError, match="link_axes"):
        xy.chart(mark, group, link_axes=("missing",)).figure()
    chart = xy.chart(
        mark,
        group,
        xy.interaction_config(history=True),
        history=False,
        link_axes=("x",),
        on_click=[].append,
    )
    assert chart.figure().build_payload()[0]["interaction"] == {
        "link_group": "test",
        "link_axes": ["x"],
        "history": True,
        "click": True,
    }


@pytest.mark.parametrize(
    "name", ["on_click", "on_hover", "on_brush", "on_select", "on_view_change"]
)
@pytest.mark.parametrize(
    "callback", [False, lambda: None, lambda x, y: None, lambda *, event: None]
)
def test_invalid_callback_is_rejected_before_render(name, callback):
    with pytest.raises(TypeError, match=name):
        xy.scatter_chart(**{name: callback})
    with pytest.raises(TypeError, match=name):
        xy.facet_chart(by=["a"], **{name: callback})


def test_callable_objects_partials_and_flexible_signatures_are_supported():
    class Handler:
        def __call__(self, event):
            raise AssertionError("callbacks must not run at construction")

    xy.chart(
        on_click=Handler(),
        on_hover=partial(lambda x, event: None, 1),
        on_select=[].append,
        on_brush=lambda *args: None,
        on_view_change=lambda e, y=1: None,
    )


def test_animation_callback_arity_is_validated_too():
    with pytest.raises(ValueError, match="on_start"):
        xy.animation(on_start=lambda: None)
