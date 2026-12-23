import type { Flight } from '../types';

export interface MonitorArea {
  id: string;
  zoneId?: number;
  isActive?: boolean;
  name: string;
  latitude: number;
  longitude: number;
  radiusKm: number;
}

export function validArea(area: MonitorArea): boolean {
  return Boolean(area.name.trim()) && Number.isFinite(area.latitude) &&
    Math.abs(area.latitude) <= 90 && Number.isFinite(area.longitude) &&
    Math.abs(area.longitude) <= 180 && Number.isFinite(area.radiusKm) &&
    area.radiusKm >= 1 && area.radiusKm <= 1000;
}

export function distanceKm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const rad = Math.PI / 180;
  const a = Math.sin((lat2 - lat1) * rad / 2) ** 2 +
    Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin((lon2 - lon1) * rad / 2) ** 2;
  return 6371 * 2 * Math.asin(Math.sqrt(Math.min(1, Math.max(0, a))));
}

export function aircraftInArea(flights: Flight[], area: MonitorArea) {
  if (!validArea(area)) return [];
  return flights.filter(f => !f.is_synthetic && f.source !== 'regional_fallback' &&
    f.staleness_status === 'LIVE' && Number.isFinite(f.lat) && Number.isFinite(f.lng) &&
    Math.abs(f.lat) <= 90 && Math.abs(f.lng) <= 180)
    .map(flight => ({ flight, distance: distanceKm(area.latitude, area.longitude, flight.lat, flight.lng) }))
    .filter(item => item.distance <= area.radiusKm)
    .sort((a, b) => a.distance - b.distance);
}
