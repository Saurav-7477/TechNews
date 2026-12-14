import { useEffect, useState } from "react";

// Phase 0 placeholder: shows whether the stack is up. Real pages arrive in Phase 2.
type Health = {
  status: "ok" | "degraded" | "down";
  version: string;
  database: boolean;
  postgres_version: string | null;
  pgvector_version: string | null;
  queue_ready: boolean;
  migration: string | null;
};

export function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/health")
      .then((r) => r.json() as Promise<Health>)
      .then(setHealth)
      .catch((e: unknown) => setError(String(e)));
  }, []);

  const rows: [string, string][] = health
    ? [
        ["Status", health.status],
        ["API version", health.version],
        ["PostgreSQL", health.postgres_version ?? "unreachable"],
        ["pgvector", health.pgvector_version ?? "not installed"],
        ["Job queue", health.queue_ready ? "ready" : "not created"],
        ["Migration", health.migration ?? "none"],
      ]
    : [];

  return (
    <main style={{ fontFamily: "system-ui, sans-serif", maxWidth: 560, margin: "4rem auto" }}>
      <h1>ArXiv Intelligence Hub</h1>
      {error && <p>API unreachable: {error}</p>}
      {!health && !error && <p>Checking the stack…</p>}
      {health && (
        <table>
          <tbody>
            {rows.map(([k, v]) => (
              <tr key={k}>
                <th style={{ textAlign: "left", paddingRight: "2rem" }}>{k}</th>
                <td>{v}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
