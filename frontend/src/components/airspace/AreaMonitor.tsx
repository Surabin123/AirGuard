import React, { useEffect, useMemo, useRef, useState } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { Flight } from '../../types';
import { aircraftInArea, validArea, type MonitorArea } from '../../utils/areaMonitor';
import { deleteSurveillanceZone, fetchSurveillanceZoneEvents, fetchSurveillanceZones, saveSurveillanceZone, saveSurveillanceZoneEvent, type SurveillanceZoneEvent } from '../../services/api';

interface Props {
  flights: Flight[];
  userId: number | string;
  onInvestigate: (icao: string) => void;
  canManage?: boolean;
}

const presets = [
  { name: 'Delhi', latitude: 28.61, longitude: 77.21 },
  { name: 'Mumbai', latitude: 19.08, longitude: 72.88 },
  { name: 'Bengaluru', latitude: 12.97, longitude: 77.59 },
];
const initial = { name: '', latitude: '', longitude: '', radiusKm: '50' };
const input = 'rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100';
const button = 'rounded-lg border border-slate-600 px-3 py-2 text-sm hover:bg-slate-700';

export function AreaMonitor({ flights, onInvestigate, canManage = false }: Props) {
  const [areas, setAreas] = useState<MonitorArea[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [loadingZones, setLoadingZones] = useState(true);
  const [form, setForm] = useState(initial);
  const [editing, setEditing] = useState<string | null>(null);
  const [message, setMessage] = useState('');
  const [page, setPage] = useState(0);
  const mapHost = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  const overlayRef = useRef<L.LayerGroup | null>(null);
  const previousInside = useRef<Record<string, Set<string>>>({});
  const [activity, setActivity] = useState<SurveillanceZoneEvent[]>([]);
  const reloadZones = async () => {
    setLoadingZones(true);
    try {
      const saved = await fetchSurveillanceZones();
      const mapped = saved.map(zone => ({ id: String(zone.id), zoneId: zone.id, name: zone.name, latitude: zone.latitude, longitude: zone.longitude, radiusKm: zone.radius_km, isActive: zone.is_active }));
      setAreas(mapped);
      setSelected(current => mapped.some(zone => zone.id === current) ? current : mapped.find(zone => zone.isActive)?.id ?? mapped[0]?.id ?? null);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Could not load saved zones.'); }
    finally { setLoadingZones(false); }
  };
  useEffect(() => { void reloadZones(); }, []);
  const area = areas.find(a => a.id === selected);
  const matches = useMemo(() => area ? aircraftInArea(flights, area) : [], [flights, area]);
  useEffect(() => {
    if (!area?.zoneId) { setActivity([]); return; }
    let active = true;
    void fetchSurveillanceZoneEvents(area.zoneId).then(events => { if (active) setActivity(events); }).catch(err => { if (active) setMessage(err instanceof Error ? err.message : 'Could not load zone events.'); });
    return () => { active = false; };
  }, [area?.zoneId]);
  useEffect(() => {
    if (!area || !mapHost.current) return;
    const map = L.map(mapHost.current, { zoomControl: true, attributionControl: true }).setView([area.latitude, area.longitude], Math.max(4, Math.min(12, Math.round(12 - Math.log2(area.radiusKm / 5)))));
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 18, attribution: '&copy; OpenStreetMap contributors' }).addTo(map);
    mapRef.current = map;
    overlayRef.current = L.layerGroup().addTo(map);
    return () => { map.remove(); mapRef.current = null; overlayRef.current = null; };
  }, [area?.id]);
  useEffect(() => {
    if (!area || !mapRef.current || !overlayRef.current) return;
    const map = mapRef.current;
    overlayRef.current.clearLayers();
    const boundary = L.circle([area.latitude, area.longitude], { radius: area.radiusKm * 1000, color: '#06b6d4', fillColor: '#0891b2', fillOpacity: 0.08, weight: 2 }).addTo(overlayRef.current);
    L.circleMarker([area.latitude, area.longitude], { radius: 6, color: '#67e8f9', fillColor: '#0891b2', fillOpacity: 1 }).bindTooltip(`${area.name} centre`).addTo(overlayRef.current);
    matches.forEach(({ flight }) => L.circleMarker([flight.lat, flight.lng], { radius: 5, color: flight.status === 'critical' ? '#fb7185' : flight.status === 'suspicious' ? '#fbbf24' : '#34d399', fillOpacity: 0.9 }).bindTooltip(`${flight.callsign || flight.id.toUpperCase()} · ${flight.id.toUpperCase()}`).on('click', () => onInvestigate(flight.id)).addTo(overlayRef.current!));
    map.fitBounds(boundary.getBounds(), { padding: [12, 12], maxZoom: 12 });
  }, [area, matches, onInvestigate]);
  useEffect(() => {
    if (!area?.zoneId) return;
    const current = new Set(matches.map(match => match.flight.id));
    const previous = previousInside.current[area.id];
    if (previous) {
      const changes = [
        ...[...current].filter(icao => !previous.has(icao)).map(icao => ({ icao, kind: 'ENTRY' as const })),
        ...[...previous].filter(icao => !current.has(icao)).map(icao => ({ icao, kind: 'EXIT' as const })),
      ];
      if (changes.length && canManage) void Promise.all(changes.map(change => saveSurveillanceZoneEvent(area.zoneId!, { icao24: change.icao, kind: change.kind, observed_at: new Date().toISOString() })))
        .then(events => setActivity(previousEvents => [...events, ...previousEvents].sort((a, b) => b.observed_at.localeCompare(a.observed_at)).slice(0, 30)))
        .catch(err => setMessage(err instanceof Error ? err.message : 'Could not save zone events.'));
    }
    previousInside.current[area.id] = current;
  }, [area?.id, matches, canManage]);
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    const next: MonitorArea = {
      id: editing ?? crypto.randomUUID(), name: form.name.trim(),
      latitude: form.latitude.trim() ? Number(form.latitude) : NaN,
      longitude: form.longitude.trim() ? Number(form.longitude) : NaN,
      radiusKm: form.radiusKm.trim() ? Number(form.radiusKm) : NaN,
    };
    if (!validArea(next)) { setMessage('Enter a name, valid coordinates and a radius from 1 to 1,000 km.'); return; }
    try {
      const existing = areas.find(item => item.id === editing);
      const saved = await saveSurveillanceZone({ name: next.name, latitude: next.latitude, longitude: next.longitude, radius_km: next.radiusKm, is_active: existing ? Boolean(existing.isActive) : true }, existing?.zoneId);
      setMessage('Zone saved to the operator account.'); await reloadZones();
      setSelected(String(saved.id)); setEditing(null); setForm(initial); setPage(0);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Could not save zone.'); }
  };
  const activate = async (zone: MonitorArea) => {
    setSelected(zone.id); setPage(0);
    if (!canManage || !zone.zoneId || zone.isActive) return;
    try { await saveSurveillanceZone({ name: zone.name, latitude: zone.latitude, longitude: zone.longitude, radius_km: zone.radiusKm, is_active: true }, zone.zoneId); await reloadZones(); }
    catch (err) { setMessage(err instanceof Error ? err.message : 'Could not activate zone.'); }
  };
  const edit = (a: MonitorArea) => {
    setEditing(a.id); setForm({ name: a.name, latitude: String(a.latitude), longitude: String(a.longitude), radiusKm: String(a.radiusKm) });
    setMessage('');
  };
  return <section className="space-y-5 text-slate-100">
    <header><h2 className="text-2xl font-bold">Area monitor</h2>
      <p className="text-sm text-slate-400">Choose a centre and a search radius to see aircraft reported nearby. The radius is measured from that centre, not from your own location. Zones persist on the operator account.</p></header>
    <div className="grid gap-5 lg:grid-cols-[minmax(250px,1fr)_2fr]">
      {canManage && <form onSubmit={submit} className="space-y-3 rounded-xl border border-slate-700 bg-slate-900 p-4">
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
      </form>}
      <div className="space-y-4 rounded-xl border border-slate-700 bg-slate-900 p-4">
        <h3 className="font-semibold">Saved areas</h3>
        {loadingZones && <p className="text-sm text-slate-400">Loading saved zones…</p>}
        {!loadingZones && !areas.length && <p className="text-sm text-slate-400">Save an area to start viewing nearby aircraft.</p>}
        {areas.map(a => <div key={a.id} className="flex flex-wrap items-center gap-2">
          <button className={`${button} ${selected === a.id ? 'border-cyan-400 text-cyan-300' : ''}`}
            onClick={() => { void activate(a); }}>{a.name} · {a.radiusKm} km {a.isActive ? '· ACTIVE' : ''}</button>
          {canManage && <button className={button} onClick={() => edit(a)}>Edit</button>}
          {canManage && <button className={button} onClick={async () => {
            if (!a.zoneId) return;
            try { await deleteSurveillanceZone(a.zoneId); await reloadZones(); if (selected === a.id) setSelected(null); if (editing === a.id) { setEditing(null); setForm(initial); } }
            catch (err) { setMessage(err instanceof Error ? err.message : 'Could not delete zone.'); }
          }}>Delete</button>}
        </div>)}
        {area && <>
          <div className="border-t border-slate-700 pt-4">
            <h3 className="text-lg font-semibold">{area.name} · {matches.length} live aircraft · {matches.filter(({ flight }) => flight.status === 'suspicious' || flight.status === 'critical').length} detector-flagged</h3>
            <p className="text-xs text-slate-400">Within {area.radiusKm} km of {area.latitude}, {area.longitude}. Updates with the live feed.</p>
          </div>
          <div ref={mapHost} aria-label={`${area.name} zone map`} className="h-72 w-full overflow-hidden rounded-lg border border-slate-700 bg-slate-950" />
          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3"><h4 className="text-sm font-semibold">Recent zone activity</h4>{activity.slice(0, 8).map(event => <p key={event.id} className="mt-1 text-xs text-slate-300"><span className={event.kind === 'ENTRY' ? 'text-emerald-300' : 'text-amber-300'}>{event.kind}</span> · {event.icao24.toUpperCase()} · {new Date(event.observed_at).toLocaleString()}</p>)}{activity.length === 0 && <p className="mt-1 text-xs text-slate-500">No entry or exit transitions observed since this zone was opened.</p>}</div>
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
