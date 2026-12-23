import { useCallback, useEffect, useState } from 'react';
import { API_BASE, fetchWithAuth } from '../../services/api';

type SavedRun = { id: number; icao24: string; scenario: string; source_kind: string; created_at: string };
type Check = { status: string; reason?: string };
type RunDetail = SavedRun & {
  result: {
    summary: { original_alerts: number; modified_alerts_in_window: number };
    modified_assessments: Array<{ alert: boolean; checks: Record<string, Check> }>;
  };
};

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetchWithAuth(`${API_BASE}/api/v1/evidence-replay${path}`, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    throw new Error(typeof detail === 'string' ? detail : `Request failed (HTTP ${response.status})`);
  }
  return body as T;
}

function finding(run: RunDetail): string {
  const flagged = run.result.modified_assessments.find(item => item.alert);
  const check = Object.values(flagged?.checks ?? {}).find(item => item.status === 'FLAG');
  return check?.reason || 'The modified trajectory crossed the configured detection threshold.';
}

export function DemoThreatsPanel({ canCreate, onOpenReplay }: { canCreate: boolean; onOpenReplay?: (id: number) => void }) {
  const [runs, setRuns] = useState<RunDetail[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    const saved = await request<SavedRun[]>('/runs?limit=100');
    const synthetic = saved.filter(run => run.source_kind === 'synthetic_demo').slice(0, 8);
    const details = await Promise.all(synthetic.map(run => request<RunDetail>(`/runs/${run.id}`)));
    setRuns(details.filter(run => run.result.summary.modified_alerts_in_window > 0));
  }, []);

  useEffect(() => { refresh().catch(err => setError(String(err))); }, [refresh]);

  const create = async () => {
    setBusy(true);
    setError('');
    try {
      const recording = await request<{ icao24: string; observations: unknown[]; provenance: string; signature: string }>('/demo-recording');
      const run = await request<RunDetail>('/runs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          icao24: recording.icao24,
          recording,
          config: { scenario: 'position_jump', intensity: 1, start_index: 2, duration: 5, seed: 42, threshold: 0.65 },
        }),
      });
      if (run.result.summary.modified_alerts_in_window < 1) throw new Error('Scenario ran but produced no detector alert.');
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the demonstration anomaly.');
    } finally {
      setBusy(false);
    }
  };

  return <section aria-label="Controlled demonstration anomalies" className="shrink-0 rounded-xl border border-amber-700/50 bg-amber-950/10 p-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div><strong className="text-amber-200">Controlled anomaly demonstration</strong><p className="text-xs text-slate-400">Synthetic aircraft and simulated position jump. These are never live aircraft or live alerts.</p></div>
      {canCreate && <button type="button" disabled={busy} onClick={create} className="rounded bg-amber-400 px-3 py-1.5 text-xs font-bold text-slate-950 disabled:opacity-50">{busy ? 'Running scenario…' : 'Induce demo anomaly'}</button>}
    </div>
    {error && <p role="alert" className="mt-2 text-xs text-rose-300">{error}</p>}
    {runs.length > 0 && <div className="mt-3 max-h-36 space-y-2 overflow-y-auto">{runs.map(run => <div key={run.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-900/60 bg-slate-950/70 p-2">
      <div><span className="font-semibold text-amber-200">SYNDEMO · position jump</span><span className="ml-2 text-xs text-slate-400">{run.result.summary.modified_alerts_in_window} simulated alert · baseline {run.result.summary.original_alerts}</span><p className="text-xs text-slate-300">{finding(run)}</p></div>
      <button type="button" onClick={() => onOpenReplay?.(run.id)} disabled={!onOpenReplay} className="rounded border border-cyan-700 px-2 py-1 text-xs text-cyan-200 disabled:opacity-50">Open evidence and report</button>
    </div>)}</div>}
  </section>;
}
