/* FraudShield browser demo engine.
 *
 * Used only on the static demo site (GitHub Pages). It is a JavaScript port of the
 * Python platform (simulator, feature store, tree scoring with exact explanations,
 * rules, decisions, delayed labels, drift monitoring, shadow/canary rollout) and it
 * answers the dashboard's API calls inside the browser. Models are the real trees
 * trained by scripts/build_demo.py. A browser cannot run scikit-learn, so "retrain"
 * loads the challenger that the Python pipeline trained ahead of time.
 */
"use strict";
(() => {
  // ------------------------------------------------------------------ random
  class Rng {
    constructor(seed) { this.s = seed >>> 0 || 1; }
    random() { // mulberry32
      let t = (this.s = (this.s + 0x6d2b79f5) >>> 0);
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    }
    uniform(a, b) { return a + (b - a) * this.random(); }
    randint(a, b) { return a + Math.floor(this.random() * (b - a + 1)); }
    randrange(n) { return Math.floor(this.random() * n); }
    choice(a) { return a[Math.floor(this.random() * a.length)]; }
    choices(a, w) {
      const total = w.reduce((x, y) => x + y, 0);
      let r = this.random() * total;
      for (let i = 0; i < a.length; i++) { r -= w[i]; if (r < 0) return a[i]; }
      return a[a.length - 1];
    }
    gauss(mu, sigma) {
      const u = 1 - this.random(), v = this.random();
      return mu + sigma * Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
    }
    expovariate(lambda) { return -Math.log(1 - this.random()) / lambda; }
    sample(a, k) {
      const c = a.slice();
      for (let i = c.length - 1; i > 0; i--) { const j = Math.floor(this.random() * (i + 1)); [c[i], c[j]] = [c[j], c[i]]; }
      return c.slice(0, k);
    }
    hex10() { return Math.floor(this.random() * 2 ** 40).toString(16).padStart(10, "0"); }
  }
  const mix = (a, b) => { let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b) ^ Math.imul(b + 0x632be5ab, 0xc2b2ae35); h ^= h >>> 16; return h >>> 0; };

  // --------------------------------------------------------------- simulator
  const CATEGORIES = ["grocery", "restaurants", "fashion", "electronics", "travel", "digital_goods", "gift_cards", "crypto", "fuel", "pharmacy"];
  const HOME = [["IN", 45], ["US", 20], ["GB", 10], ["AE", 8], ["SG", 7], ["DE", 5], ["FR", 5]];
  const TRAVEL = ["US", "GB", "AE", "SG", "DE", "FR", "TH", "JP", "IT", "ES"];
  const RISKY = ["NG", "BR", "RU", "CN", "VN", "UA", "RO", "ID"];
  const CHANNELS = ["app", "web", "pos"];
  const HOUR = [0.25, 0.15, 0.1, 0.1, 0.12, 0.2, 0.45, 0.7, 0.9, 1.0, 1.05, 1.1, 1.2, 1.15, 1.05, 1.0, 1.05, 1.15, 1.3, 1.4, 1.35, 1.1, 0.8, 0.5];
  const MEAN_HOUR = HOUR.reduce((a, b) => a + b, 0) / 24;
  const START_TS = 1767225600;

  class Simulator {
    constructor(seed, nCards = 20000, perDay = 60000) {
      this.seed = seed;
      this.rng = new Rng(seed);
      this.nCards = nCards;
      this.step = 86400 / perDay;
      this.clock = START_TS;
      this.baseRate = 0.012;
      this.attackUntil = 0;
      this.newPattern = false;
      this.queue = [];
      this.seq = 1;
      this.cards = new Map();
    }
    get attackActive() { return this.clock < this.attackUntil; }
    startAttack(s = 1800) { this.attackUntil = this.clock + s; }
    id() { return "tx_" + String(this.seed % 100).padStart(2, "0") + String(this.seq++).padStart(9, "0"); }
    next() {
      const hour = Math.floor((this.clock % 86400) / 3600);
      const cand = this.clock + this.rng.expovariate(HOUR[hour] / MEAN_HOUR / this.step);
      if (this.queue.length && this.queue[0].ts <= cand) {
        const item = this.queue.shift();
        this.clock = Math.max(this.clock, item.ts);
        item.txn.ts = this.clock;
        return item.txn;
      }
      this.clock = cand;
      let rate = this.baseRate;
      if (this.newPattern) rate *= 2;
      if (this.attackActive) rate = 0.15;
      return this.rng.random() < rate ? this.fraud() : this.normal();
    }
    schedule(txn, ts) {
      let i = this.queue.length;
      while (i > 0 && this.queue[i - 1].ts > ts) i--;
      this.queue.splice(i, 0, { ts, txn });
    }
    card(idx) {
      let c = this.cards.get(idx);
      if (!c) {
        const r = new Rng(mix(this.seed, idx));
        const home = r.choices(HOME.map((h) => h[0]), HOME.map((h) => h[1]));
        const n = r.choice([1, 1, 2]);
        const devices = Array.from({ length: n }, () => "dev_" + r.hex10());
        const avg = Math.round(Math.exp(r.gauss(Math.log(45), 0.8)) * 100) / 100;
        const cats = r.sample(["grocery", "restaurants", "fashion", "electronics", "travel", "fuel", "pharmacy", "digital_goods"], 3);
        c = { id: "card_" + String(idx).padStart(5, "0"), home, devices, avg, cats, channel: r.choice(CHANNELS) };
        this.cards.set(idx, c);
      }
      return c;
    }
    base(c) {
      return { txn_id: this.id(), ts: this.clock, card_id: c.id, amount: 0, currency: "USD", merchant_category: "grocery", merchant_id: "",
        country: c.home, device_id: c.devices[0], channel: c.channel, is_fraud: false, pattern: "normal" };
    }
    merchant(cat) { return `m_${cat}_${String(this.rng.randrange(400)).padStart(3, "0")}`; }
    normal() {
      const r = this.rng, c = this.card(r.randrange(this.nCards)), t = this.base(c);
      t.merchant_category = r.random() < 0.9 ? r.choice(c.cats) : r.choice(CATEGORIES.filter((x) => x !== "crypto"));
      let amount = Math.exp(r.gauss(Math.log(c.avg), 0.55));
      t.device_id = r.choice(c.devices);
      let channel = null;
      const roll = r.random();
      if (roll < 0.03) {
        t.country = r.choice(TRAVEL.filter((x) => x !== c.home));
        t.merchant_category = r.choice(["travel", "restaurants", "fashion", "electronics"]);
        if (r.random() < 0.3) amount *= r.uniform(2, 6);
      } else if (roll < 0.07) {
        const d = "dev_" + r.hex10();
        c.devices.push(d);
        t.device_id = d;
        if (r.random() < 0.35) { t.merchant_category = r.choice(["electronics", "digital_goods", "fashion", "gift_cards"]); amount *= r.uniform(1.5, 7); }
        channel = r.choice(["web", "app"]);
      } else if (roll < 0.088) {
        amount *= r.uniform(3, 12);
        t.merchant_category = r.choice(["electronics", "travel", "fashion", "gift_cards"]);
      } else if (roll < 0.096) {
        t.merchant_category = "crypto";
        amount *= r.uniform(1, 4);
      } else if (roll < 0.11) {
        t.merchant_category = "digital_goods";
        amount = r.uniform(0.99, 9.99);
      }
      if (channel === null) channel = c.channel === "pos" && r.random() < 0.4 ? "app" : c.channel;
      t.channel = channel;
      t.amount = Math.round(Math.max(amount, 1) * 100) / 100;
      t.merchant_id = this.merchant(t.merchant_category);
      return t;
    }
    fraud() {
      const r = this.rng;
      let w = this.attackActive
        ? { card_testing: 0.7, account_takeover: 0.2, stolen_card_online: 0.1 }
        : { card_testing: 0.3, account_takeover: 0.35, stolen_card_online: 0.35 };
      if (this.newPattern) { for (const k in w) w[k] *= 0.5; w.crypto_mule = 0.5; }
      const pattern = r.choices(Object.keys(w), Object.values(w));
      const c = this.card(r.randrange(this.nCards)), t = this.base(c);
      t.is_fraud = true;
      t.pattern = pattern;
      const money = (x) => Math.round(x * 100) / 100;
      if (pattern === "card_testing") {
        Object.assign(t, { device_id: "dev_" + r.hex10(), country: r.random() < 0.5 ? r.choice(RISKY) : c.home, merchant_category: "digital_goods", channel: "web" });
        t.amount = money(r.uniform(0.5, 5));
        t.merchant_id = this.merchant("digital_goods");
        const n = r.randint(5, 12);
        for (let i = 0; i < n; i++) this.schedule({ ...t, txn_id: this.id(), amount: money(r.uniform(0.5, 5)) }, this.clock + r.uniform(5, 150));
      } else if (pattern === "account_takeover") {
        const country = r.random() < 0.75 ? r.choice(RISKY.concat(TRAVEL.slice(0, 3))) : c.home;
        Object.assign(t, { device_id: "dev_" + r.hex10(), country, merchant_category: r.choice(["electronics", "gift_cards", "fashion", "travel"]), channel: r.choice(["web", "app"]) });
        t.amount = money(c.avg * r.uniform(1.5, 15) + r.uniform(20, 300));
        t.merchant_id = this.merchant(t.merchant_category);
        if (r.random() < 0.5) this.schedule({ ...t, txn_id: this.id(), amount: money(t.amount * r.uniform(0.5, 1.2)) }, this.clock + r.uniform(60, 900));
      } else if (pattern === "stolen_card_online") {
        Object.assign(t, { device_id: "dev_" + r.hex10(), merchant_category: r.choice(["electronics", "fashion", "gift_cards", "travel", "restaurants"]), channel: r.choice(["web", "web", "app"]) });
        t.amount = money(c.avg * r.uniform(1.2, 6) + r.uniform(5, 120));
        t.merchant_id = this.merchant(t.merchant_category);
      } else {
        Object.assign(t, { device_id: r.choice(c.devices), merchant_category: "crypto", channel: "app" });
        t.amount = money(c.avg * r.uniform(3, 9) + r.uniform(30, 200));
        t.merchant_id = this.merchant("crypto");
      }
      return t;
    }
  }

  // ----------------------------------------------------------- feature store
  class FeatureStore {
    constructor() { this.cards = new Map(); }
    compute(txn) {
      const st = this.cards.get(txn.card_id) || { recent: [], devices: new Set(), countries: new Set(), n: 0, mean: 0, lastTs: null, lastCountry: null };
      const ts = txn.ts, amount = txn.amount;
      let c1m = 0, c10m = 0, c1h = 0, sum1h = 0;
      for (const [t, a] of st.recent) {
        const age = ts - t;
        if (age > 3600) continue;
        c1h++; sum1h += a;
        if (age <= 600) c10m++;
        if (age <= 60) c1m++;
      }
      const gap = st.lastTs === null ? 7 * 86400 : Math.min(Math.max(ts - st.lastTs, 0), 7 * 86400);
      const mean = st.n ? st.mean : 50;
      const f = {
        amount, log_amount: Math.log1p(amount), amount_ratio: amount / Math.max(mean, 1),
        txn_count_1m: c1m, txn_count_10m: c10m, txn_count_1h: c1h, amount_sum_1h: Math.round(sum1h * 100) / 100,
        secs_since_last: gap,
        new_device: +(st.n > 0 && !st.devices.has(txn.device_id)),
        new_country: +(st.n > 0 && !st.countries.has(txn.country)),
        impossible_travel: +(st.lastCountry !== null && txn.country !== st.lastCountry && gap < 7200),
        is_first_txn: +(st.n === 0), card_history: Math.min(st.n, 50), card_present: +(txn.channel === "pos"),
        hour: Math.floor((ts % 86400) / 3600),
      };
      for (const c of CATEGORIES) f["cat_" + c] = +(txn.merchant_category === c);
      return f;
    }
    update(txn) {
      let st = this.cards.get(txn.card_id);
      if (!st) { st = { recent: [], devices: new Set(), countries: new Set(), n: 0, mean: 0, lastTs: null, lastCountry: null }; this.cards.set(txn.card_id, st); }
      st.recent.push([txn.ts, txn.amount]);
      while (st.recent.length && txn.ts - st.recent[0][0] > 3600) st.recent.shift();
      st.devices.add(txn.device_id);
      st.countries.add(txn.country);
      st.n++;
      st.mean += (txn.amount - st.mean) / Math.min(st.n, 30);
      st.lastTs = txn.ts;
      st.lastCountry = txn.country;
    }
  }

  // ------------------------------------------------------------------- model
  class TreeModel {
    constructor(a) { Object.assign(this, { version: a.version, base: a.base, lr: a.learning_rate, trees: a.trees, names: a.feature_names }); }
    explain(x) {
      let total = this.base;
      const contrib = new Float64Array(this.names.length);
      for (const tr of this.trees) {
        let n = 0;
        while (tr.l[n] !== -1) {
          const f = tr.f[n];
          const nxt = Math.fround(x[f]) <= tr.t[n] ? tr.l[n] : tr.r[n];
          const d = this.lr * (tr.v[nxt] - tr.v[n]);
          contrib[f] += d;
          total += d;
          n = nxt;
        }
      }
      const named = {};
      this.names.forEach((k, i) => { if (Math.abs(contrib[i]) > 1e-9) named[k] = contrib[i]; });
      return [1 / (1 + Math.exp(-total)), named];
    }
  }

  // --------------------------------------------------------------- reasons
  let LABELS = {};
  function describe(name, v) {
    if (name === "amount" || name === "amount_sum_1h") return "$" + v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (name === "amount_ratio") return v.toFixed(1) + "x usual";
    if (name.startsWith("txn_count")) return `${Math.round(v)} earlier`;
    if (name === "secs_since_last") return v >= 7 * 86400 ? "no earlier payment" : v < 120 ? `${v.toFixed(0)} s ago` : v < 7200 ? `${(v / 60).toFixed(0)} min ago` : `${(v / 3600).toFixed(1)} h ago`;
    if (name === "card_history") return `${Math.round(v)} earlier payments`;
    return v ? "yes" : "no";
  }
  function merge(contrib, f) {
    const m = { ...contrib };
    if ("log_amount" in m) { m.amount = (m.amount || 0) + m.log_amount; delete m.log_amount; }
    for (const k of Object.keys(m)) if (k.startsWith("cat_") && !f[k]) delete m[k];
    return m;
  }
  function reasons(contrib, f, limit = 4) {
    const pos = Object.entries(merge(contrib, f)).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
    const total = pos.reduce((a, [, v]) => a + v, 0);
    const out = [];
    for (const [k, c] of pos.slice(0, limit)) {
      if (c < 0.05) break;
      out.push({ kind: "model", feature: k, label: LABELS[k] || k, value: describe(k, f[k] || 0), impact: +c.toFixed(3), share: total ? Math.round((100 * c) / total) : 0 });
    }
    return out;
  }
  function lowering(contrib, f) {
    return Object.entries(merge(contrib, f)).filter(([, v]) => v < -0.05).sort((a, b) => a[1] - b[1]).slice(0, 3)
      .map(([k, v]) => ({ kind: "model", feature: k, label: LABELS[k] || k, value: describe(k, f[k] || 0), impact: +v.toFixed(3) }));
  }

  // ------------------------------------------------------------------- rules
  let FIELDS = [], OPS = [];
  class HttpError extends Error { constructor(status, msg) { super(msg); this.status = status; } }
  function check(c, ctx) {
    let left = ctx[c.field], right = c.value;
    if (left === undefined || left === null) return false;
    if (c.op === "in" || c.op === "not_in") {
      const vals = (Array.isArray(right) ? right : String(right).split(",")).map((v) => String(v).trim());
      const found = vals.includes(String(left));
      return c.op === "in" ? found : !found;
    }
    if (typeof left === "number") { right = Number(right); if (Number.isNaN(right)) return false; }
    else { left = String(left); right = String(right); }
    switch (c.op) {
      case ">": return left > right;
      case ">=": return left >= right;
      case "<": return left < right;
      case "<=": return left <= right;
      case "==": return left === right;
      default: return left !== right;
    }
  }
  function validateRule(d) {
    const name = String(d.name || "").trim();
    if (!name || name.length > 80) throw new HttpError(422, "Rule name is required (max 80 characters).");
    const conds = d.conditions;
    if (!Array.isArray(conds) || !conds.length || conds.length > 8) throw new HttpError(422, "A rule needs between 1 and 8 conditions.");
    const clean = conds.map((c) => {
      if (!FIELDS.includes(c.field)) throw new HttpError(422, `Unknown field: '${c.field}'.`);
      if (!OPS.includes(c.op)) throw new HttpError(422, `Unknown operator: '${c.op}'.`);
      let v = c.value;
      if (v === null || v === undefined || (typeof v === "string" && !v.trim())) throw new HttpError(422, `Condition on ${c.field} needs a value.`);
      if ([">", ">=", "<", "<="].includes(c.op) && c.field !== "country" && c.field !== "merchant_category") {
        v = Number(v);
        if (Number.isNaN(v)) throw new HttpError(422, `${c.field} ${c.op} needs a number.`);
      } else if (["==", "!="].includes(c.op) && FEATURE_NAMES.includes(c.field)) {
        const n = Number(v);
        if (!Number.isNaN(n)) v = n;
      }
      return { field: c.field, op: c.op, value: v };
    });
    const action = d.action || "add_points";
    if (!["add_points", "review", "block", "allow"].includes(action)) throw new HttpError(422, "Unknown action.");
    const mode = d.mode || "live";
    if (!["live", "shadow", "off"].includes(mode)) throw new HttpError(422, "Unknown mode.");
    const points = parseInt(d.points || 0, 10);
    if (Number.isNaN(points) || points < -100 || points > 100) throw new HttpError(422, "Points must be between -100 and 100.");
    return { id: d.id || "", name, conditions: clean, action, points: action === "add_points" ? points : 0, mode, description: String(d.description || "").slice(0, 300) };
  }
  const ruleMatches = (r, ctx) => r.conditions.every((c) => check(c, ctx));

  // ------------------------------------------------------------------- drift
  const NUMERIC = ["log_amount", "amount_ratio", "txn_count_1h"];
  const catOf = (f) => CATEGORIES.find((c) => f["cat_" + c]) || "other";
  const bisectRight = (edges, v) => { let i = 0; while (i < edges.length && edges[i] <= v) i++; return i; };
  function numHist(vals, edges) { const c = new Array(edges.length + 1).fill(0); for (const v of vals) c[bisectRight(edges, v)]++; const n = Math.max(vals.length, 1); return c.map((x) => x / n); }
  function catHist(vals, keys) { const c = Object.fromEntries(keys.map((k) => [k, 0])); for (const v of vals) c[v in c ? v : keys[keys.length - 1]]++; const n = Math.max(vals.length, 1); return keys.map((k) => c[k] / n); }
  function psi(e, a) { let t = 0; for (let i = 0; i < e.length; i++) { const x = Math.max(e[i], 1e-4), y = Math.max(a[i], 1e-4); t += (y - x) * Math.log(y / x); } return t; }
  function edgeLabels(name, edges) {
    const f = (v) => name === "log_amount" ? "$" + Math.round(Math.expm1(v)).toLocaleString("en-US") : name === "amount_ratio" ? v.toFixed(1) + "x" : String(+v.toFixed(4));
    if (!edges.length) return ["all"];
    return [`< ${f(edges[0])}`, ...edges.slice(1).map((b, i) => `${f(edges[i])} to ${f(b)}`), `>= ${f(edges[edges.length - 1])}`];
  }
  function compare(ref, rows, scores) {
    const out = {};
    for (const [name, spec] of Object.entries(ref.features)) {
      let actual, labels;
      if (spec.type === "numeric") { actual = numHist(rows.map((r) => r[name]), spec.edges); labels = edgeLabels(name, spec.edges); }
      else if (name === "merchant_category") { actual = catHist(rows.map(catOf), spec.keys); labels = spec.keys; }
      else { actual = catHist(rows.map((r) => String(Math.round(r[name]))), spec.keys); labels = ["no", "yes"]; }
      out[name] = { psi: +psi(spec.p, actual).toFixed(4), expected: spec.p, actual, labels };
    }
    const res = { features: out };
    if (ref.score) { const a = numHist(scores, ref.score.edges); res.score = { psi: +psi(ref.score.p, a).toFixed(4), expected: ref.score.p, actual: a, labels: edgeLabels("score", ref.score.edges) }; }
    return res;
  }

  // ------------------------------------------------------------- performance
  function perf(items, threshold) { // items: [score, label, amount, card]
    let tp = 0, fp = 0, fn = 0, tn = 0, caughtAmt = 0, fraudAmt = 0;
    const fc = new Set(), cc = new Set();
    for (const [s, y, a, c] of items) {
      if (s === null || s === undefined) continue;
      const flagged = s >= threshold;
      if (y) { flagged ? tp++ : fn++; fraudAmt += a; fc.add(c); if (flagged) { caughtAmt += a; cc.add(c); } }
      else flagged ? fp++ : tn++;
    }
    const frauds = tp + fn, genuine = fp + tn;
    return { rows: frauds + genuine, frauds, fraud_cards: fc.size, card_recall: fc.size ? +(cc.size / fc.size).toFixed(4) : 0,
      amount_recall: fraudAmt ? +(caughtAmt / fraudAmt).toFixed(4) : 0, fraud_amount: +fraudAmt.toFixed(2), missed_amount: +(fraudAmt - caughtAmt).toFixed(2),
      recall: frauds ? +(tp / frauds).toFixed(4) : 0, precision: tp + fp ? +(tp / (tp + fp)).toFixed(4) : 0, fpr: genuine ? +(fp / genuine).toFixed(5) : 0,
      caught: tp, missed: fn, false_alarms: fp };
  }
  const pct0 = (v) => Math.round(v * 100) + "%";
  const pct2 = (v) => (v * 100).toFixed(2) + "%";
  function gate(champ, chal, minRows) {
    if (chal.rows < minRows || chal.frauds < 20) return ["wait", `collecting outcomes (${chal.rows}/${minRows} labeled, ${chal.frauds}/20 frauds)`];
    const cardGain = chal.card_recall - champ.card_recall, countGain = chal.recall - champ.recall, fpr = chal.fpr - champ.fpr;
    if (cardGain < -0.01 || countGain < -0.02) return ["reject", `catches less fraud (attacks ${pct0(chal.card_recall)} vs ${pct0(champ.card_recall)}, payments ${pct0(chal.recall)} vs ${pct0(champ.recall)})`];
    if (fpr > 0.003) return ["reject", `too many false alarms (${pct2(chal.fpr)} vs ${pct2(champ.fpr)})`];
    if (cardGain >= 0.02 || fpr <= -0.002) return ["promote", `fraud attacks caught ${pct0(champ.card_recall)} -> ${pct0(chal.card_recall)}, false alarms ${pct2(champ.fpr)} -> ${pct2(chal.fpr)}`];
    return ["reject", "no meaningful improvement over the live model"];
  }

  // ------------------------------------------------------------------ engine
  let FEATURE_NAMES = [];
  const DECISIONS = ["allow", "review", "block"];
  const MAX_ROWS = 60000;

  class Engine {
    constructor(bundle) {
      this.b = bundle;
      this.s = bundle.settings;
      this.sim = new Simulator(7);
      this.features = new FeatureStore();
      this.rows = [];
      this.byId = new Map();
      this.labelPtr = 0;
      this.seq = 0;
      this.models = new Map(); // version -> {model, meta, stage, pct, created_at, parent, live_metrics}
      this.champion = null;
      this.challenger = null;
      this.canaryRouted = 0;
      this.rules = bundle.rules.map((r) => validateRule(r)).map((r, i) => ({ ...r, id: bundle.rules[i].id }));
      this.baselines = {};
      this.events = [];
      this.eventId = 0;
      this.latencies = [];
      this.wall = [];
      this.totals = {};
      this.recent = [];
      this.training = false;
      this.trainingStatus = "";
      this.lastRetrain = 0;
      this.autoRetrain = true;
      this.autoPromote = true;
      this.running = true;
      this.rate = 25;
    }
    event(kind, message) { this.events.push({ id: ++this.eventId, ts: Date.now() / 1000, kind, message }); if (this.events.length > 300) this.events.shift(); }
    addModel(version, entry, stage, pct, parent) {
      const art = { ...entry.artifact, version };
      const m = { version, model: new TreeModel(art), meta: entry, stage, pct, created_at: Date.now() / 1000, parent, live_metrics: null };
      this.models.set(version, m);
      return m;
    }
    boot() {
      const v1 = this.addModel("v1", this.b.v1, "champion", 100, null);
      this.champion = v1;
      this.event("model", `Model v1 trained on ${this.b.v1.trained_on.bootstrap_rows.toLocaleString("en-US")} simulated payments (AUC ${this.b.v1.metrics.auc.toFixed(3)}) and set live.`);
      for (let i = 0; i < 30000; i++) { const t = this.sim.next(); this.features.compute(t); this.features.update(t); }
      for (let i = 0; i < 12000; i++) this.process(this.sim.next());
      this.wall = [];
      this.matureLabels();
      if (!this.baseline("v1")) {
        this.baselines.v1 = this.b.v1.baseline;
        this.event("model", `Live baseline for v1: catches ${pct0(this.b.v1.baseline[0])} of fraud attacks (measured by the Python pipeline). Drift is measured against this.`);
      }
    }

    // ----------------------------------------------------------- decisions
    decide(m, x, ctx) {
      const [p, contrib] = m.model.explain(x);
      const modelScore = Math.round(100 * p);
      const hits = this.rules.filter((r) => r.mode !== "off" && ruleMatches(r, ctx));
      const live = hits.filter((r) => r.mode === "live");
      const points = live.filter((r) => r.action === "add_points").reduce((a, r) => a + r.points, 0);
      const score = Math.max(0, Math.min(100, modelScore + points));
      let decision = score >= this.s.block_threshold ? "block" : score >= this.s.review_threshold ? "review" : "allow";
      const acts = new Set(live.map((r) => r.action));
      if (acts.has("block")) decision = "block";
      else if (acts.has("allow")) decision = "allow";
      else if (acts.has("review") && decision === "allow") decision = "review";
      return { contrib, modelScore, score, decision, hits };
    }
    routeToChallenger(id) {
      if (!this.challenger || this.challenger.stage !== "canary") return false;
      let h = 2166136261;
      for (let i = 0; i < id.length; i++) h = Math.imul(h ^ id.charCodeAt(i), 16777619);
      return (h >>> 0) % 100 < this.challenger.pct;
    }
    process(txn) {
      const t0 = performance.now();
      const f = this.features.compute(txn);
      const x = FEATURE_NAMES.map((k) => f[k]);
      const ctx = { ...txn, ...f };
      delete ctx.is_fraud; delete ctx.pattern;
      const useChal = this.routeToChallenger(txn.txn_id);
      const primary = useChal ? this.challenger : this.champion;
      const main = this.decide(primary, x, ctx);
      const other = useChal ? this.champion : this.challenger;
      const o = other ? this.decide(other, x, ctx) : null;
      const latency = performance.now() - t0;
      this.features.update(txn);
      if (useChal) this.canaryRouted++;
      const rs = reasons(main.contrib, f);
      for (const r of main.hits) rs.push({ kind: "rule", rule_id: r.id, label: r.name, mode: r.mode, action: r.action, points: r.points });
      const feats = {};
      for (const [k, v] of Object.entries(f)) feats[k] = Math.round(v * 1e4) / 1e4;
      const row = { seq: ++this.seq, txn_id: txn.txn_id, ts: txn.ts, card_id: txn.card_id, amount: txn.amount, currency: "USD", merchant_category: txn.merchant_category,
        merchant_id: txn.merchant_id, country: txn.country, device_id: txn.device_id, channel: txn.channel, truth_fraud: txn.is_fraud ? 1 : 0, pattern: txn.pattern,
        features: feats, score: main.score, model_score: main.modelScore, decision: main.decision, model_version: primary.version, route: useChal ? "canary" : "champion",
        reasons: rs, rule_hits: main.hits.map((r) => ({ id: r.id, mode: r.mode })), shadow_version: other ? other.version : null, shadow_score: o ? o.score : null,
        shadow_decision: o ? o.decision : null, latency_ms: Math.round(latency * 1000) / 1000, processed_at: Date.now() / 1000, label: null, label_source: null, labeled_at: null, review_note: null };
      this.rows.push(row);
      this.byId.set(row.txn_id, row);
      if (this.rows.length > MAX_ROWS) {
        const gone = this.rows.splice(0, 10000);
        for (const g of gone) this.byId.delete(g.txn_id);
        this.labelPtr = Math.max(0, this.labelPtr - gone.length);
      }
      this.latencies.push(latency); if (this.latencies.length > 5000) this.latencies.shift();
      this.wall.push([row.processed_at, row.decision]); if (this.wall.length > 30000) this.wall.splice(0, 5000);
      const key = `${row.decision}_${row.truth_fraud ? "fraud" : "genuine"}`;
      this.totals[key] = (this.totals[key] || 0) + 1;
      this.totals[key + "_amount"] = (this.totals[key + "_amount"] || 0) + row.amount;
      this.recent.push({ ...row, top_reason: rs.length ? rs[0].label : "" }); if (this.recent.length > 300) this.recent.shift();
      return row;
    }
    stepN(n) { for (let i = 0; i < n; i++) this.process(this.sim.next()); }

    // -------------------------------------------------------------- labels
    matureLabels() {
      const cutoff = this.sim.clock - this.s.label_delay_s, reviewCutoff = this.sim.clock - 3 * this.s.label_delay_s, now = Date.now() / 1000;
      while (this.labelPtr < this.rows.length && this.rows[this.labelPtr].ts < cutoff) {
        const r = this.rows[this.labelPtr++];
        if (r.label === null && r.decision !== "review") { r.label = r.truth_fraud; r.label_source = r.truth_fraud ? "chargeback" : "no_dispute"; r.labeled_at = now; }
      }
      for (let i = 0; i < this.labelPtr; i++) {
        const r = this.rows[i];
        if (r.ts >= reviewCutoff) break;
        if (r.label === null && r.decision === "review") { r.label = r.truth_fraud; r.label_source = "simulated_analyst"; r.labeled_at = now; }
      }
    }
    labeled(pred, window) {
      const out = [];
      for (let i = this.rows.length - 1; i >= 0 && out.length < window; i--) { const r = this.rows[i]; if (r.label !== null && pred(r)) out.push(r); }
      return out;
    }
    performance(version, window = this.s.drift_window, shadow = false) {
      const rows = this.labeled((r) => (shadow ? r.shadow_version : r.model_version) === version, window);
      return perf(rows.map((r) => [shadow ? r.shadow_score : r.model_score, r.label, r.amount, r.card_id]), this.s.review_threshold);
    }
    baseline(v) {
      if (this.baselines[v]) return this.baselines[v];
      const p = this.performance(v, this.s.drift_window * 2);
      if (p.fraud_cards < 80) return null;
      this.baselines[v] = [p.card_recall, p.fraud_cards];
      this.event("model", `Live baseline for ${v}: catches ${pct0(p.card_recall)} of fraud attacks (${p.fraud_cards} compromised cards). Drift is measured against this.`);
      return this.baselines[v];
    }
    monitoring() {
      const champ = this.champion.version;
      const rows = [];
      for (let i = this.rows.length - 1; i >= 0 && rows.length < this.s.drift_window; i--) if (this.rows[i].model_version === champ) rows.push(this.rows[i]);
      if (rows.length < 200) return { status: "warming_up", rows: rows.length, model: champ };
      const cmp = compare(this.champion.meta.reference, rows.map((r) => r.features), rows.map((r) => r.model_score));
      const worst = Object.entries(cmp.features).sort((a, b) => b[1].psi - a[1].psi)[0];
      const p = this.performance(champ);
      const base = this.baseline(champ);
      let drop = null, z = null;
      if (base && p.fraud_cards >= 30) {
        const [p0, n0] = base, p1 = p.card_recall, n1 = p.fraud_cards;
        drop = +(p0 - p1).toFixed(4);
        const pooled = (p0 * n0 + p1 * n1) / (n0 + n1), se = Math.sqrt(pooled * (1 - pooled) * (1 / n0 + 1 / n1));
        z = se > 0 ? +((p0 - p1) / se).toFixed(2) : 0;
      }
      let status = worst[1].psi >= this.s.psi_alert ? "drift" : worst[1].psi >= this.s.psi_warn ? "warning" : "stable";
      if (drop !== null && drop >= this.s.recall_drop_alert && z >= 3) status = "drift";
      return { status, model: champ, rows: rows.length, worst_feature: worst[0], worst_psi: worst[1].psi, features: cmp.features, score: cmp.score, performance: p,
        train_recall: base ? base[0] : null, baseline_cards: base ? base[1] : null, recall_drop: drop, z,
        thresholds: { warn: this.s.psi_warn, alert: this.s.psi_alert, recall_drop: this.s.recall_drop_alert } };
    }
    timeline(size = 500, buckets = 20) {
      const rows = this.labeled(() => true, size * buckets).reverse();
      const out = [];
      for (let i = 0; i < rows.length; i += size) {
        const c = rows.slice(i, i + size);
        if (c.length < size / 2) continue;
        const p = perf(c.map((r) => [r.model_score, r.label, r.amount, r.card_id]), this.s.review_threshold);
        const counts = {};
        for (const r of c) counts[r.model_version] = (counts[r.model_version] || 0) + 1;
        p.model = Object.entries(counts).sort((a, b) => b[1] - a[1])[0][0];
        out.push(p);
      }
      return out;
    }

    // ----------------------------------------------------------- lifecycle
    retrain(reason) {
      if (this.training) throw new HttpError(409, "A model is already training.");
      if (this.challenger) throw new HttpError(409, `Model ${this.challenger.version} is still being evaluated. Promote or reject it first.`);
      const labeled = this.rows.reduce((a, r) => a + (r.label !== null), 0);
      if (labeled < this.s.min_labels_for_retrain) throw new HttpError(409, `Need at least ${this.s.min_labels_for_retrain} labeled payments to retrain (have ${labeled}).`);
      const version = "v" + (this.models.size + 1);
      this.training = true;
      this.trainingStatus = `Training ${version}...`;
      setTimeout(() => {
        const parent = this.champion.version;
        const m = this.addModel(version, this.b.challenger, "shadow", 0, parent);
        this.challenger = m;
        this.canaryRouted = 0;
        this.training = false;
        this.trainingStatus = "";
        this.lastRetrain = Date.now();
        const mt = this.b.challenger.metrics;
        this.event("model", `Model ${version} trained (${reason}) on ${(this.b.challenger.trained_on.bootstrap_rows + this.b.challenger.trained_on.live_rows).toLocaleString("en-US")} payments, AUC ${mt.auc.toFixed(3)}. Running in shadow mode next to ${parent}: it scores every payment but decides nothing. (Browser demo: this model was trained ahead of time by the Python pipeline.)`);
      }, 3000);
      return version;
    }
    compareChallenger() {
      if (!this.challenger) return null;
      const cv = this.challenger.version;
      const rows = this.labeled((r) => r.shadow_version === cv || r.model_version === cv, 20000);
      const ch = [], cl = [];
      for (const r of rows) {
        const canary = r.model_version === cv;
        ch.push([canary ? r.shadow_score : r.score, r.label, r.amount, r.card_id]);
        cl.push([canary ? r.score : r.shadow_score, r.label, r.amount, r.card_id]);
      }
      const champ = perf(ch, this.s.review_threshold), chal = perf(cl, this.s.review_threshold);
      const [verdict, why] = gate(champ, chal, this.s.shadow_min_labeled);
      return { champion: this.champion.version, challenger: cv, stage: this.challenger.stage, traffic_pct: this.challenger.pct, labeled: rows.length,
        needed: this.s.shadow_min_labeled, champion_perf: champ, challenger_perf: chal, verdict, why, canary_routed: this.canaryRouted };
    }
    setStage(version, stage, pct = 10, reason = "manual") {
      const c = this.challenger;
      if (!c || c.version !== version) throw new HttpError(409, `${version} is not the model under evaluation.`);
      if (stage === "shadow") { c.stage = "shadow"; c.pct = 0; this.event("model", `${version} back in shadow mode (${reason}).`); }
      else if (stage === "canary") { c.stage = "canary"; c.pct = Math.max(1, Math.min(99, pct)); this.canaryRouted = 0; this.event("model", `${version} now decides ${c.pct}% of payments (canary, ${reason}).`); }
      else if (stage === "champion") {
        const old = this.champion;
        old.live_metrics = this.performance(old.version); old.stage = "retired"; old.pct = 0;
        c.stage = "champion"; c.pct = 100;
        this.champion = c; this.challenger = null;
        this.event("model", `${version} promoted to champion (${reason}). ${old.version} retired, kept for rollback.`);
      } else if (stage === "retired") {
        c.live_metrics = this.performance(version, undefined, true); c.stage = "retired"; c.pct = 0; this.challenger = null;
        this.event("model", `${version} rejected (${reason}). ${this.champion.version} stays live.`);
      } else throw new HttpError(422, "Unknown stage.");
    }
    rollback() {
      const cur = this.champion;
      if (!cur.parent) throw new HttpError(409, `${cur.version} has no previous model to roll back to.`);
      if (this.challenger) this.setStage(this.challenger.version, "retired", 0, "rollback");
      const prev = this.models.get(cur.parent);
      cur.live_metrics = this.performance(cur.version); cur.stage = "retired"; cur.pct = 0;
      prev.stage = "champion"; prev.pct = 100; this.champion = prev;
      this.event("model", `Rolled back from ${cur.version} to ${prev.version}.`);
      return prev.version;
    }
    lifecycleTick() {
      if (!this.challenger && !this.training && this.autoRetrain) {
        if (Date.now() - this.lastRetrain > 60000) {
          const mon = this.monitoring();
          if (mon.status === "drift") {
            const what = mon.recall_drop !== null && mon.recall_drop >= this.s.recall_drop_alert ? `share of fraud attacks caught fell ${Math.round(mon.recall_drop * 100)} points` : `${mon.worst_feature} PSI ${mon.worst_psi.toFixed(2)}`;
            try { const v = this.retrain(`drift detected (${what})`); this.event("drift", `Drift detected: ${what}. Retraining ${v} automatically.`); }
            catch { this.lastRetrain = Date.now(); }
          }
        }
        return;
      }
      if (!this.challenger || !this.autoPromote) return;
      const c = this.compareChallenger();
      if (this.challenger.stage === "shadow") {
        if (c.verdict === "promote") this.setStage(c.challenger, "canary", this.s.canary_steps[0], "passed shadow test: " + c.why);
        else if (c.verdict === "reject") this.setStage(c.challenger, "retired", 0, c.why);
      } else if (this.challenger.stage === "canary") {
        if (c.verdict === "reject") { this.setStage(c.challenger, "retired", 0, "canary guardrail: " + c.why); return; }
        if (this.canaryRouted >= this.s.canary_step_txns * Math.max(1, Math.floor(this.challenger.pct / 10))) {
          const steps = this.s.canary_steps.filter((s) => s > this.challenger.pct);
          if (!steps.length || steps[0] >= 100) this.setStage(c.challenger, "champion", 100, "canary rollout completed");
          else this.setStage(c.challenger, "canary", steps[0], "canary step healthy");
        }
      }
    }
    autoReview(limit = 200) {
      let n = 0;
      for (const r of this.rows) { if (n >= limit) break; if (r.decision === "review" && r.label === null) { r.label = r.truth_fraud; r.label_source = "simulated_analyst"; r.labeled_at = Date.now() / 1000; n++; } }
      if (n) this.event("review", `Simulated analyst resolved ${n} review(s).`);
      return n;
    }

    // ----------------------------------------------------------- endpoints
    stats() {
      const now = Date.now() / 1000, t = this.totals, g = (k) => t[k] || 0;
      const recent = this.wall.filter(([ts]) => now - ts <= 10).length;
      const lat = this.latencies.slice().sort((a, b) => a - b);
      const q = (x) => (lat.length ? +lat[Math.min(lat.length - 1, Math.floor(x * lat.length))].toFixed(3) : null);
      const series = Array.from({ length: 120 }, (_, i) => ({ allow: 0, review: 0, block: 0, ago: 119 - i }));
      for (const [ts, d] of this.wall) { const ago = Math.floor(now - ts); if (ago >= 0 && ago < 120) series[119 - ago][d]++; }
      const dec = Object.fromEntries(DECISIONS.map((d) => [d, g(d + "_fraud") + g(d + "_genuine")]));
      const total = DECISIONS.reduce((a, d) => a + dec[d], 0);
      return { tps: +(recent / 10).toFixed(1), total, decisions: dec, fraud_total: DECISIONS.reduce((a, d) => a + g(d + "_fraud"), 0),
        fraud_caught: g("block_fraud") + g("review_fraud"), fraud_missed: g("allow_fraud"), false_blocks: g("block_genuine"), false_reviews: g("review_genuine"),
        money_saved: +(g("block_fraud_amount") + g("review_fraud_amount")).toFixed(2), money_lost: +g("allow_fraud_amount").toFixed(2),
        genuine_blocked_amount: +g("block_genuine_amount").toFixed(2), latency: { p50: q(0.5), p95: q(0.95), p99: q(0.99), max: lat.length ? +lat[lat.length - 1].toFixed(3) : null },
        pending_reviews: this.rows.reduce((a, r) => a + (r.decision === "review" && r.label === null), 0), series,
        champion: this.champion.version, challenger: this.challenger ? this.challenger.version : null, challenger_stage: this.challenger ? this.challenger.stage : null,
        challenger_pct: this.challenger ? this.challenger.pct : 0, training: this.training, training_status: this.trainingStatus, sim_clock: this.sim.clock, simulator: this.simState() };
    }
    simState() { return { running: this.running, rate: this.rate, attack: this.sim.attackActive, new_pattern: this.sim.newPattern, auto_retrain: this.autoRetrain, auto_promote: this.autoPromote, token_required: false }; }
    modelRow(m) {
      const meta = m.meta;
      const live = ["champion", "shadow", "canary"].includes(m.stage) ? this.performance(m.version, undefined, m.stage === "shadow") : m.live_metrics;
      return { version: m.version, created_at: m.created_at, stage: m.stage, traffic_pct: m.pct, metrics: meta.metrics, trained_on: meta.trained_on, parent: m.parent, live_metrics: live };
    }
    detail(id) {
      const r = this.byId.get(id);
      if (!r) throw new HttpError(404, "Payment not found.");
      const out = { ...r };
      const m = this.models.get(r.model_version);
      const [p, raw] = m.model.explain(FEATURE_NAMES.map((k) => r.features[k]));
      const contrib = { ...raw };
      if ("log_amount" in contrib) { contrib.amount = (contrib.amount || 0) + contrib.log_amount; delete contrib.log_amount; }
      out.model_probability = +p.toFixed(5);
      out.contributions = Object.entries(contrib).map(([k, v]) => ({ feature: k, label: LABELS[k] || k, value: describe(k, r.features[k] || 0), impact: +v.toFixed(4) }))
        .sort((a, b) => Math.abs(b.impact) - Math.abs(a.impact)).slice(0, 12);
      out.lowering = lowering(raw, r.features);
      const hist = [];
      const idx = this.rows.indexOf(r);
      for (let i = idx - 1; i >= 0 && i > idx - 40000 && hist.length < 8; i--) if (this.rows[i].card_id === r.card_id) hist.push(this.rows[i]);
      out.card_history = hist;
      out.pattern_description = this.b.patterns[r.pattern] || "Normal customer behaviour";
      return out;
    }
    list(q) {
      const lim = Math.min(200, +q.get("limit") || 50), off = +q.get("offset") || 0;
      const filters = [];
      const dec = q.get("decision"), label = q.get("label"), truth = q.get("truth"), cat = q.get("category"), min = q.get("min_score"), s = (q.get("q") || "").trim();
      if (dec) filters.push((r) => r.decision === dec);
      if (label === "fraud") filters.push((r) => r.label === 1);
      if (label === "genuine") filters.push((r) => r.label === 0);
      if (label === "pending") filters.push((r) => r.label === null && r.decision === "review");
      if (label === "none") filters.push((r) => r.label === null);
      if (truth) filters.push((r) => r.truth_fraud === (truth === "fraud" ? 1 : 0));
      if (cat) filters.push((r) => r.merchant_category === cat);
      if (min) filters.push((r) => r.score >= +min);
      if (s) filters.push((r) => r.txn_id === s || r.card_id === s || r.device_id === s);
      const items = [];
      let total = 0;
      for (let i = this.rows.length - 1; i >= 0 && total <= 10000; i--) {
        const r = this.rows[i];
        if (!filters.every((f) => f(r))) continue;
        if (total >= off && items.length < lim) items.push({ ...r, top_reason: r.reasons.length ? r.reasons[0].label : "" });
        total++;
      }
      return { items, total, limit: lim, offset: off };
    }
    backtest(body) {
      const rule = validateRule(body);
      const rows = this.rows.slice(-10000);
      let hits = 0, fraud = 0, genuine = 0, unknown = 0, changed = 0, fa = 0, ga = 0;
      const examples = [];
      for (const r of rows) {
        if (!ruleMatches(rule, { ...r, ...r.features })) continue;
        hits++;
        if (r.label === 1) { fraud++; fa += r.amount; } else if (r.label === 0) { genuine++; ga += r.amount; } else unknown++;
        if ((["block", "review"].includes(rule.action) && r.decision === "allow") || (rule.action === "allow" && r.decision !== "allow")) changed++;
        if (examples.length < 5) examples.push({ txn_id: r.txn_id, amount: r.amount, decision: r.decision, label: r.label });
      }
      return { scanned: rows.length, hits, hit_rate: rows.length ? +(hits / rows.length).toFixed(5) : 0, known_fraud: fraud, known_genuine: genuine, unknown_outcome: unknown,
        precision: fraud + genuine ? +(fraud / (fraud + genuine)).toFixed(4) : null, fraud_amount: +fa.toFixed(2), genuine_amount: +ga.toFixed(2), would_change_decision: changed, examples };
    }
    handle(method, url, body) {
      const u = new URL(url, location.href);
      const p = u.pathname.replace(/^.*?(\/api\/|\/health)/, "$1");
      const q = u.searchParams;
      let m;
      if (p === "/health") return { status: "ok", version: "demo", simulator_running: this.running };
      if (method === "GET" && p === "/api/stats") return this.stats();
      if (method === "GET" && p === "/api/feed") { const after = +q.get("after") || 0; return { items: this.recent.filter((r) => r.processed_at > after).slice(-(+q.get("limit") || 60)) }; }
      if (method === "GET" && p === "/api/transactions") return this.list(q);
      if (method === "GET" && (m = p.match(/^\/api\/transactions\/(.+)$/))) return this.detail(decodeURIComponent(m[1]));
      if (method === "GET" && p === "/api/reviews") {
        const pending = this.rows.filter((r) => r.decision === "review" && r.label === null);
        const done = this.rows.filter((r) => r.decision === "review" && r.label !== null);
        return { items: pending.slice().sort((a, b) => b.score - a.score || a.seq - b.seq).slice(0, +q.get("limit") || 50),
          recent: done.slice().sort((a, b) => b.labeled_at - a.labeled_at || b.seq - a.seq).slice(0, 15),
          summary: { n: done.length, fraud: done.filter((r) => r.label === 1).length, genuine: done.filter((r) => r.label === 0).length, by_analyst: done.filter((r) => r.label_source === "analyst").length },
          pending: pending.length };
      }
      if (method === "POST" && p === "/api/reviews/auto") return { resolved: this.autoReview() };
      if (method === "POST" && (m = p.match(/^\/api\/reviews\/(.+)$/))) {
        if (!["fraud", "genuine"].includes(body.label)) throw new HttpError(422, "label must be 'fraud' or 'genuine'");
        const r = this.byId.get(decodeURIComponent(m[1]));
        if (!r) throw new HttpError(404, "Payment not found.");
        Object.assign(r, { label: body.label === "fraud" ? 1 : 0, label_source: "analyst", labeled_at: Date.now() / 1000, review_note: body.note || null });
        return { ok: true };
      }
      if (method === "GET" && p === "/api/models") {
        return { items: [...this.models.values()].sort((a, b) => b.created_at - a.created_at).map((x) => this.modelRow(x)), comparison: this.compareChallenger(),
          training: this.training, training_status: this.trainingStatus, auto_retrain: this.autoRetrain, auto_promote: this.autoPromote, canary_steps: this.s.canary_steps };
      }
      if (method === "POST" && p === "/api/models/retrain") return { version: this.retrain("manual") };
      if (method === "POST" && p === "/api/models/rollback") return { champion: this.rollback() };
      if (method === "POST" && p === "/api/models/auto") {
        if (body.auto_retrain !== undefined) this.autoRetrain = !!body.auto_retrain;
        if (body.auto_promote !== undefined) this.autoPromote = !!body.auto_promote;
        return { auto_retrain: this.autoRetrain, auto_promote: this.autoPromote };
      }
      if (method === "POST" && (m = p.match(/^\/api\/models\/([^/]+)\/stage$/))) { this.setStage(decodeURIComponent(m[1]), body.stage, body.traffic_pct || 10); return { ok: true }; }
      if (method === "GET" && p === "/api/monitoring") {
        const out = this.monitoring();
        out.timeline = this.timeline();
        out.labels = { total: this.rows.length, labeled: this.rows.reduce((a, r) => a + (r.label !== null), 0),
          chargebacks: this.rows.reduce((a, r) => a + (r.label_source === "chargeback"), 0),
          reviewed: this.rows.reduce((a, r) => a + (r.label_source === "analyst" || r.label_source === "simulated_analyst"), 0) };
        return out;
      }
      if (method === "GET" && p === "/api/rules") {
        const counts = {};
        for (const r of this.rows.slice(-5000)) for (const h of r.rule_hits) counts[h.id] = (counts[h.id] || 0) + 1;
        return { items: this.rules.map((r) => ({ ...r, hits_last_5000: counts[r.id] || 0 })), fields: FIELDS, ops: OPS, categories: CATEGORIES };
      }
      if (method === "POST" && p === "/api/rules/backtest") return this.backtest(body);
      if (method === "POST" && p === "/api/rules") {
        const r = validateRule(body);
        r.id = "r_" + Math.random().toString(16).slice(2, 10);
        this.rules.push(r);
        this.event("rule", `Rule created: ${r.name} (${r.mode}).`);
        return r;
      }
      if ((m = p.match(/^\/api\/rules\/(.+)$/))) {
        const id = decodeURIComponent(m[1]), i = this.rules.findIndex((r) => r.id === id);
        if (i < 0) throw new HttpError(404, "Rule not found.");
        if (method === "DELETE") { const [g] = this.rules.splice(i, 1); this.event("rule", `Rule deleted: ${g.name}.`); return { ok: true }; }
        if (method === "PUT") { const r = validateRule(body); r.id = id; this.rules[i] = r; this.event("rule", `Rule updated: ${r.name} (${r.mode}).`); return r; }
      }
      if (p === "/api/simulator") {
        if (method === "POST") {
          if (body.running !== undefined) this.running = !!body.running;
          if (body.rate !== undefined) { if (body.rate < 1 || body.rate > 500) throw new HttpError(422, "rate must be between 1 and 500"); this.rate = +body.rate; }
          if (body.attack) { this.sim.startAttack(); this.event("attack", "Simulated fraud attack started: a card-testing wave for 30 simulated minutes."); }
          else if (body.attack === false) this.sim.attackUntil = 0;
          if (body.new_pattern !== undefined && !!body.new_pattern !== this.sim.newPattern) {
            this.sim.newPattern = !!body.new_pattern;
            this.event("attack", "New fraud pattern switched " + (body.new_pattern ? "ON: a crypto mule ring the live model has never seen." : "off."));
          }
        }
        return this.simState();
      }
      if (method === "POST" && p === "/api/score") {
        if (!body.card_id || !(body.amount >= 0) || !CATEGORIES.includes(body.merchant_category)) throw new HttpError(422, "card_id, a non-negative amount and a known merchant category are required.");
        const txn = { txn_id: "api", ts: this.sim.clock, currency: "USD", merchant_id: "m_api", ...body, country: String(body.country || "IN").toUpperCase(), amount: +body.amount };
        const t0 = performance.now();
        const f = this.features.compute(txn);
        const res = this.decide(this.champion, FEATURE_NAMES.map((k) => f[k]), { ...txn, ...f });
        const lat = performance.now() - t0;
        return { decision: res.decision, score: res.score, model_score: res.modelScore, model_version: this.champion.version,
          reasons: reasons(res.contrib, f).concat(res.hits.map((r) => ({ kind: "rule", rule_id: r.id, label: r.name, mode: r.mode, action: r.action, points: r.points }))),
          features: f, latency_ms: +lat.toFixed(3) };
      }
      if (method === "GET" && p === "/api/events") return { items: this.events.slice(-(+q.get("limit") || 40)).reverse() };
      if (method === "GET" && p === "/api/meta") return { patterns: this.b.patterns, categories: CATEGORIES, features: LABELS };
      throw new HttpError(404, "Not found in the browser demo.");
    }
  }

  // ------------------------------------------------------------------ wiring
  let engine = null, bootError = null;
  const ready = fetch("demo/models.json")
    .then((r) => { if (!r.ok) throw new Error("Could not load the demo models."); return r.json(); })
    .then((b) => {
      FEATURE_NAMES = b.feature_names; LABELS = b.feature_labels; FIELDS = b.fields; OPS = b.ops;
      engine = new Engine(b);
      engine.boot();
      let carry = 0, lastHouse = 0, lastLife = 0;
      setInterval(() => {
        if (engine.running) { carry += engine.rate * 0.1; const n = Math.floor(carry); carry -= n; if (n) engine.stepN(n); }
        const now = Date.now();
        if (now - lastHouse > 1000) { lastHouse = now; engine.matureLabels(); }
        if (now - lastLife > 5000) { lastLife = now; engine.lifecycleTick(); }
      }, 100);
    })
    .catch((e) => { bootError = e; });

  window.FS_DEMO = {
    async call(method, url, body) {
      await ready;
      if (bootError) { const e = new Error(bootError.message); e.status = 500; throw e; }
      try {
        return JSON.parse(JSON.stringify(engine.handle(method, url, body || {})));
      } catch (e) {
        if (!e.status) e.status = 500;
        throw e;
      }
    },
  };

  document.addEventListener("DOMContentLoaded", () => {
    const bar = document.getElementById("demo-bar");
    if (!bar) return;
    bar.hidden = false;
    bar.innerHTML = `<b>Interactive demo</b><span>Runs entirely in your browser with simulated payments: nothing is sent anywhere. The models are the real trees trained by the Python pipeline; a browser cannot train, so "retrain" loads a challenger trained ahead of time.</span>
      <a href="https://github.com/katrine-daniel/FraudShield">Source &amp; full app on GitHub</a><a href="#/" id="demo-restart">Restart demo</a>`;
    document.getElementById("demo-restart").addEventListener("click", (e) => { e.preventDefault(); location.hash = "#/"; location.reload(); });
  });
})();
