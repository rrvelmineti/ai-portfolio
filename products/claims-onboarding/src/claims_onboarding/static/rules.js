/* The rules screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(function (me) {
  var fileId = null, fileStatus = null, esc = App.esc, $ = function (id) { return document.getElementById(id); };
  // the file in view: the one loaded, else the dropdown, else the ?file= of a deep link
  function current() { return fileId || ($("pick") && $("pick").value) || new URLSearchParams(location.search).get("file"); }
  var FIELDS = ["claim_id","member_id","member_dob","provider_npi","service_date","paid_date","diagnosis_code",
    "procedure_code","place_of_service","billed_amount","allowed_amount","paid_amount","claim_status"];
  var TYPES = {required:"{}", unique:"{}", number:"{}", not_negative:"{}", date:'{"format": "client"}',
    not_future:"{}", not_before:'{"field": "service_date"}', not_after:'{"field": "paid_date"}',
    not_greater_than:'{"field": "billed_amount"}', icd10:"{}", one_of:'{"values": ["paid", "denied"]}',
    length:'{"chars": 5}', between:'{"min": "0", "max": "50000"}'};
  FIELDS.forEach(function (f) { $("b_field").add(new Option(f, f)); });
  Object.keys(TYPES).forEach(function (t) { $("b_type").add(new Option(t.replace(/_/g, " "), t)); });
  $("b_type").onchange = function () { $("b_params").value = TYPES[$("b_type").value]; };
  function sev(s) { return s === "blocker" ? "<span class='badge bad'>Blocker</span>" : "<span class='badge warn'>Warning</span>"; }
  function pct(a, b) { return b ? Math.round(a * 1000 / b) / 10 + "%" : "–"; }
  function examples(ex) {
    return (ex || []).map(function (e) {
      return "row " + e.row + ": " + Object.keys(e.values || {}).map(function (k) { return esc(k) + " <code>" + esc(e.values[k] === "" ? "(blank)" : e.values[k]) + "</code>"; }).join(", ");
    }).join("<br>");
  }
  function rule() {
    var p; try { p = JSON.parse($("b_params").value || "{}"); } catch (e) { p = null; }
    return p && {field: $("b_field").value, type: $("b_type").value, params: p, severity: $("b_sev").value};
  }
  // "Suggest rules (AI)" needs a file and AI calls left; the rest of the screen needs no model
  var suggestReady = false;
  function syncSuggest() {
    var q = App.quota(), spent = q && q.enabled && q.exhausted;
    $("suggest").disabled = !suggestReady || spent;
    $("suggest").title = spent ? "No AI calls left today: the rules and the letter still work" : "";
  }
  document.addEventListener("ai-quota", syncSuggest);
  var seq = 0;  // a response for a file the visitor has already moved away from is dropped
  async function load(id) {
    var mine = ++seq;
    if (id) { fileId = id; }
    fileId = current();
    suggestReady = true; syncSuggest();
    $("letter").innerHTML = ""; $("compare").innerHTML = "";
    var f = await App.api("/files/" + encodeURIComponent(fileId));
    if (mine !== seq) return;
    fileStatus = f.ok ? f.body.status : null;
    $("run").disabled = ["under_review", "rules_run"].indexOf(fileStatus) < 0;
    $("run").title = $("run").disabled ? "Rules run on a file that is under review" : "";
    // say why the button is off, in words (a tooltip is invisible on a phone)
    var why = {received: "This file isn't masked yet: it is on Intake.", masked: "Decide every column on Mapping first: rules run once each column has a decision.",
      mapped: "Decide every column on Mapping first: rules run once each column has a decision.",
      ready_for_signoff: "The rules passed: the file is ready for sign-off.", issues_sent: "A letter was approved and sent: the client resubmits a corrected file.",
      live: "This file is live.", accepted: "This file was accepted."}[fileStatus];
    $("runwhy").innerHTML = $("run").disabled && why ? "<span class='muted'>" + esc(why) + "</span>" : "";
    var res = await App.api("/files/" + encodeURIComponent(fileId) + "/rule-results");
    if (mine !== seq) return;
    if (!res.ok) return App.err($("out"), res);
    var rows = res.body.by_rule.slice().sort(function (a, b) { return (b.failed_rows > 0) - (a.failed_rows > 0) || (a.severity > b.severity ? 1 : -1); });
    if (!rows.length) { $("out").innerHTML = "<div class='note info'>Rules haven't run on this file yet.</div>"; drafts(); return; }
    var failing = rows.filter(function (r) { return r.failed_rows; }), blockers = failing.filter(function (r) { return r.severity === "blocker"; });
    var h = "<div class='grid'><div class='metric'><div class='v'>" + App.badge(fileStatus) + "</div><div class='k'>file status</div></div>" +
      "<div class='metric'><div class='v'>" + rows.length + "</div><div class='k'>rules run (as of " + esc(rows[0].as_of) + ")</div></div>" +
      "<div class='metric'><div class='v " + (blockers.length ? "bad" : "ok") + "'>" + blockers.length + "</div><div class='k'>blocker rules failed</div></div>" +
      "<div class='metric'><div class='v " + (failing.length - blockers.length ? "warn" : "ok") + "'>" + (failing.length - blockers.length) + "</div><div class='k'>warnings</div></div></div>";
    var passed = rows.filter(function (r) { return !r.failed_rows; });
    h += "<h2>Failing rules</h2>" + (failing.length ? "" : "<p class='ok'>No rule failed.</p>") + "<div class='scroll'" + (failing.length ? "" : " hidden") + "><table><thead><tr><th>Field</th><th>Rule</th><th>Severity</th><th>Failed rows</th><th>Masked examples</th></tr></thead><tbody>";
    failing.forEach(function (r) {
      var cls = r.failed_rows ? (r.severity === "blocker" ? "bad" : "warn") : "ok";
      h += "<tr><td><code>" + esc(r.field) + "</code></td><td>" + esc(App.ruleLabel(r.text)) + " <span class='muted' title='stored rule: " + esc(r.text) + "'>v" + r.version + "</span>" + (r.note ? "<br><span class='bad'>" + esc(r.note) + "</span>" : "") +
        "</td><td>" + sev(r.severity) + "</td><td class='" + cls + "'><strong>" + r.failed_rows + "</strong></td><td class='muted'>" + examples(r.examples) + "</td></tr>";
    });
    h += "</tbody></table></div>";
    if (passed.length) h += "<details class='card mt12'><summary>" + passed.length + " rules passed</summary><p>" +
      passed.map(function (r) { return "<code>" + esc(r.field) + "</code> " + esc(App.ruleLabel(r.text)); }).join(" · ") + "</p></details>";
    $("out").innerHTML = h;
    drafts(); letterCard(blockers.length); compareCard();
  }
  // ---- resubmission comparison: this file against the one it replaces (counts and headings)
  async function compareCard() {
    var res = await App.api("/files/" + encodeURIComponent(fileId) + "/comparison");
    if (!res.ok) { $("compare").innerHTML = ""; return; }
    var c = res.body, s = c.summary;
    function list(title, items, cols) {
      if (!items.length) return "";
      return "<h3>" + title + " (" + items.length + ")</h3><div class='scroll'><table><thead><tr><th>Rule</th><th>Column</th>" + cols.map(function (x) { return "<th>" + x[0] + "</th>"; }).join("") +
        "</tr></thead><tbody>" + items.map(function (i) { return "<tr><td><code>" + esc(i.rule) + "</code></td><td>" + esc(i.column || "–") + "</td>" +
          cols.map(function (x) { return "<td>" + esc(i[x[1]]) + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table></div>";
    }
    var cols = c.columns, rowsDelta = c.rows.change;
    $("compare").innerHTML = "<h2>Compared with file " + c.previous_sequence + "</h2><div class='grid'>" +
      "<div class='metric'><div class='v ok'>" + s.fixed + "</div><div class='k'>fixed</div></div>" +
      "<div class='metric'><div class='v " + (s.still_open ? "bad" : "ok") + "'>" + s.still_open + "</div><div class='k'>still open</div></div>" +
      "<div class='metric'><div class='v " + (s["new"] ? "bad" : "ok") + "'>" + s["new"] + "</div><div class='k'>new</div></div>" +
      "<div class='metric'><div class='v " + (s.regressed ? "bad" : "ok") + "'>" + s.regressed + "</div><div class='k'>came back</div></div></div>" +
      "<p class='muted'>Rows: " + esc(c.rows.previous) + " → " + esc(c.rows.now) + " (" + (rowsDelta > 0 ? "+" : "") + rowsDelta + "). Columns added: " +
      (cols.added.length ? cols.added.map(esc).join(", ") : "none") + "; removed: " + (cols.removed.length ? cols.removed.map(esc).join(", ") : "none") +
      "; remapped: " + (cols.remapped.length ? cols.remapped.map(function (m) { return esc(m.column) + " (" + esc(m.from) + " → " + esc(m.to) + ")"; }).join(", ") : "none") + ".</p>" +
      list("Still open", c.still_open, [["Before", "previous_rows"], ["Now", "rows"]]) + list("New", c["new"], [["Rows", "rows"]]) +
      list("Came back", c.regressed, [["Rows", "rows"]]) + list("Fixed", c.fixed, [["Rows before", "previous_rows"]]);
  }
  // ---- the issue letter: draft, edit the wording, a manager approves, download
  async function letterCard(blockers) {
    var box = $("letter"), res = await App.api("/files/" + encodeURIComponent(fileId) + "/letter");
    if (res.status === 404) {
      var can = fileStatus === "rules_run" && blockers && me.role !== "viewer";
      box.innerHTML = can ? "<h2>Issue letter</h2><div class='card'><p>" + blockers + " blocker rule(s) failed. A letter to the client says what to fix; " +
        "a manager approves it, and only then does the file move to <em>issues sent</em>.</p><button id='draft'>Draft the letter</button> <span id='lerr'></span></div>" : "";
      if (can) $("draft").onclick = async function () {
        var r = await App.api("/files/" + encodeURIComponent(fileId) + "/letter", {method: "POST"});
        if (!r.ok) return App.err($("lerr"), r); load();
      };
      return;
    }
    if (!res.ok) return App.err(box, res);
    var L = res.body, c = L.content, draft = L.status === "draft", mine = L.editors.indexOf(me.username) >= 0;
    var h = "<h2>Issue letter " + (draft ? "<span class='badge warn'>Draft</span>" : "<span class='badge ok'>Approved</span>") + "</h2><div class='card'>" +
      "<p class='muted'>Template v" + esc(L.template_version) + ", revision " + L.revision + ". Wording written by: " + (L.editors.length ? L.editors.map(esc).join(", ") : "the system") +
      (L.approved_by ? ". Approved by " + esc(L.approved_by) : "") + ". Column headings, rule names, counts and row numbers only: never a value.</p>";
    if (draft && me.role !== "viewer") h += "<label>Opening<br><textarea id='l_summary' rows='3' class='w100'>" + esc(c.summary) + "</textarea></label>";
    else h += "<p>" + esc(c.summary) + "</p>";
    h += "<div class='scroll'><table><thead><tr><th>Rule</th><th>Severity</th><th>Column</th><th>Rows</th><th>Example rows</th><th>How to fix</th></tr></thead><tbody>";
    c.issues.forEach(function (i) {
      h += "<tr><td><code>" + esc(i.rule) + "</code></td><td>" + sev(i.severity) + "</td><td>" + esc(i.column || "not found in file") + "</td><td>" + i.failed_rows.toLocaleString() +
        "</td><td>" + esc(i.example_rows.join(", ")) + "</td><td>" + (draft && me.role !== "viewer" ? "<textarea data-key='" + esc(i.key) + "' rows='2' class='w100'>" + esc(i.fix) + "</textarea>" : esc(i.fix)) + "</td></tr>";
    });
    h += "</tbody></table></div>";
    if (draft && me.role !== "viewer") h += "<label>Closing<br><textarea id='l_closing' rows='2' class='w100'>" + esc(c.closing) + "</textarea></label>"; else h += "<p>" + esc(c.closing) + "</p>";
    h += "<p class='row'>" + (draft && me.role !== "viewer" ? "<button id='lsave' class='secondary'>Save wording</button> " : "") +
      (draft && (me.role === "admin" || me.role === "manager") ? "<button id='lapprove'" + (mine ? " disabled title='You wrote part of this letter: another manager must approve it'" : "") + ">Approve and send to the client</button> " : "") +
      "<button id='lhtml' class='secondary'>Download HTML</button> <button id='lpdf' class='secondary'>Download PDF</button></p><div id='lres'></div></div>";
    box.innerHTML = h;
    $("lhtml").onclick = function () { App.download("/files/" + encodeURIComponent(fileId) + "/letter.html", "issue-letter.html"); };
    $("lpdf").onclick = function () { App.download("/files/" + encodeURIComponent(fileId) + "/letter.pdf", "issue-letter.pdf"); };
    if ($("lsave")) $("lsave").onclick = async function () {
      var fixes = {}; box.querySelectorAll("textarea[data-key]").forEach(function (t) { fixes[t.getAttribute("data-key")] = t.value; });
      var r = await App.api("/files/" + encodeURIComponent(fileId) + "/letter", {method: "PATCH", body: JSON.stringify({summary: $("l_summary").value, closing: $("l_closing").value, fixes: fixes})});
      if (!r.ok) return App.err($("lres"), r); letterCard(blockers);
    };
    if ($("lapprove")) $("lapprove").onclick = async function () {
      var r = await App.api("/files/" + encodeURIComponent(fileId) + "/letter/approve", {method: "POST"});
      if (!r.ok) return App.err($("lres"), r); load();
    };
  }
  async function drafts() {
    var res = await App.api("/rules?status=draft&file_id=" + encodeURIComponent(fileId)); if (!res.ok) return App.err($("drafts"), res);
    if (!res.body.length) { $("drafts").innerHTML = "<p class='muted'>No drafts waiting.</p>"; return; }
    var h = "<div class='scroll'><table><thead><tr><th>Rule</th><th>Source</th><th>On this file</th><th>Decide</th></tr></thead><tbody>";
    res.body.forEach(function (d) {
      var mine = d.created_by === me.id;
      h += "<tr><td><code>" + esc(d.target_field) + "</code> " + esc(d.rule_text) + " " + sev(d.severity) + " <span class='muted'>v" + d.version + "</span>" +
        (d.suspicious ? "<div class='note bad mt8'><strong>Suspicious: review carefully.</strong> It would flag more than 20% of rows.</div>" : "") +
        "</td><td>" + (d.kind === "ai" ? "<span class='badge info'>AI suggestion</span>" : "<span class='badge'>" + esc(d.kind) + "</span>") +
        "</td><td class='" + (d.suspicious ? "bad" : "") + "'>" + (d.flagged == null ? "–" : "would flag <strong>" + d.flagged.toLocaleString() + "</strong> of " + d.rows.toLocaleString() + " rows (" + pct(d.flagged, d.rows) + ")") +
        "</td><td><div class='row'><button data-id='" + d.id + "' data-ok='1'" + (mine ? " disabled title='You wrote this draft; someone else must approve it'" : "") + ">Approve</button>" +
        "<input data-reason='" + d.id + "' placeholder='reason to reject' size='18'><button class='secondary' data-id='" + d.id + "' data-ok='0'>Reject</button></div><div data-msg='" + d.id + "'></div></td></tr>";
    });
    $("drafts").innerHTML = h + "</tbody></table></div>";
    $("drafts").querySelectorAll("button[data-id]").forEach(function (b) { b.onclick = async function () {
      var ok = b.dataset.ok === "1", reason = ok ? null : document.querySelector("[data-reason='" + b.dataset.id + "']").value;
      var r = await App.api("/rules/" + b.dataset.id + "/decision", {method: "POST", body: JSON.stringify({approve: ok, reason: reason})});
      if (!r.ok) return App.err(document.querySelector("[data-msg='" + b.dataset.id + "']"), r); drafts(); }; });
  }
  $("run").onclick = async function () {
    var id = current(); if (!id) { App.showAlert("Pick a file first."); return; }
    fileId = id; $("run").disabled = true;
    var res = await App.api("/files/" + encodeURIComponent(id) + "/rules/run", {method: "POST"});
    if (!res.ok) { App.err($("out"), res); $("run").disabled = false; return; }  // the alert above says it too
    await load(id);
    var b = res.body, moved = b.moved_to ? "It moved to " + App.badge(b.moved_to) + " by itself: no blocker rule failed. "
      : (b.failing_blockers ? "Blocker rules failed (" + b.failing_blockers + "): the issue letter is next. " : "");
    $("out").insertAdjacentHTML("afterbegin", "<div class='note info'>Rules run. " + moved + "</div>");
  };
  $("preview").onclick = async function () {
    var r = rule(); if (!r) { $("bout").innerHTML = "<div class='note bad'>Parameters must be like {\"field\": \"service_date\"}.</div>"; return; }
    var res = await App.api("/files/" + encodeURIComponent(fileId) + "/rules/preview", {method: "POST", body: JSON.stringify(r)}); if (!res.ok) return App.err($("bout"), res);
    $("bout").innerHTML = "<p><strong>" + esc(res.body.text) + "</strong> would flag " + res.body.flagged + " of " + res.body.rows + " rows" +
      (res.body.skipped ? " (" + esc(res.body.skipped) + ")" : "") + ".</p>" + (res.body.suspicious ? "<div class='note bad'>Suspicious: review carefully.</div>" : "") + "<p class='muted'>" + examples(res.body.examples) + "</p>";
  };
  $("save").onclick = async function () {
    var r = rule(); if (!r) return; if ($("b_key").value.trim()) r.rule_key = $("b_key").value.trim();
    var res = await App.api("/rules", {method: "POST", body: JSON.stringify(r)}); if (!res.ok) return App.err($("bout"), res);
    $("bout").innerHTML = "<div class='note ok'>Saved as draft v" + res.body.version + ". Someone else must approve it.</div>"; drafts();
  };
  $("suggest").onclick = async function () {
    $("out").innerHTML = "<div class='note info'>Asking the model about this file's masked profile (free tiers can take a while)…</div>";
    var res = await App.api("/files/" + encodeURIComponent(fileId) + "/rule-suggestions", {method: "POST", body: "{}"}); if (!res.ok) return App.err($("out"), res);
    var h = "<h2>Suggested rules</h2>" + (res.body.error ? "<div class='note warn'>" + esc(res.body.error) + "</div>" : "") +
      (res.body.hidden_duplicates ? "<p class='muted'>" + res.body.hidden_duplicates + " exact duplicate(s) of existing rules hidden.</p>" : "") +
      "<div class='scroll'><table><thead><tr><th>Rule</th><th>Would flag</th><th>Why</th><th></th></tr></thead><tbody>";
    res.body.suggestions.forEach(function (s, i) {
      h += "<tr><td><code>" + esc(s.field) + "</code> " + esc(s.text) + " " + sev(s.severity) +
        (s.variant ? " <span class='muted'>same check as an existing rule, different severity</span>" : "") +
        (s.suspicious ? "<div class='note bad mt8'><strong>Suspicious: review carefully.</strong> It would flag more than 20% of rows.</div>" : "") +
        "</td><td class='" + (s.suspicious ? "bad" : "") + "'>" + s.flagged + " of " + s.rows + "</td><td class='muted'>" + esc(s.reason) +
        "</td><td><button data-i='" + i + "'>Accept as draft</button></td></tr>";
    });
    $("out").innerHTML = h + "</tbody></table></div>";
    $("out").querySelectorAll("button[data-i]").forEach(function (b) { b.onclick = async function () {
      var s = res.body.suggestions[+b.dataset.i];
      var r = await App.api("/rules", {method: "POST", body: JSON.stringify({field: s.field, type: s.type, params: s.params, severity: s.severity, kind: "ai", model: res.body.model})});
      b.outerHTML = r.ok ? "<span class='badge ok'>Draft saved</span>" : "<span class='bad'>" + esc(App.message(r)) + "</span>"; drafts(); }; });
  };
  App.filePicker($("pick"), ["issues_sent", "rules_run", "under_review"], load);
});
