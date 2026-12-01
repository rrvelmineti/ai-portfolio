/* The clients screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(async function (me) {
  async function renderClients() {
    var out = document.getElementById("out"), cs = await App.clientMap(), files = await App.api("/files");
    if (!files.ok) return App.err(out, files);
    var latest = {};
    files.body.forEach(function (f) {  // the newest file: highest sequence, then the latest arrival
      var held = latest[f.client_id];
      if (!held || f.sequence > held.sequence || (f.sequence === held.sequence && f.created_at > held.created_at)) latest[f.client_id] = f;
    });
    var NEXT = {received: ["/ui/intake", "Intake"], masked: ["/ui/privacy", "Privacy report"],
      mapped: ["/ui/mapping", "Mapping"], under_review: ["/ui/rules", "Rules"], rules_run: ["/ui/rules", "Rules"],
      issues_sent: ["/ui/rules", "Rule results"], ready_for_signoff: ["/ui/signoff", "Sign-off"], live: ["/ui/signoff", "Sign-off"],
      accepted: ["/ui/exceptions", "Recurring file"]};
    var rows = Object.keys(cs).map(function (id) { return cs[id]; }).sort(function (a, b) {
      return (latest[b.id] ? 1 : 0) - (latest[a.id] ? 1 : 0) || (a.code > b.code ? 1 : -1); });
    var h = "<div class='scroll'><table><thead><tr><th>Client</th><th>Client status</th><th>Latest file</th><th>Rows</th><th>File status</th><th></th></tr></thead><tbody>";
    rows.forEach(function (c) {
      var f = latest[c.id], n = f && NEXT[f.status];
      h += "<tr><td><strong>" + App.esc(c.code) + "</strong> " + App.esc(c.name.replace(" (synthetic)", "")) + "</td><td>" + App.badge(c.status) +
        "</td><td>" + (f ? "<code>" + App.esc(f.filename) + "</code>" : "<span class='muted'>no files yet</span>") +
        "</td><td>" + (f && f.row_count != null ? f.row_count.toLocaleString() : "") + "</td><td>" + (f ? App.badge(f.status) : "") +
        "</td><td>" + (n ? "<a href='" + n[0] + "?file=" + encodeURIComponent(f.id) + "'>" + App.esc(n[1]) + " →</a>" : "") + "</td></tr>";
    });
    out.innerHTML = h + "</tbody></table></div>";
  }
  window.refreshClients = function () { App.clientMap(true).then(renderClients); };
  newClient(me);  // wired first: a click before the list has loaded must not submit natively
  await renderClients();
  assistant();
});

// ---- create a client: the form keeps what was typed when it is refused and says why, inline
function newClient(me) {
  var form = document.getElementById("nc-form"), code = document.getElementById("nc-code"),
    name = document.getElementById("nc-name"), msg = document.getElementById("nc-msg"), go = document.getElementById("nc-go");
  var q = new URLSearchParams(location.search);  // the Intake sample card links here with the client prefilled
  if (q.get("new")) { code.value = q.get("new"); name.value = q.get("name") || ""; name.focus(); }
  if (me && me.role === "viewer") {
    go.removeAttribute("data-boot"); go.disabled = true; msg.innerHTML = "<div class='note info'>Creating a client needs an analyst or manager login; you're signed in as a viewer.</div>"; return;
  }
  form.onsubmit = async function (ev) {
    ev.preventDefault(); msg.innerHTML = ""; code.removeAttribute("aria-invalid"); name.removeAttribute("aria-invalid");
    var c = code.value.trim(), n = name.value.trim(), bad = [];
    if (!c) bad.push(["code", "Enter the client's code."]);
    else if (!/^[A-Za-z0-9._-]+$/.test(c)) bad.push(["code", "The code can use only letters, digits, '.', '_' and '-'."]);
    if (!n) bad.push(["name", "Enter the client's name."]);
    if (bad.length) {  // checked here first; nothing typed is cleared
      bad.forEach(function (b) { (b[0] === "code" ? code : name).setAttribute("aria-invalid", "true"); });
      msg.innerHTML = "<div class='note bad' role='alert'>" + bad.map(function (b) { return App.esc(b[1]); }).join(" ") + "</div>";
      (bad[0][0] === "code" ? code : name).focus(); return;
    }
    go.disabled = true;
    var res = await App.api("/clients", {method: "POST", body: JSON.stringify({code: c, name: n}), quiet: true});
    go.disabled = false;
    if (!res.ok) {
      var dup = res.status === 409; (dup ? code : (res.status === 422 ? code : name)).setAttribute("aria-invalid", "true");
      App.err(msg, res); return;  // the values stay in the form
    }
    code.value = ""; name.value = "";
    msg.innerHTML = "<div class='note ok' role='status'>Created <strong>" + App.esc(res.body.code) + "</strong>. " +
      "<a href='/ui/intake?client=" + encodeURIComponent(res.body.id) + "'>Upload its first file →</a></div>";
    if (window.refreshClients) window.refreshClients();  // the new client appears in the list below
  };
}

// ---- the assistant: one question at a time, answers built from cited facts
function assistant() {
  var form = document.getElementById("ask-form"), box = document.getElementById("ask-q"), res = document.getElementById("ask-out");
  var how = {model: "worded by the model, checked against the facts", rules: "built from the facts (no model)", refusal: ""};
  function link(href, label) {  // only screens of this app
    return /^\/ui(\/|\?|$)/.test(href || "") ? " <a href='" + App.esc(href) + "'>" + App.esc(label || "Open") + " →</a>" : "";
  }
  function render(a) {
    var h = "<p><strong>" + App.esc(App.humanize(a.summary)) + "</strong></p>";
    // every blocking fact is on screen: one the wording left out is added, so the count and the
    // list agree (display only; the facts and what the model saw are unchanged)
    var cited = {};
    a.items.forEach(function (i) { i.facts.forEach(function (id) { cited[id] = true; }); });
    var missing = a.facts.filter(function (f) { return f.blocking && !cited[f.id]; });
    var blocking = a.facts.filter(function (f) { return f.blocking; }).length;
    if (a.items.length || missing.length) {
      h += "<ul>" + a.items.map(function (i) {
        return "<li>" + App.esc(App.humanize(i.text)) + " <span class='muted'>[" + i.facts.map(App.esc).join(", ") + "]</span>" + link(i.link, "Open") +
          (i.next_step ? "<br><span class='muted'>Next: " + App.esc(i.next_step) + "</span>" : "") + "</li>"; }).join("") +
        missing.map(function (f) { return "<li>" + App.esc(App.humanize(f.text)) + " <span class='muted'>[" + App.esc(f.id) + "]</span>" +
          link(f.link, "Open") + (f.next_step ? "<br><span class='muted'>Next: " + App.esc(f.next_step) + "</span>" : "") + "</li>"; }).join("") + "</ul>";
      if (blocking && a.items.length + missing.length < blocking)
        h += "<p class='muted'>Some lines cover more than one of the " + blocking + " blockers (see the facts below).</p>";
    }
    if ((a.links || []).length) h += "<p>" + a.links.map(function (l) { return link(l.href, l.label).trim(); }).join(" ") + "</p>";
    var note = a.label ? "" : how[a.answered_by] || "";
    if (a.fallback_used) note = "the model wasn't used for this answer; " + note;
    if (note) h += "<p class='muted'>" + App.esc(note) + (a.dropped ? "; " + a.dropped + " unsupported statement(s) removed" : "") + (a.backfilled ? "; " + a.backfilled + " blocker(s) added from the facts" : "") + ".</p>";
    if (a.facts.length) h += "<details><summary>Facts used (" + a.facts.length + ")</summary><ul>" + a.facts.map(function (f) {
      return "<li><code>" + App.esc(f.id) + "</code> " + App.esc(App.humanize(f.text)) + (f.blocking ? " <span class='badge bad'>blocking</span>" : "") + "</li>"; }).join("") + "</ul></details>";
    if (a.label) h = "<p class='note warn' role='note'><strong>Recorded example</strong></p><p class='muted'>" + App.esc(a.label) + "</p>" + h;
    res.innerHTML = h;
  }
  // No AI calls left (or the server just said so): show the labelled recorded example instead
  async function recorded(why) {
    var r = await App.api("/assistant/example");
    if (!r.ok) return App.err(res, r);
    render(r.body);
    res.insertAdjacentHTML("afterbegin", "<p class='muted'>" + App.esc(why) + "</p>");
  }
  function spent() { var q = App.quota(); return !!(q && q.enabled && q.exhausted); }
  function syncAsk() {
    document.getElementById("ask-go").textContent = spent() ? "Show recorded example" : "Ask";
  }
  document.addEventListener("ai-quota", syncAsk);
  async function ask(q) {
    q = (q || "").trim();
    if (!q) return;
    if (spent()) return recorded("You have no AI calls left, so this is not an answer to your question.");
    res.innerHTML = "<p class='muted'>Thinking…</p>"; document.getElementById("ask-go").disabled = true;
    var r = await App.api("/assistant/ask", {method: "POST", body: JSON.stringify({question: q})});
    document.getElementById("ask-go").disabled = false;
    if (r.status === 429) return recorded(App.message(r) + " Here is a recorded example instead; it is not an answer to your question.");
    if (!r.ok) return App.err(res, r);
    render(r.body);
  }
  form.onsubmit = function (ev) { ev.preventDefault(); ask(box.value); };
  document.querySelectorAll("#ask-ex button[data-q]").forEach(function (b) {
    b.onclick = function () { box.value = b.dataset.q; ask(b.dataset.q); }; });
}
