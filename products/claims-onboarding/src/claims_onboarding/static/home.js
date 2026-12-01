/* The home screen's script (external: the CSP has no 'unsafe-inline'). */
function configName(c) {
  var parts = String(c || "").split(":"), sig = {heuristics: "heading heuristics", retrieval: "similar approved columns", llm: "model"};
  var model = {"gemini-35-flash-lite": "Gemini 3.5 Flash-Lite", "groq-oss": "Groq gpt-oss-120b"}[parts[1]] || parts[1];
  return parts[0].split("+").map(function (x) { return x === "llm" && model ? model : (sig[x] || x); }).join(" + ");
}
function pct(x) { return x == null ? "–" : Math.round(x * 1000) / 10 + "%"; }
function tile(v, k, cls) { return "<div class='metric'><div class='v " + (cls || "") + "'>" + App.esc(v) + "</div><div class='k'>" + App.esc(k) + "</div></div>"; }
function showResults(s, live) {
  var m = s.mapping || {}, r = s.rules_agreement || {}, p = s.privacy || {}, el = document.getElementById("metrics"),
    nm = s.names || {}, ind = nm.independent || null;
  var left = m.heldout_abstain_rate == null ? "" : "; " + pct(m.heldout_abstain_rate) + " left for a person";
  el.innerHTML =
    "<div class='metric headline'>" + "<div class='v " + (m.heldout_wrong_confident === 0 ? "ok" : "bad") + "'>" +
      App.esc(m.heldout_wrong_confident == null ? "–" : m.heldout_wrong_confident) + "</div><div class='k'>Wrong-confident suggestions</div></div>" +
    tile(pct(m.heldout_accuracy_on_suggested), "Mapping accuracy on the suggestions it makes (synthetic held-out clients" + left + ")") +
    tile(r.matched == null ? "–" : r.matched + "/" + r.keyed_errors, "Rules agreement with the answer keys (" + (r.files || "–") + " files)", r.matched === r.keyed_errors ? "ok" : "bad") +
    tile(p.pii_columns_unmasked == null ? "–" : p.pii_columns_unmasked + " of " + (p.pii_columns || "–"), "PII columns left unmasked: a column-level measure (clients 1–13). It says nothing about names inside free text; see the next tile", p.pii_columns_unmasked === 0 ? "ok" : "bad") +
    (ind == null ? "" : tile(pct(ind.recall), "Free-text names fully masked (" + (s.profile === "light" ? "light" : "full") + " profile, on an independent public set of " + ind.names + " names; a partly masked name is a miss). " + pct(ind.false_positive_rate) + " of " + ind.clean_documents + " clean documents were falsely flagged. The weaker measure, shown beside the column one; our own held-out figure is on Metrics", ind.recall >= 0.95 && ind.false_positive_rate <= 0.05 ? "ok" : "bad")) +
    (live == null ? "" : tile(live, "Files processed in this tenant"));
  if (s.profile === "light") {
    document.getElementById("profile-note").innerHTML = " This demo runs the <strong>light</strong> profile " +
      "(a 512 MB host: API models instead of local ones); some guardrail numbers are lower than the full profile's. " +
      "<a href='/ui/profiles'>Light vs full</a>.";
  }
  document.getElementById("metrics-note").innerHTML = "Mapping: " + App.esc(configName(m.config)) + ", on held-out clients 11–13. Every number links to its source on the <a href='/ui/metrics'>Metrics</a> screen (sign in).";
}
(async function () {
  // signed out or in, the pitch and the committed results are visible; only the live count needs sign-in
  var pub = await fetch("/ui/summary").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  if (pub) showResults(pub, null); else document.getElementById("metrics").innerHTML = "<p class='muted'>The results aren't available right now.</p>";
  App.ready(async function () {
    var v = document.getElementById("visit"); if (v) v.hidden = true;  // already signed in
    var res = await App.api("/summary"); if (res.ok) showResults(res.body, res.body.files_processed);
  });
})();
