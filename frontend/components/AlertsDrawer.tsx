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
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50">
      <aside className="flex h-full w-full max-w-md flex-col border-l border-line bg-panel p-4 text-xs">
        <div className="flex items-center justify-between border-b border-line pb-2">
          <div>
            <strong className="text-sm uppercase tracking-wide">In-App Alerts</strong>
            <div className="text-[10px] text-muted">
              Channel: IN_APP_ONLY (price level, setup, breaking news, risk lockout)
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="border border-line px-2 py-1 hover:border-white"
          >
            Close
          </button>
        </div>

        <form onSubmit={createRule} className="mt-3 space-y-2 border border-line bg-ink p-2">
          <div className="text-[11px] font-semibold uppercase text-muted">Add Price Alert</div>
          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
            <select
              value={ruleEx}
              onChange={(e) => setRuleEx(e.target.value)}
              className="bg-panel px-1.5 py-1"
            >
              <option value="NSE">NSE</option>
              <option value="BSE">BSE</option>
            </select>
            <input
              value={ruleSym}
              onChange={(e) => setRuleSym(e.target.value)}
              placeholder="Symbol"
              className="bg-panel px-1.5 py-1 uppercase"
            />
            <select
              value={condition}
              onChange={(e) => setCondition(e.target.value as "above" | "below")}
              className="bg-panel px-1.5 py-1"
            >
              <option value="above">Above (&gt;=)</option>
              <option value="below">Below (&lt;=)</option>
            </select>
            <input
              value={targetPrice}
              onChange={(e) => setTargetPrice(e.target.value)}
              placeholder="Price"
              className="num bg-panel px-1.5 py-1"
            />
          </div>
          <div className="flex items-center justify-between">
            <span className="text-down">{formErr}</span>
            <button type="submit" className="border border-line px-2 py-1 hover:border-white">
              Add Price Rule
            </button>
          </div>
        </form>

        {(data?.rules ?? []).length > 0 ? (
          <div className="mt-2 max-h-28 space-y-1 overflow-y-auto border border-line bg-ink p-2">
            <div className="text-[10px] uppercase text-muted">Price Alert Rules</div>
            {(data?.rules ?? []).map((r) => (
              <div key={r.id} className="flex items-center justify-between gap-2 text-[11px]">
                <span className="num">
                  {r.exchange}:{r.tradingsymbol} {r.condition} {r.target_price}
                </span>
                <div className="flex items-center gap-2">
                  <span className={r.active ? "text-amber-300" : "text-up"}>
                    {r.active ? "WATCHING" : "TRIGGERED"}
                  </span>
                  <button
                    type="button"
                    onClick={() => void deleteRule(r.id)}
                    className="text-muted hover:text-down"
                  >
                    Remove
                  </button>
                </div>
              </div>
            ))}
          </div>
        ) : null}

        <div className="mt-3 flex flex-wrap gap-1">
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
              className={`border px-2 py-0.5 text-[10px] ${
                filterCat === cat.key ? "border-white bg-ink text-white" : "border-line text-muted"
              }`}
            >
              {cat.label}
            </button>
          ))}
        </div>

        <ul className="mt-2 flex-1 space-y-2 overflow-y-auto">
          {alerts.map((a) => (
            <li
              key={a.id}
              className={`border bg-ink p-2 ${
                a.severity === "critical"
                  ? "border-down"
                  : a.severity === "warning"
                    ? "border-amber-300"
                    : "border-line"
              } ${a.acknowledged ? "opacity-60" : ""}`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="border border-line px-1 py-0.5 text-[9px] uppercase text-muted">
                  {a.category}
                </span>
                {!a.acknowledged ? (
                  <button
                    type="button"
                    onClick={() => void ackAlert(a.id)}
                    className="border border-line px-1.5 py-0.5 text-[10px] hover:border-white"
                  >
                    Acknowledge
                  </button>
                ) : (
                  <span className="text-[10px] text-muted">Acknowledged</span>
                )}
              </div>
              <div className="mt-1 font-medium">{a.title}</div>
              <div className="mt-0.5 text-[11px] text-muted">{a.message}</div>
            </li>
          ))}
          {alerts.length === 0 ? (
            <li className="border border-line bg-ink p-3 text-muted">No in-app alerts yet.</li>
          ) : null}
        </ul>
      </aside>
    </div>
  );
}

