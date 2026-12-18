// Drive the same browser interactions in regression tests and visual comparisons.
async function run(group, d) {
  const decode = raw => Uint8Array.from(atob(raw), c => c.charCodeAt(0));
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const results = {};
  const host = title => {
    const card = document.createElement("section");
    card.appendChild(document.createElement("b")).textContent = title;
    const el = card.appendChild(document.createElement("div"));
    el.className = "host";
    document.querySelector("main").appendChild(card);
    return el;
  };
  const mount = (title, item = d.initial) =>
    xy.renderStandalone(host(title), item.spec, decode(item.data));
  const set = (v, ranges, animate = false) => v.root.xy.applyState({ranges}, {animate});
  const replace = (v, item = d.initial) => v.updatePayload(item.spec, decode(item.data));
  const settle = async v => {
    while (v._viewAnim || v._dataAnim || v._raf || v._viewEventRaf) await frame();
  };
  const brush = {selection: {range: {x0: 0, x1: 1.5, y0: 0, y1: 1.5}}};
  const hover = v => {
    const rect = v.canvas.getBoundingClientRect();
    v._hover({clientX: rect.left + v.plot.w / 2, clientY: rect.top + v.plot.h / 2});
  };
  if (group === "append" || group === "navigation") {
    // Replay real hold_sync trait state via the notebook entry, with a
    // local model standing in for Jupyter's JS transport.
    const notebook = (title, frames = d.batch) => {
      let view, state;
      const events = {}, sent = [];
      const load = f => { state = {spec: f.spec, buffers: f.buffers.map(decode)}; };
      load(frames[0]);
      const init = xy.ChartView.prototype._initViewState;
      xy.ChartView.prototype._initViewState = function() { view = this; init.call(this); };
      try {
        xy.render({el: host(title), model: {
          get: key => state[key], send: msg => sent.push(msg), on: (key, cb) => events[key] = cb,
        }});
      } finally {
        xy.ChartView.prototype._initViewState = init;
      }
      return {view, sent, push: (index = 1) => {
        load(frames[index]);
        events["change:spec"]();
        events["change:buffers"]();
      }};
    };
    if (group === "navigation") {
      for (const [kind, frames] of Object.entries(d)) {
        const source = notebook("Zoom with " + kind + " append", frames);
        const peer = notebook("Linked chart", frames);
        const settlePair = async () => {
          await settle(source.view);
          // A trailing message on the same channel lets us check for an
          // absent broadcast without waiting on an arbitrary timeout.
          await new Promise(resolve => {
            const ready = ({data}) => {
              if (!data.done) return;
              peer.view._linkChannel.removeEventListener("message", ready);
              resolve();
            };
            peer.view._linkChannel.addEventListener("message", ready);
            source.view._linkChannel.postMessage({done: true});
          });
          await settle(peer.view);
        };
        await settlePair();
        if (kind === "direct") {
          source.view.setView({x: [1, 4]}, {animate: true, broadcast: false});
          source.push();
          await settlePair();
          results.local = source.sent.some(m => m.type === "view_change"
            && m.source === "programmatic" && m.ranges.x.join() === "1,4")
            && peer.view.root.xy.state().ranges.x.join() === "0,5";
          source.sent.length = 0;
        }
        set(source.view, {x: [0.5, 2.5]}, true);
        if (kind === "animated") source.push();
        source.push(2);
        await settlePair();
        const sent = source.sent.filter(m => m.type === "view_change");
        results[kind] = sent.length === 1 && sent[0].source === "api" && sent[0].phase === "end"
          && sent[0].axes.join() === "x" && sent[0].ranges.x.join() === "0.5,2.5"
          && peer.view.root.xy.state().ranges.x.join() === "0.5,2.5";
      }
      return results;
    }
    const a = notebook("Two traces after batched append");
    a.push();
    results.batch = a.view.gpuTraces.every(g => g.n === 3);
    const b = notebook("Right axis set to 12–16");
    set(b.view, {y2: [12, 16]});
    b.push();
    results.y2 = b.view.root.xy.state().ranges.y2.join() === "12,16";
    const c = notebook("Animated window at live edge", d.animated);
    await settle(c.view);
    const end = c.view.view0.x1;
    set(c.view, {x: [end - 0.5, end]});
    c.push();
    await settle(c.view);
    const [lo, hi] = c.view.root.xy.state().ranges.x;
    results.follow = hi === c.view.view0.x1 && hi - lo === 0.5;
    const e = notebook("X brush over the refreshed data");
    e.view.root.addEventListener("xy:view_change", event => { event.detail.ranges.x[0] = 0; });
    set(e.view, {x: [1.2, 1.7]});
    await settle(e.view);
    results.listener = e.sent.find(m => m.type === "view_change").ranges.x[0] === 1.2;
    set(e.view, {x: [e.view.view0.x0, e.view.view0.x1]});
    await settle(e.view);
    e.sent.length = 0;
    e.push();
    await settle(e.view);
    results.home = e.sent.some(m => m.type === "view_change" && m.ranges.x[1] === e.view.view0.x1);
    e.view.root.xy.applyState({selection: {range: {...brush.selection.range, mode: "x"}}});
    results.mode = e.sent.some(m => m.type === "select" && m.mode === "x");
  }
  if (group === "selection") {
    const a = mount("A hidden after data replacement", d.cats);
    a.root.querySelector('[data-xy-slot="legend_item"]').dispatchEvent(new MouseEvent("click"));
    a._sendSelect([3.5, 3.5], [4.5, 4.5]);
    results.box = a._selectionCount === 1;
    a._sendSelectPolygon([[3.5, 3.5], [4.5, 3.5], [4.5, 4.5], [3.5, 4.5]]);
    results.lasso = a._selectionCount === 1;
    a._clearSelection();
    replace(a, d.cats);
    results.hidden = a.gpuTraces[0].n === 2;
    const b = mount("One selected point after refresh");
    b.root.xy.applyState(brush);
    replace(b);
    results.mask = b.gpuTraces[0].selActive === true;
    const c = mount("After clearing the brush", d.mixed);
    c.root.xy.applyState(brush);
    results.scatterOnly = c._selectionCount === 1;
    await settle(c);
    c.root.xy.applyState({selection: null});
    results.redraw = !!c._raf;
    const e = mount("Data replaced under the cursor");
    await settle(e);
    hover(e);
    const showing = e.tooltip.style.display === "block";
    replace(e, d.changed);
    await frame();
    results.hover = showing && e.tooltip.style.display === "none" && !e._hoverTarget;
  }
  if (group === "history") {
    const a = mount("Data replaced during zoom");
    set(a, {x: [1, 2]}, true);
    replace(a, d.replaced);
    const b = mount("Zoom, Back, then Forward");
    set(b, {x: [1, 2]});
    b.root.xy.back();
    b.root.xy.forward();
    const c = mount("Undo a brush during zoom");
    set(c, {x: [1, 2]}, true);
    while (c._viewAnim && c.view.x0 < 0.25) await frame();
    c.root.xy.applyState(brush);
    await settle(c);
    c.root.xy.back();
    const e = mount("Undo a restored brush");
    e.root.xy.applyState(brush);
    const events = [];
    e.root.addEventListener("xy:select", () => events.push(1));
    e.root.xy.applyState(JSON.parse(JSON.stringify(e.root.xy.state())));
    results.silent = events.length === 0;
    e.root.xy.back();
    await Promise.all([a, b, c, e].map(settle));
    results.replacement = a.view.x0 === 100;
    results.redo = b.view.x0 === 1 && b.view.x1 === 2;
    results.coalesced = c.view.x0 === 0 && c._historyPast.length === 0;
    results.replay = e.root.xy.state().selection === null && e._historyPast.length === 0;
  }
  if (group === "links") {
    const titles = ["Source, zoomed on both axes", "Share y only", "Share x only", "Independent panel"];
    const [a, b, c, e] = d.panels.map((item, i) => mount(titles[i], item));
    const received = [b, c, e].map(v => new Promise(resolve =>
      v._linkChannel.addEventListener("message", resolve, {once: true})));
    set(a, {x: [0.5, 1.5], y: [1, 2.5]});
    await Promise.all(received);
    results.sameRow = b.view.x0 === b.view0.x0 && b.view.y0 === 1;
    results.sameColumn = c.view.x0 === 0.5 && c.view.y0 === c.view0.y0;
    results.diagonal = e.view.x0 === e.view0.x0 && e.view.y0 === e.view0.y0;
  }
  if (group === "refine") {
    for (const key of ["line", "secondary"]) {
      const item = d[key];
      const v = mount(key === "line" ? "Hover on refined line" : "Line on secondary x axis", item);
      const packets = [];
      v.comm = {send: msg => packets.push(msg)};
      const axis = key === "line" ? "x" : "x2";
      set(v, {[axis]: [90000, 90010]});
      v._scheduleViewRequest(v.view, {delay: 0});
      const request = packets.find(m => m.type === "view");
      v._onKernelMsg({...item.reply, seq: request.seq}, item.buffers.map(decode));
      await settle(v);
      if (axis === "x") hover(v);
      results[key] = v.gpuTraces[0]._cpu.x.length === v.gpuTraces[0].n && v.gpuTraces[0].n >= 10
        && request.ranges?.[axis][0] === 90000
        && (axis !== "x" || v.tooltip.style.display === "block");
    }
    const dView = mount("New density sample after refresh", d.old);
    const rebin = x => new Promise(resolve => {
      const old = dView._onRebinResult;
      dView._onRebinResult = msg => {
        old.call(dView, msg);
        if (msg.seq === dView.seq) {
          dView._onRebinResult = old;
          resolve();
        }
      };
      set(dView, {x: [x - 0.5, x + 0.5], y: [x - 0.5, x + 0.5]});
    });
    await rebin(2.5);
    replace(dView, d.new);
    await rebin(7.5);
    const total = dView.gpuTraces[0].density.grid.reduce((sum, v) => sum + v, 0);
    dView.root.closest("section").querySelector("b").textContent = "Worker samples in view • " + total;
    results.worker = total > 0;
    const peer = mount("Separate x and y2 updates on a peer", d.linked);
    const origin = mount("Origin", d.linked);
    const receive = () => new Promise(resolve =>
      peer._linkChannel.addEventListener("message", resolve, {once: true}));
    const received = receive();
    set(origin, {y2: [13, 17]});
    set(origin, {x: [1.2, 2.4]});
    await received;
    results.peer = peer.view.x0 === 1.2 && peer.view.ranges.y2[0] === 13;
    // A legacy y0/y1 alias must not widen the x-only link policy.
    peer._linkAxes.push("y");
    const horizontal = receive();
    set(origin, {x: [1.3, 2.4], y: [0.1, 0.6]});
    await horizontal;
    results.horizontal = peer.view.y0 === peer.view0.y0;
    origin.destroy();
    document.querySelector("main").lastElementChild.remove();
  }
  await frame();
  await frame();
  return results;
}
