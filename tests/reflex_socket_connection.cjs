// Execute the shipped wrapper against real Socket.IO peers. Only React/DOM and
// the renderer are stubbed: this gate tests transport and render dispatch, not
// GPU pixels (covered by the browser smoke). Run via test_reflex_socket_connection.py.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { createServer } = require("node:http");
const { EventEmitter } = require("node:events");
const { resolve } = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { test } = require("node:test");
const { io } = require("socket.io-client");
const { Server } = require("socket.io");

const wrapper = readFileSync(resolve(__dirname, "../python/reflex_xy/assets/XYChart.jsx"), "utf8")
  .replace(/^import[\s\S]*?;\s*$/gm, "")
  .replace("export function XYChart", "function XYChart");

async function until(check, label) {
  const deadline = Date.now() + 3000;
  while (!check()) {
    assert.ok(Date.now() < deadline, `Timed out: ${label}`);
    await delay(10);
  }
}

function loadWrapper(endpoint, getToken = () => "session-token", reflexVersion = "test", transport = io) {
  let effects = [];
  const renders = [];
  const windows = {};
  const outer = new Map();
  class ChartView {
    constructor(el, spec, buffers, comm) {
      this.el = el;
      this.spec = spec;
      this.buffers = buffers;
      this.comm = comm;
      renders.push(this);
      if (spec.animation) {
        el.parentElement.dispatchEvent({ type: "xy:animation_start", detail: { phase: "enter" } });
      }
    }
    destroy() { this.destroyed = true; }
  }
  // Refs attached during the latest render, detached before cleanup the way
  // React commits a deletion: DOM refs are cleared (callback refs called with
  // null, object refs nulled) before passive effect cleanups run.
  let attachedRefs = [];
  function jsx(tag, props, ...children) {
    const listeners = new Map();
    const el = {
      id: props.id,
      clientWidth: 400,
      replaceChildren() {},
      addEventListener(type, callback) {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type).add(callback);
      },
      removeEventListener(type, callback) { listeners.get(type)?.delete(callback); },
      dispatchEvent(event) {
        for (const callback of [...(listeners.get(event.type) || [])]) callback(event);
      },
    };
    if (props.id) outer.set(props.id, el);
    for (const child of children) if (child) child.parentElement = el;
    if (typeof props.ref === "function") props.ref(el);
    else if (props.ref) props.ref.current = el;
    if (props.ref) attachedRefs.push(props.ref);
    return el;
  }
  // Static (`src`) mode: a fetched payload asset rendered kernel-less.
  const fetchStub = async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(0) });
  const decodeFrame = () => ({ message: { traces: [] }, buffers: [null] });
  const renderStandalone = (el, spec, blob) => new ChartView(el, spec, blob);
  const factory = new Function(
    "io", "env", "reflexEnvironment", "getBackendURL", "getToken",
    "useEffect", "useRef", "useState", "jsx", "ChartView", "window",
    "fetch", "decodeFrame", "renderStandalone",
    `${wrapper}\nreturn {XYChart, xySocket, getSocket: () => sharedSocket};`,
  );
  const loaded = factory(
    transport, { EVENT: endpoint, TRANSPORT: "websocket" }, { version: reflexVersion },
    (url) => new URL(url), getToken,
    (callback) => effects.push(callback), (current) => ({ current }),
    (value) => [value, () => {}], jsx, ChartView, windows,
    fetchStub, decodeFrame, renderStandalone,
  );
  return {
    ...loaded,
    renders,
    windows,
    outer,
    mount(id, props = { figure: { token: "figure-token" } }) {
      effects = [];
      attachedRefs = [];
      const mountProps = id === undefined ? { ...props } : { id, ...props };
      // Reflex attaches its own object ref to id-bearing components.
      const externalRef = { current: null };
      if (id !== undefined) mountProps.ref = externalRef;
      loaded.XYChart(mountProps);
      const refs = attachedRefs;
      const cleanups = effects.map((effect) => effect()).filter(Boolean);
      return () => {
        refs.forEach((ref) => {
          if (typeof ref === "function") ref(null);
          else ref.current = null;
        });
        assert.equal(externalRef.current, null, "external object ref detached");
        cleanups.reverse().forEach((cleanup) => cleanup());
      };
    },
  };
}

