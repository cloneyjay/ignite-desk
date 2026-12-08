import { useAgentStatus, useAgentToggle } from "../hooks/useAgent";
import { useAccount, useHealth } from "../hooks/useApi";
import { Badge, Button, Panel, ProgressBar } from "./ui";

export default function AgentPanel() {
  const status = useAgentStatus();
  const health = useHealth();
  const toggle = useAgentToggle();

  const enabled = status.data?.enabled ?? false;
  const nextCycle = status.data?.next_cycle
    ? new Date(status.data.next_cycle).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : "—";

  const decisions = status.data?.decisions_today ?? 0;
  const positions = status.data?.positions_open ?? 0;
  const dailyPnl = status.data?.daily_pnl;
  const dailyLossLimit = status.data?.daily_loss_limit ?? 0;
  const lossLimitUsd = status.data?.daily_loss_limit_usd ?? 0;
  const lossBlocked = status.data?.daily_loss_blocked ?? false;
  const pnlValue = dailyPnl ?? 0;
  const pnlDisplay = dailyPnl !== null && dailyPnl !== undefined ? dailyPnl.toFixed(2) : "—";
  const pnlTone = dailyPnl !== null && dailyPnl !== undefined ? (dailyPnl >= 0 ? "long" : "short") : "neutral";

  const account = useAccount();
  const isConnected = health.data?.terminal?.connected ?? false;
  // The broker reports the account type; never guess it from the server name.
  const accountType = account.data?.account.type ?? "";
  const isDemo = accountType === "demo";
  const modeLabel = accountType ? accountType.charAt(0).toUpperCase() + accountType.slice(1) : "Unknown";
  // What decides whether orders go out: shadow sends nothing.
  const executionMode = status.data?.execution_mode ?? "—";

  let statusText = "Off";
  let statusTone: "long" | "short" | "warn" | "neutral" = "neutral";

  if (status.isLoading) {
    statusText = "Loading";
    statusTone = "neutral";
  } else if (enabled) {
    if (health.data?.kill_switch) {
      // Cycles run but every one is blocked: say so, not "running".
      statusText = "Halted · kill switch";
      statusTone = "warn";
    } else if (isConnected) {
      statusText = `Running · ${executionMode}`;
      statusTone = "long";
    } else {
      statusText = "Error";
      statusTone = "short";
    }
  }

  return (
    <Panel
      title="Agent"
      subtitle={`${modeLabel} account · loop control`}
      actions={<Badge tone={statusTone} dot>{statusText}</Badge>}
      bodyClassName="p-3 space-y-3"
    >
      <div className="grid grid-cols-2 gap-2">
        <MetricTile label="Next cycle" value={nextCycle} />
        <MetricTile label="Decisions today" value={decisions.toString()} />
        <MetricTile label="Positions" value={positions.toString()} />
        <MetricTile label="P&L" value={pnlDisplay} tone={pnlTone} />
      </div>

      {Object.entries(status.data?.plans ?? {}).map(([symbol, p]) => (
        <div key={symbol} className="border border-line/60 px-2.5 py-2">
          <p className="text-[9px] font-semibold uppercase tracking-[0.08em] text-text-muted">
            Day plan · {symbol}
          </p>
          <p className="mt-1 text-[11px] leading-snug text-fog">{p.text}</p>
        </div>
      ))}

      {Object.entries(status.data?.watches ?? {}).map(([symbol, w]) => (
        <p key={symbol} className="font-mono text-[10.5px] text-fog">
          Watching {symbol}
          {w.above !== null ? ` above ${w.above}` : ""}
          {w.below !== null ? ` below ${w.below}` : ""}
          {w.note ? ` · ${w.note}` : ""}
        </p>
      ))}

      <Button
        variant={enabled ? "danger-outline" : "primary"}
        onClick={() => {
          if (enabled && !isDemo) {
            if (!window.confirm("Disable agent on LIVE account? Open positions stay open.")) return;
          } else if (enabled) {
            if (!window.confirm("Disable agent? Open positions stay open.")) return;
          }
          toggle.mutate(!enabled);
        }}
        disabled={toggle.isPending}
        className="w-full"
      >
        {toggle.isPending ? "Working…" : enabled ? "Disable agent" : "Enable agent"}
      </Button>

      <div className="space-y-1.5 border-t border-line/40 pt-2.5">
        <div className="flex items-center justify-between">
          <span className="text-[9.5px] font-semibold uppercase tracking-[0.08em] text-text-muted">
            Daily loss limit
          </span>
          <span className="font-mono text-[10px] tabular-nums text-fog">
            {lossBlocked
              ? "reached · entries blocked"
              : `${(dailyLossLimit * 100).toFixed(0)}% · $${lossLimitUsd.toFixed(2)}`}
          </span>
        </div>
        {/* Share of today's loss limit used; gains use none of it. */}
        <ProgressBar pct={lossLimitUsd > 0 ? (-Math.min(0, pnlValue) / lossLimitUsd) * 100 : 0} />
      </div>
    </Panel>
  );
}

function MetricTile({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: string;
  tone?: "neutral" | "long" | "short";
}) {
  const toneClass = tone === "long" ? "text-long" : tone === "short" ? "text-short" : "text-paper";
  return (
    <div className="border border-line/60 px-2.5 py-2">
      <p className="text-[9px] font-semibold uppercase tracking-[0.08em] text-text-muted">{label}</p>
      <p className={`mt-1.5 font-mono text-[17px] font-medium leading-none tabular-nums ${toneClass}`}>
        {value}
      </p>
    </div>
  );
}
