/* The signoff screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(function (me) {
  var out = document.getElementById("out"), act = document.getElementById("act"), current = null;
  async function show(id) {
    current = id; act.innerHTML = ""; out.innerHTML = "<p class='muted'>Loading…</p>";
    var f = await App.api("/files/" + encodeURIComponent(id)); if (!f.ok) return App.err(out, f);
    var cs = await App.clientMap(), c = cs[f.body.client_id] || {}, rr = await App.api("/files/" + encodeURIComponent(id) + "/rule-results");
    if (current !== id) return;  // the visitor picked another file while this one loaded
    var results = rr.ok ? rr.body.by_rule : [], blockers = 0, warnings = 0, failedRows = 0;
    results.forEach(function (r) { if (r.failed_rows) { failedRows += r.failed_rows; if (r.severity === "blocker") blockers++; else warnings++; } });
    var approved = f.body.mappings.filter(function (m) { return m.status === "approved"; }).length;
    var approvers = f.body.mapping_approvers || [];
    var h = "<div class='card'><table>" +
      "<tr><th>Client</th><td><strong>" + App.esc(c.code) + "</strong> " + App.esc((c.name || "").replace(" (synthetic)", "")) + "</td></tr>" +
      "<tr><th>File</th><td><code>" + App.esc(f.body.filename) + "</code> · " + (f.body.row_count || 0).toLocaleString() + " rows</td></tr>" +
      "<tr><th>Status</th><td>" + App.badge(f.body.status) + "</td></tr>" +
      "<tr><th>Mappings</th><td>" + approved + " approved" + (approvers.length ? " by " + approvers.map(App.esc).join(", ") : "") + "</td></tr>" +
      "<tr><th>Rules</th><td>" + (results.length ? results.length + " rules run · " +
        (blockers ? "<span class='bad'>" + blockers + " blocker rules failed</span>" : "<span class='ok'>no blocker failures</span>") +
        (warnings ? " · <span class='warn'>" + warnings + " warnings</span>" : "") + " · " + failedRows + " flagged cells" : "<span class='muted'>not run yet</span>") +
        " · <a href='/ui/rules?file=" + encodeURIComponent(id) + "'>details</a></td></tr></table></div>";
    out.innerHTML = h;
    if (f.body.status !== "ready_for_signoff") {
      act.innerHTML = "<div class='note info'>" + (f.body.status === "live" ? "This file is live." : "Only a file that is ready for sign-off can be decided.") + "</div>";
      return;
    }
    if (!(me.role === "admin" || me.role === "manager")) act.innerHTML = "<div class='note warn'>Sign-off is for managers; you're signed in as an " + App.esc(me.role) + ".</div>";
    else if (approvers.indexOf(me.username) >= 0) act.innerHTML = "<div class='note warn'>You approved this file's mappings, so four-eyes will refuse your decision.</div>";
    act.insertAdjacentHTML("beforeend", "<div class='card'><div class='row'><button id='go'>Approve go-live</button>" +
      "<label>Reason <input id='reason' size='40' placeholder='needed to send it back'></label>" +
      "<button class='danger' id='back'>Send back to the client</button></div><div id='res' aria-live='polite'></div></div>");
    document.getElementById("go").onclick = function () { decide(true); };
    document.getElementById("back").onclick = function () { decide(false); };
  }
  async function decide(approve) {
    var body = {approve: approve, reason: document.getElementById("reason").value};
    if (!approve) body.return_to = "issues_sent";
    var res = await App.api("/files/" + encodeURIComponent(current) + "/signoff", {method: "POST", body: JSON.stringify(body)});
    var el = document.getElementById("res");
    if (res.status === 403) {
      el.innerHTML = "<div class='note bad'><strong>Refused.</strong> " + (!(me.role === "admin" || me.role === "manager") ? "Only a manager (admin) can sign off go-live." :
        App.esc(App.message(res))) + "</div>";
      return;
    }
    if (!res.ok) return App.err(el, res);
    await show(current);
    act.insertAdjacentHTML("afterbegin", "<div class='note ok'>" + (approve ? "Signed off: the file and its client are live." : "Rejected. A letter to the client was drafted with your reason: review and approve it on the <a href='/ui/rules?file=" + encodeURIComponent(current) + "'>Rules screen</a>; the file moves to issues sent when it is approved.") + "</div>");
  }
  App.filePicker(document.getElementById("file"), ["ready_for_signoff"], show);
});
