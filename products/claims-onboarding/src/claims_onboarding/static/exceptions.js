/* The exceptions screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(async function (me) {
  var waiting = document.getElementById("waiting"), auto = document.getElementById("auto");
  var isManager = me && (me.role === "admin" || me.role === "manager"), want = new URLSearchParams(location.search).get("file");
  var SCREEN = {received: ["/ui/intake", "Intake"], masked: ["/ui/mapping", "Mapping"],
    mapped: ["/ui/mapping", "Mapping"], under_review: ["/ui/rules", "Rules"],
    rules_run: ["/ui/rules", "Rules"]};
  var LABEL = {reonboarding: "Re-onboarding", schema_renamed: "Renamed column", schema_added: "New column",
    schema_removed: "Removed column", format_changed: "Format changed", drift_rows: "Row count",
    drift_blank: "Blank share", drift_distinct: "Distinct values", drift_failed_rules: "Failed rules",
    blockers: "Blocker rules failed", no_baseline: "No baseline yet", suggestions_unavailable: "Suggestions unavailable",
    auto_accept_off: "Ready to accept (auto-accept is off)"};
  var NOMODEL = "The model couldn't be reached, so no mapping was suggested for the changed columns. Press Suggest mappings to try again, or choose the targets by hand on Mapping.";

  // Why the model was not used (never silent), with the manual path
  var WHY = {cap_reached: "the AI allowance is used up", cache_hit: "a saved answer for the same columns was reused",
    profile_off: "this run used the non-model signals only", provider_down: "the model provider could not be reached",
    screen_failed: "the header safety check was unavailable, so nothing was sent"};
  var MANUAL = "Choose the target by hand on Mapping, or use its \"Suggest without a model\" button.";
  function modelLine(m) {
    if (!m || m.called !== false || !m.reason) return "";
    var tone = m.reason === "cache_hit" ? "info" : "warn";
    return "<div class='note " + tone + "' role='note'><strong>No new model call.</strong> " + App.esc(WHY[m.reason] || m.reason) + "." +
      (m.reason === "cache_hit" ? "" : " " + App.esc(MANUAL)) + "</div>";
  }
  function reasonLine(r) {
    if (r.kind === "suggestions_unavailable") {
      var d = r.detail || {}, why = d.why ? App.esc(WHY[d.why] || d.why) + ". " : "";
      var when = d.resets_at ? " It resets " + App.esc(new Date(d.resets_at).toLocaleString()) + "." : "";
      return "<li><strong>" + App.esc(LABEL[r.kind]) + "</strong><br><span class='muted'>" + why + App.esc(NOMODEL) + when + "</span></li>";
    }
    var d = r.detail || {}, bits = [];
    if (r.field) bits.push("field <code>" + App.esc(r.field) + "</code>");
    if (r.header) bits.push("heading <code>" + App.esc(r.header) + "</code>");
    Object.keys(d).forEach(function (k) { bits.push(App.esc(k.replace(/_/g, " ")) + " " + App.esc(d[k])); });
    return "<li><strong>" + App.esc(LABEL[r.kind] || r.kind) + "</strong>" + (bits.length ? " · " + bits.join(" · ") : "") +
      (r.next_step ? "<br><span class='muted'>" + App.esc(r.next_step) + "</span>" : "") + "</li>";
  }

  function formatPrompt(item, detail) {
    var cols = ((detail.schema_diff || {}).columns || []).filter(function (c) { return c.kind === "format_changed"; });
    if (!cols.length) return "";
    var ps = item.parse_settings || {};
    return "<div class='note warn'><strong>Confirm the client's parse settings.</strong> " +
      cols.map(function (c) { return "Column <code>" + App.esc(c.header) + "</code> (" + App.esc(c.target_field || "unmapped") + ") now looks like " +
        "<code>" + App.esc((c.new_shapes || []).join(", ")) + "</code> instead of <code>" + App.esc((c.old_shapes || []).join(", ")) + "</code>."; }).join(" ") +
      " The client's settings are date format <code>" + App.esc(ps.date_format) + "</code> and amount style <code>" + App.esc(ps.amount_style) +
      "</code>. Check them on <a href='/ui/rules?file=" + encodeURIComponent(item.file_id) + "'>Rules</a> (formats) and re-run the rules before accepting." +
      "<br><label><input type='checkbox' class='psc'> I checked the parse settings for the changed column(s)</label></div>";
  }

  function pathFor(it, canWork) {
    var st = it.status, now = ["received", "masked", "mapped"].indexOf(st) >= 0 ? 0 : st === "under_review" ? 1 : 2;
    var steps = [
      ["Settle the " + it.changed + " changed column" + (it.changed === 1 ? "" : "s") + " (analyst)", now > 0],
      ["Run the rules (analyst)", now > 1],
      ["A manager accepts the file", false]];
    var h = "<ol class='steps-path'>" + steps.map(function (x, i) {
      return "<li class='" + (x[1] ? "done" : i === now ? "now" : "") + "'>" + (x[1] ? "✓ " : (i + 1) + ". ") + App.esc(x[0]) + "</li>"; }).join("") + "</ol>";
    var id = App.esc(it.file_id);
    if (now === 0) h += "<p class='row'>" + (canWork ? "<button class='suggest-go' data-file='" + id + "'" + (st === "masked" ? "" : " disabled title='Suggestions are made for a masked file'") + ">Suggest mappings</button> " : "") +
      "<a href='/ui/mapping?file=" + encodeURIComponent(it.file_id) + "'>Decide the columns on Mapping →</a> <span class='muted action-msg'></span></p>";
    if (now === 1) h += "<p class='row'>" + (canWork ? "<button class='rules-go' data-file='" + id + "'>Run the rules</button> " : "") +
      "<a href='/ui/rules?file=" + encodeURIComponent(it.file_id) + "'>Open Rules →</a> <span class='muted action-msg'></span></p>";
    return h;
  }

  async function renderWaiting() {
    var r = await App.api("/recurring/exceptions"); if (!r.ok) return App.err(waiting, r);
    if (!r.body.count) { waiting.innerHTML = "<div class='note ok'>Nothing is waiting: every recurring file was accepted or has been dealt with.</div>"; return; }
    var html = "";
    for (var i = 0; i < r.body.exceptions.length; i++) {
      var it = r.body.exceptions[i], det = await App.api("/files/" + encodeURIComponent(it.file_id) + "/recurring");
      var detail = det.ok ? det.body : {}, scr = SCREEN[it.status], mine = want === it.file_id;
      var canAccept = isManager && it.status === "rules_run" && it.outcome === "exception" && !it.reasons.some(function (x) { return x.kind === "blockers"; });
      html += "<div class='card" + (mine ? " mine" : "") + "' id='f" + App.esc(it.file_id) + "'>" +
        "<h3 class='mt0'><strong>" + App.esc(it.client_code) + "</strong> " + App.esc((it.client_name || "").replace(" (synthetic)", "")) +
        " · file " + App.esc(it.file_sequence) + " <code>" + App.esc(it.filename) + "</code> " + App.badge(it.status) + "</h3>" +
        "<p class='muted'>Mapping v" + App.esc(it.mapping_version) + ": of " + App.esc(it.columns) + " columns, " + App.esc(it.carried) + " carried with no model, " +
        App.esc(it.changed) + " changed" + (it.not_in_layout ? ", " + App.esc(it.not_in_layout) + " unchanged but not in the standard layout (the approved mapping leaves them out)" : "") +
        (it.outcome === "reonboarding" ? " (too many changed: a full review, nothing carried)" : "") + ".</p>" +
        "<ul>" + it.reasons.map(reasonLine).join("") + "</ul>" + modelLine(it.model_call) + formatPrompt(it, detail) + (it.outcome === "reonboarding" ? "" : pathFor(it, !!me && me.role !== "viewer")) +
        (scr ? "<p><a href='" + scr[0] + "?file=" + encodeURIComponent(it.file_id) + "'>" + App.esc(scr[1]) + " →</a></p>" : "") +
        (canAccept ? "<div class='accept' data-file='" + App.esc(it.file_id) + "'><p><label>Note (what you checked) <input class='note-in' size='60' maxlength='1000'></label></p>" +
          "<button class='accept-go'>Accept this file</button> <span class='accept-msg'></span></div>"
          : (isManager ? "" : "<p class='muted'>A manager accepts exceptions.</p>")) +
        "</div>";
    }
    waiting.innerHTML = html;
    function act(sel, path, body, doing) {
      waiting.querySelectorAll(sel).forEach(function (b) { b.onclick = async function () {
        var msg = b.parentNode.querySelector(".action-msg"); b.disabled = true; msg.textContent = doing;
        var res = await App.api("/files/" + encodeURIComponent(b.dataset.file) + path, {method: "POST", body: JSON.stringify(body)});
        if (!res.ok) { msg.className = "bad action-msg"; msg.textContent = App.message(res); b.disabled = false; return; }
        await renderWaiting(); await renderAuto(); }; });
    }
    function syncSuggest() {
      var q = App.quota(), spent = q && q.enabled && q.exhausted;
      waiting.querySelectorAll(".suggest-go").forEach(function (b) {
        if (spent) { b.disabled = true; b.title = "No AI calls left today: choose the targets by hand on Mapping (or use its no-model button)"; }
      });
    }
    document.addEventListener("ai-quota", syncSuggest); syncSuggest();
    act(".suggest-go", "/suggestions", {alias: "gemini-35-flash-lite"}, "Asking the model about the changed columns…");
    act(".rules-go", "/rules/run", null, "Running the rules…");
    waiting.querySelectorAll(".accept").forEach(function (box) {
      box.querySelector(".accept-go").onclick = async function () {
        var card = box.closest(".card"), psc = card.querySelector(".psc"), msg = box.querySelector(".accept-msg");
        var res = await App.api("/files/" + encodeURIComponent(box.dataset.file) + "/accept", {method: "POST",
          body: JSON.stringify({note: box.querySelector(".note-in").value, parse_settings_confirmed: psc ? psc.checked : false})});
        if (!res.ok) { msg.className = "bad"; msg.textContent = App.message(res); return; }
        await renderWaiting(); await renderAuto();
      };
    });
    if (want) { var el = document.getElementById("f" + want); if (el) el.scrollIntoView(); }
  }

  async function renderAuto() {
    var r = await App.api("/recurring/auto-accepted"); if (!r.ok) return App.err(auto, r);
    if (!r.body.count) { auto.innerHTML = "<p class='muted'>None yet.</p>"; return; }
    auto.innerHTML = "<div class='scroll'><table><thead><tr><th>Client</th><th>File</th><th>Mapping</th><th>Columns carried</th><th>Accepted</th></tr></thead><tbody>" +
      r.body.files.map(function (f) { return "<tr><td><strong>" + App.esc(f.client_code) + "</strong></td><td><code>" + App.esc(f.filename) + "</code></td><td>v" +
        App.esc(f.mapping_version) + "</td><td>" + App.esc(f.carried) + " of " + App.esc(f.columns) + "</td><td>" + App.esc(f.decided_at ? new Date(f.decided_at).toLocaleString() : "") + "</td></tr>"; }).join("") +
      "</tbody></table></div>";
  }

  await renderWaiting(); await renderAuto();
});
