/* The privacy screen's script (external: the CSP has no 'unsafe-inline'). */
App.ready(function () {
  var out = document.getElementById("out");
  var TYPES = {NONE: "Not personal data", UNCLASSIFIED: "Unclassified (masked by default)", FREE_TEXT: "Free text",
    DATE: "Date about the person", DATE_OF_BIRTH: "Date of birth", ZIP_CODE: "ZIP code", MEMBER_ID: "Member ID",
    PERSON: "Person name", ADDRESS: "Address", PHONE: "Phone", EMAIL: "Email", US_SSN: "SSN", IDENTIFIER: "Identifier",
    CLAIM_NUMBER: "Claim number", CREDIT_CARD: "Card number", NPI: "Provider NPI"};
  function method(m) {
    if (m === "header") return "column name";
    if (m === "header+values") return "column name and values";
    if (m === "values") return "values";
    if (m === "correction") return "analyst correction";
    if (m === "default") return "default (nothing positive found)";
    if (m.indexOf("values: ") === 0) return "values look like " + m.slice(8).replace(/_/g, " ");
    return m;
  }
  App.filePicker(document.getElementById("file"), ["masked"], async function (id) {
    out.innerHTML = "<p class='muted'>Loading…</p>";
    var res = await App.api("/files/" + encodeURIComponent(id) + "/privacy-report");
    if (!res.ok) return App.err(out, res);
    var r = res.body.report, cols = r.columns, masked = cols.filter(function (c) { return c.masked; }).length;
    var h = "<div class='grid'>" +
      "<div class='metric'><div class='v'>" + r.rows.toLocaleString() + "</div><div class='k'>rows</div></div>" +
      "<div class='metric'><div class='v'>" + masked + " of " + cols.length + "</div><div class='k'>columns masked</div></div>" +
      "<div class='metric'><div class='v'>" + Math.round(r.masking_ms) + " ms</div><div class='k'>masking time (" + r.ms_per_1000_rows + " ms per 1,000 rows)</div></div></div>";
    h += "<h2>Columns</h2><div class='scroll'><table><thead><tr><th>Column</th><th>Type</th><th>Masked</th><th>Decided by</th><th>Confidence</th><th>What happens to the values</th></tr></thead><tbody>";
    cols.forEach(function (c) {
      var pct = Math.round((c.confidence || 0) * 100);
      h += "<tr><td><code>" + App.esc(c.header) + "</code></td><td>" + App.esc(TYPES[c.type] || c.type.replace(/_/g, " ").toLowerCase()) + "</td><td>" +
        (c.masked ? "<span class='badge ok'>Masked</span>" : "<span class='badge'>Kept</span>") + "</td><td>" + App.esc(method(c.method)) +
        "</td><td><span class='bar-meter' data-w='" + pct * 0.5 + "'></span>" + pct + "%</td><td class='muted'>" + App.esc(c.reason) + "</td></tr>";
    });
    out.innerHTML = h + "</tbody></table></div><p><a class='button' href='/ui/mapping?file=" + encodeURIComponent(id) + "'>Next: map columns →</a></p>";
  });
});
