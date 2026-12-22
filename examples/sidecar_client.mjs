/**
 * Example: Calling the `proactive-agent serve` HTTP sidecar from Node.js / TypeScript.
 *
 * 1. Start the sidecar:
 *      proactive-agent serve --port 8765
 * 2. Run this script:
 *      node examples/sidecar_client.mjs
 */

const BASE = "http://127.0.0.1:8765";

async function main() {
  // 1. Record a user event
  await fetch(`${BASE}/events`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: "web-user-1",
      kind: "viewed_pricing",
      payload: { plan: "pro" },
    }),
  });

  // 2. Ask the sidecar whether to act
  const res = await fetch(`${BASE}/sessions/web-user-1/evaluate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: "chat" }),
  });
  const decision = await res.json();
  console.log("Proactive decision:", decision);
}

main().catch(console.error);
