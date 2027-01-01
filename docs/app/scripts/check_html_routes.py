"""Validate human-facing documentation routes."""

import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from reflex_site_shared.docs import discover_docs
from xy_docs.config import DOCS_CONFIG, DOCS_REDIRECTS

APP_ROOT = Path(__file__).resolve().parents[1]
CLIENT_ROOT = APP_ROOT / ".web" / "build" / "client"
BUILD_ROOT = CLIENT_ROOT / "docs" / "xy"
ROUTES_ROOT = APP_ROOT / ".web" / "app" / "routes"
LIVE_PREVIEW_MARKERS = ("python demo exec", "python demo-only exec")
INLINE_SVG_PREVIEW_ROUTES = {"/overview/gallery/"}
INLINE_SVG_PREVIEW_COUNT = 36
XY_PAYLOAD_PATTERN = re.compile(r'["\'](?P<url>/docs/xy/xy/[a-f0-9]+\.xyf)["\']')
XY_PAYLOAD_MAGIC = b"XYBF"
LLMS_DIRECTIVE = "For AI agents: the complete XY documentation index is at"


class _ElementIdParser(HTMLParser):
    """Collect element IDs from prerendered HTML, including inline SVG."""

    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.links: set[str] = set()

    @property
    def duplicates(self) -> tuple[str, ...]:
        """Return IDs that occur more than once on this page."""
        return tuple(key for key, count in Counter(self.ids).items() if count > 1)

    def _collect_ids(self, attrs: list[tuple[str, str | None]]) -> None:
        """Record non-empty IDs from one start tag."""
        self.ids.extend(value for name, value in attrs if name == "id" and value)

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """Collect IDs from a normal start tag."""
        self._collect_ids(attrs)
        if tag == "a" and (href := dict(attrs).get("href")) and "#" in href:
            self.links.add(href)

    def handle_startendtag(
        self,
        _tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """Collect IDs from a self-closing start tag."""
        self._collect_ids(attrs)


def _parse_html(source: str) -> _ElementIdParser:
    parser = _ElementIdParser()
    parser.feed(source)
    parser.close()
    return parser


def duplicate_html_ids(source: str) -> tuple[str, ...]:
    """Return duplicate element IDs from a complete prerendered document."""
    return _parse_html(source).duplicates


def validate_unique_html_ids(page_route: str, html_path: Path, source: str) -> _ElementIdParser:
    """Reject repeated IDs anywhere in a complete prerendered route."""
    parser = _parse_html(source)
    if duplicates := parser.duplicates:
        msg = (
            f"Prerendered route has duplicate element IDs {duplicates}: {page_route} ({html_path})"
        )
        raise RuntimeError(msg)
    return parser


def validate_route_anchors(pages: dict[str, _ElementIdParser]) -> None:
    """Resolve local and cross-page fragments against actual prerendered IDs."""
    root = "https://reflex.dev/docs/xy"
    for route, page in pages.items():
        for href in sorted(page.links):
            url = urlsplit(urljoin(root + route, href))
            if (
                url.netloc != "reflex.dev"
                or not url.path.startswith("/docs/xy/")
                or not url.fragment
            ):
                continue
            target = url.path.removeprefix("/docs/xy").rstrip("/") + "/"
            if target not in pages or unquote(url.fragment) not in pages[target].ids:
                msg = f"Broken documentation anchor on {route}: {href}"
                raise RuntimeError(msg)


def route_html_paths(route: str) -> tuple[Path, ...]:
    """Return supported prerendered HTML paths for a route.

    Args:
        route: Public documentation route.

    Returns:
        Current flat-file and legacy directory-index HTML paths.
    """
    route_path = route.strip("/")
    if not route_path:
        return (
            BUILD_ROOT.with_suffix(".html"),
            BUILD_ROOT / "index.html",
        )
    return (
        BUILD_ROOT / f"{route_path}.html",
        BUILD_ROOT / route_path / "index.html",
    )


def fallback_html_paths() -> tuple[Path, ...]:
    """Return current and legacy Reflex SPA fallback paths."""
    return (
        BUILD_ROOT / "404.html",
        BUILD_ROOT / "__spa-fallback.html",
    )


def prerender_layout_index() -> int:
    """Return the active Reflex export layout's candidate index."""
    fallbacks = fallback_html_paths()
    layout_index = next((index for index, path in enumerate(fallbacks) if path.is_file()), None)
    if layout_index is None:
        msg = f"Missing SPA fallback: {fallbacks!r}"
        raise RuntimeError(msg)
    return layout_index


def route_module_path(route: str) -> Path:
    """Return the generated React route module for a docs route.

    Args:
        route: Public documentation route.

    Returns:
        Generated route module path.
    """
    parts = route.strip("/").split("/") if route.strip("/") else []
    filename = ".".join(f"[{part}]" for part in parts) + "._index.jsx" if parts else "_index.jsx"
    return ROUTES_ROOT / filename


def validate_live_preview(page_route: str, module_path: Path) -> None:
    """Validate a compiled live preview and each payload it references.

    Args:
        page_route: Public route used in validation errors.
        module_path: Generated React route module to inspect.

    Raises:
        RuntimeError: If the route omits XYChart or references an invalid payload.
    """
    source = module_path.read_text(encoding="utf-8")
    if "XYChart" not in source:
        msg = f"Live-preview route does not compile XYChart: {page_route}"
        raise RuntimeError(msg)

    payload_urls = set(XY_PAYLOAD_PATTERN.findall(source))
    if not payload_urls:
        msg = f"Live-preview route has no static XY payload: {page_route}"
        raise RuntimeError(msg)

    for payload_url in payload_urls:
        payload_path = CLIENT_ROOT / payload_url.lstrip("/")
        if not payload_path.is_file():
            msg = f"Missing XY payload for {page_route}: {payload_path}"
            raise RuntimeError(msg)
        if not payload_path.read_bytes().startswith(XY_PAYLOAD_MAGIC):
            msg = f"Invalid XY payload for {page_route}: {payload_path}"
            raise RuntimeError(msg)


def validate_inline_svg_gallery(page_route: str, module_path: Path) -> None:
    """Validate the code-native chart tiles in the compiled gallery route."""
    source = module_path.read_text(encoding="utf-8")
    preview_count = source.count('viewBox=\\"0 0 320 232\\"')
    if preview_count != INLINE_SVG_PREVIEW_COUNT:
        msg = (
            f"Inline SVG gallery has {preview_count} previews, "
            f"expected {INLINE_SVG_PREVIEW_COUNT}: {page_route}"
        )
        raise RuntimeError(msg)
    for marker in ("gallery-preview-surface", "aspect-[320/232]", "shadow-small"):
        if marker not in source:
            msg = f"Inline SVG gallery omits {marker!r}: {page_route}"
            raise RuntimeError(msg)


def main() -> None:
    """Check every generated docs route."""
    layout_index = prerender_layout_index()

    pages = discover_docs(DOCS_CONFIG)
    documents = {}
    for page in pages:
        module_path = route_module_path(page.route)
        if not module_path.is_file():
            msg = f"Missing compiled documentation route: {module_path}"
            raise RuntimeError(msg)
        if page.route in INLINE_SVG_PREVIEW_ROUTES:
            validate_inline_svg_gallery(page.route, module_path)
        if any(marker in page.content for marker in LIVE_PREVIEW_MARKERS):
            validate_live_preview(page.route, module_path)
        html_paths = route_html_paths(page.route)
        html_path = html_paths[layout_index]
        if not html_path.is_file():
            msg = f"Missing prerendered documentation route: {html_path}"
            raise RuntimeError(msg)
        html = html_path.read_text(encoding="utf-8")
        if LLMS_DIRECTIVE not in html:
            msg = f"Prerendered route omits the llms.txt directive: {html_path}"
            raise RuntimeError(msg)
        documents[page.route] = validate_unique_html_ids(page.route, html_path, html)
    validate_route_anchors(documents)

    for route in DOCS_REDIRECTS:
        module_path = route_module_path(route)
        if not module_path.is_file():
            msg = f"Missing compiled redirect route: {module_path}"
            raise RuntimeError(msg)
        html_path = route_html_paths(route)[layout_index]
        if not html_path.is_file():
            msg = f"Missing prerendered redirect route: {html_path}"
            raise RuntimeError(msg)
        validate_unique_html_ids(
            route,
            html_path,
            html_path.read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    main()
