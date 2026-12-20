import { JSDOM } from 'jsdom';

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: 'http://localhost:3000/',
  pretendToBeVisual: true,
});
const g = globalThis as any;
g.window = dom.window;
g.document = dom.window.document;
Object.defineProperty(g, 'navigator', { value: dom.window.navigator, configurable: true, writable: true });
g.HTMLElement = dom.window.HTMLElement;
g.Element = dom.window.Element;
g.Node = dom.window.Node;
g.Event = dom.window.Event;
g.MouseEvent = dom.window.MouseEvent;
g.KeyboardEvent = dom.window.KeyboardEvent;
g.getComputedStyle = dom.window.getComputedStyle;
g.localStorage = dom.window.localStorage;
g.MutationObserver = dom.window.MutationObserver;
g.requestAnimationFrame = (cb: FrameRequestCallback) => setTimeout(() => cb(Date.now()), 0);
g.cancelAnimationFrame = (id: any) => clearTimeout(id);
g.IS_REACT_ACT_ENVIRONMENT = true;

const React = (await import('react')).default;
const { createRoot } = await import('react-dom/client');
const { act } = await import('react');
const { AnalyticsView } = await import('../src/components/views/AnalyticsView.tsx');
const h = React.createElement;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const routers = [
  ['R1', 0], ['R2', 0], ['R3', 0], ['R4', 0],
  ['R5', 1], ['R6', 1], ['R7', 2], ['R8', 3], ['R9', 3], ['R10', 3],
] as Array<[string, number]>;
const links = [
  ['R1', 'R2', 20, 0], ['R1', 'R3', 8, 0], ['R1', 'R4', 30, 0],
  ['R2', 'R4', 10, 0], ['R2', 'R7', 10, 2], ['R3', 'R4', 10, 0],
  ['R3', 'R5', 12, 1], ['R4', 'R7', 12, 2], ['R5', 'R6', 10, 1],
  ['R5', 'R8', 15, 3], ['R6', 'R7', 10, 2], ['R6', 'R9', 15, 3],
  ['R7', 'R10', 12, 2], ['R8', 'R9', 10, 3], ['R8', 'R10', 18, 3],
  ['R9', 'R10', 10, 3],
] as Array<[string, string, number, number]>;
const devices = routers.map(([id, area], i) => ({
  id, name: id, type: 'router' as const, x: 80 + (i % 5) * 160, y: 80 + Math.floor(i / 5) * 140,
  ipAddress: '', subnetMask: '', gateway: '', interfaces: [],
  ospfArea: area,
  cliConfig: { hostname: id, history: [] }, status: 'running' as const,
}));
const cables = links.map(([from, to, cost, area], i) => ({
  id: `c${i + 1}`, fromDeviceId: from, fromPort: 'Gi0/0', toDeviceId: to, toPort: 'Gi0/0',
  controlPoint: null, status: 'active' as const, cableType: 'straight-through' as const,
  addressClass: 'C' as const, ospfArea: area, cost,
}));

const topology = {
  routers: routers.map(([id, area]) => ({ id, name: id, type: 'router', area })),
  links: links.map(([source, target, cost, area], i) => ({
    id: `l${i + 1}`, source, target, cost, area, address_class: 'C',
  })),
};
const deployed = await fetch('http://127.0.0.1:8000/api/lab/deploy', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ topology, wait_seconds: 120 }),
});
console.log('DEPLOY', deployed.status, (await deployed.text()).slice(0, 160));

console.log('DEVICES', devices.length, devices[0]?.type, devices[0]?.id);
const host = dom.window.document.createElement('div');
dom.window.document.body.appendChild(host);
const root = createRoot(host);
await act(async () => {
  root.render(h(AnalyticsView, { devices: devices as never, cables: cables as never }));
});
for (let i = 0; i < 25; i++) await act(async () => { await sleep(200); });
const text = (dom.window.document.body.textContent ?? '').replace(/\s+/g, ' ').trim();
const at = text.indexOf('Held-out model accuracy');
console.log('AT', at);
console.log(text.slice(Math.max(0, at - 250), at + 900));
const stats = await (await fetch('http://127.0.0.1:8000/api/dataset')).json();
console.log('API', stats.rf_evaluation?.accuracy_percent, stats.dqn_evaluation?.accuracy_percent);
console.log('EXPECT', stats.rf_evaluation?.accuracy_percent.toFixed(2), stats.dqn_evaluation?.accuracy_percent.toFixed(2));
root.unmount();
