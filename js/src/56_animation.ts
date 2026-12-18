import { FUNNEL_SLOTS, PROTOCOL } from "./00_header";
import { ChartView } from "./50_chartview";

// Declarative data animation: one browser clock, bounded previous/next GPU
// state, no Python round-trips per frame. Full scene refreshes call
// updatePayload(); rapid updates cancel/coalesce latest-wins.

const XY_EASINGS = {
  linear: [0, 0, 1, 1],
  ease: [0.25, 0.1, 0.25, 1],
  "ease-in": [0.42, 0, 1, 1],
  "ease-out": [0, 0, 0.58, 1],
  "ease-in-out": [0.42, 0, 0.58, 1],
};

function xyCubicBezierProgress(value, points) {
  const x1 = Number(points[0]), y1 = Number(points[1]);
  const x2 = Number(points[2]), y2 = Number(points[3]);
  const sample = (t, a, b) => {
    const u = 1 - t;
    return 3 * u * u * t * a + 3 * u * t * t * b + t * t * t;
  };
  const slope = (t, a, b) => {
    const u = 1 - t;
    return 3 * u * u * a + 6 * u * t * (b - a) + 3 * t * t * (1 - b);
  };
  let t = value;
  for (let i = 0; i < 5; i++) {
    const d = slope(t, x1, x2);
    if (Math.abs(d) < 1e-6) break;
    t = Math.max(0, Math.min(1, t - (sample(t, x1, x2) - value) / d));
  }
  let lo = 0, hi = 1;
  for (let i = 0; i < 8; i++) {
    if (sample(t, x1, x2) < value) lo = t; else hi = t;
    t = (lo + hi) * 0.5;
  }
  return sample(t, y1, y2);
}

function xySpringProgress(value, policy) {
  const stiffness = Math.max(1e-6, Number(policy.stiffness) || 170);
  const damping = Math.max(1e-6, Number(policy.damping) || 26);
  const mass = Math.max(1e-6, Number(policy.mass) || 1);
  const w0 = Math.sqrt(stiffness / mass);
  const zeta = damping / (2 * Math.sqrt(stiffness * mass));
  // Six natural periods gives a duration-independent spring. Normalize the
  // sampled response by its value at the endpoint so progress reaches 1
  // continuously instead of snapping from a nearly-settled value on the last
  // frame.
  const response = (progress) => {
    const time = progress * 6 / w0;
    if (zeta < 1) {
      const wd = w0 * Math.sqrt(1 - zeta * zeta);
      return 1 - Math.exp(-zeta * w0 * time) *
        (Math.cos(wd * time) + (zeta * w0 / wd) * Math.sin(wd * time));
    }
    return 1 - Math.exp(-w0 * time) * (1 + w0 * time);
  };
  const endpoint = response(1);
  const result = Math.abs(endpoint) > 1e-9 ? response(value) / endpoint : value;
  return Math.max(0, Math.min(1.15, result));
}

function xyAnimationEase(value, easing) {
  if (easing && typeof easing === "object" && !Array.isArray(easing) && easing.type === "spring") {
    return xySpringProgress(value, easing);
  }
  const points = Array.isArray(easing) ? easing : XY_EASINGS[easing] || XY_EASINGS["ease-out"];
  return xyCubicBezierProgress(value, points);
}

