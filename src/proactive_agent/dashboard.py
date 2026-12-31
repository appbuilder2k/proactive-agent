"""Built-in zero-dependency Webapp Dashboard served at GET /dashboard."""

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>proactive-layer · LLM Gateway & Proactive Dashboard</title>
  <style>
    :root {
      --bg: #0b0f17;
      --card: #131a26;
      --border: #232d3f;
      --text: #e6edf7;
      --muted: #8b9bb4;
      --accent: #38bdf8;
      --green: #34d399;
      --red: #f87171;
      --amber: #fbbf24;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 24px;
      line-height: 1.5;
    }
    .header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 24px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 16px;
    }
    .header h1 { font-size: 20px; font-weight: 600; }
    .badge {
      background: rgba(52, 211, 153, 0.12);
      color: var(--green);
      border: 1px solid rgba(52, 211, 153, 0.3);
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 14px;
      margin-bottom: 24px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
    }
    .card .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }
    .card .value { font-size: 28px; font-weight: 700; margin-top: 6px; }
    .accent { color: var(--accent); }
    .green { color: var(--green); }
    .red { color: var(--red); }
    .amber { color: var(--amber); }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }
    th, td {
      text-align: left;
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
    }
    th { color: var(--muted); font-weight: 500; font-size: 12px; text-transform: uppercase; }
    .pill {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 6px;
      font-size: 11px;
      font-weight: 600;
      background: rgba(56, 189, 248, 0.14);
      color: var(--accent);
    }
    .pill.blocked { background: rgba(248, 113, 113, 0.14); color: var(--red); }
    .pill.cache { background: rgba(52, 211, 153, 0.14); color: var(--green); }
    .pill.pii { background: rgba(251, 191, 36, 0.14); color: var(--amber); }
  </style>
</head>
<body>
  <div class="header">
    <div>
      <h1>proactive-layer · LLM API Gateway & Proactive Engine</h1>
      <div style="color: var(--muted); font-size: 13px;">Real-time observability, token savings &amp; security guardrails</div>
    </div>
    <span class="badge">LIVE · Auto-refresh 2s</span>
  </div>

  <div class="grid">
    <div class="card"><div class="label">Total Requests</div><div class="value" id="m-total">0</div></div>
    <div class="card"><div class="label">Blocked (Saved)</div><div class="value red" id="m-blocked">0</div></div>
    <div class="card"><div class="label">Cache Hits</div><div class="value green" id="m-cache">0</div></div>
    <div class="card"><div class="label">Est. Tokens Saved</div><div class="value accent" id="m-tokens">0</div></div>
    <div class="card"><div class="label">PII Redactions</div><div class="value amber" id="m-pii">0</div></div>
    <div class="card"><div class="label">Proactive Nudges</div><div class="value accent" id="m-proactive">0</div></div>
    <div class="card"><div class="label">Active Sessions</div><div class="value" id="m-sessions">0</div></div>
  </div>

  <div class="card">
    <div style="font-weight: 600; margin-bottom: 12px;">Recent Gateway &amp; Proactive Activity</div>
    <table>
      <thead>
        <tr><th>Time (UTC)</th><th>Session</th><th>Action</th><th>Detail</th><th>Latency</th></tr>
      </thead>
      <tbody id="audit-body">
        <tr><td colspan="5" style="color: var(--muted);">Waiting for traffic...</td></tr>
      </tbody>
    </table>
  </div>

  <script>
    function pillClass(action) {
      if (action.startsWith("blocked")) return "pill blocked";
      if (action === "cache_hit") return "pill cache";
      if (action === "pii_redacted") return "pill pii";
      return "pill";
    }
    async function refresh() {
      try {
        const data = await fetch("/api/metrics").then(r => r.json());
        document.getElementById("m-total").textContent = data.requests_total;
        document.getElementById("m-blocked").textContent = data.requests_blocked;
        document.getElementById("m-cache").textContent = data.cache_hits;
        document.getElementById("m-tokens").textContent = data.estimated_tokens_saved.toLocaleString();
        document.getElementById("m-pii").textContent = data.pii_redactions;
        document.getElementById("m-proactive").textContent = data.proactive_nudges;
        document.getElementById("m-sessions").textContent = data.active_sessions;

        const tbody = document.getElementById("audit-body");
        if (!data.recent_audit.length) return;
        tbody.innerHTML = data.recent_audit.slice(0, 25).map(row => `
          <tr>
            <td style="color: var(--muted);">${row.timestamp.slice(11, 19)}</td>
            <td>${row.session_id}</td>
            <td><span class="${pillClass(row.action)}">${row.action}</span></td>
            <td>${row.detail}</td>
            <td>${row.latency_ms ? row.latency_ms + " ms" : "-"}</td>
          </tr>
        `).join("");
      } catch (_) {}
    }
    refresh();
    setInterval(refresh, 2000);
  </script>
</body>
</html>
"""
