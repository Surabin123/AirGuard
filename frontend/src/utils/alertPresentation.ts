export function formatAlertTime(detectedAt?: string, timestamp?: string): string {
  const value = detectedAt || timestamp;
  if (!value) return 'Time unavailable';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'Time unavailable' : date.toLocaleString();
}

export function explainAlertReason(reason: string): string {
  const altitude = reason.match(/on_ground=True.*?altitude of ([\d.]+)m/i);
  if (altitude) {
    return `The report marked the aircraft as on the ground at a reported altitude of ${altitude[1]} m. Altitude can be measured above sea level. Without local ground elevation, this alone cannot establish an inconsistency.`;
  }
  return reason;
}
