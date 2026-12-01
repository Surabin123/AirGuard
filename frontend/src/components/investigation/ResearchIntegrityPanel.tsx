import React, { useEffect, useState } from 'react';
import { API_BASE, fetchWithAuth } from '../../services/api';

type RegionalEvent = { aircraft: string[]; start: string; end: string; rule_flags: string[]; interpretation: string };
type RegionalResult = { events: RegionalEvent[]; searched_observations: number; truncated: boolean; contains_synthetic: boolean; gnss_interference_status: string; gnss_interference_reason: string; limitations: string[] };
type Capabilities = { calibrated_receiver_feed: string; independent_provider_feed: string; second_provider_cross_check?: string; gnss_interference_sensor: string; reason: string };

const requestJson = async (path: string, options?: RequestInit) => {
  const response = await fetchWithAuth(`${API_BASE}/api/v1/integrity/${path}`, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed (HTTP ${response.status})`);
  return body;
};

export const ResearchIntegrityView: React.FC<{ capabilities: Capabilities | null; regional: RegionalResult | null; error?: string }> = ({ capabilities, regional, error }) => <div className="space-y-4 text-xs text-slate-300">
  {error && <p role="alert" className="border border-rose-700 bg-rose-950/40 p-3 text-rose-200">{error}</p>}
  <section className="rounded-xl border border-slate-700 bg-[#0b1220] p-4 space-y-2"><h3 className="text-sm font-semibold text-cyan-200">Independent evidence availability</h3>{capabilities ? <><p>Calibrated receivers: {capabilities.calibrated_receiver_feed} · independent providers: {capabilities.independent_provider_feed} · on-demand second-provider check: {capabilities.second_provider_cross_check ?? 'DISABLED'} · GNSS sensor: {capabilities.gnss_interference_sensor}</p><p className="text-slate-400">{capabilities.reason}</p></> : <p>Checking configured evidence sources…</p>}</section>
  <section className="rounded-xl border border-slate-700 bg-[#0b1220] p-4 space-y-2"><h3 className="text-sm font-semibold text-cyan-200">Regional anomaly co-occurrence</h3>{regional ? <><p>{regional.searched_observations} persisted observations searched{regional.truncated ? ' · result window truncated' : ''}{regional.contains_synthetic ? ' · INCLUDES SYNTHETIC FIXTURES' : ''}</p><p className="text-amber-300">GNSS interference: {regional.gnss_interference_status} · {regional.gnss_interference_reason}</p>{regional.events.length ? regional.events.map((event, index) => <div key={index} className="border-l-2 border-orange-500 pl-3"><b>{event.aircraft.map(icao => icao.toUpperCase()).join(', ')}</b> · {event.start} to {event.end}<p>Triggered checks: {event.rule_flags.join(', ')}</p><p className="text-slate-400">{event.interpretation}</p></div>) : <p>No qualifying co-occurrence in the selected window.</p>}{regional.limitations.map((item, index) => <p key={index} className="text-slate-500">{item}</p>)}</> : <p>Loading assessed observations…</p>}</section>
</div>;

export const ResearchIntegrityPanel: React.FC<{ canAnalyze: boolean }> = ({ canAnalyze }) => {
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);
  const [regional, setRegional] = useState<RegionalResult | null>(null);
  const [includeSynthetic, setIncludeSynthetic] = useState(false);
  const [method, setMethod] = useState<'source-consistency' | 'receiver-consistency' | 'gnss-signal-consistency'>('source-consistency');
  const [payload, setPayload] = useState('');
  const [result, setResult] = useState<Record<string, unknown> | null>(null);
  const [providerIcao24, setProviderIcao24] = useState('');
  const [providerResult, setProviderResult] = useState<Record<string, unknown> | null>(null);
  const [providerError, setProviderError] = useState('');
  const [error, setError] = useState('');
  useEffect(() => { requestJson('capabilities').then(setCapabilities).catch(err => setError(String(err))); }, []);
  useEffect(() => { requestJson(`regional-cooccurrence?include_synthetic=${includeSynthetic}`).then(setRegional).catch(err => setError(String(err))); }, [includeSynthetic]);
  const analyze = async () => {
    try {
      const parsed = JSON.parse(payload);
      const value = await requestJson(method, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(parsed) });
      setResult(value); setError('');
    } catch (err) { setResult(null); setError(String(err)); }
  };
  const exportResult = () => {
    if (!result) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' }));
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = `airguard-${method}-analysis.json`; anchor.click(); URL.revokeObjectURL(url);
  };
  const checkProvider = async () => {
    const icao24 = providerIcao24.trim().toLowerCase();
    if (!/^[0-9a-f]{6}$/.test(icao24)) { setProviderResult(null); setProviderError('Enter a six-character ICAO24 address.'); return; }
    try { setProviderError(''); setProviderResult(await requestJson(`provider-corroboration/${icao24}`)); }
    catch (err) { setProviderResult(null); setProviderError(String(err)); }
  };
  const placeholder = method === 'source-consistency' ? '{"observations": [...]}' : method === 'receiver-consistency' ? '{"aircraft": {...}, "receivers": [...]}' : '{"sensors": [...]}';
  return <div className="space-y-4"><ResearchIntegrityView capabilities={capabilities} regional={regional} error={error}/><section className="rounded-xl border border-slate-700 bg-[#0b1220] p-4 text-xs text-slate-300 space-y-2"><h3 className="text-sm font-semibold text-cyan-200">On-demand provider position cross-check</h3><p className="text-slate-400">When enabled by the operator, this sends only the ICAO24 you enter to ADSB.lol and compares its fresh position with AirGuard’s latest persisted non-synthetic position. Provider receiver coverage may overlap. It is not independent ground truth and never changes alerts.</p><div className="flex flex-wrap gap-2"><input aria-label="ICAO24 for provider cross-check" value={providerIcao24} onChange={e => setProviderIcao24(e.target.value)} maxLength={6} placeholder="a1b2c3" className="bg-slate-950 border border-slate-600 p-2 font-mono"/><button onClick={checkProvider} disabled={!providerIcao24.trim()} className="border border-cyan-700 px-3 py-1 text-cyan-200 disabled:opacity-40">Check second provider</button></div>{providerError && <p role="alert" className="text-rose-300">{providerError}</p>}{providerResult && <><p>Status: {String(providerResult.status)}</p><pre className="max-h-64 overflow-auto whitespace-pre-wrap text-slate-400">{JSON.stringify(providerResult, null, 2)}</pre></>}</section><div className="rounded-xl border border-slate-700 bg-[#0b1220] p-4 text-xs text-slate-300 space-y-2"><h3 className="text-sm font-semibold text-cyan-200">Check supplied independent evidence</h3><p className="text-slate-400">Submit documented source/receiver evidence or GNSS C/N0 measurements with calibrated baselines. AirGuard checks consistency or signal degradation; it cannot authenticate caller-supplied provenance or attribute the cause to interference.</p><label className="block"><input type="checkbox" checked={includeSynthetic} onChange={e => setIncludeSynthetic(e.target.checked)} className="mr-2"/>Include synthetic fixtures in regional view</label>{canAnalyze ? <><select aria-label="Integrity check type" className="bg-slate-950 border border-slate-600 p-2" value={method} onChange={e => { setMethod(e.target.value as typeof method); setResult(null); }}><option value="source-consistency">Independent source positions</option><option value="receiver-consistency">Calibrated receiver ranges</option><option value="gnss-signal-consistency">GNSS signal measurements</option></select><textarea aria-label="Integrity evidence JSON" className="w-full min-h-32 bg-slate-950 border border-slate-600 p-2 font-mono" value={payload} onChange={e => setPayload(e.target.value)} placeholder={placeholder}/><button onClick={analyze} disabled={!payload.trim()} className="border border-cyan-700 px-3 py-1 text-cyan-200 disabled:opacity-40">Analyze supplied evidence</button>{result && <><p>Status: {String(result.status)}</p><pre className="max-h-64 overflow-auto whitespace-pre-wrap text-slate-400">{JSON.stringify(result, null, 2)}</pre><button onClick={exportResult} className="text-cyan-300 underline">Export analysis JSON</button></>}</> : <p>Analyst access is required to submit evidence.</p>}</div></div>;
};
