import React, { useCallback, useEffect, useRef, useState } from 'react';
import type { SourceHealthDetail } from '../../types';
import { API_BASE, fetchSourceHealthDetail, fetchWithAuth } from '../../services/api';

const descriptions: Record<SourceHealthDetail['current_freshness'], string> = {
  LIVE: 'A recent update has arrived from OpenSky.',
  REFRESHING: 'An update is being requested.',
  RECENT: 'Showing the latest received snapshot. Updates arrive on the provider polling schedule.',
  STALE: 'The latest snapshot is older than the expected update interval.',
  OFFLINE: 'No sufficiently recent update is available. Previously received data may still be shown.',
};

function ageLabel(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return 'Unknown';
  if (seconds < 60) return `${Math.round(seconds)} sec`;
  return `${Math.floor(seconds / 60)} min ${Math.floor(seconds % 60)} sec`;
}

export const SourceHealthCenter: React.FC = () => {
  const [source, setSource] = useState<SourceHealthDetail | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const busy = useRef(false);
  const mounted = useRef(true);

  const load = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const data = await fetchSourceHealthDetail();
      if (mounted.current) { setSource(data); setError(''); }
    } catch {
      if (mounted.current) setError('Could not load source status. Try again.');
    } finally { busy.current = false; }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void load();
    const timer = window.setInterval(() => { void load(); }, 30000);
    return () => { mounted.current = false; window.clearInterval(timer); };
  }, [load]);

  const requestUpdate = async () => {
    setRefreshing(true);
    setNotice('');
    try {
      const response = await fetchWithAuth(`${API_BASE}/api/v1/system/refresh`, { method: 'POST' });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.detail || 'Could not request an update.');
      }
      setNotice('Update requested. The status will change when OpenSky responds.');
      void load();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : 'Could not request an update.');
    } finally { setRefreshing(false); }
  };

  return (
    <section className="bg-[#0b1220] border border-slate-800 rounded-xl p-5 sm:p-6 text-slate-100 space-y-5">
      <header>
        <h2 className="text-2xl font-bold text-white">Data sources</h2>
        <p className="text-sm text-slate-400 mt-1">See where aircraft reports come from and how recently they arrived.</p>
      </header>
      {error && <p role="alert" className="text-rose-300">{error} <button onClick={() => void load()} className="underline">Retry</button></p>}
      {!source && !error && <p role="status" className="text-slate-400">Loading source status…</p>}
      {source && <>
        <div className="rounded-xl border border-slate-700 bg-slate-900/70 p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-lg font-semibold">OpenSky Network</h3>
            <span className={`rounded-full px-3 py-1 text-xs font-bold ${source.current_freshness === 'LIVE' || source.current_freshness === 'RECENT' ? 'bg-emerald-950 text-emerald-300' : 'bg-amber-950 text-amber-300'}`}>
              {source.current_freshness}
            </span>
          </div>
          <p className="text-sm text-slate-300">{descriptions[source.current_freshness] || descriptions.OFFLINE}</p>
          <p className="text-sm text-slate-400">Last successful update was {ageLabel(source.snapshot_age_seconds)} ago.</p>
          <div className="flex flex-wrap gap-3">
            <button onClick={() => void load()} className="rounded-lg border border-slate-600 px-3 py-2 text-sm">Refresh status</button>
            <button disabled={refreshing || source.refresh_in_progress || source.manual_refresh_pending}
              onClick={() => void requestUpdate()} className="rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-black disabled:opacity-50">
              {refreshing ? 'Requesting…' : 'Request new data'}
            </button>
          </div>
          {notice && <p role="status" className="text-sm text-sky-300">{notice}</p>}
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {[
            ['Reports received', source.records_received],
            ['Reports accepted', source.records_normalized],
            ['Reports rejected', source.records_rejected],
          ].map(([label, value]) => <div key={label} className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
            <div className="text-sm text-slate-400">{label}</div>
            <div className="text-xl font-semibold">{Number(value).toLocaleString()}</div>
          </div>)}
        </div>
        <p className="text-sm text-slate-400">OpenSky supplies reported aircraft positions, altitude and movement. Coverage and update times vary. A report can be incomplete or delayed.</p>
        <details className="rounded-lg border border-slate-800 p-4 text-sm text-slate-400">
          <summary className="cursor-pointer text-slate-200">Technical details</summary>
          <dl className="mt-3 space-y-1">
            <div>Source type · {source.provider_type}</div>
            <div>Last request · {source.request_status}</div>
            <div>Upstream status · {source.connection_status}</div>
            <div>Remaining request allowance · {source.rate_limit_remaining || 'Unknown'}</div>
            <div>{source.provenance_notice}</div>
          </dl>
        </details>
      </>}
    </section>
  );
};
