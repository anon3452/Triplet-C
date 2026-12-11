/* City Brain control center: one page for waste, air quality, energy and transport.
   Data comes from the control center gateway (server.py), which watches the three
   axis backends. No library, no network beyond the gateway: works offline on stage. */
(() => {
  "use strict";

  // ------------------------------------------------------------------ domains
  const DOMAINS = {
    waste:     { name: "Waste",       hue: "var(--waste)",     agent: "waste_air", link: "waste_air" },
    air:       { name: "Air quality", hue: "var(--air)",       agent: "waste_air", link: "waste_air" },
    energy:    { name: "Energy",      hue: "var(--energy)",    agent: "energy",    link: "energy" },
    transport: { name: "Transport",   hue: "var(--transport)", agent: "transport", link: "transport" },
  };
  const AGENT_NAMES = { waste_air: "Waste and air quality", energy: "Energy", transport: "Transport" };
  const LINK_NAMES = { waste_air: "Waste and air Brain", energy: "Energy Brain", transport: "Transport Brain", brain: "City Brain (orchestrator)" };
  const STATUS_WORD = { ok: "Normal", watch: "Watch", alert: "Attention", critical: "Critical", offline: "Offline" };
  // Validated categorical order (dark surface): used for zones inside a chart.
  const SERIES = ["#3987e5", "#d55181", "#9085e9", "#199e70", "#c98b2a", "#7a8ea6"];

  const S = {
    route: { view: "overview", sub: "live" },
    overview: null, wa: null, en: null, tr: null, world: null, agents: null, config: null,
    feed: [], feedLast: 0, feedFilter: new Set(), logSeverity: "info", logSearch: "",
    energyZone: null, toolSel: {}, lastOk: 0, scenarios: null,
  };

  // ------------------------------------------------------------------ helpers
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (v, d = 0) => v == null || Number.isNaN(v) ? "–" : Number(v).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d });
  const hms = iso => { if (!iso) return ""; const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleTimeString([], { hour12: false }); };
  const hm = iso => hms(iso).slice(0, 5);
  const statusOf = v => (v && v.status) || "offline";
  const sevRank = { info: 0, watch: 1, alert: 2, critical: 3 };

  async function getJSON(url) {
    const r = await fetch(url, { cache: "no-store" });
    if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
    return r.json();
  }
  async function postJSON(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }
  let toastTimer = null;
  function toast(text, err) {
    const t = $("toast");
    t.textContent = text; t.hidden = false; t.className = "toast" + (err ? " err" : "");
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 3800);
  }

  // ------------------------------------------------------------------ routing
  function parseRoute() {
    const parts = (location.hash.replace(/^#\/?/, "") || "overview").split("/");
    const view = ["overview", "city", "emergency", "waste", "air", "energy", "transport", "agents", "log"].includes(parts[0]) ? parts[0] : "overview";
    const sub = parts[1] || (DOMAINS[view] ? "twin" : "");
    return { view, sub };
  }
  window.addEventListener("hashchange", () => { S.route = parseRoute(); mount(); });

  // ------------------------------------------------------------------ rail
  function renderNav() {
    const ov = S.overview;
    const item = (key, label, extra) => {
      const d = DOMAINS[key];
      const a = ov?.axes?.[key];
      const st = a ? statusOf(a) : "offline";
      const current = S.route.view === key ? ' aria-current="page"' : "";
      return `<a href="#/${key}"${current}>
        <span class="hue" style="background:${d ? d.hue : "transparent"}"></span>
        <span class="label">${esc(label)}</span>
        ${d ? `<span class="dot ${st}" title="${STATUS_WORD[st]}"></span><span class="sr">${STATUS_WORD[st]}</span>` : ""}
        ${d ? `<span class="headline">${esc(a ? a.headline : "Waiting for data")}</span>` : extra || ""}
      </a>`;
    };
    $("nav").innerHTML =
      `<a href="#/overview" class="plain"${S.route.view === "overview" ? ' aria-current="page"' : ""}><span class="hue"></span><span class="label">Overview</span></a>
       <a href="#/city" class="plain"${S.route.view === "city" ? ' aria-current="page"' : ""}><span class="hue" style="background:var(--emergency)"></span><span class="label">City</span></a>
       <div class="nav-group">Domains</div>
       ${emergencyNav()}${item("waste", "Waste")}${item("air", "Air quality")}${item("energy", "Energy")}${item("transport", "Transport")}
       <div class="nav-group">Supervision</div>
       <a href="#/agents" class="plain"${S.route.view === "agents" ? ' aria-current="page"' : ""}><span class="hue"></span><span class="label">Agents</span></a>
       <a href="#/log" class="plain"${S.route.view === "log" ? ' aria-current="page"' : ""}><span class="hue"></span><span class="label">Decision log</span></a>`;
    const links = ov?.links || {};
    $("links").innerHTML = Object.entries(LINK_NAMES).map(([k, n]) => {
      const l = links[k];
      const on = l?.online;
      return `<div><span>${esc(n)}</span><span><span class="dot ${on ? "ok" : "offline"}"></span> ${on ? `${fmt(l.latency_ms)} ms` : "offline"}</span></div>`;
    }).join("");
  }

  // Emergency has no separate axis engine wired in: the City Brain orchestrator's emergency agent runs it,
  // so its nav entry and page read the orchestrator (/api/brain, /api/brain/map, /api/brain/timeline).
  function emergencySituations() {
    const m = S.cb?.map;
    if (m && Array.isArray(m.situations)) return m.situations.filter(x => x.axis === "emergency");
    return (S.cb?.view?.top?.emergency || []).filter(x => x.status !== "resolved");
  }
  function emergencyNav() {
    const on = !!S.overview?.links?.brain?.online;
    const sits = emergencySituations();
    const worst = Math.max(-1, ...sits.map(x => sevRank[x.severity] ?? 0));
    const st = !on ? "offline" : worst >= 3 ? "critical" : worst >= 2 ? "alert" : worst >= 1 ? "watch" : "ok";
    const hl = !on ? "City Brain offline" : sits.length ? `${sits.length} open incident${sits.length > 1 ? "s" : ""}` : "No incident";
    const current = S.route.view === "emergency" ? ' aria-current="page"' : "";
    return `<a href="#/emergency"${current}>
        <span class="hue" style="background:var(--emergency)"></span><span class="label">Emergency</span>
        <span class="dot ${st}" title="${STATUS_WORD[st]}"></span><span class="sr">${STATUS_WORD[st]}</span>
        <span class="headline">${esc(hl)}</span></a>`;
  }
  function mountEmergency() {
    $("title").textContent = "Emergency";
    $("content").innerHTML = `
      <div class="domain-head"><span class="hue" style="background:var(--emergency)"></span><h2 class="title">Emergency</h2><span id="epill"></span><span class="headline" id="ehl"></span></div>
      <div class="tw-note">Floods, accidents, fires and earthquakes are handled by the City Brain orchestrator's emergency agent (detect, decide, act, explain), refreshed every second. No separate emergency engine is wired into this control center yet.</div>
      <div class="figures" id="e-fig"></div>
      <div class="grid-2">
        <section class="panel"><div class="panel-head"><h2>Open incidents</h2></div><ul class="feed" id="e-sit"></ul></section>
        <section class="panel"><div class="panel-head"><h2>Dispatches, valves and requests to other axes</h2></div><ul class="feed" id="e-act"></ul></section>
      </div>
      <section class="panel"><div class="panel-head"><h2>Emergency sensors</h2><span class="spacer"></span><span class="zb-sum" id="e-sum"></span></div><div id="e-board"></div></section>`;
    updateEmergency();
  }
  function updateEmergency() {
    if (!$("e-sit")) return;
    const on = !!S.overview?.links?.brain?.online, m = S.cb?.map, sits = emergencySituations();
    const worst = Math.max(-1, ...sits.map(x => sevRank[x.severity] ?? 0));
    $("epill").innerHTML = pill(!on ? "offline" : worst >= 3 ? "critical" : worst >= 2 ? "alert" : worst >= 1 ? "watch" : "ok");
    $("ehl").textContent = !on ? "Start the City Brain (start_brain) and this page fills in." : sits.length ? `${sits.length} open incident(s)` : "No incident: the city is calm.";
    const tl = (S.cb?.tl || []).filter(r => r.axis === "emergency");
    const acts = tl.filter(r => r.kind === "action");
    const disp = Object.values(m?.zones || {}).reduce((n, z) => n + (z.dispatches || 0), 0);
    $("e-fig").innerHTML = figure(sits.length, "open incidents") + figure(acts.filter(r => /dispatch/.test(r.summary)).length, "dispatches sent")
      + figure(acts.filter(r => /set_valve/.test(r.summary)).length, "valve commands") + figure(disp, "units out in the city (Twin)");
    const sh = sits.length ? sits.map(x => `<li class="feed-item" data-sit="${esc(x.id)}"><time>${hms(x.updated)}</time><span class="sev ${esc(x.severity)}"></span>
      <span><b>${esc(x.title)}</b> ${esc(x.status)}${x.source === "mock" ? " · mock" : ""}<br><span class="faint">${esc(x.reason)}</span></span></li>`).join("")
      : `<li class="feed-empty">${on ? "No open incident." : "The City Brain is offline."}</li>`;
    if ($("e-sit")._html !== sh) { $("e-sit").innerHTML = sh; $("e-sit")._html = sh; }
    const rows = tl.filter(r => ["action", "feedback", "conflict", "ignored"].includes(r.kind)
      || (r.kind === "a2a" && !/road_status/.test(r.summary))).slice(-40).reverse();   // camera checks are frequent: City page
    const ah = rows.length ? rows.map(r => `<li class="feed-item"><time>${hms(r.ts)}</time><span class="sev ${esc(r.severity)}"></span>
      <span>${cbSrcTag(r.source)}<b>${esc(r.kind)}</b> ${esc(r.summary)}</span></li>`).join("") : `<li class="feed-empty">No emergency action yet.</li>`;
    if ($("e-act")._html !== ah) { $("e-act").innerHTML = ah; $("e-act")._html = ah; }
    const bh = zbBoard(m, ["water_level", "emergency_call", "seismic"]);
    if ($("e-board")._html !== bh) { $("e-board").innerHTML = bh; $("e-board")._html = bh; }
    $("e-sum").innerHTML = zbSummary(m);
  }

  function setLive() {
    const el = $("live");
    const age = (Date.now() - S.lastOk) / 1000;
    const cls = !S.lastOk || age > 10 ? "down" : age > 4 ? "stale" : "";
    el.className = "live " + cls;
    el.querySelector("span").textContent = !S.lastOk ? "Connecting to the control center"
      : age > 10 ? "Control center unreachable" : `Live, updated ${Math.max(0, Math.round(age))} s ago`;
  }

  // ------------------------------------------------------------------ feed
  function feedItem(i) {
    const d = DOMAINS[i.axis] || FEED_EXTRA[i.axis] || (i.axis === "city" ? { name: "Whole city", hue: "var(--text-2)" } : { name: i.axis, hue: "var(--muted)" });
    return `<li><time datetime="${esc(i.wall)}">${hms(i.wall)}</time>
      <span class="sev ${esc(i.severity)}" title="${esc(i.severity)}"></span>
      <span class="txt"><span class="src"><i style="background:${d.hue}"></i>${esc(d.name)}</span>${esc(i.text)}${i.count > 1 ? `<span class="x">×${i.count}</span>` : ""}</span></li>`;
  }
  function feedList(items, empty) {
    if (!items.length) return `<div class="feed-empty">${esc(empty || "No decision yet.")}</div>`;
    return items.slice().reverse().map(feedItem).join("");
  }
  function filteredFeed(axes, minSev = "info", search = "") {
    const q = search.trim().toLowerCase();
    return S.feed.filter(i => (!axes.size || axes.has(i.axis)) && sevRank[i.severity] >= sevRank[minSev]
      && (!q || i.text.toLowerCase().includes(q)));
  }

  // ------------------------------------------------------------------ charts (hand-drawn SVG, hover)
  function lineChart(host, series, o) {
    if (!host) return;
    const W = Math.max(320, Math.round(host.clientWidth || o.width || 760)), H = o.height || 240, L = 44, R = o.right ?? 70, T = 12, B = 26;
    const all = series.flatMap(s => s.points.filter(p => p[1] != null));
    if (!all.length) { host.innerHTML = `<div class="feed-empty">${esc(o.empty || "No data yet.")}</div>`; return; }
    const x0 = Math.min(...all.map(p => p[0])), x1 = Math.max(...all.map(p => p[0]), x0 + 1);
    const top = Math.max(...all.map(p => p[1]), ...(o.thresholds || []).map(t => t[0] * 1.08), o.minMax || 1);
    const step = niceStep(top / 4), nY = Math.ceil(top / step), ymax = step * nY;
    const X = t => L + (t - x0) / (x1 - x0) * (W - L - R), Y = v => T + (1 - v / ymax) * (H - T - B);
    let g = "";
    for (let i = 0; i <= nY; i++) {
      const y = Y(step * i);
      g += `<line class="grid" x1="${L}" x2="${W - R}" y1="${y}" y2="${y}"/><text x="${L - 6}" y="${y + 4}" text-anchor="end">${fmt(step * i)}</text>`;
    }
    const nT = 5;
    for (let i = 0; i <= nT; i++) {
      const t = x0 + (x1 - x0) * i / nT;
      g += `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${esc(o.xfmt ? o.xfmt(t) : fmt(t))}</text>`;
    }
    for (const [v, name] of (o.thresholds || [])) {
      if (v > ymax) continue;
      g += `<line class="thr" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L + 6}" y="${Y(v) - 4}">${esc(name)}</text>`;
    }
    for (const s of series) {
      if (s.band) {
        const pts = s.band.filter(p => p[1] != null && p[2] != null);
        if (pts.length > 1) {
          const up = pts.map(p => `${X(p[0]).toFixed(1)},${Y(p[2]).toFixed(1)}`).join(" ");
          const lo = pts.slice().reverse().map(p => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(" ");
          g += `<polygon class="band" fill="${s.color}" points="${up} ${lo}"/>`;
        }
      }
    }
    const ends = [];
    for (const s of series) {
      const pts = s.points.filter(p => p[1] != null);
      if (!pts.length) continue;
      let d = "", pen = false, lastT = null;
      for (const p of pts) {
        const gap = o.gap && lastT != null && p[0] - lastT > o.gap;
        d += `${!pen || gap ? "M" : "L"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`; pen = true; lastT = p[0];
      }
      g += `<path class="series" stroke="${s.color}" ${s.dash ? 'stroke-dasharray="5 4"' : ""} ${s.thin ? 'stroke-width="1.5" opacity=".8"' : ""} d="${d}"/>`;
      const last = pts[pts.length - 1];
      if (!s.thin && !s.dash) g += `<circle cx="${X(last[0])}" cy="${Y(last[1])}" r="4" fill="${s.color}" stroke="var(--panel)" stroke-width="2"/>`;
      if (o.endLabels && !s.thin) ends.push({ s, y: Y(last[1]), v: last[1], x: X(last[0]) });
    }
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
    for (const e of ends) g += `<text x="${e.x + 8}" y="${e.y + 4}" style="fill:var(--text)">${esc(e.s.name)} ${fmt(e.v)}</text>`;
    g += `<line class="cross" x1="0" x2="0" y1="${T}" y2="${H - B}" visibility="hidden"/><rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent"/>`;
    host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.label)}">${g}</svg><div class="tip"></div>`;
    const svg = host.querySelector("svg"), cross = svg.querySelector(".cross"), tip = host.querySelector(".tip");
    const times = [...new Set(all.map(p => p[0]))].sort((a, b) => a - b);
    const show = frac => {
      const box = svg.getBoundingClientRect(), sx = frac * W;
      let t = times[0];
      for (const c of times) if (Math.abs(X(c) - sx) < Math.abs(X(t) - sx)) t = c;
      cross.setAttribute("x1", X(t)); cross.setAttribute("x2", X(t)); cross.setAttribute("visibility", "visible");
      const rows = series.map(s => [s, s.points.find(p => p[0] === t)]).filter(r => r[1] && r[1][1] != null);
      tip.innerHTML = `<div class="muted">${esc(o.xfmt ? o.xfmt(t) : fmt(t))}</div>` + rows.map(([s, p]) =>
        `<div><span class="k" style="background:${s.color}"></span>${esc(s.name)}: <b>${fmt(p[1], o.digits ?? 1)}</b> ${esc(o.unit || "")}</div>`).join("");
      tip.style.display = "block";
      const px = X(t) / W * box.width;
      tip.style.left = Math.max(4, Math.min(px + 14, box.width - tip.offsetWidth - 4)) + "px";
      tip.style.top = "8px";
    };
    const area = svg.querySelector("rect");
    area.addEventListener("mousemove", ev => { const b = svg.getBoundingClientRect(); host._h = (ev.clientX - b.left) / b.width; show(host._h); });
    area.addEventListener("mouseleave", () => { host._h = null; cross.setAttribute("visibility", "hidden"); tip.style.display = "none"; });
    if (host._h != null) show(host._h);
  }
  function niceStep(raw) {
    const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-9))));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= raw) return m * p;
    return 10 * p;
  }
  function spark(points, color, max) {
    const pts = points.filter(p => p != null);
    if (pts.length < 2) return "";
    const W = 140, H = 28, hi = Math.max(max || 0, ...pts);
    const d = pts.map((v, i) => `${i ? "L" : "M"}${(i / (pts.length - 1) * W).toFixed(1)},${(H - 2 - v / hi * (H - 4)).toFixed(1)}`).join("");
    return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><path d="${d}" fill="none" stroke="${color}" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`;
  }

  // ------------------------------------------------------------------ domain pieces
  const BIN_COLORS = { red: "var(--critical)", orange: "var(--alert)", yellow: "var(--watch)", green: "var(--ok)" };
  function binMatrix() {
    const st = S.wa?.state || {}; const bins = st.bins || {}; const blocked = st.blocked_bins || {};
    const ids = Object.keys(bins).sort();
    if (!ids.length) return `<div class="feed-empty">Waiting for bin readings.</div>`;
    return `<div class="bins">${ids.map(id => {
      const b = bins[id];
      return `<div class="bin ${blocked[id] ? "blocked" : ""}" title="${esc(`${id}: ${b.reason}${blocked[id] ? ` — distrusted: ${blocked[id]}` : ""}`)}">
        <div class="fill ${b.color}" style="height:${Math.min(100, b.fill_pct)}%"></div>
        <span class="id">${esc(id)}</span><span class="pct num">${fmt(b.fill_pct)}%</span></div>`;
    }).join("")}</div>
    <div class="legend"><span><i style="background:var(--critical)"></i>Full, ≥ 90%</span><span><i style="background:var(--alert)"></i>Full before next pass</span><span><i style="background:var(--watch)"></i>Can wait</span><span><i style="background:var(--ok)"></i>Under 10%</span></div>`;
  }

  function airZones(big) {
    const zones = S.wa?.state?.air || {};
    const ids = Object.keys(zones).sort();
    if (!ids.length) return `<div class="feed-empty">Waiting for air readings.</div>`;
    const ACT = { sensitive_alert: "schools alerted", public_alert: "public alert", close_parking: "car parks closed" };
    return `<div class="zones${big ? " big" : ""}">${ids.map((z, i) => {
      const a = zones[z]; const lvl = a.kept_level || a.level;
      const risk = (S.wa?.risk?.[z] || []).slice(-60).map(p => p[1]);
      return `<div class="zone ${esc(lvl)} ${a.unknown ? "unknown" : ""}" title="${esc(a.reason)}">
        <div class="top"><span class="name">Zone ${esc(z)}</span><span class="risk num">${a.risk == null ? "–" : fmt(a.risk)}</span></div>
        <div class="lvl">${esc(a.unknown && a.kept_level ? `no trusted sensor, keeps ${a.kept_level}` : lvl)}</div>
        ${big ? `<div class="acts">${esc(a.actions.map(x => ACT[x] || x).join(", ") || "no action")}</div>` : ""}
        ${spark(risk, SERIES[i % SERIES.length], 140)}</div>`;
    }).join("")}</div>`;
  }

  function energyLoads() {
    const city = S.en?.city || {}, f = S.en?.frame || {};
    const zones = city.zones || [];
    if (!zones.length || !f.zones) return `<div class="feed-empty">Waiting for the first grid cycle.</div>`;
    return `<div class="loads">${zones.map(z => {
      const v = f.zones[z.id] || {};
      const load = v.acc ?? v.read;
      const max = z.cap * 1.25;
      const pct = load == null ? null : Math.round(100 * load / z.cap);
      const w = load == null ? 0 : Math.min(100, 100 * load / max);
      const up = v.up == null ? null : Math.min(100, 100 * v.up / max);
      return `<div class="load-row ${v.risk ? "risk" : ""}" title="${esc(`${z.id}: ${fmt(load)} kW of ${fmt(z.cap)} kW; 45 s upper band ${fmt(v.up)} kW; sensor ${v.trust}`)}">
        <span class="zn">${esc(z.id)}<small>${esc(z.tags.join(", "))}${v.prio ? ", priority" : ""}</small></span>
        <span class="load-track" role="img" aria-label="${esc(`${z.id} load ${pct}% of capacity`)}">
          ${up != null && up > w ? `<span class="band" style="left:${w}%;width:${up - w}%"></span>` : ""}
          <span class="now" style="width:${w}%"></span>
          <span class="cap85" style="left:${100 / 1.25}%"></span>
        </span>
        <span class="pct">${pct == null ? "–" : pct + "%"}<small>${fmt(load)} kW</small></span></div>`;
    }).join("")}</div>
    <div class="legend"><span><i style="background:var(--energy)"></i>Load now</span><span><i style="background:color-mix(in srgb, var(--energy) 35%, transparent)"></i>45 s forecast, upper band</span><span><i style="background:var(--muted);width:2px"></i>Capacity</span></div>`;
  }

  // transport map on a canvas
  function drawMap(canvas, opts = {}) {
    if (!canvas) return;
    const w = S.world, st = S.tr?.state;
    const box = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, box.width * dpr); canvas.height = Math.max(1, box.height * dpr);
    const c = canvas.getContext("2d"); c.scale(dpr, dpr);
    const css = getComputedStyle(document.documentElement);
    const col = n => css.getPropertyValue(n).trim();
    c.clearRect(0, 0, box.width, box.height);
    if (!w || !w.bbox) { c.fillStyle = col("--muted"); c.font = "13px system-ui"; c.fillText("Waiting for the city map", 16, 26); return; }
    const [bx0, by0, bx1, by1] = w.bbox, pad = 14;
    const sc = Math.min((box.width - 2 * pad) / (bx1 - bx0), (box.height - 2 * pad) / (by1 - by0));
    const ox = (box.width - sc * (bx1 - bx0)) / 2, oy = (box.height - sc * (by1 - by0)) / 2;
    const P = (x, y) => [ox + (x - bx0) * sc, box.height - oy - (y - by0) * sc];
    c.lineCap = "round";
    c.strokeStyle = col("--line"); c.lineWidth = Math.max(2, 7 * sc);
    c.beginPath();
    for (const e of w.edges || []) { const [a, b] = e.shape; const p = P(a[0], a[1]), q = P(b[0], b[1]); c.moveTo(p[0], p[1]); c.lineTo(q[0], q[1]); }
    c.stroke();
    // car parks
    for (const lot of w.lots || []) {
      const s = st?.lots?.[lot.id]; const used = s ? 1 - s.free / Math.max(1, s.total) : 0;
      c.beginPath(); lot.corners.forEach((p, i) => { const q = P(p[0], p[1]); i ? c.lineTo(q[0], q[1]) : c.moveTo(q[0], q[1]); }); c.closePath();
      c.fillStyle = s && s.free === 0 ? col("--alert") : col("--transport"); c.globalAlpha = .18 + .5 * used; c.fill(); c.globalAlpha = 1;
      c.strokeStyle = col("--transport"); c.lineWidth = 1; c.stroke();
      if (opts.labels) { const q = P(lot.corners[0][0], lot.corners[0][1]); c.fillStyle = col("--text-2"); c.font = "11px system-ui"; c.fillText(lot.id, q[0] + 2, q[1] - 4); }
    }
    // signals
    const sig = st?.signals || {};
    for (const s of w.signals || []) {
      const v = sig[s.id]; const p = P(s.x, s.y); const str = v ? v[0] : "";
      const color = /[Gg]/.test(str) ? col("--ok") : /[yY]/.test(str) ? col("--watch") : col("--critical");
      if (v && v[1]) { c.beginPath(); c.arc(p[0], p[1], 9, 0, 7); c.strokeStyle = col("--critical"); c.lineWidth = 2; c.stroke(); }
      c.beginPath(); c.arc(p[0], p[1], Math.max(2.5, 3.2 * sc * 3), 0, 7); c.fillStyle = color; c.fill();
    }
    // vehicles
    const VC = { C: col("--text-2"), T: col("--muted"), D: col("--energy"), A: col("--critical"), P: col("--transport"), F: col("--alert") };
    for (const v of st?.vehicles || []) {
      const p = P(v[0], v[1]); const em = "APF".includes(v[3]);
      c.beginPath(); c.arc(p[0], p[1], em ? 3.6 : v[3] === "D" ? 3.2 : 2.1, 0, 7);
      c.fillStyle = VC[v[3]] || VC.C; c.globalAlpha = v[4] < 0.5 && !em ? .55 : 1; c.fill(); c.globalAlpha = 1;
    }
  }
  const MAP_LEGEND = `<div class="map-legend"><span><i style="background:var(--text-2)"></i>Car</span><span><i style="background:var(--energy)"></i>Driver with an app</span><span><i style="background:var(--critical)"></i>Ambulance</span><span><i style="background:var(--transport)"></i>Police</span><span><i style="background:var(--alert)"></i>Fire truck</span><span><i style="background:var(--ok)"></i>Signal green</span><span><i style="border:2px solid var(--critical);background:transparent"></i>Emergency priority</span></div>`;

  function offline(axis) {
    const l = S.overview?.links?.[DOMAINS[axis].link];
    return `<div class="offline-note"><b>${esc(LINK_NAMES[DOMAINS[axis].link])} is offline</b>${esc(l?.error ? l.error.slice(0, 140) : "Start it with start_all, then this panel fills in by itself.")}</div>`;
  }
  const isOnline = axis => !!S.overview?.links?.[DOMAINS[axis].link]?.online;

  // ------------------------------------------------------------------ views: overview
  function mountOverview() {
    $("title").textContent = "Overview";
    $("content").innerHTML = `
      <section class="panel tw-strip" aria-label="Live Twin"><div class="panel-body" id="ov-live"></div></section>
      <section class="situation" id="situation" aria-live="polite"><span class="bar"></span><div><p id="sentence">Reading the city…</p><ul class="attention" id="attention"></ul></div></section>
      <section class="panel scen" aria-labelledby="h-scen">
        <div class="panel-head"><h2 id="h-scen">Scenarios</h2><span class="sub">Play an incident live and watch each Brain answer it. Every scenario undoes its changes when it ends.</span><span class="spacer"></span>
          <button class="btn" type="button" id="scen-reset">Reset everything</button></div>
        <div class="panel-body">
          <div class="scen-axes" id="scen-axes"></div>
          <div class="scen-city"><div class="scen-city-head"><span class="scen-dots">${Object.values(DOMAINS).map(d => `<i style="background:${d.hue}"></i>`).join("")}</span>Whole city, every axis at once</div><div class="scen-city-grid" id="scen-city"></div></div>
        </div>
      </section>
      <div class="overview">
        ${["waste", "air", "energy", "transport"].map(k => `
          <section class="panel domain-panel" aria-labelledby="h-${k}">
            <div class="panel-head"><h2 id="h-${k}"><span class="hue" style="background:${DOMAINS[k].hue}"></span>${DOMAINS[k].name}</h2>
              <span id="pill-${k}"></span><span class="sub">axis Brain · own simulation</span><span class="spacer"></span><a class="btn ghost" href="#/${k}">Open</a></div>
            <div class="panel-body"><p class="headline" id="hl-${k}"></p><div id="ov-${k}"></div></div>
            <div class="panel-foot" id="ft-${k}"></div>
          </section>`).join("")}
        <section class="panel feed-col" aria-labelledby="h-feed">
          <div class="panel-head"><h2 id="h-feed">Decisions across the city</h2><span class="spacer"></span><a class="btn ghost" href="#/log">Full log</a></div>
          <div class="panel-body" style="padding-bottom:10px"><div class="chips" id="feed-chips"></div></div>
          <ul class="feed" id="ov-feed"></ul>
        </section>
      </div>`;
    $("feed-chips").innerHTML = Object.entries(DOMAINS).map(([k, d]) =>
      `<button class="chip" type="button" data-axis="${k}" aria-pressed="${S.feedFilter.has(k)}"><i style="background:${d.hue}"></i>${d.name}</button>`).join("");
    $("feed-chips").addEventListener("click", e => {
      const b = e.target.closest("button[data-axis]"); if (!b) return;
      const k = b.dataset.axis; S.feedFilter.has(k) ? S.feedFilter.delete(k) : S.feedFilter.add(k);
      b.setAttribute("aria-pressed", S.feedFilter.has(k)); updateOverview();
    });
    $("content").querySelector(".scen").addEventListener("click", async e => {
      const b = e.target.closest("button[data-scen]");
      if (b) {
        if (b.getAttribute("aria-busy") === "true") return;
        b.setAttribute("aria-busy", "true");
        try { const r = await postJSON(`/api/scenarios/${b.dataset.scen}/run`, {}); toast(`Scenario ${r.title} started`); upsertScen(r); }
        catch (err) { toast(err.message.slice(0, 160), true); b.removeAttribute("aria-busy"); }
        return;
      }
      if (e.target.closest("#scen-reset")) {
        const r = e.target.closest("#scen-reset");
        if (!r.dataset.armed) { r.dataset.armed = "1"; r.textContent = "Confirm: reset every axis"; setTimeout(() => { delete r.dataset.armed; r.textContent = "Reset everything"; }, 4000); return; }
        delete r.dataset.armed; r.textContent = "Resetting…"; r.disabled = true;
        try { const res = await postJSON("/api/scenarios/reset", {}); toast(res.ok ? "Every axis is back to normal" : `Reset done with errors: ${res.errors.join("; ").slice(0, 140)}`, !res.ok); }
        catch (err) { toast(err.message.slice(0, 160), true); }
        r.disabled = false; r.textContent = "Reset everything"; loadScen();
      }
    });
    loadScen();
    $("attention").addEventListener("click", e => { const b = e.target.closest("button[data-go]"); if (b) location.hash = "#/" + b.dataset.go; });
    window.addEventListener("resize", onResize);
  }
  function onResize() { drawMap($("ov-map")); drawMap($("tr-map"), { labels: true }); }

  // scenarios ---------------------------------------------------------
  async function loadScen() { try { S.scen = await getJSON("/api/scenarios"); renderScen(); } catch (e) { /* gateway restarting */ } }
  function upsertScen(v) { if (!S.scen) return; const i = S.scen.findIndex(x => x.id === v.id); if (i >= 0) S.scen[i] = v; renderScen(); }
  function scenButton(sc, wide) {
    const running = sc.state === "running";
    const pct = running ? Math.min(100, 100 * (sc.elapsed || 0) / sc.duration) : 0;
    const failed = (sc.done || []).filter(d => !d.ok);
    const status = running ? `Running, ${Math.round(sc.elapsed || 0)} of ${sc.duration} s`
      : sc.state === "done" ? (failed.length ? `Last run: ${failed.length} step${failed.length > 1 ? "s" : ""} failed` : "Last run: completed")
      : sc.state === "stopped" ? "Last run: stopped by reset" : `${sc.duration} s`;
    const off = sc.axes.filter(a => !isOnline(a));
    const tip = failed.length ? failed.map(f => `${f.label}: ${f.error}`).join("\n") : sc.steps.join("\n");
    return `<button type="button" class="scen-btn ${wide ? "wide" : ""} ${running ? "running" : ""} ${failed.length && !running ? "failed" : ""}" data-scen="${esc(sc.id)}"
        ${running ? 'aria-busy="true"' : ""} title="${esc(tip)}">
      <span class="scen-top"><span class="scen-id">${esc(sc.id)}</span><span class="scen-title">${esc(sc.title)}</span>
        ${wide ? `<span class="scen-dots">${sc.axes.map(a => `<i style="background:${DOMAINS[a].hue}" title="${esc(DOMAINS[a].name)}"></i>`).join("")}</span>` : ""}</span>
      <span class="scen-watch">${esc(sc.watch)}</span>
      <span class="scen-foot"><span>${esc(status)}</span>${off.length ? `<span class="scen-warn">${esc(off.map(a => DOMAINS[a].name).join(", "))} offline</span>` : running ? "" : `<span class="scen-go">Run</span>`}</span>
      <span class="scen-bar"><b style="width:${pct}%"></b></span>
    </button>`;
  }
  function renderScen() {
    const host = $("scen-axes"); if (!host || !S.scen) return;
    const html = ["waste", "air", "energy", "transport"].map(k =>
      `<div class="scen-col"><div class="scen-col-head"><span class="hue" style="background:${DOMAINS[k].hue}"></span>${DOMAINS[k].name}</div>
        ${S.scen.filter(x => x.axis === k).map(x => scenButton(x)).join("")}</div>`).join("");
    const city = S.scen.filter(x => x.axis === "city").map(x => scenButton(x, true)).join("");
    if (host._html !== html) { host.innerHTML = html; host._html = html; }   // no rebuild when nothing changed: keeps hover and focus
    if ($("scen-city")._html !== city) { $("scen-city").innerHTML = city; $("scen-city")._html = city; }
  }

  function pill(st) { return `<span class="pill ${st}"><span class="dot ${st}"></span>${STATUS_WORD[st] || st}</span>`; }

  function updateOverview() {
    const ov = S.overview; if (!ov) return;
    const sit = $("situation");
    sit.className = "situation " + (ov.status || "ok");
    $("sentence").textContent = ov.sentence;
    const AX = { Waste: "waste", Air: "air", Energy: "energy", Transport: "transport" };
    $("attention").innerHTML = (ov.attention || []).slice(0, 8).map(a =>
      `<li><button type="button" data-go="${AX[a.axis]}"><span class="dot ${a.severity}"></span><span class="tag">${esc(a.axis)}</span>${esc(a.text)}</button></li>`).join("");
    for (const k of Object.keys(DOMAINS)) {
      const a = ov.axes[k]; const st = statusOf(a);
      $("pill-" + k).innerHTML = pill(st);
      $("hl-" + k).textContent = a.headline;
      const body = $("ov-" + k), foot = $("ft-" + k);
      if (st === "offline") { body.innerHTML = offline(k); foot.innerHTML = ""; continue; }
      const f = a.figures || {};
      if (k === "waste") { body.innerHTML = binMatrix(); foot.innerHTML = `<span>${fmt(f.trucks_busy)} of ${fmt(f.trucks)} trucks on a run</span><span>${fmt(f.blocked)} sensors distrusted</span>`; }
      if (k === "air") { body.innerHTML = airZones(false); foot.innerHTML = `<span>${fmt(f.restricted)} zones with car parks closed</span><span>Worst zone ${esc(f.worst_zone || "–")}</span>`; }
      if (k === "energy") { body.innerHTML = energyLoads(); foot.innerHTML = `<span>Mode ${esc(f.mode || "–")}</span><span>Knowledge ${esc(f.level || "–")}</span><span>Guardian ${f.guardian_ok === false ? "unreachable" : "online"}</span><span>${esc(f.scenario || "")}</span>`; }
      if (k === "transport") {
        if (!$("ov-map")) body.innerHTML = `<div class="map-wrap" style="height:260px"><canvas id="ov-map"></canvas></div>`;
        drawMap($("ov-map"));
        foot.innerHTML = `<span>${fmt(f.vehicles)} vehicles, ${fmt(f.stopped)} stopped</span><span>Mean wait ${fmt(f.mean_wait, 1)} s</span><span>${fmt(f.parking_free)} of ${fmt(f.parking_total)} spaces free</span><span>${esc(f.clock || "")}</span>`;
      }
    }
    $("ov-feed").innerHTML = feedList(filteredFeed(S.feedFilter).slice(-120), "Decisions from every domain appear here.");
  }

  // ------------------------------------------------------------------ views: domain pages
  function mountDomain(axis, sub) {
    const d = DOMAINS[axis];
    $("title").textContent = d.name;
    const tab = (k, label) => `<a role="tab" href="#/${axis}/${k}" aria-selected="${sub === k}">${label}</a>`;
    $("content").innerHTML = `
      <div class="domain-head"><span class="hue" style="background:${d.hue}"></span><h2 class="title">${d.name}</h2><span id="dpill"></span><span class="headline" id="dhl"></span></div>
      <nav class="tabs" role="tablist">${tab("twin", "Live Twin")}${tab("live", "Axis Brain (own simulation)")}${tab("console", "Full console")}${tab("agent", "Agent tools")}</nav>
      <div id="dbody"></div>`;
    const body = $("dbody");
    if (sub === "console") return mountConsole(axis, body);
    if (sub === "agent") return mountRunner(body, d.agent, axis);
    if (sub === "twin") return mountTwinDomain(axis, body);
    ({ waste: mountWaste, air: mountAir, energy: mountEnergy, transport: mountTransport })[axis](body);
  }
  function updateDomainHead(axis) {
    const a = S.overview?.axes?.[axis]; if (!a || !$("dpill")) return;
    $("dpill").innerHTML = pill(statusOf(a)); $("dhl").textContent = a.headline;
  }

  function mountConsole(axis, body) {
    const c = S.config?.consoles || {};
    const host = location.hostname;
    const fix = u => (u || "").replace("127.0.0.1", host).replace("localhost", host);
    const url = fix(c[DOMAINS[axis].link]);
    const extra = axis === "waste" || axis === "air" ? `<a class="btn ghost" href="${esc(fix(c.waste_air_controls))}" target="_blank" rel="noopener">Open the mock Twin controls</a>` : "";
    body.innerHTML = `<div class="stack">
      <div class="console-bar"><span>The ${esc(DOMAINS[axis].name.toLowerCase())} team's own dashboard, unchanged.</span><span class="spacer" style="flex:1"></span>${extra}<a class="btn" href="${esc(url)}" target="_blank" rel="noopener">Open in a new tab</a></div>
      ${isOnline(axis) ? `<div class="console"><iframe src="${esc(url)}" title="${esc(DOMAINS[axis].name)} console"></iframe></div>` : `<div class="panel">${offline(axis)}</div>`}
    </div>`;
  }

  // waste ------------------------------------------------------------
  function mountWaste(body) {
    body.innerHTML = `
      <div class="figures" id="w-fig"></div>
      <div class="grid-2">
        <div class="stack">
          <section class="panel"><div class="panel-head"><h2>Bins</h2><span class="spacer"></span><span class="sub" id="w-time"></span></div><div class="panel-body" id="w-bins"></div></section>
          <section class="panel"><div class="panel-head"><h2>Every bin, most urgent first</h2></div><div class="table-scroll"><table class="data" id="w-table"></table></div></section>
        </div>
        <div class="stack">
          <section class="panel"><div class="panel-head"><h2>Trucks</h2></div><div class="table-scroll"><table class="data" id="w-trucks"></table></div></section>
          <section class="panel"><div class="panel-head"><h2>Waste decisions</h2></div><ul class="feed" id="w-feed"></ul>
            ${controlsBlock("waste")}</section>
        </div>
      </div>`;
    wireControls(body);
  }
  function updateWaste() {
    if (!$("w-fig")) return;
    if (!isOnline("waste")) { $("w-bins").innerHTML = offline("waste"); return; }
    const st = S.wa?.state || {}, bins = st.bins || {}, blocked = st.blocked_bins || {}, f = S.overview?.axes?.waste?.figures || {};
    $("w-fig").innerHTML = figure(f.bins, "bins watched") + figure(f.red, "full now", f.red ? "critical" : "") +
      figure(f.orange, "full before the next pass", f.orange ? "alert" : "") + figure(f.blocked, "sensors distrusted", f.blocked ? "alert" : "") +
      figure(`${fmt(f.trucks_busy)}<small>/${fmt(f.trucks)}</small>`, "trucks on a run");
    $("w-time").textContent = st.city_time ? `City time ${hm(st.city_time)}` : "";
    $("w-bins").innerHTML = binMatrix();
    const rank = { red: 0, orange: 1, yellow: 2, green: 3 };
    const rows = Object.entries(bins).sort((a, b) => rank[a[1].color] - rank[b[1].color] || b[1].fill_pct - a[1].fill_pct);
    $("w-table").innerHTML = `<thead><tr><th>Bin</th><th>Fill</th><th class="num">Projected</th><th>Why this colour</th></tr></thead><tbody>${rows.map(([id, b]) =>
      `<tr><td><span class="swatch" style="background:${BIN_COLORS[b.color]}"></span><b>${esc(id)}</b>${blocked[id] ? ` <span class="pill critical">distrusted</span>` : ""}</td>
       <td class="num"><span class="fillbar"><b style="width:${Math.min(100, b.fill_pct)}%;background:${BIN_COLORS[b.color]}"></b></span>${fmt(b.fill_pct)}%</td>
       <td class="num">${b.projected_pct == null ? "–" : fmt(b.projected_pct) + "%"}</td><td class="reason">${esc(blocked[id] ? `Ignored: ${blocked[id]}` : b.reason)}</td></tr>`).join("")}</tbody>`;
    const tr = st.trucks || {};
    $("w-trucks").innerHTML = `<thead><tr><th>Truck</th><th>Status</th><th>Next stop</th><th class="num">Load</th></tr></thead><tbody>${Object.entries(tr).map(([id, t]) =>
      `<tr><td><b>${esc(id)}</b></td><td>${esc(t.status)}</td><td>${esc(t.next_stop || "–")}</td><td class="num">${fmt(t.load_kg)} kg</td></tr>`).join("") ||
      `<tr><td colspan="4" class="muted">No truck reported. With City Ground Zero the Brain orders crews instead.</td></tr>`}</tbody>`;
    $("w-feed").innerHTML = feedList(filteredFeed(new Set(["waste"])).slice(-80));
  }
  function figure(v, k, cls) { return `<div class="figure ${cls || ""}"><div class="v">${typeof v === "string" ? v : fmt(v)}</div><div class="k">${esc(k)}</div></div>`; }

  // air --------------------------------------------------------------
  function mountAir(body) {
    body.innerHTML = `
      <div id="a-zones"></div>
      <section class="panel"><div class="panel-head"><h2>Risk score by zone</h2><span class="spacer"></span><span class="sub">Risk = max(R<sub>pm</sub>, R<sub>ox</sub>) + 0.10 × min(R<sub>pm</sub>, R<sub>ox</sub>)</span></div>
        <div class="panel-body"><div class="series-legend" id="a-legend"></div><div class="chart" id="a-chart"></div></div></section>
      <div class="grid-2e">
        <section class="panel"><div class="panel-head"><h2>Latest reading of each sensor</h2></div><div class="table-scroll"><table class="data" id="a-sensors"></table></div></section>
        <section class="panel"><div class="panel-head"><h2>Air decisions</h2></div><ul class="feed" id="a-feed"></ul>${controlsBlock("air")}</section>
      </div>`;
    wireControls(body);
  }
  function updateAir() {
    if (!$("a-zones")) return;
    if (!isOnline("air")) { $("a-zones").innerHTML = `<div class="panel">${offline("air")}</div>`; return; }
    $("a-zones").innerHTML = airZones(true);
    const risk = S.wa?.risk || {};
    const zones = Object.keys(risk).sort();
    const series = zones.map((z, i) => ({ name: "Zone " + z, color: SERIES[i % SERIES.length], points: risk[z].slice(-360).map(p => [Date.parse(p[0]), p[1]]) }));
    $("a-legend").innerHTML = series.map(s => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("");
    lineChart($("a-chart"), series, { label: "Risk score by zone over time", height: 260, minMax: 140, endLabels: true, digits: 0, gap: 60000,
      thresholds: [[70, "warning 70"], [100, "high 100"], [130, "critical 130"]], xfmt: t => new Date(t).toLocaleTimeString([], { hour12: false }) });
    const sensors = Object.entries(S.wa?.sensors || {}).sort((a, b) => (a[1].zone || "").localeCompare(b[1].zone || "") || a[0].localeCompare(b[0]));
    $("a-sensors").innerHTML = `<thead><tr><th>Sensor</th><th>Zone</th><th class="num">PM2.5 µg/m³</th><th class="num">O3 ppb</th><th class="num">NO2 ppb</th><th>Guardian</th></tr></thead><tbody>${sensors.map(([id, s]) =>
      `<tr><td><b>${esc(id)}</b></td><td>${esc(s.zone)}</td><td class="num">${fmt(s.pm25, 1)}</td><td class="num">${fmt(s.o3, 1)}</td><td class="num">${fmt(s.no2, 1)}</td>
       <td>${s.trusted ? `<span class="pill ok">trusted</span>` : `<span class="pill critical" title="${esc(s.reason)}">ignored</span>`}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">No air reading yet.</td></tr>`}</tbody>`;
    $("a-feed").innerHTML = feedList(filteredFeed(new Set(["air"])).slice(-80));
  }

  // energy -----------------------------------------------------------
  function mountEnergy(body) {
    body.innerHTML = `
      <div class="figures" id="e-fig"></div>
      <div class="grid-2">
        <div class="stack">
          <section class="panel"><div class="panel-head"><h2>Load against capacity</h2><span class="spacer"></span><span class="sub" id="e-scn"></span></div><div class="panel-body" id="e-loads"></div></section>
          <section class="panel"><div class="panel-head"><h2>Zone load and 45 s forecast</h2><span class="spacer"></span><div class="seg" id="e-zones" role="group" aria-label="Zone"></div></div>
            <div class="panel-body"><div class="series-legend"><span><i style="background:var(--energy)"></i>Measured load</span><span><i style="background:color-mix(in srgb, var(--energy) 40%, transparent)"></i>Forecast band, 45 s ahead</span><span style="color:var(--muted)"><i class="dash"></i>True load (simulation only)</span></div><div class="chart" id="e-chart"></div></div></section>
          <section class="panel"><div class="panel-head"><h2>Grid switches</h2></div><div class="table-scroll"><table class="data" id="e-switches"></table></div></section>
        </div>
        <div class="stack">
          <section class="panel"><div class="panel-head"><h2>Energy decisions</h2></div><ul class="feed" id="e-feed"></ul>${controlsBlock("energy")}</section>
        </div>
      </div>`;
    $("e-zones").addEventListener("click", e => { const b = e.target.closest("button[data-z]"); if (b) { S.energyZone = b.dataset.z; updateEnergy(); } });
    wireControls(body);
    loadScenarios();
  }
  async function loadScenarios() {
    try { S.scenarios = S.scenarios || await getJSON("/api/energy/scenarios"); } catch (e) { return; }
    const sel = $("e-scenario");
    if (sel) sel.innerHTML = `<option value="FREE">Free play</option>` + S.scenarios.map(s => `<option value="${esc(s.id)}">${esc(s.id)}: ${esc(s.name)}</option>`).join("");
  }
  function updateEnergy() {
    if (!$("e-fig")) return;
    if (!isOnline("energy")) { $("e-loads").innerHTML = offline("energy"); return; }
    const f = S.en?.frame || {}, city = S.en?.city || {}, fig = S.overview?.axes?.energy?.figures || {};
    const atRisk = Object.values(f.zones || {}).filter(z => z.risk).length;
    $("e-fig").innerHTML = figure(`${fmt(fig.max_load_pct)}<small>%</small>`, `highest load (${fig.max_load_zone || "–"})`, fig.max_load_pct >= 100 ? "critical" : fig.max_load_pct >= 85 ? "alert" : "") +
      figure(atRisk, "zones at overload risk", atRisk ? "alert" : "") + figure(f.commands, "switch commands sent") +
      figure(f.mode || "–", "mode") + figure(f.level || "–", "knowledge level") + figure(f.guardian_ok === false ? "down" : "online", "Guardian", f.guardian_ok === false ? "alert" : "");
    $("e-scn").textContent = city.scenario ? `${city.scenario.id}: ${city.scenario.name}, t = ${fmt(f.t)} s` : "";
    $("e-loads").innerHTML = energyLoads();
    const zones = (city.zones || []).map(z => z.id);
    if (!S.energyZone || !zones.includes(S.energyZone)) {
      const risky = zones.find(z => f.zones?.[z]?.risk); S.energyZone = risky || zones[0];
    }
    $("e-zones").innerHTML = zones.map(z => `<button type="button" data-z="${esc(z)}" aria-pressed="${z === S.energyZone}">${esc(z)}</button>`).join("");
    const zc = (city.zones || []).find(z => z.id === S.energyZone);
    const hist = (S.en?.history || []).filter(h => h.zones[S.energyZone]);
    const pts = k => hist.map(h => [h.t, h.zones[S.energyZone][k]]);
    lineChart($("e-chart"), [
      { name: "Measured", color: "var(--energy)", points: pts("read"), band: hist.map(h => [h.t, h.zones[S.energyZone].fc, h.zones[S.energyZone].up]) },
      { name: "True", color: "var(--muted)", dash: true, points: pts("true") },
    ], { label: `Load of ${S.energyZone}`, unit: "kW", height: 250, minMax: zc ? zc.cap * 1.1 : 1, endLabels: false,
      thresholds: zc ? [[zc.cap, `capacity ${fmt(zc.cap)} kW`]] : [], xfmt: t => `t = ${fmt(t)} s`, digits: 0 });
    const sw = f.switches || {}, geo = Object.fromEntries((city.switches || []).map(s => [s.id, s]));
    $("e-switches").innerHTML = `<thead><tr><th>Switch</th><th>Connects</th><th>State</th><th class="num">Flow</th><th>Trust</th><th>Note</th></tr></thead><tbody>${Object.entries(sw).map(([id, s]) => {
      const g = geo[id] || {};
      const note = [s.quar && "quarantined", s.failed && "failed", s.stuck && "jammed", s.pending && "awaiting check", s.cool > 0 && `cooldown ${fmt(s.cool)} s`, s.brain_changed && "moved by the Brain"].filter(Boolean).join(", ");
      return `<tr><td><b>${esc(id)}</b></td><td>${esc(g.kind === "feeder" ? `${g.from} feeder` : `${g.from} → ${g.to}`)}</td><td>${esc(s.state)}</td><td class="num">${s.flow == null ? "–" : fmt(s.flow) + " kW"}</td>
        <td>${s.trust === "trusted" ? `<span class="pill ok">trusted</span>` : `<span class="pill alert">${esc(s.trust)}</span>`}</td><td class="muted">${esc(note || "–")}</td></tr>`;
    }).join("")}</tbody>`;
    $("e-feed").innerHTML = feedList(filteredFeed(new Set(["energy"])).slice(-100));
  }

  // transport --------------------------------------------------------
  function mountTransport(body) {
    body.innerHTML = `
      <div class="figures" id="t-fig"></div>
      <div class="grid-2">
        <div class="stack">
          <section class="panel"><div class="panel-head"><h2>City traffic, live</h2><span class="spacer"></span><span class="sub" id="t-clock"></span></div>
            <div class="panel-body"><div class="map-wrap" style="height:520px"><canvas id="tr-map"></canvas></div>${MAP_LEGEND}</div></section>
          <section class="panel"><div class="panel-head"><h2>Signal learning: mean waiting time per training window</h2><span class="spacer"></span><span class="sub">Rolling mean over 10 windows</span></div>
            <div class="panel-body"><div class="series-legend"><span><i style="background:var(--transport)"></i>Mean wait, all vehicles</span><span><i style="background:var(--critical)"></i>Mean wait, emergency vehicles</span></div><div class="chart" id="t-learn"></div></div></section>
        </div>
        <div class="stack">
          <section class="panel" aria-labelledby="h-tb"><div class="panel-head"><h2 id="h-tb">Test Book scenarios</h2><span class="spacer"></span><span class="sub" id="tb-sum"></span></div>
            <p class="tb-intro">Each scenario drives the mock Twin and Guardian, checks what the Brain did, and writes a log in the logs folder. Follow it live in the decisions below.</p>
            <div class="tb-list" id="tb-list"><div class="feed-empty">Loading the Test Book…</div></div></section>
          <section class="panel"><div class="panel-head"><h2>Car parks</h2></div><div class="panel-body"><div class="lots" id="t-lots"></div></div></section>
          <section class="panel"><div class="panel-head"><h2>Transport decisions</h2></div><ul class="feed" id="t-feed"></ul>${controlsBlock("transport")}</section>
        </div>
      </div>`;
    wireControls(body);
    wireTestbook(body);
    loadTestbook();
    window.addEventListener("resize", onResize);
  }
  // transport Test Book ------------------------------------------------
  async function loadTestbook() {
    try { S.tb = await getJSON("/api/transport/testbook"); S.tbErr = null; }
    catch (e) { S.tbErr = e.message; }
    renderTestbook();
  }
  function renderTestbook() {
    const host = $("tb-list"); if (!host) return;
    const key = JSON.stringify([S.tb, S.tbErr, isOnline("transport")]);
    if (host._key === key) return;                          // unchanged: keep open details and focus
    host._key = key;
    if (!isOnline("transport")) { host.innerHTML = offline("transport"); $("tb-sum").textContent = ""; return; }
    const list = S.tb?.scenarios || [];
    if (!list.length) {
      $("tb-sum").textContent = "";
      host.innerHTML = `<div class="offline-note"><b>No Test Book found</b>The transport Brain reads its scenarios from brain\\axes\\transportation\\engine\\scenarios (catalog.json and run.py), next to its brain folder. Copy that folder there and restart the transport Brain.</div>`;
      return;
    }
    const running = S.tb.running || S.tb.starting, starting = !S.tb.running && S.tb.starting;
    const runs = list.filter(x => x.last), pass = runs.filter(x => x.last.pass).length;
    $("tb-sum").textContent = runs.length ? `${pass} of ${runs.length} passed on their last run` : "Not run yet";
    S.tbOpen = S.tbOpen || new Set();
    host.innerHTML = list.map(x => {
      const l = x.last, isRun = running === x.id;
      const res = isRun ? `<span class="pill watch"><span class="dot watch"></span>${starting ? "Preparing the city" : "Running"}</span>`
        : !l ? `<span class="pill offline">Not run</span>`
        : `<span class="pill ${l.pass ? "ok" : "critical"}"><span class="dot ${l.pass ? "ok" : "critical"}"></span>${l.pass ? "Pass" : "Fail"}</span>`;
      const checks = l?.checks || [];
      const ok = checks.filter(c => c.ok).length;
      const meta = [(x.layers || []).join(" + "), l ? `${ok} of ${checks.length} checks, ${hm(l.finished)}` : ""].filter(Boolean).join(". ");
      return `<div class="tb-row ${isRun ? "running" : ""}">
        <span class="tb-id">${esc(x.id)}</span>
        <div class="tb-main"><div class="tb-name">${esc(x.name)}</div><div class="tb-meta">${esc(meta)}</div>
          ${checks.length ? `<details data-tb="${esc(x.id)}" ${S.tbOpen.has(x.id) ? "open" : ""}><summary>Checks of the last run</summary><ul class="tb-checks">${checks.map(c =>
            `<li class="${c.ok ? "ok" : "bad"}"><span aria-hidden="true">${c.ok ? "✓" : "✗"}</span><span class="sr">${c.ok ? "passed" : "failed"}: </span>${esc(c.text)}</li>`).join("")}</ul>${l.log ? `<div class="tb-log">Log: logs\\${esc(l.log)}</div>` : ""}</details>` : ""}
        </div>
        ${res}
        <button class="btn ${isRun ? "" : "primary"}" type="button" data-tb-run="${esc(x.id)}" ${running ? "disabled" : ""}>${isRun ? (starting ? "Starting…" : "Running…") : "Run"}</button>
      </div>`;
    }).join("");
  }
  function wireTestbook(root) {
    root.addEventListener("toggle", e => {
      const d = e.target; if (!d.matches || !d.matches("details[data-tb]")) return;
      S.tbOpen = S.tbOpen || new Set();
      d.open ? S.tbOpen.add(d.dataset.tb) : S.tbOpen.delete(d.dataset.tb);
    }, true);
    root.addEventListener("click", async e => {
      const b = e.target.closest("button[data-tb-run]"); if (!b) return;
      b.disabled = true;
      try { await postJSON(`/api/transport/testbook/${b.dataset.tbRun}/run`, {}); toast(`Test Book ${b.dataset.tbRun} started: the city is prepared first, then the checks run`); }
      catch (err) { toast(`Test Book ${b.dataset.tbRun}: ${err.message.slice(0, 160)}`, true); b.disabled = false; }
      loadTestbook();
    });
  }

  function updateTransport() {
    if (!$("t-fig")) return;
    if (!isOnline("transport")) { $("t-lots").innerHTML = offline("transport"); return; }
    const f = S.overview?.axes?.transport?.figures || {}, st = S.tr?.state || {}, L = st.learning || {};
    $("t-fig").innerHTML = figure(f.vehicles, "vehicles on the roads") + figure(f.stopped, "standing still") +
      figure(`${fmt(f.mean_wait, 1)}<small>s</small>`, "mean wait") + figure(`${fmt(f.mean_speed, 1)}<small>m/s</small>`, "mean speed") +
      figure(f.emergency, "emergency vehicles") + figure(L.preemptions, "priority greens given") +
      figure(`${fmt(f.parking_free)}<small>/${fmt(f.parking_total)}</small>`, "parking spaces free");
    $("t-clock").textContent = `${st.clock || ""}, signals in ${L.mode || "–"} mode, episode ${fmt(L.episode)}`;
    drawMap($("tr-map"), { labels: true });
    const lots = st.lots || {}, names = Object.fromEntries((S.world?.lots || []).map(l => [l.id, l.name]));
    $("t-lots").innerHTML = Object.entries(lots).map(([id, l]) => {
      const used = l.total - l.free;
      return `<div class="lot ${l.free === 0 ? "full" : ""}"><span><b>${esc(id)}</b> <span class="muted">${esc(names[id] || "")}</span></span>
        <span class="track"><span class="used" style="display:block;width:${100 * used / Math.max(1, l.total)}%"></span></span><span class="n">${fmt(l.free)} free</span></div>`;
    }).join("");
    const h = S.tr?.training?.history || [];
    const roll = (k, n = 10) => h.map((r, i) => { const w = h.slice(Math.max(0, i - n + 1), i + 1).map(x => x[k]).filter(v => v != null); return [r.window, w.length ? w.reduce((a, b) => a + b, 0) / w.length : null]; });
    lineChart($("t-learn"), [
      { name: "All vehicles", color: "var(--transport)", points: roll("mean_wait") },
      { name: "Emergency", color: "var(--critical)", points: roll("emerg_wait") },
    ], { label: "Mean waiting time per training window, 10-window rolling mean", unit: "s", height: 220, xfmt: t => `window ${fmt(t)}`, digits: 1, right: 40, empty: "The first training window is still running." });
    $("t-feed").innerHTML = feedList(filteredFeed(new Set(["transport"])).slice(-100));
  }

  // demo controls (relayed by the gateway to the axis simulations) --------------
  function controlsBlock(axis) {
    const b = (ctl, label, body, cls, id) => `<button class="btn ${cls || ""}" type="button" data-ctl="${ctl}" ${id ? `data-id="${esc(id)}"` : ""} data-body='${esc(JSON.stringify(body || {}))}'>${esc(label)}</button>`;
    let rows = "";
    if (axis === "waste") rows = `
      <div class="ctl-row"><span class="lbl">Attacks and incidents</span>${b("waste_air.control", "Fake a full reading on b06", { action: "spoof", sensor_id: "b06", value: 98 }, "danger")}${b("waste_air.control", "Stop the fake", { action: "unspoof", sensor_id: "b06" })}${b("waste_air.control", "Real fast fill on b04", { action: "surge", sensor_id: "b04" })}</div>
      <div class="ctl-row"><span class="lbl">Partners</span>${b("waste_air.control", "Guardian down", { action: "guardian_down" }, "danger")}${b("waste_air.control", "Guardian back", { action: "guardian_up" })}${b("waste_air.control", "Twin refuses dispatches", { action: "twin_offline" }, "danger")}${b("waste_air.control", "Twin accepts again", { action: "twin_online" })}</div>`;
    if (axis === "air") rows = `
      <div class="ctl-row"><span class="lbl">Attacks</span>${b("waste_air.control", "Fake PM2.5 spike on AIR-05", { action: "air_spike", sensor_id: "AIR-05" }, "danger")}${b("waste_air.control", "Plant caps AIR-07", { action: "air_cap", sensor_id: "AIR-07" }, "danger")}${b("waste_air.control", "Stop the fakes", { action: "air_stop" })}</div>
      <div class="ctl-row"><span class="lbl">Real incident</span>${b("waste_air.control", "Industrial release in zone D", { action: "air_release", sensor_id: "D", value: 40 })}${b("waste_air.control", "Release over", { action: "air_release_stop" })}</div>`;
    if (axis === "energy") rows = `
      <div class="ctl-row"><span class="lbl">Test Book scenario</span><select class="input" id="e-scenario" aria-label="Energy scenario"><option>Loading…</option></select><button class="btn primary" type="button" id="e-start">Start scenario</button></div>
      <div class="ctl-row"><span class="lbl">Inject</span>${b("energy.inject", "Surge in Z4, +180 kW", { action: "ramp", args: { zone_id: "Z4", add_kw: 180, rise_s: 20 } })}${b("energy.inject", "Spoof the Z1 sensor", { action: "spoof", args: { sensor_id: "PL-Z1", value_kw: 900, duration_s: 30 } }, "danger")}${b("energy.inject", "Guardian down", { action: "guardian_mode", args: { mode: "silent" } }, "danger")}${b("energy.inject", "Guardian back", { action: "guardian_mode", args: { mode: "trusted" } })}</div>
      <div class="ctl-row"><span class="lbl">Simulation</span>${b("energy.control", "Pause", { paused: true })}${b("energy.control", "Resume", { paused: false })}${b("energy.control", "Speed ×1", { speed: 1 })}${b("energy.control", "Speed ×4", { speed: 4 })}${b("energy.control", "Speed ×10", { speed: 10 })}</div>`;
    if (axis === "transport") rows = `
      <div class="ctl-row"><span class="lbl">Tests</span>${b("transport.jam", "Start a traffic-jam test", { size: 300, seconds: 60 }, "danger")}${b("transport.scenario", "Duplicate RFID", {}, "", "duplicate")}${b("transport.scenario", "Wrong-space parking", {}, "", "wrongspace")}</div>
      <div class="ctl-row"><span class="lbl">Attacks</span>${b("transport.fake_sensor", "Lying sensor in P02", { lot_id: "P02", space: "A1", occupied: true, seconds: 25 }, "danger")}${b("transport.flood", "Sensor floods the network", { lot_id: "P05", space: "A2", per_second: 120, seconds: 6 }, "danger")}</div>
      <div class="ctl-row"><span class="lbl">Traffic level</span>${b("transport.controls", "Light, ×0.5", { traffic_level: 0.5 })}${b("transport.controls", "Normal, ×1", { traffic_level: 1 })}${b("transport.controls", "Heavy, ×1.8", { traffic_level: 1.8 })}</div>
      <div class="ctl-row"><span class="lbl">Simulation</span>${b("transport.controls", "Pause", { paused: true })}${b("transport.controls", "Resume", { paused: false })}</div>`;
    return `<details class="controls"><summary>Demo controls</summary><div class="ctl-grid">${rows}</div></details>`;
  }
  function wireControls(root) {
    root.addEventListener("click", async e => {
      const b = e.target.closest("button[data-ctl]");
      if (b) {
        b.disabled = true;
        try {
          await postJSON(`/api/control/${b.dataset.ctl}${b.dataset.id ? "/" + b.dataset.id : ""}`, JSON.parse(b.dataset.body || "{}"));
          toast(`${b.textContent}: sent`);
        } catch (err) { toast(`${b.textContent}: ${err.message.slice(0, 160)}`, true); }
        b.disabled = false; return;
      }
      if (e.target.id === "e-start") {
        const id = $("e-scenario").value;
        try { await postJSON(`/api/control/energy.scenario/${id}`, {}); toast(`Energy scenario ${id} started`); }
        catch (err) { toast(err.message.slice(0, 160), true); }
      }
    });
  }

  // ------------------------------------------------------------------ agents
  async function loadAgents(force) {
    if (S.agents && !force) return S.agents;
    try { S.agents = await getJSON("/api/agents"); } catch (e) { S.agents = S.agents || {}; }
    return S.agents;
  }
  function mountAgents() {
    $("title").textContent = "Agents";
    $("content").innerHTML = `
      <section class="situation"><span class="bar"></span><div><p>Three agents, ${"<span id='tool-count'>…</span>"} tools. Each keeps its own safety rules: no tool here can bypass a Guardian.</p></div></section>
      <div class="agent-cards" id="agent-cards"></div>
      <div id="runner"></div>`;
    loadAgents(true).then(a => {
      const n = Object.values(a).reduce((s, x) => s + (x.tools || []).length, 0);
      $("tool-count").textContent = n;
      $("agent-cards").innerHTML = Object.entries(a).map(([k, x]) => {
        const kinds = { read: 0, what_if: 0, act: 0 };
        (x.tools || []).forEach(t => kinds[t.kind] = (kinds[t.kind] || 0) + 1);
        return `<section class="panel agent-card"><div class="panel-head"><h2>${esc(AGENT_NAMES[k])}</h2><span class="spacer"></span>${pill(x.online ? "ok" : "offline")}</div>
          <div class="panel-body"><p>${esc(x.protocol)}</p><p>${kinds.read} read, ${kinds.what_if} what-if, ${kinds.act} act tools</p>${x.error ? `<p class="muted">${esc(x.error.slice(0, 160))}</p>` : ""}</div></section>`;
      }).join("");
      mountRunner($("runner"), S.toolSel.agent || "waste_air", null, true);
    });
  }

  function mountRunner(host, agent, axis, switchable) {
    host.innerHTML = `<div class="agents"><section class="panel"><div class="panel-head"><h2>Tools</h2><span class="spacer"></span>
      ${switchable ? `<select class="input" id="r-agent" aria-label="Agent">${Object.entries(AGENT_NAMES).map(([k, n]) => `<option value="${k}" ${k === agent ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>` : ""}</div>
      <div class="tool-list" id="r-tools"><div class="feed-empty">Loading tools…</div></div></section>
      <section class="panel" id="r-detail"><div class="feed-empty">Pick a tool to see what it does and run it.</div></section></div>`;
    S.toolSel.agent = agent;
    if (switchable) $("r-agent").addEventListener("change", e => { S.toolSel = { agent: e.target.value }; mountRunner(host, e.target.value, null, true); });
    loadAgents().then(a => {
      const x = a[agent] || { tools: [] };
      const groups = { read: "Read", what_if: "What-if", act: "Act on the city" };
      const relevant = t => !axis || agent !== "waste_air" ? true : axis === "air" ? !/bin|truck|route/.test(t.name) : !/air/.test(t.name);
      const tools = (x.tools || []).filter(relevant);
      $("r-tools").innerHTML = !tools.length ? `<div class="feed-empty">${esc(x.error ? "Agent offline: " + x.error.slice(0, 120) : "No tool.")}</div>` :
        Object.entries(groups).map(([k, label]) => {
          const list = tools.filter(t => t.kind === k); if (!list.length) return "";
          return `<div class="tool-group"><span>${label}</span><span>${list.length}</span></div>` + list.map(t =>
            `<button class="tool" type="button" role="option" data-tool="${esc(t.name)}" aria-selected="${S.toolSel.tool === t.name}"><span class="tn"><span>${esc(t.title || t.name)}</span></span></button>`).join("");
        }).join("");
      $("r-tools").onclick = e => {
        const b = e.target.closest("button[data-tool]"); if (!b) return;
        $("r-tools").querySelectorAll(".tool").forEach(x => x.setAttribute("aria-selected", x === b));
        S.toolSel.tool = b.dataset.tool;
        showTool(agent, tools.find(t => t.name === b.dataset.tool));
      };
      const pre = tools.find(t => t.name === S.toolSel.tool) || tools[0];
      if (pre) { S.toolSel.tool = pre.name; $("r-tools").querySelector(`[data-tool="${CSS.escape(pre.name)}"]`)?.setAttribute("aria-selected", "true"); showTool(agent, pre); }
    });
  }

  function fieldFor(name, spec, required) {
    const id = "f-" + name;
    const label = `<label for="${id}">${esc(spec.title || name)}${required ? "" : ' <span class="muted">(optional)</span>'}</label>`;
    const hint = spec.description ? `<span class="hint">${esc(spec.description)}</span>` : "";
    let input;
    const type = Array.isArray(spec.type) ? spec.type[0] : spec.type;
    if (spec.enum) input = `<select class="input" id="${id}" data-name="${esc(name)}" data-type="enum">${required ? "" : `<option value="">—</option>`}${spec.enum.map(v => `<option>${esc(v)}</option>`).join("")}</select>`;
    else if (type === "boolean") input = `<select class="input" id="${id}" data-name="${esc(name)}" data-type="boolean">${required ? "" : `<option value="">—</option>`}<option value="true">true</option><option value="false">false</option></select>`;
    else if (type === "number" || type === "integer") input = `<input class="input" id="${id}" type="number" step="${type === "integer" ? 1 : "any"}" data-name="${esc(name)}" data-type="${type}" ${spec.minimum != null ? `min="${spec.minimum}"` : ""} ${spec.maximum != null ? `max="${spec.maximum}"` : ""} placeholder="${spec.default != null ? esc(spec.default) : ""}">`;
    else if (type === "array" || type === "object" || spec.anyOf) input = `<textarea class="input" id="${id}" data-name="${esc(name)}" data-type="json" placeholder="${type === "array" ? "[ ]" : "{ }"}"></textarea>`;
    else input = `<input class="input" id="${id}" type="text" data-name="${esc(name)}" data-type="string" placeholder="${spec.default != null ? esc(spec.default) : ""}">`;
    return `<div class="field">${label}${input}${hint}</div>`;
  }

  function showTool(agent, t) {
    const el = $("r-detail"); if (!t) return;
    const props = t.schema?.properties || {}, req = new Set(t.schema?.required || []);
    const fields = Object.entries(props).map(([n, s]) => fieldFor(n, s, req.has(n))).join("");
    const kindWord = { read: "Reads only", what_if: "Computes only, changes nothing", act: "Changes the city" }[t.kind] || t.kind;
    el.innerHTML = `<div class="panel-head"><h2>${esc(t.title || t.name)}</h2><span class="spacer"></span><span class="kind ${esc(t.kind)}">${esc(kindWord)}</span></div>
      <div class="panel-body"><div class="form">
        <p style="margin:0;color:var(--text-2)">${esc(t.description)}</p>
        <code class="muted" style="font-size:12px">${esc(AGENT_NAMES[agent])} agent, tool ${esc(t.name)}</code>
        ${fields || `<p class="muted" style="margin:0">This tool takes no argument.</p>`}
        <div><button class="btn ${t.kind === "act" ? "danger" : "primary"}" type="button" id="r-run">${t.kind === "act" ? "Run, this changes the city" : "Run"}</button> <span class="muted" id="r-status"></span></div>
        <div id="r-out"></div></div></div>`;
    let armed = false;
    $("r-run").addEventListener("click", async () => {
      if (t.kind === "act" && !armed) { armed = true; $("r-run").textContent = "Confirm: run it now"; setTimeout(() => { armed = false; const b = $("r-run"); if (b) b.textContent = "Run, this changes the city"; }, 5000); return; }
      armed = false;
      const args = {};
      try {
        el.querySelectorAll("[data-name]").forEach(inp => {
          const v = inp.value.trim(); if (v === "") return;
          const ty = inp.dataset.type;
          args[inp.dataset.name] = ty === "integer" ? parseInt(v, 10) : ty === "number" ? parseFloat(v) : ty === "boolean" ? v === "true" : ty === "json" ? JSON.parse(v) : v;
        });
      } catch (err) { $("r-status").textContent = "An argument is not valid JSON."; return; }
      $("r-run").disabled = true; $("r-status").textContent = "Running…";
      try {
        const res = await postJSON(`/api/agents/${agent}/call`, { tool: t.name, arguments: args });
        $("r-status").textContent = `${res.ok ? "Done" : "Refused"} in ${fmt(res.ms)} ms`;
        const summary = res.summary || res.result?.summary;
        $("r-out").innerHTML = (summary ? `<div class="summary-line">${esc(summary)}</div>` : "") +
          (res.ok ? "" : `<div class="summary-line" style="border-color:var(--critical)">${esc(res.error?.code || "error")}: ${esc(res.error?.message || "")}</div>`) +
          `<pre class="result">${esc(JSON.stringify(res.ok ? res.result : res.error, null, 2))}</pre>`;
      } catch (err) { $("r-status").textContent = err.message.slice(0, 200); }
      const b = $("r-run"); if (b) { b.disabled = false; b.textContent = t.kind === "act" ? "Run, this changes the city" : "Run"; }
    });
  }

  // ------------------------------------------------------------------ decision log
  function mountLog() {
    $("title").textContent = "Decision log";
    $("content").innerHTML = `<section class="panel">
      <div class="panel-head" style="flex-wrap:wrap"><h2>Every decision and alert</h2><span class="spacer"></span>
        <div class="chips" id="log-chips"></div>
        <select class="input" id="log-sev" aria-label="Minimum severity"><option value="info">All severities</option><option value="watch">Watch and above</option><option value="alert">Attention and above</option><option value="critical">Critical only</option></select>
        <input class="input" id="log-q" type="search" placeholder="Search" aria-label="Search the log"></div>
      <ul class="feed tall" id="log-feed"></ul></section>`;
    $("log-chips").innerHTML = Object.entries(DOMAINS).map(([k, d]) => `<button class="chip" type="button" data-axis="${k}" aria-pressed="${S.feedFilter.has(k)}"><i style="background:${d.hue}"></i>${d.name}</button>`).join("");
    $("log-chips").addEventListener("click", e => { const b = e.target.closest("button[data-axis]"); if (!b) return; const k = b.dataset.axis; S.feedFilter.has(k) ? S.feedFilter.delete(k) : S.feedFilter.add(k); b.setAttribute("aria-pressed", S.feedFilter.has(k)); updateLog(); });
    $("log-sev").value = S.logSeverity; $("log-q").value = S.logSearch;
    $("log-sev").addEventListener("change", e => { S.logSeverity = e.target.value; updateLog(); });
    $("log-q").addEventListener("input", e => { S.logSearch = e.target.value; updateLog(); });
  }
  function updateLog() { if ($("log-feed")) $("log-feed").innerHTML = feedList(filteredFeed(S.feedFilter, S.logSeverity, S.logSearch).slice(-1000), "Nothing matches these filters."); }

  // ------------------------------------------------------------------ City Brain orchestrator: top bar, source badge, Twin city map, timeline
  // The city is the Triplet C Twin: 6 zones (zone-1 .. zone-6), 7 devices each, shown as a zone board.
  const CB_AXES = {
    emergency: { name: "Emergency", hue: "var(--emergency)" },
    transportation: { name: "Transportation", hue: "var(--transport)" },
    pollution: { name: "Pollution", hue: "var(--air)" },
    energy: { name: "Energy", hue: "var(--energy)" },
  };
  const GROUP_HUE = { system: "var(--text-2)" };          // Test Book group that is not an axis
  const FEED_EXTRA = { emergency: { name: "Emergency", hue: "var(--emergency)" } };
  const FAM_AXIS = { water_level: "emergency", emergency_call: "emergency", traffic_camera: "transportation",
                     air_quality: "pollution", power_load: "energy", seismic: "emergency", waste_bin: "pollution" };
  const CB_STATUS = { active: "Active", contained: "Contained", blocked: "Blocked", resolved: "Resolved" };
  const ZONE_IDS = ["zone-1", "zone-2", "zone-3", "zone-4", "zone-5", "zone-6"];
  S.cb = { view: null, map: null, tl: [], tlLast: 0, scen: null, trace: null };

  function cbSrcTag(src) { return src === "mock" ? '<span class="cb-src mock">MOCK</span>' : src === "live" ? '<span class="cb-src live">LIVE</span>' : ""; }

  // one Stop button for every kind of scenario (Brain Test Book, control-center, transport Test Book, energy)
  const RUN_KIND = { brain: "Brain", control_center: "Scenario", transport: "Transport", energy: "Energy" };
  function renderStop() {
    const btn = $("stopall"), info = $("runinfo"); if (!btn || btn.dataset.busy) return;
    const run = S.running || [];
    btn.disabled = !run.length; btn.classList.toggle("on", run.length > 0);
    btn.title = run.length ? "Stop every running scenario and put the city back" : "No scenario is running";
    info.innerHTML = run.length ? "<b>Running</b> " + run.map(r => esc(`${RUN_KIND[r.kind] || r.kind} ${r.id}${r.t != null ? ` · ${Math.round(r.t)} s` : ""}`)).join(", ") : "";
  }
  document.addEventListener("click", async e => {
    const btn = e.target.closest("#stopall"); if (!btn || btn.disabled) return;
    btn.disabled = true; btn.dataset.busy = "1"; btn.textContent = "Stopping…";
    try {
      const r = await postJSON("/api/scenarios/stop", {});
      if (!r.stopped.length && !r.errors.length) toast("No scenario was running");
      else toast((r.stopped.length ? "Stopped: " + r.stopped.join("; ") : "") + (r.errors.length ? ` Errors: ${r.errors.join("; ")}` : ""), !r.ok);
      S.running = []; S.cb.scen = null;
    } catch (err) { toast(`Stop failed: ${err.message.slice(0, 160)}`, true); }
    finally { delete btn.dataset.busy; btn.innerHTML = "&#9632; Stop scenario"; renderStop(); }
  });

  function renderBadge() {
    const el = $("srcbadge"); if (!el) return;
    const v = S.cb.view, st = v && v.status, online = v && v.link && v.link.online;
    let cls = "off", text = "Brain offline", tip = "The City Brain orchestrator (brain/run_brain.py) is not reachable.";
    if (online && st && st.source) {
      const up = st.twin && st.twin.connected;
      if (st.source === "live") { cls = up ? "live" : "down"; text = up ? "LIVE · Twin" : "LIVE · Twin unreachable"; }
      else { cls = "mock"; text = "MOCK data"; }
      tip = `Source: ${st.source} (configured ${st.configured_source}). Twin ${st.twin?.endpoint || ""}: ${up ? "connected" : (st.twin?.last_error || "not connected")}. `
        + `Guardian: ${st.guardian?.mode} ${st.guardian?.available ? "available" : "unavailable"}.` + (st.fallback_hint ? ` ${st.fallback_hint}` : "");
    }
    el.className = "srcbadge " + cls; el.textContent = text; el.title = tip;
  }

  function renderTop() {
    const host = $("cb-top"); if (!host) return;
    const top = S.cb.view?.top || {};
    const html = Object.entries(CB_AXES).map(([k, a]) => {
      const items = top[k] || [];
      const chips = items.length ? items.map(s => `<button type="button" class="cb-chip ${esc(s.status)} ${s.source === "mock" ? "is-mock" : ""}" data-sit="${esc(s.id)}"
          title="${esc(s.reason)}"><span class="dot ${s.severity === "critical" ? "critical" : s.severity === "alert" ? "alert" : s.severity === "watch" ? "watch" : "ok"}"></span>
          <span class="cb-chip-name">${esc(s.title)}</span><span class="cb-chip-meta">${esc(CB_STATUS[s.status] || s.status)} · ${esc(s.severity)}${s.source === "mock" ? " · mock" : ""}</span></button>`).join("")
        : `<span class="cb-none">Nothing to report</span>`;
      return `<div class="cb-col"><div class="cb-col-head"><span class="hue" style="background:${a.hue}"></span>${a.name}</div>${chips}</div>`;
    }).join("");
    if (host._html !== html) { host.innerHTML = html; host._html = html; }
  }
  document.addEventListener("click", e => {
    const b = e.target.closest && e.target.closest("[data-sit]"); if (!b) return;
    const id = b.dataset.sit, all = Object.values(S.cb.view?.top || {}).flat(), s = all.find(x => x.id === id);
    if (!s) return;
    S.cb.trace = s.trace_id;
    if (S.route.view !== "city") location.hash = "#/city"; else cbTimeline();
  });

  // -- zone board: every device of the 6 zones, its live value, the Twin's status and actuator state, and the
  //    open situations; colours follow the agents' own thresholds
  const ZB_TYPES = {
    traffic_camera: { name: "Traffic", unit: "veh/min", axis: "transportation", act: "signal_plan", lv: v => v > 140 ? 2 : v > 120 ? 1 : 0 },
    water_level: { name: "Water", unit: "m", axis: "emergency", act: "valve_position", lv: v => v > 8 ? 3 : v > 7 ? 2 : v > 6 ? 1 : 0 },
    power_load: { name: "Load", unit: "MW", axis: "energy", act: "grid_state", lv: v => v > 114 ? 3 : v > 108 ? 2 : v > 100 ? 1 : 0 },
    air_quality: { name: "AQI", unit: "", axis: "pollution", act: null, lv: v => v >= 200 ? 3 : v >= 150 ? 2 : v >= 100 ? 1 : 0 },
    emergency_call: { name: "Calls", unit: "/min", axis: "emergency", act: null, lv: v => v >= 12 ? 3 : v >= 6 ? 2 : v >= 4 ? 1 : 0 },
    seismic: { name: "Seismic", unit: "MMI", axis: "emergency", act: null, lv: v => v >= 6 ? 3 : v >= 5 ? 2 : v >= 4 ? 1 : 0 },
    waste_bin: { name: "Bin", unit: "%", axis: "pollution", act: null, lv: v => v >= 90 ? 3 : v >= 75 ? 2 : v >= 60 ? 1 : 0 },
  };
  const ZB_LVL = ["ok", "watch", "alert", "critical"];
  function zbLevel(d) {
    if (d.status && d.status !== "ok") return -1;
    const t = ZB_TYPES[d.family]; return t && d.value != null ? t.lv(Number(d.value)) : 0;
  }
  function zbDevice(d, blocked) {
    const t = ZB_TYPES[d.family] || { name: d.family, unit: d.unit || "" };
    const lv = zbLevel(d), act = t.act ? (d.actuator_state || {})[t.act] : null;
    const why = blocked[d.id];
    const st = d.status && d.status !== "ok" ? `<span class="zb-tag bad">${esc(d.status)}</span>` : why ? `<span class="zb-tag bad" title="${esc(why)}">not used</span>` : "";
    return `<div class="zb-dev ${lv < 0 ? "contained" : ZB_LVL[lv]}" title="${esc(why || d.id)}">
      <span class="zb-id">${esc(d.id)}</span><span class="zb-kind">${esc(t.name)}</span>
      <b class="num">${d.value == null ? "–" : fmt(Number(d.value))}</b><span class="zb-unit">${esc(t.unit)}</span>
      <span class="zb-act">${act && act !== "normal" && act !== "half" && act !== "grid_a" ? `<span class="zb-tag on">${esc(act)}</span>` : act ? `<span class="faint">${esc(act)}</span>` : ""}${st}</span></div>`;
  }
  function zbBoard(m, types) {
    if (!m || !m.zones) return `<div class="feed-empty">Waiting for the City Brain orchestrator (python brain/run_brain.py, port 8500)…</div>`;
    const blocked = m.blocked || {};
    return `<div class="zb-grid">${ZONE_IDS.map(z => {
      const zz = m.zones[z] || { devices: [], situations: [] };
      const devs = zz.devices.filter(d => !types || types.includes(d.family));
      const worst = Math.max(0, ...devs.map(zbLevel));
      const sits = (zz.situations || []).filter(s => !types || types.some(t => ZB_TYPES[t] && ZB_TYPES[t].axis === s.axis));
      return `<section class="zb-zone ${ZB_LVL[worst]}"><header><b>${esc(z)}</b><span>${esc(zz.name || "")}</span><span class="spacer"></span>
          ${zz.dispatches ? `<span class="zb-tag on" title="active dispatches">${zz.dispatches} dispatch${zz.dispatches > 1 ? "es" : ""}</span>` : ""}</header>
        ${sits.map(s => `<div class="zb-sit sev-${esc(s.severity)}"><span class="sev ${esc(s.severity)}"></span><b>${esc(s.title)}</b> <span class="faint">${esc(CB_STATUS[s.status] || s.status)}</span><div class="faint">${esc(s.reason)}</div></div>`).join("")}
        <div class="zb-devs">${devs.map(d => zbDevice(d, blocked)).join("") || '<span class="faint">no device of this kind</span>'}</div></section>`;
    }).join("")}</div>`;
  }
  function zbSummary(m) {
    if (!m || !m.zones) return "";
    const devs = m.devices || [];
    const contained = devs.filter(d => d.status && d.status !== "ok").length, hot = devs.filter(d => zbLevel(d) >= 2).length;
    return `<span>${esc((m.city || {}).sim_time || "")}</span><span>${devs.length} devices</span>
      <span class="${hot ? "warn" : ""}">${hot} above an alert threshold</span><span class="${contained ? "warn" : ""}">${contained} contained</span>
      <span>${(m.situations || []).length} open situation(s)</span>`;
  }

  const TL_KINDS = { event: "Reading", verdict: "Guardian", decision: "Decision", a2a: "A2A", conflict: "Conflict", ignored: "Ignored", action: "Action", feedback: "Twin" };
  // device codes in plain words (display only: the log keeps the exact ids)
  function tlHuman(text) {
    return String(text ?? "").replace(/\bset_signal_plan\b/g, "signal plan").replace(/\bswitch_grid\b/g, "grid")
      .replace(/\bset_valve\b/g, "valve").replace(/\bmedical_emergency\b/g, "medical emergency");
  }
  function tlSplit(summary) {                // "[axis] Title: reason" -> {title, reason}
    const s = String(summary || "").replace(/^\[[a-z]+\]\s*/, "");
    const k = s.indexOf(": ");
    return k > 0 ? { title: s.slice(0, k), reason: s.slice(k + 2) } : { title: s, reason: "" };
  }
  function tlCard(t, rs) {
    const dec = rs.find(r => r.kind === "decision");
    const axis = (dec && dec.axis) || (rs.find(r => r.axis) || {}).axis || "";
    const ax = CB_AXES[axis] || { name: axis || "City Brain", hue: "var(--muted)" };
    const acts = rs.filter(r => r.kind === "action"), feeds = rs.filter(r => r.kind === "feedback");
    const refused = rs.filter(r => r.kind === "ignored" || r.kind === "conflict");
    const failed = feeds.filter(f => /refused/i.test(f.summary));
    const first = acts[0] || rs.find(r => r.kind !== "event" && r.kind !== "verdict") || rs[0];
    const head = dec ? tlSplit(dec.summary)
      : first.kind === "a2a" ? { title: String(first.summary).replace(/^A2A\s*/, "").split(/ \(| because /)[0].replace(/_/g, " "), reason: "" }
      : tlSplit(first.summary);
    const noAction = dec && /no action needed|situation closed/.test(dec.summary) && !acts.length;
    let badge = noAction ? ["No action needed", "ok"] : acts.length ? [`${acts.length} command${acts.length > 1 ? "s" : ""} sent`, failed.length ? "alert" : "ok"]
      : refused.length ? ["Not sent", "alert"] : ["Noted", "muted"];
    if (failed.length) badge = [`${acts.length - failed.length}/${acts.length} done, ${failed.length} refused`, "alert"];
    const t0 = new Date(rs[0].ts).getTime();
    const rel = r => { const d = Math.round((new Date(r.ts).getTime() - t0) / 1000); return d > 0 ? `+${d} s` : ""; };
    const used = new Set();
    const lines = [];
    const ev = rs.find(r => r.kind === "event");
    if (ev) lines.push(["k-event", "Data", tlHuman(ev.summary.replace(/^Reading /, "")), rel(ev)]);
    for (const r of rs.filter(r => r.kind === "verdict")) {
      const bad = /untrusted|quarantined|suspect|no verdict/i.test(r.summary);
      lines.push([bad ? "k-ignored" : "k-verdict", "Guardian", bad ? tlHuman(r.summary.replace(/^Guardian:\s*/, "")) : "data trusted", rel(r)]);
      break;
    }
    if (dec && head.reason) lines.push(["k-decision", "Why", tlHuman(head.reason.replace(/ -> no action needed$/, "").replace(/ -> situation closed$/, " (situation closed)")), rel(dec)]);
    for (const r of rs) {
      if (r.kind === "action") {
        const m = String(r.summary).match(/^\[[a-z]+\]\s*[\w ]+:\s*(.*?)(?: because (.*))?$/);
        const what = m ? m[1] : r.summary, because = m && m[2] ? m[2] : "";
        const f = feeds.find(x => !used.has(x.seq) && x.seq > r.seq && what.split(" ").slice(0, 2).every(w => x.summary.includes(w)));
        if (f) used.add(f.seq);
        const ok = f ? !/refused/i.test(f.summary) : null;
        const answer = ok === null ? '<span class="tl-wait">waiting for the Twin</span>' : ok ? '<span class="tl-ok">✓ done</span>'
          : `<span class="tl-bad">✗ refused: ${esc(tlHuman(f.summary.replace(/^Twin refused [^:]*:\s*/, "")))}</span>`;
        lines.push(["k-action", "Command", `<b class="tl-what">${esc(tlHuman(what))}</b> ${answer}${because && !dec ? `<span class="tl-why">${esc(tlHuman(because))}</span>` : ""}`, rel(r), true]);
      } else if (r.kind === "a2a") {
        if (/ (working|submitted): /.test(r.summary)) continue;         // bookkeeping: accepted, in progress
        lines.push(["k-a2a", / (completed|rejected|failed|canceled): /.test(r.summary) ? "Answer" : "Asks", tlHuman(r.summary.replace(/^A2A\s*/, "")), rel(r)]);
      } else if (r.kind === "conflict") {
        lines.push(["k-conflict", "Conflict", tlHuman(r.summary), rel(r)]);
      } else if (r.kind === "ignored") {
        lines.push(["k-ignored", "Not sent", tlHuman(r.summary.replace(/^\[[a-z]+\]\s*/, "")), rel(r)]);
      } else if (r.kind === "feedback" && !used.has(r.seq) && !acts.length) {
        lines.push(["k-feedback", "Twin", tlHuman(r.summary), rel(r)]);
      }
    }
    const mock = rs.some(r => r.source === "mock");
    const vd = rs.find(r => r.kind === "verdict"), vbad = vd && /untrusted|quarantined|suspect|no verdict/i.test(vd.summary);
    const step = (label, st) => `<span class="tl-step ${st}">${label}</span>`;
    const chain = `<div class="tl-chain">${step("Reading", ev ? "done" : "skip")}<i>→</i>${step("Guardian", vd ? (vbad ? "bad" : "done") : "skip")}<i>→</i>${step("Decision", dec ? "done" : refused.length ? "bad" : "skip")}<i>→</i>${step("Action", acts.length ? "done" : refused.length ? "bad" : "skip")}<i>→</i>${step("Twin answer", feeds.length ? (failed.length ? "bad" : "done") : acts.length ? "wait" : "skip")}</div>`;
    return `<li class="cb-tl-trace ${t === S.cb.trace ? "on" : ""} ${mock ? "is-mock" : ""}" data-trace="${esc(t)}" style="--hue:${ax.hue}">
      <div class="cb-tl-head"><span class="tl-axis">${esc(ax.name)}</span><span class="tl-title">${esc(tlHuman(head.title))}</span>
        <span class="tl-badge ${badge[1]}">${esc(badge[0])}</span><span class="spacer"></span>${cbSrcTag(rs[0].source)}<time>${hms(rs[0].ts)}</time></div>
      ${chain}<ol>${lines.map(([k, label, text, when, raw]) => `<li class="${k}"><b>${label}</b><span class="tl-text">${raw ? text : esc(text)}</span>${when ? `<time>${when}</time>` : ""}</li>`).join("")}</ol>
      <div class="tl-id">decision id <code>${esc(t)}</code> · click to show it on the map</div></li>`;
  }
  function cbTimeline() {
    const host = $("cb-tl"); if (!host) return;
    const filt = $("cb-tl-filter");
    if (filt && !filt._wired) {
      filt._wired = true;
      filt.addEventListener("click", e => { const b = e.target.closest("[data-tlf]"); if (!b) return; S.cb.tlAll = b.dataset.tlf === "all";
        filt.querySelectorAll("[data-tlf]").forEach(x => x.setAttribute("aria-pressed", String((x.dataset.tlf === "all") === !!S.cb.tlAll))); cbTimeline(); });
    }
    const traces = new Map(), loose = [];
    for (const r of S.cb.tl) {
      if (r.trace_id && TL_KINDS[r.kind]) { if (!traces.has(r.trace_id)) traces.set(r.trace_id, []); traces.get(r.trace_id).push(r); }
      else if (r.kind === "system" || r.kind === "error") loose.push(r);
    }
    // routine camera checks (road_status with no collapse) are not alerts: they stay under "Everything"
    const important = rs => rs.some(r => ["action", "conflict", "ignored"].includes(r.kind) || ["alert", "critical"].includes(r.severity)
      || (r.kind === "a2a" && !/road_status/.test(r.summary)));
    let list = [...traces.entries()].filter(([, rs]) => rs.some(r => r.kind !== "event" && r.kind !== "verdict"))
      .filter(([, rs]) => S.cb.tlAll || important(rs))
      .map(([t, rs]) => ({ t, rs, last: rs[rs.length - 1].seq }));
    list = list.concat(loose.slice(-12).map(r => ({ t: null, rs: [r], last: r.seq }))).sort((a, b) => b.last - a.last).slice(0, 18);
    if (S.cb.trace && traces.has(S.cb.trace) && !list.some(x => x.t === S.cb.trace)) list.unshift({ t: S.cb.trace, rs: traces.get(S.cb.trace) });
    host.innerHTML = list.length ? list.map(({ t, rs }) => {
      if (!t) { const r = rs[0]; return `<li class="cb-tl-sys ${r.source === "mock" ? "is-mock" : ""}"><time>${hms(r.ts)}</time><span class="sev ${esc(r.severity)}"></span>${esc(tlHuman(r.summary))}</li>`; }
      return tlCard(t, rs);
    }).join("") : `<li class="feed-empty">${S.cb.tlAll ? "No decision yet. A calm city produces readings but no decision." : "No command or alert yet. Switch to “Everything” to see the routine checks too."}</li>`;
  }
  document.addEventListener("click", e => {
    const li = e.target.closest && e.target.closest("[data-trace]"); if (!li) return;
    S.cb.trace = li.dataset.trace;
    cbTimeline();
  });

  function cbScen() {
    const host = $("cb-scen"); if (!host) return;
    const sc = (S.cb.scen && S.cb.scen.scenarios) || [], run = S.cb.view?.running;
    const live = S.cb.view?.status?.source === "live";
    const btn = s => {
      const mine = run && run.id === s.id, busy = mine && (run.state === "running" || run.state === "starting");
      const ok = (s.modes || ["mock"]).includes(live ? "live" : "mock");
      return `<button type="button" class="scen-btn ${busy ? "running" : ""}" data-cbscen="${esc(s.id)}" ${ok ? "" : "disabled"} title="${esc(s.description)}">
        <span class="scen-top"><span class="scen-id">${esc(s.id)}</span><span class="scen-title">${esc(s.name)}</span></span>
        <span class="scen-watch">${esc((s.layers || []).join(" + "))}${(s.zones || []).length ? " · " + esc(s.zones.join(", ")) : ""}</span>
        <span class="scen-foot"><span>${mine ? esc(run.state === "running" ? `Running, ${run.t} of ${run.duration_s} s` : `Last run: ${(run.result || run.state || "").toUpperCase()} · logs/${run.log}`) : (ok ? `${s.duration_s} s` : "mock source only")}</span>${ok && !busy ? '<span class="scen-go">Run</span>' : ""}</span></button>`;
    };
    const byId = Object.fromEntries(sc.map(s => [s.id, s]));
    const groups = (S.cb.scen && S.cb.scen.groups) || [{ axis: "all", title: "Scenarios", scenarios: sc.map(s => s.id) }];
    const q = S.cb.queue;
    const runAll = g => {
      const n = g.scenarios.filter(id => byId[id] && (byId[id].modes || ["mock"]).includes(live ? "live" : "mock")).length;
      if (q && q.axis === g.axis) return `<button type="button" class="scen-axis-run on" data-cbaxis-stop="1">Running ${q.done + 1} of ${q.ids.length} · stop the series</button>`;
      return `<button type="button" class="scen-axis-run" data-cbaxis="${esc(g.axis)}" ${n && !q ? "" : "disabled"}>▶ Run all ${n} in a row</button>`;
    };
    const html = sc.length ? groups.map(g => `<div class="cb-book-col"><h3 style="--hue:${(CB_AXES[g.axis] || {}).hue || GROUP_HUE[g.axis] || "var(--muted)"}">${esc(g.title || g.axis)}</h3>${runAll(g)}
        ${g.scenarios.filter(id => byId[id]).map(id => btn(byId[id])).join("")}</div>`).join("")
      : `<div class="feed-empty">The City Brain is not reachable: start it with <code>python brain/run_brain.py</code>.</div>`;
    if (host._html !== html) { host.innerHTML = html; host._html = html; }
  }
  document.addEventListener("click", async e => {
    const b = e.target.closest && e.target.closest("[data-cbscen]"); if (!b || b.disabled) return;
    try {
      await postJSON(`/api/brain/scenarios/${b.dataset.cbscen}/run`, {});
      toast(`Brain scenario ${b.dataset.cbscen} started (log in logs/)`);
    }
    catch (err) { toast(`Could not start ${b.dataset.cbscen}: ${String(err.message).slice(0, 160)}`, true); }
  });

  // ------------------------------------------------------------------ city map (schematic): zones, devices, incidents,
  // commands and contained devices, live from /api/brain/map. Positions keep the zones' real relative places.
  const MAP_W = 1200, MAP_H = 600, ZW = 236, ZH = 124;
  const MAP_POS = { "zone-5": [470, 115], "zone-3": [790, 105], "zone-4": [180, 300], "zone-1": [480, 330],
                    "zone-2": [1025, 285], "zone-6": [760, 500] };
  const MAP_HUB = [770, 300];
  const MAP_ROADS = [["zone-4", "zone-5"], ["zone-4", "zone-1"], ["zone-5", "zone-1"], ["zone-5", "zone-3"], ["zone-3", "zone-2"],
                     ["zone-1", "zone-6"], ["zone-6", "zone-2"], ["zone-1", "zone-3"]];
  const SIT_LABEL = { flood: "flood", accident: "accident", fire: "fire", fire_queued: "fire, waiting for a crew", air: "air quality",
    overload: "grid overload", jam: "traffic jam", valve_fault: "valve fault", earthquake: "earthquake", tremor: "one station shaking",
    bins: "bins full", bin_full: "bin full", calls: "emergency calls", wave: "green wave", untrusted: "untrusted data" };
  const LVL_COL = ["var(--ok)", "var(--watch)", "var(--alert)", "var(--critical)"];
  function actLabel(a) {
    const t = a.target || {};
    return t.tool === "dispatch" ? `dispatch ${String(t.incident_type || "").replace(/_/g, " ")}` : `${t.device_id} → ${String(t.target_state || "").replace(/_/g, " ")}`;
  }
  function cityMap(m) {
    if (!m || !m.zones) return `<div class="feed-empty">Waiting for the City Brain orchestrator (python brain/run_brain.py, port 8500)…</div>`;
    const q = m.quarantined || {}, blocked = m.blocked || {};
    const now = Date.now();
    const recent = (m.actions || []).map(x => x.action).filter(a => a && a.ts && now - Date.parse(a.ts) < 30000).slice(-14);
    let g = `<defs><marker id="mp-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="var(--text-2)"/></marker></defs>`;
    g += `<rect x="0" y="0" width="${MAP_W}" height="${MAP_H}" rx="10" fill="var(--cb-ground)"/>`;
    for (const [a, b] of MAP_ROADS) {
      const [x1, y1] = MAP_POS[a], [x2, y2] = MAP_POS[b];
      g += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="var(--cb-road)" stroke-width="14" stroke-linecap="round"/>
            <line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="var(--cb-lane)" stroke-width="1.5" stroke-dasharray="8 8"/>`;
    }
    // commands of the last 30 s: an arrow from the Brain to the zone, fading with age
    const perZone = {};
    for (const a of recent) {
      const z = (a.target || {}).zone_id || (a.location || {}).zone || ("zone-" + String((a.target || {}).device_id || "z?")[1]);
      if (!MAP_POS[z]) continue;
      const age = (now - Date.parse(a.ts)) / 30000, op = Math.max(0.25, 1 - age);
      const k = perZone[z] = (perZone[z] || 0) + 1;
      if (k > 1) continue;
      const [x2, y2] = MAP_POS[z], [x1, y1] = MAP_HUB;
      const dx = x2 - x1, dy = y2 - y1, L = Math.hypot(dx, dy), ux = dx / L, uy = dy / L;
      const ex = x2 - ux * Math.min(ZW, ZH) * 0.55, ey = y2 - uy * Math.min(ZW, ZH) * 0.55;
      const col = (CB_AXES[a.agent] || {}).hue || "var(--text-2)";
      g += `<g opacity="${op.toFixed(2)}"><line x1="${x1 + ux * 40}" y1="${y1 + uy * 40}" x2="${ex}" y2="${ey}" stroke="${col}" stroke-width="3" marker-end="url(#mp-arrow)" class="mp-cmd"><title>${esc(a.agent)}: ${esc(actLabel(a))} because ${esc(a.reason)}</title></line></g>`;
    }
    // the Brain hub
    const [hx, hy] = MAP_HUB;
    g += `<g class="mp-hub"><circle cx="${hx}" cy="${hy}" r="38" fill="var(--raised)" stroke="var(--focus)" stroke-width="2"/>
          <text x="${hx}" y="${hy - 3}" text-anchor="middle" class="mp-hub-t">City</text><text x="${hx}" y="${hy + 13}" text-anchor="middle" class="mp-hub-t">Brain</text></g>`;
    for (const z of ZONE_IDS) {
      const zz = m.zones[z] || { devices: [], situations: [] }, [cx, cy] = MAP_POS[z];
      const x = cx - ZW / 2, y = cy - ZH / 2;
      const devs = zz.devices || [];
      const worst = Math.max(0, ...devs.map(zbLevel));
      const sits = (zz.situations || []).filter(s => s.status !== "resolved" && s.kind !== "wave" && s.kind !== "calls");
      const sitWorst = Math.max(-1, ...sits.map(s => sevRank[s.severity] ?? 0));
      const lvl = Math.max(worst, sitWorst);
      g += `<g class="mp-zone"><rect x="${x}" y="${y}" width="${ZW}" height="${ZH}" rx="10" fill="var(--panel)" stroke="${LVL_COL[lvl]}" stroke-width="${lvl >= 2 ? 3 : 1.5}"/>
        <text x="${x + 12}" y="${y + 20}" class="mp-zid">${esc(z)}</text><text x="${x + 70}" y="${y + 20}" class="mp-zname">${esc(zz.name || "")}</text>`;
      if (zz.dispatches) g += `<g><rect x="${x + ZW - 74}" y="${y + ZH + 6}" width="64" height="18" rx="9" fill="var(--emergency)"/><text x="${x + ZW - 42}" y="${y + ZH + 19}" text-anchor="middle" class="mp-badge">${zz.dispatches} unit${zz.dispatches > 1 ? "s" : ""} out</text></g>`;
      // devices: one chip each, coloured by level; contained ones greyed with a cross; quarantined ones outlined red
      const per = 5, cw = 42, ch = 34, gx = x + 10, gy = y + 32;
      devs.forEach((d, i) => {
        const cxx = gx + (i % per) * (cw + 3), cyy = gy + Math.floor(i / per) * (ch + 4);
        const lv = zbLevel(d), t = ZB_TYPES[d.family] || {}, act = t.act ? (d.actuator_state || {})[t.act] : null;
        const contained = (d.status && d.status !== "ok") || blocked[d.id];
        const quar = q[d.id] || d.status === "quarantined";
        const fill = contained ? "var(--sunken)" : lv > 0 ? `color-mix(in srgb, ${LVL_COL[lv]} 30%, var(--raised))` : "var(--raised)";
        const stroke = quar ? "var(--critical)" : contained ? "var(--muted)" : lv > 0 ? LVL_COL[lv] : "var(--line)";
        const abn = act && !["normal", "half", "grid_a"].includes(act);
        const tip = `${d.id} ${t.name || d.family}: ${d.value ?? "–"} ${t.unit || ""}${act ? " · " + act : ""}${contained ? " · " + (d.status !== "ok" ? d.status : "not used: " + blocked[d.id]) : ""}`;
        g += `<g><title>${esc(tip)}</title><rect x="${cxx}" y="${cyy}" width="${cw}" height="${ch}" rx="5" fill="${fill}" stroke="${stroke}" stroke-width="${quar ? 2 : 1}"/>
          <text x="${cxx + cw / 2}" y="${cyy + 13}" text-anchor="middle" class="mp-dk">${esc(String(d.id).split("-")[1])}</text>
          <text x="${cxx + cw / 2}" y="${cyy + 27}" text-anchor="middle" class="mp-dv">${d.value == null ? "–" : fmt(Number(d.value), Number(d.value) < 10 ? 1 : 0)}</text>
          ${abn ? `<circle cx="${cxx + cw - 5}" cy="${cyy + 5}" r="4" fill="var(--focus)"><title>${esc(act)}</title></circle>` : ""}
          ${contained ? `<line x1="${cxx + 4}" y1="${cyy + 4}" x2="${cxx + cw - 4}" y2="${cyy + ch - 4}" stroke="var(--muted)" stroke-width="1.5"/>` : ""}
          ${quar ? `<text x="${cxx + 6}" y="${cyy + 11}" class="mp-q">Q</text>` : ""}</g>`;
      });
      // incidents: pills under the zone
      sits.slice(0, 3).forEach((s, i) => {
        const label = `${SIT_LABEL[s.kind] || s.kind}${s.status === "contained" ? " · handled" : ""}`;
        const w = Math.min(ZW, 14 + label.length * 6.4), py = y + ZH + 6 + i * 21;
        const col = (CB_AXES[s.axis] || {}).hue || "var(--muted)";
        g += `<g class="mp-sit" data-sit="${esc(s.id)}"><title>${esc(s.title)}: ${esc(s.reason)}</title><rect x="${x}" y="${py}" width="${w}" height="18" rx="9" fill="${col}" opacity="${s.status === "contained" ? 0.55 : 0.95}"/>
          <text x="${x + 9}" y="${py + 13}" class="mp-sit-t">${esc(label)}</text></g>`;
      });
    }
    return `<svg class="city-map" viewBox="0 0 ${MAP_W} ${MAP_H + 70}" role="img" aria-label="City map: zones, devices, incidents and commands">${g}</svg>`;
  }

  // ------------------------------------------------------------------ grid city map: a 10 x 10 block city (rows A-J,
  // columns 1-10) with streets, districts and landmarks. The 6 mock zones own blocks of it; every mock device has a
  // fixed spot. Static layer drawn once, live layer redrawn from /api/brain/map. Fully offline (plain SVG).
  const GM = { O: 36, P: 100, S: 18 };
  GM.B = GM.P - GM.S; GM.W = GM.O * 2 + GM.P * 10;
  const GM_ROWS = "ABCDEFGHIJ";
  // zones as cell rectangles [col0, row0, col1, row1] (0-based, inclusive)
  const GM_ZONES = {
    "zone-4": { r: [0, 0, 1, 6], label: "WEST RESIDENTIAL HILLS", base: "res" },
    "zone-5": { r: [2, 0, 6, 2], label: "UNIVERSITY & MED", base: "res" },
    "zone-3": { r: [7, 0, 9, 2], label: "NORTH INDUSTRIAL PARK", base: "ind" },
    "zone-1": { r: [2, 3, 6, 6], label: "DOWNTOWN FINANCIAL", base: "com" },
    "zone-2": { r: [7, 3, 9, 9], label: "PORT & COASTAL HARBOR", base: "ware" },
    "zone-6": { r: [0, 7, 6, 9], label: "SOUTH LOGISTICS HUB", base: "ware" },
  };
  // landmark blocks: type, label, the units they send
  const GM_MARKS = {
    A3: ["school", "N. School"], B4: ["campus", "University"], B6: ["fire", "Fire St. 1"], C4: ["park"], C6: ["hospital", "Central Hospital"],
    A7: ["park"], A8: ["power", "N. Substation"], C10: ["park"],
    B1: ["park"], C2: ["police", "North Police"], F1: ["park"],
    E5: ["brain", "City Brain HQ"], E7: ["parking", "Parking"], G4: ["park"],
    F9: ["fire", "Fire St. 2"], G8: ["police", "South Police"], I9: ["port", "Container Port"], J9: ["port", "Container Port"],
    H2: ["power", "S. Substation"], H5: ["hospital", "South Medical"], J4: ["depot", "Waste Depot"], H1: ["ind"], I1: ["ind"], H7: ["park"],
  };
  const GM_WATER = ["D10", "E10", "F10", "G10", "H10", "I10", "J10"];   // the harbour, east of zone-2
  const GM_ICON = { fire: "🚒", hospital: "✚", police: "🚓", school: "🎓", campus: "🏛", power: "⚡", depot: "♻", brain: "◉", parking: "P", port: "⚓" };
  // device spots: a block ("E4") or a crossing ("+F4": the top-left corner of block F4)
  const GM_DEV = {
    "zone-1": { tc1: "+F4", tc2: "+F6", aq1: "D4", ec1: "E4", pl1: "D6", ss1: "G3", wl1: "G5", wl2: "G6", bn1: "F5", bn2: "E6" },
    "zone-2": { tc1: "+E9", tc2: "+H9", aq1: "D8", ec1: "G8", pl1: "E8", ss1: "I8", wl1: "H9", wl2: "J9", bn1: "F8", bn2: "J8" },
    "zone-3": { tc1: "+B9", tc2: "+C10", aq1: "A9", ec1: "C9", pl1: "A8", ss1: "B10", wl1: "C8", wl2: "C10", bn1: "A10", bn2: "B8" },
    "zone-4": { tc1: "+D2", tc2: "+F2", aq1: "A1", ec1: "C2", pl1: "E1", ss1: "E2", wl1: "G1", wl2: "B1", bn1: "D1", bn2: "F2" },
    "zone-5": { tc1: "+B5", tc2: "+C7", aq1: "A4", ec1: "C6", pl1: "A7", ss1: "B3", wl1: "C3", wl2: "A6", bn1: "B4", bn2: "C5" },
    "zone-6": { tc1: "+I3", tc2: "+I6", aq1: "H3", ec1: "H5", pl1: "H2", ss1: "J1", wl1: "I1", wl2: "I7", bn1: "J4", bn2: "J6" },
  };
  const GM_HSTREET = { 3: "NORTH ROAD", 5: "CENTRAL AVENUE", 7: "SOUTH ROAD" };
  const GM_VSTREET = { 2: "WEST STREET", 5: "MARKET STREET", 8: "EAST STREET" };
  const GM_UNIT = { fire: ["fire", "#e5484d", "fire crew"], fire_queued: ["fire", "#e5484d", "fire crew"], accident: ["hospital", "#f2f4f7", "ambulance"],
    calls: ["hospital", "#f2f4f7", "ambulance"], earthquake: ["fire", "#f59e0b", "rescue team"], flood: ["fire", "#f59e0b", "rescue team"],
    bins: ["depot", "#2fb7a3", "garbage truck"], bin_full: ["depot", "#2fb7a3", "garbage truck"] };
  const gmCell = id => ({ c: Number(id.slice(1)) - 1, r: GM_ROWS.indexOf(id[0]) });
  const gmBlock = (c, r) => [GM.O + c * GM.P + GM.S / 2, GM.O + r * GM.P + GM.S / 2];
  const gmCross = (c, r) => [GM.O + c * GM.P, GM.O + r * GM.P];
  function gmZoneOf(c, r) { for (const [z, v] of Object.entries(GM_ZONES)) { const [a, b, x, y] = v.r; if (c >= a && c <= x && r >= b && r <= y) return z; } return null; }
  function gmZoneBox(z) { const [a, b, x, y] = GM_ZONES[z].r; return [GM.O + a * GM.P + 4, GM.O + b * GM.P + 4, (x - a + 1) * GM.P - 8, (y - b + 1) * GM.P - 8]; }
  function gmZoneCenter(z) { const [x, y, w, h] = gmZoneBox(z); return [x + w / 2, y + h / 2]; }
  function gmDevPos(z, key) {
    const spot = (GM_DEV[z] || {})[key]; if (!spot) return null;
    if (spot[0] === "+") { const { c, r } = gmCell(spot.slice(1)); return { x: gmCross(c, r)[0], y: gmCross(c, r)[1], cross: true }; }
    const { c, r } = gmCell(spot), [x, y] = gmBlock(c, r);
    const off = { aq: [.2, .8], bn: [.8, .8], ec: [.2, .8], pl: [.2, .8], ss: [.8, .8], wl: [.8, .8] }[key.slice(0, 2)] || [.8, .8];
    if (GM_MARKS[spot] && !["park", "ind"].includes(GM_MARKS[spot][0])) return { x: x + 13, y: y + 13, cross: false, mark: true };   // keep the landmark's label readable
    return { x: x + GM.B * off[0], y: y + GM.B * off[1], cross: false };
  }
  // a small deterministic random so the city looks the same on every load
  function gmRand(seed) { let s = seed >>> 0; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

  function gmBlockSvg(type, x, y, label, rnd) {
    const B = GM.B; let g = "";
    const bg = { res: "var(--gm-res)", park: "var(--gm-park)", com: "var(--gm-com)", ind: "var(--gm-ind)", ware: "var(--gm-ware)", water: "var(--gm-water)" }[type] || "var(--gm-res)";
    g += `<rect x="${x}" y="${y}" width="${B}" height="${B}" rx="6" fill="${bg}" class="gm-blk"/>`;
    if (type === "res") {
      for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) if (rnd() > .18)
        g += `<rect x="${x + 9 + j * 23}" y="${y + 9 + i * 23}" width="${14 + rnd() * 5}" height="${12 + rnd() * 5}" rx="2" fill="var(--gm-house${(i + j) % 2})"/>`;
    } else if (type === "park") {
      for (let i = 0; i < 9; i++) g += `<circle cx="${x + 12 + rnd() * (B - 24)}" cy="${y + 12 + rnd() * (B - 24)}" r="${5 + rnd() * 6}" fill="var(--gm-tree)"/>`;
      g += `<path d="M${x + 6} ${y + B * .7} Q${x + B / 2} ${y + B * .4} ${x + B - 6} ${y + B * .62}" stroke="var(--gm-path)" stroke-width="3" fill="none"/>`;
    } else if (type === "com") {
      const n = rnd() > .5 ? 1 : 2;
      if (n === 1) g += `<rect x="${x + 12}" y="${y + 12}" width="${B - 24}" height="${B - 24}" rx="3" fill="var(--gm-tower)" stroke="var(--gm-tower-l)"/><rect x="${x + B / 2 - 5}" y="${y + B / 2 - 5}" width="10" height="10" fill="var(--gm-tower-l)"/>`;
      else g += `<rect x="${x + 9}" y="${y + 9}" width="${B / 2 - 13}" height="${B - 18}" rx="3" fill="var(--gm-tower)" stroke="var(--gm-tower-l)"/><rect x="${x + B / 2 + 4}" y="${y + 9}" width="${B / 2 - 13}" height="${B / 2 - 6}" rx="3" fill="var(--gm-tower)" stroke="var(--gm-tower-l)"/><rect x="${x + B / 2 + 4}" y="${y + B / 2 + 6}" width="${B / 2 - 13}" height="${B / 2 - 15}" rx="3" fill="var(--gm-tower)" stroke="var(--gm-tower-l)"/>`;
    } else if (type === "ind") {
      g += `<rect x="${x + 8}" y="${y + 10}" width="${B * .48}" height="${B * .36}" rx="2" fill="var(--gm-plant)"/><rect x="${x + 8}" y="${y + B * .56}" width="${B * .3}" height="${B * .34}" rx="2" fill="var(--gm-plant)"/>`;
      for (let i = 0; i < 3; i++) g += `<circle cx="${x + B * .78}" cy="${y + 16 + i * 24}" r="8" fill="none" stroke="var(--gm-tank)" stroke-width="3"/>`;
      g += `<rect x="${x + B * .5}" y="${y + B * .6}" width="5" height="${B * .3}" fill="var(--gm-tank)"/>`;
    } else if (type === "ware") {
      for (let i = 0; i < 3; i++) g += `<rect x="${x + 9}" y="${y + 9 + i * 22}" width="${B - 18}" height="16" rx="2" fill="var(--gm-shed)"/><line x1="${x + 14}" y1="${y + 17 + i * 22}" x2="${x + B - 14}" y2="${y + 17 + i * 22}" stroke="var(--gm-shed-l)" stroke-dasharray="3 4"/>`;
    } else if (type === "water") {
      for (let i = 0; i < 4; i++) g += `<path d="M${x + 8} ${y + 16 + i * 18} q8 -5 16 0 t16 0 t16 0 t16 0" stroke="var(--gm-wave)" fill="none" stroke-width="1.5"/>`;
    }
    return g;
  }
  function gmMarkSvg(kind, x, y, label) {
    const B = GM.B; let g = "";
    const fill = { fire: "#b8322f", hospital: "#e9edf2", police: "#2f6fe0", school: "#6d8f2e", campus: "#5d6b8a", power: "#5b4a9e", depot: "#1f7f73", brain: "#16283f", parking: "#3a4556", port: "#2a5d82" }[kind];
    if (kind === "park") return gmBlockSvg("park", x, y, "", gmRand(x * 7 + y));
    if (kind === "ind") return gmBlockSvg("ind", x, y, "", gmRand(x * 3 + y));
    g += `<rect x="${x}" y="${y}" width="${B}" height="${B}" rx="6" fill="var(--gm-res)" class="gm-blk"/>`;
    if (kind === "hospital") g += `<path d="M${x + 30} ${y + 12}h22v18h18v22h-18v18h-22v-18h-18v-22h18z" fill="${fill}"/><path d="M${x + 37} ${y + 30}h8v6h6v8h-6v6h-8v-6h-6v-8h6z" fill="#e5484d"/>`;
    else if (kind === "port") { g += `<rect x="${x + 6}" y="${y + 8}" width="${B - 12}" height="${B - 30}" rx="2" fill="${fill}"/>`;
      for (let i = 0; i < 3; i++) for (let j = 0; j < 4; j++) g += `<rect x="${x + 11 + j * 16}" y="${y + 13 + i * 12}" width="13" height="8" fill="${["#c0583b", "#3d7cc9", "#d9a53a", "#4c9a6a"][(i + j) % 4]}"/>`;
      g += `<path d="M${x + 12} ${y + B - 8} v-16 h40 M${x + 22} ${y + B - 24} l-8 -6" stroke="#d9a53a" stroke-width="3" fill="none"/>`; }
    else if (kind === "brain") g += `<rect x="${x + 10}" y="${y + 10}" width="${B - 20}" height="${B - 26}" rx="6" fill="${fill}" stroke="var(--focus)" stroke-width="2"/>`;
    else g += `<rect x="${x + 10}" y="${y + 10}" width="${B - 20}" height="${B - 28}" rx="4" fill="${fill}"/>`;
    if (kind === "school" || kind === "campus") g += `<path d="M${x + 14} ${y + 14}h22v26h-22z" fill="var(--gm-res)" opacity=".35"/><rect x="${x + 42}" y="${y + 18}" width="26" height="30" fill="#7fb24a" opacity=".55"/>`;
    if (kind === "power") for (let i = 0; i < 3; i++) g += `<rect x="${x + 18 + i * 17}" y="${y + 22}" width="12" height="18" fill="#9d8be0"/>`;
    if (kind === "parking") for (let i = 0; i < 6; i++) g += `<line x1="${x + 18 + i * 9}" y1="${y + 14}" x2="${x + 18 + i * 9}" y2="${y + 26}" stroke="#8a96a8"/>`;
    const t = { fire: "FIRE", police: "POLICE", depot: "", brain: "CITY BRAIN", parking: "P", power: "", school: "", campus: "", hospital: "", port: "" }[kind];
    if (t) g += `<text x="${x + B / 2}" y="${y + (kind === "parking" ? 50 : 44)}" text-anchor="middle" class="gm-mark-t" ${kind === "parking" ? 'style="font-size:20px"' : ""}>${t}</text>`;
    if (GM_ICON[kind]) g += `<circle cx="${x + B - 8}" cy="${y + 8}" r="10" fill="var(--gm-badge)" stroke="var(--gm-badge-l)"/><text x="${x + B - 8}" y="${y + 12}" text-anchor="middle" class="gm-ico">${GM_ICON[kind]}</text>`;
    if (label) g += `<rect x="${x + 6}" y="${y + B - 17}" width="${B - 12}" height="14" rx="3" fill="var(--gm-label)"/><text x="${x + B / 2}" y="${y + B - 7}" text-anchor="middle" class="gm-lbl">${esc(label)}</text>`;
    return g;
  }
  function gmStreetPath(i, horiz) {
    const a = GM.O + i * GM.P, e = GM.O + GM.P * 10;
    return horiz ? `M${GM.O} ${a} H${e}` : `M${a} ${GM.O} V${e}`;
  }
  function gmStatic() {
    const { O, P, S, W } = GM, rnd = gmRand(14);
    let g = `<rect x="0" y="0" width="${W}" height="${W}" fill="var(--gm-ground)"/>`;
    g += `<rect x="${O - S / 2}" y="${O - S / 2}" width="${P * 10 + S}" height="${P * 10 + S}" rx="8" fill="var(--gm-road)"/>`;
    // the harbour: a sea band under the east column of zone-2
    g += `<rect x="${O + 9 * P}" y="${O + 3 * P}" width="${P + S / 2}" height="${P * 7 + S / 2}" fill="var(--gm-water)"/>`;
    for (let i = 0; i <= 10; i++) for (const h of [true, false]) {
      const main = (h ? GM_HSTREET : GM_VSTREET)[i];
      g += `<path d="${gmStreetPath(i, h)}" stroke="var(--gm-lane)" stroke-width="${main ? 1.4 : .8}" stroke-dasharray="${main ? "10 8" : "4 9"}"/>`;
    }
    for (let r = 0; r < 10; r++) for (let c = 0; c < 10; c++) {
      const id = GM_ROWS[r] + (c + 1), [x, y] = gmBlock(c, r);
      if (GM_WATER.includes(id)) { g += gmBlockSvg("water", x, y, "", rnd); continue; }
      const mk = GM_MARKS[id];
      if (mk) { g += gmMarkSvg(mk[0], x, y, mk[1]); continue; }
      const z = gmZoneOf(c, r), base = (GM_ZONES[z] || {}).base || "res";
      const t = base === "res" && rnd() < .12 ? "park" : base === "com" && rnd() < .1 ? "res" : base;
      g += gmBlockSvg(t, x, y, "", rnd);
    }
    // crossings: zebra marks on the main streets
    for (const i of Object.keys(GM_HSTREET)) for (const j of Object.keys(GM_VSTREET)) {
      const [x, y] = gmCross(Number(j), Number(i));
      g += `<rect x="${x - 8}" y="${y - 8}" width="16" height="16" fill="none" stroke="var(--gm-zebra)" stroke-dasharray="2 2"/>`;
    }
    // district names and street names
    for (const [z, v] of Object.entries(GM_ZONES)) {
      const [cx, cy] = gmZoneCenter(z), [, , w] = gmZoneBox(z);
      g += `<text x="${cx}" y="${cy + 6}" text-anchor="middle" class="gm-district" style="font-size:${Math.min(26, w / v.label.length * 1.6)}px">${v.label}</text>`;
    }
    for (const [i, n] of Object.entries(GM_HSTREET)) for (const c of [1.5, 8.5]) g += `<text x="${O + c * P}" y="${O + i * P + 4}" text-anchor="middle" class="gm-street">${n}</text>`;
    for (const [i, n] of Object.entries(GM_VSTREET)) for (const r of [1.5, 8.5]) g += `<text x="${O + i * P + 4}" y="${O + r * P}" text-anchor="middle" class="gm-street" transform="rotate(90 ${O + i * P + 4} ${O + r * P})">${n}</text>`;
    // column and row labels
    for (let i = 0; i < 10; i++) {
      g += `<text x="${O + i * P + P / 2}" y="${O - 16}" text-anchor="middle" class="gm-axis">${i + 1}</text><text x="${O + i * P + P / 2}" y="${O + 10 * P + 26}" text-anchor="middle" class="gm-axis">${i + 1}</text>`;
      g += `<text x="${O - 22}" y="${O + i * P + P / 2 + 4}" text-anchor="middle" class="gm-axis">${GM_ROWS[i]}</text><text x="${O + 10 * P + 22}" y="${O + i * P + P / 2 + 4}" text-anchor="middle" class="gm-axis">${GM_ROWS[i]}</text>`;
    }
    // background traffic: cars driving along the streets (none when the user asks for reduced motion)
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
      for (let k = 0; k < 26; k++) {
        const h = k % 2 === 0, i = 1 + Math.floor(rnd() * 9), back = rnd() > .5, lane = back ? -4 : 4;
        const a = GM.O + i * GM.P + lane, s = GM.O, e = GM.O + GM.P * 10;
        const d = h ? `M${back ? e : s} ${a} H${back ? s : e}` : `M${a} ${back ? e : s} V${back ? s : e}`;
        const col = ["#d9dee7", "#e0b341", "#6aa6e8", "#cf5f5f", "#9aa5b4"][k % 5];
        g += `<rect x="-4" y="-2.5" width="8" height="5" rx="1.5" fill="${col}" class="gm-car"><animateMotion dur="${18 + rnd() * 22}s" begin="-${rnd() * 30}s" repeatCount="indefinite" rotate="auto" path="${d}"/></rect>`;
      }
    }
    return g;
  }

  // the live layer: zone borders, road states, incidents, devices, the Brain's commands
  const GM_ROAD = { green_wave: "var(--ok)", all_red: "var(--critical)", red_restriction: "var(--alert)" };
  function gmLive(m) {
    if (!m || !m.zones) return "";
    const q = m.quarantined || {}, blocked = m.blocked || {}, now = Date.now();
    const pos = {};
    let roads = "", zones = "", sits = "", devs = "", cmds = "";
    for (const z of ZONE_IDS) {
      const zz = m.zones[z] || { devices: [], situations: [] };
      const open = (zz.situations || []).filter(s => s.status !== "resolved" && s.kind !== "wave" && s.kind !== "calls");
      const worst = Math.max(0, ...(zz.devices || []).map(zbLevel), ...open.map(s => sevRank[s.severity] ?? 0));
      const [x, y, w, h] = gmZoneBox(z);
      zones += `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="10" fill="${worst >= 2 ? `color-mix(in srgb, ${LVL_COL[worst]} 9%, transparent)` : "none"}" stroke="${worst ? LVL_COL[worst] : "var(--gm-zone)"}" stroke-width="${worst >= 2 ? 3 : 1.6}" stroke-dasharray="${worst >= 2 ? "none" : "7 6"}" class="${worst >= 3 ? "gm-hot" : ""}"/>`;
      const tag = `${z} · ${zz.name || ""}`, tw = 14 + tag.length * 6.6;
      zones += `<g><title>${esc(z)} ${esc(zz.name || "")}: ${open.length} open situation(s)${zz.dispatches ? `, ${zz.dispatches} unit(s) out` : ""}</title><rect x="${x + 6}" y="${y - 10}" width="${tw}" height="20" rx="10" fill="${worst ? LVL_COL[worst] : "var(--gm-tag)"}"/>
        <text x="${x + 13}" y="${y + 4}" class="gm-tag-t ${worst ? "on" : ""}">${esc(tag)}</text></g>`;
      for (const d of zz.devices || []) {
        const key = String(d.id).split("-")[1], p = gmDevPos(z, key); if (!p) continue;
        pos[d.id] = p;
        const t = ZB_TYPES[d.family] || {}, lv = zbLevel(d), act = t.act ? (d.actuator_state || {})[t.act] : null;
        const contained = (d.status && d.status !== "ok") || blocked[d.id], quar = q[d.id] || d.status === "quarantined";
        const abn = act && !["normal", "half", "grid_a"].includes(act);
        const tip = `${d.id} ${t.name || d.family}: ${d.value ?? "–"} ${t.unit || ""}${act ? " · " + act : ""}${contained ? " · " + (d.status && d.status !== "ok" ? d.status : "not used: " + blocked[d.id]) : ""}${quar ? " · quarantined by the Guardian" : ""}`;
        if (d.family === "traffic_camera") {
          const rc = GM_ROAD[act];
          if (rc) { // the four street pieces around the crossing take the state of the signal
            const P2 = GM.P / 2;
            roads += `<path d="M${p.x - P2} ${p.y} H${p.x + P2} M${p.x} ${p.y - P2} V${p.y + P2}" stroke="${rc}" stroke-width="10" stroke-linecap="round" opacity=".55" class="${act === "green_wave" ? "gm-flow" : ""}"><title>${esc(d.id)}: ${esc(act.replace(/_/g, " "))}</title></path>`;
          }
          const lamp = act === "green_wave" ? ["#3a3f48", "#3a3f48", "#34c759"] : act === "all_red" ? ["#ff453a", "#3a3f48", "#3a3f48"] : act === "red_restriction" ? ["#ff453a", "#ffb020", "#3a3f48"] : ["#3a3f48", "#3a3f48", "#34c759"];
          devs += `<g class="gm-dev"><title>${esc(tip)}</title><rect x="${p.x - 7}" y="${p.y - 17}" width="14" height="34" rx="4" fill="#111821" stroke="${quar ? "var(--critical)" : contained ? "var(--muted)" : lv ? LVL_COL[lv] : "#5b6779"}" stroke-width="${quar || lv ? 2.2 : 1}"/>
            ${lamp.map((c, i) => `<circle cx="${p.x}" cy="${p.y - 10 + i * 10}" r="3.6" fill="${contained ? "#3a3f48" : c}"/>`).join("")}
            <rect x="${p.x + 9}" y="${p.y - 22}" width="${10 + key.length * 6}" height="13" rx="3" fill="var(--gm-label)"/><text x="${p.x + 14}" y="${p.y - 12}" class="gm-dk">${esc(d.id)}</text>
            ${quar ? `<text x="${p.x - 18}" y="${p.y - 12}" class="gm-q">Q</text>` : ""}${contained ? `<line x1="${p.x - 9}" y1="${p.y - 19}" x2="${p.x + 9}" y2="${p.y + 19}" stroke="var(--muted)" stroke-width="2"/>` : ""}</g>`;
          continue;
        }
        const glyph = { water_level: "W", power_load: "⚡", air_quality: "A", emergency_call: "☎", seismic: "S", waste_bin: "B" }[d.family] || "?";
        const fill = contained ? "var(--sunken)" : lv > 0 ? LVL_COL[lv] : "var(--ok)";
        devs += `<g class="gm-dev"><title>${esc(tip)}</title>
          ${lv >= 2 && !contained ? `<circle cx="${p.x}" cy="${p.y}" r="13" fill="none" stroke="${LVL_COL[lv]}" class="gm-ring"/>` : ""}
          <circle cx="${p.x}" cy="${p.y}" r="9.5" fill="${fill}" stroke="${quar ? "var(--critical)" : "var(--gm-dev-l)"}" stroke-width="${quar ? 3 : 1.5}"/>
          <text x="${p.x}" y="${p.y + 3.6}" text-anchor="middle" class="gm-glyph">${glyph}</text>
          <text x="${p.mark ? p.x + 13 : p.x}" y="${p.mark ? p.y + 4 : p.y + 22}" text-anchor="${p.mark ? "start" : "middle"}" class="gm-dv">${d.value == null ? "" : fmt(Number(d.value), Number(d.value) < 10 ? 1 : 0)}</text>
          ${abn ? `<circle cx="${p.x + 8}" cy="${p.y - 8}" r="4" fill="var(--focus)" stroke="#fff" stroke-width="1"><title>${esc(act)}</title></circle>` : ""}
          ${quar ? `<text x="${p.x - 19}" y="${p.y - 6}" class="gm-q">Q</text>` : ""}
          ${contained ? `<line x1="${p.x - 9}" y1="${p.y - 9}" x2="${p.x + 9}" y2="${p.y + 9}" stroke="var(--muted)" stroke-width="2"/>` : ""}</g>`;
      }
      // incidents: a pulsing ring at the device that raised it (or the zone centre) and a pill
      open.slice(0, 3).forEach((s, i) => {
        const near = { air: "aq1", fire: "aq1", fire_queued: "aq1", flood: "wl1", valve_fault: "wl1", overload: "pl1", accident: "ec1", calls: "ec1",
          jam: "tc1", wave: "tc1", earthquake: "ss1", tremor: "ss1", bins: "bn1", bin_full: "bn1" }[s.kind];
        const src = pos[s.source] || pos[`z${z.slice(-1)}-${near}`] || (() => { const [cx, cy] = gmZoneCenter(z); return { x: cx, y: cy }; })();
        const col = (CB_AXES[s.axis] || {}).hue || "var(--muted)";
        const label = `${SIT_LABEL[s.kind] || s.kind}${s.status === "contained" ? " · handled" : ""}`, w2 = 16 + label.length * 6.6;
        const [zx, zy, zw, zh] = gmZoneBox(z), px = zx + zw - w2 - 8, py = zy + zh - 26 - i * 23;
        sits += `<g class="mp-sit" data-sit="${esc(s.id)}"><title>${esc(s.title)}: ${esc(s.reason)}</title>
          ${s.status === "contained" ? "" : `<circle cx="${src.x}" cy="${src.y}" r="22" fill="none" stroke="${col}" stroke-width="3" class="gm-inc"/>`}
          <rect x="${px}" y="${py}" width="${w2}" height="19" rx="9.5" fill="${col}" opacity="${s.status === "contained" ? 0.6 : 0.96}"/><text x="${px + 9}" y="${py + 13.5}" class="gm-sit-t">${esc(label)}</text></g>`;
      });
    }
    // the Brain's commands of the last 30 s: an arc from City Brain HQ to the device (or the zone for a dispatch)
    const hub = (() => { const { c, r } = gmCell("E5"), [x, y] = gmBlock(c, r); return [x + GM.B / 2, y + GM.B / 2 - 6]; })();
    const seen = new Set();
    for (const a of (m.actions || []).map(x => x.action).filter(a => a && a.ts && now - Date.parse(a.ts) < 30000).slice(-16)) {
      const t = a.target || {}, z = t.zone_id || (a.location || {}).zone || ("zone-" + String(t.device_id || "z?")[1]);
      const tgt = pos[t.device_id] || (GM_ZONES[z] ? (() => { const [cx, cy] = gmZoneCenter(z); return { x: cx, y: cy }; })() : null);
      const k = t.device_id || z; if (!tgt || seen.has(k)) continue; seen.add(k);
      const op = Math.max(0.3, 1 - (now - Date.parse(a.ts)) / 30000), col = (CB_AXES[a.agent] || {}).hue || "var(--text-2)";
      const [x1, y1] = hub, mx = (x1 + tgt.x) / 2, my = (y1 + tgt.y) / 2 - Math.max(40, Math.hypot(tgt.x - x1, tgt.y - y1) * .25);
      cmds += `<g opacity="${op.toFixed(2)}"><title>${esc(a.agent)}: ${esc(actLabel(a))} because ${esc(a.reason)}</title>
        <path d="M${x1} ${y1} Q${mx} ${my} ${tgt.x} ${tgt.y}" fill="none" stroke="${col}" stroke-width="3" stroke-dasharray="8 6" marker-end="url(#gm-arrow)" class="gm-cmd"/></g>`;
    }
    return `<g class="gm-roads">${roads}</g><g>${zones}</g><g>${cmds}</g><g>${devs}</g><g>${sits}</g>`;
  }
  // ------------------------------------------------------------------ what is really happening in the city, drawn
  // where it happens: the events the running scenario put on the city (fire, flood, crash, quake, overload, bins,
  // rush hour, tampered devices), traffic that follows the cameras, and units that drive the streets to the spot.
  // Intensity follows the sensors (water level, AQI, flow, load); an event fades when the Brain's situation is over.
  const FX_SIT = { traffic_accident: ["accident"], fire: ["fire", "fire_queued"], rain_storm: ["flood"], grid_overload: ["overload"],
    air_hazard: ["air"], earthquake: ["earthquake", "tremor"], bin_fill: ["bins", "bin_full"], rush_hour: ["jam"] };
  const FX_SPOT = { traffic_accident: "tc1", fire: "aq1", rain_storm: "wl1", grid_overload: "pl1", air_hazard: "aq1", earthquake: "ss1", bin_fill: "bn1", rush_hour: "tc1" };
  function gmSpot(z, key) {            // the centre of a device's block, or its crossing
    const spot = (GM_DEV[z] || {})[key]; if (!spot) { const [x, y] = gmZoneCenter(z); return { x, y, cross: false }; }
    if (spot[0] === "+") { const { c, r } = gmCell(spot.slice(1)), [x, y] = gmCross(c, r); return { x, y, cross: true }; }
    const { c, r } = gmCell(spot), [x, y] = gmBlock(c, r); return { x: x + GM.B / 2, y: y + GM.B / 2, cross: false };
  }
  const gmVal = (m, id) => { for (const z of ZONE_IDS) for (const d of ((m.zones[z] || {}).devices || [])) if (d.id === id) return d; return null; };
  // the events on the city now: from the running scenario's steps, ended once the Brain closed the matching situation
  function gmEvents(m, st) {
    if (!m || !m.zones || !st || !st.running || !(st.running.state === "running" || st.running.state === "starting")) return [];
    const t = Number(st.running.t) || 0, out = [];
    (st.steps || []).forEach((s, i) => {
      if ((s.at || 0) > t) return;
      if (s.do === "inject_event") {
        const z = s.zone_id; if (!GM_ZONES[z]) return;
        if (t > (s.at || 0) + (Number(s.duration_s) || 900)) return;
        const sits = ((m.zones[z] || {}).situations || []).filter(x => (FX_SIT[s.type] || []).includes(x.kind));
        const over = sits.length && sits.every(x => x.status === "resolved") && Date.parse(sits[0].updated || 0) > 0;
        const handled = sits.some(x => x.status === "contained");
        const key = s.device_id ? String(s.device_id).split("-")[1] : FX_SPOT[s.type];
        out.push({ i, type: s.type, z, dev: s.device_id || `z${z.slice(-1)}-${key}`, key, spot: gmSpot(z, key), over, handled, intensity: Number(s.intensity) || 1 });
      } else if (s.do === "inject_attack" && s.target_device_id) {
        const z = "zone-" + String(s.target_device_id)[1], key = String(s.target_device_id).split("-")[1];
        if (GM_ZONES[z]) out.push({ i, type: "attack", cap: s.capability, z, dev: s.target_device_id, key, spot: gmSpot(z, key) });
      }
    });
    return out;
  }
  const r1 = (a, b) => (a + b * 7919) % 97 / 97;   // stable pseudo random from two ints
  function fxFire(e, m) {
    const { x, y } = e.spot, aq = Number((gmVal(m, `z${e.z.slice(-1)}-aq1`) || {}).value) || 120;
    const k = e.over ? 0 : e.handled ? 0.55 : Math.min(1.4, 0.7 + aq / 300);
    let g = `<g class="fx-fire"><title>Fire in ${esc(e.z)}${e.handled ? ", the fire crew is on it" : ""}</title>`;
    g += `<rect x="${x - 38}" y="${y - 38}" width="76" height="76" rx="6" fill="#2a1208" opacity="${e.over ? .35 : .75}"/>`;
    if (k > 0) {
      g += `<circle cx="${x}" cy="${y}" r="${44 * k}" fill="url(#fx-glow)" class="fx-flicker"/>`;
      for (let j = 0; j < 5; j++) {
        const fx = x - 22 + j * 11, h = (22 + r1(j, 3) * 18) * k, d = `M${fx - 7} ${y + 14} Q${fx - 9} ${y + 14 - h * .5} ${fx} ${y + 14 - h} Q${fx + 9} ${y + 14 - h * .5} ${fx + 7} ${y + 14} Z`;
        g += `<path d="${d}" fill="${j % 2 ? "#ffb020" : "#ff5a1f"}" class="fx-flame" style="animation-delay:${-j * .17}s"/>`;
      }
      g += `<path d="M${x - 10} ${y + 14} Q${x} ${y - 10 * k} ${x + 10} ${y + 14} Z" fill="#fff3a0" class="fx-flame" style="animation-delay:-.3s"/>`;
    }
    for (let j = 0; j < 6; j++)   // smoke rising and drifting with the wind
      g += `<circle cx="${x - 8 + j * 4}" cy="${y - 10}" r="${10 + j * 2}" fill="#5b5f66" opacity="0"><animate attributeName="cy" from="${y - 10}" to="${y - 120}" dur="4.5s" begin="${-j * .75}s" repeatCount="indefinite"/>
        <animate attributeName="cx" from="${x - 8 + j * 4}" to="${x + 40 + j * 4}" dur="4.5s" begin="${-j * .75}s" repeatCount="indefinite"/>
        <animate attributeName="opacity" values="${e.over ? "0;.25;0" : ".55;.35;0"}" dur="4.5s" begin="${-j * .75}s" repeatCount="indefinite"/></circle>`;
    if (e.handled) g += `<g class="fx-spray"><path d="M${x + 46} ${y + 30} Q${x + 30} ${y - 10} ${x + 4} ${y - 4}" stroke="#7cc7ff" stroke-width="4" fill="none" stroke-dasharray="4 5" class="fx-water"/>
        <path d="M${x - 46} ${y + 30} Q${x - 30} ${y - 10} ${x - 4} ${y - 4}" stroke="#7cc7ff" stroke-width="4" fill="none" stroke-dasharray="4 5" class="fx-water"/></g>`;
    return g + `</g>`;
  }
  function fxFlood(e, m) {
    const n = e.z.slice(-1), lv = Math.max(...["wl1", "wl2"].map(k => Number((gmVal(m, `z${n}-${k}`) || {}).value) || 0));
    const k = e.over ? 0 : Math.max(0, Math.min(1.3, (lv - 5) / 3));     // 5 m dry, 8 m deep water
    const [zx, zy, zw, zh] = gmZoneBox(e.z);
    let g = `<g class="fx-flood"><title>Storm over ${esc(e.z)}: water ${lv.toFixed(1)} m</title>`;
    if (!e.over) {                       // rain over the whole zone
      g += `<g clip-path="url(#fx-clip-${esc(e.z)})" opacity=".55">`;
      for (let j = 0; j < 46; j++) {
        const rx = zx + r1(j, 1) * zw, ry = zy + r1(j, 2) * zh;
        g += `<line x1="${rx}" y1="${ry}" x2="${rx - 5}" y2="${ry + 14}" stroke="#9fd0ff" stroke-width="1.4"><animateTransform attributeName="transform" type="translate" from="0 -40" to="-12 ${zh * .5}" dur="${.7 + r1(j, 5) * .5}s" begin="${-r1(j, 7)}s" repeatCount="indefinite"/></line>`;
      }
      g += `</g>`;
    }
    if (k > 0) for (const key of ["wl1", "wl2"]) {   // water spreading over the streets around each water sensor
      const s = gmSpot(e.z, key), rr = 30 + 70 * k;
      g += `<ellipse cx="${s.x}" cy="${s.y + 30}" rx="${rr * 1.3}" ry="${rr * .8}" fill="#2f7fd0" opacity="${.25 + .3 * k}" class="fx-ripple"/>
        <ellipse cx="${s.x}" cy="${s.y + 30}" rx="${rr * .8}" ry="${rr * .5}" fill="#4b9be6" opacity="${.25 + .25 * k}"/>`;
    }
    return g + `</g>`;
  }
  function fxCrash(e, m) {
    const x = e.spot.x - 34, y = e.spot.y;          // on the west approach, just before the junction
    if (e.over) return `<g opacity=".5"><title>Crash cleared</title><circle cx="${x}" cy="${y}" r="6" fill="#ffb020"/></g>`;
    return `<g class="fx-crash"><title>Crash at ${esc(e.dev)}: the junction is blocked</title>
      <circle cx="${x}" cy="${y}" r="30" fill="#ff8a00" opacity=".22" class="fx-blink"/><g transform="translate(${x} ${y}) scale(1.5) translate(${-x} ${-y})">
      <g transform="translate(${x - 9} ${y - 3}) rotate(28)"><rect x="-10" y="-5.5" width="20" height="11" rx="2" fill="#d9dee7" stroke="#111"/><rect x="4" y="-5.5" width="6" height="11" fill="#8a8f98"/></g>
      <g transform="translate(${x + 8} ${y + 5}) rotate(-64)"><rect x="-10" y="-5.5" width="20" height="11" rx="2" fill="#c9372c" stroke="#111"/><rect x="-10" y="-5.5" width="6" height="11" fill="#7a1f19"/></g>
      ${[0, 1, 2, 3, 4].map(j => `<circle cx="${x - 12 + j * 6}" cy="${y + 12 - j * 3}" r="1.6" fill="#cfd5dd"/>`).join("")}
      <path d="M${x + 18} ${y - 28} l9 16 h-18 z" fill="#ffb020" stroke="#111"/><text x="${x + 18}" y="${y - 15}" text-anchor="middle" class="fx-t">!</text>
      <circle cx="${x - 16}" cy="${y - 8}" r="3" fill="#ff8a00" class="fx-blink"/><circle cx="${x + 16}" cy="${y + 10}" r="3" fill="#ff8a00" class="fx-blink" style="animation-delay:-.4s"/></g></g>`;
  }
  function fxOverload(e, m) {
    const n = e.z.slice(-1), d = gmVal(m, `z${n}-pl1`) || {}, load = Number(d.value) || 0, shed = ((d.actuator_state || {}).grid_state) === "shed";
    const { x, y } = e.spot; let g = `<g class="fx-power"><title>${esc(e.z)} substation ${load.toFixed(0)} MW${shed ? ", load shed: part of the zone is without power" : ""}</title>`;
    if (load > 100 && !e.over) for (let j = 0; j < 3; j++)
      g += `<path d="M${x - 14 + j * 14} ${y - 30} l-6 12 h8 l-6 14" stroke="#ffe066" stroke-width="2.5" fill="none" class="fx-spark" style="animation-delay:${-j * .2}s"/>`;
    if (load > 108 && !e.over) g += `<circle cx="${x}" cy="${y}" r="38" fill="none" stroke="#ffe066" stroke-width="2" class="fx-inc"/>`;
    if (shed) {                         // rolling blackout: half of the zone's blocks go dark
      const [a, b, c2, d2] = GM_ZONES[e.z].r;
      for (let r = b; r <= d2; r++) for (let c = a; c <= c2; c++) if ((r + c) % 2 === 0) {
        const [bx, by] = gmBlock(c, r);
        g += `<rect x="${bx}" y="${by}" width="${GM.B}" height="${GM.B}" rx="6" fill="#020407" opacity=".62"/>`;
      }
      const [cx, cy] = gmZoneCenter(e.z);
      g += `<rect x="${cx - 70}" y="${cy - 12}" width="140" height="24" rx="12" fill="#111821" stroke="#ffe066"/><text x="${cx}" y="${cy + 4}" text-anchor="middle" class="fx-t" style="fill:#ffe066">⚡ load shed: power cut</text>`;
    }
    return g + `</g>`;
  }
  function fxQuake(e, m) {
    const [zx, zy, zw, zh] = gmZoneBox(e.z), mmi = Number((gmVal(m, `z${e.z.slice(-1)}-ss1`) || {}).value) || 0;
    if (e.over) return "";
    let g = `<g class="fx-quake ${mmi >= 5 ? "strong" : ""}"><title>Earthquake: ${esc(e.z)} shaking at MMI ${mmi.toFixed(1)}</title>`;
    for (let j = 0; j < 7; j++) {
      const cx = zx + 30 + r1(j, 11) * (zw - 60), cy = zy + 30 + r1(j, 13) * (zh - 60);
      g += `<path d="M${cx} ${cy} l12 6 l-6 10 l14 8 l-4 12" stroke="#1a1208" stroke-width="2.5" fill="none" opacity=".85"/>
        <circle cx="${cx + 10}" cy="${cy + 18}" r="14" fill="#a08b6a" opacity=".3" class="fx-dust" style="animation-delay:${-j * .4}s"/>`;
    }
    return g + `</g>`;
  }
  function fxBins(e, m) {
    const n = e.z.slice(-1); let g = "";
    for (const key of ["bn1", "bn2"]) {
      const d = gmVal(m, `z${n}-${key}`); if (!d) continue;
      const v = Number(d.value) || 0; if (v < 75) continue;
      const s = gmSpot(e.z, key), k = Math.min(1.5, (v - 70) / 25);
      g += `<g><title>${esc(d.id)} ${v.toFixed(0)} % full</title>${[0, 1, 2, 3, 4, 5].map(j => `<circle cx="${s.x + 20 + (j % 3) * 7 * k}" cy="${s.y + 24 - Math.floor(j / 3) * 6 * k}" r="${3 + 2 * k}" fill="${["#6b5a3a", "#3f6a55", "#8a6d3b"][j % 3]}"/>`).join("")}
        <rect x="${s.x + 14}" y="${s.y + 18}" width="${10}" height="14" rx="2" fill="#2fb7a3" stroke="#111"/></g>`;
    }
    return g;
  }
  function fxAttack(e) {
    const { x, y } = e.spot, lab = { device_physical: "sensor tampered", sensor_fault: "sensor fault", device_key: "stolen key", rogue: "rogue device", link: "link attacked", actuator: "actuator hijacked" }[e.cap] || e.cap;
    const w = 14 + lab.length * 6.2;
    return `<g class="fx-attack"><title>Attack on ${esc(e.dev)}: ${esc(lab)}</title><circle cx="${x}" cy="${y}" r="20" fill="none" stroke="#ff3b6b" stroke-width="2" stroke-dasharray="3 3" class="fx-glitch"/>
      <rect x="${x - w / 2}" y="${y + 24}" width="${w}" height="16" rx="8" fill="#ff3b6b"/><text x="${x}" y="${y + 35.5}" text-anchor="middle" class="fx-t" style="fill:#fff">☠ ${esc(lab)}</text></g>`;
  }
  function gmFx(m, st) {
    if (!m || !m.zones) return { svg: "", key: "" };
    const ev = gmEvents(m, st); let g = "";
    for (const e of ev) {
      if (e.type === "fire") g += fxFire(e, m);
      else if (e.type === "rain_storm") g += fxFlood(e, m);
      else if (e.type === "traffic_accident") g += fxCrash(e, m);
      else if (e.type === "grid_overload") g += fxOverload(e, m);
      else if (e.type === "earthquake") g += fxQuake(e, m);
      else if (e.type === "bin_fill") g += fxBins(e, m);
      else if (e.type === "air_hazard") { const [cx, cy] = gmZoneCenter(e.z); g += `<g opacity=".5">${[0, 1, 2, 3].map(j => `<circle cx="${cx - 60 + j * 40}" cy="${cy - 20 + (j % 2) * 30}" r="50" fill="#8c7b5a" class="fx-dust"/>`).join("")}</g>`; }
      else if (e.type === "attack") g += fxAttack(e);
    }
    // smog: wherever the air is bad, a brown haze over the block of the air sensor (fire smoke, traffic)
    for (const z of ZONE_IDS) {
      const d = gmVal(m, `z${z.slice(-1)}-aq1`); const v = d ? Number(d.value) || 0 : 0; if (v < 140) continue;
      const s = gmSpot(z, "aq1"), k = Math.min(1, (v - 140) / 80);
      g += `<g pointer-events="none" opacity="${(.18 + .3 * k).toFixed(2)}">${[0, 1, 2].map(j => `<circle cx="${s.x - 40 + j * 40}" cy="${s.y - 30 + (j % 2) * 18}" r="${46 + 20 * k}" fill="#7a6a4c" class="fx-drift" style="animation-delay:${-j * 2}s"/>`).join("")}</g>`;
    }
    return { svg: g, key: g.length + ":" + ev.map(e => e.type + e.z + e.over + e.handled).join("|") };
  }

  // traffic at each camera: queued (stopped, brake lights) at a red, closed or blocked junction; flowing fast on a
  // green wave; the number of cars follows the camera's flow
  function gmTraffic(m, st) {
    if (!m || !m.zones) return { key: "", svg: "" };
    const crashes = new Set(gmEvents(m, st).filter(e => e.type === "traffic_accident" && !e.over).map(e => e.dev));
    let g = "", key = "";
    for (const z of ZONE_IDS) for (const d of ((m.zones[z] || {}).devices || [])) {
      if (d.family !== "traffic_camera") continue;
      const p = gmSpot(z, String(d.id).split("-")[1]); if (!p.cross) continue;
      const flow = Number(d.value) || 0, act = (d.actuator_state || {}).signal_plan || "normal";
      const stopped = act === "all_red" || act === "red_restriction" || crashes.has(d.id);
      const n = Math.max(1, Math.min(9, Math.round((stopped ? Math.max(flow, 90) : flow) / 18)));
      const fast = act === "green_wave", col = ["#d9dee7", "#e0b341", "#6aa6e8", "#9aa5b4", "#cf5f5f"];
      key += `${d.id}:${act}:${n}:${stopped}|`;
      if (stopped) {   // a queue waiting on the west and north approaches
        for (let j = 0; j < n; j++) {
          const hx = p.x - (crashes.has(d.id) ? 72 : 22) - j * 11, vy = p.y - 22 - j * 11;
          g += `<g><rect x="${hx - 4.5}" y="${p.y + 1.5}" width="9" height="5" rx="1.5" fill="${col[j % 5]}"/><circle cx="${hx - 4}" cy="${p.y + 4}" r="1.3" fill="#ff3b30"/></g>`;
          if (j < n - 2) g += `<g><rect x="${p.x - 6.5}" y="${vy - 4.5}" width="5" height="9" rx="1.5" fill="${col[(j + 2) % 5]}"/><circle cx="${p.x - 4}" cy="${vy - 4}" r="1.3" fill="#ff3b30"/></g>`;
        }
        g += `<title>${esc(d.id)}: traffic stopped (${act === "normal" ? "junction blocked" : act.replace(/_/g, " ")}), ${fmt(flow)} veh/min</title>`;
      } else {          // cars driving through the crossing, both ways
        const L = GM.P * 1.5, dur = fast ? 2.2 : flow > 120 ? 6 : 4;
        for (let j = 0; j < n; j++) {
          const h = j % 2 === 0, back = j % 4 >= 2, lane = back ? -4 : 4;
          const path = h ? `M${p.x + (back ? L : -L)} ${p.y + lane} H${p.x + (back ? -L : L)}` : `M${p.x + lane} ${p.y + (back ? L : -L)} V${p.y + (back ? -L : L)}`;
          g += `<rect x="-4.5" y="-2.5" width="9" height="5" rx="1.5" fill="${col[j % 5]}"${fast ? ' stroke="#34c759" stroke-width=".8"' : ""}><animateMotion dur="${dur}s" begin="${-(j / n) * dur}s" repeatCount="indefinite" rotate="auto" path="${path}"/></rect>`;
        }
      }
    }
    return { key, svg: g };
  }

  // units on their way: drive from the nearest station along the streets to the zone; redrawn only when the set changes
  function gmUnits(m, st) {
    if (!m || !m.zones) return { key: "", svg: "" };
    const ev = gmEvents(m, st), out = [];
    for (const z of ZONE_IDS) {
      const zz = m.zones[z] || {}, n = zz.dispatches || 0; if (!n) continue;
      const pri = ["fire", "fire_queued", "earthquake", "flood", "accident", "bins", "bin_full", "calls"];
      const sit = (zz.situations || []).filter(s => s.status !== "resolved" && GM_UNIT[s.kind]).sort((a, b) => pri.indexOf(a.kind) - pri.indexOf(b.kind))[0];
      const [kind, col, name] = GM_UNIT[sit ? sit.kind : "accident"];
      // where to: the event of this zone if the scenario put one there, else the middle of the zone
      const e = ev.find(x => x.z === z && x.type !== "attack" && x.type !== "rain_storm") || ev.find(x => x.z === z);
      const [tx, ty] = e ? [e.spot.x, e.spot.y] : gmZoneCenter(z);
      const ex = GM.O + Math.round((tx - GM.O) / GM.P) * GM.P, ey = GM.O + Math.round((ty - GM.O) / GM.P) * GM.P;
      const sts = Object.entries(GM_MARKS).filter(([, v]) => v[0] === kind).map(([id]) => { const { c, r } = gmCell(id), [x, y] = gmBlock(c, r); return [x + GM.B / 2, y + GM.B + GM.S / 2]; })
        .sort((a, b) => Math.hypot(a[0] - tx, a[1] - ty) - Math.hypot(b[0] - tx, b[1] - ty));
      for (let i = 0; i < Math.min(n, 3); i++) {
        const [sx, sy] = sts[i % Math.max(1, sts.length)] || [ex, ey];
        const px = ex + (i - 1) * 16 + 10, py = ey + 12;           // park beside the spot, side by side
        const d = `M${sx} ${sy} H${ex} V${ey} L${px} ${py}`, len = Math.abs(ex - sx) + Math.abs(ey - sy) + 20;
        out.push({ z, i, d, col, name, kind, dur: Math.max(2.5, len / 140).toFixed(1) });
      }
    }
    const key = out.map(u => u.z + u.i + u.col + u.d).join("|");
    const svg = out.map(u => `<g><title>${esc(u.name)} sent to ${esc(u.z)} by the City Brain</title><path d="${u.d}" fill="none" stroke="${u.col}" stroke-width="2" stroke-dasharray="3 5" opacity=".45"/>
      <g><rect x="-11" y="-6" width="22" height="12" rx="2.5" fill="${u.col}" stroke="#111" stroke-width="1"/>
        ${u.kind === "fire" ? `<rect x="-7" y="-1" width="14" height="2" fill="#c9cdd3"/>` : u.kind === "hospital" ? `<path d="M-2 -4h4v3h3v2h-3v3h-4v-3h-3v-2h3z" fill="#e5484d"/>` : `<rect x="-8" y="-4" width="9" height="8" fill="#1f7f73"/>`}
        <circle cx="7" cy="-4" r="2.4" fill="#4aa3ff" class="gm-siren"/><circle cx="7" cy="4" r="2.4" fill="#ff453a" class="gm-siren" style="animation-delay:-.25s"/>
        <animateMotion dur="${u.dur}s" fill="freeze" rotate="auto" path="${u.d}"/></g></g>`).join("");
    return { key, svg };
  }
  function gmMount(host) {
    const W = GM.W;
    host.innerHTML = `<div id="gm-banner"></div><div class="gm-wrap"><svg class="grid-map" id="gm-svg" viewBox="0 0 ${W} ${W}" role="img" aria-label="Grid city map of the mock zones">
        <defs><radialGradient id="fx-glow"><stop offset="0" stop-color="#ff8a00" stop-opacity=".75"/><stop offset="1" stop-color="#ff3b00" stop-opacity="0"/></radialGradient>
          ${ZONE_IDS.map(z => { const [x, y, w, h] = gmZoneBox(z); return `<clipPath id="fx-clip-${z}"><rect x="${x}" y="${y}" width="${w}" height="${h}"/></clipPath>`; }).join("")}
          <marker id="gm-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="var(--text)"/></marker></defs>
        <g id="gm-static">${gmStatic()}</g><g id="gm-traffic"></g><g id="gm-fx"></g><g id="gm-live"></g><g id="gm-units"></g><g id="gm-story-l"></g></svg>
      <div class="gm-zoom"><button type="button" data-gmz="in" aria-label="Zoom in">+</button><button type="button" data-gmz="out" aria-label="Zoom out">−</button><button type="button" data-gmz="reset" aria-label="Show the whole city">⤢</button><button type="button" data-gmz="follow" aria-label="Follow the scenario" title="Follow the scenario: zoom on its zones while it plays" aria-pressed="true">◎</button></div></div>`;
    const svg = host.querySelector("svg");
    S.gm = S.gm || { x: 0, y: 0, w: W };
    const apply = () => svg.setAttribute("viewBox", `${S.gm.x} ${S.gm.y} ${S.gm.w} ${S.gm.w}`);
    const zoom = (f, cx = S.gm.x + S.gm.w / 2, cy = S.gm.y + S.gm.w / 2) => {
      const w = Math.min(W, Math.max(W / 5, S.gm.w * f));
      S.gm.x = Math.min(W - w, Math.max(0, cx - (cx - S.gm.x) * w / S.gm.w)); S.gm.y = Math.min(W - w, Math.max(0, cy - (cy - S.gm.y) * w / S.gm.w)); S.gm.w = w; apply();
    };
    host.querySelector(".gm-zoom").addEventListener("click", e => {
      const b = e.target.closest("[data-gmz]"); if (!b) return;
      if (b.dataset.gmz === "follow") { S.gmFollow = S.gmFollow === false; b.setAttribute("aria-pressed", String(S.gmFollow)); S.gmFollowKey = null; if (!S.gmFollow) { S.gm = { x: 0, y: 0, w: W }; apply(); } gmUpdate(S.cb.map); return; }
      S.gmFollow = false; host.querySelector('[data-gmz="follow"]').setAttribute("aria-pressed", "false");
      if (b.dataset.gmz === "reset") { S.gm = { x: 0, y: 0, w: W }; apply(); } else zoom(b.dataset.gmz === "in" ? 0.7 : 1 / 0.7);
    });
    let drag = null;
    svg.addEventListener("pointerdown", e => { if (S.gm.w >= W) return; drag = { x: e.clientX, y: e.clientY, gx: S.gm.x, gy: S.gm.y }; svg.setPointerCapture(e.pointerId); });
    svg.addEventListener("pointermove", e => {
      if (!drag) return; const k = S.gm.w / svg.getBoundingClientRect().width;
      S.gm.x = Math.min(W - S.gm.w, Math.max(0, drag.gx - (e.clientX - drag.x) * k)); S.gm.y = Math.min(W - S.gm.w, Math.max(0, drag.gy - (e.clientY - drag.y) * k)); apply();
    });
    svg.addEventListener("pointerup", () => { drag = null; });
    S.gmApply = apply;
    if (S.gmFollow === false) host.querySelector('[data-gmz="follow"]').setAttribute("aria-pressed", "false");
    apply();
  }
  // follow the scenario: while one plays, the map zooms on its zones (the zoom buttons hand control back to the user)
  function gmFollow(st) {
    if (S.gmFollow === false || !S.gmApply) return;
    const r = st && st.running, on = r && (r.state === "running" || r.state === "starting") && (st.zones || []).length;
    const key = on ? st.zones.join(",") : "all";
    if (S.gmFollowKey === key) return;
    S.gmFollowKey = key;
    if (!on) { S.gm = { x: 0, y: 0, w: GM.W }; S.gmApply(); return; }
    let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    for (const z of st.zones) { if (!GM_ZONES[z]) continue; const [x, y, w, h] = gmZoneBox(z); x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x + w); y1 = Math.max(y1, y + h); }
    const w = Math.min(GM.W, Math.max(560, Math.max(x1 - x0, y1 - y0) + 70)), cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
    S.gm = { x: Math.min(GM.W - w, Math.max(0, cx - w / 2)), y: Math.min(GM.W - w, Math.max(0, cy - w / 2)), w };
    S.gmApply();
  }
  function gmUpdate(m) {
    const live = $("gm-live"), units = $("gm-units"); if (!live) return;
    gmFollow(S.cb.story);
    const html = gmLive(m);
    if (live._html !== html) { live.innerHTML = html; live._html = html; }
    const u = gmUnits(m, S.cb.story);
    if (units._key !== u.key) { units.innerHTML = u.svg; units._key = u.key; }
    const fx = gmFx(m, S.cb.story), fh = $("gm-fx");
    if (fh && fh._key !== fx.key) { fh.innerHTML = fx.svg; fh._key = fx.key; }
    const tr = gmTraffic(m, S.cb.story), th = $("gm-traffic");
    if (th && th._key !== tr.key) { th.innerHTML = tr.svg; th._key = tr.key; }
  }

  // ------------------------------------------------------------------ the running scenario on the map: its zones in
  // focus (the rest dimmed), a numbered badge where each step of its story happened, and the story itself beside
  // the map (same text as the .txt log, from /api/brain/story).
  const STORY_KIND = { trigger: ["TRIGGER", "#f5b301"], situation: ["SITUATION", "var(--watch)"], hold: ["WATCHING", "var(--watch)"],
    update: ["UPDATE", "var(--watch)"], closed: ["OVER", "var(--ok)"], decision: ["DECISION", null], conflict: ["CONFLICT", "var(--critical)"],
    ask: ["ASKS", "#5aa9ff"], guardian: ["GUARDIAN", "#a77bf3"], system: ["SYSTEM", "var(--muted)"], error: ["ERROR", "var(--critical)"] };
  const storyCol = ln => (STORY_KIND[ln.kind] || [])[1] || (CB_AXES[ln.axis] || {}).hue || "var(--focus)";
  const storyOn = st => st && st.running && (st.running.state === "running" || st.running.state === "starting" || (st.lines || []).length);
  function gmStoryPos(ln, pos) {
    const dev = ln.device || ((ln.commands || [])[0] || {}).device;
    if (dev && pos[dev]) return pos[dev];
    if (ln.zone && GM_ZONES[ln.zone]) {        // where the event is: the trigger's spot, or the sensor the step talks about
      const st = S.cb.story || {}, step = ln.kind === "trigger" ? (st.steps || []).find(s => s.at === ln.t && s.zone_id === ln.zone) : null;
      const txt = String(ln.text).toLowerCase();
      const key = step ? FX_SPOT[step.type] : (Object.entries({ fire: "aq1", flood: "wl1", accident: "tc1", crash: "tc1", overload: "pl1", substation: "pl1",
        jam: "tc1", "green wave": "tc2", earthquake: "ss1", tremor: "ss1", bin: "bn1", "air quality": "aq1", calls: "ec1", "road status": "tc1" }).find(([w]) => txt.includes(w)) || [])[1];
      if (key) { const p = pos[`z${ln.zone.slice(-1)}-${key}`] || gmSpot(ln.zone, key); if (p) return p; } const [cx, cy] = gmZoneCenter(ln.zone); return { x: cx, y: cy + 30 }; }
    return null;
  }
  function gmStoryLayer(m, st) {
    if (!storyOn(st) || !m || !m.zones) return "";
    const run = st.running, focus = st.zones || [], live = run.state === "running" || run.state === "starting";
    // device positions (same as the live layer)
    const pos = {};
    for (const z of ZONE_IDS) for (const d of ((m.zones[z] || {}).devices || [])) { const p = gmDevPos(z, String(d.id).split("-")[1]); if (p) pos[d.id] = p; }
    let g = "";
    if (focus.length) for (const z of ZONE_IDS) if (!focus.includes(z)) {
      const [x, y, w, h] = gmZoneBox(z);
      g += `<rect x="${x - 4}" y="${y - 4}" width="${w + 8}" height="${h + 8}" fill="var(--gm-dim)" pointer-events="none"/>`;
    }
    for (const z of focus) if (GM_ZONES[z]) {
      const [x, y, w, h] = gmZoneBox(z);
      g += `<rect x="${x - 2}" y="${y - 2}" width="${w + 4}" height="${h + 4}" rx="12" fill="none" stroke="#f5b301" stroke-width="3" class="gm-focus" pointer-events="none"/>`;
    }
    const lines = (st.lines || []).filter(ln => ln.kind !== "system");
    const recent = lines.filter(x => x.kind !== "trigger").slice(-14);   // every trigger stays, plus the 14 latest steps
    const seen = {}, keep = lines.filter(x => x.kind === "trigger" || recent.includes(x)), hi = S.gmHi, labels = [];
    for (const ln of keep) { const p = gmStoryPos(ln, pos); if (p) { const k = Math.round(p.x) + ":" + Math.round(p.y); seen[k] = Math.min(4, (seen[k] || 0) + 1); } }
    const total = { ...seen }; for (const k in seen) seen[k] = 0;
    for (const ln of keep) {
      const p = gmStoryPos(ln, pos); if (!p) continue;
      const k = Math.round(p.x) + ":" + Math.round(p.y), i = seen[k] = (seen[k] || 0) + 1;
      if (i > 4) continue;
      const x = p.x + 18 + (i - 1) * 20, y = p.y - 34, col = storyCol(ln), on = hi === ln.n, last = ln === keep[keep.length - 1];
      const label = ln.kind === "trigger" ? "⚡" : String(ln.n);
      g += `<g class="gm-badge${on ? " on" : ""}${last && live ? " last" : ""}" data-n="${ln.n}"><title>${esc(ln.n + ". " + (STORY_KIND[ln.kind] || [ln.kind])[0] + ": " + ln.text)}</title>
        ${on || (last && live) ? `<circle cx="${x}" cy="${y}" r="17" fill="none" stroke="${col}" stroke-width="3" class="gm-inc"/>` : ""}
        <circle cx="${x}" cy="${y}" r="${on ? 13 : 11}" fill="${col}" stroke="#0b1119" stroke-width="2"/>
        <text x="${x}" y="${y + 4}" text-anchor="middle" class="gm-badge-t">${label}</text></g>`;
      if (on) {     // the label of the step picked in the story list, on top, after the last badge of that spot
        const t = (ln.kind === "trigger" ? "TRIGGER: " : "") + ln.text, w = Math.min(330, 16 + Math.min(t.length, 52) * 6.3);
        let lx = p.x + 16 + (total[k] - 1) * 20 + 16;
        if (lx + w > GM.W - 4) lx = p.x - 14 - w;                     // near the east edge: put it on the left
        labels.push(`<g pointer-events="none"><rect x="${lx}" y="${y - 11}" width="${w}" height="22" rx="6" fill="var(--gm-label)" stroke="${col}"/>
          <text x="${lx + 8}" y="${y + 4}" class="gm-sit-t">${esc(t.length > 52 ? t.slice(0, 50) + "…" : t)}</text></g>`);
      }
    }
    return g + labels.join("");
  }
  function gmBanner(st) {
    if (!storyOn(st)) return `<div class="gm-banner idle">No scenario on the map. Pick one beside the map, or in the Test Book below.</div>`;
    const r = st.running, dur = Number(r.duration_s) || 1, t = Number(r.t) || 0, live = r.state === "running" || r.state === "starting";
    const last = (st.lines || []).filter(x => x.kind !== "system").slice(-1)[0];
    const res = r.result ? `<b class="gm-res ${r.result === "PASS" ? "ok" : "bad"}">${esc(r.result)}</b>` : "";
    return `<div class="gm-banner"><div class="gm-banner-h"><span class="gm-live-dot ${live ? "on" : ""}"></span><b>${esc(r.id)}</b> ${esc(r.name || "")} ${res}
        <span class="spacer"></span><span class="num">t = ${fmt(Math.min(t, dur))} s / ${fmt(dur)} s</span></div>
      <div class="gm-prog"><i style="width:${Math.min(100, t / dur * 100).toFixed(1)}%"></i>${(st.steps || []).map(s => `<em style="left:${Math.min(100, (s.at || 0) / dur * 100).toFixed(1)}%" title="t=${s.at} s"></em>`).join("")}</div>
      ${last ? `<div class="gm-banner-now"><span class="gm-k" style="background:${storyCol(last)}">${esc((STORY_KIND[last.kind] || [last.kind])[0])}</span> ${esc(last.text)}</div>` : ""}</div>`;
  }
  function gmStoryList(st) {
    const sc = (S.cb.scen && S.cb.scen.scenarios) || [], groups = (S.cb.scen && S.cb.scen.groups) || [];
    const pick = `<div class="gm-pick"><select id="gm-pick" aria-label="Scenario to play on the map">${groups.map(g => `<optgroup label="${esc(g.title || g.axis)}">${g.scenarios.map(id => {
        const s = sc.find(x => x.id === id); return s ? `<option value="${esc(id)}"${S.gmPick === id ? " selected" : ""}>${esc(id)} ${esc(s.name)}</option>` : "";
      }).join("")}</optgroup>`).join("")}</select><button class="btn primary" type="button" id="gm-play">▶ Play on the map</button></div>`;
    if (!storyOn(st)) return pick + `<div class="feed-empty">The story of the scenario appears here as it plays: the trigger, what the Brain saw, what it asked the other axes, what it decided and the Twin's answer. Each step gets a number on the map.</div>`;
    const r = st.running;
    const items = (st.lines || []).map(ln => {
      const [lab] = STORY_KIND[ln.kind] || [ln.kind.toUpperCase()], col = storyCol(ln);
      const cmds = (ln.commands || []).map(c => `<li class="${c.twin === "done" ? "ok" : c.twin === "sent" ? "" : "bad"}">→ ${esc(c.text)} <span>${c.twin === "done" ? "✓ Twin done" : c.twin === "sent" ? "sent…" : "✗ " + esc(c.twin)}</span></li>`).join("");
      return `<li class="gm-st${S.gmHi === ln.n ? " on" : ""}" data-n="${ln.n}">
        <span class="gm-st-n" style="background:${col}">${ln.kind === "trigger" ? "⚡" : ln.n}</span>
        <div><div class="gm-st-h"><time>t=${ln.t == null ? "–" : fmt(ln.t)} s</time><b style="color:${col}">${esc(lab)}</b>${ln.axis && ln.kind !== "ask" ? `<span class="faint">${esc(ln.axis)}</span>` : ""}</div>
        <div class="gm-st-t">${esc(ln.text)}</div>
        ${ln.why ? `<div class="gm-st-why">why: ${esc(ln.why)}</div>` : ""}${ln.rule ? `<div class="gm-st-why">rule: ${esc(ln.rule)}</div>` : ""}
        ${ln.kind === "ask" ? `<div class="gm-st-why">answer: ${esc(ln.answer || "waiting…")}${ln.repeat ? ` · asked ${ln.repeat}×` : ""}</div>` : ""}
        ${cmds ? `<ul class="gm-st-c">${cmds}</ul>` : ""}</div></li>`;
    }).join("");
    const bg = st.background || {}, nbg = Object.values(bg).reduce((a, b) => a + b, 0);
    return pick + `<div class="gm-st-head"><b>Story of ${esc(r.id)}</b><span class="faint">zones ${esc((st.zones || []).join(", ") || "all")} · log logs/${esc((r.log || "").replace(".jsonl", ".txt"))}</span></div>
      <ol class="gm-st-list" id="gm-st-list">${items || '<li class="feed-empty">Waiting for the first step…</li>'}</ol>
      ${nbg ? `<div class="faint gm-st-bg">Elsewhere in the city: ${nbg} routine step(s) in other zones, left out of the story.</div>` : ""}`;
  }
  function gmStoryUpdate() {
    const st = S.cb.story, b = $("gm-banner"), l = $("gm-story"); if (!b || !l) return;
    const bh = gmBanner(st); if (b._html !== bh) { b.innerHTML = bh; b._html = bh; }
    const lh = gmStoryList(st);
    if (l._html !== lh) {
      const list = $("gm-st-list"), atEnd = !list || list.scrollTop + list.clientHeight >= list.scrollHeight - 30;
      const sel = $("gm-pick") ? $("gm-pick").value : null;
      l.innerHTML = lh; l._html = lh;
      if (sel && $("gm-pick")) $("gm-pick").value = sel;
      const nl = $("gm-st-list"); if (nl && atEnd) nl.scrollTop = nl.scrollHeight;
    }
    const g = $("gm-story-l"); if (g) { const h = gmStoryLayer(S.cb.map, st); if (g._html !== h) { g.innerHTML = h; g._html = h; } }
  }
  document.addEventListener("click", async e => {
    if (e.target.closest && e.target.closest("#gm-play")) {
      const id = $("gm-pick").value; S.gmPick = id; S.gmHi = null;
      const r = S.cb.story && S.cb.story.running;
      if (r && (r.state === "running" || r.state === "starting")) {   // one scenario at a time: stop the one playing first
        await postJSON("/api/scenarios/stop", {}).catch(() => {});
        for (let i = 0; i < 20; i++) { const v = await getJSON("/api/brain").catch(() => null); if (!v || !v.running || !["running", "starting"].includes(v.running.state)) break; await new Promise(x => setTimeout(x, 500)); }
      }
      try { await postJSON(`/api/brain/scenarios/${id}/run`, {}); toast(`${id} is playing on the map`); }
      catch (err) { toast(`${id} not started: ${err.message || err}`); }
      return;
    }
    const it = e.target.closest && e.target.closest(".gm-st[data-n], .gm-badge[data-n]"); if (!it) return;
    const n = Number(it.dataset.n); S.gmHi = S.gmHi === n ? null : n; gmStoryUpdate();
    const li = document.querySelector(`.gm-st[data-n="${n}"]`); if (li && it.classList.contains("gm-badge")) li.scrollIntoView({ block: "nearest" });
  });
  document.addEventListener("change", e => { if (e.target && e.target.id === "gm-pick") S.gmPick = e.target.value; });

  // one axis' scenarios, one after the other (the Brain plays one scenario at a time)
  async function runAxis(axis) {
    const live = S.cb.view?.status?.source === "live";
    const sc = Object.fromEntries(((S.cb.scen && S.cb.scen.scenarios) || []).map(s => [s.id, s]));
    const g = ((S.cb.scen && S.cb.scen.groups) || []).find(x => x.axis === axis); if (!g) return;
    const ids = g.scenarios.filter(id => sc[id] && (sc[id].modes || ["mock"]).includes(live ? "live" : "mock"));
    S.cb.queue = { axis, ids, done: 0, results: [] };
    toast(`Running the ${ids.length} ${g.title} scenarios in a row`);
    for (const id of ids) {
      if (!S.cb.queue || S.cb.queue.stop) break;
      try { await postJSON(`/api/brain/scenarios/${id}/run`, {}); } catch (err) { S.cb.queue.results.push(`${id}: not started`); S.cb.queue.done++; continue; }
      const t0 = Date.now(), limit = (Number(sc[id].duration_s) || 600) * 1000 + 180000;
      await new Promise(r => setTimeout(r, 1500));
      while (Date.now() - t0 < limit) {
        const v = await getJSON("/api/brain").catch(() => null);
        const run = v && v.running;
        if (run && run.id === id && !["running", "starting"].includes(run.state)) { S.cb.queue.results.push(`${id}: ${String(run.result || run.state).toUpperCase()}`); break; }
        await new Promise(r => setTimeout(r, 1000));
      }
      S.cb.queue.done++;
    }
    const res = S.cb.queue ? S.cb.queue.results : [];
    S.cb.queue = null; cbScen();
    toast(`${g.title}: ${res.join(" · ") || "stopped"}`);
  }
  document.addEventListener("click", async e => {
    const b = e.target.closest && e.target.closest("[data-cbaxis],[data-cbaxis-stop]"); if (!b || b.disabled) return;
    if (b.dataset.cbaxisStop) { if (S.cb.queue) S.cb.queue.stop = true; await postJSON("/api/scenarios/stop", {}).catch(() => {}); return; }
    runAxis(b.dataset.cbaxis);
  });

  function mountCity() {
    $("title").textContent = "City";
    $("content").innerHTML = `
      <section class="panel"><div class="panel-head" style="flex-wrap:wrap"><h2>City map</h2><span class="faint">zones, devices, incidents and the Brain's commands of the last 30 s · hover anything for details</span><span class="spacer"></span><span class="zb-sum" id="mp-sum"></span></div>
        <div class="chips mp-tabs" id="mp-tabs"><button class="chip" type="button" data-mpv="grid" aria-pressed="true">Grid city</button><button class="chip" type="button" data-mpv="schematic" aria-pressed="false">Schematic</button></div>
        <div class="gm-layout" id="gm-layout"><div id="gm-host"></div><aside class="gm-story" id="gm-story"></aside></div><div id="mp-map" hidden></div>
        <div class="cb-legend"><span><i style="background:var(--ok)"></i>normal</span><span><i style="background:var(--watch)"></i>watch</span><span><i style="background:var(--alert)"></i>alert</span><span><i style="background:var(--critical)"></i>critical</span>
          <span><i style="background:var(--sunken);outline:1px solid var(--muted)"></i>contained / not used (crossed)</span><span><i style="background:transparent;outline:2px solid var(--critical)"></i>quarantined (Q)</span>
          <span><i style="background:var(--focus);border-radius:50%"></i>actuator not in its normal state</span><span><i style="background:var(--emergency)"></i>arrow: command sent · pill and ring: open incident</span>
          <span><i style="background:var(--ok);opacity:.6"></i>street: green wave</span><span><i style="background:var(--critical);opacity:.6"></i>street: closed (all red)</span><span><i style="background:var(--alert);opacity:.6"></i>street: restricted</span><span class="faint">W water · ⚡ load · A air · ☎ calls · S seismic · B bin · signal heads are the traffic cameras · moving vehicles with a siren are units sent by the Brain</span></div></section>
      <section class="panel"><div class="panel-head" style="flex-wrap:wrap"><h2>Triplet C city: what the Brain receives</h2><span class="spacer"></span>
        <span class="zb-sum" id="zb-sum"></span></div><div id="zb-board"></div>
        <div class="cb-legend"><span><i style="background:var(--ok)"></i>normal</span><span><i style="background:var(--watch)"></i>watch</span>
          <span><i style="background:var(--alert)"></i>alert threshold</span><span><i style="background:var(--critical)"></i>critical</span>
          <span><i style="background:var(--muted)"></i>contained by the Guardian / not used</span>
          <span class="faint">Thresholds are the agents' own (water 7 m, load 108 MW, AQI 150, calls 6/min). An actuator tag shows a non-normal state.</span></div></section>
      <section class="panel"><div class="panel-head"><h2>Brain Test Book, by axis</h2><span class="spacer"></span><span class="faint">one click plays a scenario on the running Brain · simulated time · one log per run in logs/ · same groups as <code>python scenarios/run.py --axis &lt;axis&gt;</code></span></div><div class="cb-book" id="cb-scen"></div></section>
      <section class="panel"><div class="panel-head"><h2>Live timeline</h2><span class="faint">each card: what happened, why, the commands sent and the Twin's answer</span><span class="spacer"></span><div class="chips" id="cb-tl-filter"><button class="chip" type="button" data-tlf="important" aria-pressed="true">Actions &amp; alerts</button><button class="chip" type="button" data-tlf="all" aria-pressed="false">Everything</button></div></div><ul class="cb-tl" id="cb-tl"></ul></section>
      <section class="panel"><div class="panel-head"><h2>Agents talking to each other (A2A)</h2><span class="spacer"></span><span class="faint" id="cb-a2a-sum">one axis asks another; the owner of the actuators decides how</span></div>
        <div class="cb-a2a"><ul class="cb-a2a-list" id="cb-a2a"><li class="feed-empty">No A2A message yet.</li></ul><div class="cb-a2a-cards" id="cb-a2a-cards"></div></div></section>`;
    gmMount($("gm-host"));
    $("mp-tabs").addEventListener("click", e => {
      const b = e.target.closest("[data-mpv]"); if (!b) return;
      S.mpView = b.dataset.mpv; setMpView();
    });
    setMpView();
    updateCity();
  }
  function setMpView() {
    const v = S.mpView || "grid";
    $("gm-layout").hidden = v !== "grid"; $("mp-map").hidden = v !== "schematic";
    document.querySelectorAll("#mp-tabs [data-mpv]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.mpv === v)));
  }
  function updateCity() {
    gmUpdate(S.cb.map); gmStoryUpdate();
    const mp = $("mp-map"), mh = cityMap(S.cb.map);
    if (mp && mp._html !== mh) { mp.innerHTML = mh; mp._html = mh; }
    if ($("mp-sum")) $("mp-sum").innerHTML = zbSummary(S.cb.map);
    const h = $("zb-board"), html = zbBoard(S.cb.map);
    if (h && h._html !== html) { h.innerHTML = html; h._html = html; }
    if ($("zb-sum")) $("zb-sum").innerHTML = zbSummary(S.cb.map);
    cbTimeline(); cbScen(); cbA2A();
  }


  const A2A_STATE = { submitted: "watch", working: "info", completed: "ok", rejected: "alert", failed: "alert", canceled: "muted" };
  function cbA2A() {
    const host = $("cb-a2a"), cards = $("cb-a2a-cards"), v = S.cb.a2a; if (!host || !v) return;
    const st = v.stats || {};
    $("cb-a2a-sum").textContent = `${fmt(st.sent || 0)} sent · ${fmt(v.open || 0)} open · ${fmt(st.completed || 0)} completed · ${fmt((st.rejected || 0) + (st.failed || 0))} refused or failed`;
    const hue = a => (CB_AXES[a] || {}).hue || "var(--muted)";
    const html = (v.tasks || []).slice(0, 30).map(t => `<li class="${t.trace_id === S.cb.trace ? "on" : ""}" data-trace="${esc(t.trace_id)}">
        <time>${hms(t.updated)}</time><span class="cb-a2a-who"><b style="color:${hue(t.from_agent)}">${esc(t.from_agent)}</b> → <b style="color:${hue(t.to_agent)}">${esc(t.to_agent)}</b></span>
        <code>${esc(t.skill)}</code><span class="cb-a2a-st ${A2A_STATE[t.state] || ""}">${esc(t.state)}</span>
        <span class="cb-a2a-txt">${esc(t.note || t.reason)}</span></li>`).join("") || `<li class="feed-empty">No A2A message yet: they start when one axis needs another (a fire, a flood, a quake, bad air).</li>`;
    if (host._html !== html) { host.innerHTML = html; host._html = html; }
    const ch = (v.agents || []).map(a => `<div><b style="color:${hue(a.axis)}">${esc(a.axis)}</b>${a.skills.length ? a.skills.map(s => `<code title="${esc(s.description)}">${esc(s.id)}</code>`).join("") : '<span class="faint">no skill</span>'}</div>`).join("");
    if (cards._html !== ch) { cards.innerHTML = `<div class="faint">Skills each agent offers</div>` + ch; cards._html = ch; }
  }
  async function pollBrain(view, tick) {
    const jobs = [getJSON("/api/brain").then(v => { S.cb.view = v; })];
    const live = view === "city" || view === "overview" || view === "emergency" || (DOMAINS[view] && S.route.sub === "twin");
    if (live || tick % 3 === 0) jobs.push(getJSON("/api/brain/map").then(v => { S.cb.map = v; }));
    if (view === "city" || view === "emergency" || (DOMAINS[view] && S.route.sub === "twin")) {
      jobs.push(getJSON(`/api/brain/timeline?after=${S.cb.tlLast}`).then(v => {
        if (v.last < S.cb.tlLast) S.cb.tl = [];
        S.cb.tl = S.cb.tl.concat(v.items.filter(r => r.seq > S.cb.tlLast)).slice(-3000); S.cb.tlLast = v.last;
      }));
      if (tick % 3 === 0 || !S.cb.scen) jobs.push(getJSON("/api/brain/scenarios").then(v => { S.cb.scen = v; }));
      if (view === "city") jobs.push(getJSON("/api/brain/a2a").then(v => { S.cb.a2a = v; }));
      if (view === "city") jobs.push(getJSON("/api/brain/story").then(v => { S.cb.story = v; }).catch(() => {}));
    }
    await Promise.allSettled(jobs);
    renderBadge(); renderTop();
  }

  // ------------------------------------------------------------------ live Twin: every device, vehicle and unit, as the Twin reports them now
  // Data: /api/brain/map (the orchestrator polls the Twin every second: read_all, list_vehicles, list_incidents,
  // list_emergency_units, list_parking_lots, info). Nothing here comes from a simulation of the axis Brains.
  // -- an axis domain's "Live Twin" tab and the overview strip: the zone board for that axis's devices
  const TW_DOMAIN = { transport: ["traffic_camera"], air: ["air_quality"], energy: ["power_load"], waste: [] };
  function mountTwinDomain(axis, body) {
    body.innerHTML = `
      <div class="tw-note">Live from the Triplet C Twin through the City Brain orchestrator, refreshed every second. The ${esc(DOMAINS[axis].name.toLowerCase())} team's own Brain runs on its own simulation: see the <a href="#/${axis}/live">Axis Brain</a> tab.</div>
      <section class="panel"><div class="panel-head"><h2>Twin devices of this axis</h2><span class="spacer"></span><span class="zb-sum" id="tw-sum"></span></div><div id="tw-board"></div></section>
      <section class="panel"><div class="panel-head"><h2>Brain decisions on this axis</h2></div><ul class="feed" id="tw-dec"></ul></section>`;
    updateTwinDomain(axis);
  }
  function updateTwinDomain(axis) {
    const host = $("tw-board"); if (!host) return;
    const types = TW_DOMAIN[axis] || [];
    if (!types.length) host.innerHTML = `<div class="feed-empty">The Triplet C Twin has no ${esc(DOMAINS[axis].name.toLowerCase())} devices: this axis runs on its engine's own mock data (Axis Brain tab).</div>`;
    else { const html = zbBoard(S.cb.map, types); if (host._html !== html) { host.innerHTML = html; host._html = html; } }
    if ($("tw-sum")) $("tw-sum").innerHTML = zbSummary(S.cb.map);
    const ax = { transport: "transportation", air: "pollution", energy: "energy", waste: "pollution" }[axis];
    const dec = (S.cb.tl || []).filter(r => r.axis === ax && ["decision", "action", "ignored", "conflict", "feedback"].includes(r.kind)).slice(-40).reverse();
    $("tw-dec").innerHTML = dec.length ? dec.map(r => `<li class="feed-item"><time>${hms(r.ts)}</time><span class="sev ${esc(r.severity)}"></span>
      <span>${cbSrcTag(r.source)}<b>${esc(r.kind)}</b> ${esc(r.summary)}</span></li>`).join("") : `<li class="feed-empty">No decision yet on this axis: the city is calm here.</li>`;
  }
  function updateLiveStrip() {
    const host = $("ov-live"); if (!host) return;
    const m = S.cb.map;
    const html = !m || !m.zones ? `<div class="feed-empty">Live Twin: waiting for the City Brain orchestrator…</div>`
      : `<div class="tw-strip-head"><div class="zb-sum">${zbSummary(m)}</div><a class="btn ghost" href="#/city">City</a></div>${zbBoard(m)}`;
    if (host._html !== html) { host.innerHTML = html; host._html = html; }
  }


  // ------------------------------------------------------------------ mount and refresh
  function mount() {
    window.removeEventListener("resize", onResize);
    const { view, sub } = S.route;
    if (view === "overview") mountOverview();
    else if (view === "city") mountCity();
    else if (view === "emergency") mountEmergency();
    else if (DOMAINS[view]) mountDomain(view, sub);
    else if (view === "agents") mountAgents();
    else if (view === "log") mountLog();
    renderNav(); refreshViews();
    $("content").focus({ preventScroll: true });
  }
  function refreshViews() {
    const { view, sub } = S.route;
    if (view === "overview") { updateOverview(); renderScen(); updateLiveStrip(); }
    if (view === "city") updateCity();
    if (view === "emergency") updateEmergency();
    if (DOMAINS[view]) {
      updateDomainHead(view);
      if (sub === "live") ({ waste: updateWaste, air: updateAir, energy: updateEnergy, transport: updateTransport })[view]();
      if (sub === "twin") updateTwinDomain(view);
    }
    if (view === "log") updateLog();
  }

  let tick = 0;
  async function poll() {
    tick++;
    const { view, sub } = S.route;
    const needWA = view === "overview" || view === "waste" || view === "air";
    const needEN = view === "overview" || view === "energy";
    const needTR = view === "overview" || view === "transport";
    const jobs = [
      getJSON("/api/overview").then(v => { S.overview = v; S.lastOk = Date.now(); }),
      getJSON(`/api/feed?after=${S.feedLast}&limit=500`).then(v => { if (v.last < S.feedLast) S.feed = []; const gone = new Set(v.items.map(i => i.replaces).filter(Boolean)); S.feed = S.feed.filter(i => !gone.has(i.seq)).concat(v.items).slice(-3000); S.feedLast = v.last; }),
    ];
    if (needWA && (tick % 2 === 0 || !S.wa)) jobs.push(getJSON("/api/waste_air").then(v => { S.wa = v; }));
    if (needEN) jobs.push(getJSON("/api/energy").then(v => { S.en = v; }));
    if (needTR && (tick % 2 === 0 || !S.tr)) jobs.push(getJSON("/api/transport").then(v => { S.tr = v; }));
    if (needTR && !S.world) jobs.push(getJSON("/api/transport/world").then(v => { if (v && v.bbox) S.world = v; }));
    if (view === "transport" && sub === "live" && tick % 3 === 0) jobs.push(loadTestbook());
    if (!S.config) jobs.push(getJSON("/api/config").then(v => { S.config = v; }));
    if (view === "overview") jobs.push(getJSON("/api/scenarios").then(v => { S.scen = v; }));
    jobs.push(pollBrain(view, tick));
    if (tick % 2 === 0 || !S.running) jobs.push(getJSON("/api/scenarios/running").then(v => { S.running = v.running || []; }));
    await Promise.allSettled(jobs);
    renderStop();
    if (DOMAINS[view] && sub !== "live") { renderNav(); updateDomainHead(view); }
    else { renderNav(); refreshViews(); }
    setLive();
    setTimeout(poll, 1000);
  }

  function clock() { $("clock").textContent = new Date().toLocaleTimeString([], { hour12: false }); setLive(); }
  $("theme").addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
    const next = cur === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("cb-theme", next); } catch (e) {}
    refreshViews();
  });

  S.route = parseRoute();
  mount();
  poll();
  setInterval(clock, 1000); clock();
})();
