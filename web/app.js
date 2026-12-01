/* FraudShield dashboard. Plain JavaScript, no build step. */
"use strict";
(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const content = $("#content");
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

  // ------------------------------------------------------------------ format
  const nf = new Intl.NumberFormat("en-US");
  const fmt = {
    int: (n) => (n == null ? "–" : nf.format(Math.round(n))),
    money: (n) => (n == null ? "–" : "$" + nf.format(Math.round(n))),
    money2: (n) => (n == null ? "–" : "$" + Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })),
    pct: (n, d = 1) => (n == null || isNaN(n) ? "–" : (100 * n).toFixed(d) + "%"),
    // Browsers round timers to ~0.1 ms, so tiny in-browser latencies show as "< 0.1 ms".
    ms: (n) => (n == null ? "–" : n < 0.1 ? "< 0.1 ms" : n < 1 ? n.toFixed(2) + " ms" : n.toFixed(1) + " ms"),
    simTime: (ts) => new Date(ts * 1000).toISOString().slice(11, 19),
    simDate: (ts) => new Date(ts * 1000).toISOString().slice(0, 16).replace("T", " "),
    clock: (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
    cat: (c) => String(c || "").replace(/_/g, " "),
  };
  const scoreColor = (s) => (s >= 80 ? "var(--chart-block)" : s >= 45 ? "var(--chart-review)" : "var(--chart-allow)");
  const scoreCell = (s) =>
    `<span class="score"><span class="bar"><i style="width:${s}%;background:${scoreColor(s)}"></i></span>${s}</span>`;
  const badge = (v, cls = v) => `<span class="badge ${esc(cls)}">${esc(v)}</span>`;
  const truthBadge = (t) => (t ? badge("fraud") : badge("genuine"));
  const labelBadge = (l) => (l == null ? `<span class="faint small">no outcome yet</span>` : badge(l ? "fraud" : "genuine"));

  // --------------------------------------------------------------------- api
  const token = () => {
    try { return localStorage.getItem("fraudshield-token") || ""; } catch { return ""; }
  };
  async function call(method, path, body) {
    if (window.FS_DEMO) return window.FS_DEMO.call(method, path, body); // static demo: engine runs in the browser
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (method !== "GET" && token()) headers.Authorization = "Bearer " + token();
    const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null;
    try { data = await res.json(); } catch { /* empty */ }
    if (!res.ok) {
      const detail = data && data.detail;
      const msg = Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail || res.statusText;
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  }
  const api = {
    get: (p) => call("GET", p),
    post: (p, b = {}) => call("POST", p, b),
    put: (p, b) => call("PUT", p, b),
    del: (p) => call("DELETE", p),
  };

  let toastTimer;
  function toast(msg, isError = false) {
    const t = $("#toast");
    t.textContent = msg;
    t.className = "toast" + (isError ? " error" : "");
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (t.hidden = true), isError ? 6000 : 3000);
  }
  async function act(btn, fn, okMsg) {
    if (btn) btn.disabled = true;
    try {
      const r = await fn();
      if (okMsg) toast(typeof okMsg === "function" ? okMsg(r) : okMsg);
      return r;
    } catch (e) {
      toast(e.status === 401 ? "This server needs an API token for changes. Set it on the Scoring API page." : e.message, true);
      return null;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ------------------------------------------------------------------ charts
  const NS = "http://www.w3.org/2000/svg";
  // Round an axis maximum up to 1, 2, 4, 5 or 8 x 10^n, and pick 4 or 5 gridline steps
  // so every gridline lands on a round number.
  function niceAxis(v) {
    if (v <= 0) return { max: 1, n: 5 };
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 4, 5, 8, 10]) if (m * p >= v - 1e-12) return { max: m * p, n: m === 1 || m === 5 || m === 10 ? 5 : 4 };
    return { max: 10 * p, n: 5 };
  }
  function stackedBars(el, series, keys, colors, { height = 170, labelEvery = 30, xLabel } = {}) {
    const w = Math.max(el.clientWidth, 280);
    const padL = 34, padB = 20, padT = 6;
    const ax = niceAxis(Math.max(4, ...series.map((s) => keys.reduce((a, k) => a + (s[k] || 0), 0))));
    const max = ax.max;
    const bw = (w - padL) / series.length;
    let svg = `<svg class="chart" viewBox="0 0 ${w} ${height}" height="${height}" role="img" aria-label="Payments per second, last two minutes">`;
    for (let i = 0; i <= ax.n; i++) {
      const y = padT + ((height - padT - padB) * i) / ax.n;
      svg += `<line class="grid-line" x1="${padL}" x2="${w}" y1="${y}" y2="${y}"/><text x="${padL - 6}" y="${y + 4}" text-anchor="end">${fmt.int(max * (1 - i / ax.n))}</text>`;
    }
    const plotH = height - padT - padB;
    series.forEach((s, i) => {
      let y = height - padB;
      const x = padL + i * bw;
      const tip = keys.map((k) => `${k}: ${s[k] || 0}`).join(", ");
      keys.forEach((k, j) => {
        const h = ((s[k] || 0) / max) * plotH;
        if (h > 0) {
          y -= h;
          svg += `<rect x="${x + 0.5}" y="${y}" width="${Math.max(bw - 1, 1)}" height="${h}" fill="${colors[j]}"><title>${esc(tip)}</title></rect>`;
        }
      });
      if (xLabel && i % labelEvery === 0) svg += `<text x="${x}" y="${height - 5}">${esc(xLabel(s, i))}</text>`;
    });
    el.innerHTML = svg + "</svg>";
  }
  function lineChart(el, lines, labels, { height = 190, yMax, yFmt = (v) => v, yMin = 0 } = {}) {
    const w = Math.max(el.clientWidth, 280);
    const padL = 44, padB = 22, padT = 8, padR = 8;
    const all = lines.flatMap((l) => l.values).filter((v) => v != null);
    const ax = yMax != null ? { max: yMax, n: 4 } : niceAxis(Math.max(...all, 0.0001));
    const max = ax.max;
    const n = Math.max(labels.length, 2);
    const X = (i) => padL + ((w - padL - padR) * i) / (n - 1);
    const Y = (v) => padT + (height - padT - padB) * (1 - (v - yMin) / (max - yMin));
    let svg = `<svg class="chart" viewBox="0 0 ${w} ${height}" height="${height}" role="img">`;
    for (let i = 0; i <= ax.n; i++) {
      const v = yMin + ((max - yMin) * i) / ax.n;
      svg += `<line class="grid-line" x1="${padL}" x2="${w - padR}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${padL - 6}" y="${Y(v) + 4}" text-anchor="end">${esc(yFmt(v))}</text>`;
    }
    const step = Math.ceil(labels.length / 6);
    labels.forEach((lab, i) => {
      if (i % step === 0) svg += `<text x="${X(i)}" y="${height - 5}" text-anchor="middle">${esc(lab)}</text>`;
    });
    for (const l of lines) {
      const pts = l.values.map((v, i) => (v == null ? null : `${X(i)},${Y(v)}`)).filter(Boolean);
      if (pts.length) svg += `<polyline fill="none" stroke="${l.color}" stroke-width="2.2" stroke-linejoin="round" ${l.dash ? 'stroke-dasharray="5 4"' : ""} points="${pts.join(" ")}"/>`;
      l.values.forEach((v, i) => {
        if (v != null) svg += `<circle cx="${X(i)}" cy="${Y(v)}" r="3" fill="${l.color}"><title>${esc(l.name)} · ${esc(labels[i])}: ${esc(yFmt(v))}</title></circle>`;
      });
    }
    el.innerHTML = svg + "</svg>";
  }
  function groupedBars(el, labels, sets, { height = 200, yFmt = (v) => fmt.pct(v, 0) } = {}) {
    const w = Math.max(el.clientWidth, 280);
    const padL = 40, padB = 46, padT = 8;
    const ax = niceAxis(Math.max(...sets.flatMap((s) => s.values), 0.0001));
    const max = ax.max;
    const gw = (w - padL) / labels.length;
    const bw = Math.min(26, (gw - 6) / sets.length);
    const plotH = height - padT - padB;
    let svg = `<svg class="chart" viewBox="0 0 ${w} ${height}" height="${height}" role="img">`;
    for (let i = 0; i <= ax.n; i++) {
      const y = padT + (plotH * i) / ax.n;
      svg += `<line class="grid-line" x1="${padL}" x2="${w}" y1="${y}" y2="${y}"/><text x="${padL - 6}" y="${y + 4}" text-anchor="end">${esc(yFmt(max * (1 - i / ax.n)))}</text>`;
    }
    labels.forEach((lab, i) => {
      const gx = padL + i * gw + (gw - bw * sets.length) / 2;
      sets.forEach((s, j) => {
        const h = (s.values[i] / max) * plotH;
        svg += `<rect x="${gx + j * bw}" y="${padT + plotH - h}" width="${bw - 2}" height="${h}" rx="2" fill="${s.color}"><title>${esc(lab)} · ${esc(s.name)}: ${esc(yFmt(s.values[i]))}</title></rect>`;
      });
      const short = lab.length > 12 ? lab.slice(0, 11) + "…" : lab;
      svg += `<text transform="translate(${padL + i * gw + gw / 2},${height - padB + 12}) rotate(30)" text-anchor="start">${esc(short)}</text>`;
    });
    el.innerHTML = svg + "</svg>";
  }

  // ------------------------------------------------------------------ router
  let cleanup = [];
  // Background refreshes: a failed poll (server restarting) is retried on the next tick.
  const every = (fn, ms) => {
    const id = setInterval(() => Promise.resolve().then(fn).catch(() => {}), ms);
    cleanup.push(() => clearInterval(id));
  };
  const routes = {
    "": ["Live", viewLive],
    payments: ["Payments", viewPayments],
    payment: ["Payment", viewPayment],
    reviews: ["Review queue", viewReviews],
    monitoring: ["Model monitoring", viewMonitoring],
    rules: ["Rules", viewRules],
    models: ["Models & rollout", viewModels],
    api: ["Scoring API", viewApi],
  };
  async function route() {
    cleanup.forEach((f) => f());
    cleanup = [];
    const [, name = "", ...rest] = location.hash.replace(/^#/, "").split("/");
    const [title, view] = routes[name] || routes[""];
    $("#page-title").textContent = title;
    document.title = `${title} · FraudShield`;
    $$("#menu a").forEach((a) => a.classList.toggle("active", a.dataset.route === (name || "live") || (name === "payment" && a.dataset.route === "payments")));
    $("#side").classList.remove("open");
    $("#scrim").classList.remove("open");
    window.scrollTo(0, 0);
    try {
      await view(...rest.map(decodeURIComponent));
    } catch (e) {
      if (e.status === 503) return bootScreen();
      content.innerHTML = `<div class="card empty">Could not load this page: ${esc(e.message)}</div>`;
    }
  }
  window.addEventListener("hashchange", route);

  async function bootScreen() {
    content.innerHTML = `<div class="boot card"><div class="spinner"></div><h2>Starting FraudShield</h2>
      <p class="muted" id="boot-msg">Generating a day of simulated payments and training the first model. This takes under a minute, only on first start.</p></div>`;
    const id = setInterval(async () => {
      try {
        const h = await api.get("/health");
        if (h.status === "ok") { clearInterval(id); route(); }
        else if (h.status === "error") { clearInterval(id); $("#boot-msg").textContent = "Startup failed: " + h.error; }
        else if (h.log && h.log.length) $("#boot-msg").textContent = h.log[h.log.length - 1];
      } catch { /* server restarting */ }
    }, 1500);
    cleanup.push(() => clearInterval(id));
  }

  // ----------------------------------------------------------- global chrome
  let lastStats = null;
  async function refreshChrome() {
    try {
      const s = await api.get("/api/stats");
      lastStats = s;
      const pill = $("#sim-pill");
      pill.textContent = s.simulator.running ? `Streaming · ${fmt.int(s.tps)}/s` : "Paused";
      pill.classList.toggle("on", s.simulator.running);
      $("#nav-reviews").textContent = s.pending_reviews ? fmt.int(s.pending_reviews) : "";
      let chip = `Live model <b>${esc(s.champion)}</b>`;
      if (s.challenger) chip += ` · ${esc(s.challenger)} in ${esc(s.challenger_stage)}${s.challenger_stage === "canary" ? " " + s.challenger_pct + "%" : ""}`;
      if (s.training) chip += " · training…";
      $("#model-chip").innerHTML = chip;
    } catch { /* boot screen handles it */ }
  }
  async function refreshDriftDot() {
    try {
      const m = await api.get("/api/monitoring");
      $("#nav-drift").className = "dot " + (m.status === "drift" || m.status === "warning" ? m.status : "");
    } catch { /* ignore */ }
  }
  setInterval(refreshChrome, 2000);
  setInterval(refreshDriftDot, 10000);

  // ==================================================================== LIVE
  async function viewLive() {
    await api.get("/api/stats");
    content.innerHTML = `
      <div class="grid kpis" id="kpis"></div>
      <div class="grid cols-2">
        <div class="grid">
          <div class="card">
            <div class="card-head"><h2>Decisions per second</h2><span class="sub">last 2 minutes</span>
              <div class="right legend"><span style="--c:var(--chart-allow)">allow</span><span style="--c:var(--chart-review)">review</span><span style="--c:var(--chart-block)">block</span></div></div>
            <div id="traffic"></div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Live payments</h2><span class="sub">newest first · click a row to see why</span></div>
            <div class="table-wrap"><table>
              <thead><tr><th>Time (sim)</th><th>Card</th><th class="num">Amount</th><th>Merchant</th><th>Country</th><th>Risk</th><th>Decision</th><th>Main reason</th><th class="num">Latency</th></tr></thead>
              <tbody id="feed"></tbody></table></div>
          </div>
        </div>
        <div class="grid" style="align-content:start">
          <div class="card">
            <div class="card-head"><h2>Simulator</h2><span class="sub">fake payments, real decisions</span></div>
            <div class="controls">
              <div class="control-row">
                <button class="btn" id="run-btn"></button>
                <button class="btn danger" id="attack-btn">⚡ Launch fraud attack</button>
              </div>
              <div class="slider"><span class="small muted">Speed</span><input type="range" id="rate" min="5" max="200" step="5"><b id="rate-val" class="small"></b></div>
              <div class="control-row">
                <button class="btn" id="pattern-btn"></button>
              </div>
              <p class="small faint" style="margin:0" id="pattern-help"></p>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Model health</h2><a class="right small" href="#/monitoring">Details →</a></div>
            <div id="health"><div class="faint small">Loading…</div></div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Activity</h2></div>
            <ul class="events" id="events"></ul>
          </div>
        </div>
      </div>`;

    let lastFeed = 0;
    const feed = $("#feed");
    feed.addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-id]");
      if (tr) location.hash = "#/payment/" + encodeURIComponent(tr.dataset.id);
    });

    const renderKpis = (s) => {
      const caughtRate = s.fraud_total ? s.fraud_caught / s.fraud_total : null;
      const tiles = [
        ["Payments / second", fmt.int(s.tps), `${fmt.int(s.total)} scored in total`, ""],
        ["Blocked", fmt.int(s.decisions.block), fmt.pct(s.total ? s.decisions.block / s.total : 0, 2) + " of payments", ""],
        ["Sent to review", fmt.int(s.decisions.review), `${fmt.int(s.pending_reviews)} waiting for an analyst`, s.pending_reviews > 50 ? "warn" : ""],
        ["Fraud stopped", fmt.pct(caughtRate), `${fmt.int(s.fraud_caught)} of ${fmt.int(s.fraud_total)} fraud payments`, "good"],
        ["Money protected", fmt.money(s.money_saved), `${fmt.money(s.money_lost)} fraud got through`, "good"],
        ["Genuine customers blocked", fmt.int(s.false_blocks), `${fmt.money(s.genuine_blocked_amount)} of good sales`, s.false_blocks ? "bad" : ""],
        ["Decision latency p99", fmt.ms(s.latency.p99), `p50 ${fmt.ms(s.latency.p50)} · target < 50 ms`, ""],
      ];
      $("#kpis").innerHTML = tiles
        .map(([l, v, h, c]) => `<div class="card kpi ${c}"><div class="label">${l}</div><div class="value">${v}</div><div class="hint">${h}</div></div>`)
        .join("");
    };
    const renderControls = (s) => {
      const sim = s.simulator;
      $("#run-btn").textContent = sim.running ? "⏸ Pause stream" : "▶ Start stream";
      $("#rate").value = sim.rate;
      $("#rate-val").textContent = `${fmt.int(sim.rate)}/s`;
      const ab = $("#attack-btn");
      ab.textContent = sim.attack ? "⚡ Attack in progress…" : "⚡ Launch fraud attack";
      ab.disabled = sim.attack;
      const pb = $("#pattern-btn");
      pb.textContent = sim.new_pattern ? "■ Stop the new fraud pattern" : "☣ Start a new fraud pattern";
      pb.classList.toggle("on", sim.new_pattern);
      $("#pattern-help").textContent = sim.new_pattern
        ? "A crypto mule ring is active. The live model was never trained on it, so watch recall fall, drift get detected, and a new model get trained, tested in shadow and rolled out."
        : "The attack is a card-testing wave the model knows. The new pattern is one it has never seen: use it to watch the platform heal itself.";
    };
    const tick = async () => {
      const [s, f] = await Promise.all([api.get("/api/stats"), api.get("/api/feed?after=" + lastFeed)]);
      renderKpis(s);
      if (!$("#rate").matches(":active")) renderControls(s);
      stackedBars($("#traffic"), s.series, ["allow", "review", "block"], ["var(--chart-allow)", "var(--chart-review)", "var(--chart-block)"], {
        labelEvery: 30,
        xLabel: (p) => (p.ago ? `-${p.ago}s` : "now"),
      });
      const items = f.items.slice(-25);
      if (items.length) {
        lastFeed = items[items.length - 1].processed_at;
        const html = items
          .reverse()
          .map(
            (r) => `<tr class="link flash" data-id="${esc(r.txn_id)}"><td class="mono small">${fmt.simTime(r.ts)}</td><td class="mono small">${esc(r.card_id)}</td>
            <td class="num">${fmt.money2(r.amount)}</td><td>${esc(fmt.cat(r.merchant_category))}</td><td>${esc(r.country)}</td>
            <td>${scoreCell(r.score)}</td><td>${badge(r.decision)}${r.route === "canary" ? ` <span class="badge canary" title="Decided by the canary model">${esc(r.model_version)}</span>` : ""}</td>
            <td class="small muted">${esc(r.decision === "allow" && r.score < 20 ? "Looks like normal behaviour" : r.top_reason || "–")}</td><td class="num small faint">${fmt.ms(r.latency_ms)}</td></tr>`
          )
          .join("");
        feed.insertAdjacentHTML("afterbegin", html);
        while (feed.children.length > 40) feed.lastElementChild.remove();
      }
    };
    const slow = async () => {
      const [ev, mon, models] = await Promise.all([api.get("/api/events?limit=25"), api.get("/api/monitoring"), api.get("/api/models")]);
      $("#events").innerHTML = ev.items.length
        ? ev.items.map((e) => `<li><time>${fmt.clock(e.ts)}</time><span class="k-${esc(e.kind)}">${esc(e.message)}</span></li>`).join("")
        : `<li class="faint">No activity yet.</li>`;
      $("#health").innerHTML = healthBox(mon, models);
    };
    $("#run-btn").addEventListener("click", (e) => act(e.target, () => api.post("/api/simulator", { running: !lastStats.simulator.running }).then(tick)));
    $("#attack-btn").addEventListener("click", (e) => act(e.target, () => api.post("/api/simulator", { attack: true }).then(tick), "Fraud attack launched: watch the block rate jump."));
    $("#pattern-btn").addEventListener("click", (e) =>
      act(e.target, () => api.post("/api/simulator", { new_pattern: !lastStats.simulator.new_pattern }).then(tick).then(slow))
    );
    $("#rate").addEventListener("input", (e) => ($("#rate-val").textContent = `${e.target.value}/s`));
    $("#rate").addEventListener("change", (e) => act(null, () => api.post("/api/simulator", { rate: Number(e.target.value) })));
    await refreshChrome();
    await tick();
    slow();
    every(tick, 1000);
    every(slow, 4000);
  }

  function healthBox(mon, models) {
    const champ = models.items.find((m) => m.stage === "champion");
    const chal = models.comparison;
    const st = mon.status === "warming_up" ? "stable" : mon.status;
    const statusText = {
      stable: "Stable: live data looks like the training data and performance is on target.",
      warning: "Warning: live data is starting to differ from the training data.",
      drift: "Drift detected: the model is getting worse at catching fraud.",
    }[st];
    let html = `<div class="status-box ${st}"><b>${badge(mon.status === "warming_up" ? "warming up" : mon.status, st)}</b> ${esc(statusText)}</div>
      <div style="margin-top:10px">
      <div class="metric-line"><span>Live model</span><b>${esc(champ ? champ.version : "–")}</b></div>`;
    if (mon.performance && mon.performance.rows) {
      html += `<div class="metric-line"><span>Fraud attacks caught, recent outcomes</span><b>${fmt.pct(mon.performance.card_recall, 0)}</b></div>
        <div class="metric-line"><span>Baseline when this model went live</span><b>${mon.train_recall == null ? "measuring…" : fmt.pct(mon.train_recall, 0)}</b></div>
        <div class="metric-line"><span>Biggest data shift (PSI)</span><b>${esc(mon.worst_feature)} ${Number(mon.worst_psi).toFixed(3)}</b></div>`;
    }
    html += "</div>";
    if (models.training) html += `<div class="status-box" style="margin-top:10px">⏳ ${esc(models.training_status || "Training a new model…")}</div>`;
    if (chal) {
      html += `<div class="status-box" style="margin-top:10px">Challenger <b>${esc(chal.challenger)}</b> ${badge(chal.stage === "canary" ? `canary ${chal.traffic_pct}%` : "shadow", chal.stage)}<br><span class="small muted">${esc(chal.why)}</span></div>`;
    }
    return html;
  }

  // ================================================================ PAYMENTS
  async function viewPayments() {
    const params = new URLSearchParams(sessionStorage.getItem("fs-payments-filter") || "");
    content.innerHTML = `
      <div class="card">
        <form class="filters" id="filters">
          <input type="text" name="q" placeholder="Payment, card or device id" value="${esc(params.get("q") || "")}" aria-label="Search">
          <select name="decision" aria-label="Decision"><option value="">Any decision</option><option>allow</option><option>review</option><option>block</option></select>
          <select name="label" aria-label="Outcome"><option value="">Any outcome</option><option value="fraud">Confirmed fraud</option><option value="genuine">Confirmed genuine</option><option value="pending">Waiting for review</option><option value="none">No outcome yet</option></select>
          <select name="truth" aria-label="Simulation truth"><option value="">Any truth (simulation)</option><option value="fraud">Truly fraud</option><option value="genuine">Truly genuine</option></select>
          <select name="category" aria-label="Category" id="f-cat"><option value="">Any merchant</option></select>
          <input type="number" name="min_score" min="0" max="100" placeholder="Min risk" value="${esc(params.get("min_score") || "")}" style="width:100px" aria-label="Minimum risk">
          <button class="btn primary">Filter</button>
          <button class="btn" type="button" id="reset">Reset</button>
        </form>
        <div class="table-wrap"><table>
          <thead><tr><th>Time (sim)</th><th>Payment</th><th>Card</th><th class="num">Amount</th><th>Merchant</th><th>Country</th><th>Risk</th><th>Decision</th><th>Outcome</th><th title="Ground truth from the simulator, which a real bank would not know">Truth (sim)</th><th>Model</th></tr></thead>
          <tbody id="rows"><tr><td colspan="11" class="empty">Loading…</td></tr></tbody></table></div>
        <div class="pager"><span class="small muted" id="count"></span><button class="btn sm" id="prev">← Newer</button><button class="btn sm" id="next">Older →</button></div>
      </div>`;
    const meta = await api.get("/api/meta");
    $("#f-cat").innerHTML += meta.categories.map((c) => `<option value="${c}">${esc(fmt.cat(c))}</option>`).join("");
    const form = $("#filters");
    for (const k of ["decision", "label", "truth", "category"]) form.elements[k].value = params.get(k) || "";
    let offset = 0;
    const load = async () => {
      const p = new URLSearchParams();
      for (const [k, v] of new FormData(form)) if (v) p.set(k, v);
      sessionStorage.setItem("fs-payments-filter", p.toString());
      p.set("offset", offset);
      p.set("limit", 50);
      const d = await api.get("/api/transactions?" + p);
      $("#rows").innerHTML = d.items.length
        ? d.items
            .map(
              (r) => `<tr class="link" data-id="${esc(r.txn_id)}"><td class="mono small">${fmt.simDate(r.ts)}</td><td class="mono small">${esc(r.txn_id)}</td><td class="mono small">${esc(r.card_id)}</td>
              <td class="num">${fmt.money2(r.amount)}</td><td>${esc(fmt.cat(r.merchant_category))}</td><td>${esc(r.country)}</td><td>${scoreCell(r.score)}</td><td>${badge(r.decision)}</td>
              <td>${r.label == null ? (r.decision === "review" ? badge("pending", "review") : `<span class="faint small">–</span>`) : labelBadge(r.label)}</td><td>${truthBadge(r.truth_fraud)}</td><td class="small">${esc(r.model_version)}</td></tr>`
            )
            .join("")
        : `<tr><td colspan="11" class="empty">No payments match these filters.</td></tr>`;
      $("#count").textContent = `${offset + 1}–${offset + d.items.length} of ${d.total > 10000 ? "10,000+" : fmt.int(d.total)}`;
      $("#prev").disabled = offset === 0;
      $("#next").disabled = offset + d.items.length >= d.total;
    };
    form.addEventListener("submit", (e) => { e.preventDefault(); offset = 0; load(); });
    $("#reset").addEventListener("click", () => { form.reset(); offset = 0; load(); });
    $("#prev").addEventListener("click", () => { offset = Math.max(0, offset - 50); load(); });
    $("#next").addEventListener("click", () => { offset += 50; load(); });
    $("#rows").addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-id]");
      if (tr) location.hash = "#/payment/" + encodeURIComponent(tr.dataset.id);
    });
    await load();
  }

  // ================================================================= PAYMENT
  async function viewPayment(id) {
    const r = await api.get("/api/transactions/" + encodeURIComponent(id));
    $("#page-title").textContent = "Payment " + r.txn_id;
    const modelReasons = r.reasons.filter((x) => x.kind === "model");
    const ruleReasons = r.reasons.filter((x) => x.kind === "rule");
    const maxImpact = Math.max(...(r.contributions || []).map((c) => Math.abs(c.impact)), 0.01);
    const verdict = {
      block: "Blocked: the payment was stopped.",
      review: "Sent to review: an analyst decides.",
      allow: "Allowed: the payment went through.",
    }[r.decision];
    content.innerHTML = `
      <p><a href="#/payments">← All payments</a></p>
      <div class="grid cols-2">
        <div class="grid">
          <div class="card">
            <div class="detail-head">
              <div><div class="big-score" style="color:${scoreColor(r.score)}">${r.score}</div><div class="small muted">risk score / 100</div></div>
              <div><div>${badge(r.decision)} <b>${esc(verdict)}</b></div>
              <div class="small muted" style="margin-top:4px">Model ${esc(r.model_version)} gave ${r.model_score}${r.score !== r.model_score ? `, rules moved it to ${r.score}` : ""}. Decided in ${fmt.ms(r.latency_ms)}${r.route === "canary" ? " by the canary model" : ""}.</div></div>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Why this decision</h2><span class="sub">what pushed the risk up</span></div>
            ${modelReasons.length || ruleReasons.length ? `<ul class="reason-list">
              ${modelReasons.map((x) => `<li class="reason"><span><span class="lab">${esc(x.label)}</span> <span class="val">· ${esc(x.value)}</span></span><span class="share">${x.share}% of the risk</span><span class="meter"><i style="width:${x.share}%"></i></span></li>`).join("")}
              ${ruleReasons.map((x) => `<li class="reason rule"><span><span class="lab">Rule: ${esc(x.label)}</span> <span class="val">· ${x.mode === "shadow" ? "shadow rule, did not affect the decision" : esc(x.action === "add_points" ? `${x.points > 0 ? "+" : ""}${x.points} points` : x.action)}</span></span><span class="share">${esc(x.mode)}</span></li>`).join("")}
            </ul>` : `<p class="muted">Nothing raised the risk: this payment looks like the customer's normal behaviour.</p>`}
            ${r.lowering && r.lowering.length ? `<h3 style="margin:16px 0 6px">What made it look safer</h3><div class="chips">${r.lowering.map((x) => `<span class="chip">${esc(x.label)} · <b>${esc(x.value)}</b></span>`).join("")}</div>` : ""}
          </div>
          <div class="card">
            <div class="card-head"><h2>Model contributions</h2><span class="sub">log-odds per feature · red raises risk, green lowers it · they add up exactly to the model score</span></div>
            <div>${(r.contributions || []).map((c) => {
              const w = (Math.abs(c.impact) / maxImpact) * 50;
              const pos = c.impact > 0;
              return `<div class="psi-row" style="cursor:default;grid-template-columns:minmax(120px,1.2fr) 2fr 64px"><span class="small">${esc(c.label)} <span class="faint">(${esc(c.value)})</span></span>
                <span class="track" style="background:none"><i style="position:absolute;${pos ? "left:50%" : `right:50%`};width:${w}%;background:${pos ? "var(--chart-block)" : "var(--chart-allow)"}"></i><i style="position:absolute;left:50%;width:1px;background:var(--line);height:100%"></i></span>
                <span class="small mono" style="text-align:right">${c.impact > 0 ? "+" : ""}${c.impact.toFixed(2)}</span></div>`;
            }).join("")}</div>
          </div>
          <div class="card">
            <div class="card-head"><h2>Earlier payments on this card</h2></div>
            ${r.card_history.length ? `<div class="table-wrap"><table><thead><tr><th>Time (sim)</th><th class="num">Amount</th><th>Merchant</th><th>Country</th><th>Device</th><th>Risk</th><th>Decision</th></tr></thead><tbody>
            ${r.card_history.map((h) => `<tr class="link" data-id="${esc(h.txn_id)}"><td class="mono small">${fmt.simDate(h.ts)}</td><td class="num">${fmt.money2(h.amount)}</td><td>${esc(fmt.cat(h.merchant_category))}</td><td>${esc(h.country)}</td><td class="mono small">${esc(h.device_id)}${h.device_id === r.device_id ? "" : ` <span class="faint">(other)</span>`}</td><td>${scoreCell(h.score)}</td><td>${badge(h.decision)}</td></tr>`).join("")}
            </tbody></table></div>` : `<p class="muted">No earlier payments stored for this card.</p>`}
          </div>
        </div>
        <div class="grid" style="align-content:start">
          ${r.decision === "review" && r.label == null ? `<div class="card"><div class="card-head"><h2>Analyst decision</h2></div>
            <p class="small muted" style="margin-top:0">Your answer becomes a training label for the next model.</p>
            <div class="control-row"><button class="btn danger" data-label="fraud">Fraud</button><button class="btn good" data-label="genuine">Genuine</button></div></div>` : ""}
          <div class="card"><div class="card-head"><h2>Payment</h2></div>
            <dl class="kv">
              <dt>Payment id</dt><dd class="mono">${esc(r.txn_id)}</dd>
              <dt>Time (sim)</dt><dd>${fmt.simDate(r.ts)} UTC</dd>
              <dt>Amount</dt><dd>${fmt.money2(r.amount)} ${esc(r.currency)}</dd>
              <dt>Card</dt><dd class="mono">${esc(r.card_id)}</dd>
              <dt>Merchant</dt><dd>${esc(fmt.cat(r.merchant_category))} · <span class="mono">${esc(r.merchant_id)}</span></dd>
              <dt>Country</dt><dd>${esc(r.country)}</dd>
              <dt>Device</dt><dd class="mono">${esc(r.device_id)}</dd>
              <dt>Channel</dt><dd>${esc(r.channel)}</dd>
            </dl></div>
          <div class="card"><div class="card-head"><h2>Outcome</h2></div>
            <dl class="kv"><dt>Known outcome</dt><dd>${labelBadge(r.label)}${r.label_source ? ` <span class="small faint">via ${esc(r.label_source.replace("_", " "))}</span>` : ""}</dd>
            ${r.review_note ? `<dt>Note</dt><dd>${esc(r.review_note)}</dd>` : ""}
            ${r.shadow_version ? `<dt>${r.route === "canary" ? "Live model" : "Shadow model"} ${esc(r.shadow_version)}</dt><dd>would have said ${badge(r.shadow_decision)} (${r.shadow_score})</dd>` : ""}
            </dl>
            <div class="truth" style="margin-top:12px"><b>Simulation truth:</b> ${truthBadge(r.truth_fraud)} ${r.truth_fraud ? `· ${esc(r.pattern.replace(/_/g, " "))}` : ""}<br><span class="small muted">${esc(r.pattern_description)}. A real bank would not know this; it is shown so you can judge the model.</span></div>
          </div>
          <div class="card"><div class="card-head"><h2>Features at decision time</h2></div>
            <dl class="kv small">${Object.entries(r.features).filter(([k, v]) => !k.startsWith("cat_") || v).map(([k, v]) => `<dt class="mono">${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div>
        </div>
      </div>`;
    $$("[data-label]").forEach((b) =>
      b.addEventListener("click", () =>
        act(b, () => api.post(`/api/reviews/${encodeURIComponent(r.txn_id)}`, { label: b.dataset.label }), "Saved. Thanks!").then((ok) => ok && viewPayment(id))
      )
    );
    $$("tr[data-id]").forEach((tr) => tr.addEventListener("click", () => (location.hash = "#/payment/" + encodeURIComponent(tr.dataset.id))));
  }

  // ================================================================= REVIEWS
  async function viewReviews() {
    content.innerHTML = `
      <div class="grid cols-2">
        <div class="card">
          <div class="card-head"><h2>Waiting for a decision</h2><span class="sub" id="pending-count"></span>
            <div class="right"><button class="btn" id="auto">🤖 Let the simulated analyst decide all</button></div></div>
          <p class="small muted" style="margin-top:0">These payments were risky enough to hold, but not certain enough to block. Each answer becomes a label for retraining.</p>
          <div class="queue" id="queue"></div>
        </div>
        <div class="grid" style="align-content:start">
          <div class="card"><div class="card-head"><h2>Review results</h2></div><div id="summary"></div></div>
          <div class="card"><div class="card-head"><h2>Recently resolved</h2></div><div id="recent"></div></div>
        </div>
      </div>`;
    const load = async () => {
      const d = await api.get("/api/reviews?limit=40");
      $("#pending-count").textContent = `${fmt.int(d.pending)} pending`;
      $("#queue").innerHTML = d.items.length
        ? d.items
            .map(
              (r) => `<div class="card queue-item" data-id="${esc(r.txn_id)}"><div>
                <div><a href="#/payment/${encodeURIComponent(r.txn_id)}" class="mono small">${esc(r.txn_id)}</a> · <b>${fmt.money2(r.amount)}</b> · ${esc(fmt.cat(r.merchant_category))} · ${esc(r.country)} · ${esc(r.channel)} · risk ${scoreCell(r.score)}</div>
                <div class="chips">${r.reasons.slice(0, 4).map((x) => `<span class="chip">${esc(x.label)}${x.value ? ` · <b>${esc(x.value)}</b>` : ""}</span>`).join("")}</div></div>
                <div class="actions"><button class="btn danger sm" data-label="fraud">Fraud</button><button class="btn good sm" data-label="genuine">Genuine</button></div></div>`
            )
            .join("")
        : `<div class="empty">The queue is empty. 🎉</div>`;
      const s = d.summary || {};
      $("#summary").innerHTML = `<div class="metric-line"><span>Reviewed</span><b>${fmt.int(s.n)}</b></div>
        <div class="metric-line"><span>Turned out to be fraud</span><b>${fmt.int(s.fraud)}</b></div>
        <div class="metric-line"><span>Turned out to be genuine</span><b>${fmt.int(s.genuine)}</b></div>
        <div class="metric-line"><span>Decided by you (not simulated)</span><b>${fmt.int(s.by_analyst)}</b></div>`;
      $("#recent").innerHTML = d.recent.length
        ? `<table><tbody>${d.recent.map((r) => `<tr class="link" data-go="${esc(r.txn_id)}"><td class="mono small">${esc(r.txn_id)}</td><td class="num">${fmt.money2(r.amount)}</td><td>${labelBadge(r.label)}</td><td class="small faint">${esc((r.label_source || "").replace("_", " "))}${r.label !== r.truth_fraud ? " ⚠ differs from truth" : ""}</td></tr>`).join("")}</tbody></table>`
        : `<p class="faint">Nothing resolved yet.</p>`;
    };
    $("#queue").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-label]");
      if (!b) return;
      const item = b.closest("[data-id]");
      act(b, () => api.post(`/api/reviews/${encodeURIComponent(item.dataset.id)}`, { label: b.dataset.label })).then((ok) => {
        if (ok) { item.remove(); refreshChrome(); }
      });
    });
    $("#recent").addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-go]");
      if (tr) location.hash = "#/payment/" + encodeURIComponent(tr.dataset.go);
    });
    $("#auto").addEventListener("click", (e) => act(e.target, () => api.post("/api/reviews/auto"), (r) => `Resolved ${r.resolved} reviews using the simulation truth.`).then(load));
    await load();
    every(load, 6000);
  }

  // ============================================================== MONITORING
  async function viewMonitoring() {
    let selected = null;
    content.innerHTML = `
      <div id="mon-status"></div>
      <div class="grid cols-even" style="margin-top:16px">
        <div class="card"><div class="card-head"><h2>Data drift by feature</h2><span class="sub">PSI · live window vs training data · click a feature</span></div><div id="psi"></div>
          <p class="small faint">PSI below 0.10 is stable, 0.10–0.25 a moderate shift, above 0.25 a significant shift.</p></div>
        <div class="card"><div class="card-head"><h2 id="dist-title">Distribution</h2><div class="right legend"><span style="--c:var(--chart-ref)">training</span><span style="--c:var(--accent)">live</span></div></div><div id="dist"></div></div>
      </div>
      <div class="grid cols-even" style="margin-top:16px">
        <div class="card"><div class="card-head"><h2>Fraud caught over time</h2><span class="sub">each point = 500 payments with a known outcome</span>
          <div class="right legend"><span style="--c:var(--chart-allow)">attacks (cards)</span><span style="--c:var(--accent)">fraud money</span><span style="--c:var(--chart-ref)">live baseline</span></div></div><div id="timeline"></div>
          <p class="small faint">An "attack" is one compromised card: a burst of ten card-testing payments counts once. A drop of ${"15"} points below the baseline triggers retraining.</p></div>
        <div class="card"><div class="card-head"><h2>False alarm rate</h2><span class="sub">genuine payments flagged</span></div><div id="fpr"></div></div>
      </div>
      <div class="grid cols-even" style="margin-top:16px">
        <div class="card"><div class="card-head"><h2>Model score distribution</h2><div class="right legend"><span style="--c:var(--chart-ref)">training</span><span style="--c:var(--accent)">live</span></div></div><div id="scores"></div></div>
        <div class="card"><div class="card-head"><h2>Where labels come from</h2></div><div id="labels"></div>
          <p class="small faint">In real life the truth arrives late: chargebacks after days, analyst reviews after minutes. Here, payments that were not held for review get their simulated outcome after 15 simulated minutes.</p></div>
      </div>`;
    const load = async () => {
      const m = await api.get("/api/monitoring");
      if (m.status === "warming_up") {
        $("#mon-status").innerHTML = `<div class="card status-box">Collecting live payments for model ${esc(m.model)} (${m.rows} so far). Monitoring starts at 200.</div>`;
        return;
      }
      const msg = {
        stable: "Live data matches what the model was trained on, and it catches fraud as well as it did in testing.",
        warning: "Some inputs are shifting. Nothing is broken yet, but keep an eye on it.",
        drift: m.recall_drop != null && m.recall_drop >= m.thresholds.recall_drop
          ? `The model now notices ${fmt.pct(m.performance.card_recall, 0)} of fraud attacks, down from ${fmt.pct(m.train_recall, 0)} when it went live. The inputs look much the same, so fraudsters changed behaviour (concept drift).`
          : `Inputs have shifted a lot (${esc(m.worst_feature)} PSI ${m.worst_psi.toFixed(2)}).`,
      }[m.status];
      $("#mon-status").innerHTML = `<div class="card status-box ${m.status}" style="display:flex;gap:16px;flex-wrap:wrap;align-items:center">
        <div>${badge(m.status)} <b>Model ${esc(m.model)}</b></div><div style="flex:1;min-width:240px">${msg}</div>
        <div class="small">${m.performance.rows ? `<b>${fmt.pct(m.performance.card_recall, 0)}</b> of fraud attacks caught · <b>${fmt.pct(m.performance.recall, 0)}</b> of fraud payments · <b>${fmt.pct(m.performance.amount_recall, 0)}</b> of fraud money · <b>${fmt.pct(m.performance.fpr, 2)}</b> false alarms <span class="faint">(last ${fmt.int(m.performance.rows)} outcomes)</span>` : `<span class="faint">Waiting for the first outcomes (they arrive 15 simulated minutes after a payment).</span>`}</div></div>`;
      const feats = Object.entries(m.features).sort((a, b) => b[1].psi - a[1].psi);
      if (!selected || !m.features[selected]) selected = feats[0][0];
      const maxPsi = Math.max(0.3, ...feats.map(([, f]) => f.psi));
      $("#psi").innerHTML = feats
        .map(([k, f]) => {
          const c = f.psi >= m.thresholds.alert ? "var(--chart-block)" : f.psi >= m.thresholds.warn ? "var(--chart-review)" : "var(--chart-allow)";
          return `<div class="psi-row ${k === selected ? "sel" : ""}" data-f="${esc(k)}"><span class="small mono">${esc(k)}</span><span class="track"><i style="width:${(100 * f.psi) / maxPsi}%;background:${c}"></i></span><span class="small mono" style="text-align:right">${f.psi.toFixed(3)}</span></div>`;
        })
        .join("");
      const f = m.features[selected];
      $("#dist-title").textContent = selected;
      groupedBars($("#dist"), f.labels, [
        { name: "training", color: "var(--chart-ref)", values: f.expected },
        { name: "live", color: "var(--accent)", values: f.actual },
      ]);
      if (m.score) groupedBars($("#scores"), m.score.labels, [
        { name: "training", color: "var(--chart-ref)", values: m.score.expected },
        { name: "live", color: "var(--accent)", values: m.score.actual },
      ]);
      const tl = m.timeline;
      const labels = tl.map((p, i) => `${p.model} #${i + 1}`);
      if (tl.length) {
        lineChart($("#timeline"), [
          { name: "fraud attacks caught", color: "var(--chart-allow)", values: tl.map((p) => p.card_recall) },
          { name: "fraud money caught", color: "var(--accent)", values: tl.map((p) => p.amount_recall) },
          { name: "live baseline", color: "var(--chart-ref)", dash: true, values: tl.map(() => m.train_recall) },
        ], labels, { yMax: 1, yFmt: (v) => fmt.pct(v, 0) });
        lineChart($("#fpr"), [{ name: "false alarm rate", color: "var(--chart-review)", values: tl.map((p) => p.fpr) }], labels, { yFmt: (v) => fmt.pct(v, 2) });
      } else {
        $("#timeline").innerHTML = $("#fpr").innerHTML = `<div class="empty">Waiting for outcomes to arrive…</div>`;
      }
      const l = m.labels || {};
      $("#labels").innerHTML = `<div class="metric-line"><span>Payments scored</span><b>${fmt.int(l.total)}</b></div>
        <div class="metric-line"><span>With a known outcome</span><b>${fmt.int(l.labeled)}</b></div>
        <div class="metric-line"><span>Chargebacks (fraud that got through)</span><b>${fmt.int(l.chargebacks)}</b></div>
        <div class="metric-line"><span>Decided in the review queue</span><b>${fmt.int(l.reviewed)}</b></div>`;
    };
    $("#psi").addEventListener("click", (e) => {
      const row = e.target.closest("[data-f]");
      if (row) { selected = row.dataset.f; load(); }
    });
    await load();
    every(load, 5000);
  }

  // =================================================================== RULES
  async function viewRules() {
    let meta = await api.get("/api/rules");
    content.innerHTML = `
      <div class="grid cols-even">
        <div class="card"><div class="card-head"><h2>Rules</h2><span class="sub">run next to the model on every payment</span><div class="right"><button class="btn primary" id="new">+ New rule</button></div></div>
          <div id="list" class="queue"></div></div>
        <div class="card" id="editor-card" style="align-self:start"><div class="empty">Pick a rule to edit, or create a new one.<br><span class="small">Test any rule on the last 10,000 payments before it goes live.</span></div></div>
      </div>`;
    const condText = (c) => `${c.field} ${c.op} ${Array.isArray(c.value) ? c.value.join(",") : c.value}`;
    const actionText = (r) => (r.action === "add_points" ? `${r.points > 0 ? "+" : ""}${r.points} risk points` : r.action === "review" ? "send to review" : r.action);
    const renderList = () => {
      $("#list").innerHTML = meta.items.length
        ? meta.items
            .map(
              (r) => `<div class="card rule-card" data-id="${esc(r.id)}"><div><b>${esc(r.name)}</b> ${badge(r.mode, r.mode === "live" ? "champion" : r.mode === "shadow" ? "shadow" : "retired")}
              <div class="small muted">${esc(r.description || "")}</div><div>${r.conditions.map((c) => `<span class="cond">${esc(condText(c))}</span>`).join(" AND ")}</div>
              <div class="small">→ <b>${esc(actionText(r))}</b> · <span class="faint">${fmt.int(r.hits_last_5000)} hits in the last 5,000 payments</span></div></div>
              <div><button class="btn sm" data-edit="${esc(r.id)}">Edit</button></div></div>`
            )
            .join("")
        : `<div class="empty">No rules. The model decides alone.</div>`;
    };
    const editor = (rule) => {
      const r = rule || { name: "", description: "", conditions: [{ field: "amount", op: ">", value: 1000 }], action: "review", points: 20, mode: "shadow" };
      const card = $("#editor-card");
      const fieldOpts = (sel) => meta.fields.map((f) => `<option ${f === sel ? "selected" : ""}>${esc(f)}</option>`).join("");
      const opOpts = (sel) => meta.ops.map((o) => `<option ${o === sel ? "selected" : ""}>${esc(o)}</option>`).join("");
      const condRow = (c) => `<div class="cond-row"><select data-k="field" aria-label="Field">${fieldOpts(c.field)}</select><select data-k="op" aria-label="Operator">${opOpts(c.op)}</select>
        <input type="text" data-k="value" value="${esc(Array.isArray(c.value) ? c.value.join(",") : c.value)}" aria-label="Value"><button type="button" class="btn sm" data-del aria-label="Remove condition">✕</button></div>`;
      card.innerHTML = `<div class="card-head"><h2>${rule ? "Edit rule" : "New rule"}</h2></div>
        <form id="rule-form">
          <div class="form-grid">
            <label class="field">Name<input type="text" name="name" value="${esc(r.name)}" maxlength="80" required></label>
            <label class="field">Mode<select name="mode"><option value="shadow">shadow (watch only)</option><option value="live">live</option><option value="off">off</option></select></label>
          </div>
          <label class="field" style="margin-bottom:12px">Description<input type="text" name="description" value="${esc(r.description || "")}" maxlength="300"></label>
          <h3 style="margin-bottom:6px">When all of these are true</h3>
          <div id="conds">${r.conditions.map(condRow).join("")}</div>
          <button type="button" class="btn sm" id="add-cond">+ Condition</button>
          <div class="form-grid" style="margin-top:12px">
            <label class="field">Then<select name="action"><option value="add_points">add risk points</option><option value="review">send to review</option><option value="block">block</option><option value="allow">always allow</option></select></label>
            <label class="field">Points (−100 to 100)<input type="number" name="points" min="-100" max="100" value="${esc(r.points)}"></label>
          </div>
          <div class="control-row"><button type="button" class="btn" id="test">▶ Test on recent payments</button><button class="btn primary">Save</button>
            ${rule ? `<button type="button" class="btn ghost-danger" id="delete">Delete</button>` : ""}<button type="button" class="btn" id="cancel">Cancel</button></div>
          <div id="bt" style="margin-top:12px"></div>
        </form>
        <p class="small faint">Fields: payment fields (amount, country, merchant_category, channel…) and every model feature (txn_count_1m, new_device, amount_ratio…). Use "in" with a comma list, e.g. <code>country in NG,RU</code>.</p>`;
      const form = $("#rule-form");
      form.elements.mode.value = r.mode;
      form.elements.action.value = r.action;
      const collect = () => ({
        name: form.elements.name.value,
        description: form.elements.description.value,
        mode: form.elements.mode.value,
        action: form.elements.action.value,
        points: Number(form.elements.points.value || 0),
        conditions: $$(".cond-row", form).map((row) => {
          const c = {};
          $$("[data-k]", row).forEach((el) => (c[el.dataset.k] = el.value));
          if (["in", "not_in"].includes(c.op)) c.value = c.value.split(",").map((s) => s.trim()).filter(Boolean);
          return c;
        }),
      });
      $("#add-cond").addEventListener("click", () => $("#conds").insertAdjacentHTML("beforeend", condRow({ field: "amount", op: ">", value: "" })));
      $("#conds").addEventListener("click", (e) => { if (e.target.closest("[data-del]")) e.target.closest(".cond-row").remove(); });
      $("#cancel").addEventListener("click", () => (card.innerHTML = `<div class="empty">Pick a rule to edit, or create a new one.</div>`));
      $("#test").addEventListener("click", (e) =>
        act(e.target, () => api.post("/api/rules/backtest", collect())).then((b) => {
          if (!b) return;
          $("#bt").innerHTML = `<div class="status-box"><b>Backtest on ${fmt.int(b.scanned)} recent payments</b>
            <div class="metric-line"><span>Would match</span><b>${fmt.int(b.hits)} (${fmt.pct(b.hit_rate, 2)})</b></div>
            <div class="metric-line"><span>…confirmed fraud</span><b>${fmt.int(b.known_fraud)} · ${fmt.money(b.fraud_amount)}</b></div>
            <div class="metric-line"><span>…confirmed genuine (customers you would annoy)</span><b>${fmt.int(b.known_genuine)} · ${fmt.money(b.genuine_amount)}</b></div>
            <div class="metric-line"><span>…outcome not known yet</span><b>${fmt.int(b.unknown_outcome)}</b></div>
            <div class="metric-line"><span>Precision on known outcomes</span><b>${b.precision == null ? "–" : fmt.pct(b.precision)}</b></div>
            <div class="metric-line"><span>Decisions it would change</span><b>${fmt.int(b.would_change_decision)}</b></div></div>`;
        })
      );
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        const body = collect();
        const btn = form.querySelector("button.primary");
        act(btn, () => (rule ? api.put(`/api/rules/${encodeURIComponent(rule.id)}`, body) : api.post("/api/rules", body)), "Rule saved. It applies to the next payment.").then(async (ok) => {
          if (ok) { meta = await api.get("/api/rules"); renderList(); editor(meta.items.find((x) => x.id === ok.id)); }
        });
      });
      if (rule) $("#delete").addEventListener("click", (e) => {
        if (!confirm(`Delete the rule "${rule.name}"?`)) return;
        act(e.target, () => api.del(`/api/rules/${encodeURIComponent(rule.id)}`), "Rule deleted.").then(async (ok) => {
          if (ok) { meta = await api.get("/api/rules"); renderList(); card.innerHTML = `<div class="empty">Rule deleted.</div>`; }
        });
      });
    };
    renderList();
    $("#new").addEventListener("click", () => editor(null));
    $("#list").addEventListener("click", (e) => {
      const b = e.target.closest("[data-edit]");
      if (b) editor(meta.items.find((r) => r.id === b.dataset.edit));
    });
  }

  // ================================================================== MODELS
  async function viewModels() {
    content.innerHTML = `<div id="models-top"></div><div class="card"><div class="card-head"><h2>Model history</h2><span class="sub">every version is kept, so you can always roll back</span></div><div id="history"></div></div>`;
    const metricRows = (m, live) => `
      <div class="metric-line"><span>AUC (hold-out test)</span><b>${m.auc != null ? m.auc.toFixed(3) : "–"}</b></div>
      <div class="metric-line"><span>Recall at test</span><b>${fmt.pct(m.recall)}</b></div>
      <div class="metric-line"><span>Precision at test</span><b>${fmt.pct(m.precision)}</b></div>
      ${live ? `<div class="metric-line"><span>Live: fraud attacks caught</span><b>${fmt.pct(live.card_recall)}</b></div><div class="metric-line"><span>Live: fraud money caught</span><b>${fmt.pct(live.amount_recall)}</b></div><div class="metric-line"><span>Live false alarms</span><b>${fmt.pct(live.fpr, 2)}</b></div><div class="metric-line"><span>Live outcomes measured</span><b>${fmt.int(live.rows)}</b></div>` : ""}`;
    const load = async () => {
      const d = await api.get("/api/models");
      const champ = d.items.find((m) => m.stage === "champion");
      const chal = d.items.find((m) => m.stage === "shadow" || m.stage === "canary");
      const c = d.comparison;
      const stepNames = ["Shadow", ...d.canary_steps.filter((s) => s < 100).map((s) => `Canary ${s}%`), "Champion"];
      const current = !chal ? -1 : chal.stage === "shadow" ? 0 : 1 + d.canary_steps.indexOf(chal.traffic_pct);
      const cmpCell = (a, b, lowerBetter) => {
        const better = lowerBetter ? b < a : b > a;
        const worse = lowerBetter ? b > a : b < a;
        return `<td class="num ${better ? "better" : worse ? "worse" : ""}">`;
      };
      $("#models-top").innerHTML = `
        <div class="card" style="margin-bottom:16px"><div class="card-head"><h2>Lifecycle</h2>
          <div class="right">
            <label class="small"><input type="checkbox" id="auto-retrain" ${d.auto_retrain ? "checked" : ""}> Retrain automatically on drift</label>
            <label class="small"><input type="checkbox" id="auto-promote" ${d.auto_promote ? "checked" : ""}> Promote / reject automatically</label>
            <button class="btn" id="retrain" ${d.training || chal ? "disabled" : ""}>⟳ Train a new model now</button>
            <button class="btn ghost-danger" id="rollback" ${champ && champ.parent ? "" : "disabled"}>↶ Roll back to ${esc((champ && champ.parent) || "previous")}</button>
          </div></div>
          <p class="small muted" style="margin:0">A new model never goes live straight away. First it runs in <b>shadow</b> (scores every payment, decides nothing) until it has enough outcomes to compare. If it is better, it takes a small share of real traffic (<b>canary</b>), then more, then all. If it is worse at any step, it is rejected and the current model stays.</p>
          ${d.training ? `<div class="status-box" style="margin-top:10px">⏳ ${esc(d.training_status)}</div>` : ""}
        </div>
        <div class="model-cards">
          <div class="card model-card champion"><div class="card-head"><h2>Live: ${esc(champ.version)}</h2>${badge("champion")}<span class="sub">${fmt.clock(champ.created_at)}</span></div>
            ${metricRows(champ.metrics, champ.live_metrics)}
            <p class="small faint">Trained on ${fmt.int(champ.trained_on.bootstrap_rows)} historical + ${fmt.int(champ.trained_on.live_rows)} live payments${champ.trained_on.reason ? ` · ${esc(champ.trained_on.reason)}` : ""}.</p></div>
          ${chal ? `<div class="card model-card challenger"><div class="card-head"><h2>Challenger: ${esc(chal.version)}</h2>${badge(chal.stage === "canary" ? `canary ${chal.traffic_pct}%` : "shadow", chal.stage)}</div>
            <div class="steps">${stepNames.map((n, i) => `<span class="${i < current ? "done" : i === current ? "now" : ""}">${n}</span>`).join("")}</div>
            ${metricRows(chal.metrics, null)}
            <p class="small faint">Trained on ${fmt.int(chal.trained_on.bootstrap_rows)} historical + ${fmt.int(chal.trained_on.live_rows)} live payments · ${esc(chal.trained_on.reason || "")}.</p>
            <div class="control-row">
              ${chal.stage === "shadow" ? `<button class="btn" data-stage="canary" data-pct="${d.canary_steps[0]}">Start canary ${d.canary_steps[0]}%</button>` : `<button class="btn" data-stage="shadow">Back to shadow</button>`}
              <button class="btn primary" data-stage="champion">Promote now</button>
              <button class="btn ghost-danger" data-stage="retired">Reject</button>
            </div></div>` : `<div class="card"><div class="empty">No challenger right now.<br><span class="small">${d.auto_retrain ? "One is trained automatically when drift is detected." : "Train one with the button above."}</span></div></div>`}
        </div>
        ${c ? `<div class="card" style="margin-bottom:16px"><div class="card-head"><h2>Head to head on the same payments</h2><span class="sub">${fmt.int(c.labeled)} payments with known outcomes (needs ${fmt.int(c.needed)})</span>
          <div class="right">${badge(c.verdict === "promote" ? "better" : c.verdict === "reject" ? "worse" : "collecting", c.verdict === "promote" ? "stable" : c.verdict === "reject" ? "drift" : "neutral")}</div></div>
          <div class="table-wrap"><table class="compare"><thead><tr><th></th><th class="num">${esc(c.champion)} (live)</th><th class="num">${esc(c.challenger)} (challenger)</th></tr></thead><tbody>
            <tr><td>Fraud attacks caught (cards)</td><td class="num">${fmt.pct(c.champion_perf.card_recall)}</td>${cmpCell(c.champion_perf.card_recall, c.challenger_perf.card_recall)}${fmt.pct(c.challenger_perf.card_recall)}</td></tr>
            <tr><td>Fraud money caught</td><td class="num">${fmt.pct(c.champion_perf.amount_recall)}</td>${cmpCell(c.champion_perf.amount_recall, c.challenger_perf.amount_recall)}${fmt.pct(c.challenger_perf.amount_recall)}</td></tr>
            <tr><td>Fraud payments caught</td><td class="num">${fmt.pct(c.champion_perf.recall)}</td>${cmpCell(c.champion_perf.recall, c.challenger_perf.recall)}${fmt.pct(c.challenger_perf.recall)}</td></tr>
            <tr><td>Fraud missed</td><td class="num">${fmt.int(c.champion_perf.missed)}</td>${cmpCell(c.champion_perf.missed, c.challenger_perf.missed, true)}${fmt.int(c.challenger_perf.missed)}</td></tr>
            <tr><td>False alarm rate</td><td class="num">${fmt.pct(c.champion_perf.fpr, 2)}</td>${cmpCell(c.champion_perf.fpr, c.challenger_perf.fpr, true)}${fmt.pct(c.challenger_perf.fpr, 2)}</td></tr>
            <tr><td>Precision</td><td class="num">${fmt.pct(c.champion_perf.precision)}</td>${cmpCell(c.champion_perf.precision, c.challenger_perf.precision)}${fmt.pct(c.challenger_perf.precision)}</td></tr>
          </tbody></table></div><p class="small muted">${esc(c.why)}</p></div>` : ""}
        <div class="grid cols-even" style="margin-bottom:16px">
          <div class="card"><div class="card-head"><h2>What ${esc(champ.version)} relies on most</h2><span class="sub">feature importance</span></div>
            ${champ.metrics.feature_importance.map((f) => `<div class="psi-row" style="cursor:default"><span class="small">${esc(f.label)}</span><span class="track"><i style="width:${(100 * f.importance) / champ.metrics.feature_importance[0].importance}%;background:var(--accent)"></i></span><span class="small mono" style="text-align:right">${(100 * f.importance).toFixed(1)}%</span></div>`).join("")}</div>
        </div>`;
      $("#history").innerHTML = `<div class="table-wrap"><table><thead><tr><th>Version</th><th>Stage</th><th>Created</th><th class="num">AUC</th><th class="num">Test recall</th><th class="num" title="Share of fraud attacks (cards) caught on live traffic">Live attacks caught</th><th class="num">Training rows</th><th>Why trained</th><th>Previous</th></tr></thead><tbody>
        ${d.items.map((m) => `<tr><td><b>${esc(m.version)}</b></td><td>${badge(m.stage === "canary" ? `canary ${m.traffic_pct}%` : m.stage, m.stage)}</td><td class="small">${fmt.clock(m.created_at)}</td><td class="num">${m.metrics.auc.toFixed(3)}</td><td class="num">${fmt.pct(m.metrics.recall)}</td><td class="num">${m.live_metrics && m.live_metrics.card_recall != null ? fmt.pct(m.live_metrics.card_recall) : "–"}</td><td class="num">${fmt.int(m.trained_on.bootstrap_rows + m.trained_on.live_rows)}</td><td class="small">${esc(m.trained_on.reason || "initial training")}</td><td>${esc(m.parent || "–")}</td></tr>`).join("")}
        </tbody></table></div>`;
      $("#retrain").addEventListener("click", (e) => act(e.target, () => api.post("/api/models/retrain"), (r) => `Training ${r.version} in the background…`).then(load));
      $("#rollback").addEventListener("click", (e) => {
        if (!confirm(`Roll back the live model to ${champ.parent}?`)) return;
        act(e.target, () => api.post("/api/models/rollback"), (r) => `${r.champion} is live again.`).then(load);
      });
      $("#auto-retrain").addEventListener("change", (e) => act(null, () => api.post("/api/models/auto", { auto_retrain: e.target.checked })));
      $("#auto-promote").addEventListener("change", (e) => act(null, () => api.post("/api/models/auto", { auto_promote: e.target.checked })));
      $$("[data-stage]").forEach((b) =>
        b.addEventListener("click", () =>
          act(b, () => api.post(`/api/models/${encodeURIComponent(chal.version)}/stage`, { stage: b.dataset.stage, traffic_pct: Number(b.dataset.pct || 10) }), "Done.").then(load)
        )
      );
    };
    await load();
    every(() => { if (!document.activeElement || !document.activeElement.closest("#models-top")) load(); }, 4000);
  }

  // ===================================================================== API
  async function viewApi() {
    const meta = await api.get("/api/meta");
    content.innerHTML = `
      <div class="grid cols-even">
        <div class="card"><div class="card-head"><h2>Score a payment</h2><span class="sub">POST /api/score · does not change any card history</span></div>
          <form id="score-form">
            <div class="form-grid">
              <label class="field">Card id<input type="text" name="card_id" value="card_00042" required></label>
              <label class="field">Amount (USD)<input type="number" name="amount" value="2400" min="0" step="0.01" required></label>
              <label class="field">Merchant<select name="merchant_category">${meta.categories.map((c) => `<option value="${c}" ${c === "electronics" ? "selected" : ""}>${esc(fmt.cat(c))}</option>`).join("")}</select></label>
              <label class="field">Country<input type="text" name="country" value="NG" maxlength="2"></label>
              <label class="field">Device id<input type="text" name="device_id" value="dev_brand_new"></label>
              <label class="field">Channel<select name="channel"><option>web</option><option>app</option><option>pos</option></select></label>
            </div>
            <button class="btn primary">Score it</button>
          </form>
          <div id="score-out" style="margin-top:14px"></div></div>
        <div class="card"><div class="card-head"><h2>Use it from code</h2></div>
          <pre class="code">curl -X POST ${esc(location.origin)}/api/score \\
  -H "Content-Type: application/json" \\
  -d '{"card_id":"card_00042","amount":2400,
       "merchant_category":"electronics","country":"NG",
       "device_id":"dev_brand_new","channel":"web"}'</pre>
          <p class="small muted">Returns the decision, the 0–100 risk score, the reasons and the latency. ${window.FS_DEMO
            ? `In this browser demo the form above is answered in your browser. Run the full app (see the <a href="https://github.com/katrine-daniel/FraudShield#run-it">README</a>) to call the real HTTP API.`
            : `Full interactive API docs: <a href="/docs">/docs</a>.`}</p>
          <h3 style="margin:16px 0 6px">API token</h3>
          <p class="small muted" style="margin-top:0">If the server was started with <code>FRAUDSHIELD_API_TOKEN</code>, changes (reviews, rules, models, simulator) need it. It is kept only in this browser.</p>
          <div class="control-row"><input type="text" id="token" placeholder="paste token" value="${esc(token())}" autocomplete="off" style="flex:1"><button class="btn" id="save-token">Save</button></div>
        </div>
      </div>`;
    $("#save-token").addEventListener("click", () => {
      try { localStorage.setItem("fraudshield-token", $("#token").value.trim()); toast("Token saved in this browser."); } catch { toast("Could not save in this browser.", true); }
    });
    $("#score-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const body = Object.fromEntries(new FormData(e.target));
      body.amount = Number(body.amount);
      act(e.target.querySelector("button"), () => api.post("/api/score", body)).then((r) => {
        if (!r) return;
        $("#score-out").innerHTML = `<div class="detail-head"><div class="big-score" style="color:${scoreColor(r.score)}">${r.score}</div><div>${badge(r.decision)} <span class="small muted">model ${esc(r.model_version)} · ${fmt.ms(r.latency_ms)}</span></div></div>
          <ul class="reason-list" style="margin-top:12px">${r.reasons.map((x) => x.kind === "model" ? `<li class="reason"><span><span class="lab">${esc(x.label)}</span> <span class="val">· ${esc(x.value)}</span></span><span class="share">${x.share}%</span><span class="meter"><i style="width:${x.share}%"></i></span></li>` : `<li class="reason rule"><span class="lab">Rule: ${esc(x.label)}</span><span class="share">${esc(x.mode)}</span></li>`).join("") || `<li class="muted">No risk signals.</li>`}</ul>`;
      });
    });
  }

  // ------------------------------------------------------------------ chrome
  const applyTheme = (t) => {
    if (t) document.documentElement.dataset.theme = t;
    else delete document.documentElement.dataset.theme;
  };
  try { applyTheme(localStorage.getItem("fraudshield-theme")); } catch { /* private mode */ }
  $("#theme-btn").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme
      ? document.documentElement.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    const next = dark ? "light" : "dark";
    applyTheme(next);
    try { localStorage.setItem("fraudshield-theme", next); } catch { /* ignore */ }
    route();
  });
  $("#menu-btn").addEventListener("click", () => { $("#side").classList.add("open"); $("#scrim").classList.add("open"); });
  $("#scrim").addEventListener("click", () => { $("#side").classList.remove("open"); $("#scrim").classList.remove("open"); });

  window.FraudShield = { api, route };
  refreshChrome();
  refreshDriftDot();
  route();
})();
