import { useEffect, useState } from 'react';
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { fetchAircraftHistory, type AircraftHistoryObservation } from '../../services/api';

export function AircraftHistoryPanel({ icao24 }: { icao24: string }) {
  const [rows, setRows] = useState<AircraftHistoryObservation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    setLoading(true); setError('');
    fetchAircraftHistory(icao24, 200).then(data => { if (current) setRows([...data].reverse()); }).catch(err => { if (current) setError(err instanceof Error ? err.message : 'History is unavailable'); }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [icao24]);
  const data = rows.map(row => ({ ...row, time: new Date(row.received_at).toLocaleTimeString(), altitude: row.altitude_m, speed: row.velocity_ms, heading: row.heading_deg, trust: row.trust_score }));
  const chart = (title: string, field: 'altitude' | 'speed' | 'heading' | 'trust', color: string, unit: string) => <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3"><h4 className="mb-2 text-xs font-semibold text-slate-300">{title}</h4><div className="h-48"><ResponsiveContainer width="100%" height="100%"><LineChart data={data}><CartesianGrid stroke="#1e293b"/><XAxis dataKey="time" tick={{ fill: '#64748b', fontSize: 10 }}/><YAxis tick={{ fill: '#64748b', fontSize: 10 }} unit={unit}/><Tooltip contentStyle={{ background: '#0b1220', border: '1px solid #334155' }}/><Line type="monotone" dataKey={field} stroke={color} dot={false} connectNulls={false}/></LineChart></ResponsiveContainer></div></div>;
  return <section className="space-y-4 rounded-xl border border-slate-800 bg-[#0b1220] p-4 text-slate-100"><header><h3 className="text-sm font-bold uppercase tracking-wide">Stored Aircraft History</h3><p className="mt-1 text-xs text-slate-400">Non-synthetic persisted observations for {icao24.toUpperCase()}. Units are metres, metres per second, degrees and detector-derived trust.</p></header>{loading ? <p className="p-8 text-center text-sm text-slate-400">Loading stored observations…</p> : error ? <p role="alert" className="rounded border border-rose-800 bg-rose-950/30 p-3 text-sm text-rose-300">{error}</p> : rows.length < 2 ? <p className="rounded border border-slate-800 p-5 text-sm text-slate-400">{rows.length ? 'Only one stored observation is available; a trend cannot be plotted.' : 'No stored non-synthetic history is available for this aircraft.'}</p> : <><p className="text-xs text-slate-500">{rows.length} observations · {new Date(rows[0].received_at).toLocaleString()} to {new Date(rows.at(-1)!.received_at).toLocaleString()}</p><div className="grid gap-3 md:grid-cols-2">{chart('Altitude (m)', 'altitude', '#22d3ee', '')}{chart('Speed (m/s)', 'speed', '#38bdf8', '')}{chart('Heading (°)', 'heading', '#a78bfa', '°')}{chart('Trust score', 'trust', '#34d399', '')}</div></>}</section>;
}
