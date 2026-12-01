/* The intake screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(async function () {
  var fileId = null, esc = App.esc, $ = function (id) { return document.getElementById(id); };
  var SOURCES = {upload: "Upload", sftp: "SFTP", s3: "S3"};
  function sourceBadge(k) { return "<span class='badge info' title='How this file arrived'>" + esc(SOURCES[k] || k || "Upload") + "</span>"; }
  function ago(t) { return t ? new Date(t).toLocaleString() : "never"; }
  // The client's watch folders: last poll, recent pulls and a Poll now button (no forms here:
  // sources are created through the API by an admin; credentials are never shown).
  async function watchCard() {
    var box = $("watch"), all = [], cs = await App.clientMap();
    for (var id in cs) {
      var list = await App.api("/clients/" + encodeURIComponent(id) + "/sources");
      if (list.ok) list.body.forEach(function (x) { x.client = cs[id]; all.push(x); });
    }
    if (!all.length) return;
    var html = "<h2 class='mt0'>Watch folders</h2>";
    for (var i = 0; i < all.length; i++) {
      var s = all[i], o = await App.api("/sources/" + encodeURIComponent(s.id) + "/objects");
      var where = s.kind === "sftp" ? s.host + ":" + (s.port || 22) + s.path : s.bucket + "/" + s.path;
      html += "<p><strong>" + esc(s.client.code) + " · " + esc(s.name) + "</strong> " + sourceBadge(s.kind) + " <code>" + esc(where) + "</code> "
        + (s.enabled ? "" : "<span class='badge'>Paused</span> ")
        + "<br><span class='muted'>Last polled " + esc(ago(s.last_polled_at)) + "</span>"
        + (s.last_error ? " <span class='badge bad'>" + esc(s.last_error) + "</span>" : "")
        + " <button data-poll='" + esc(s.id) + "'>Poll now</button> <span data-result='" + esc(s.id) + "' class='muted'></span></p>";
      if (o.ok && o.body.length) {
        html += "<div class='scroll'><table><thead><tr><th>File</th><th>Outcome</th><th>Seen</th><th>Moved to</th></tr></thead>"
          + o.body.slice(0, 8).map(function (x) {
            return "<tr><td><code>" + esc(x.path) + "</code></td><td>" + App.badge(x.outcome) + "</td><td>" + esc(ago(x.seen_at))
              + "</td><td>" + esc(x.moved_to || x.note || "–") + "</td></tr>"; }).join("") + "</table></div>";
      }
    }
    box.innerHTML = html; box.hidden = false;
    box.querySelectorAll("button[data-poll]").forEach(function (btn) { btn.onclick = async function () {
      var id = btn.getAttribute("data-poll"), out = box.querySelector("[data-result='" + id + "']");
      btn.disabled = true; out.textContent = "Polling…";
      var r = await App.api("/sources/" + encodeURIComponent(id) + "/poll", {method: "POST"});
      btn.disabled = false;
      if (!r.ok) { out.textContent = App.message(r); return; }
      var c = r.body;
      out.textContent = c.error ? "Failed: " + c.error : c.busy ? "Another poll is running." : "Accepted " + c.accepted + ", rejected " + c.rejected
        + ", duplicates " + c.duplicates + ", already seen " + c.already_seen + (c.skipped_partial ? ", still being written " + c.skipped_partial : "");
      if (!c.error && (c.accepted || c.rejected)) setTimeout(function () { location.reload(); }, 1500);
    }; });
  }
  function yes(n) { return n ? "<span class='warn'>" + n + "</span>" : "<span class='ok'>0</span>"; }
  function show(res) {
    var b = res.body, r = b.report || {}, html = "";
    if (!b.report) return App.err($("out"), res);
    html += "<h2>Intake report " + sourceBadge(b.source) + " " + (b.status === "accepted" ? "<span class='badge ok'>Accepted</span>" : "<span class='badge bad'>Rejected</span>") + "</h2>";
    if (r.rejected_reasons) { html += "<div class='note bad'><ul>" + r.rejected_reasons.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul></div>"; }
    if (r.detected) {
      var d = r.detected;
      html += "<div class='card'><table>"
        + "<tr><th>Format</th><td>" + esc(d.kind) + (d.sheet ? " (sheet " + esc(d.sheet) + ")" : "") + "</td></tr>"
        + "<tr><th>Encoding</th><td>" + esc(d.encoding || "–") + (d.encoding_note ? " <span class='muted'>" + esc(d.encoding_note) + "</span>" : "") + "</td></tr>"
        + "<tr><th>Delimiter</th><td>" + esc(d.delimiter === "\t" ? "tab" : d.delimiter === "," ? "comma" : d.delimiter === "|" ? "pipe" : (d.delimiter || "–")) + "</td></tr>"
        + "<tr><th>Header line</th><td>" + esc(d.header_line) + "</td></tr>"
        + "<tr><th>Footer rows</th><td>" + esc(d.footer_lines) + "</td></tr>"
        + "<tr><th>Rows</th><td>" + esc((r.row_count || 0).toLocaleString()) + "</td></tr>"
        + "<tr><th>Blank / duplicate rows</th><td>" + yes(r.blank_rows.length) + " / " + yes(r.duplicate_rows.length) + "</td></tr>"
        + "<tr><th>Formula-like cells</th><td>" + yes(r.formula_cells.length) + "</td></tr>"
        + (r.near_duplicate_of ? "<tr><th>Near-duplicate of</th><td class='bad'>" + esc(r.near_duplicate_filename) + "</td></tr>" : "")
        + "</table></div>";
      if (r.footer) { html += "<h2>Footer " + esc(r.footer.label) + "</h2><div class='scroll'><table><thead><tr><th>Column</th><th>Footer total</th><th>Sum of rows</th><th></th></tr></thead>" + r.footer.totals.map(function (t) {
        return "<tr><td><code>" + esc(t.column) + "</code></td><td>" + esc(t.footer) + "</td><td>" + esc(t.computed) + "</td><td>" + (t.matches ? "<span class='badge ok'>Matches</span>" : "<span class='badge bad'>Differs</span>") + "</td></tr>"; }).join("") + "</table></div>"; }
      html += "<h2>Columns (" + r.headers.length + ")</h2><p>" + r.headers.map(function (x) { return "<code class='badge'>" + esc(x) + "</code>"; }).join(" ") + "</p>";
    }
    if (b.file_id) html += "<p><a class='button' href='/ui/privacy?file=" + encodeURIComponent(b.file_id) + "'>Next: privacy report →</a></p>";
    $("out").innerHTML = html; fileId = b.file_id; $("ovr").hidden = !fileId;
  }
  var cs = await App.clientMap();
  watchCard();
  (async function samples() {
    var r = await App.api("/samples"); if (!r.ok || !r.body.length) return;
    $("samplelist").innerHTML = "<table><thead><tr><th>File</th><th>Upload to client</th><th>Step</th><th></th></tr></thead><tbody>" +
      r.body.map(function (x) { return "<tr><td>" + esc(x.label) + "</td><td><code>" + esc(x.client_code) + "</code> " + esc(x.client_name) +
        (Object.keys(cs).some(function (id) { return cs[id].code === x.client_code; }) ? "" :
          "<br><a href='/ui/clients?new=" + encodeURIComponent(x.client_code) + "&name=" + encodeURIComponent(x.client_name) + "#new-client'>Create this client on Clients →</a>") +
        "</td><td>" + esc(x.step) + "</td><td><button class='secondary dl' data-n='" + esc(x.name) + "'>Download</button></td></tr>"; }).join("") + "</tbody></table>";
    $("samples").hidden = false;
    document.querySelectorAll(".dl").forEach(function (b) { b.onclick = function () { App.download("/samples/" + encodeURIComponent(b.dataset.n), b.dataset.n + ".txt"); }; });
  })();
  $("client").innerHTML = Object.keys(cs).map(function (id) { var x = cs[id];
    return "<option value='" + esc(id) + "'>" + esc(x.code + " · " + x.name.replace(" (synthetic)", "")) + "</option>"; }).join("");
  // a report that arrives after a newer request (an upload made while the first file's report
  // was still loading) is dropped, so a slow response can't overwrite what the visitor just did
  var latest = 0;
  App.filePicker($("pick"), ["masked", "received"], async function (id) {
    var mine = ++latest, res = await App.api("/files/" + encodeURIComponent(id) + "/intake");
    if (mine === latest) show(res);
  });
  // "This replaces": the client's files at issues_sent (a letter was approved and sent), newest
  // first and chosen by default; "nothing" for a brand-new file
  async function replacesOptions() {
    var r = await App.api("/files"), cid = $("client").value;
    var open = (r.ok ? r.body : []).filter(function (f) { return f.client_id === cid && f.status === "issues_sent"; })
      .sort(function (a, b) { return b.sequence - a.sequence; });
    $("replaces").innerHTML = "<option value=''>nothing: a new file</option>" +
      open.map(function (f) { return "<option value='" + esc(f.id) + "'>file " + f.sequence + " · " + esc(f.filename) + " (issues sent)</option>"; }).join("");
    if (open.length) $("replaces").value = open[0].id;
  }
  var wantClient = new URLSearchParams(location.search).get("client");  // from Clients' "Upload its first file"
  if (wantClient && cs[wantClient]) { $("client").value = wantClient; document.querySelector("details.card").open = true; }
  $("client").onchange = replacesOptions; replacesOptions();
  $("upload").onclick = async function () {
    var f = $("file").files[0]; if (!f) { App.showAlert("Choose a file to upload first."); return; }
    var fd = new FormData(); fd.append("file", f);
    if ($("replaces").value) fd.append("previous_file_id", $("replaces").value);
    var mine = ++latest, res = await App.api("/clients/" + $("client").value + "/files", {method: "POST", body: fd});
    latest = Math.max(latest, mine) + 1; show(res); replacesOptions();
    if (res.ok && res.body.file_id) { await App.refreshPickers(); $("pick").value = res.body.file_id; history.replaceState(null, "", "?file=" + res.body.file_id); }
  };
  $("reparse").onclick = async function () {
    var body = {};
    ["encoding", "delimiter", "footer_lines"].forEach(function (k) { var v = $("o_" + k).value; if (v !== "") { body[k] = k === "footer_lines" ? Number(v) : v; } });
    if ($("o_header_line").value) { body.header_line = Number($("o_header_line").value); }
    show(await App.api("/files/" + fileId + "/parse-overrides", {method: "PATCH", body: JSON.stringify(body)}));
  };
});
