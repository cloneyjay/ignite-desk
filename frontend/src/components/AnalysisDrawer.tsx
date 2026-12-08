import { useEffect, useState } from "react";

import { useDraft } from "../hooks/useApi";
import type { Analysis, DeskDecision, Draft, Job } from "../lib/types";
import { dateTime, money, number, percent, price } from "../lib/format";
import { Badge, Button, EmptyState, ProgressBar, Row, Spinner } from "./ui";
import { AlertIcon, BoltIcon, CheckIcon, RefreshIcon, XIcon, BrainIcon, ChevronLeftIcon, ChevronRightIcon } from "./icons";

function actionTone(action: string | undefined): "long" | "short" | "neutral" {
  if (action === "LONG") return "long";
  if (action === "SHORT") return "short";
  return "neutral";
}

function edgeTone(edgeAtr: number): "long" | "short" | "neutral" {
  return edgeAtr > 0 ? "long" : edgeAtr < 0 ? "short" : "neutral";
}

export default function AnalysisDrawer({
  analysis,
  job,
  onClose,
  onExecute,
  onReanalyse,
  analysing,
}: {
  analysis: Analysis | null;
  job: Job | null;
  onClose: () => void;
  onExecute: (draftId: string) => void;
  onReanalyse: () => void;
  analysing: boolean;
}) {
  const draft: Draft | null = analysis?.draft ?? null;
  const live = useDraft(draft?.id ?? null, Boolean(draft));
  const active = live.data?.draft ?? draft;
  const [now, setNow] = useState(() => Date.now());
  const [isRetracted, setIsRetracted] = useState(() =>
    typeof window !== "undefined" && localStorage.getItem("drawerRetracted") === "true"
  );

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    localStorage.setItem("drawerRetracted", isRetracted.toString());
  }, [isRetracted]);

  const remaining = active
    ? Math.max(0, Math.floor((new Date(active.expires_at).getTime() - now) / 1000))
    : 0;
  const running = job?.status === "running" || job?.status === "queued";
  const executable = Boolean(active?.executable && remaining > 0 && !active?.blocked);

  const drawerWidth = isRetracted ? 60 : 540;

  return (
    <aside
      className={`fixed right-0 top-[var(--header-h)] z-50 flex h-[calc(100vh-var(--header-h))] max-w-full animate-slide-in flex-col border-l border-line-strong bg-ink-900/95 shadow-drawer backdrop-blur transition-all duration-200 ease-out ${
        isRetracted ? "w-[60px]" : "w-[560px]"
      }`}
      style={{ width: drawerWidth }}
    >
      {/* Retract handle — always visible on the left edge */}
      <button
        onClick={() => setIsRetracted(!isRetracted)}
        className="absolute -left-8 top-1/2 z-10 flex h-8 w-8 -translate-y-1/2 items-center justify-center border border-line bg-ink-900/95 shadow-lg backdrop-blur transition-transform duration-200 hover:bg-ink-800"
        aria-label={isRetracted ? "Expand analysis drawer" : "Retract analysis drawer"}
      >
        {isRetracted ? (
          <ChevronRightIcon className="h-4 w-4 text-gold-500" />
        ) : (
          <ChevronLeftIcon className="h-4 w-4 text-fog" />
        )}
      </button>

      <div
        className={`flex-1 overflow-y-auto transition-opacity duration-200 ${
          isRetracted ? "pointer-events-none opacity-0" : "opacity-100"
        }`}
      >
        <header className="flex items-start justify-between gap-3 border-b border-line/70 px-5 py-4">
          <div className="min-w-0">
            <div className="eyebrow flex items-center gap-2">
              <BoltIcon className="h-3.5 w-3.5 text-gold-500" />
              Desk decision
            </div>
            <div className="mt-1 flex items-center gap-2">
              <h2 className="truncate text-[15px] font-semibold leading-none text-paper">
                {analysis ? `${analysis.symbol} · ${analysis.timeframe}` : "Analysis"}
              </h2>
              {analysis?.decision?.model ? <Badge tone="gold">{analysis.decision.model}</Badge> : null}
            </div>
            <p className="mt-1.5 text-[11px] leading-snug text-fog">
              {analysis
                ? `last closed bar ${dateTime(analysis.last_bar_time)} · ${analysis.samples} paths · horizon ${analysis.horizon}`
                : "Kronos measures, the agent decides, you confirm."}
            </p>
          </div>
          <button
            onClick={onClose}
            className="flex h-7 w-7 shrink-0 items-center justify-center border border-line/60 text-fog transition-colors hover:border-line-strong hover:text-paper"
            aria-label="Close analysis"
          >
            <XIcon className="h-3.5 w-3.5" />
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {running ? (
            <RunningPanel job={job as Job} />
          ) : !analysis ? (
            <EmptyState
              title="No decision for this bar"
              message="Pick a timeframe and press Analyse. Kronos measures the last closed bar, then the agent decides."
            />
          ) : (
            <div className="space-y-5">
              <DecisionPanel decision={analysis.decision} onReanalyse={onReanalyse} analysing={analysing} />

              {active ? (
                <DraftPanel
                  draft={active}
                  analysis={analysis}
                  remaining={remaining}
                  executable={executable}
                  onExecute={() => onExecute(active.id)}
                  onReanalyse={onReanalyse}
                  analysing={analysing}
                />
              ) : null}

              <section>
                <SectionTitle>Kronos forecast — evidence, not a verdict</SectionTitle>
                <div className="grid grid-cols-3 gap-2">
                  <Mini label="p up" value={percent(analysis.forecast.p_up)} tone={edgeTone(analysis.forecast.edge_atr)} />
                  <Mini
                    label="mean path"
                    value={`${analysis.forecast.edge >= 0 ? "+" : "−"}${number(Math.abs(analysis.forecast.edge), 2)}`}
                    hint="price change to the mean path end"
                  />
                  <Mini
                    label="edge"
                    value={`${number(analysis.forecast.edge_atr, 2)} ATR`}
                    tone={edgeTone(analysis.forecast.edge_atr)}
                  />
                  <Mini label="dispersion" value={number(analysis.forecast.dispersion, 2)} />
                  <Mini label="ATR" value={number(analysis.features.atr, 2)} />
                  <Mini label="spread" value={`${number(analysis.features.spread_points, 0)} pts`} />
                </div>
                {analysis.forecast.notes.length ? (
                  <ul className="mt-2 space-y-1">
                    {analysis.forecast.notes.map((note) => (
                      <li key={note} className="border-l-2 border-l-line bg-ink-950/40 px-3 py-1.5 text-[11.5px] text-paper/75">
                        {note}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </section>

              <footer className="space-y-1 border-t border-line/60 pt-3">
                <Row label="Forecast model" value={analysis.model_id} />
                <Row label="Inference" value={`${number(analysis.infer_s, 2)} s`} />
                {analysis.decision ? (
                  <Row
                    label="Decided by"
                    value={`${analysis.decision.provider ?? "?"} · ${analysis.decision.model ?? "?"}`}
                  />
                ) : null}
                <Row label="Measured" value={dateTime(analysis.created_at)} />
                <div className="pt-2 text-[10.5px] leading-relaxed text-fog/70">
                  The agent decided here with read and draft tools only: it cannot send an
                  order from the dashboard. You confirm, and every desk guard re-checks at send time.
                </div>
              </footer>
            </div>
          )}
        </div>
      </div>

      {/* Retracted view - icon strip */}
      {isRetracted && (
        <div className="flex flex-col items-center justify-center h-full gap-4 pt-4 pb-4">
          <div className="relative group">
            <BoltIcon className="h-5 w-5 text-gold-400" />
            <span className="absolute left-full top-1/2 ml-2 -translate-y-1/2 whitespace-nowrap border border-line bg-ink-900 px-2 py-1 font-mono text-[9px] uppercase tracking-[0.08em] text-fog opacity-0 invisible transition-all group-hover:visible group-hover:opacity-100">
              Analysis
            </span>
          </div>
          <div className="relative group">
            <BrainIcon className="h-5 w-5 text-gold-400" />
            <span className="absolute left-full top-1/2 ml-2 -translate-y-1/2 whitespace-nowrap border border-line bg-ink-900 px-2 py-1 font-mono text-[9px] uppercase tracking-[0.08em] text-fog opacity-0 invisible transition-all group-hover:visible group-hover:opacity-100">
              Decision
            </span>
          </div>
          <div className="relative group">
            <div className="relative group">
              <svg className="h-5 w-5 text-long" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M12 5v14M19 12H5" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </div>
            <span className="absolute left-full top-1/2 ml-2 -translate-y-1/2 whitespace-nowrap border border-line bg-ink-900 px-2 py-1 font-mono text-[9px] uppercase tracking-[0.08em] text-fog opacity-0 invisible transition-all group-hover:visible group-hover:opacity-100">
              Execute
            </span>
          </div>
          <div className="relative group">
            <svg className="h-5 w-5 text-short" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M6 6l12 12M18 6l-12 12" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            <span className="absolute left-full top-1/2 ml-2 -translate-y-1/2 whitespace-nowrap border border-line bg-ink-900 px-2 py-1 font-mono text-[9px] uppercase tracking-[0.08em] text-fog opacity-0 invisible transition-all group-hover:visible group-hover:opacity-100">
              Close
            </span>
          </div>
        </div>
      )}
    </aside>
  );
}

function DecisionPanel({
  decision,
  onReanalyse,
  analysing,
}: {
  decision: DeskDecision | null;
  onReanalyse: () => void;
  analysing: boolean;
}) {
  if (!decision) {
    return (
      <EmptyState
        title="No decision yet"
        message="Kronos measured this bar, but the agent has not decided on it. Ask it again."
        action={
          <Button variant="secondary" onClick={onReanalyse} loading={analysing}>
            <RefreshIcon className="h-3.5 w-3.5" /> Re-analyse
          </Button>
        }
      />
    );
  }
  const tone = actionTone(decision.action);
  const proposed = decision.status?.startsWith("proposed");
  return (
    <section className="space-y-3">
      <div
        className={`flex items-center justify-between border border-l-2 px-4 py-3.5 ${
          tone === "long"
            ? "border-long/30 border-l-long bg-long/[0.06]"
            : tone === "short"
            ? "border-short/30 border-l-short bg-short/[0.06]"
            : "border-line border-l-line bg-ink-950/50"
        }`}
      >
        <div>
          <div className="text-micro font-semibold uppercase tracking-[0.14em] text-text-muted">
            The agent's decision
          </div>
          <div
            className={`mt-1 font-mono text-[24px] font-bold leading-none ${
              tone === "long" ? "text-long" : tone === "short" ? "text-short" : "text-paper/70"
            }`}
          >
            {decision.action.replace(/_/g, " ")}
          </div>
        </div>
        <div className="text-right">
          <div className="text-micro font-semibold uppercase tracking-[0.14em] text-text-muted">
            Conviction
          </div>
          <div className="mt-1 font-mono text-[18px] tabular-nums text-paper">
            {decision.conviction == null ? "—" : percent(decision.conviction, 0)}
          </div>
        </div>
      </div>

      {decision.thesis ? (
        <p className="whitespace-pre-wrap text-[12px] leading-relaxed text-paper/90">{decision.thesis}</p>
      ) : null}

      {decision.status && !decision.executed ? (
        <div
          className={`flex items-start gap-2 border border-l-2 px-3 py-2 text-[11.5px] ${
            proposed
              ? "border-gold-500/25 border-l-gold-500 bg-gold-500/[0.05] text-gold-300"
              : "border-warn/30 border-l-warn bg-warn/[0.05] text-warn"
          }`}
        >
          {proposed ? <CheckIcon className="mt-0.5 h-3 w-3 shrink-0" /> : <AlertIcon className="mt-0.5 h-3 w-3 shrink-0" />}
          <span>{proposed ? "Proposed: confirm the draft below to send it." : decision.status}</span>
        </div>
      ) : null}

      <List title="Evidence" items={decision.evidence} />
      <List title="Invalidate if" items={decision.invalidate_if} />
      {decision.plan ? (
        <div>
          <SectionTitle>Day plan</SectionTitle>
          <p className="text-[11.5px] leading-relaxed text-paper/80">{decision.plan}</p>
        </div>
      ) : null}
      {decision.watch && (decision.watch.above != null || decision.watch.below != null) ? (
        <Row
          label="Watch"
          value={[
            decision.watch.above != null ? `above ${price(decision.watch.above)}` : null,
            decision.watch.below != null ? `below ${price(decision.watch.below)}` : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        />
      ) : null}
      <Row label="Decided" value={`${dateTime(decision.created_at)} · ${decision.source ?? "?"}`} />
    </section>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <div>
      <SectionTitle>{title}</SectionTitle>
      <ul className="space-y-1">
        {items.map((item) => (
          <li key={item} className="border-l-2 border-l-line bg-ink-950/40 px-3 py-1.5 text-[11.5px] text-paper/80">
            {item}
          </li>
        ))}
      </ul>
    </div>
  );
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return (
    <h3 className="mb-2 text-micro font-semibold uppercase tracking-[0.14em] text-text-muted">
      {children}
    </h3>
  );
}

function Mini({
  label,
  value,
  tone = "neutral",
  hint,
}: {
  label: string;
  value: string;
  tone?: "neutral" | "long" | "short";
  hint?: string;
}) {
  const color =
    tone === "long" ? "text-long" : tone === "short" ? "text-short" : "text-paper";
  return (
    <div className="border border-line/60 border-l-2 border-l-line bg-ink-950/50 px-3 py-2" title={hint}>
      <div className="text-micro uppercase tracking-[0.1em] text-text-faint">{label}</div>
      <div className={`mt-1 font-mono text-[13px] tabular-nums ${color}`}>{value}</div>
    </div>
  );
}

function RunningPanel({ job }: { job: Job }) {
  return (
    <div className="space-y-4">
      <div className="border border-gold-500/25 border-l-2 border-l-gold-500 bg-gold-500/[0.05] px-4 py-4">
        <div className="mb-2 flex items-center justify-between">
          <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-[0.06em] text-gold-300">
            <Spinner className="h-3.5 w-3.5" />
            {job.symbol} · {job.timeframe}
          </div>
          <span className="font-mono text-[12px] text-gold-300">{job.pct}%</span>
        </div>
        <ProgressBar pct={job.pct} />
        <div className="mt-2 text-[11.5px] text-fog">{job.message}</div>
      </div>

      <div className="space-y-1.5">
        {job.progress.map((step, index) => (
          <div
            key={`${step.step}-${index}`}
            className="flex items-center justify-between border-l-2 border-l-line bg-ink-950/40 px-3 py-1.5 font-mono text-[10.5px]"
          >
            <span className="text-fog">{step.step}</span>
            <span className="text-paper/70">{step.message}</span>
            <span className="text-fog/60">{step.pct}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function DraftPanel({
  draft,
  analysis,
  remaining,
  executable,
  onExecute,
  onReanalyse,
  analysing,
}: {
  draft: Draft;
  analysis: Analysis;
  remaining: number;
  executable: boolean;
  onExecute: () => void;
  onReanalyse: () => void;
  analysing: boolean;
}) {
  const atr = analysis.features.atr || 1;
  const checks = draft.checks ?? [];
  const failures = checks.filter((check) => !check.ok);

  return (
    <section>
      <div className="mb-2 flex items-center justify-between">
        <SectionTitle>The agent's draft</SectionTitle>
        <span
          className={`font-mono text-[11px] ${
            remaining <= 0 ? "text-short" : remaining < 20 ? "text-warn" : "text-fog"
          }`}
        >
          {remaining > 0 ? `expires in ${remaining}s` : "expired"}
        </span>
      </div>

      <div className="border border-line/70 bg-ink-950/50 p-4">
        <div className="mb-3 flex items-center justify-between">
          <Badge tone={draft.side === "long" ? "long" : "short"} dot>
            {draft.side} {draft.lots} lots
          </Badge>
          <span className="text-[11px] text-fog">
            R:R <b className="font-mono text-paper/80">{number(draft.rr, 2)}</b>
          </span>
        </div>

        <div className="grid grid-cols-2 gap-x-6">
          <Row label="Entry" value={price(draft.reference_price)} />
          <Row label="Risk" value={money(draft.risk_usd)} />
          {/* A blocked draft has no levels (0): show a dash, not a distance to zero. */}
          <Row label="Stop loss" value={draft.sl ? `${price(draft.sl)} · ${number(Math.abs(draft.reference_price - draft.sl) / atr, 2)} ATR` : "—"} tone="short" />
          <Row label="Take profit" value={draft.tp ? `${price(draft.tp)} · ${number(Math.abs(draft.tp - draft.reference_price) / atr, 2)} ATR` : "—"} tone="long" />
          <Row label="Risk %" value={percent(draft.risk_pct)} />
          <Row label="Margin" value={money(draft.margin)} />
          <Row label="Worst case" value={money(draft.worst_case_usd)} tone="short" />
          <Row label="State" value={draft.state} />
        </div>

        {draft.blocked ? (
          <div className="mt-3 flex items-start gap-2 border border-short/30 border-l-2 border-l-short bg-short/[0.06] px-3 py-2.5 text-[11.5px] text-short">
            <AlertIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span>{draft.block_reason ?? "This draft is blocked."}</span>
          </div>
        ) : null}

        {!draft.blocked && checks.length > 0 ? (
          <div className="mt-3 space-y-1">
            {checks.map((check) => (
              <div
                key={check.code}
                className={`flex items-start gap-2 text-[11.5px] ${
                  check.ok ? "text-fog" : "text-short"
                }`}
              >
                {check.ok ? (
                  <CheckIcon className="mt-0.5 h-3 w-3 shrink-0 text-long" />
                ) : (
                  <AlertIcon className="mt-0.5 h-3 w-3 shrink-0" />
                )}
                <span className="text-paper/70">{check.message}</span>
              </div>
            ))}
          </div>
        ) : null}

        <div className="mt-4 flex items-center gap-2">
          <Button
            variant={draft.side === "long" ? "long" : "short"}
            onClick={onExecute}
            disabled={!executable}
            className="flex-1"
          >
            Execute {draft.side === "long" ? "buy" : "sell"}
          </Button>
          <Button variant="secondary" onClick={onReanalyse} loading={analysing}>
            <RefreshIcon className="h-3.5 w-3.5" />
            Re-analyse
          </Button>
        </div>
        {!executable && !draft.blocked ? (
          <div className="mt-2 text-[11px] leading-snug text-short">
            {remaining <= 0
              ? "The draft expired. Re-analyse: the agent decides again on the live market."
              : failures.length
              ? `Blocked by: ${failures.map((check) => check.code.replace(/_/g, " ")).join(", ")}.`
              : "Not executable right now."}
          </div>
        ) : null}
      </div>
    </section>
  );
}