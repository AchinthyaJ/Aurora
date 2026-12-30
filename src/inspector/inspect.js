'use strict';
const byId = id => document.getElementById(id);
const data = JSON.parse(byId('data').textContent);
const text = value => typeof value === 'string' ? value.slice(0, 4000) : '';
byId('description').textContent = data.note || 'No description provided.';
byId('environment').textContent = JSON.stringify(data.environment, null, 2);
byId('dependencies').textContent = data.comparison || 'No comparable library inventory.';
byId('limits').textContent = data.limits;
let failures = [];
for (const event of data.events) {
  const line = [Number.isFinite(event?.t_s) ? event.t_s + 's' : '—',
    text(event?.kind), text(event?.status), text(event?.detail)].join('  ');
  const entry = document.createElement('li');
  entry.textContent = line;
  byId('events').append(entry);
  if (['FAILED','INTERRUPTED','TIMED_OUT'].includes(event?.status)) failures.push(line);
}
if (!data.events.length) byId('events').textContent = 'No events recorded.';
byId('failures').textContent = failures.join('\n') || 'No failure event recorded.';
const samples = data.resources?.samples;
for (const [key, label] of [['cpu_ms', 'CPU time (ms)'], ['peak_rss_kib', 'Peak RSS (KiB)']]) {
  const points = Array.isArray(samples) ? samples.slice(0,3600).filter(s =>
    Number.isFinite(s?.t_ms) && s.t_ms >= 0 && Number.isFinite(s[key]) && s[key] >= 0) : [];
  if (!points.length) continue;
  const peak = Math.max(...points.map(p => p[key]));
  const end = Math.max(...points.map(p => p.t_ms));
  const title = document.createElement('p');
  title.textContent = label + ' · max ' + peak + ' over ' + end / 1000 + 's';
  const graph = document.createElement('canvas');
  graph.width = 560; graph.height = 92;
  const ctx = graph.getContext('2d');
  ctx.strokeStyle = '#07776c'; ctx.lineWidth = 3; ctx.beginPath();
  for (const p of points) ctx.lineTo(6 + 548 * (p.t_ms / (end || 1)), 86 - 80 * (p[key] / (peak || 1)));
  ctx.stroke();
  byId('resources').append(title, graph);
}
if (!byId('resources').childElementCount) byId('resources').textContent = 'No resource samples.';
for (const file of data.images) {
  if (!/^shot-[0-9]{3}\.png$/.test(file)) continue;
  const image = new Image();
  image.alt = file; image.src = file;
  byId('shots').append(image);
}
if (!data.images.length) byId('shots').textContent = 'No screenshots shared.';
window.webkit?.messageHandlers?.aurora?.postMessage({capability: 'app.ready'});
