"use client";

import { useState } from "react";
import { debateApi, type Debate } from "@/lib/options";
import { Pill, type Tone } from "../viz";

const VERDICT_TONE: Record<string, Tone> = { PAPER_TRADE: "pos", WAIT: "warn", SKIP: "neg" };

export default function DebatePanel({ signalId }: { signalId: string }) {
  const [out, setOut] = useState<Debate | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run() {
    setBusy(true);
    try {
      setOut(await debateApi.run(signalId));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel rounded-2xl p-4">
      <div className="mb-3 flex items-center gap-2">
        <span className="h-4 w-1 rounded-full bg-purple" />
        <h2 className="text-sm font-bold uppercase tracking-wider">Agent debate</h2>
        <button onClick={run} disabled={busy} className="ml-auto rounded-full border border-purple/50 px-3 py-1 text-xs font-bold text-purple hover:bg-purple-bg disabled:opacity-40">
          {busy ? "Debating…" : out ? "Run again" : "Run bull vs bear"}
        </button>
      </div>
      {error && <p className="text-sm text-neg">{error}</p>}
      {out && out.status !== "ok" && <p className="text-sm text-muted">Debate {out.status}: {out.reason}</p>}
      {out?.status === "ok" && (
        <div className="space-y-3">
          <div className="grid gap-3 md:grid-cols-2">
            {([["Bull case", out.bull, "pos"], ["Bear case", out.bear, "neg"]] as const).map(([title, side, tone]) => (
              <div key={title} className="rounded-xl border border-line bg-panel-2/50 p-3">
                <Pill tone={tone}>{title}</Pill>
                <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-muted">{side.arguments.map((a, i) => <li key={i}>{a}</li>)}</ul>
                <p className="mt-2 text-[11px] text-faint">Weakest point: {side.weakest_point}</p>
                {side.removed.length > 0 && <p className="mt-1 text-[11px] text-warn">{side.removed.length} point(s) removed: quoted numbers not in the evidence.</p>}
              </div>
            ))}
          </div>
          <div className="rounded-xl border border-line bg-panel-2/50 p-3 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-bold uppercase tracking-wider">Risk manager</span>
              <Pill tone={VERDICT_TONE[out.risk_manager.verdict] ?? "neutral"}>{out.risk_manager.verdict.replace("_", " ")}</Pill>
              <span className="text-faint">Desk status: {out.desk_status}</span>
            </div>
            {out.risk_manager.overridden && <p className="mt-1 text-warn">Agents proposed {out.risk_manager.agent_verdict.replace("_", " ")}. {out.risk_manager.overridden}</p>}
            <p className="mt-2 text-muted">{out.risk_manager.summary}</p>
            {out.risk_manager.conditions.length > 0 && <p className="mt-1 text-muted"><b>Conditions:</b> {out.risk_manager.conditions.join(" · ")}</p>}
            {out.risk_manager.risks.length > 0 && <p className="mt-1 text-muted"><b>Risks:</b> {out.risk_manager.risks.join(" · ")}</p>}
          </div>
          <p className="text-[11px] text-faint">{out.note}</p>
        </div>
      )}
    </section>
  );
}
