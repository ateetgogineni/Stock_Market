"use client";

import { useCallback, useEffect, useState } from "react";
import { formatDate, formatDateTime } from "@/lib/format";
import { paperApi, type PaperList, type PaperPosition } from "@/lib/options";
import { KpiTile, Pill } from "../viz";

const rupees = (v: number | null | undefined) =>
  v == null ? "—" : `${v < 0 ? "-" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
const pnlClass = (v: number | null | undefined) => (v == null ? "" : v > 0 ? "text-pos" : v < 0 ? "text-neg" : "");

export default function PaperTrading() {
  const [data, setData] = useState<PaperList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (mark: boolean) => {
    setBusy(true);
    try {
      setData(await paperApi.list(mark));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    let live = true;
    paperApi.list(false).then((r) => { if (live) setData(r); }).catch((e) => { if (live) setError((e as Error).message); });
    return () => { live = false; };
  }, []);

  async function close(id: string) {
    setBusy(true);
    try {
      await paperApi.close(id);
      await load(true);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  const s = data?.summary;
  const winRate = s && s.closed_count ? Math.round((s.wins / s.closed_count) * 100) : null;
  return (
    <div className="mx-auto max-w-5xl space-y-5 px-4 py-6">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-black">Paper trading</h1>
        <Pill tone="cyan">Simulated · no orders sent</Pill>
        <button onClick={() => load(true)} disabled={busy} className="ml-auto rounded-full border border-cyan/50 px-3 py-1 text-xs font-bold text-cyan hover:bg-cyan-bg disabled:opacity-40">
          {busy ? "Working…" : "Refresh marks"}
        </button>
      </div>
      {error && <div className="rounded-xl border border-neg/40 bg-neg-bg px-3 py-2 text-sm text-neg">{error}</div>}
      {s && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <KpiTile label="Open" tone="cyan" value={String(s.open_count)} sub="positions" />
          <KpiTile label="Unrealised" tone={s.unrealised_pnl == null ? "neutral" : s.unrealised_pnl >= 0 ? "pos" : "neg"} value={s.unrealised_pnl == null ? "—" : rupees(s.unrealised_pnl)} sub={s.unrealised_pnl == null ? "press Refresh marks" : "at exit prices"} />
          <KpiTile label="Realised" tone={s.realised_pnl >= 0 ? "pos" : "neg"} value={rupees(s.realised_pnl)} sub={`${s.closed_count} closed`} />
          <KpiTile label="Win rate" tone="purple" value={winRate == null ? "—" : `${winRate}%`} sub={s.closed_count < 20 ? "too few trades to judge" : "closed trades"} />
        </div>
      )}
      {data && data.positions.length === 0 && (
        <p className="panel rounded-2xl p-6 text-center text-sm text-muted">
          No paper positions yet. Open the Options lab, pick a strategy, and press “Paper trade this”.
        </p>
      )}
      <div className="space-y-3">
        {data?.positions.map((p) => <Row key={p.id} p={p} onClose={close} busy={busy} />)}
      </div>
      {data && <p className="text-center text-[11px] text-faint">{data.disclosure}</p>}
    </div>
  );
}

function Row({ p, onClose, busy }: { p: PaperPosition; onClose: (id: string) => void; busy: boolean }) {
  const pnl = p.status === "closed" ? p.pnl : p.mark?.markable ? p.mark.pnl : null;
  return (
    <section className="panel rounded-2xl p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-black">{p.symbol}</span>
        <span className="text-sm text-muted">{p.template.replaceAll("_", " ")} · {formatDate(p.expiry)} · {p.lots} lot{p.lots > 1 ? "s" : ""} × {p.lot_size}</span>
        <Pill tone={p.status === "open" ? "cyan" : "neutral"}>{p.status}</Pill>
        {p.data_type === "synthetic" && <Pill tone="warn" title="Entered on synthetic prices">Synthetic</Pill>}
        <span className={`ml-auto text-lg font-black tabular ${pnlClass(pnl)}`}>{rupees(pnl)}</span>
        {p.status === "open" && (
          <button onClick={() => onClose(p.id)} disabled={busy} className="rounded-full border border-neg/50 px-3 py-1 text-xs font-bold text-neg hover:bg-neg-bg disabled:opacity-40">
            Close at bid/ask
          </button>
        )}
      </div>
      <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
        {p.legs.map((l, i) => (
          <span key={i} className="rounded-lg border border-line bg-panel-2/60 px-2 py-1">
            <span className={l.side === "buy" ? "text-pos" : "text-neg"}>{l.side.toUpperCase()}</span> {l.strike} {l.type} @ {l.entry_fill}
          </span>
        ))}
        <span className="px-1 py-1 text-faint">
          {p.entry_net >= 0 ? "credit" : "debit"} {rupees(Math.abs(p.entry_net))} · max loss {p.max_loss == null ? "unlimited" : rupees(Math.abs(p.max_loss))} · opened {formatDateTime(p.opened_at)}
          {p.mark && !p.mark.markable ? ` · ${p.mark.reason}` : ""}
        </span>
      </div>
    </section>
  );
}
