import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { API_BASE, fetchWithAuth } from '../../services/api';

type Observation = { id: number; icao24: string; callsign?: string | null; source: string; received_at: string; latitude: number; longitude: number; data_quality: { observed_fields?: string[]; missing_fields?: string[] }; is_synthetic?: boolean; counterfactual?: boolean };
type Recording = { icao24: string; provenance: string; observations: Observation[]; signature: string };
type Assessment = { index: number; status: string; risk_index: number | null; coverage: number; alert: boolean; checks: Record<string, { status: string; reason?: string; evidence?: Record<string, unknown> }> };
type Run = { id: number; source_kind: string; configuration: Record<string, unknown>; result: { simulated: boolean; experiment_hash: string; original: Observation[]; modified: Observation[]; original_assessments: Assessment[]; modified_assessments: Assessment[]; summary: Record<string, unknown> } };
type Detector = { detector: string; kind: string; original: Array<{ status: string; reason: string; evidence?: Record<string, unknown> }>; modified: Array<{ status: string; reason: string; evidence?: Record<string, unknown> }>; original_flags: number; modified_window_flags: number; detection_delay_seconds: number | null; unavailable_in_window: number };
type Analysis = { scope: string; scenario: string; config: Record<string, unknown>; experiment_hash: string; detectors: Detector[]; changed_observations: Array<{ index: number; timestamp: string; fields: string[] }>; metrics_unavailable: string };
type Report = { title: string; aircraft: { icao24: string; source_kind: string }; experiment: { id: number; scenario: string; experiment_hash: string; configuration: Record<string, unknown> }; observation_range: { first: string; last: string; count: number }; simulated_changes: Analysis['changed_observations']; trajectory_comparison: Array<{ index: number; timestamp: string; fields: Record<string, { recorded: unknown; simulated: unknown }> }>; detector_comparison: Detector[]; missing_evidence: string[]; limitations: string[]; reproducibility: { endpoint: string; experiment_hash: string } };
type Behavior = { flag_count: number; observation_count: number; interpretation: string; timeline: Array<{ index: number; timestamp: string; checks: Record<string, { status: string; reason: string; evidence?: Record<string, unknown> }> }> };
const scenarios = ['gradual_drift', 'position_jump', 'replay_segment', 'timestamp_shift', 'missing_field', 'stale_observation'] as const;

export const ReplayReportValues: React.FC<{ report: Report }> = ({ report }) => <section className="rounded border border-orange-800/60 bg-slate-900/50 p-4 space-y-2"><h3 className="text-sm font-semibold text-orange-300">Report: {report.aircraft.source_kind === 'synthetic_demo' ? 'synthetic baseline' : 'recorded baseline'} versus simulated values</h3><div className="max-h-64 overflow-y-auto space-y-2">{report.trajectory_comparison.map(item => <div key={item.index} className="border-b border-slate-700 pb-2 text-xs"><b>Observation {item.index + 1} · {item.timestamp}</b>{Object.entries(item.fields).map(([field, values]) => <p key={field} className="font-mono text-slate-400">{field}: {report.aircraft.source_kind === 'synthetic_demo' ? 'synthetic baseline' : 'recorded'} {JSON.stringify(values.recorded)} → simulated {JSON.stringify(values.simulated)}</p>)}</div>)}</div></section>;

async function jsonRequest(url: string, options?: RequestInit) {
  const response = await fetchWithAuth(url, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    const message = typeof detail === 'string' ? detail
      : Array.isArray(detail) ? detail.map((item: { msg?: string }) => item.msg || 'Invalid value').join('; ')
      : `HTTP ${response.status}`;
    throw new Error(message);
  }
  return body;
}

