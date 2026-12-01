import React, { useEffect, useState } from 'react';
import { API_BASE, fetchWithAuth } from '../../services/api';

type TimelineItem = { id?: number; observation_id?: number; timestamp: string; source?: string; is_synthetic?: boolean; role?: string; measurements?: Record<string, number | null>; rule_flags?: Record<string, boolean | null> };
type InvestigationReport = { title: string; report_type: 'aircraft' | 'alert'; aircraft: { icao24: string; callsign?: string | null }; observation_range: { first: string | null; last: string | null; count: number }; evidence_timeline: TimelineItem[]; triggered_rules: Array<string | { rule_id: string; measurements?: Array<{ field: string; observed_value: number | null; threshold: number | null; unit: string }> }>; missing_evidence: string[]; limitations: string[]; reproducibility: { evidence_hash: string }; alert?: { id: number; summary: string; is_synthetic: boolean }; alerts?: Array<{ alert_id: number; reason: string; rules_triggered: string[] }> };

export const InvestigationReportView: React.FC<{ report: InvestigationReport; onExport?: () => void }> = ({ report, onExport }) => <section aria-label="Investigation report" className="rounded-xl border border-slate-700 bg-[#0b1220] p-5 space-y-4 text-xs text-slate-300">
  <div className="flex flex-wrap justify-between gap-2 border-b border-slate-700 pb-3"><div><h3 className="text-base font-semibold text-cyan-200">{report.title}</h3><p>{report.aircraft.callsign || report.aircraft.icao24.toUpperCase()} · {report.aircraft.icao24.toUpperCase()}</p></div>{onExport && <button onClick={onExport} className="self-start border border-cyan-700 px-3 py-1 text-cyan-200">Export report JSON</button>}</div>
  <div className="grid gap-2 sm:grid-cols-3"><p><b>Observations</b><br/>{report.observation_range.count}</p><p><b>First report</b><br/>{report.observation_range.first || 'Unavailable'}</p><p><b>Last report</b><br/>{report.observation_range.last || 'Unavailable'}</p></div>
  {report.alert && <p className="border-l-2 border-amber-500 pl-3">Alert #{report.alert.id} · {report.alert.is_synthetic ? 'SYNTHETIC' : 'PERSISTED OBSERVATION'} · {report.alert.summary}</p>}
  <div><h4 className="font-semibold text-slate-100">Triggered rules</h4><p>{report.triggered_rules.map(rule => typeof rule === 'string' ? rule : `${rule.rule_id}: ${rule.measurements?.map(m => `${m.field} ${m.observed_value ?? 'unavailable'} ${m.unit} > ${m.threshold ?? 'threshold unavailable'}`).join(', ') || 'measurement unavailable'}`).join('; ') || 'None recorded'}</p></div>
  <div><h4 className="font-semibold text-slate-100">Evidence timeline</h4><div className="mt-2 max-h-72 overflow-y-auto space-y-2">{report.evidence_timeline.map((item, index) => <div key={`${item.observation_id ?? item.id ?? index}-${index}`} className="border-l border-slate-600 pl-3"><b>{item.timestamp}</b> · observation {item.observation_id ?? item.id ?? 'unavailable'} · {item.is_synthetic ? 'SYNTHETIC' : 'RECORDED'} · {item.source || 'source unavailable'}{item.role && <span> · {item.role}</span>}{item.measurements && <p className="text-slate-400">{Object.entries(item.measurements).map(([field, value]) => `${field}: ${value ?? 'unavailable'}`).join(' · ')}</p>}{item.rule_flags && <p className="text-slate-400">{Object.entries(item.rule_flags).filter(([, flag]) => flag).map(([name]) => name).join(', ') || 'No rule flags at this observation'}</p>}</div>)}</div></div>
  {report.alerts && <div><h4 className="font-semibold text-slate-100">Related alerts</h4>{report.alerts.length ? report.alerts.map(alert => <p key={alert.alert_id}>#{alert.alert_id} · {alert.rules_triggered.join(', ') || 'combined signal'} · {alert.reason}</p>) : <p>No alerts linked to the observations in this report.</p>}</div>}
  <div><h4 className="font-semibold text-slate-100">Missing evidence</h4>{report.missing_evidence.map((item, index) => <p key={index}>• {item}</p>)}</div>
  <div><h4 className="font-semibold text-slate-100">Limitations</h4>{report.limitations.map((item, index) => <p key={index}>• {item}</p>)}</div>
  <p className="font-mono text-slate-500 break-all">Evidence hash: {report.reproducibility.evidence_hash}</p>
</section>;

export const InvestigationReportPanel: React.FC<{ aircraftIcao?: string; alertId?: number }> = ({ aircraftIcao, alertId }) => {
  const [report, setReport] = useState<InvestigationReport | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let active = true;
    setReport(null); setError(''); setLoading(true);
    const path = alertId != null ? `alerts/${alertId}` : `aircraft/${encodeURIComponent(aircraftIcao || '')}`;
    fetchWithAuth(`${API_BASE}/api/v1/investigation-reports/${path}`).then(async response => {
      if (!response.ok) throw new Error(`Report unavailable (HTTP ${response.status})`);
      return response.json();
    }).then(value => { if (active) setReport(value); }).catch(err => { if (active) setError(String(err)); }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [aircraftIcao, alertId]);
  const exportReport = () => {
    if (!report) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = `airguard-${report.report_type}-report-${alertId ?? aircraftIcao}.json`; anchor.click(); URL.revokeObjectURL(url);
  };
  if (loading) return <p role="status" className="text-xs text-slate-400">Loading persisted investigation report…</p>;
  if (error) return <p role="alert" className="text-xs text-rose-300">{error}</p>;
  return report ? <InvestigationReportView report={report} onExport={exportReport} /> : <p className="text-xs text-slate-400">No report is available.</p>;
};
