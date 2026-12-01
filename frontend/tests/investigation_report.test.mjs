import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
const { InvestigationReportView } = await server.ssrLoadModule('/src/components/investigation/InvestigationReportPanel.tsx');

test('aircraft report shows persisted measurements, missing evidence, and export', () => {
  const report = { title: 'AirGuard aircraft investigation report', report_type: 'aircraft', aircraft: { icao24: 'a1b2c3', callsign: 'SYNTEST' }, observation_range: { first: '2026-09-01T00:00:00Z', last: '2026-09-01T00:00:20Z', count: 3 }, evidence_timeline: [{ observation_id: 3, timestamp: '2026-09-01T00:00:20Z', source: 'synthetic_test_fixture', is_synthetic: true, measurements: { vertical_rate_ms: 60 }, rule_flags: { climb_rate: true } }], triggered_rules: ['rule_climb_rate'], missing_evidence: ['Source field heading is absent'], limitations: ['Synthetic fixture only'], reproducibility: { evidence_hash: 'abc' }, alerts: [] };
  const html = renderToStaticMarkup(React.createElement(InvestigationReportView, { report, onExport: () => {} }));
  assert.match(html, /SYNTHETIC/);
  assert.match(html, /vertical_rate_ms: 60/);
  assert.match(html, /Source field heading is absent/);
  assert.match(html, /Export report JSON/);
});

test('alert report displays the stored threshold', () => {
  const report = { title: 'AirGuard alert investigation report', report_type: 'alert', aircraft: { icao24: 'a1b2c3' }, observation_range: { first: null, last: null, count: 0 }, evidence_timeline: [], triggered_rules: [{ rule_id: 'rule_trajectory_turn', measurements: [{ field: 'turn_rate_deg_s', observed_value: 9, threshold: 3, unit: 'deg/s' }] }], missing_evidence: ['Independent receiver evidence'], limitations: ['Behavior anomaly only'], reproducibility: { evidence_hash: 'abc' }, alert: { id: 7, summary: 'Synthetic test turn', is_synthetic: true } };
  const html = renderToStaticMarkup(React.createElement(InvestigationReportView, { report }));
  assert.match(html, /turn_rate_deg_s 9 deg\/s &gt; 3/);
  assert.match(html, /Alert #7/);
  assert.match(html, /Behavior anomaly only/);
});

await server.close();
