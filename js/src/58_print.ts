import { ChartView } from "./50_chartview";

// ---------------------------------------------------------------------------
// Browser printing (spec/api/export.md § Printing a page).
//
// A chart's marks live on a canvas sized for the screen's devicePixelRatio,
// and a native WebGL canvas need not retain its drawing buffer, so printing a
// page could put blank or blurry plots on paper. On `beforeprint` every live
// view re-lays out its canvases at a print resolution (PRINT_DPRS, bounded
// by PRINT_MAX_PIXELS per canvas) and draws one frame synchronously — the print
// snapshot is taken after the event handlers return, before any animation
// frame. A native (non-shared-host) WebGL canvas is additionally frozen into a
// 2D stand-in so the print path never depends on buffer preservation. A view
// whose context the governor released already shows its 2D stand-in and
// prints that. `afterprint` restores the screen resolution and redraws.
//
// Headless printing (CDP Page.printToPDF) dispatches `beforeprint` as well; the
// `print` media query is a second trigger for engines that only flip the
// media, and both paths are idempotent.
// ---------------------------------------------------------------------------

// Print resolutions to try, best first: 4x is ~384 dpi on paper (CSS px are
// 1/96 in). Powers of two only — Chrome prints a canvas repainted after its
// last presented frame with a quantized scale unless its backing store is a
// power-of-two multiple of its CSS box (3x drew the plot ~1.6% narrower than
// its axes on paper).
const PRINT_DPRS = [4, 2, 1];
// Upper bound on one canvas backing store while printing (~48 MB RGBA).
const PRINT_MAX_PIXELS = 12_000_000;

const PRINT_VIEWS: Set<any> = new Set();
const PRINT_WINDOWS: WeakSet<Window> = new WeakSet();

function enterPrint() {
  for (const view of PRINT_VIEWS) {
    try {
      view._enterPrint();
    } catch (error) {
      console.warn("xy: print preparation failed", error);
    }
  }
}

function leavePrint() {
  for (const view of PRINT_VIEWS) {
    try {
      view._leavePrint();
    } catch (error) {
      console.warn("xy: print restore failed", error);
    }
  }
}

function installPrintListeners(win: Window) {
  if (!win || PRINT_WINDOWS.has(win)) return;
  PRINT_WINDOWS.add(win);
  win.addEventListener("beforeprint", enterPrint);
  win.addEventListener("afterprint", leavePrint);
  const media = typeof win.matchMedia === "function" ? win.matchMedia("print") : null;
  media?.addEventListener?.("change", (event) => (event.matches ? enterPrint() : leavePrint()));
}

Object.assign(ChartView.prototype, {
  _registerPrint() {
    PRINT_VIEWS.add(this);
    const win = this.root?.ownerDocument?.defaultView;
    if (win) installPrintListeners(win);
  },

  _unregisterPrint() {
    if (this._printState) this._leavePrint();
    PRINT_VIEWS.delete(this);
  },

  // The print resolution for this view: the largest power of two whose
  // biggest canvas (the full-size chrome layer) stays under PRINT_MAX_PIXELS.
  _printDprFor() {
    const area = Math.max(1, this.size?.w || 1) * Math.max(1, this.size?.h || 1);
    return PRINT_DPRS.find((dpr) => area * dpr * dpr <= PRINT_MAX_PIXELS) ?? 1;
  },

  _enterPrint() {
    if (this._printState || this._destroyed) return;
    if (!this.root?.isConnected) return;
    const state: any = { dpr: this.dpr, snapshot: null };
    this._printState = state;
    // A governed release (or a lost context) already shows a 2D stand-in of
    // its last frame; there is no context to redraw at print resolution.
    if (!this.gl || this._glLost) return;
    const dpr = this._printDprFor();
    if (this._raf) cancelAnimationFrame(this._raf);
    this._raf = null;
    if (dpr !== this.dpr) {
      this.dpr = dpr;
      this._rescaleDprBakedBuffers();
      this._applyLayout();
    }
    this._drawNow();
    if (!this._glHost) state.snapshot = this._printFreezeGlCanvas();
  },

  _leavePrint() {
    const state = this._printState;
    if (!state) return;
    this._printState = null;
    if (state.snapshot) {
      state.snapshot.remove();
      this.canvas.style.visibility = "";
    }
    if (this._destroyed || !this.gl || this._glLost) return;
    const dpr = window.devicePixelRatio || state.dpr || 1;
    if (this._raf) cancelAnimationFrame(this._raf);
    this._raf = null;
    if (dpr !== this.dpr) {
      this.dpr = dpr;
      this._rescaleDprBakedBuffers();
      this._applyLayout();
    }
    this._drawNow();
  },

  // Copy the just-drawn native WebGL frame into a 2D canvas that prints
  // regardless of drawing-buffer preservation, and hide the GL canvas behind
  // it. Same pixel path as the governed-release stand-in.
  _printFreezeGlCanvas() {
    const snap = document.createElement("canvas");
    snap.dataset.xyPrintSnapshot = "";
    try {
      if (!this._copyGlFrameTo(snap)) return null;
    } catch (_error) {
      return null; // the live canvas still prints; it just may not be frozen
    }
    snap.style.cssText = this.canvas.style.cssText;
    snap.style.pointerEvents = "none";
    this.canvas.before(snap);
    this.canvas.style.visibility = "hidden";
    return snap;
  },
});

// The registry hooks are optional on the prototype (see the constructor), so
// a bundle that omits this module simply has no print handling.
export { PRINT_DPRS, PRINT_MAX_PIXELS };
