"use client";

import { type FormEvent, useState } from "react";
import { API_URL, type AlertsPayload, fetchJson } from "../lib/types";

type Props = {
  open: boolean;
  onClose: () => void;
  data: AlertsPayload | null;
  defaultExchange: string;
  defaultSymbol: string;
  onRefresh: () => Promise<void> | void;
};

export default function AlertsDrawer({
  open,
  onClose,
  data,
  defaultExchange,
  defaultSymbol,
  onRefresh,
}: Props) {
  const [filterCat, setFilterCat] = useState<string>("all");
  const [ruleEx, setRuleEx] = useState(defaultExchange || "NSE");
  const [ruleSym, setRuleSym] = useState(defaultSymbol || "NIFTY 50");
  const [condition, setCondition] = useState<"above" | "below">("above");
  const [targetPrice, setTargetPrice] = useState("");
  const [formErr, setFormErr] = useState("");

  if (!open) return null;

  const createRule = async (e: FormEvent) => {
    e.preventDefault();
    setFormErr("");
    if (!targetPrice.trim()) {
      setFormErr("Enter a target price.");
      return;
    }
    try {
      await fetchJson(`${API_URL}/api/alerts/rules`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          exchange: ruleEx.trim().toUpperCase(),
          tradingsymbol: ruleSym.trim().toUpperCase(),
          condition,
          target_price: targetPrice.trim(),
        }),
      });
      setTargetPrice("");
      await onRefresh();
    } catch (err) {
      setFormErr(err instanceof Error ? err.message : "Failed to add alert rule");
    }
  };

  const deleteRule = async (id: number) => {
    await fetchJson(`${API_URL}/api/alerts/rules/${id}`, { method: "DELETE" });
    await onRefresh();
  };

  const ackAlert = async (id: number) => {
    await fetchJson(`${API_URL}/api/alerts/${id}/ack`, { method: "POST" });
    await onRefresh();
  };

  const alerts = (data?.alerts ?? []).filter(
    (a) => filterCat === "all" || a.category === filterCat,
  );

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-sm">
      <aside className="flex h-full w-full max-w-md flex-col border-l border-white/[0.1] bg-[#070b14]/90 p-5 text-xs backdrop-blur-2xl">
        <div className="flex items-center justify-between border-b border-white/[0.08] pb-3">
          <div>
            <strong className="text-sm font-semibold tracking-wide text-white/95">
              In-App Alerts
            </strong>
            <div className="mt-0.5 text-[11px] text-white/50">
              IN_APP_ONLY · Price levels, setups, news & risk lockout
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="glass-btn px-3 py-1.5 text-xs"
          >
            Close
          </button>
        </div>

        <form onSubmit={createRule} className="glass-card mt-4 space-y-2.5 p-3">
          <div className="text-[11px] font-medium uppercase tracking-wider text-white/50">
            Add Price Alert
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <select
              value={ruleEx}
              onChange={(e) => setRuleEx(e.target.value)}
              className="glass-input px-2 py-1.5"
            >
              <option value="NSE" className="bg-[#0a101d]">NSE</option>
              <option value="BSE" className="bg-[#0a101d]">BSE</option>
            </select>
            <input
              value={ruleSym}
              onChange={(e) => setRuleSym(e.target.value)}
              placeholder="Symbol"
              className="glass-input px-2 py-1.5 uppercase"
            />
            <select
              value={condition}
              onChange={(e) => setCondition(e.target.value as "above" | "below")}
              className="glass-input px-2 py-1.5"
            >
              <option value="above" className="bg-[#0a101d]">Above (&gt;=)</option>
              <option value="below" className="bg-[#0a101d]">Below (&lt;=)</option>
            </select>
            <input
              value={targetPrice}
              onChange={(e) => setTargetPrice(e.target.value)}
              placeholder="Price"
              className="num glass-input px-2 py-1.5"
            />
          </div>
          <div className="flex items-center justify-between pt-0.5">
            <span className="text-down">{formErr}</span>
            <button type="submit" className="glass-btn px-3 py-1.5 font-medium">
              Add Price Rule
            </button>
          </div>
        </form>

        {(data?.rules ?? []).length > 0 ? (
          <div className="glass-card mt-3 max-h-28 space-y-1.5 overflow-y-auto p-3">
            <div className="text-[10px] font-medium uppercase tracking-wider text-white/50">
              Price Alert Rules
            </div>
            {(data?.rules ?? []).map((r) => (
              <div key={r.id} className="flex items-center justify-between gap-2 text-[11px]">
                <span className="num text-white/90">
                  {r.exchange}:{r.tradingsymbol} {r.condition} {r.target_price}
                </span>
                <div className="flex items-center gap-2">
                  <span className={r.active ? "text-amber-300" : "text-up"}>
                    {r.active ? "WATCHING" : "TRIGGERED"}
                  </span>
                  <button
                    type="button"
                    onClick={() => void deleteRule(r.id)}
                    className="text-white/45 transition-colors hover:text-down"
                  >
                    Remove
                  </button>
                </div>
              </div>
            ))}
          </div>
        ) : null}

        <div className="mt-3 flex flex-wrap gap-1.5">
          {[
            { key: "all", label: "All" },
            { key: "price_level", label: "Price" },
            { key: "setup_triggered", label: "Setups" },
            { key: "news", label: "News" },
            { key: "risk_lockout", label: "Lockout" },
          ].map((cat) => (
            <button
              key={cat.key}
              type="button"
              onClick={() => setFilterCat(cat.key)}
              className={`rounded-full px-2.5 py-1 text-[10px] font-medium transition-all ${
                filterCat === cat.key
                  ? "glass-pill-active"
                  : "glass-btn text-white/60"
              }`}
            >
              {cat.label}
            </button>
          ))}
        </div>

        <ul className="mt-3 flex-1 space-y-2 overflow-y-auto pr-1">
          {alerts.map((a) => (
            <li
              key={a.id}
              className={`glass-card p-3 ${
                a.severity === "critical"
                  ? "border-down/50"
                  : a.severity === "warning"
                    ? "border-amber-300/40"
                    : ""
              } ${a.acknowledged ? "opacity-55" : ""}`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-[9px] uppercase tracking-wider text-white/60">
                  {a.category}
                </span>
                {!a.acknowledged ? (
                  <button
                    type="button"
                    onClick={() => void ackAlert(a.id)}
                    className="glass-btn px-2 py-0.5 text-[10px]"
                  >
                    Acknowledge
                  </button>
                ) : (
                  <span className="text-[10px] text-white/40">Acknowledged</span>
                )}
              </div>
              <div className="mt-1.5 font-medium text-white/95">{a.title}</div>
              <div className="mt-0.5 text-[11px] text-white/60">{a.message}</div>
            </li>
          ))}
          {alerts.length === 0 ? (
            <li className="glass-card p-4 text-center text-white/45">No in-app alerts yet.</li>
          ) : null}
        </ul>
      </aside>
    </div>
  );
}

