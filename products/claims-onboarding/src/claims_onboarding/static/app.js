/* Shared by every claims screen: header with the signed-in user, sign-in (the token lives in
   sessionStorage for this tab only), API calls, status badges and a file picker. */
(function () {
  "use strict";
  var KEY = "claims_token";
  var STEPS = [["/ui", "Home"], ["/ui/clients", "Clients"], ["/ui/intake", "Intake"],
    ["/ui/privacy", "Privacy report"], ["/ui/mapping", "Mapping"], ["/ui/rules", "Rules"],
    ["/ui/signoff", "Sign-off"], ["/ui/exceptions", "Exceptions"], ["/ui/metrics", "Metrics"]];
  var STATUS = {received: ["Received", ""], masked: ["Masked", "info"], mapped: ["Mapped", "info"],
    under_review: ["Under review", "info"], rules_run: ["Rules run", "info"],
    issues_sent: ["Issues sent", "bad"], ready_for_signoff: ["Ready for sign-off", "warn"],
    live: ["Live", "ok"], accepted: ["Accepted", "ok"], rejected: ["Rejected", "bad"], onboarding: ["Onboarding", "info"],
    active: ["Live", "ok"], approved: ["Approved", "ok"], suggested: ["Suggested", "info"],
    draft: ["Draft", "warn"], retired: ["Retired", ""], accepted: ["Accepted", "ok"],
    duplicate: ["Duplicate", "warn"]};
  var ROLES = {admin: "admin", manager: "manager", analyst: "analyst", viewer: "viewer"};
  var me = null, clients = null;

  function $(id) { return document.getElementById(id); }
  function esc(s) { var d = document.createElement("div"); d.textContent = String(s == null ? "" : s); return d.innerHTML; }
  function token() { try { return sessionStorage.getItem(KEY); } catch (e) { return null; } }
  function setToken(t) { try { if (t) sessionStorage.setItem(KEY, t); else sessionStorage.removeItem(KEY); } catch (e) { /* private mode */ } }

  async function api(path, opts) {
    opts = opts || {};
    var h = {Authorization: "Bearer " + token()};
    if (typeof opts.body === "string") h["Content-Type"] = "application/json";
    opts.headers = Object.assign(h, opts.headers || {});
    var r = await fetch(path, opts), b = await r.json().catch(function () { return {}; });
    if (r.status === 401) { setToken(null); }
    return {ok: r.ok, status: r.status, body: b};
  }
  // Download a file the API protects with the sign-in token (a plain link can't send it).
  async function download(path, filename) {
    var r = await fetch(path, {headers: {Authorization: "Bearer " + token()}});
    if (!r.ok) return false;
    var url = URL.createObjectURL(await r.blob()), a = document.createElement("a");
    a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    return true;
  }
  function message(res) {
    var d = res.body && res.body.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d) && d.length) return d.map(function (x) { return x.msg; }).join("; ");
    return "Something went wrong (HTTP " + res.status + ").";
  }
  function err(el, res) { el.innerHTML = "<div class='note bad'>" + esc(message(res)) + "</div>"; }
  function badge(status) {
    var s = STATUS[status] || [String(status).replace(/_/g, " "), ""];
    return "<span class='badge " + s[1] + "'>" + esc(s[0]) + "</span>";
  }

  function header() {
    var here = location.pathname.replace(/\/$/, "") || "/ui";
    var nav = STEPS.map(function (s, i) {
      return "<a href='" + s[0] + "'" + (s[0] === here ? " class='here' aria-current='page'" : "") + ">" +
        (i ? i + ". " : "") + esc(s[1]) + "</a>"; }).join("");
    var who = me ? "Signed in as <strong>" + esc(me.tenant + "/" + me.username) + "</strong> <span class='badge info'>" +
      esc(ROLES[me.role] || me.role) + "</span> <button class='secondary' id='app-switch'>Switch user</button>"
      : "<span>Not signed in</span>";
    var el = document.querySelector("header.app");
    el.innerHTML = "<div class='bar'><a class='brand' href='/ui'>Claims onboarding<small>synthetic data</small></a><nav>" + nav +
      "</nav><div class='who'>" + who + "</div></div>";
    if (me) $("app-switch").onclick = function () { setToken(null); me = null; location.reload(); };
  }

  function signin(done) {
    var main = document.querySelector("main"), box = document.createElement("div");
    box.className = "card signin";
    box.innerHTML = "<h2 style='margin-top:0'>Sign in</h2><p class='muted'>Use a demo login (see docs/demo-walkthrough.md).</p>" +
      "<form id='app-login'><p><label>User <input id='app-user' list='app-users' value='demo/demo-analyst' autocomplete='username' size='26'></label></p>" +
      "<datalist id='app-users'><option value='demo/demo-analyst'><option value='demo/demo-reviewer'><option value='demo/demo-admin'><option value='demo/demo-viewer'></datalist>" +
      "<p><label>Password <input id='app-pw' type='password' autocomplete='current-password' size='26'></label></p>" +
      "<button type='submit'>Sign in</button> <span id='app-msg' class='bad'></span></form>";
    var content = Array.prototype.slice.call(main.children);
    content.forEach(function (c) { if (!c.classList.contains("keep")) c.hidden = true; });
    main.appendChild(box);
    fetch("/ui/guests").then(function (r) { return r.ok ? r.json() : []; }).then(function (gs) {
      if (!gs.length) return;
      var h = "<p class='muted'>Guest logins on this demo (reset nightly; the manager account isn't public):</p><table>";
      gs.forEach(function (g, i) {
        h += "<tr><td><code>" + esc(g.username) + "</code></td><td>" + esc(g.role) + "</td><td><code>" + esc(g.password) +
          "</code></td><td><button type='button' class='secondary' data-g='" + i + "'>Use</button></td></tr>"; });
      var div = document.createElement("div"); div.innerHTML = h + "</table>"; box.appendChild(div);
      div.querySelectorAll("button[data-g]").forEach(function (b) { b.onclick = function () {
        var g = gs[+b.dataset.g]; $("app-user").value = g.username; $("app-pw").value = g.password; }; });
    }).catch(function () { /* no guests: local demo */ });
    $("app-login").onsubmit = async function (ev) {
      ev.preventDefault();
      var r = await fetch("/auth/login", {method: "POST", body: new URLSearchParams({username: $("app-user").value.trim(), password: $("app-pw").value})});
      var b = await r.json().catch(function () { return {}; });
      if (!r.ok) { $("app-msg").textContent = typeof b.detail === "string" ? b.detail : "Sign-in failed"; return; }
      setToken(b.access_token);
      try { sessionStorage.setItem(KEY + "_tenant", $("app-user").value.trim().split("/")[0]); } catch (e) { /* private mode */ }
      box.remove(); content.forEach(function (c) { c.hidden = false; });
      await whoami(); header(); done(me);
    };
  }
  async function whoami() {
    if (!token()) { me = null; return; }
    var r = await api("/auth/me");
    if (!r.ok) { me = null; return; }
    var tenant = "demo";
    try { tenant = sessionStorage.getItem(KEY + "_tenant") || tenant; } catch (e) { /* keep default */ }
    me = Object.assign({tenant: tenant}, r.body);
  }
  async function ready(fn) {
    await whoami(); header();
    if (me) fn(me); else signin(fn);
  }

  async function clientMap() {
    if (!clients) { var r = await api("/clients"); clients = {}; (r.body || []).forEach(function (c) { clients[c.id] = c; }); }
    return clients;
  }
  function fileLabel(f, cs) {
    var c = cs[f.client_id] || {code: "?", name: ""};
    return c.code + " · " + c.name.replace(" (synthetic)", "") + " · " + f.filename + " · " + (STATUS[f.status] || [f.status])[0];
  }
  /* Fill a <select> with the tenant's files; prefer ?file=, then the first whose status is in
     `prefer`. Calls onchange(fileId) now and on every change. */
  async function filePicker(select, prefer, onchange) {
    var cs = await clientMap(), r = await api("/files"), files = r.ok ? r.body : [];
    var want = new URLSearchParams(location.search).get("file"), chosen = null;
    files.sort(function (a, b) { return (cs[a.client_id] || {}).code > (cs[b.client_id] || {}).code ? 1 : -1; });
    select.innerHTML = files.map(function (f) { return "<option value='" + esc(f.id) + "'>" + esc(fileLabel(f, cs)) + "</option>"; }).join("");
    if (want && files.some(function (f) { return f.id === want; })) chosen = want;
    else { var p = files.filter(function (f) { return (prefer || []).indexOf(f.status) >= 0; })[0]; chosen = p ? p.id : (files[0] || {}).id; }
    if (!chosen) { select.outerHTML = "<span class='muted'>No files yet.</span>"; return; }
    select.value = chosen;
    select.onchange = function () { history.replaceState(null, "", "?file=" + select.value); onchange(select.value); };
    onchange(chosen);
  }

  /* A page anyone may read (no sign-in): just the header. */
  async function publicPage() { await whoami(); header(); }

  window.App = {api: api, download: download, esc: esc, err: err, message: message, badge: badge, ready: ready, publicPage: publicPage,
    filePicker: filePicker, clientMap: clientMap, me: function () { return me; }};
})();
