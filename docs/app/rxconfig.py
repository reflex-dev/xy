"""Reflex configuration for the XY documentation site."""

import reflex as rx
from reflex_base.constants.installer import PackageJson
from reflex_site_shared.plugins import SharedSiteStylesPlugin
from xy_docs.config import DOCS_CONFIG
from xy_docs.plugins import XYDocsAgentFilesPlugin
from xy_docs.prerender import XyDocsMarkdownPlugin

import reflex_xy

# Reflex re-adds its own pins after the frozen install. Keep the router
# packages aligned until Reflex ships patched defaults. The lockfile uses
# minimatch 6.2.3 because fs-routes needs makeRe, removed in minimatch 11.
if PackageJson.DEPENDENCIES["react-router"] == "8.4.0":
    PackageJson._react_router_version = "8.5.3"
    PackageJson.DEV_DEPENDENCIES["@react-router/dev"] = "8.5.3"
    PackageJson.DEV_DEPENDENCIES["@react-router/fs-routes"] = "8.5.3"
if PackageJson.DEV_DEPENDENCIES["vite"] in {"8.3.2", "8.3.5"}:
    PackageJson.DEV_DEPENDENCIES["vite"] = "8.3.7"

config = rx.Config(
    app_name="xy_docs",
    frontend_path="/docs/xy",
    frontend_packages=[
        "tailwindcss-animated@2.0.0",
        "tailwindcss-scroll-mask@0.0.3",
        "es-toolkit@1.54.0",
        "@fontsource-variable/instrument-sans@5.2.8",
        "@fontsource-variable/jetbrains-mono@5.2.8",
        "@fontsource-variable/inter@5.3.0",
        "@fontsource-variable/geist@5.3.0",
    ],
    telemetry_enabled=False,
    show_built_with_reflex=False,
    plugins=[
        rx.plugins.TailwindV4Plugin(config={"darkMode": "selector"}),
        SharedSiteStylesPlugin(),
        rx.plugins.RadixThemesPlugin(),
        rx.plugins.SitemapPlugin(trailing_slash="always"),
        XyDocsMarkdownPlugin(docs=DOCS_CONFIG),
        XYDocsAgentFilesPlugin(docs=DOCS_CONFIG),
        reflex_xy.XYPlugin(),
    ],
)
