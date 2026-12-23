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
type DemoReview = { status: 'NEW' | 'INVESTIGATING' | 'RESOLVED' | 'FALSE POSITIVE'; note: string };
type DemoReport = {
  title: string;
  experiment: { id: number; scenario: string; experiment_hash: string };
  observation_range: { first: string; last: string; count: number };
  trajectory_comparison: Array<{ index: number; timestamp: string; fields: Record<string, { recorded: unknown; simulated: unknown }> }>;
  missing_evidence: string[];
  limitations: string[];
};

const reviewKey = 'airguard:demo-threat-reviews';
function loadReviews(): Record<number, DemoReview> {
  try { return JSON.parse(localStorage.getItem(reviewKey) || '{}') as Record<number, DemoReview>; }
  catch { return {}; }
}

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

export function DemoThreatsPanel({ canCreate }: { canCreate: boolean }) {
  const [runs, setRuns] = useState<RunDetail[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [report, setReport] = useState<DemoReport | null>(null);
  const [reportError, setReportError] = useState('');
  const [reviews, setReviews] = useState<Record<number, DemoReview>>(loadReviews);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    const saved = await request<SavedRun[]>('/runs?limit=100');
    const synthetic = saved.filter(run => run.source_kind === 'synthetic_demo').slice(0, 8);
    const details = await Promise.all(synthetic.map(run => request<RunDetail>(`/runs/${run.id}`)));
    setRuns(details.filter(run => run.result.summary.modified_alerts_in_window > 0));
  }, []);

  useEffect(() => { refresh().catch(err => setError(String(err))); }, [refresh]);
  useEffect(() => {
    if (selectedId === null) return;
    setReport(null);
    setReportError('');
    request<DemoReport>(`/runs/${selectedId}/report`).then(setReport).catch(err => setReportError(String(err)));
  }, [selectedId]);
  const selectedRun = runs.find(run => run.id === selectedId);

  const review = (id: number, changes: Partial<DemoReview>) => {
    const next = { ...reviews, [id]: { status: reviews[id]?.status || 'NEW', note: reviews[id]?.note || '', ...changes } };
    setReviews(next);
    try { localStorage.setItem(reviewKey, JSON.stringify(next)); }
    catch { setError('Browser storage is unavailable; demo review changes will last only this session.'); }
  };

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
      setSelectedId(run.id);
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
    {runs.length > 0 && <div className="mt-3 grid gap-3 lg:grid-cols-[minmax(280px,1fr)_2fr]">
      <div aria-label="Demonstration threat queue" className="max-h-60 space-y-2 overflow-y-auto">{runs.map(run => <button key={run.id} type="button" onClick={() => setSelectedId(run.id)} className={`w-full rounded border p-2 text-left ${selectedId === run.id ? 'border-amber-400 bg-amber-950/20' : 'border-slate-700 bg-slate-950/70'}`}>
        <span className="font-semibold text-amber-200">SYNDEMO · position jump #{run.id}</span><span className="ml-2 text-xs text-slate-400">{reviews[run.id]?.status || 'NEW'} · {run.result.summary.modified_alerts_in_window} simulated alert</span><p className="text-xs text-slate-300">{finding(run)}</p>
      </button>)}</div>
      <div className="max-h-60 overflow-y-auto rounded border border-slate-700 bg-slate-950/70 p-3">
        {!selectedRun ? <p className="text-slate-400">Select a simulated case to review its evidence and report here.</p> : <>
          <strong className="text-amber-200">Simulated case #{selectedId} · investigation report</strong>
          <p className="mt-1 text-xs text-slate-300">{finding(selectedRun)}</p>
          {report ? <><p className="mt-2 text-xs text-slate-400">{report.observation_range.count} synthetic observations · {report.trajectory_comparison.length} modified points · hash {report.experiment.experiment_hash.slice(0, 12)}…</p>
            <div className="mt-2 max-h-24 overflow-y-auto text-xs text-slate-300">{report.trajectory_comparison.map(change => <p key={change.index}>Point {change.index + 1}: {Object.entries(change.fields).map(([field, values]) => `${field} ${String(values.recorded)} → ${String(values.simulated)}`).join(' · ')}</p>)}</div>
            <p className="mt-2 text-xs text-amber-200">Limitations: {report.limitations.join(' ')}</p>
            <button type="button" onClick={() => { const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }); const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href = url; link.download = `airguard-demo-case-${selectedId}.json`; link.click(); URL.revokeObjectURL(url); }} className="mt-2 text-xs text-cyan-300 underline">Download case report</button>
          </> : reportError ? <p role="alert" className="mt-2 text-xs text-rose-300">Could not load this case report: {reportError}</p> : <p className="mt-2 text-xs text-slate-400">Loading case report…</p>}
          <div className="mt-3 border-t border-slate-700 pt-2"><p className="text-xs text-slate-400">Demo-only review, saved in this browser; not part of the live alert audit log.</p>
            <div className="mt-2 flex flex-wrap gap-2">{(['NEW', 'INVESTIGATING', 'RESOLVED', 'FALSE POSITIVE'] as const).map(status => <button key={status} type="button" disabled={!canCreate} onClick={() => review(selectedId, { status })} className={`rounded border px-2 py-1 text-xs disabled:opacity-50 ${reviews[selectedId]?.status === status ? 'border-amber-400 text-amber-200' : 'border-slate-600 text-slate-300'}`}>{status}</button>)}</div>
            <textarea aria-label="Demo case review note" disabled={!canCreate} value={reviews[selectedId]?.note || ''} onChange={event => review(selectedId, { note: event.target.value })} placeholder="Add a demo review note" className="mt-2 w-full rounded border border-slate-700 bg-slate-900 p-2 text-xs disabled:opacity-50" />
          </div>
        </>}
      </div>
    </div>}
  </section>;
}
