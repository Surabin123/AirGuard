import { useState } from 'react';
import { distanceKm } from '../../utils/areaMonitor';

const cities = [
  { name: 'Delhi', lat: 28.61, lng: 77.21 },
  { name: 'Mumbai', lat: 19.08, lng: 72.88 },
  { name: 'Bengaluru', lat: 12.97, lng: 77.59 },
  { name: 'Hyderabad', lat: 17.39, lng: 78.49 },
  { name: 'Kolkata', lat: 22.57, lng: 88.36 },
  { name: 'Chennai', lat: 13.08, lng: 80.27 },
];
const selectClass = 'block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2';

export function FlightExplorer() {
  const [origin, setOrigin] = useState(0);
  const [destination, setDestination] = useState(1);
  const [speed, setSpeed] = useState(800);
  const from = cities[origin], to = cities[destination];
  const distance = distanceKm(from.lat, from.lng, to.lat, to.lng);
  const minutes = Math.round(distance / speed * 60);
  return <section className="space-y-5 text-slate-100">
    <header><h2 className="text-2xl font-bold">Flight explorer</h2>
      <p className="text-sm text-slate-400">Explore how distance and cruising speed affect an illustrative journey.</p></header>
    <div className="max-w-xl space-y-4 rounded-xl border border-slate-700 bg-slate-900 p-5">
      {[{ label: 'From', value: origin, change: setOrigin }, { label: 'To', value: destination, change: setDestination }].map(field =>
        <label key={field.label} className="block text-sm">{field.label}
          <select className={selectClass} value={field.value} onChange={e => field.change(Number(e.target.value))}>
            {cities.map((city, index) => <option key={city.name} value={index}>{city.name}</option>)}
          </select>
        </label>)}
      <button className="rounded-lg border border-slate-600 px-3 py-2 text-sm" onClick={() => { setOrigin(destination); setDestination(origin); }}>Swap cities</button>
      <label className="block text-sm">Assumed speed · {speed} km/h
        <input className="mt-2 w-full accent-cyan-400" type="range" min="200" max="1000" step="10" value={speed}
          onChange={e => setSpeed(Number(e.target.value))} />
      </label>
      <div className="grid grid-cols-2 gap-3" aria-live="polite">
        <div className="rounded-lg bg-slate-950 p-3"><p className="text-xs text-slate-400">Direct distance</p><p className="text-xl font-bold">{Math.round(distance).toLocaleString()} km</p></div>
        <div className="rounded-lg bg-slate-950 p-3"><p className="text-xs text-slate-400">Estimated travel time</p><p className="text-xl font-bold">{Math.floor(minutes / 60)}h {minutes % 60}m</p></div>
      </div>
      <p className="text-xs text-slate-400">Illustration uses city coordinates and constant speed. Actual routes, wind, climb and descent are excluded.</p>
    </div>
  </section>;
}
