import { useCallback, useEffect, useState } from 'react';
import { API_BASE, fetchWithAuth } from '../../services/api';

type SavedRun = { id: number; icao24: string; scenario: string; source_kind: string; created_at: string };
type Check = { status: string; reason?: string };
type RunDetail = SavedRun & {
  configuration: { scenario?: string };
  result: {
    summary: { original_alerts: number; modified_alerts_in_window: number };
    modified_assessments: Array<{ alert: boolean; checks: Record<string, Check>; risk_index?: number | null; coverage?: number; status?: string }>;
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
type Scenario = 'position_jump' | 'impossible_speed' | 'abnormal_climb_rate' | 'duplicate_icao' | 'stale_observation' | 'normal_control';
const scenarios: Array<{ id: Scenario; label: string; detail: string }> = [
  { id: 'position_jump', label: 'Position Jump', detail: 'Offsets reported position and evaluates recorded-motion rules.' },
  { id: 'impossible_speed', label: 'Impossible Speed', detail: 'Moves the synthetic position far enough to evaluate implied-speed rules.' },
  { id: 'abnormal_climb_rate', label: 'Abnormal Climb Rate', detail: 'Sets a synthetic vertical rate and runs the climb rule.' },
  { id: 'duplicate_icao', label: 'Duplicate ICAO', detail: 'Runs with explicit note that paired independent reports are unavailable.' },
  { id: 'stale_observation', label: 'Stale Telemetry', detail: 'Marks synthetic reports stale and checks detector abstention.' },
  { id: 'normal_control', label: 'Normal Flight Control Case', detail: 'Runs the unchanged baseline as a control.' },
];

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
  const checks = Object.values(flagged?.checks ?? run.result.modified_assessments.at(-1)?.checks ?? {});
  const check = checks.find(item => item.status === 'FLAG');
  if (check?.reason) return check.reason;
  const unavailable = checks.find(item => item.status === 'UNAVAILABLE');
  return unavailable?.reason ? `No detector alert. Some evidence was unavailable: ${unavailable.reason}` : 'No detector alert; available checks passed.';
}

export function DemoThreatsPanel({ canCreate }: { canCreate: boolean }) {
  const [runs, setRuns] = useState<RunDetail[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [report, setReport] = useState<DemoReport | null>(null);
  const [reportError, setReportError] = useState('');
  const [reviews, setReviews] = useState<Record<number, DemoReview>>({});
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showScenarioPicker, setShowScenarioPicker] = useState(false);
  const [scenario, setScenario] = useState<Scenario>('position_jump');

  const refresh = useCallback(async () => {
    const saved = await request<SavedRun[]>('/runs?limit=100');
    const synthetic = saved.filter(run => run.source_kind === 'synthetic_demo').slice(0, 8);
    const details = await Promise.all(synthetic.map(run => request<RunDetail>(`/runs/${run.id}`)));
    setRuns(details.map(run => ({ ...run, scenario: run.configuration?.scenario || 'unknown_scenario' })));
    const reviewEntries = await Promise.all(details.map(async run => [run.id, await request<DemoReview>(`/runs/${run.id}/review`)] as const));
    setReviews(Object.fromEntries(reviewEntries));
  }, []);

  useEffect(() => { refresh().catch(err => setError(String(err))); }, [refresh]);
  useEffect(() => {
    if (selectedId === null) return;
    setReport(null);
    setReportError('');
    request<DemoReport>(`/runs/${selectedId}/report`).then(setReport).catch(err => setReportError(String(err)));
  }, [selectedId]);
  const selectedRun = runs.find(run => run.id === selectedId);

  const review = async (id: number, changes: Partial<DemoReview>) => {
    const next = { status: reviews[id]?.status || 'NEW', note: reviews[id]?.note || '', ...changes };
    try {
      const saved = await request<DemoReview>(`/runs/${id}/review`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(next) });
      setReviews(current => ({ ...current, [id]: saved }));
      setDrafts(current => ({ ...current, [id]: saved.note }));
      setError('');
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not save simulated case review.'); }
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
          config: { scenario, intensity: 1, start_index: 2, duration: 5, seed: 42, threshold: 0.65 },
        }),
      });
      await refresh();
      setSelectedId(run.id);
      setShowScenarioPicker(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the demonstration anomaly.');
    } finally {
      setBusy(false);
    }
  };

  return <section aria-label="Controlled demonstration anomalies" className="shrink-0 rounded-xl border border-amber-700/50 bg-amber-950/10 p-3 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div><strong className="text-amber-200">Controlled anomaly demonstration</strong><p className="text-xs text-slate-400">Synthetic aircraft and simulated position jump. These are never live aircraft or live alerts.</p></div>
      {canCreate && <button type="button" disabled={busy} onClick={() => setShowScenarioPicker(true)} className="rounded bg-amber-400 px-3 py-1.5 text-xs font-bold text-slate-950 disabled:opacity-50">Induce Demo Anomaly</button>}
    </div>
    {showScenarioPicker && <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4" role="dialog" aria-modal="true" aria-labelledby="scenario-title">
      <div className="w-full max-w-xl rounded-xl border border-slate-700 bg-[#0b1220] p-5 shadow-2xl">
        <div className="flex items-start justify-between"><div><h3 id="scenario-title" className="text-lg font-bold text-white">Select a controlled scenario</h3><p className="mt-1 text-xs text-slate-400">Synthetic evidence is kept outside live aircraft and live alert queues.</p></div><button type="button" onClick={() => setShowScenarioPicker(false)} className="rounded border border-slate-700 px-2 py-1 text-slate-300">Close</button></div>
        <div className="mt-4 grid gap-2 sm:grid-cols-2">{scenarios.map(item => <button key={item.id} type="button" onClick={() => setScenario(item.id)} className={`rounded-lg border p-3 text-left ${scenario === item.id ? 'border-amber-400 bg-amber-950/30' : 'border-slate-700 bg-slate-950/60'}`}><span className="block text-sm font-semibold text-slate-100">{item.label}</span><span className="mt-1 block text-xs text-slate-400">{item.detail}</span></button>)}</div>
        {error && <p role="alert" className="mt-3 text-xs text-rose-300">{error}</p>}
        <div className="mt-4 flex justify-end"><button type="button" disabled={busy} onClick={create} className="rounded bg-amber-400 px-4 py-2 text-sm font-bold text-slate-950 disabled:opacity-50">{busy ? 'Running detector…' : 'Run Detection'}</button></div>
      </div>
    </div>}
    {error && <p role="alert" className="mt-2 text-xs text-rose-300">{error}</p>}
    {runs.length > 0 && <div className="mt-3 grid gap-3 lg:grid-cols-[minmax(280px,1fr)_2fr]">
      <div aria-label="Demonstration threat queue" className="max-h-60 space-y-2 overflow-y-auto">{runs.map(run => <button key={run.id} type="button" onClick={() => setSelectedId(run.id)} className={`w-full rounded border p-2 text-left ${selectedId === run.id ? 'border-amber-400 bg-amber-950/20' : 'border-slate-700 bg-slate-950/70'}`}>
        <span className="font-semibold text-amber-200">SYNDEMO · {run.scenario.replaceAll('_', ' ')} #{run.id}</span><span className="ml-2 text-xs text-slate-400">{reviews[run.id]?.status || 'NEW'} · {run.result.summary.modified_alerts_in_window} detector alert(s)</span><p className="text-xs text-slate-300">{finding(run)}</p>
      </button>)}</div>
      <div className="max-h-60 overflow-y-auto rounded border border-slate-700 bg-slate-950/70 p-3">
        {!selectedRun ? <p className="text-slate-400">Select a simulated case to review its evidence and report here.</p> : <>
          <strong className="text-amber-200">Simulated case #{selectedId} · investigation report</strong>
          <p className="mt-1 text-xs text-slate-300">{finding(selectedRun)}</p>
          {(() => { const assessment = selectedRun.result.modified_assessments.at(-1); return assessment ? <div className="mt-2 rounded border border-slate-800 p-2 text-xs"><div className="mb-1 flex flex-wrap gap-3 text-slate-400"><span>Classification: <b className="text-slate-200">{assessment.status || (assessment.alert ? 'REVIEW_REQUIRED' : 'NO_ALERT')}</b></span><span>Risk: <b className="text-slate-200">{assessment.risk_index == null ? 'unassessed' : assessment.risk_index.toFixed(3)}</b></span><span>Evidence coverage: <b className="text-slate-200">{assessment.coverage == null ? 'N/A' : `${Math.round(assessment.coverage * 100)}%`}</b></span></div>{Object.entries(assessment.checks).map(([name, check]) => <p key={name} className="text-slate-300"><span className="font-mono text-slate-400">{name}</span> · <span className={check.status === 'FLAG' ? 'text-rose-300' : check.status === 'PASS' ? 'text-emerald-300' : 'text-amber-300'}>{check.status}</span>{check.reason ? ` · ${check.reason}` : ''}</p>)}</div> : null; })()}
          {report ? <><p className="mt-2 text-xs text-slate-400">{report.observation_range.count} synthetic observations · {report.trajectory_comparison.length} modified points · hash {report.experiment.experiment_hash.slice(0, 12)}…</p>
            <div className="mt-2 max-h-24 overflow-y-auto text-xs text-slate-300">{report.trajectory_comparison.map(change => <p key={change.index}>Point {change.index + 1}: {Object.entries(change.fields).map(([field, values]) => `${field} ${String(values.recorded)} → ${String(values.simulated)}`).join(' · ')}</p>)}</div>
            <p className="mt-2 text-xs text-amber-200">Limitations: {report.limitations.join(' ')}</p>
            <button type="button" onClick={() => { const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }); const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href = url; link.download = `airguard-demo-case-${selectedId}.json`; link.click(); URL.revokeObjectURL(url); }} className="mt-2 text-xs text-cyan-300 underline">Download case report</button>
          </> : reportError ? <p role="alert" className="mt-2 text-xs text-rose-300">Could not load this case report: {reportError}</p> : <p className="mt-2 text-xs text-slate-400">Loading case report…</p>}
          <div className="mt-3 border-t border-slate-700 pt-2"><p className="text-xs text-slate-400">Demo-only review, saved to the operator account; not part of the live alert queue.</p>
            <div className="mt-2 flex flex-wrap gap-2">{(['NEW', 'INVESTIGATING', 'RESOLVED', 'FALSE POSITIVE'] as const).map(status => <button key={status} type="button" disabled={!canCreate} onClick={() => review(selectedId, { status })} className={`rounded border px-2 py-1 text-xs disabled:opacity-50 ${reviews[selectedId]?.status === status ? 'border-amber-400 text-amber-200' : 'border-slate-600 text-slate-300'}`}>{status}</button>)}</div>
            <textarea aria-label="Demo case review note" disabled={!canCreate} value={drafts[selectedId] ?? reviews[selectedId]?.note ?? ''} onChange={event => setDrafts(current => ({ ...current, [selectedId]: event.target.value }))} placeholder="Add a demo review note" className="mt-2 w-full rounded border border-slate-700 bg-slate-900 p-2 text-xs disabled:opacity-50" />
            {canCreate && <button type="button" onClick={() => review(selectedId, { note: drafts[selectedId] ?? reviews[selectedId]?.note ?? '' })} className="mt-2 rounded border border-slate-600 px-2 py-1 text-xs text-cyan-300">Save review note</button>}
          </div>
        </>}
      </div>
    </div>}
  </section>;
}
