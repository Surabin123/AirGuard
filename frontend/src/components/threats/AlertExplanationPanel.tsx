import React, { useEffect, useMemo, useState } from 'react';
import type { AlertExplanation } from '../../types';
import { attachAlertExplanation, fetchAlertExplanation } from '../../services/api';

interface Props {
  alertId: number;
  canAttach: boolean;
  onOpenReplay?: (runId: number) => void;
}

const label = (value: string) => value.replaceAll('_', ' ').toLowerCase();

export const AlertExplanationPanel: React.FC<Props> = ({ alertId, canAttach, onOpenReplay }) => {
  const [data, setData] = useState<AlertExplanation | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [attaching, setAttaching] = useState(false);
  const [attachedCaseIds, setAttachedCaseIds] = useState<number[]>([]);

  useEffect(() => {
    let active = true;
    setData(null);
    setLoading(true);
    setError('');
    setAttachedCaseIds([]);
    fetchAlertExplanation(alertId).then(value => {
      if (active) setData(value);
    }).catch(err => {
      if (active) setError(err instanceof Error ? err.message : 'Explanation unavailable');
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [alertId]);

  const attach = async (caseId: number) => {
    setAttaching(true);
    setError('');
    try {
      await attachAlertExplanation(alertId, caseId);
      setAttachedCaseIds(ids => [...ids, caseId]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not attach explanation');
    } finally {
      setAttaching(false);
    }
  };

  return <AlertExplanationView data={data} loading={loading} error={error} attaching={attaching} attachedCaseIds={attachedCaseIds} canAttach={canAttach} onOpenReplay={onOpenReplay} onAttach={attach} />;
};

interface ViewProps {
  data: AlertExplanation | null;
  loading: boolean;
  error: string;
  attaching: boolean;
  attachedCaseIds: number[];
  canAttach: boolean;
  onOpenReplay?: (runId: number) => void;
  onAttach: (caseId: number) => void;
}

export const AlertExplanationView: React.FC<ViewProps> = ({ data, loading, error, attaching, attachedCaseIds, canAttach, onOpenReplay, onAttach }) => {
  const trajectory = useMemo(() => {
    const rows = data?.timeline ?? [];
    if (!rows.length) return null;
    const minLat = Math.min(...rows.map(row => row.latitude));
    const maxLat = Math.max(...rows.map(row => row.latitude));
    const minLon = Math.min(...rows.map(row => row.longitude));
    const maxLon = Math.max(...rows.map(row => row.longitude));
    const points = rows.map(row => ({
      id: row.id,
      role: row.role,
      x: 16 + 388 * (row.longitude - minLon) / (maxLon - minLon || 1),
      y: 104 - 88 * (row.latitude - minLat) / (maxLat - minLat || 1),
    }));
    return { points, line: points.map(point => `${point.x},${point.y}`).join(' ') };
  }, [data]);

  return <section aria-label="Evidence-based alert explanation" className="border border-slate-700 bg-[#080e19] p-3 sm:p-4 space-y-4 text-xs text-slate-300">
    <div className="flex flex-wrap items-start justify-between gap-2 border-b border-slate-700 pb-2">
      <div><h3 className="text-sm font-semibold text-cyan-200">Evidence-based explanation</h3><p className="text-slate-500">Persisted detector evidence · observation references · explicit gaps</p></div>
      {data && <span className="text-amber-300 font-mono">{data.evidence_state.replaceAll('_', ' ')}</span>}
    </div>
    {loading && <p role="status">Loading alert evidence…</p>}
    {error && <p role="alert" className="text-rose-300">{error}</p>}
    {!loading && !error && !data && <p>No explanation is available for this alert.</p>}
    {data && <>
      <div className="space-y-1">
        <p><b className="text-slate-100">Alert #{data.alert_id}</b> · {data.callsign || data.icao24.toUpperCase()} · {data.icao24.toUpperCase()} · {data.severity} triage</p>
        <p>Detected {new Date(data.detected_at).toLocaleString()} · observation {data.observation_timestamp || 'unavailable'} · {data.source || 'source unavailable'}</p>
        <p className="text-slate-100">{data.summary}</p>
        <p className="text-slate-400">{data.interpretation}</p>
      </div>

      <div className="space-y-2"><h4 className="font-semibold text-slate-100">Rules and measurements</h4>
        {data.rules.map(rule => <div key={rule.rule_id} className="border-l-2 border-slate-600 pl-3 py-1">
          <div className="flex flex-wrap gap-2 items-baseline"><b className="text-slate-100">{rule.title}</b><code className="text-slate-500">{rule.rule_id}</code><span className={rule.outcome === 'FLAG' ? 'text-rose-300' : rule.outcome === 'PASS' ? 'text-cyan-300' : 'text-amber-300'}>{rule.outcome}</span><span className="text-slate-500">{rule.evidence_state.replaceAll('_', ' ')}</span></div>
          {rule.measurements.map(measurement => <p key={measurement.field} className="font-mono text-slate-300">{label(measurement.field)} ({label(measurement.value_state)}): {measurement.observed_value ?? 'unavailable'} {measurement.unit} {measurement.operator} {measurement.threshold ?? 'historical threshold unavailable'} {measurement.threshold === null ? '' : measurement.unit}</p>)}
          <p className="text-slate-500">{rule.interpretation}</p>
          <details><summary className="cursor-pointer text-cyan-300">Stored rule evidence</summary><pre className="whitespace-pre-wrap overflow-wrap-anywhere mt-1 text-slate-400">{JSON.stringify(rule.persisted_evidence, null, 2)}</pre></details>
        </div>)}
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        <div><h4 className="font-semibold text-cyan-200">Supporting</h4>{data.supporting_evidence.length ? <ul className="list-disc pl-4 space-y-1">{data.supporting_evidence.map(item => <li key={item}>{item}</li>)}</ul> : <p>No rule-specific supporting evidence is stored.</p>}</div>
        <div><h4 className="font-semibold text-amber-200">Constraining or conflicting</h4>{data.conflicting_evidence.length ? <ul className="list-disc pl-4 space-y-1">{data.conflicting_evidence.map(item => <li key={item}>{item}</li>)}</ul> : <p>No independent contradictory observation is stored.</p>}</div>
      </div>

      <div><h4 className="font-semibold text-amber-200">Unavailable evidence</h4><ul className="list-disc pl-4 space-y-1">{data.unavailable_evidence.map(item => <li key={item}>{item}</li>)}</ul><p className="mt-2 text-slate-500">To strengthen this assessment: {data.additional_evidence_needed.join('; ')}.</p></div>

      <div className="space-y-2"><h4 className="font-semibold text-slate-100">Observation timeline</h4>
        {trajectory && <svg role="img" aria-label="Recorded trajectory around the alert" viewBox="0 0 420 120" className="w-full h-28 bg-slate-950 border border-slate-800"><polyline points={trajectory.line} fill="none" stroke="#67e8f9" strokeWidth="2"/>{trajectory.points.map(point => <circle key={point.id} cx={point.x} cy={point.y} r={point.role === 'TRIGGER' ? 5 : 3} fill={point.role === 'TRIGGER' ? '#fb7185' : '#67e8f9'}/>)}</svg>}
        {data.timeline.length ? <div className="overflow-x-auto"><table className="w-full text-left"><thead><tr className="text-slate-500 border-b border-slate-700"><th className="py-1 pr-3">UTC observation</th><th className="pr-3">Role</th><th className="pr-3">Position</th><th>Reference</th></tr></thead><tbody>{data.timeline.map(row => <tr key={row.id} className="border-b border-slate-800"><td className="py-1 pr-3 whitespace-nowrap">{row.timestamp}</td><td className="pr-3">{row.role}</td><td className="pr-3 whitespace-nowrap">{row.latitude.toFixed(4)}, {row.longitude.toFixed(4)}</td><td className="font-mono">{row.reference}</td></tr>)}</tbody></table></div> : <p>No source observations are available for this alert.</p>}
      </div>

      <div className="flex flex-wrap gap-3 border-t border-slate-700 pt-3">
        {data.replay_run_ids.map(id => <button key={id} onClick={() => onOpenReplay?.(id)} disabled={!onOpenReplay} className="text-cyan-300 underline disabled:text-slate-600">Open related Evidence Replay #{id}</button>)}
        {canAttach && data.case_ids.map(id => <button key={id} onClick={() => onAttach(id)} disabled={attaching || attachedCaseIds.includes(id)} className="text-cyan-300 underline disabled:text-slate-600">{attachedCaseIds.includes(id) ? `Attached to case #${id}` : `Attach to case #${id}`}</button>)}
      </div>
      <details className="text-slate-500"><summary className="cursor-pointer">Technical provenance</summary><pre className="whitespace-pre-wrap mt-1">{JSON.stringify({ provenance: data.provenance, detector_version: data.detector_version, assessment_status: data.assessment_status, severity_basis: data.severity_basis, heuristic_risk_index: data.heuristic_risk_index, is_synthetic: data.is_synthetic }, null, 2)}</pre></details>
    </>}
  </section>;
};
