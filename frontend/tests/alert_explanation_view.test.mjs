import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
const { AlertExplanationView } = await server.ssrLoadModule('/src/components/threats/AlertExplanationPanel.tsx');

const props = { data: null, loading: false, error: '', attaching: false, attachedCaseIds: [], canAttach: false, onAttach: () => {} };
const render = changes => renderToStaticMarkup(React.createElement(AlertExplanationView, { ...props, ...changes }));

test('loading state is announced', () => {
  assert.match(render({ loading: true }), /Loading alert evidence/);
  assert.match(render({ loading: true }), /role="status"/);
});

test('empty state explains absence of data', () => {
  assert.match(render({}), /No explanation is available for this alert/);
});

test('error state is announced', () => {
  const html = render({ error: 'Alert explanation request failed (HTTP 404)' });
  assert.match(html, /role="alert"/);
  assert.match(html, /HTTP 404/);
});

test('populated state displays source observation and rule threshold', () => {
  const data = {
    alert_id: 7, icao24: 'a1b2c3', callsign: 'TEST', detected_at: '2026-11-01T00:00:00Z',
    observation_timestamp: '2026-11-01T00:00:00Z', trigger_observation_id: 11,
    is_synthetic: true, source: 'test_synthetic', detector_version: 'rules-v2',
    heuristic_risk_index: 0.8, severity: 'HIGH', severity_basis: 'Test fixture only',
    assessment_status: 'REVIEW_REQUIRED', summary: 'Synthetic test anomaly',
    evidence_state: 'OBSERVED', interpretation: 'Test fixture interpretation',
    rules: [{ rule_id: 'rule_climb_rate', title: 'Vertical rate', outcome: 'FLAG', evidence_state: 'OBSERVED',
      measurements: [{ field: 'abs_vertical_rate_ms', observed_value: 60, value_state: 'OBSERVED', unit: 'm/s', operator: '>', threshold: 50, threshold_state: 'OBSERVED' }],
      persisted_evidence: { abs_vertical_rate_ms: 60 }, observation_id: 11, interpretation: 'Synthetic fixture boundary' }],
    supporting_evidence: ['Synthetic fixture support'], conflicting_evidence: [],
    unavailable_evidence: ['Synthetic fixture lacks independent source'],
    additional_evidence_needed: ['Independent source'], replay_run_ids: [3], case_ids: [],
    provenance: { alert_reference: 'alerts:7', observation_reference: 'aircraft_states:11', assessment_reference: null },
    timeline: [{ id: 11, timestamp: '2026-11-01T00:00:00Z', role: 'TRIGGER', source: 'test_synthetic',
      is_synthetic: true, latitude: 20, longitude: 77, altitude_m: 1000, velocity_ms: 200,
      vertical_rate_ms: 60, observed_fields: ['vertical_rate'], missing_fields: [], reference: 'aircraft_states:11' }],
  };
  const html = render({ data, onOpenReplay: () => {} });
  assert.match(html, /Vertical rate/);
  assert.match(html, /60 m\/s &gt; 50 m\/s/);
  assert.match(html, /aircraft_states:11/);
  assert.match(html, /Open related Evidence Replay #3/);
  assert.match(html, /Recorded trajectory around the alert/);
});

await server.close();
