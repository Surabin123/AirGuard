import React, { useMemo, useState } from 'react';
import type { Flight } from '../../types';
import { aircraftInArea, validArea, type MonitorArea } from '../../utils/areaMonitor';

interface Props {
  flights: Flight[];
  userId: number | string;
  onInvestigate: (icao: string) => void;
}

const presets = [
  { name: 'Delhi', latitude: 28.61, longitude: 77.21 },
  { name: 'Mumbai', latitude: 19.08, longitude: 72.88 },
  { name: 'Bengaluru', latitude: 12.97, longitude: 77.59 },
];
const initial = { name: '', latitude: '', longitude: '', radiusKm: '50' };
const input = 'rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100';
const button = 'rounded-lg border border-slate-600 px-3 py-2 text-sm hover:bg-slate-700';

function loadAreas(key: string): MonitorArea[] {
  try {
    const data: unknown = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(data) ? data.filter((a): a is MonitorArea =>
      a && typeof a.id === 'string' && typeof a.name === 'string' && validArea(a)) : [];
  } catch { return []; }
}

export function AreaMonitor({ flights, userId, onInvestigate }: Props) {
  const key = `airguard:areas:${userId}`;
  const [areas, setAreas] = useState<MonitorArea[]>(() => loadAreas(key));
  const [selected, setSelected] = useState<string | null>(() => areas[0]?.id ?? null);
  const [form, setForm] = useState(initial);
  const [editing, setEditing] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [page, setPage] = useState(0);
  const area = areas.find(a => a.id === selected);
  const matches = useMemo(() => area ? aircraftInArea(flights, area) : [], [flights, area]);
  const save = (next: MonitorArea[]) => {
    try { localStorage.setItem(key, JSON.stringify(next)); }
    catch { setMessage('Browser storage unavailable. Changes will last only this session.'); }
    setAreas(next);
  };
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const next: MonitorArea = {
      id: editing ?? crypto.randomUUID(), name: form.name.trim(),
      latitude: form.latitude.trim() ? Number(form.latitude) : NaN,
      longitude: form.longitude.trim() ? Number(form.longitude) : NaN,
      radiusKm: form.radiusKm.trim() ? Number(form.radiusKm) : NaN,
    };
    if (!validArea(next)) { setMessage('Enter a name, valid coordinates and a radius from 1 to 1,000 km.'); return; }
    setMessage('Area saved.'); save(editing ? areas.map(a => a.id === editing ? next : a) : [...areas, next]);
    setSelected(next.id); setEditing(null); setForm(initial); setPage(0);
  };
  const edit = (a: MonitorArea) => {
    setEditing(a.id); setForm({ name: a.name, latitude: String(a.latitude), longitude: String(a.longitude), radiusKm: String(a.radiusKm) });
    setMessage('');
  };
  return <section className="space-y-5 text-slate-100">
    <header><h2 className="text-2xl font-bold">Area monitor</h2>
      <p className="text-sm text-slate-400">Choose a centre and a search radius to see aircraft reported nearby. The radius is measured from that centre, not from your own location. Areas are saved in this browser.</p></header>
    <div className="grid gap-5 lg:grid-cols-[minmax(250px,1fr)_2fr]">
      <form onSubmit={submit} className="space-y-3 rounded-xl border border-slate-700 bg-slate-900 p-4">
        <h3 className="font-semibold">{editing ? 'Edit area' : 'Create an area'}</h3>
        <label className="block text-sm">Quick location
          <select className={`${input} mt-1 w-full`} defaultValue="" onChange={e => {
            const p = presets.find(item => item.name === e.target.value);
            if (p) setForm(f => ({ ...f, name: p.name, latitude: String(p.latitude), longitude: String(p.longitude) }));
          }}>
            <option value="">Choose a city or enter coordinates</option>
            {presets.map(p => <option key={p.name}>{p.name}</option>)}
          </select>
        </label>
        <p className="text-xs text-amber-200">The quick location sets the city-centre coordinates. An area name such as “Colaba” is only a label; enter Colaba’s coordinates to centre the search there.</p>
        {(['name', 'latitude', 'longitude', 'radiusKm'] as const).map(field =>
          <label key={field} className="block text-sm">{({ name: 'Area name', latitude: 'Latitude', longitude: 'Longitude', radiusKm: 'Radius (km)' })[field]}
            <input className={`${input} mt-1 w-full`} value={form[field]} required
              type={field === 'name' ? 'text' : 'number'} step={field === 'name' ? undefined : 'any'}
              min={field === 'latitude' ? -90 : field === 'longitude' ? -180 : field === 'radiusKm' ? 1 : undefined}
              max={field === 'latitude' ? 90 : field === 'longitude' ? 180 : field === 'radiusKm' ? 1000 : undefined}
              onChange={e => setForm(f => ({ ...f, [field]: e.target.value }))} />
          </label>)}
        <p className="text-xs text-slate-400">50 km is the editable search radius around the coordinates above. It is not the distance to the area from you.</p>
        <button className="rounded-lg bg-cyan-500 px-4 py-2 text-sm font-bold text-slate-950" type="submit">Save area</button>
        {editing && <button type="button" className={`ml-2 ${button}`} onClick={() => { setEditing(null); setForm(initial); }}>Cancel</button>}
        <p role="status" className="text-sm text-cyan-300">{message}</p>
      </form>
      <div className="space-y-4 rounded-xl border border-slate-700 bg-slate-900 p-4">
        <h3 className="font-semibold">Saved areas</h3>
        {!areas.length && <p className="text-sm text-slate-400">Save an area to start viewing nearby aircraft.</p>}
        {areas.map(a => <div key={a.id} className="flex flex-wrap items-center gap-2">
          <button className={`${button} ${selected === a.id ? 'border-cyan-400 text-cyan-300' : ''}`}
            onClick={() => { setSelected(a.id); setPage(0); }}>{a.name} · {a.radiusKm} km</button>
          <button className={button} onClick={() => edit(a)}>Edit</button>
          <button className={button} onClick={() => {
            const next = areas.filter(item => item.id !== a.id); save(next);
            if (selected === a.id) { setSelected(next[0]?.id ?? null); setPage(0); }
            if (editing === a.id) { setEditing(null); setForm(initial); }
          }}>Delete</button>
        </div>)}
        {area && <>
          <div className="border-t border-slate-700 pt-4">
            <h3 className="text-lg font-semibold">{area.name} · {matches.length} live aircraft</h3>
            <p className="text-xs text-slate-400">Within {area.radiusKm} km of {area.latitude}, {area.longitude}. Updates with the live feed.</p>
          </div>
          {!matches.length && <p className="text-sm text-slate-400">No live reports in this area right now. Coverage depends on the provider.</p>}
          {matches.slice(page * 20, (page + 1) * 20).map(({ flight, distance }) =>
            <div key={flight.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 py-2">
              <span>{flight.callsign || flight.id.toUpperCase()} <span className="text-sm text-slate-400">· {distance.toFixed(1)} km</span></span>
              <button className={button} onClick={() => onInvestigate(flight.id)}>View aircraft</button>
            </div>)}
          {matches.length > 20 && <div className="flex items-center gap-3">
            <button className={button} disabled={page === 0} onClick={() => setPage(p => p - 1)}>Previous</button>
            <span>{page + 1} / {Math.ceil(matches.length / 20)}</span>
            <button className={button} disabled={(page + 1) * 20 >= matches.length} onClick={() => setPage(p => p + 1)}>Next</button>
          </div>}
        </>}
      </div>
    </div>
  </section>;
}
