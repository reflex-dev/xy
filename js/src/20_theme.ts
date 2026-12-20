// ---------------------------------------------------------------------------
// Colors & theming (§36: chrome inherits CSS; marks read --chart-* tokens)
// ---------------------------------------------------------------------------

// A computed-style `rgb()`/`rgba()` string as unit RGBA, or null if the value
// is not one (`transparent` resolves to rgba(0,0,0,0) and parses fine; a
// keyword like `none` does not). Every consumer of a computed color goes
// through here so the two readers below cannot drift.
function parseRgbFunc(raw) {
  const m = raw && raw.match(/rgba?\(([^)]+)\)/);
  if (!m) return null;
  const parts = m[1].split(/[,/\s]+/).filter(Boolean).map(Number);
  const [r, g, b, a = 1] = parts;
  return [r / 255, g / 255, b / 255, a];
}

function resolveCssColor(host, expr) {
  const probe = document.createElement("span");
  probe.style.display = "none";
  probe.style.color = expr;
  host.appendChild(probe);
  const rgb = getComputedStyle(probe).color;
  host.removeChild(probe);
  return parseRgbFunc(rgb);
}

function cssToken(el, name) {
  const v = getComputedStyle(el).getPropertyValue(name).trim();
  return v || null;
}

export function hexColor(hex) {
  const h = hex.replace("#", "");
  if (!/^(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(h)) {
    return null;
  }
  const full = h.length === 3 || h.length === 4 ? [...h].map((c) => c + c).join("") : h;
  const n = parseInt(full.slice(0, 6), 16);
  const a = full.length === 8 ? parseInt(full.slice(6, 8), 16) / 255 : 1;
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255, a];
}

export function parseColor(host, c, fallback) {
  if (!c) return fallback;
  if (typeof c !== "string") return fallback;
  const expr = c.trim();
  if (!expr) return fallback;
  const out = expr.startsWith("#") ? hexColor(expr) : resolveCssColor(host, expr);
  if (out) return out;
  // Validated figures never land here — the Python build gate rejects
  // malformed colors (src/css.rs) — but a hand-written spec can. Say so
  // instead of silently painting the fallback color.
  if (typeof console !== "undefined" && console.warn) {
    console.warn(`xy: unresolvable color ${JSON.stringify(expr)}; using fallback`);
  }
  return fallback;
}

// The color actually painted behind the chart's marks. The canvas is
// transparent-capable, so when the theme sets no --chart-bg the visual
// backdrop is the nearest ancestor that paints a background — walk up and
// take the first non-transparent computed background-color. With nothing
// painted anywhere, fall back by scheme: near-black under the `.dark`
// ancestor convention (XY_CHROME_CSS below), else white. Legend dims blend
// toward this color; blending toward a white fallback on a dark page reads
// as sibling categories BRIGHTENING into pastels instead of fading.
export function chartBackdrop(root, themeBg) {
  if (Array.isArray(themeBg) && themeBg[3] > 0.01) return themeBg;
  for (let el = root; el; el = el.parentElement) {
    const c = parseRgbFunc(getComputedStyle(el).backgroundColor);
    if (c && c[3] > 0.01) return [c[0], c[1], c[2], 1];
  }
  return root.closest && root.closest(".dark") ? [0.043, 0.051, 0.063, 1] : [1, 1, 1, 1];
}

export function readTheme(root) {
  const text = resolveCssColor(root, "currentColor") || [0.2, 0.2, 0.2, 1];
  const withA = (c, a) => [c[0], c[1], c[2], a];
  const tok = (name) => {
    const v = cssToken(root, name);
    return v ? resolveCssColor(root, v) || null : null;
  };
  return {
    bg: tok("--chart-bg"),
    grid: tok("--chart-grid") || withA(text, 0.14),
    axis: tok("--chart-axis") || withA(text, 0.55),
    label: tok("--chart-text") || withA(text, 0.85),
  };
}

export function cssColor([r, g, b, a]: any) {
  return `rgba(${Math.round(r * 255)},${Math.round(g * 255)},${Math.round(b * 255)},${a})`;
}