Object.assign(ChartView.prototype, {
  _resolvedAnimation(trace) {
    return {
      ...(this.spec.animation || {}),
      ...((trace && trace.animation) || {}),
      _present: !!this.spec.animation || !!(trace && trace.animation),
    };
  },

  _animationEnabled(config) {
    if (!config._present) return false;
    if (config.enabled === false) return false;
    if (config.enabled === true) return true; // explicit opt-in overrides reduced motion
    return !this._prefersReducedMotion();
  },

  _defaultEntrance(kind) {
    if (kind === "line" || kind === "area" || kind === "error_band") return "reveal";
    if (kind === "bar" || kind === "column" || kind === "funnel") return "grow";
    if (kind === "scatter" || kind === "errorbar") return "scale";
    return "none";
  },

  _setTransitionVisual(g, phase, progress, config) {
    const p = Math.max(0, Math.min(1, progress));
    g._transitionOpacity = 1;
    g._transitionScale = 1;
    g._transitionReveal = 1;
    g._transitionGrow = 1;
    if (phase === "exit") {
      // Removed items drop immediately rather than fading the retained old
      // trace; XY never cross-fades during data animation.
      g._transitionOpacity = 0;
      return;
    }
    if (phase === "update") {
      // The old trace is suppressed for every update. Supported direct
      // layouts interpolate geometry; unsupported layouts snap without an
      // opacity blend (no cross-fade).
      g._transitionPositionProgress = p;
      return;
    }
    let enter = config.enter || "auto";
    if (enter === "auto") enter = this._defaultEntrance(g.trace.kind);
    if (enter === "none") return;
    if (enter === "scale") {
      if (g.trace.kind === "scatter") g._transitionScale = p;
      else if (g.trace.kind === "errorbar") g._transitionScale = p;
      else if (g.trace.kind === "bar" || g.trace.kind === "column" ||
               g.trace.kind === "funnel") g._transitionGrow = p;
      else if (g.trace.kind === "line" || g.trace.kind === "area" ||
               g.trace.kind === "error_band") g._transitionReveal = p;
    }
    if (enter === "reveal") g._transitionReveal = p;
    if (enter === "grow") g._transitionGrow = p;
  },

  _clearTransitionVisual(g) {
    delete g._transitionOpacity;
    delete g._transitionScale;
    delete g._transitionReveal;
    delete g._transitionGrow;
    delete g._transitionPositionProgress;
    delete g._transitionPhase;
    delete g._transitionPrevXValues;
    delete g._transitionPrevYValues;
    delete g._transitionPrevPosValues;
    delete g._transitionPrevValue1Values;
    delete g._transitionPrevValue0Values;
    delete g._transitionPrevWidth;
    if (g._transitionPrevFunnelValues) {
      delete g._transitionPrevFunnelValues;
      // The live buffers hold the last mixed frame; the next _drawFunnels
      // re-uploads the settled geometry once.
      g._funnelGeomMixed = true;
    }
    delete g._transitionPositionInterpolated;
    this._deleteBuffers(g, [
      "_transitionPrevXBuf", "_transitionPrevYBuf",
      "_transitionPrevPosBuf", "_transitionPrevValue1Buf", "_transitionPrevValue0Buf",
    ]);
  },

  _emitAnimationLifecycle(stage, phase, extra = {}) {
    const detail = { stage, phase, ...extra, view: this._eventView(`animation_${stage}`) };
    this._dispatchChartEvent(`animation_${stage}`, detail);
    this.comm?.send?.({ type: `animation_${stage}`, phase, ...extra });
  },

  _runDataAnimation(phase, current, exiting = []) {
    if (this._dataAnimRaf) cancelAnimationFrame(this._dataAnimRaf);
    const epoch = (this._dataAnimEpoch || 0) + 1;
    this._dataAnimEpoch = epoch;
    const records = [];
    for (const g of current) {
      const config = this._resolvedAnimation(g.trace);
      const recordPhase = g._transitionPhase || phase;
      if (!this._animationEnabled(config) ||
          (recordPhase === "enter" && config.enter === "none") ||
          (recordPhase === "update" && config.update === "none")) {
        this._clearTransitionVisual(g);
        continue;
      }
      records.push({ g, config, phase: recordPhase, delay: Number(config.delay) || 0, duration: Math.max(0, Number(config.duration) || 0) });
    }
    for (const g of exiting) {
      g._transitionOpacity = 0;
    }
    if (!records.length) {
      for (const g of current) this._clearTransitionVisual(g);
      if (this._transitionView) {
        this.view = { ...this._transitionView.to };
        this._transitionView = null;
      }
      this._destroyTransitionOldTraces();
      this.draw();
      return false;
    }
    const start = this._now();
    this._dataAnim = { epoch, phase, start };
    this._emitAnimationLifecycle("start", phase);
    const tick = () => {
      if (this._destroyed || !this._dataAnim || this._dataAnim.epoch !== epoch) return;
      const now = this._now();
      let active = false;
      let maxRaw = 0;
      for (const record of records) {
        const raw = record.duration <= 0
          ? (now >= start + record.delay ? 1 : 0)
          : Math.max(0, Math.min(1, (now - start - record.delay) / record.duration));
        if (this._transitionView) maxRaw = Math.max(maxRaw, raw);
        const eased = xyAnimationEase(raw, record.config.easing);
        this._setTransitionVisual(record.g, record.phase, eased, record.config);
        if (raw < 1) active = true;
      }
      if (this._transitionView) {
        const p = xyAnimationEase(maxRaw, (this.spec.animation || {}).easing);
        const from = this._transitionView.from, to = this._transitionView.to;
        const ranges = {};
        for (const id of this._axisIds()) {
          const start = this._axisRange(id, from);
          const end = this._axisRange(id, to);
          ranges[id] = start.map((v, i) => v + (end[i] - v) * p);
        }
        this.view = this._copyView({ ranges });
      }
      this.draw();
      if (active) {
        this._dataAnimRaf = requestAnimationFrame(tick);
      } else {
        this._dataAnimRaf = null;
        for (const record of records) this._clearTransitionVisual(record.g);
        this._finishDataAnimation(phase);
        // The label layer is throttled while `_dataAnim` is live (see the
        // cadence in `_drawChrome`), so force one settled rebuild now that it is
        // cleared. Same completion contract as the view animation in
        // 53_interaction.ts — without it a transition could leave labels from up
        // to one cadence tick earlier on screen.
        this._lastLabelDraw = null;
        this.draw();
      }
    };
    this._dataAnimRaf = requestAnimationFrame(tick);
    return true;
  },

  _finishDataAnimation(phase) {
    this._dataAnim = null;
    if (this._transitionView) {
      const moved = this._transitionView.moved;
      this.view = { ...this._transitionView.to };
      if (moved?.length) this._emitViewChange("append", { axes: moved });
      this._transitionView = null;
    }
    this._destroyTransitionOldTraces();
    this._emitAnimationLifecycle("end", phase);
  },

  _startEntranceAnimation() {
    const capture = Number(this.spec.animation_capture_progress);
    if (Number.isFinite(capture) && capture >= 0 && capture <= 1) {
      for (const g of this.gpuTraces || []) {
        const config = this._resolvedAnimation(g.trace);
        if (config._present && config.enabled !== false && config.enter !== "none") {
          this._setTransitionVisual(g, "enter", xyAnimationEase(capture, config.easing), config);
        } else {
          this._clearTransitionVisual(g);
        }
      }
      this.draw();
      return;
    }
    this._runDataAnimation("enter", this.gpuTraces || []);
  },

  _destroyTransitionOldTraces() {
    if (!this._transitionOldTraces || !this.gl) {
      this._transitionOldTraces = null;
      return;
    }
    const seen = new Set();
    for (const g of this._transitionOldTraces) this._destroyTraceResources(g, seen);
    this._transitionOldTraces = null;
  },

  _transitionMatches(previous, next, config) {
    let strategy = config.match || "index";
    const pairs = [];
    let fallback = next.trace.animation_fallback || null;
    if ((previous.n || 0) > 200000 || (next.n || 0) > 200000) {
      return {
        strategy: "snap",
        pairs,
        fallback: fallback || `snap:${strategy}-match-limit`,
      };
    }
    if (strategy === "key") {
      if (previous._transitionKeyIndex && next._transitionKeys) {
        for (let ni = 0; ni < next._transitionKeys.length; ni++) {
          const oi = previous._transitionKeyIndex.get(next._transitionKeys[ni]);
          if (oi !== undefined) pairs.push([oi, ni]);
        }
      } else {
        fallback ||= "index:missing-keys";
        strategy = "index";
      }
    }
    if (strategy === "append") {
      const oldX = previous._cpu && previous._cpu.x;
      const newX = next._cpu && next._cpu.x;
      if (oldX && newX && oldX.length <= 200000 && newX.length <= 200000) {
        const index = new Map();
        for (let i = 0; i < oldX.length; i++) {
          const value = this._decodeValue(oldX, previous.xMeta, i);
          if (Number.isFinite(value)) index.set(value.toPrecision(12), i);
        }
        for (let i = 0; i < newX.length; i++) {
          const value = this._decodeValue(newX, next.xMeta, i);
          const oi = Number.isFinite(value) ? index.get(value.toPrecision(12)) : undefined;
          if (oi !== undefined) pairs.push([oi, i]);
        }
      } else {
        fallback ||= "index:append-limit";
        strategy = "index";
      }
    }
    if (strategy === "index") {
      const count = Math.min(previous.n || 0, next.n || 0);
      for (let i = 0; i < count; i++) pairs.push([i, i]);
    }
    return {
      strategy,
      pairs,
      fallback,
    };
  },

  _recordAnimationFallback(trace, fallback) {
    if (!trace || !fallback) return;
    trace.animation_fallback = fallback;
    if (this.root && this.root.dataset) {
      this.root.dataset.xyAnimationFallback = fallback;
    }
  },

  _preparePositionInterpolation(previous, next, config) {
    const match = next._transitionMatch;
    const policies = config.interpolate || [];
    if (config.update !== "interpolate" || !policies.includes("position") || !match) return false;
    if (["bar", "column"].includes(next.trace.kind)) {
      return this._prepareBarPositionInterpolation(previous, next, match);
    }
    if (next.trace.kind === "funnel") {
      return this._prepareFunnelPositionInterpolation(previous, next, match);
    }
    if (!["scatter", "line"].includes(next.trace.kind)) return false;
    if (!previous._cpu || !next._cpu || next.n !== next._cpu.x.length ||
        previous.n !== previous._cpu.x.length) {
      match.fallback ||= "snap:layout-mismatch";
      return false;
    }
    const startX = new Float32Array(next._cpu.x);
    const startY = new Float32Array(next._cpu.y);
    const encode = (value, meta) => (value - (Number(meta.offset) || 0)) * (Number(meta.scale) || 1);
    const displayedValue = (axis, index) => {
      const cpu = previous._cpu[axis];
      const starts = previous[axis === "x" ? "_transitionPrevXValues" : "_transitionPrevYValues"];
      const progress = previous._transitionPositionProgress;
      if (!starts || !Number.isFinite(progress)) {
        return this._decodeValue(cpu, previous[`${axis}Meta`], index);
      }
      const encoded = starts[index] + (cpu[index] - starts[index]) * progress;
      const meta = previous[`${axis}Meta`];
      return encoded / (meta.scale || 1) + meta.offset;
    };
    for (const [oldIndex, newIndex] of match.pairs) {
      const x = displayedValue("x", oldIndex);
      const y = displayedValue("y", oldIndex);
      if (Number.isFinite(x) && Number.isFinite(y)) {
        startX[newIndex] = encode(x, next.xMeta);
        startY[newIndex] = encode(y, next.yMeta);
      }
    }
    next._transitionPrevXBuf = this._upload(startX);
    next._transitionPrevYBuf = this._upload(startY);
    next._transitionPrevXValues = startX;
    next._transitionPrevYValues = startY;
    next._transitionPositionProgress = 0;
    next._transitionPositionInterpolated = true;
    previous._transitionSkipExit = true;
    return true;
  },

  _prepareBarPositionInterpolation(previous, next, match) {
    // BAR_VS mixes the transition into p/v0/v1 in CLIP space, but its polar
    // branch needs data space and re-derives theta and both radii from the raw
    // attributes — so only the scalar half-width survives the mix. The result
    // was not a snap but a hybrid matching neither old nor new data: the wedge
    // jumped to its destination angle on frame 0 while its angular width
    // animated. polar-axes.md defers polar animation; make that deferral
    // guarded like its siblings so the wedge snaps cleanly and says why.
    // (Polar scatter and line interpolate correctly — they mix before
    // projecting — and entrance `grow` still honours u_animationProgress.)
    if (this.spec?.coords === "polar") {
      match.fallback ||= "snap:polar-unsupported";
      return false;
    }
    const oldBar = previous._cpuBar;
    const newBar = next._cpuBar;
    if (!oldBar || !newBar || previous.orientation !== next.orientation ||
        next.n !== newBar.pos.length || previous.n !== oldBar.pos.length) {
      match.fallback ||= "snap:layout-mismatch";
      return false;
    }
    const startPos = new Float32Array(newBar.pos);
    const startValue1 = new Float32Array(newBar.value1);
    const startValue0 = new Float32Array(next.n);
    const encode = (value, meta) => (value - (Number(meta.offset) || 0)) * (Number(meta.scale) || 1);
    const decode = (value, meta) => value / (Number(meta.scale) || 1) + (Number(meta.offset) || 0);
    const value0At = (bar, index) => bar.value0
      ? decode(bar.value0[index], bar.value0Meta)
      : Number(bar.value0Const) || 0;
    const displayed = (values, current, meta, index) => {
      const progress = previous._transitionPositionProgress;
      if (!values || !Number.isFinite(progress)) return decode(current[index], meta);
      return decode(values[index] + (current[index] - values[index]) * progress, meta);
    };
    const displayedValue0 = (index) => {
      const starts = previous._transitionPrevValue0Values;
      const progress = previous._transitionPositionProgress;
      const current = value0At(oldBar, index);
      if (!starts || !Number.isFinite(progress)) return current;
      const start = decode(starts[index], oldBar.value1Meta);
      return start + (current - start) * progress;
    };
    for (let i = 0; i < next.n; i++) {
      startValue0[i] = encode(value0At(newBar, i), newBar.value1Meta);
    }
    for (const [oldIndex, newIndex] of match.pairs) {
      const pos = displayed(
        previous._transitionPrevPosValues,
        oldBar.pos,
        oldBar.posMeta,
        oldIndex
      );
      const value1 = displayed(
        previous._transitionPrevValue1Values,
        oldBar.value1,
        oldBar.value1Meta,
        oldIndex
      );
      const value0 = displayedValue0(oldIndex);
      if (Number.isFinite(pos) && Number.isFinite(value0) && Number.isFinite(value1)) {
        startPos[newIndex] = encode(pos, newBar.posMeta);
        startValue1[newIndex] = encode(value1, newBar.value1Meta);
        startValue0[newIndex] = encode(value0, newBar.value1Meta);
      }
    }
    const progress = previous._transitionPositionProgress;
    const previousWidth = Number.isFinite(previous._transitionPrevWidth) && Number.isFinite(progress)
      ? previous._transitionPrevWidth + (oldBar.width - previous._transitionPrevWidth) * progress
      : oldBar.width;
    next._transitionPrevPosBuf = this._upload(startPos);
    next._transitionPrevValue1Buf = this._upload(startValue1);
    next._transitionPrevValue0Buf = this._upload(startValue0);
    next._transitionPrevPosValues = startPos;
    next._transitionPrevValue1Values = startValue1;
    next._transitionPrevValue0Values = startValue0;
    next._transitionPrevWidth = previousWidth;
    next._transitionPositionProgress = 0;
    next._transitionPositionInterpolated = true;
    previous._transitionSkipExit = true;
    return true;
  },

  // Funnel update interpolation runs on the CPU: one quad per stage, so
  // mixing six little arrays and re-uploading them per frame costs less than
  // a second attribute set would, and the shader stays untouched. Start
  // values are the OLD trace's currently DISPLAYED geometry (mid-flight
  // retargets included), re-encoded into the new columns' metas; unmatched
  // stages start at their destination.
  _prepareFunnelPositionInterpolation(previous, next, match) {
    const oldF = previous._cpuFunnel;
    const newF = next._cpuFunnel;
    // Over the match limit the strategy is already "snap": preparing anyway
    // would mix six full-size arrays per frame for identical values.
    if (match.strategy === "snap" || !oldF || !newF ||
        previous.orientation !== next.orientation) {
      match.fallback ||= "snap:layout-mismatch";
      return false;
    }
    if (match.strategy === "append") {
      // Append matching pairs rows by their decoded x value, and a vertical
      // funnel's x centers are all ~0 (the cross midline), so every new stage
      // paired with the LAST old stage. Stages are an ordered process, not a
      // stream: match them by position instead, and say so.
      match.fallback ||= "index:append-unsupported";
      match.pairs.length = 0;
      const count = Math.min(oldF.n, newF.n);
      for (let i = 0; i < count; i++) match.pairs.push([i, i]);
    }
    const names = Object.keys(FUNNEL_SLOTS);
    const encode = (value, meta) => (value - meta.offset) * (meta.scale || 1);
    const starts = {};
    for (const name of names) starts[name] = new Float32Array(newF[name].subarray(0, newF.n));
    const prevStarts = previous._transitionPrevFunnelValues;
    const prevProgress = previous._transitionPositionProgress;
    for (const [oldIndex, newIndex] of match.pairs) {
      if (oldIndex >= oldF.n || newIndex >= newF.n) continue;
      for (const name of names) {
        const meta = oldF.metas[name];
        let displayed = this._decodeValue(oldF[name], meta, oldIndex);
        if (prevStarts && Number.isFinite(prevProgress)) {
          const from = this._decodeValue(prevStarts[name], meta, oldIndex);
          displayed = from + (displayed - from) * prevProgress;
        }
        if (Number.isFinite(displayed)) {
          starts[name][newIndex] = encode(displayed, newF.metas[name]);
        }
      }
    }
    next._transitionPrevFunnelValues = starts;
    next._transitionPositionProgress = 0;
    next._transitionPositionInterpolated = true;
    previous._transitionSkipExit = true;
    return true;
  },

  updatePayload(spec, buffer, append = null) {
    if (this._destroyed || !spec || spec.protocol !== PROTOCOL) return false;
    // Invalidate old frame callbacks, worker results and pending kernel
    // refinements before replacing their traces, even under context loss.
    this._cancelViewAnimation();
    this._retireHover();
    if (this._viewEventRaf && !append) {
      cancelAnimationFrame(this._viewEventRaf);
      this._viewEventRaf = null;
      this._pendingViewEvent = null;
    }
    this.seq++;
    clearTimeout(this._viewTimer);
    clearTimeout(this._rebinTimer);
    this._rebinInit?.clear();
    if (this._dataAnimRaf) cancelAnimationFrame(this._dataAnimRaf);
    this._dataAnimRaf = null;
    if (this._dataAnim) {
      this._emitAnimationLifecycle("end", this._dataAnim.phase, { cancelled: true });
    }
    this._dataAnim = null;
    // Latest wins: drop the older retained endpoint before retaining the
    // currently displayed scene, so at most previous+next GPU state exists.
    this._destroyTransitionOldTraces();
    const previous = this.gpuTraces || [];
    const fromView = { ...this.view };
    this.spec = spec;
    this.interaction = spec.interaction || {};
    this.markStyle = spec.mark_style || {};
    this.axes = this._normalizeAxes(spec);
    this._payload = buffer;
    // The wrapper intentionally leaves automatic legend chrome mounted when
    // only Python's data-dependent concrete fallback changed. A live renderer
    // keeps its last settled winner through the animation; a lost/detached or
    // non-preserved fallback canvas cannot score and adopts the new concrete
    // location immediately instead.
    this._adoptBestLegendFallbacks?.(spec);
    // A full payload re-homes the view to its own axis ranges (reflex-integration
    // §4 "state-driven rebuild"): unlike streaming append, it carries no
    // follow-policy, so it behaves like a fresh mount of the new data. Clear the
    // prior home before clamping so `_clampView` derives extents from the
    // incoming spec instead of capping the window to the previous home span —
    // otherwise a recomputed figure whose data range *grew* (e.g. the §4 detail
    // histogram gaining points, and thus a taller count axis, as its linked
    // overview zooms out) would be pinned to the old, smaller magnification and
    // paint as a solid clipped block. Mirrors the constructor's home setup.
    this.view0 = undefined;
    this.view0 = this._clampView({
      ranges: Object.fromEntries(
        Object.entries(this.axes).map(([id, axis]: any) => [id, [...axis.range]]),
      ),
    });
    const target = this._copyView(append?.nextView || this.view0);
    if (this._glLost || !this.gl) {
      this.view = { ...target };
      this._markBestLegendsDirty?.();
      return true;
    }
    this.gpuTraces = spec.traces.map((trace) => this._buildTrace(buffer, trace));
    this._reapplyLegendVisibility();
    this._restoreSelectionLocalMask(this._stateSelection, { localMask: true });
    // The legend DOM is unchanged on updatePayload, but every rendered mark
    // underneath it was replaced. Keep this pending through `_dataAnim`; the
    // completion draw is the single settled raster score.
    this._markBestLegendsDirty?.();
    for (const next of this.gpuTraces) {
      const old = previous.find((candidate) => candidate.trace.id === next.trace.id && candidate.trace.kind === next.trace.kind);
      if (old) {
        const config = this._resolvedAnimation(next.trace);
        old._transitionExitTrace = next.trace;
        if (this._animationEnabled(config) && config.update !== "none") {
          next._transitionMatch = this._transitionMatches(old, next, config);
          this._preparePositionInterpolation(old, next, config);
          old._transitionSkipExit = true;
          this._recordAnimationFallback(next.trace, next._transitionMatch.fallback);
        }
      } else {
        next._transitionPhase = "enter";
      }
    }
    this._transitionOldTraces = previous;
    const animateDomain = this.gpuTraces.some((g) => {
      const config = this._resolvedAnimation(g.trace);
      return this._animationEnabled(config) && config.update === "interpolate" &&
        (config.interpolate || []).includes("domain");
    });
    this._transitionView = animateDomain ? { from: fromView, to: target, moved: append?.moved } : null;
    if (!animateDomain) this.view = { ...target };
    this._updatePickable();
    if (!this._runDataAnimation("update", this.gpuTraces, previous)) {
      this.view = { ...target };
      this._transitionView = null;
    }
    if (!this._transitionView && append?.moved.length) {
      this._emitViewChange("append", { axes: append.moved });
    }
    return true;
  },
});
