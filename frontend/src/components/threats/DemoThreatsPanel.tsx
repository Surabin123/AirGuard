import { useCallback, useEffect, useState } from 'react';
import { API_BASE, fetchWithAuth } from '../../services/api';

async function request<T>(path: string): Promise<T> {
  const response = await fetchWithAuth(`${API_BASE}/api/v1${path}`);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    throw new Error(typeof detail === 'string' ? detail : `Request failed (HTTP ${response.status})`);
  }
  return body as T;
}

type SimulatedAlert = { id: number; icao24: string; combined_risk_score: number | null; ensemble_score?: number | null; autoencoder_score?: number | null; detected_at: string; reason_text: string; shap_explanation?: Record<string, unknown> };

export function SimulatedAlertsPanel({ onInvestigate }: { onInvestigate: (icao24: string) => void }) {
  const [alerts, setAlerts] = useState<SimulatedAlert[]>([]);
  const [error, setError] = useState('');
  const refresh = useCallback(async () => {
    try { setAlerts(await request<SimulatedAlert[]>('/alerts?simulated=true&limit=100')); setError(''); }
    catch (err) { setError(err instanceof Error ? err.message : 'Could not load DEMO alerts.'); }
  }, []);
  useEffect(() => { void refresh(); const timer = window.setInterval(() => void refresh(), 10000); return () => window.clearInterval(timer); }, [refresh]);
  return <section aria-label="DEMO simulated alerts" className="min-h-0 flex-1 overflow-y-auto space-y-2 rounded-xl border border-amber-800/50 bg-amber-950/10 p-3">
    <p className="text-xs text-amber-200">DEMO telemetry · generated in the background and processed by the configured detection pipeline.</p>
    {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
    {!error && alerts.length === 0 && <p className="text-sm text-slate-400">No DEMO anomaly has been detected yet.</p>}
    {alerts.map(alert => {
      const risk = typeof alert.combined_risk_score === 'number' && Number.isFinite(alert.combined_risk_score) && alert.combined_risk_score > 0 ? alert.combined_risk_score : null;
      const severity = risk === null ? 'UNASSESSED' : risk >= 0.85 ? 'HIGH' : risk >= 0.65 ? 'MEDIUM' : 'LOW';
      const explanation = alert.shap_explanation?.evidence as Record<string, unknown> | undefined;
      const shap = alert.shap_explanation?.shap as { model_predictions?: Record<string, { anomaly_probability?: number }> } | undefined;
      const percent = (value: number | null | undefined) => typeof value === 'number' && Number.isFinite(value) ? `${(value * 100).toFixed(2)}%` : 'Unavailable';
      const trust = typeof explanation?.trust_score === 'number' && (explanation.evidence_confidence as number) >= 0.5 ? `${Math.round(explanation.trust_score)}%` : 'Unassessed';
      return <button key={alert.id} type="button" onClick={() => onInvestigate(alert.icao24)} className="w-full rounded-lg border border-slate-700 bg-slate-950/70 p-3 text-left hover:border-amber-500">
        <div className="flex flex-wrap justify-between gap-2"><b className="text-amber-200">DEMO · {alert.icao24.toUpperCase()}</b><span className="text-xs text-slate-400">{new Date(alert.detected_at).toLocaleString()}</span></div>
        <div className="mt-1 text-xs text-slate-300">Trust {trust} · Risk {risk === null ? 'Unassessed' : `${(risk * 100).toFixed(2)}%`} · Severity {severity}</div>
        <p className="mt-1 text-xs text-slate-400">{alert.reason_text}</p>
        <p className="mt-1 text-xs text-slate-300">Random Forest {percent(shap?.model_predictions?.rf?.anomaly_probability)} · Gradient Boosting {percent(shap?.model_predictions?.gb?.anomaly_probability)} · Ensemble {percent(alert.ensemble_score)}</p>
        <p className="mt-1 text-xs text-slate-400">Autoencoder anomaly score {alert.autoencoder_score == null ? 'Unavailable' : alert.autoencoder_score.toFixed(4)} · Recorded outputs for this alert</p>
        <span className="mt-2 inline-block text-xs text-cyan-300">Open Investigate →</span>
      </button>;
    })}
  </section>;
}
