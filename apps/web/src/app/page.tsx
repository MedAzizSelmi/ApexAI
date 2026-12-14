import { Suspense } from "react";

type Check = { status: string; latency_ms?: number; error?: string };
type Readiness = { status: string; checks: Record<string, Check> };

async function getReadiness(): Promise<Readiness | null> {
  const base = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
  try {
    const res = await fetch(`${base}/api/v1/health/ready`, { cache: "no-store" });
    return (await res.json()) as Readiness;
  } catch {
    return null;
  }
}

async function SystemStatus() {
  const data = await getReadiness();

  if (data === null) {
    return <p className="text-red-600">API unreachable</p>;
  }

  return (
    <ul className="space-y-1">
      <li>
        Overall: <strong>{data.status}</strong>
      </li>
      {Object.entries(data.checks).map(([name, check]) => (
        <li key={name}>
          {name}:{" "}
          <strong className={check.status === "ok" ? "text-green-600" : "text-red-600"}>
            {check.status}
          </strong>
          {check.latency_ms !== undefined && ` (${check.latency_ms} ms)`}
        </li>
      ))}
    </ul>
  );
}

export default function Home() {
  return (
    <main className="mx-auto max-w-xl space-y-6 p-10">
      <div>
        <h1 className="text-3xl font-bold">Apex AI</h1>
        <p className="text-muted-foreground">The Intelligence Behind Formula 1</p>
      </div>

      <section className="rounded-lg border p-4">
        <h2 className="mb-2 font-semibold">System status</h2>
        <Suspense fallback={<p className="text-muted-foreground">Checking services…</p>}>
          <SystemStatus />
        </Suspense>
      </section>
    </main>
  );
}
