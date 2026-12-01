/* The mapping screen's script (external: the CSP has no 'unsafe-inline'). */
function configName(c) {
  var parts = String(c || "").split(":"), sig = {heuristics: "heading heuristics", retrieval: "similar approved columns", llm: "model"};
  var model = {"gemini-35-flash-lite": "Gemini 3.5 Flash-Lite", "groq-oss": "Groq gpt-oss-120b"}[parts[1]] || parts[1];
  return parts[0].split("+").map(function (x) { return x === "llm" && model ? model : (sig[x] || x); }).join(" + ");
}
App.ready(function () {
  var view = null, fileId = null, esc = App.esc, $ = function (id) { return document.getElementById(id); };
  var TARGETS = ["claim_id","member_id","member_dob","provider_npi","service_date","paid_date",
    "diagnosis_code","procedure_code","place_of_service","billed_amount","allowed_amount",
    "paid_amount","claim_status","unmapped"];
  var DECISION = {suggest: ["Suggested", "info"], withheld: ["Withheld", "bad"], abstain: ["Unsure", "warn"], ambiguous: ["Two candidates", "warn"]};
  function badge(c) {
    if (c.mapping && c.mapping.status === "approved") return "<span class='badge ok'>Approved</span>";
    if (c.mapping && c.mapping.status === "rejected") return "<span class='badge bad'>Rejected</span>";
    if (c.carried_from_version != null) return "<span class='badge ok'>Carried from v" + esc(c.carried_from_version) + "</span>";
    var d = DECISION[c.decision] || [String(c.decision).replace(/_/g, " "), "warn"];
    return "<span class='badge " + d[1] + "'>" + esc(d[0]) + "</span>";
  }
  function render() {
    var r = view.run, approved = 0, html = r ? "<p class='muted'>Signals: " + esc(configName(r.config)) +
      " · " + esc(((r.latency_ms || 0) / 1000).toFixed(1)) + " s" +
      (r.cached ? " · model answer reused" : "") + "</p>" : "";
    var carried = view.columns.filter(function (c) { return c.carried_from_version != null; }).length;
    html += "<p>File status: " + App.badge(view.file_status) + "</p>";
    if (carried) html += "<div class='note info'>This is a recurring file: <strong>" + carried + " column" + (carried === 1 ? "" : "s") +
      "</strong> carried their approved mapping from the client's mapping v" + esc(view.columns.filter(function (c) { return c.carried_from_version != null; })[0].carried_from_version) +
      " with no model call. Only the columns that changed need a decision" + (r ? "" : "; press <strong>Suggest mappings</strong> for them (one small model call), or choose a target by hand") + ".</div>";
    if (r && r.model_error) html += "<div class='note warn'>The model call failed (" + esc(r.model_error) + "); these suggestions use the other signals only.</div>";
    html += "<div class='scroll'><table><thead><tr><th>Column</th><th>Status</th><th>Suggestion</th><th>Confidence</th><th>Why</th><th>Decide</th></tr></thead><tbody>";
    view.columns.forEach(function (c, i) {
      var isCarried = c.carried_from_version != null, pct = Math.round((c.confidence || 0) * 100);
      if (c.mapping && c.mapping.status === "approved") approved++;
      var chosen = c.mapping && c.mapping.status !== "rejected" ? c.mapping.target_field : (c.target || "");
      var opts = "<option value=''>choose…</option>" + TARGETS.map(function (t) { return "<option" + (t === chosen ? " selected" : "") + ">" + t + "</option>"; }).join("");
      var cands = c.decision !== "suggest" && c.candidates.length ? "<div class='muted'>maybe: " + c.candidates.map(function (x) { return esc(x[0]) + " (" + Math.round(x[1] * 100) + "%)"; }).join(", ") + "</div>" : "";
      html += "<tr><td><code>" + esc(c.header) + "</code></td><td>" + badge(c) + "</td><td>" + (c.target ? "<strong>" + esc(c.target) + "</strong>" : "<span class='muted'>–</span>") + cands +
        "</td><td><span class='bar-meter' data-w='" + pct * 0.6 + "'></span>" + pct + "%</td><td class='muted'>" + esc(c.reason) +
        "</td><td>" + (isCarried ? "<span class='muted'>carried: nothing to decide</span><select data-i='" + i + "' class='pick' aria-label='Target field for " + esc(c.header) + "' hidden></select>" : "<select data-i='" + i + "' class='pick' aria-label='Target field for " + esc(c.header) + "'>" + opts + "</select>") +
        (c.mapping && c.mapping.status === "suggested" ? " <label><input type='checkbox' class='ok-box' data-i='" + i + "' " + (c.confidence >= 0.8 ? "checked" : "") + "> approve</label>" : "") +
        "</td></tr>";
    });
    html += "</tbody></table></div><p class='row'><button id='save'>Save decisions</button> <span class='muted'>" + approved + " of " + view.columns.length +
      " approved. Ticked suggestions are approved; a changed target is your edit.</span></p>";
    $("out").innerHTML = html;
    $("save").onclick = save;
  }
  // the two suggest buttons: the model one also needs AI calls left; the no-model one never does
  var canSuggest = false, fileLoaded = false;
  function syncButtons() {
    var q = App.quota(), spent = q && q.enabled && q.exhausted;
    $("run").disabled = !(fileLoaded && canSuggest) || spent;
    $("run").title = !fileLoaded ? "Loading the file list…" : !canSuggest ? "Suggestions are made for a masked file" :
      spent ? "No AI calls left: use Suggest without a model" : "";
    $("run-nomodel").disabled = !(fileLoaded && canSuggest);
    $("run-nomodel").title = $("run-nomodel").disabled ? $("run").title : "No AI call: column headings only";
    $("run-nomodel").className = spent && canSuggest ? "" : "secondary";  // the way forward when the allowance is spent
  }
  document.addEventListener("ai-quota", syncButtons);
  var seq = 0;  // a response for a file the visitor has already moved away from is dropped
  async function load(id) {
    var mine = ++seq;
    fileId = id; $("out").innerHTML = "<p class='muted'>Loading…</p>";
    fileLoaded = true; canSuggest = true; syncButtons();  // the previous file's state doesn't carry over
    var res = await App.api("/files/" + encodeURIComponent(id) + "/suggestions");
    if (mine !== seq) return;
    if (!res.ok) { $("out").innerHTML = "<div class='note info'>No suggestions for this file yet: choose a model and press <strong>Suggest mappings</strong>.</div>"; return; }
    canSuggest = res.body.file_status === "masked"; syncButtons();
    view = res.body; render();
  }
  async function save() {
    var decisions = [];
    view.columns.forEach(function (c, i) {
      var pick = document.querySelector(".pick[data-i='" + i + "']").value;
      var box = document.querySelector(".ok-box[data-i='" + i + "']");
      var pending = c.mapping && c.mapping.status === "suggested";
      if (pick && (!c.mapping || c.mapping.target_field !== pick || c.mapping.status === "rejected")) {
        decisions.push({file_column_id: c.file_column_id, action: "edit", target: pick});
      } else if (pending && box && box.checked) {
        decisions.push({file_column_id: c.file_column_id, action: "approve"});
      }
    });
    if (!decisions.length) return;
    var res = await App.api("/files/" + encodeURIComponent(view.file_id) + "/mapping-decisions",
      {method: "POST", body: JSON.stringify({decisions: decisions})});
    if (!res.ok) return App.err($("out"), res); view = res.body; render();
    if (view.file_status === "under_review") $("out").insertAdjacentHTML("afterbegin",
      "<div class='note ok'>Every column has a decision, so the file moved to <strong>Under review</strong> by itself. " +
      "Next: <a href='/ui/rules?file=" + encodeURIComponent(view.file_id) + "'>run the rules →</a></div>");
  }
  async function suggest(body, working) {
    $("out").innerHTML = "<div class='note info'>" + working + "</div>";
    var res = await App.api("/files/" + encodeURIComponent(fileId) + "/suggestions", {method: "POST", body: JSON.stringify(body)});
    if (!res.ok) return App.err($("out"), res); view = res.body; canSuggest = false; syncButtons(); render();
  }
  $("run").onclick = function () {
    suggest({alias: $("alias").value}, "Working: one model call on headers and masked samples (free tiers can take a few seconds)…");
  };
  $("run-nomodel").onclick = function () {
    suggest({signals: ["heuristics"]}, "Working: matching the column headings (no model is called)…");
  };
  App.filePicker($("pick"), ["masked", "mapped"], load);
});
