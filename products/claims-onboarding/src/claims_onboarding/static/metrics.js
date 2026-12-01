/* The metrics screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(async function () {
  var live = document.getElementById("live"), ev = document.getElementById("evalr");
  var REPO = "https://github.com/rrvelmineti/ai-portfolio/blob/main/";
  var esc = App.esc;
  function num(x, d) { return x === null || x === undefined ? "n/a" : Number(x).toFixed(d === undefined ? 0 : d); }
  function dur(s) { if (s === null || s === undefined) return "n/a"; return s < 90 ? num(s, 1) + " s" : s < 5400 ? num(s / 60, 1) + " min" : num(s / 3600, 1) + " h"; }
  function usd(x) { return x === null || x === undefined ? "n/a" : "$" + Number(x).toFixed(4); }
  function pct(x) { return x === null || x === undefined ? "n/a" : (x * 100).toFixed(0) + "%"; }
  function stat(label, value, sub) {
    return "<div class='card'><div class='muted'>" + esc(label) + "</div><div class='stat'>" +
      esc(value) + "</div>" + (sub ? "<div class='muted'>" + esc(sub) + "</div>" : "") + "</div>";
  }
  function kv(obj) {
    var k = Object.keys(obj); if (!k.length) return "<p class='muted'>None.</p>";
    return "<table><tbody>" + k.map(function (x) { return "<tr><td>" + esc(x.replace(/_/g, " ")) + "</td><td>" + esc(obj[x]) + "</td></tr>"; }).join("") + "</tbody></table>";
  }
  var r = await App.api("/stats");
  if (!r.ok) { App.err(live, r); ev.innerHTML = ""; return; }
  var L = r.body.live, F = L.files, T = L.time_to_ready, R = L.recurring, U = L.rules, A = L.ai;
  live.innerHTML =
    "<div class='grid'>" +
    stat("Files processed", F.processed, num(F.rows) + " rows") +
    (T.median_seconds != null && T.median_seconds >= 60 ? stat("Intake to ready", dur(T.median_seconds), "median; p90 " + dur(T.p90_seconds) + " over " + T.files + " files") :
      stat("Intake to ready", "n/a", T.files ? "seeded files finish in seconds, so the time isn't meaningful here" : "no file has reached ready yet")) +
    stat("Auto-accept rate", pct(R.auto_accept_rate), R.auto_accepted + " of " + R.files + " recurring files") +
    stat("Waiting for a person", R.waiting, "recurring exceptions") +
    stat("AI calls", A.calls, A.errors + " failed") +
    stat("AI latency", A.latency_ms_p50 === null ? "n/a" : num(A.latency_ms_p50) + " ms", "median; p95 " + (A.latency_ms_p95 === null ? "n/a" : num(A.latency_ms_p95) + " ms")) +
    "</div><p class='muted'>" + esc(T.note) + "</p>" +
    "<h3>Files by status</h3>" + kv(F.by_status) +
    "<h3>Recurring exceptions by reason</h3>" + kv(R.exceptions_by_reason) +
    "<h3>Rule failures</h3><p>" + U.failing_rule_results + " failing rule results (" + esc(Object.keys(U.by_severity).map(function (s) { return U.by_severity[s] + " " + s; }).join(", ") || "none") + ").</p>" +
    (U.top_rules.length ? (U.failing_rule_results > U.top_rules.length ? "<p class='muted'>Top " + U.top_rules.length + " of " + U.failing_rule_results + " failing rules, most files first.</p>" : "") + "<div class='scroll'><table><thead><tr><th>Rule</th><th>Field</th><th>Files</th><th>Failed rows</th></tr></thead><tbody>" +
      U.top_rules.map(function (x) { return "<tr><td><code>" + esc(x.rule) + "</code></td><td>" + esc(x.field) + "</td><td>" + x.files + "</td><td>" + x.failed_rows + "</td></tr>"; }).join("") + "</tbody></table></div>" : "") +
    "<h3>AI cost</h3><div class='grid'>" +
    stat("Actual cost", A.actual_cost_usd ? usd(A.actual_cost_usd) : "no price recorded", "free tiers") +
    stat("Estimated per file at paid rates", usd(A.estimated_per_file_usd), "ESTIMATE") +
    stat("Estimated per 1,000 rows at paid rates", usd(A.estimated_per_1000_rows_usd), "ESTIMATE") +
    "</div><p class='muted'>" + esc(A.estimate_note) + " Prices as of " + esc(A.estimate_as_of) + ". " + esc(A.actual_cost_note) +
    (A.calls_not_priced ? " " + A.calls_not_priced + " calls (embeddings, calls with no recorded model, or a model without a listed price) are not in the estimate." : "") + "</p>" +
    "<p class='muted'>Models: " + esc(Object.keys(A.models).map(function (m) { return m + " (" + A.models[m] + ")"; }).join(", ") || "none") + "</p>";
  var rows = r.body.evaluation;
  ev.innerHTML = rows.length ? "<div class='scroll'><table><thead><tr><th>Measure</th><th>Result</th><th>Basis</th><th>Source</th></tr></thead><tbody>" +
    rows.map(function (x) { return "<tr><td>" + esc(x.label) + "</td><td><strong>" + esc(x.value) + "</strong></td><td>" + esc(x.detail) +
      "</td><td><a href='" + REPO + encodeURI(x.source) + "'>" + esc(x.source.split("/").pop()) + "</a></td></tr>"; }).join("") + "</tbody></table></div>" +
    "<p class='muted'>Synthetic data. The held-out sets were written separately from the detectors; the author of the data and the detectors is the same person (see the case study's limits).</p>"
    : "<p class='muted'>The results documents aren't shipped with this build.</p>";
});
