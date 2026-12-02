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
  var WALKTHROUGH = "https://github.com/rrvelmineti/ai-portfolio/blob/main/docs/demo-walkthrough.md";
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
    var method = String(opts.method || "GET").toUpperCase(), res;
    try {
      var r = await fetch(path, opts), b = await r.json().catch(function () { return {}; });
      if (r.status === 401) { setToken(null); }
      res = {ok: r.ok, status: r.status, body: b, retryAfter: r.headers.get("Retry-After")};
    } catch (e) {  // offline, DNS, a dropped connection: there is no response to read
      res = {ok: false, status: 0, body: {}, network: true};
    }
    if (method !== "GET") {  // every action: a failure is shown wherever the page puts (or forgets) it
      if (res.ok) { clearAlert(); refreshPickersSoon(); refreshQuotaSoon(); }
      else if (res.status === 429) { refreshQuotaSoon(); if (!opts.quiet) showAlert(res); }
      else if (!opts.quiet) showAlert(res);
    }
    return res;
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
  /* One parser for every failed request: what went wrong, in the app's own words, and what to do
     next. It reads every shape the app answers with: a plain `detail`, a validation list, a
     rejected upload's intake report (a 422 with no `detail`), a usage cap (429 with when it
     resets), a server error, and no response at all. */
  var FIELD = {code: "Client code", name: "Client name", username: "User", password: "Password",
    question: "Question", note: "Note", reason: "Reason", file: "File", target: "Target"};
  function validation(list) {
    return list.map(function (x) {
      var loc = (x.loc || []).filter(function (p) { return p !== "body" && p !== "query"; }), key = String(loc[loc.length - 1] || "");
      var name = FIELD[key] || (key ? key.replace(/_/g, " ") : "A field");
      var what = {string_pattern_mismatch: "can use only letters, digits, '.', '_' and '-'", missing: "is required",
        string_too_short: "is too short", string_too_long: "is too long", value_error: "isn't valid"}[x.type] || x.msg || "isn't valid";
      if (x.type === "string_too_long" && x.ctx && x.ctx.max_length) what = "can be at most " + x.ctx.max_length + " characters";
      return name + " " + what;
    }).join("; ");
  }
  var UPLOAD_NEXT = [[/empty/, "Choose a file that isn't empty."], [/bytes \(limit|too large|limit/, "Choose a smaller file, or split it."],
    [/files aren't accepted|extension/, "Use a .csv, .txt, .tsv or .xlsx file."],
    [/Excel workbook|isn't an Excel/, "Export it again in the format its name says, or rename it."],
    [/zip bomb|compressed/, "Export the workbook again without compression tricks."]];
  function when(iso) {
    var d = new Date(iso); if (isNaN(d)) return "";
    return d.toLocaleString([], {hour: "2-digit", minute: "2-digit", month: "short", day: "numeric"}) + " your time (" + iso.slice(0, 16).replace("T", " ") + " UTC)";
  }
  function explain(res) {
    var b = res.body || {}, d = b.detail, st = res.status, reason = "", next = "";
    if (res.network) return {reason: "The server couldn't be reached.", next: "Check your connection and try again; a sleeping free host can take a minute to wake."};
    if (b.status === "rejected" && b.report && b.report.rejected_reasons) {  // an upload turned away at intake
      var rs = b.report.rejected_reasons; reason = "The file was not accepted: " + rs.join("; ") + ".";
      for (var i = 0; i < UPLOAD_NEXT.length && !next; i++) if (UPLOAD_NEXT[i][0].test(rs.join(" "))) next = UPLOAD_NEXT[i][1];
      return {reason: reason, next: next || "Fix the problem and upload it again."};
    }
    if (typeof d === "string") reason = d;
    else if (Array.isArray(d) && d.length) reason = validation(d) + ".";
    if (st === 401) return {reason: reason || "Your sign-in ended.", next: "Sign in again."};
    if (st === 403) return {reason: reason || "Your role can't do this.", next: "Sign in as a user with the right role (an analyst or a manager)."};
    if (st === 404) return {reason: reason || "That wasn't found.", next: "Reload the page: it may have been removed, or belong to another organisation."};
    if (st === 409) return {reason: reason || "That conflicts with the file's current state.", next: "Open the file on its screen to see where it stands, then try again."};
    if (st === 422) return {reason: reason || "Some of what you entered isn't valid.", next: "Correct the field and try again."};
    if (st === 429) return {reason: reason || "A limit was reached.", next: b.resets_at ? "Try again after " + when(b.resets_at) + "." : "Try again later."};
    if (st >= 500) return {reason: reason || "The server had a problem (HTTP " + st + ").", next: "Nothing was changed. Try again, and if it keeps happening tell the demo's owner."};
    return {reason: reason || "Something went wrong (HTTP " + st + ").", next: "Reload the page and try again."};
  }
  function message(res) { var e = explain(res); return e.reason + (e.next ? " " + e.next : ""); }
  function err(el, res) {
    var e = explain(res);
    el.innerHTML = "<div class='note bad' role='alert'><strong>" + esc(e.reason) + "</strong>" + (e.next ? " " + esc(e.next) : "") + "</div>";
  }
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
    if (me) $("app-switch").onclick = function () { setToken(null); me = null; reloadPage(); };
  }


  /* A failed action is always visible: one alert at the top of the page, cleared by the next
     action that works. Pages may also show the message next to the button. */
  function showAlert(what) {
    var main = document.querySelector("main"); if (!main) return;
    var ex = typeof what === "string" ? {reason: what, next: ""} : explain(what);
    var el = $("app-alert");
    if (!el) {
      el = document.createElement("div"); el.id = "app-alert"; el.className = "note bad";
      el.setAttribute("role", "alert"); el.setAttribute("aria-live", "assertive");
      main.insertBefore(el, main.firstChild);
    }
    el.innerHTML = "<strong>That didn't work.</strong> " + esc(ex.reason) + (ex.next ? " <span class='next'>" + esc(ex.next) + "</span>" : "") +
      " <button type='button' class='secondary' id='app-alert-x'>Dismiss</button>";
    $("app-alert-x").onclick = clearAlert;
    el.scrollIntoView({block: "nearest"});
  }
  function clearAlert() { var el = $("app-alert"); if (el) el.remove(); }

  /* Plain wording for a rule's stored text (the stored rule is unchanged). */
  var RULE_WORDS = {"required": "is filled in", "unique": "is unique", "number": "is a number",
    "not negative": "is not negative", "date client": "is a date in the client's format",
    "date YYYY-MM-DD": "is a date written YYYY-MM-DD", "not in the future": "is not in the future",
    "ICD-10 format": "is a valid ICD-10 code", "exactly 10 digits": "has exactly 10 digits",
    "exactly 2 digits": "has exactly 2 digits", "exactly 5 characters": "has exactly 5 characters",
    "one of paid / denied / pending / adjusted": "is paid, denied, pending or adjusted"};
  function ruleLabel(text) {
    var t = String(text == null ? "" : text);
    if (RULE_WORDS[t]) return RULE_WORDS[t];
    var m = /^not (before|after|greater than) (\w+)$/.exec(t);
    if (m) return {"before": "is not before ", "after": "is not after ", "greater than": "is not more than "}[m[1]] + m[2];
    return t;
  }
  function statusLabel(st) { return (STATUS[st] || [String(st).replace(/_/g, " ")])[0]; }
  /* Status names inside prose ('ready_for_signoff') as the labels people see on the screens. */
  function humanize(text) {
    return String(text == null ? "" : text)
      .replace(/'(received|masked|mapped|under_review|rules_run|issues_sent|ready_for_signoff|live|accepted)'/g,
               function (_m, st) { return "'" + statusLabel(st) + "'"; })
      .replace(/\b(under_review|rules_run|issues_sent|ready_for_signoff)\b/g, function (st) { return statusLabel(st); })
      .replace(/(rule )'([^']+)'/g, function (_m, a, r) { return a + "'" + ruleLabel(r) + "'"; });
  }

  /* The file dropdowns on a screen: refreshed after every successful action so a file's status
     (and its label) is never stale. */
  var pickers = [], refreshTimer = null;
  function optionsFor(files, cs) {
    return files.map(function (f) { return "<option value='" + esc(f.id) + "'>" + esc(fileLabel(f, cs)) + "</option>"; }).join("");
  }
  function refreshPickersSoon() {
    if (!pickers.length) return;
    clearTimeout(refreshTimer); refreshTimer = setTimeout(refreshPickers, 80);
  }
  async function refreshPickers() {
    if (!pickers.length) return;
    clients = null; var cs = await clientMap(), r = await api("/files"); if (!r.ok) return;
    var files = sortFiles(r.body, cs);
    pickers.forEach(function (sel) {
      if (!sel.isConnected) return;
      var keep = sel.value; sel.innerHTML = optionsFor(files, cs); if (keep) sel.value = keep;
    });
  }
  function sortFiles(files, cs) {
    return files.slice().sort(function (a, b) { return (cs[a.client_id] || {}).code > (cs[b.client_id] || {}).code ? 1 : -1; });
  }


  /* "AI calls left": asked before a button is pressed, not discovered after. Shown on every
     screen that can spend one; pages react to the "ai-quota" event (disable, offer the no-model
     path, show the recorded example). */
  var SCOPES = {guest_daily: "your login's daily allowance", global_daily: "the demo's daily allowance",
    global_monthly: "the demo's monthly allowance", tokens_daily: "the free model providers' daily budget",
    rehearsal_daily: "the rehearsal allowance for today", rehearsal_monthly: "the rehearsal allowance for this month"};
  var quotaNow = null, quotaTimer = null;
  function untilText(iso) {
    var ms = new Date(iso) - new Date(); if (isNaN(ms) || ms <= 0) return "soon";
    var h = Math.floor(ms / 3600000), m = Math.floor((ms % 3600000) / 60000);
    return "in " + (h ? h + " h " : "") + m + " min";
  }
  function renderQuota(q) {
    var el = $("quota"); if (!el) return;
    if (!q || !q.enabled) { el.innerHTML = ""; return; }
    var tight = (q.limits || []).filter(function (l) { return l.scope === q.binding; })[0] || (q.limits || [])[0] || {};
    var at = when(q.resets_at), rel = untilText(q.resets_at);
    if (q.exhausted) {
      el.innerHTML = "<div class='note warn' role='status'><strong>No AI calls left</strong> (" + esc(SCOPES[q.binding] || q.binding) +
        "). It resets " + esc(rel) + ", at " + esc(at) + ". What doesn't need a model still works.</div>";
    } else {
      el.innerHTML = "<p class='muted quota-line'>" + (q.kind === "rehearsal" ? "Rehearsal allowance: " : "AI calls left: ") +
        "<strong>" + esc(q.remaining) + "</strong>" + (tight.limit != null ? " of " + esc(tight.limit) : "") +
        (q.binding === "guest_daily" || q.kind === "rehearsal" ? "" : " (" + esc(SCOPES[q.binding] || q.binding) + ")") +
        " · resets " + esc(rel) + " (" + esc(at) + ")</p>";
    }
  }
  async function refreshQuota() {
    var r = await api("/usage/ai"); if (!r.ok) return null;
    quotaNow = r.body; renderQuota(quotaNow);
    document.dispatchEvent(new CustomEvent("ai-quota", {detail: quotaNow}));
    return quotaNow;
  }
  function refreshQuotaSoon() { clearTimeout(quotaTimer); quotaTimer = setTimeout(refreshQuota, 400); }
  function quotaStrip() {
    if (!document.querySelector("main[data-ai]") || $("quota")) return;
    var h1 = document.querySelector("main h1"), div = document.createElement("div");
    div.id = "quota"; div.setAttribute("aria-live", "polite"); (h1 || document.querySelector("main")).insertAdjacentElement("afterend", div);
    refreshQuota();
  }

  /* A sliding session (ADR 0026). The access token is short (15 minutes); while the person is
     active it is renewed before it runs out, so a visitor is not signed out mid-task. Two limits:
     15 minutes without any activity (a warning with role="alert" one minute before, then the
     token is cleared), and 60 minutes from the login whatever they do (the server enforces it
     too: a renewal after that is refused). Activity = a click, key press, touch or the tab
     coming back; background timers do not count. */
  var IDLE_MS = 15 * 60 * 1000, ABSOLUTE_MS = 60 * 60 * 1000, WARN_MS = 60 * 1000;
  var RENEW_WHEN_LEFT_MS = 8 * 60 * 1000, RENEW_EVERY_MS = 30 * 1000, TICK_MS = 5 * 1000;
  var sess = {started: false, last: 0, lastRenew: 0, renewing: false, timer: null};
  function claims() {
    try {
      var t = token(); if (!t) return null;
      return JSON.parse(atob(t.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    } catch (e) { return null; }
  }
  // The page reloads when a session ends. A test seam can replace that, so the end of a session can
  // be observed (and a late answer released) while the page is still alive.
  var reloadPage = function () { location.reload(); };
  function endSession(why) {
    var notes = {idle: "You were signed out after 15 minutes of inactivity. Sign in to continue.",
      absolute: "Your 60-minute session ended. Sign in to continue."};
    setToken(null);
    try { sessionStorage.setItem(KEY + "_notice", notes[why] || notes.absolute); } catch (e) { /* private mode */ }
    reloadPage();
  }
  function warning(kind) {
    var el = $("session-warning");
    if (!kind) { if (el) el.remove(); return; }
    var text = kind === "idle"
      ? "You will be signed out in 1 minute because you have been inactive. Click or press any key to stay signed in."
      : "Your 60-minute session ends in 1 minute. Finish what you are doing; you will need to sign in again.";
    if (!el) {
      el = document.createElement("div"); el.id = "session-warning"; el.className = "note warn session-warning";
      el.setAttribute("role", "alert"); el.setAttribute("aria-live", "assertive");
      document.body.insertBefore(el, document.body.firstChild);
    }
    if (el.textContent !== text) el.textContent = text;
  }
  async function renew() {
    if (sess.renewing || !token()) return;
    sess.renewing = true; sess.lastRenew = Date.now();
    var sent = token();
    try {
      var r = await fetch("/auth/renew", {method: "POST", headers: {Authorization: "Bearer " + sent}});
      var b = await r.json().catch(function () { return {}; });
      // The session may have ended (idle timeout, sign-out, another renewal) while this was in
      // flight: a late answer must never bring a cleared token back, or change the reason shown.
      if (token() !== sent) return;
      if (r.ok && b.access_token) setToken(b.access_token);
      else if (r.status === 401) endSession("absolute");  // the hard stop, or the account was disabled
    } catch (e) { /* offline: the next activity tries again */ }
    finally { sess.renewing = false; }
  }
  function touch() {
    if (!token()) return;
    var now = Date.now(); sess.last = now;
    if (sess.warnKind === "idle") { sess.warnKind = null; warning(null); }
    var c = claims();
    if (c && c.exp * 1000 - now < RENEW_WHEN_LEFT_MS && now - sess.lastRenew > RENEW_EVERY_MS &&
        now < c.auth_time * 1000 + ABSOLUTE_MS) renew();
  }
  function tick() {
    var c = claims(); if (!c) return;
    var now = Date.now(), idle = now - sess.last, sinceLogin = now - c.auth_time * 1000;
    if (sinceLogin >= ABSOLUTE_MS) return endSession("absolute");
    if (idle >= IDLE_MS) return endSession("idle");
    var kind = sinceLogin >= ABSOLUTE_MS - WARN_MS ? "absolute" : (idle >= IDLE_MS - WARN_MS ? "idle" : null);
    if (kind !== sess.warnKind) { sess.warnKind = kind; warning(kind); }
  }
  function startSession() {
    if (sess.started || !token()) return;
    sess.started = true; sess.last = Date.now();
    ["pointerdown", "keydown", "touchstart"].forEach(function (ev) {
      document.addEventListener(ev, touch, {capture: true, passive: true});
    });
    document.addEventListener("visibilitychange", function () { if (!document.hidden) { tick(); touch(); } });
    sess.timer = setInterval(tick, TICK_MS);
  }

  var GUEST_ROLES = {
    "demo-viewer": {name: "Viewer", what: "Looks around: read-only."},
    "demo-analyst": {name: "Analyst", what: "Uploads files, maps columns, drafts letters."},
    "demo-reviewer": {name: "Reviewer", what: "A second analyst, for the four-eyes rule."},
    "demo-manager": {name: "Manager", what: "Approves letters and signs off go-live."}};
  function signin(done) {
    var main = document.querySelector("main"), box = document.createElement("div");
    box.className = "card signin"; box.id = "signin";
    var notice = ""; try { notice = sessionStorage.getItem(KEY + "_notice") || ""; sessionStorage.removeItem(KEY + "_notice"); } catch (e) { /* private mode */ }
    box.innerHTML = (notice ? "<p class='note warn' role='alert'>" + esc(notice) + "</p>" : "") + "<h2 class='mt0'>Sign in</h2><p class='muted'>Use a demo login. The click path is in the <a href='" + WALKTHROUGH + "'>demo walkthrough</a>.</p>" +
      "<form id='app-login'><p><label>User <input id='app-user' list='app-users' value='demo/demo-analyst' autocomplete='username' size='26'></label></p>" +
      "<datalist id='app-users'><option value='demo/demo-analyst'><option value='demo/demo-reviewer'><option value='demo/demo-manager'><option value='demo/demo-viewer'></datalist>" +
      "<p><label>Password <input id='app-pw' type='password' autocomplete='current-password' size='26'></label></p>" +
      "<button type='submit'>Sign in</button> <span id='app-msg' class='bad'></span></form>";
    var content = Array.prototype.slice.call(main.children);
    content.forEach(function (c) { if (!c.classList.contains("keep")) c.hidden = true; });
    main.appendChild(box);
    fetch("/ui/guests").then(function (r) { return r.ok ? r.json() : []; }).then(function (gs) {
      if (!gs.length) return;
      // One card per guest: what the role does and one button. The passwords are never shown;
      // they stay in this closure, and the button fills the form and signs in.
      var h = "<h3 class='mt0'>Guest logins</h3><p class='muted'>Reset nightly. The demo-admin account is private.</p><ul class='guests'>";
      gs.forEach(function (g, i) {
        var info = GUEST_ROLES[String(g.username).split("/").pop()] || {name: String(g.role).charAt(0).toUpperCase() + String(g.role).slice(1), what: ""};
        h += "<li><div class='who'><strong>" + esc(info.name) + "</strong>" + (info.what ? "<span class='muted'>" + esc(info.what) + "</span>" : "") +
          "</div><button type='button' class='guest-go' data-g='" + i + "'>Sign in as " + esc(info.name) + "</button></li>"; });
      var div = document.createElement("div"); div.innerHTML = h + "</ul>"; box.appendChild(div);
      div.querySelectorAll("button[data-g]").forEach(function (b) { b.onclick = function () {
        var g = gs[+b.dataset.g]; $("app-user").value = g.username; $("app-pw").value = g.password;
        $("app-login").requestSubmit(); }; });
    }).catch(function () { /* no guests: local demo */ });
    $("app-login").onsubmit = async function (ev) {
      ev.preventDefault();
      var r = await fetch("/auth/login", {method: "POST", body: new URLSearchParams({username: $("app-user").value.trim(), password: $("app-pw").value})});
      var b = await r.json().catch(function () { return {}; });
      if (!r.ok) { $("app-msg").textContent = typeof b.detail === "string" ? b.detail : "Sign-in failed"; return; }
      setToken(b.access_token); startSession();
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
  /* Early input is safe on every screen (the class of bug where a click before the data had
     loaded reloaded the page or ran on half a screen):
     1. a form never submits natively: a capturing listener cancels every submit event, so a
        page's own handler (if it is wired yet) is the only thing that runs;
     2. every action button in <main> starts disabled and is enabled when the screen has finished
        loading (`ready`). A button the page already disables itself is left to the page. */
  document.addEventListener("submit", function (ev) { ev.preventDefault(); }, true);
  function hold() {
    document.querySelectorAll("main button, main input[type=submit]").forEach(function (b) {
      if (!b.disabled) { b.disabled = true; b.setAttribute("data-boot", "1"); }
    });
  }
  function release() {
    document.querySelectorAll("[data-boot]").forEach(function (b) {
      b.removeAttribute("data-boot"); b.disabled = false;
    });
    document.documentElement.setAttribute("data-ready", "1");
  }
  /* Bars and meters carry their width as data-w; it is applied through the DOM (a style
     attribute in markup is blocked by the CSP, setting a property from script is not). */
  function sizeBars(root) {
    (root.querySelectorAll ? root.querySelectorAll("[data-w]") : []).forEach(function (el) {
      el.style.width = el.getAttribute("data-w") + "px";
    });
  }
  /* A table in its own scroll box must be reachable and named for keyboard and screen-reader
     users (a scrollable region needs focus to be scrolled with the arrow keys). */
  function openScrollBoxes(root) {
    var boxes = root.querySelectorAll ? Array.prototype.slice.call(root.querySelectorAll(".scroll:not([data-sr])")) : [];
    if (root.matches && root.matches(".scroll:not([data-sr])")) boxes.push(root);  // the added node itself
    boxes.forEach(function (el) {
      el.setAttribute("data-sr", "1"); el.setAttribute("tabindex", "0"); el.setAttribute("role", "region");
      var h = el, label = "Table";
      while (h && !(h.previousElementSibling && /^H[1-6]$/.test(h.previousElementSibling.tagName))) h = h.parentElement;
      if (h && h.previousElementSibling) label = h.previousElementSibling.textContent.trim().slice(0, 60) || label;
      el.setAttribute("aria-label", label + " (scrollable)");
    });
  }
  new MutationObserver(function (muts) {
    muts.forEach(function (m) { m.addedNodes.forEach(function (n) { if (n.nodeType === 1) { sizeBars(n); openScrollBoxes(n); } }); });
  }).observe(document.body, {childList: true, subtree: true});
  sizeBars(document); openScrollBoxes(document);
  hold();
  async function ready(fn) {
    async function run(m) {
      quotaStrip();
      try { await fn(m); } finally { release(); }
    }
    await whoami(); header();
    if (me) startSession();
    if (me) await run(me);
    else signin(run);
  }

  async function clientMap(fresh) {
    if (fresh) clients = null;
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
    files = sortFiles(files, cs);
    select.innerHTML = optionsFor(files, cs); pickers.push(select);
    if (want && files.some(function (f) { return f.id === want; })) chosen = want;
    else { var p = files.filter(function (f) { return (prefer || []).indexOf(f.status) >= 0; })[0]; chosen = p ? p.id : (files[0] || {}).id; }
    if (!chosen) { select.outerHTML = "<span class='muted'>No files yet.</span>"; return; }
    select.value = chosen;
    select.onchange = function () { history.replaceState(null, "", "?file=" + select.value); onchange(select.value); };
    await onchange(chosen);
  }

  /* A page anyone may read (no sign-in): just the header. */
  async function publicPage() { await whoami(); header(); release(); }

  window.App = {testSeam: {replaceReload: function (fn) { reloadPage = fn; }}, api: api, download: download, esc: esc, err: err, message: message, badge: badge, ready: ready, publicPage: publicPage,
    filePicker: filePicker, clientMap: clientMap, explain: explain, showAlert: showAlert, clearAlert: clearAlert, quota: function () { return quotaNow; }, refreshQuota: refreshQuota,
    ruleLabel: ruleLabel, statusLabel: statusLabel, humanize: humanize, refreshPickers: refreshPickers, me: function () { return me; }};
})();