export const EvidenceReplayLab: React.FC<{ openRunId?: number | null }> = ({ openRunId }) => {
  const [available, setAvailable] = useState<Array<{ icao24: string; observations: number; latest_at: string }>>([]);
  const [recording, setRecording] = useState<Recording | null>(null);
  const [scenario, setScenario] = useState<typeof scenarios[number]>('position_jump');
  const [intensity, setIntensity] = useState(1);
  const [startIndex, setStartIndex] = useState(2);
  const [duration, setDuration] = useState(5);
  const [threshold, setThreshold] = useState(0.65);
  const [seed, setSeed] = useState(42);
  const [maxSpeed, setMaxSpeed] = useState(1200);
  const [maxClimb, setMaxClimb] = useState(50);
  const [missingField, setMissingField] = useState('velocity');
  const [evaluation, setEvaluation] = useState<Record<string, unknown> | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [runs, setRuns] = useState<Array<{ id: number; scenario: string; icao24: string; created_at: string }>>([]);
  const [selected, setSelected] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [reproduced, setReproduced] = useState<boolean | null>(null);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [playing, setPlaying] = useState(false);
  const [maxGap, setMaxGap] = useState(120);
  const [maxTurn, setMaxTurn] = useState(3);
  const [stepMultiple, setStepMultiple] = useState(5);
  const [comparisonSpeed, setComparisonSpeed] = useState(1200);
  const [behavior, setBehavior] = useState<Behavior | null>(null);
  const [labelPayload, setLabelPayload] = useState('');
  const [labelResult, setLabelResult] = useState<Record<string, unknown> | null>(null);

  const refresh = useCallback(async () => {
    const [tracks, history, metrics] = await Promise.all([
      jsonRequest(`${API_BASE}/api/v1/evidence-replay/recordings`),
      jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs`),
      jsonRequest(`${API_BASE}/api/v1/evidence-replay/evaluation`),
    ]);
    setAvailable(tracks); setRuns(history); setEvaluation(metrics);
  }, []);
  useEffect(() => { refresh().catch(err => setError(String(err))); }, [refresh]);
  useEffect(() => {
    if (openRunId == null) return;
    jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs/${openRunId}`)
      .then(value => { setRun(value); setSelected(0); setError(''); })
      .catch(err => setError(String(err)));
  }, [openRunId]);
  useEffect(() => {
    if (!run) { setAnalysis(null); setReport(null); return; }
    let active = true;
    const query = new URLSearchParams({ max_gap_seconds: String(maxGap), max_turn_rate_deg_s: String(maxTurn), max_step_multiple: String(stepMultiple), max_implied_speed_kmh: String(comparisonSpeed) });
    jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs/${run.id}/analysis?${query}`)
      .then(value => { if (active) setAnalysis(value); })
      .catch(err => { if (active) setError(String(err)); });
    return () => { active = false; };
  }, [run, maxGap, maxTurn, stepMultiple, comparisonSpeed]);
  useEffect(() => {
    if (!playing || !run) return;
    const timer = window.setInterval(() => setSelected(index => {
      if (index >= run.result.original.length - 1) { setPlaying(false); return index; }
      return index + 1;
    }), 800);
    return () => window.clearInterval(timer);
  }, [playing, run]);
  const choose = async (icao24: string) => {
    try { setError(''); const [saved, observed] = await Promise.all([jsonRequest(`${API_BASE}/api/v1/evidence-replay/recordings/${icao24}`), jsonRequest(`${API_BASE}/api/v1/evidence-replay/recordings/${icao24}/behavior`)]); setRecording(saved); setBehavior(observed); setRun(null); }
    catch (err) { setError(String(err)); }
  };
  const importRecording = async (file?: File) => {
    if (!file) return;
    try {
      const value = JSON.parse(await file.text()) as Recording;
      if (!value.signature || !value.provenance || !Array.isArray(value.observations)) throw new Error('Not an AirGuard signed recording export');
      setRecording(value); setBehavior(null); setRun(null); setError('');
    } catch (err) { setError(String(err)); }
  };
  const exportRecording = () => {
    if (!recording) return;
    const blob = new Blob([JSON.stringify(recording, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = `${recording.observations[0]?.is_synthetic ? 'airguard-synthetic-demo' : 'airguard-recording'}-${recording.icao24}.json`; anchor.click(); URL.revokeObjectURL(url);
  };
  const execute = async () => {
    if (!recording) return;
    setBusy(true); setError(''); setReproduced(null);
    try {
      const value = await jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ icao24: recording.icao24, recording, config: { scenario, intensity, start_index: startIndex, duration, threshold, seed, missing_field: missingField, rule_config: { max_implied_speed_kmh: maxSpeed, max_vertical_rate_ms: maxClimb } } }) });
      setRun(value); setSelected(Math.min(startIndex, value.result.original.length - 1)); await refresh();
    } catch (err) { setError(String(err)); }
    finally { setBusy(false); }
  };
  const openRun = async (id: number) => { try { setRun(await jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs/${id}`)); setSelected(0); setError(''); } catch (err) { setError(String(err)); } };
  const reproduce = async () => {
    if (!run) return;
    try { const result = await jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs/${run.id}/reproduce`, { method: 'POST' }); setReproduced(Boolean(result.reproduced)); }
    catch (err) { setError(String(err)); }
  };
  const loadReport = async () => {
    if (!run) return;
    try { setReport(await jsonRequest(`${API_BASE}/api/v1/evidence-replay/runs/${run.id}/report`)); setError(''); }
    catch (err) { setError(String(err)); }
  };
  const downloadJson = (value: unknown, name: string) => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }));
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = name; anchor.click(); URL.revokeObjectURL(url);
  };
  const evaluateLabels = async () => {
    try {
      const input = JSON.parse(labelPayload);
      setLabelResult(await jsonRequest(`${API_BASE}/api/v1/evidence-replay/labeled-evaluation`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input) }));
      setError('');
    } catch (err) { setLabelResult(null); setError(String(err)); }
  };
  const startDemo = async () => {
    try {
      setRecording(await jsonRequest(`${API_BASE}/api/v1/evidence-replay/demo-recording`));
      setBehavior(null); setRun(null); setError('');
      setScenario('position_jump'); setStartIndex(2); setDuration(5); setIntensity(1); setSeed(42);
    } catch (err) { setError(String(err)); }
  };
  const rows = run?.result.original ?? recording?.observations ?? [];
  const isDemo = run?.source_kind === 'synthetic_demo' || recording?.observations[0]?.is_synthetic === true;
  const changed = run?.result.modified[selected];
  const original = run?.result.original[selected] ?? rows[selected];
  const checks = run?.result.modified_assessments[selected]?.checks;
  const originalChecks = run?.result.original_assessments[selected]?.checks;
  const shape = useMemo(() => {
    if (!run) return null;
    const all = [...run.result.original, ...run.result.modified];
    const minLat = Math.min(...all.map(x => x.latitude)); const maxLat = Math.max(...all.map(x => x.latitude));
    const minLon = Math.min(...all.map(x => x.longitude)); const maxLon = Math.max(...all.map(x => x.longitude));
    const point = (x: Observation) => `${20 + 660 * (x.longitude - minLon) / (maxLon - minLon || 1)},${210 - 180 * (x.latitude - minLat) / (maxLat - minLat || 1)}`;
    return { base: run.result.original.map(point).join(' '), altered: run.result.modified.map(point).join(' ') };
  }, [run]);

  return <div className="h-full overflow-y-auto bg-[#070d18] p-5 text-slate-200 space-y-5">
    <header className="border-b border-slate-700 pb-4"><h2 className="text-lg font-bold tracking-wider text-cyan-300">EVIDENCE REPLAY LAB</h2><p className="text-xs text-slate-400">Controlled counterfactual experiments on recorded or explicitly synthetic observations. Modified data is simulated and never enters live aircraft or alert tables.</p><button onClick={startDemo} className="mt-2 border border-cyan-700 px-3 py-1 text-xs text-cyan-200">Load fully synthetic offline demo</button><p className="mt-1 text-xs text-slate-500">The built-in baseline and modifications are synthetic. Run the scenario, compare detectors, reproduce, and export a report. You can instead select saved recorded data or import a signed recording.</p></header>
    {error && <div role="alert" className="border border-rose-600 bg-rose-950/40 p-3 text-sm text-rose-200">{error}</div>}
    <div className="grid gap-4 lg:grid-cols-3">
      <section className="rounded border border-slate-700 bg-slate-900/60 p-4 space-y-3"><h3 className="text-sm font-semibold text-cyan-200">1. Baseline trajectory</h3>
        <select aria-label="Recorded aircraft" className="w-full bg-slate-950 border border-slate-600 p-2 text-sm" value={recording?.icao24 ?? ''} onChange={e => e.target.value === 'd3e0a1' ? startDemo() : choose(e.target.value)}><option value="">Select aircraft</option><option value="d3e0a1">SYNTHETIC DEMO · no real flight</option>{available.map(x => <option key={x.icao24} value={x.icao24}>{x.icao24.toUpperCase()} · {x.observations} observations</option>)}</select>
        <label className="block text-xs text-slate-400">Offline recorded export <input aria-label="Import signed recording" className="block mt-1 text-xs" type="file" accept="application/json,.json" onChange={e => importRecording(e.target.files?.[0])}/></label>
        {recording && <><p className="text-xs">{recording.icao24.toUpperCase()} · {recording.observations.length} reports</p><p className="text-xs text-slate-400">{recording.provenance}</p><button className="text-xs text-cyan-300 underline" onClick={exportRecording}>Download signed recording for offline replay</button></>}
        {behavior && <div className="border-t border-slate-700 pt-2 text-xs"><b className="text-cyan-200">Observed behavior review</b><p>{behavior.flag_count} flagged checks across {behavior.observation_count} recorded observations</p><p className="text-slate-500">{behavior.interpretation}</p><details><summary className="cursor-pointer text-cyan-300">Review flagged timestamps</summary>{behavior.timeline.flatMap(item => Object.entries(item.checks).filter(([, check]) => check.status === 'FLAG').map(([name, check]) => <p key={`${item.index}-${name}`} className="py-1">{item.timestamp} · {name.replaceAll('_',' ')} · {JSON.stringify(check.evidence)}</p>))}</details></div>}
      </section>
      <section className="rounded border border-slate-700 bg-slate-900/60 p-4 space-y-2"><h3 className="text-sm font-semibold text-cyan-200">2. Controlled scenario</h3>
        <select aria-label="Scenario" className="w-full bg-slate-950 border border-slate-600 p-2 text-sm" value={scenario} onChange={e => setScenario(e.target.value as typeof scenario)}>{scenarios.map(x => <option key={x} value={x}>{x.replaceAll('_',' ')}</option>)}</select>
        <div className="grid grid-cols-2 gap-2 text-xs">{([["Intensity", intensity, setIntensity, 0.1], ["Start index", startIndex, setStartIndex, 1], ["Duration", duration, setDuration, 1], ["Threshold", threshold, setThreshold, 0.05]] as const).map(([label, value, setter, step]) => <label key={label}>{label}<input className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min={label === 'Threshold' ? 0.05 : label === 'Intensity' ? 0.1 : 1} max={label === 'Threshold' ? 1 : label === 'Intensity' ? 20 : 100} step={step} value={value} onChange={e => setter(Number(e.target.value))}/></label>)}</div>
        {scenario === 'missing_field' && <select aria-label="Missing field" value={missingField} onChange={e => setMissingField(e.target.value)} className="w-full bg-slate-950 border border-slate-600 p-1 text-xs">{['altitude','velocity','heading','vertical_rate'].map(x => <option key={x}>{x}</option>)}</select>}
        <div className="grid grid-cols-3 gap-2 text-xs"><label>Seed<input aria-label="Random seed" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="0" value={seed} onChange={e => setSeed(Number(e.target.value))}/></label><label>Max km/h<input aria-label="Maximum implied speed" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="1" value={maxSpeed} onChange={e => setMaxSpeed(Number(e.target.value))}/></label><label>Max climb m/s<input aria-label="Maximum vertical rate" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="1" value={maxClimb} onChange={e => setMaxClimb(Number(e.target.value))}/></label></div>
        <button disabled={!recording || busy} onClick={execute} className="w-full bg-cyan-700 px-3 py-2 text-sm font-semibold disabled:opacity-40">{busy ? 'Running…' : 'Run and save experiment'}</button>
      </section>
      <section className="rounded border border-slate-700 bg-slate-900/60 p-4 space-y-2"><h3 className="text-sm font-semibold text-cyan-200">3. Saved experiments</h3><div className="max-h-48 overflow-y-auto space-y-1">{runs.map(x => <button key={x.id} onClick={() => openRun(x.id)} className="block w-full text-left text-xs border-b border-slate-700 py-1 hover:text-cyan-300">#{x.id} · {x.icao24.toUpperCase()} · {x.scenario} · {new Date(x.created_at).toLocaleString()}</button>)}</div>{run && <button onClick={reproduce} className="text-xs text-cyan-300 underline">Reproduce saved result</button>}{reproduced !== null && <p className="text-xs">Reproduction {reproduced ? 'matched exactly' : 'did not match'}</p>}</section>
    </div>
    {run && <section className="rounded border border-cyan-700/50 bg-slate-900/50 p-4 space-y-3"><div className="flex justify-between gap-3"><h3 className="font-semibold text-cyan-200">{isDemo ? 'Synthetic demo baseline' : 'Original recorded'} versus simulated trajectory</h3><span className="text-xs text-amber-300">SIMULATED MODIFICATIONS · {String(run.configuration.scenario)}</span></div><svg role="img" aria-label="Original and counterfactual trajectory comparison" viewBox="0 0 700 230" className="w-full max-h-60 bg-slate-950 rounded"><polyline points={shape?.base} fill="none" stroke="#22d3ee" strokeWidth="2"/><polyline points={shape?.altered} fill="none" stroke="#fb923c" strokeWidth="2"/></svg><p className="text-xs"><span className="text-cyan-300">● {isDemo ? 'Synthetic baseline' : 'Original recorded'}</span> &nbsp; <span className="text-orange-300">● Simulated</span></p><div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs">{Object.entries(run.result.summary).map(([key,value]) => <div key={key} className="border border-slate-700 p-2"><div className="text-slate-500">{key.replaceAll('_',' ')}</div><div>{value === null ? 'Not established' : String(value)}</div></div>)}</div><p className="text-xs text-slate-500">Experiment hash: {run.result.experiment_hash}</p></section>}
    {run && analysis && <section className="rounded border border-slate-700 bg-slate-900/50 p-4 space-y-3"><div className="flex flex-wrap justify-between gap-2"><h3 className="font-semibold text-cyan-200">Detector comparison</h3><button onClick={() => downloadJson(analysis, `airguard-comparison-${run.id}.json`)} className="text-xs text-cyan-300 underline">Export comparison JSON</button></div><p className="text-xs text-slate-400">Existing rules, two baselines, and a trajectory-turn behavior anomaly. Counts describe this controlled scenario only.</p><div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs"><label>Max speed km/h<input aria-label="Comparison max speed" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="1" max="5000" value={comparisonSpeed} onChange={e => setComparisonSpeed(Number(e.target.value))}/></label><label>Max gap seconds<input aria-label="Comparison max gap" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="1" max="3600" value={maxGap} onChange={e => setMaxGap(Number(e.target.value))}/></label><label>Max turn degrees/second<input aria-label="Comparison max turn" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="0.1" max="180" value={maxTurn} onChange={e => setMaxTurn(Number(e.target.value))}/></label><label>Rolling step multiple<input aria-label="Comparison step multiple" className="w-full bg-slate-950 border border-slate-600 p-1" type="number" min="1.1" max="100" value={stepMultiple} onChange={e => setStepMultiple(Number(e.target.value))}/></label></div><div className="space-y-2">{analysis.detectors.map(detector => <div key={detector.detector} className="grid grid-cols-[minmax(8rem,1fr)_2fr] items-center gap-2 text-xs"><div><b>{detector.detector.replaceAll('_',' ')}</b><span className="block text-slate-500">{detector.kind.replaceAll('_',' ')}</span></div><div><div className="flex h-4 bg-slate-800"><div className="bg-cyan-500" style={{width: `${100 * detector.original_flags / Math.max(1, detector.original.length)}%`}}/><div className="bg-orange-400" style={{width: `${100 * detector.modified_window_flags / Math.max(1, detector.modified.length)}%`}}/></div><span className="text-slate-400">Original flags {detector.original_flags} · simulated window flags {detector.modified_window_flags} · delay {detector.detection_delay_seconds === null ? 'not observed' : `${detector.detection_delay_seconds}s`} · unavailable {detector.unavailable_in_window}</span></div></div>)}</div><p className="text-xs text-amber-300">{analysis.metrics_unavailable}</p></section>}
    {run && <section className="rounded border border-slate-700 bg-slate-900/50 p-4 space-y-3"><div className="flex flex-wrap justify-between gap-2"><h3 className="font-semibold text-cyan-200">Investigation report</h3><button onClick={loadReport} className="text-xs text-cyan-300 underline">Generate report</button></div>{report && <><p className="text-xs">{report.aircraft.icao24.toUpperCase()} · {report.experiment.scenario.replaceAll('_',' ')} · {report.observation_range.count} {isDemo ? 'synthetic baseline observations' : 'recorded observations'} · {report.observation_range.first} to {report.observation_range.last}</p><p className="text-xs text-orange-300">{report.simulated_changes.length} observations modified in simulation</p><p className="text-xs">Triggered detectors: {report.detector_comparison.filter(x => x.modified_window_flags > 0).map(x => x.detector).join(', ') || 'none in modified window'}</p><p className="text-xs text-slate-400">Missing evidence: {report.missing_evidence.join('; ')}</p><p className="text-xs text-slate-400">{report.limitations.join(' ')}</p><p className="text-xs font-mono text-slate-500">Reproduce: {report.reproducibility.endpoint} · {report.reproducibility.experiment_hash}</p><button onClick={() => downloadJson(report, `airguard-investigation-${run.id}.json`)} className="text-xs text-cyan-300 underline">Export complete report JSON</button></>}</section>}
    {report && <ReplayReportValues report={report} />}
    {evaluation && <section className="rounded border border-slate-700 bg-slate-900/50 p-4"><h3 className="text-sm font-semibold text-cyan-200">Controlled scenario evaluation</h3><p className="text-xs text-amber-300">Synthetic modifications only. These metrics do not measure real-world spoofing detection.</p><div className="grid grid-cols-2 md:grid-cols-5 gap-2 mt-2 text-xs">{['run_count','aircraft_count','sample_count','controlled_detection_rate','unmodified_flag_rate','precision','recall','false_positive_rate','pr_auc','abstention_rate','mean_detection_delay_seconds'].map(key => <div key={key} className="border border-slate-700 p-2"><span className="block text-slate-500">{key.replaceAll('_',' ')}</span>{evaluation[key] === null || evaluation[key] === undefined ? 'Not established' : String(evaluation[key])}</div>)}</div><p className="mt-2 text-xs text-slate-500">{String(evaluation.reason ?? '')}</p></section>}
    <section className="rounded border border-slate-700 bg-slate-900/50 p-4 space-y-2 text-xs"><h3 className="text-sm font-semibold text-cyan-200">Labeled evaluation</h3><p className="text-slate-400">Supply documented labels for saved run observations as JSON. Independent external review requires an Ed25519 signature from an operator-configured trusted reviewer key. A valid signature identifies the signer; it does not prove label accuracy or scientific ground truth.</p><textarea aria-label="Labeled evaluation JSON" className="w-full min-h-24 bg-slate-950 border border-slate-600 p-2 font-mono" placeholder={'{"label_origin":"controlled_synthetic","dataset_reference":"...","labels":[{"run_id":1,"track":"modified","index":2,"anomalous":true,"rationale":"..."}]}'} value={labelPayload} onChange={e => setLabelPayload(e.target.value)}/><button disabled={!labelPayload.trim()} onClick={evaluateLabels} className="border border-cyan-700 px-3 py-1 text-cyan-200 disabled:opacity-40">Evaluate supplied labels</button>{labelResult && <><p>Scope: {String(labelResult.scope)} · usable: {String(labelResult.usable_count)} · abstentions: {String(labelResult.abstention_count)}</p><p>Precision: {labelResult.precision == null ? 'Unavailable' : String(labelResult.precision)} · recall: {labelResult.recall == null ? 'Unavailable' : String(labelResult.recall)} · false-positive rate: {labelResult.false_positive_rate == null ? 'Unavailable' : String(labelResult.false_positive_rate)} · PR-AUC: {labelResult.pr_auc == null ? 'Unavailable' : String(labelResult.pr_auc)}</p><p className="text-amber-300">{(labelResult.limitations as string[] || []).join(' ')}</p><button onClick={() => downloadJson(labelResult, 'airguard-labeled-evaluation.json')} className="text-cyan-300 underline">Export labeled evaluation JSON</button></>}</section>
    {rows.length > 0 && <section className="rounded border border-slate-700 bg-slate-900/50 p-4 space-y-3"><h3 className="text-sm font-semibold text-cyan-200">Observation timeline and evidence</h3><div className="flex items-center gap-3"><button disabled={!run} onClick={() => setPlaying(!playing)} className="border border-cyan-700 px-3 py-1 text-xs disabled:opacity-40">{playing ? 'Pause' : 'Play'}</button><input aria-label="Observation index" className="w-full" type="range" min="0" max={rows.length - 1} value={Math.min(selected, rows.length - 1)} onChange={e => { setPlaying(false); setSelected(Number(e.target.value)); }}/></div>{analysis && <div className="flex flex-wrap gap-1">{rows.map((_, index) => { const flagged = analysis.detectors.some(detector => detector.modified[index]?.status === 'FLAG'); const changedHere = analysis.changed_observations.some(item => item.index === index); return <button key={index} aria-label={`Observation ${index + 1}${flagged ? ' flagged' : ''}${changedHere ? ' modified' : ''}`} onClick={() => { setPlaying(false); setSelected(index); }} className={`h-3 w-3 rounded-full ${index === selected ? 'ring-2 ring-white' : ''} ${flagged ? 'bg-rose-400' : changedHere ? 'bg-orange-400' : 'bg-slate-600'}`}/>; })}</div>}<p className="text-xs">Observation {selected + 1}/{rows.length} · {original?.received_at} · source {original?.source}</p>{analysis && <p className="text-xs text-orange-300">Changed fields: {analysis.changed_observations.find(item => item.index === selected)?.fields.join(', ') || 'none'} · triggered checks: {analysis.detectors.filter(item => item.modified[selected]?.status === 'FLAG').map(item => item.detector).join(', ') || 'none'}</p>}<div className="grid gap-3 md:grid-cols-2 text-xs"><div className="border border-cyan-900 p-3"><b className="text-cyan-300">{isDemo ? 'SYNTHETIC DEMO BASELINE' : 'ORIGINAL RECORDED'}</b><pre className="mt-2 whitespace-pre-wrap">{JSON.stringify(original, null, 2)}</pre></div><div className="border border-orange-900 p-3"><b className="text-orange-300">COUNTERFACTUAL · SIMULATED</b><pre className="mt-2 whitespace-pre-wrap">{changed ? JSON.stringify(changed, null, 2) : 'Run an experiment to compare'}</pre></div></div>{checks && <div className="grid gap-2 md:grid-cols-2">{Object.entries(checks).map(([name, check]) => <div key={name} className="border border-slate-700 p-2 text-xs"><b>{name.replaceAll('_',' ')}: {originalChecks?.[name]?.status ?? 'UNAVAILABLE'} → {check.status}</b><p className="text-slate-400">{check.reason || 'No rule violation'}</p>{check.evidence && <pre className="whitespace-pre-wrap text-slate-500">{JSON.stringify(check.evidence)}</pre>}</div>)}</div>}<p className="text-xs text-slate-400">Observed fields: {original?.data_quality?.observed_fields?.join(', ') || 'Not recorded'} · Missing fields: {original?.data_quality?.missing_fields?.join(', ') || 'None recorded'}</p></section>}
  </div>;
};
