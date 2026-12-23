import assert from 'node:assert/strict';
import { test, after } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
after(() => server.close());
const { distanceKm, validArea, aircraftInArea } = await server.ssrLoadModule('/src/utils/areaMonitor.ts');
const { FlightExplorer } = await server.ssrLoadModule('/src/components/airspace/FlightExplorer.tsx');
const area = { id: '1', name: 'Delhi', latitude: 28.61, longitude: 77.21, radiusKm: 50 };

test('distance handles identical points and the date line', () => {
  assert.equal(distanceKm(0, 0, 0, 0), 0);
  assert.ok(Math.abs(distanceKm(0, 179, 0, -179) - 222.39) < 0.1);
});
test('area validation rejects invalid coordinates and radius', () => {
  assert.equal(validArea(area), true);
  assert.equal(validArea({ ...area, latitude: 91 }), false);
  assert.equal(validArea({ ...area, radiusKm: 0 }), false);
  assert.equal(validArea({ ...area, name: ' ' }), false);
});
test('only live real aircraft within the radius are returned, nearest first', () => {
  const base = { lat: 28.61, lng: 77.21, staleness_status: 'LIVE' };
  const flights = [
    { ...base, id: 'near' }, { ...base, id: 'far', lat: 28.8 },
    { ...base, id: 'outside', lat: 30 }, { ...base, id: 'stale', staleness_status: 'STALE' },
    { ...base, id: 'synthetic', is_synthetic: true },
  ];
  assert.deepEqual(aircraftInArea(flights, area).map(x => x.flight.id), ['near', 'far']);
});
test('flight explorer presents editable inputs and estimates', () => {
  const html = renderToStaticMarkup(React.createElement(FlightExplorer));
  assert.match(html, /Swap cities/);
  assert.match(html, /Estimated travel time/);
  assert.match(html, /type="range"/);
});