// The app sockets of the Reflex releases xy supports. 0.9 auto-connects and
// sends no CONNECT auth. 0.10 and 0.11 attach the boot event as CONNECT auth.
// Both read the token from the query and rewrite it on reconnect. The next
// release attaches token + boot event only after an async session handshake,
// and reads the token from that payload alone.
const REFLEX_APPS = {
  "reflex-0.9": {
    version: "0.9.8",
    options: { query: { token: "session-token" }, autoConnect: true },
    bootAuth: null,
    queryOnReconnect: true,
  },
  "reflex-0.11": {
    version: "0.11.0",
    options: { query: { token: "session-token" } },
    bootAuth: () => ({ event: "hydrate" }),
    authDelay: 0,
    queryOnReconnect: true,
  },
  "reflex-next": {
    version: "0.11.1",
    options: { withCredentials: true },
    bootAuth: (token) => ({ token, event: "hydrate" }),
    authDelay: 30,
    queryOnReconnect: false,
  },
};
const transportUrl = (token) => token === null
  ? "/_event/?EIO=4&transport=websocket"
  : `/_event/?token=${token}&EIO=4&transport=websocket`;

for (const [reflex, model] of Object.entries(REFLEX_APPS)) {
  for (const order of ["warm-manager", "open-warm-manager", "xy-first"]) {
    test(`${reflex} ${order}: subscribe, dispatch payload, share transport, resubscribe`, async () => {
      const http = createServer();
      const server = new Server(http, { path: "/_event", transports: ["websocket"] });
      let connections = 0;
      let namespaceConnections = 0;
      const transportUrls = [];
      const appConnects = [];
      server.engine.on("connection", (socket) => {
        connections++;
        transportUrls.push(socket.request.url);
      });
      server.of("/_event").use((socket, next) => {
        appConnects.push(socket.handshake.auth);
        next();
      });
      const subs = [];
      const unsubs = [];
      server.of("/_xy").on("connection", (socket) => {
        namespaceConnections++;
        socket.on("sub", (request) => {
          subs.push(request);
          socket.emit("payload", {
            ...request, version: 1, spec: { traces: [] },
            buffers: [Buffer.from(new Float32Array([1, 2]).buffer)],
          });
        });
        socket.on("unsub", (request) => unsubs.push(request));
      });
      await new Promise((resolve) => http.listen(0, "127.0.0.1", resolve));
      const origin = `http://127.0.0.1:${http.address().port}`;
      // Session-backed Reflex replaces the tab's token after the transport
      // opened (`new_token`); each namespace CONNECT must carry the current one.
      let token = "session-token";
      const connectTokens = [];
      server.of("/_xy").use((socket, next) => {
        connectTokens.push(socket.handshake.auth.token);
        next();
      });
      const loaded = loadWrapper(`${origin}/_event`, () => token, model.version);
      let app;
      const mounts = [];
      const makeApp = () => io(`${origin}/_event`, {
        path: "/_event", transports: ["websocket"], protocols: ["test"],
        autoUnref: false, autoConnect: false, reconnection: false, ...model.options,
      });
      // Reflex's connect(): attach the boot auth (after the session handshake,
      // on the next release), then connect.
      const sendsAuth = model.bootAuth !== null;
      const connectApp = async ({ reconnect = false } = {}) => {
        if (reconnect && model.queryOnReconnect) app.io.opts.query = { token };
        if (sendsAuth) {
          await delay(model.authDelay);
          app.auth = (callback) => callback(model.bootAuth(token));
        }
        app.connect();
      };
      // The manager's creator sets the first query: Reflex 0.11 and earlier,
      // or the chart, which keeps that query until xy drops it.
      const firstQuery = model.options.query || order === "xy-first" ? "session-token" : null;
      const bootAuths = (...tokens) => tokens.map((t) => (sendsAuth ? model.bootAuth(t) : {}));
      try {
        if (order !== "xy-first") {
          app = makeApp();
          if (order === "open-warm-manager") {
            if (!app.active) await connectApp();
            await until(() => app.connected, "app namespace connected first");
          }
        }
        mounts.push(loaded.mount("one"));
        const socket = loaded.getSocket();
        if (sendsAuth && order !== "open-warm-manager") {
          await delay(30);
          assert.equal(connections, 0, "the chart never opens the shared transport");
          assert.equal(socket.connected, false);
        }
        if (!app) app = makeApp();
        if (!app.active) await connectApp();
        await until(() => loaded.renders.length === 1 && app.connected, "live chart payload dispatched");
        assert.equal(socket.io, app.io, "both namespaces must use the same manager");
        assert.deepEqual(transportUrls, [transportUrl(firstQuery)]);
        assert.deepEqual(appConnects, bootAuths("session-token"),
          "Reflex connects once, with its own auth payload");
        assert.equal(namespaceConnections, 1, "one namespace CONNECT per transport");
        assert.deepEqual([...loaded.renders[0].buffers], [0, 0, 128, 63, 0, 0, 0, 64]);
        assert.equal(subs.length, 1);
        assert.deepEqual(connectTokens, ["session-token"]);
        assert.equal(socket.io.reconnection(), false, "Reflex owns reconnects");
        assert.equal(socket.io._autoConnect, !sendsAuth, "only Reflex 0.9 connects namespaces on construction");

        // A second chart uses the cached namespace without another connection.
        mounts.push(loaded.mount("two"));
        await until(() => loaded.renders.length === 2, "second mount payload");
        assert.equal(connections, 1);
        assert.equal(subs.length, 2);
        assert.notEqual(subs[0].mid, subs[1].mid);

        // Simulate the app plane closing and reopening its shared manager.
        // A chart mounting during the pause must NOT reopen it on its own.
        app.io.disconnect();
        await until(() => !socket.connected && !app.connected, "manager closed");
        mounts.push(loaded.mount("during-pause"));
        await delay(30);
        assert.equal(app.io._readyState, "closed");
        assert.equal(connections, 1);
        token = "dc29f25269fc59b70e81af069d92ad87.57089f66c95b7a0c050ea9b9b5216e7b";
        await connectApp({ reconnect: true });
        await until(() => loaded.renders.length === 5, "all mounts resubscribe after app reconnect");
        assert.deepEqual(connectTokens, ["session-token", token], "reconnect sends the current token");
        assert.deepEqual(appConnects, bootAuths("session-token", token));
        assert.deepEqual(transportUrls, [
          transportUrl(firstQuery),
          transportUrl(model.queryOnReconnect ? token : firstQuery),
        ]);
        assert.equal(connections, 2);
        assert.equal(namespaceConnections, 2);
        assert.equal(subs.length, 5);
        assert.equal(socket.io, app.io);
        assert.deepEqual([...loaded.windows.__xy_views.keys()].sort(), ["during-pause", "one", "two"]);

        mounts.pop()();
        mounts.pop()();
        await delay(30);
        assert.equal(unsubs.length, 0, "same-token mounts retain the shared room");
        assert.deepEqual([...loaded.windows.__xy_views.keys()], ["one"],
          "unmounted views leave the registry even after React cleared the DOM ref");
        mounts.pop()();
        await until(() => unsubs.length === 1, "last mount unsubscribes");
        assert.equal(loaded.windows.__xy_views.size, 0, "last unmount empties the view registry");
        assert.equal(app.connected, true, "chart cleanup leaves the app transport alive");
        assert.equal(socket.connected, true);
      } finally {
        mounts.reverse().forEach((cleanup) => cleanup());
        loaded.getSocket()?.disconnect();
        app?.disconnect();
        await new Promise((resolve) => server.close(resolve));
      }
    });
  }
}

