"""Integration contracts for XY's wrapper around the shared docs layout."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import reflex as rx
from reflex_site_shared.docs import DocsPage, NavigationItem
from xy_docs.xy_docs import xy_docs_layout


def _walk(component: rx.Component) -> Iterator[rx.Component]:
    """Find semantic elements without depending on the shared child order."""
    yield component
    for child in component.children:
        yield from _walk(child)


@pytest.mark.parametrize(
    ("route", "expected_links"),
    (
        ("/", (("Next", "/overview/installation/"),)),
        (
            "/overview/installation/",
            (("Back", "/"), ("Next", "/overview/first-chart/")),
        ),
        ("/overview/first-chart/", (("Back", "/overview/installation/"),)),
    ),
    ids=("first-page", "middle-page", "last-page"),
)
def test_shared_layout_preserves_article_and_adjacent_pages(
    tmp_path: Path,
    route: str,
    expected_links: tuple[tuple[str, str], ...],
) -> None:
    """Keep content styled and adjacent links correct at both navigation edges."""
    navigation = (
        NavigationItem(title="Overview", route="/"),
        NavigationItem(title="Installation", route="/overview/installation/"),
        NavigationItem(title="First chart", route="/overview/first-chart/"),
    )
    page = DocsPage(
        source_path=tmp_path / "index.md",
        relative_path=Path("index.md"),
        route=route,
        title="Layout contract",
        description=None,
        metadata={},
        content="# Layout contract",
    )
    content = rx.el.p("Article content must survive the layout wrapper.")
    nodes = tuple(_walk(xy_docs_layout(page, content, navigation)))

    articles = [node for node in nodes if node.tag == "article"]
    assert len(articles) == 1
    assert "docs-article" in str(articles[0].class_name).strip('"').split()
    assert content in articles[0].children

    pagers = [
        node
        for node in nodes
        if node.tag == "nav"
        and str(node.custom_attrs.get("aria-label")).strip('"') == "Previous and next pages"
    ]
    assert len(pagers) == 1
    pager = pagers[0]
    assert {"grid", "grid-cols-2"} <= set(str(pager.class_name).strip('"').split())
    # An exact child count also rejects leftover spacers or missing-link fragments.
    assert len(pager.children) == len(expected_links)
    for link, (label, destination) in zip(pager.children, expected_links, strict=True):
        assert link.tag == "Link"
        assert str(link.to).strip('"') == destination
        assert label in str(link.children[0])
        assert ("col-start-2" in str(link.class_name)) == (label == "Next")


def test_production_navigation_and_reference() -> None:
    """Exercise actual scroll areas, the mobile drawer and native type disclosure."""
    base = os.environ.get("XY_DOCS_BASE_URL")
    if base is None:
        pytest.skip("Requires a running production docs server")

    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 650}, reduced_motion="reduce")
        page.goto(f"{base.rstrip('/')}/charts/scatter/", wait_until="domcontentloaded")
        expect(page.locator(".docs-navbar-search button").first).to_be_visible()
        sidebar = page.locator(".docs-sidebar > div").first
        for height in (104, 64):
            expect(page.locator(".docs-nav-frame")).to_have_css("height", f"{height}px")
            sidebar.evaluate("node => node.scrollTop = 0")
            assert sidebar.bounding_box()["y"] == height
            sidebar.hover()
            page.mouse.wheel(0, 320)
            page.wait_for_function("document.querySelector('.docs-sidebar > div').scrollTop > 0")
            assert page.evaluate("scrollY") == 0
            page.locator(".docs-article h1").hover()
            page.mouse.wheel(0, 320)
            page.wait_for_function("scrollY > 0")
            assert sidebar.bounding_box()["y"] == height
            assert sidebar.evaluate("node => node.scrollTop") > 0
            page.evaluate("window.scrollTo(0, 0)")
            if height == 104:
                page.get_by_role("button", name="Dismiss announcement").click()

        page.locator('#toc-navigation a[href$="#api-reference"]').click()
        heading = page.locator("#api-reference")
        expect(heading).to_be_in_viewport()
        assert heading.bounding_box()["y"] >= 64
        disclosure = page.locator(".xy-api-disclosure").first
        summary = disclosure.locator("summary")
        summary.focus()
        summary.press("Enter")
        assert disclosure.evaluate("node => node.open")
        for width in (768, 390, 320):
            page.set_viewport_size({"width": width, "height": 800})
            expect(page.locator(".docs-sidebar")).to_be_hidden()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert disclosure.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
        page.get_by_role("button", name="Open documentation navigation").click()
        expect(page.locator(".docs-sidebar-drawer")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator(".docs-sidebar-drawer")).to_be_hidden()

        page.goto(f"{base.rstrip('/')}/core-concepts/data/", wait_until="domcontentloaded")
        data = page.get_by_role("tab", name="Data", exact=True).first
        expect(data).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        data.click()
        expect(data).to_have_attribute("aria-selected", "true")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def test_composite_examples_keep_the_last_legend_value_visible() -> None:
    """Catch a clipped final allocation row and overlapping market legend columns."""
    base = os.environ.get("XY_DOCS_BASE_URL")
    if base is None:
        pytest.skip("Requires a running production docs server")

    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        for route, value in (("radial-bar-chart", "$140,000"), ("pie-chart", "$21B")):
            page.goto(f"{base.rstrip('/')}/charts/{route}/", wait_until="domcontentloaded")
            label = page.locator(".xy-example-viewport").get_by_text(value, exact=True).first
            expect(label).to_be_visible()
            for width in (1440, 768, 320):
                page.set_viewport_size({"width": width, "height": 900})
                assert label.evaluate(
                    """node => {
                        const view = node.closest('.xy-example-viewport');
                        return view.scrollHeight <= view.clientHeight + 1
                            && view.scrollWidth <= view.clientWidth + 1;
                    }"""
                ), (route, width)
                if route == "radial-bar-chart":
                    rings = page.locator(".xy-example-viewport .grid-cols-5 .aspect-square")
                    expect(rings).to_have_count(5)
                    assert rings.evaluate_all(
                        "nodes => nodes.every(el => Math.abs(el.offsetWidth - el.offsetHeight) <= 1)"
                    )
        browser.close()
