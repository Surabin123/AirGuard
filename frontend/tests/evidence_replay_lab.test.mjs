import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
const { EvidenceReplayLab, ReplayReportValues } = await server.ssrLoadModule('/src/components/airspace/EvidenceReplayLab.tsx');

test('offline entry states require a saved or signed recording and label simulation', () => {
  const html = renderToStaticMarkup(React.createElement(EvidenceReplayLab));
  assert.match(html, /Load fully synthetic offline demo/);
  assert.match(html, /Import signed recording/);
  assert.match(html, /simulated and never enters live aircraft or alert tables/);
  assert.match(html, /Run and save experiment/);
  assert.match(html, /disabled=""/);
});

test('report view shows recorded and simulated values with explicit labels', () => {
  const report = { aircraft: { source_kind: 'signed_recording_export' }, trajectory_comparison: [{ index: 2, timestamp: '2026-09-01T00:00:20Z', fields: { latitude: { recorded: 20.002, simulated: 20.502 } } }] };
  const html = renderToStaticMarkup(React.createElement(ReplayReportValues, { report }));
  assert.match(html, /Observation 3/);
  assert.match(html, /latitude: recorded 20.002/);
  assert.match(html, /simulated 20.502/);
});

test('synthetic demo report never labels baseline as recorded evidence', () => {
  const report = { aircraft: { source_kind: 'synthetic_demo' }, trajectory_comparison: [{ index: 0, timestamp: '2026-01-01T00:00:00Z', fields: { latitude: { recorded: 20, simulated: 20.5 } } }] };
  const html = renderToStaticMarkup(React.createElement(ReplayReportValues, { report }));
  assert.match(html, /synthetic baseline 20/);
  assert.doesNotMatch(html, /: recorded 20/);
});

await server.close();