test("anonymous mounts register and release their view by mount id", async () => {
  const http = createServer();
  const server = new Server(http, { path: "/_event", transports: ["websocket"] });
  server.of("/_event");
  server.of("/_xy").on("connection", (socket) => {
    socket.on("sub", (request) => socket.emit("payload", {
      ...request, version: 1, spec: { traces: [] },
      buffers: [Buffer.from(new Float32Array([1]).buffer)],
    }));
  });
  await new Promise((resolve) => http.listen(0, "127.0.0.1", resolve));
  const origin = `http://127.0.0.1:${http.address().port}`;
  const loaded = loadWrapper(`${origin}/_event`);
  const app = io(`${origin}/_event`, {
    path: "/_event", transports: ["websocket"], protocols: ["test"],
    query: { token: "session-token" }, reconnection: false, autoConnect: false,
  });
  const mounts = [];
  try {
    mounts.push(loaded.mount(undefined), loaded.mount("named"));
    app.connect();
    await until(() => loaded.renders.length === 2, "both mounts rendered");
    const keys = [...loaded.windows.__xy_views.keys()];
    assert.equal(keys.length, 2);
    assert.ok(keys.includes("named"));
    assert.match(keys.find((key) => key !== "named"), /^m\d+$/);
    mounts.shift()();
    assert.deepEqual([...loaded.windows.__xy_views.keys()], ["named"]);
    mounts.shift()();
    assert.equal(loaded.windows.__xy_views.size, 0);
    assert.ok(loaded.renders.every((view) => view.destroyed), "every view destroyed");
    assert.equal(app.connected, true, "chart cleanup leaves the app transport alive");
  } finally {
    mounts.forEach((cleanup) => cleanup());
    loaded.getSocket()?.disconnect();
    app.disconnect();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("a client token issued after the namespace connected rides each subscription", async () => {
  const http = createServer();
  const server = new Server(http, { path: "/_event", transports: ["websocket"] });
  server.of("/_event");
  let connections = 0;
  let namespaceConnections = 0;
  server.engine.on("connection", () => connections++);
  const subs = [];
  const errs = [];
  server.of("/_xy").on("connection", (socket) => {
    namespaceConnections++;
    // Like namespace.py: a subscription's token replaces the connection's.
    let clientToken = socket.handshake.auth.token;
    socket.on("sub", (request) => {
      if (typeof request.token === "string") clientToken = request.token;
      subs.push({ fig: request.fig, token: clientToken });
      if (request.fig === "state-figure" && clientToken !== "issued-token") {
        errs.push(request.fig);
        socket.emit("err", { fig: request.fig, error: "figure belongs to another session" });
        return;
      }
      socket.emit("payload", {
        ...request, version: 1, spec: { traces: [] },
        buffers: [Buffer.from(new Float32Array([1]).buffer)],
      });
    });
  });
  await new Promise((resolve) => http.listen(0, "127.0.0.1", resolve));
  const origin = `http://127.0.0.1:${http.address().port}`;
  // A fresh tab has no token until session-backed Reflex issues one.
  let token = "";
  const loaded = loadWrapper(`${origin}/_event`, () => token, "0.11.1");
  const app = io(`${origin}/_event`, {
    path: "/_event", transports: ["websocket"], protocols: ["test"],
    autoUnref: false, autoConnect: false, withCredentials: true, reconnection: false,
  });
  const mounts = [];
  try {
    // The inline chart mounts before Reflex connects.
    mounts.push(loaded.mount("inline", { figure: { token: "inline-figure" } }));
    app.auth = (callback) => callback({ token, event: "hydrate" });
    app.connect();
    await until(() => loaded.renders.length === 1, "inline chart payload");
    // Reflex sends `new_token`; hydration then mounts the state chart.
    token = "issued-token";
    mounts.push(loaded.mount("state", { figure: { token: "state-figure" } }));
    await until(() => loaded.renders.length === 2, "both charts rendered");
    assert.deepEqual(subs, [
      { fig: "inline-figure", token: "" },
      { fig: "state-figure", token: "issued-token" },
    ]);
    assert.deepEqual(errs, [], "no figure is refused as another session's");
    assert.equal(namespaceConnections, 1, "the namespace never reconnects");
    assert.equal(connections, 1, "the shared transport stayed open");
    assert.equal(app.connected, true, "the app namespace is unaffected");
    assert.deepEqual([...loaded.windows.__xy_views.keys()].sort(), ["inline", "state"]);
  } finally {
    mounts.forEach((cleanup) => cleanup());
    loaded.getSocket()?.disconnect();
    app.disconnect();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("a chart never reopens a transport the app closed while it opened", async () => {
  const http = createServer();
  const server = new Server(http, { path: "/_event", transports: ["websocket"] });
  server.of("/_event");
  server.of("/_xy");
  let connections = 0;
  server.engine.on("connection", () => connections++);
  await new Promise((resolve) => http.listen(0, "127.0.0.1", resolve));
  const origin = `http://127.0.0.1:${http.address().port}`;
  const loaded = loadWrapper(`${origin}/_event`, () => "session-token", "0.11.1");
  const app = io(`${origin}/_event`, {
    path: "/_event", transports: ["websocket"], protocols: ["test"],
    autoUnref: false, autoConnect: false, withCredentials: true, reconnection: false,
  });
  const mounts = [];
  try {
    // Reflex refuses an oversized hydrate while it encodes its CONNECT, inside
    // the manager's `open` dispatch, by disconnecting its socket. With no other
    // namespace active, socket.io closes the manager.
    app.auth = () => app.disconnect();
    app.connect();
    mounts.push(loaded.mount("inline", { figure: { token: "inline-figure" } }));
    await until(() => connections >= 1, "the app opened the transport");
    await delay(100);
    assert.equal(app.io._readyState, "closed", "the app closed the manager");
    assert.equal(loaded.getSocket().connected, false);
    assert.equal(connections, 1, "the chart did not reopen the transport");
  } finally {
    mounts.forEach((cleanup) => cleanup());
    loaded.getSocket()?.disconnect();
    app.disconnect();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("on_point_hover is the view's exact hover, not a pick reply", async () => {
  // A shared-axis band picks every series it lists and the namespace answers
  // each one, as the view needs every exact row. The view then re-dispatches
  // `xy:hover` once, `exact`, with the band's primary row (interaction spec
  // 7.3); that event is the hover, and the three replies are not.
  const http = createServer();
  const server = new Server(http, { path: "/_event", transports: ["websocket"] });
  server.of("/_event");
  const rows = [
    { trace: 0, index: 1, x: 1, y: 5, series: "Booked" },
    { trace: 1, index: 1, x: 1, y: 2, series: "Held" },
    { trace: 2, index: 1, x: 1, y: 1, series: "Qualified held" },
  ];
  server.of("/_xy").on("connection", (socket) => {
    socket.on("sub", (request) => socket.emit("payload", {
      ...request, version: 1, spec: { traces: [], interaction: { click: true } },
      buffers: [Buffer.from(new Float32Array([1]).buffer)],
    }));
    socket.on("msg", ({ fig, mid, v, m }) => {
      if (m.type !== "pick") return;
      socket.emit("msg", {
        fig, mid, version: v,
        message: { type: "pick_result", seq: m.seq, row: rows[m.trace] },
      });
    });
  });
  await new Promise((resolve) => http.listen(0, "127.0.0.1", resolve));
  const origin = `http://127.0.0.1:${http.address().port}`;
  const loaded = loadWrapper(`${origin}/_event`);
  const app = io(`${origin}/_event`, {
    path: "/_event", transports: ["websocket"], protocols: ["test"],
    query: { token: "session-token" }, reconnection: false, autoConnect: false,
  });
  const hovered = [];
  const replies = [];
  let cleanup;
  try {
    cleanup = loaded.mount("band", {
      figure: { token: "figure-token" },
      onPointHover: (event) => hovered.push(event),
    });
    app.connect();
    await until(() => loaded.renders.length === 1, "chart rendered");
    const view = loaded.renders[0];
    // The view only dispatches `xy:hover` when the spec asks for it.
    assert.deepEqual(view.spec.interaction, { click: true, hover: true });
    view.comm.onMessage((message) => replies.push(message));
    const hover = (detail) => view.el.dispatchEvent({ type: "xy:hover", detail });
    // What the view does for one band: the instant local readout, one pick
    // per series, then the exact re-dispatch once every reply has landed.
    hover({ row: { ...rows[0], y: 4.999 }, trace: 0, index: 1 });
    rows.forEach((row, i) => view.comm.send({
      type: "pick", seq: i + 1, trace: row.trace, index: row.index,
      ...(i > 0 ? { silent: true } : {}),
    }));
    await until(() => replies.length === 3, "every pick answered");
    // Past the hover throttle: a reply taken for a hover would have landed.
    await delay(300);
    assert.deepEqual(replies.map((m) => m.row.series), ["Booked", "Held", "Qualified held"]);
    assert.deepEqual(hovered, []);
    hover({ row: rows[0], trace: 0, index: 1, exact: true });
    await until(() => hovered.length === 1, "exact hover dispatched");
    await delay(300);
    assert.deepEqual(hovered, [{
      version: 1, type: "point_hover", token: "figure-token",
      trace: 0, canonical_row_id: 1, data: { x: 1, y: 5 },
      // The mark identity is lifted out of `datum` (interaction spec §11).
      key: null, series: "Booked", fields: {}, datum: {},
    }]);
    // Unmounting stops listening.
    cleanup();
    cleanup = null;
    hover({ row: rows[1], trace: 1, index: 1, exact: true });
    await delay(300);
    assert.equal(hovered.length, 1);
  } finally {
    cleanup?.();
    loaded.getSocket()?.disconnect();
    app.disconnect();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("static src mounts release their view after React clears the DOM ref", async () => {
  const loaded = loadWrapper("http://127.0.0.1:1/_event");
  const named = loaded.mount("static-named", { src: "/payload.xybf" });
  const anonymous = loaded.mount(undefined, { src: "/other.xybf" });
  await until(() => loaded.renders.length === 2, "static payloads rendered");
  assert.deepEqual([...loaded.windows.__xy_views.keys()].sort(),
    ["src:/other.xybf", "static-named"]);
  named();
  assert.deepEqual([...loaded.windows.__xy_views.keys()], ["src:/other.xybf"]);
  anonymous();
  assert.equal(loaded.windows.__xy_views.size, 0);
  assert.ok(loaded.renders.every((view) => view.destroyed), "every view destroyed");
  assert.equal(loaded.getSocket(), null, "static mounts never open the data plane");
});

test("an older mount's cleanup never evicts a newer view under the same key", async () => {
  const loaded = loadWrapper("http://127.0.0.1:1/_event");
  const older = loaded.mount("shared", { src: "/old.xybf" });
  await until(() => loaded.renders.length === 1, "older view rendered");
  const newer = loaded.mount("shared", { src: "/new.xybf" });
  await until(() => loaded.renders.length === 2, "newer view rendered");
  assert.equal(loaded.windows.__xy_views.get("shared"), loaded.renders[1]);
  older();
  assert.equal(loaded.windows.__xy_views.get("shared"), loaded.renders[1],
    "the newer view stays registered after the older mount unmounts");
  newer();
  assert.equal(loaded.windows.__xy_views.size, 0);
});

test("an unhydrated figure never creates a socket", () => {
  const loaded = loadWrapper("http://127.0.0.1:1/_event");
  const unmount = loaded.mount("empty", { figure: { token: "" } });
  assert.equal(loaded.getSocket(), null);
  unmount();
});

test("on_point_click carries the clicked mark's key, series and event fields", async () => {
  // A stacked bar segment click: the view sends `click`, the wrapper asks the
  // kernel for the exact row with a tagged pick, and the reply becomes the
  // envelope (python/reflex_xy/events.py PointClickEvent).
  const http = createServer();
  const server = new Server(http, { path: "/_event", transports: ["websocket"] });
  server.of("/_event");
  const messages = [];
  server.of("/_xy").on("connection", (socket) => {
    socket.on("sub", (request) => {
      socket.emit("payload", {
        ...request, version: 1, spec: { traces: [] },
        buffers: [Buffer.from(new Float32Array([1]).buffer)],
      });
    });
    socket.on("msg", (envelope) => {
      messages.push(envelope.m);
      if (envelope.m.type === "pick") {
        socket.emit("msg", {
          fig: envelope.fig,
          mid: envelope.mid,
          message: {
            type: "pick_result",
            seq: envelope.m.seq,
            row: {
              trace: envelope.m.trace, index: envelope.m.index, x: 0.4, y: 1,
              x_kind: "float", y_kind: "float",
              series: "Won", key: "team-b", fields: { owner: "Bo", deal_id: 7 },
            },
          },
        });
      }
    });
  });
  await new Promise((resolve) => http.listen(0, "127.0.0.1", resolve));
  const origin = `http://127.0.0.1:${http.address().port}`;
  const loaded = loadWrapper(`${origin}/_event`, () => "session-token", "0.11.1");
  const app = io(`${origin}/_event`, {
    path: "/_event", transports: ["websocket"], protocols: ["test"],
    autoUnref: false, autoConnect: false, query: { token: "session-token" }, reconnection: false,
  });
  const clicks = [];
  const mounts = [];
  try {
    mounts.push(loaded.mount("bars", {
      figure: { token: "bar-figure" },
      onPointClick: (event) => clicks.push(event),
    }));
    app.connect();
    await until(() => loaded.renders.length === 1 && app.connected, "chart payload");
    const view = loaded.renders[0];
    assert.equal(view.spec.interaction.click, true, "on_point_click turns the click switch on");
    view.comm.send({
      type: "click", trace: 2, index: 1,
      screen: { x: 120, y: 48 },
      modifiers: { shift: false, alt: false, ctrl: false, meta: true },
    });
    await until(() => clicks.length === 1, "point click dispatched");
    assert.deepEqual(messages.map((m) => m.type), ["click", "pick"]);
    const [event] = clicks;
    assert.equal(event.type, "point_click");
    assert.equal(event.trace, 2);
    assert.equal(event.canonical_row_id, 1);
    assert.equal(event.key, "team-b");
    assert.equal(event.series, "Won");
    assert.deepEqual(event.fields, { owner: "Bo", deal_id: 7 });
    assert.deepEqual(event.data, { x: 0.4, y: 1 });
    assert.deepEqual(event.datum, { x_kind: "float", y_kind: "float" },
      "identity fields are lifted out of the channel datum");
    assert.deepEqual(event.screen, { x: 120, y: 48 });
    assert.equal(event.modifiers.meta, true);
  } finally {
    mounts.forEach((cleanup) => cleanup());
    loaded.getSocket()?.disconnect();
    app.disconnect();
    await new Promise((resolve) => server.close(resolve));
  }
});


test("a live mount and updates forward synchronous animation events only after accepting a payload", () => {
  const socket = Object.assign(new EventEmitter(), {
    connected: true, active: true, io: { _readyState: "open" },
  });
  const loaded = loadWrapper("http://xy.test/_event", () => "tab", "test", () => socket);
  const events = [];
  const cleanup = loaded.mount("chart", {
    figure: { token: "orders" },
    onAnimationStart: event => events.push(["start", event.phase]),
    onAnimationEnd: event => events.push(["end", event.phase, !!event.cancelled]),
  });
  const publish = version => socket.emit("payload", {
    fig: "orders", version, spec: { traces: [], animation: { enabled: true } }, buffers: [],
  });
  const emit = (stage, phase, cancelled = false) => loaded.outer.get("chart").dispatchEvent({
    type: `xy:animation_${stage}`, detail: { phase, cancelled },
  });
  try {
    publish(1);
    loaded.renders[0].updatePayload = () => {
      emit("end", "enter", true);
      emit("start", "update");
      return true;
    };
    publish(2);
    emit("end", "update");
    socket.connected = false;
    socket.emit("disconnect");
    emit("start", "update");
    socket.connected = true;
    socket.emit("connect");
    emit("end", "update");
    assert.deepEqual(events, [
      ["start", "enter"], ["end", "enter", true], ["start", "update"], ["end", "update", false],
    ]);
  } finally {
    cleanup();
  }
});

test("replacing a payload cancels pending rows and domains, including during reconnect", async () => {
  const socket = Object.assign(new EventEmitter(), {
    connected: true, active: true, io: { _readyState: "open" },
  });
  const loaded = loadWrapper("http://xy.test/_event", () => "tab", "test", () => socket);
  const point = [], domains = [], local = [], sent = [];
  const fig = "orders";
  socket.on("msg", (request) => sent.push(request));
  const cleanup = loaded.mount("chart", {
    figure: { token: fig },
    onPointHover: e => point.push(e.key),
    onViewChange: e => domains.push(e.x_domain),
    onHover: e => local.push(e.points[0].key),
  });
  const publish = version => socket.emit("payload", {
    fig, version, spec: { traces: [{ id: 0 }, { id: 1 }], title: String(version) },
    buffers: [new ArrayBuffer(4)],
  });
  const hover = key => {
    const row = { trace: 0, index: 0, x: 1, y: 2, key };
    const event = { type: "xy:hover", detail: { exact: true, row, points: [row], cursor: {} } };
    loaded.renders.at(-1).el.dispatchEvent(event);
    loaded.outer.get("chart").dispatchEvent(event);
  };
  const gesture = x0 => loaded.renders.at(-1).comm.send({
    type: "view_change", phase: "end", x0, x1: x0 + 2, y0: 1, y1: 2,
  });
  try {
    publish(1);
    hover("original");
    gesture(1);
    gesture(2);
    publish(2);
    await delay(200);
    assert.deepEqual(domains, [[1, 3]]);
    assert.deepEqual(point, []);
    socket.connected = false;
    socket.emit("disconnect");
    hover("disconnected");
    socket.connected = true;
    socket.emit("connect");
    hover("waiting");
    await delay(200);
    assert.deepEqual(point, []);
    publish(1);
    hover("fresh");
    gesture(3);
    gesture(4);
    await until(() => point.length && domains.length === 3, "fresh callbacks");
    assert.deepEqual(point, ["fresh"]);
    assert.deepEqual(local, ["original", "fresh"]);
    assert.deepEqual(domains, [[1, 3], [3, 5], [4, 6]]);

    // The active mount's complete legend predicate travels with requests.
    const view = loaded.renders.at(-1);
    view._legendOffTraces = new Set([1]);
    view._legendOffCats = new Map([[0, new Set([3])]]);
    view.comm.send({ type: "select_clear" });
    assert.deepEqual(sent.at(-1).hidden, [{ trace: 1 }, { trace: 0, category: 3 }]);
    view._legendOffTraces.clear();
    view._legendOffCats.clear();
    view.comm.send({ type: "select_clear" });
    assert.equal(sent.at(-1).hidden, undefined);
  } finally {
    cleanup();
  }
});
