import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' });
const { ResearchIntegrityView, ResearchIntegrityPanel } = await server.ssrLoadModule('/src/components/investigation/ResearchIntegrityPanel.tsx');

test('unavailable independent evidence and GNSS attribution stay explicit', () => {
  const capabilities = { calibrated_receiver_feed: 'UNAVAILABLE', independent_provider_feed: 'UNAVAILABLE', gnss_interference_sensor: 'UNAVAILABLE', reason: 'Synthetic test fixture has no independent receiver data.' };
  const regional = { events: [], searched_observations: 0, truncated: false, contains_synthetic: false, gnss_interference_status: 'UNAVAILABLE', gnss_interference_reason: 'No GNSS sensor data', limitations: ['Co-occurrence cannot prove an attack.'] };
  const html = renderToStaticMarkup(React.createElement(ResearchIntegrityView, { capabilities, regional }));
  assert.match(html, /Calibrated receivers: UNAVAILABLE/);
  assert.match(html, /GNSS interference: UNAVAILABLE/);
  assert.match(html, /No qualifying co-occurrence/);
});

test('configured second-provider cross-check is distinct from independent ground truth', () => {
  const capabilities = { calibrated_receiver_feed: 'UNAVAILABLE', independent_provider_feed: 'UNAVAILABLE', second_provider_cross_check: 'ON_DEMAND_ENABLED', gnss_interference_sensor: 'UNAVAILABLE', reason: 'Provider coverage may overlap.' };
  const html = renderToStaticMarkup(React.createElement(ResearchIntegrityView, { capabilities, regional: null }));
  assert.match(html, /on-demand second-provider check: ON_DEMAND_ENABLED/);
  assert.match(html, /independent providers: UNAVAILABLE/);
});

test('analyst integrity panel offers the GNSS measurement evaluator', () => {
  const html = renderToStaticMarkup(React.createElement(ResearchIntegrityPanel, { canAnalyze: true }));
  assert.match(html, /GNSS signal measurements/);
  assert.match(html, /calibrated baselines/);
  assert.match(html, /cannot authenticate caller-supplied provenance/);
});

test('synthetic regional events are visibly marked', () => {
  const regional = { events: [{ aircraft: ['a1b2c3', 'd4e5f6'], start: '2026-09-01', end: '2026-09-01', rule_flags: ['trajectory_turn'], interpretation: 'Co-occurring behavior anomalies' }], searched_observations: 2, truncated: false, contains_synthetic: true, gnss_interference_status: 'UNAVAILABLE', gnss_interference_reason: 'No GNSS sensor data', limitations: [] };
  const html = renderToStaticMarkup(React.createElement(ResearchIntegrityView, { capabilities: null, regional }));
  assert.match(html, /INCLUDES SYNTHETIC FIXTURES/);
  assert.match(html, /A1B2C3, D4E5F6/);
});

await server.close();