// Chrome *visual* defaults, one stylesheet per document. Rules live in the
// low-priority `base` cascade layer and are zero-specificity except for button
// rules, whose element/attribute selector must beat host form resets. Unlayered
// author CSS, later utility layers (including Tailwind), and inline `styles[slot]`
// therefore beat them without !important. The elements carry
// only structural inline styles (position/size/z-index/state); background,
// color, padding, border, font, and box-shadow stay overridable here.
// All colors flow through --chart-* tokens so container theming still cascades.
//
// The reduction badges, modebar surface, and selection-band defaults are
// scheme-aware:
// they read internal --xy-* defaults that flip to a dark palette whenever a
// `.dark` class sits on the chart root or any ancestor — the class-on-root
// convention every host we target uses (Reflex/next-themes, Radix Themes,
// Tailwind). These remain zero-specificity :where() rules, so public
// --chart-badge-* / --chart-modebar-* tokens or utility classes override them.
//
// Every chrome text slot below either declares `font-weight:400` or declares
// no weight at all and inherits 400. Matplotlib's `axes.titleweight`,
// `axes.labelweight` and `font.weight` all default to "normal", and its legend
// title and colorbar label are normal too, so 400 is the parity default for
// title, axis titles, annotations, legend titles and colorbar titles alike.
// The SVG (`python/xy/_svg.py`) and native raster (`python/xy/_raster.py`)
// exporters carry the same 400 default — the three renderers must not
// disagree; tests/test_text_weight_defaults.py guards all three. A heavier
// weight is opt-in, via `styles[slot]`, a mark/axis text style, or the pyplot
// `axes.titleweight`/`axes.labelweight` rcParams.
export const XY_CHROME_CSS = `
@layer base{
:where(.xy [data-xy-slot="title"]){text-align:center;font-size:14px;font-weight:400;color:var(--chart-text,inherit)}
:where(.xy [data-xy-slot="tooltip"]){max-width:calc(100% - 8px);max-height:calc(100% - 8px);box-sizing:border-box;white-space:normal;overflow-wrap:anywhere;overflow:auto;background:var(--chart-tooltip-bg,rgba(20,24,33,.92));color:var(--chart-tooltip-text,#fff);padding:5px 8px;border-radius:4px;font-size:11px;line-height:1.35;box-shadow:0 2px 8px rgba(0,0,0,.3)}
:where(.xy [data-xy-slot="tooltip"][data-xy-custom-tooltip]){background:transparent;border:none;padding:0;box-shadow:none}
:where(.xy [data-xy-slot="tooltip_label"])::after{content:": "}
:where(.xy [data-xy-slot="tooltip_footer"]){margin-top:3px;opacity:.75;font-size:10px}
:where(.xy [data-xy-slot="legend"]){left:var(--xy-legend-left,auto);right:var(--xy-legend-right,auto);top:var(--xy-legend-top,auto);bottom:var(--xy-legend-bottom,auto);transform:var(--xy-legend-transform,none);max-width:var(--xy-legend-max-width);max-height:var(--xy-legend-max-height);gap:2px;font-size:11px;background:var(--chart-legend-bg,rgba(128,128,128,.08));border-radius:4px;padding:4px 8px;color:var(--chart-text,inherit)}
:where(.xy [data-xy-slot="legend_title"]){font-weight:400;text-align:center}
:where(.xy [data-xy-slot="legend_swatch"]){display:inline-block;width:var(--xy-legend-swatch-width,12px);height:var(--xy-legend-swatch-height,10px);vertical-align:-1px;background:var(--xy-legend-swatch-paint,transparent);border-radius:2px;margin-right:var(--xy-legend-swatch-margin-right,5px);fill:var(--xy-legend-swatch-fill);stroke:var(--xy-legend-swatch-stroke);stroke-width:var(--xy-legend-swatch-stroke-width);stroke-dasharray:var(--xy-legend-swatch-dasharray)}
:where(.xy [data-xy-slot="legend_swatch"] > svg){display:block;width:100%;height:100%}
:where(.xy [data-xy-slot="colorbar"]){color:var(--chart-text,inherit);font-size:10px}
:where(.xy [data-xy-slot="colorbar_bar"]){background:var(--xy-colorbar-gradient);border:1px solid currentColor;box-sizing:border-box}
:where(.xy [data-xy-slot="colorbar_line"][data-xy-colorbar-orientation="horizontal"]){border-left:var(--xy-colorbar-line-width,1px) var(--xy-colorbar-line-style,solid) var(--xy-colorbar-line-color,currentColor)}
:where(.xy [data-xy-slot="colorbar_line"][data-xy-colorbar-orientation="vertical"]){border-top:var(--xy-colorbar-line-width,1px) var(--xy-colorbar-line-style,solid) var(--xy-colorbar-line-color,currentColor)}
:where(.xy [data-xy-slot="colorbar_minor_tick"][data-xy-colorbar-orientation="horizontal"]){height:3px;border-left:1px solid currentColor}
:where(.xy [data-xy-slot="colorbar_minor_tick"][data-xy-colorbar-orientation="vertical"]){width:3px;border-top:1px solid currentColor}
:where(.xy [data-xy-slot="colorbar_title"]){font-weight:400}
:where(.xy [data-xy-slot="badge"]){gap:3px;font-size:11px;line-height:1.2}
:where(.xy [data-xy-slot="badge_item"]){padding:3px 6px;border-radius:4px;color:var(--chart-badge-text,var(--xy-badge-text));background:var(--chart-badge-bg,var(--xy-badge-bg));box-shadow:var(--xy-badge-shadow)}
:where(.xy){font:12px system-ui,sans-serif;--xy-badge-text:#0f172a;--xy-badge-bg:rgba(255,255,255,.82);--xy-badge-shadow:0 1px 4px rgba(15,23,42,.14);--xy-modebar-bg:#fff;--xy-modebar-menu-bg:#fff;--xy-modebar-hover:#edf1f6;--xy-modebar-focus:#1b212a;--xy-modebar-text:#5c6573;--xy-modebar-text-strong:#1b212a;--xy-modebar-text-soft:#798495;--xy-modebar-text-subtle:#9aa4b2;--xy-modebar-border:rgba(27,33,42,.12);--xy-modebar-separator:rgba(27,33,42,.08);--xy-modebar-active:#edf1f6;--xy-modebar-shadow:0 8px 24px rgba(28,32,36,.1),0 2px 6px rgba(28,32,36,.06);--xy-modebar-menu-shadow:0 8px 24px rgba(28,32,36,.12);--xy-modebar-button-shadow:0 1px 2px rgba(28,32,36,.06);--xy-selection:rgba(92,101,115,.6);--xy-selection-fill:rgba(92,101,115,.12)}
:where(.dark .xy,.xy.dark){--xy-badge-text:#f8fafc;--xy-badge-bg:rgba(30,35,44,.88);--xy-badge-shadow:0 1px 4px rgba(0,0,0,.5);--xy-modebar-bg:#1b1d20;--xy-modebar-menu-bg:#1b1d20;--xy-modebar-hover:#121417;--xy-modebar-focus:#e2e5e9;--xy-modebar-text:#adb4bf;--xy-modebar-text-strong:#e2e5e9;--xy-modebar-text-soft:#adb4bf;--xy-modebar-text-subtle:#7f8996;--xy-modebar-border:rgba(226,229,233,.14);--xy-modebar-separator:rgba(226,229,233,.1);--xy-modebar-active:#121417;--xy-modebar-shadow:0 8px 24px rgba(0,0,0,.3),0 2px 6px rgba(0,0,0,.22);--xy-modebar-menu-shadow:0 8px 24px rgba(0,0,0,.34);--xy-modebar-button-shadow:0 1px 2px rgba(0,0,0,.22);--xy-selection:rgba(173,180,191,.6);--xy-selection-fill:rgba(173,180,191,.12)}
:where(.xy [data-xy-slot="modebar"]){align-items:center;gap:4px;background:var(--chart-modebar-bg,var(--xy-modebar-bg));border:1px solid var(--xy-modebar-border);border-radius:10px;padding:2px;color:var(--xy-modebar-text);box-shadow:var(--xy-modebar-shadow);font-family:Inter,ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;font-size:16px;line-height:normal;cursor:grab;touch-action:none;user-select:none;will-change:left,top}
:where(.xy [data-xy-slot="modebar"].xy-dragging){cursor:grabbing}
:where(.xy [data-xy-slot="modebar"])::before{position:absolute;top:50%;right:100%;width:34px;height:40px;content:"";pointer-events:none;transform:translateY(-50%)}
:where(.xy) button[data-xy-slot="modebar_button"]{box-sizing:border-box;display:inline-flex;min-width:28px;width:auto;height:28px;align-items:center;justify-content:center;gap:4px;padding:0 6px;border:1px solid transparent;background:transparent;border-radius:8px;color:var(--xy-modebar-text-soft);cursor:pointer;font:inherit;outline:none}
:where(.xy) button[data-xy-slot="modebar_button"]:hover:not(:disabled){background:var(--chart-modebar-active,var(--xy-modebar-hover));color:var(--xy-modebar-text-strong)}
:where(.xy) button[data-xy-slot="modebar_button"]:disabled{cursor:default}
:where(.xy) button[data-xy-slot="modebar_button"][aria-expanded="true"]{background:var(--chart-modebar-active,var(--xy-modebar-hover));color:var(--xy-modebar-text-strong);box-shadow:none}
:where(.xy) button[data-xy-slot="modebar_button"] svg{display:block;width:14px;height:14px}
:where(.xy [data-xy-modebar-drag-handle]){position:absolute;top:50%;left:0;z-index:1;display:grid;width:26px;height:28px;place-items:center;border:1px solid var(--xy-modebar-border);border-radius:7px;background:var(--chart-modebar-bg,var(--xy-modebar-bg));color:var(--xy-modebar-text-strong);box-shadow:0 2px 8px rgba(28,32,36,.1);opacity:0;pointer-events:none;transform:translate3d(-75%,-50%,0);transition:opacity 120ms ease,transform 160ms cubic-bezier(.23,1,.32,1)}
:where(.dark .xy [data-xy-modebar-drag-handle],.xy.dark [data-xy-modebar-drag-handle]){box-shadow:0 2px 8px rgba(0,0,0,.24)}
:where(.xy [data-xy-modebar-drag-handle]) svg{width:14px;height:14px}
:where(.xy [data-xy-modebar-drag-handle])::after{position:absolute;top:-4px;right:-5px;bottom:-4px;width:8px;content:""}
:where(.xy [data-xy-slot="modebar"]:focus-within [data-xy-modebar-drag-handle],.xy [data-xy-slot="modebar"].xy-dragging [data-xy-modebar-drag-handle]){opacity:1;pointer-events:auto;transform:translate3d(calc(-100% - 5px),-50%,0)}
:where(.xy [data-xy-slot="modebar"].xy-dragging [data-xy-modebar-drag-handle]){cursor:grabbing}
:where(.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"])::before{right:auto;left:100%}
:where(.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"] [data-xy-modebar-drag-handle]){right:0;left:auto;transform:translate3d(75%,-50%,0)}
:where(.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"] [data-xy-modebar-drag-handle])::after{right:auto;left:-5px}
:where(.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"]:focus-within [data-xy-modebar-drag-handle],.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"].xy-dragging [data-xy-modebar-drag-handle]){transform:translate3d(calc(100% + 5px),-50%,0)}
@media (hover:hover) and (pointer:fine){:where(.xy [data-xy-slot="modebar"])::before{pointer-events:auto}:where(.xy [data-xy-slot="modebar"]:hover [data-xy-modebar-drag-handle]){opacity:1;pointer-events:auto;transform:translate3d(calc(-100% - 5px),-50%,0)}:where(.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"]:hover [data-xy-modebar-drag-handle]){transform:translate3d(calc(100% + 5px),-50%,0)}}
:where(.xy [data-xy-modebar-separator]){display:block;flex:0 0 auto;width:1px;height:16px;background:var(--xy-modebar-border)}
:where(.xy [data-xy-modebar-tool-group]){display:flex;align-items:center;gap:2px}
:where(.xy) button[data-xy-slot="modebar_button"][data-xy-modebar-menu-trigger]{min-width:60px;gap:3px;padding:0 5px;color:var(--xy-modebar-text-strong);font-size:12px;font-variant-numeric:tabular-nums}
:where(.xy) button[data-xy-slot="modebar_button"][data-xy-modebar-select-trigger]{min-width:47px;gap:4px;padding:0 6px}
:where(.xy) button[data-xy-slot="modebar_button"][data-xy-modebar-action="pan"],:where(.xy) button[data-xy-slot="modebar_button"][data-xy-modebar-export-trigger]{min-width:28px;width:28px;padding:0}
:where(.xy [data-xy-slot="modebar_icon"],.xy [data-xy-modebar-select-icon]){display:flex;flex:0 0 auto}
:where(.xy [data-xy-modebar-menu-indicator]){display:flex;flex:0 0 auto;transform:var(--xy-modebar-indicator-flip,none);transition:transform .15s}
:where(.xy) button[data-xy-slot="modebar_button"] [data-xy-modebar-menu-indicator] svg{width:10px;height:10px;color:var(--xy-modebar-text-subtle)}
:where(.xy [data-xy-modebar-menu]){box-sizing:border-box;width:144px;gap:0;padding:4px;background:var(--chart-modebar-bg,var(--xy-modebar-menu-bg));border:1px solid var(--xy-modebar-border);border-radius:8px;color:var(--xy-modebar-text);box-shadow:var(--xy-modebar-menu-shadow)}
:where(.xy [data-xy-modebar-export-menu]){width:112px}
:where(.xy) button[data-xy-modebar-menu-item]{display:grid;width:100%;height:26px;min-height:26px;grid-template-columns:14px 1fr;align-items:center;gap:8px;padding:4px 6px;border:0;border-radius:6px;background:transparent;color:var(--xy-modebar-text);font-size:12px;line-height:16px;text-align:left;white-space:nowrap}
:where(.xy) button[data-xy-modebar-menu-item]:hover:not(:disabled),:where(.xy) button[data-xy-modebar-menu-item]:focus-visible{background:var(--chart-modebar-active,var(--xy-modebar-hover));color:var(--xy-modebar-text-strong);outline:none}
:where(.xy) button[data-xy-modebar-menu-item]:disabled{cursor:not-allowed;opacity:.45}
:where(.xy [data-xy-modebar-view-history]){display:grid;grid-template-columns:1fr 1fr;gap:2px}
:where(.xy [data-xy-modebar-view-history]) button[data-xy-modebar-menu-item]{display:inline-flex;justify-content:center;gap:6px}
:where(.xy [data-xy-modebar-menu-separator]){display:block;height:1px;margin:4px -4px;background:var(--xy-modebar-separator);transform:scaleY(.5);transform-origin:center}
:where(.xy [data-xy-modebar-menu-icon]){display:flex;width:14px;flex:0 0 auto}
:where(.xy [data-xy-modebar-menu-icon] svg){width:14px;height:14px}
:where(.xy) button[data-xy-slot="modebar_button"].xy-active{border-color:var(--xy-modebar-border);background:var(--chart-modebar-active,var(--xy-modebar-active));color:var(--xy-modebar-text-strong);box-shadow:var(--xy-modebar-button-shadow)}
:where(.xy [data-xy-slot="selection"]){border:1px solid var(--chart-selection,var(--xy-selection));background:var(--chart-selection-fill,var(--xy-selection-fill))}
:where(.xy [data-xy-slot="selection"][data-xy-band="zoom"]){border-color:var(--chart-zoom-selection,var(--xy-selection));background:var(--chart-zoom-selection-fill,var(--xy-selection-fill))}
:where(.xy [data-xy-slot="selection"][data-xy-band="select-x"]){border-top:0;border-bottom:0}
:where(.xy [data-xy-slot="selection"][data-xy-band="select-y"]){border-left:0;border-right:0}
:where(.xy [data-xy-selection-lasso]){fill:var(--chart-selection-fill,var(--xy-selection-fill));stroke:var(--chart-selection,var(--xy-selection));stroke-width:1.5;stroke-linejoin:round;pointer-events:none}
:where(.xy [data-xy-selection-lasso-handle]){fill:var(--chart-bg,#fff);stroke:var(--chart-selection,var(--xy-selection));stroke-width:1.5;cursor:grab;pointer-events:all}
:where(.xy [data-xy-selection-lasso-handle][data-xy-active]){cursor:grabbing;fill:var(--chart-selection,var(--xy-selection))}
:where(.xy [data-xy-slot="crosshair_x"],.xy [data-xy-slot="crosshair_y"]){background:var(--chart-crosshair,rgba(15,23,42,.42))}
:where(.xy [data-xy-slot="tooltip_cursor"]){background:var(--chart-crosshair,rgba(15,23,42,.42))}
:where(.xy [data-xy-slot="axis_band"]){cursor:var(--xy-axis-band-cursor)}
:where(.xy [data-xy-slot="axis_line"],.xy [data-xy-slot="tick_mark"]){width:var(--xy-axis-rule-width);height:var(--xy-axis-rule-height);background:var(--xy-axis-rule-paint)}
:where(.xy [data-xy-slot="tick_label"]){color:var(--chart-text,inherit)}
:where(.xy [data-xy-slot="axis_title"]){color:var(--chart-text,inherit);font-size:12px;font-weight:400}
:where(.xy [data-xy-slot="annotation_label"]){font-size:11px;line-height:1.2;font-weight:400;color:var(--chart-annotation-text,var(--chart-text,inherit))}
:where(.xy [data-xy-slot="canvas"]){cursor:var(--chart-cursor,crosshair)}
:where(.xy [data-xy-slot="canvas"][data-xy-dragmode="pan"]){cursor:var(--chart-cursor-pan,grab)}
:where(.xy [data-xy-slot="canvas"][data-xy-dragmode="none"]){cursor:default}
:where(.xy [data-xy-slot="canvas"][data-xy-link]){cursor:pointer}
:where(.xy [data-xy-slot="canvas"]:focus-visible){outline:2px solid var(--chart-focus,#aa99ec);outline-offset:2px}
:where(.xy) button[data-xy-slot="modebar_button"]:focus-visible{box-shadow:0 0 0 2px var(--chart-modebar-focus,var(--chart-focus,var(--xy-modebar-focus))),0 0 0 3px var(--chart-modebar-bg,var(--xy-modebar-bg));outline:none}
@media (prefers-reduced-motion:reduce){:where(.xy [data-xy-slot="modebar"]),:where(.xy) button[data-xy-slot="modebar_button"],:where(.xy [data-xy-modebar-menu-indicator]){transition-duration:0s!important}:where(.xy [data-xy-modebar-drag-handle]){transform:translate3d(calc(-100% - 5px),-50%,0);transition:opacity 120ms ease}:where(.xy [data-xy-slot="modebar"][data-xy-modebar-drag-peek-side="right"] [data-xy-modebar-drag-handle]){transform:translate3d(calc(100% + 5px),-50%,0)}}
@media print{:where(.xy){break-inside:avoid}:where(.xy [data-xy-slot="modebar"],.xy [data-xy-slot="tooltip"],.xy [data-xy-slot="tooltip_cursor"],.xy [data-xy-slot="crosshair_x"],.xy [data-xy-slot="crosshair_y"]){display:none!important}}
@media (forced-colors:active){:where(.xy [data-xy-slot="modebar"],.xy [data-xy-slot="tooltip"]){border:1px solid CanvasText}:where(.xy) button[data-xy-slot="modebar_button"].xy-active{outline:2px solid Highlight}:where(.xy [data-xy-slot="canvas"]:focus){outline:2px solid Highlight}}
}
/* VS Code's Jupyter webview wraps ipywidget outputs in an opaque white card so
   widgets that assume a light page stay legible on dark editor themes — the
   same role as matplotlib's always-opaque white figure patch, so unthemed
   charts keep it. A chart that brings its own background (theme(background=),
   marked data-xy-own-bg) would sit in a white frame instead, so only those
   outputs drop the backdrop. !important because the host rule this overrides
   carries higher specificity; it stays outside the base layer because it
   overrides host CSS rather than providing an overridable default. */
.cell-output-ipywidget-background:has(.xy[data-xy-own-bg]){background:transparent!important}
`;

// Inject XY_CHROME_CSS once per DOM root (document head or shadow root), so
// multiple charts on one page share a single stylesheet.
export function ensureChromeStylesheet(node) {
  let root = node && node.getRootNode ? node.getRootNode() : document;
  const isShadow = typeof ShadowRoot !== "undefined" && root instanceof ShadowRoot;
  if (!isShadow && !(root instanceof Document)) root = document; // detached subtree
  const scope = isShadow ? root : (root.head || document.head || root.documentElement);
  if (!scope || !scope.querySelector) return;
  if (scope.querySelector("style[data-xy-chrome]")) return;
  const style = document.createElement("style");
  style.setAttribute("data-xy-chrome", "");
  style.textContent = XY_CHROME_CSS;
  scope.appendChild(style);
}

export function safeCssPaint(host, expr, fallback = [0.5, 0.5, 0.5, 1]) {
  const parsed = parseColor(host, expr, fallback);
  const color = Array.isArray(parsed) && parsed.length >= 4 && parsed.every(Number.isFinite)
    ? parsed
    : fallback;
  return cssColor(color);
}
