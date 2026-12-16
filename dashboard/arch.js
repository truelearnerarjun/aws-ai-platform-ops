// Live architecture map. Built as SVG from data so nodes can be lit by status
// (running vs parked) and traced during a chaos run.

const NS = 'http://www.w3.org/2000/svg';

// Rows: delivery (y 36), runtime (VPC y 134-300), AI loop (y 346), ops plane (y 442)
const NODES = [
  // Delivery
  { id: 'gh', x: 16, y: 36, w: 150, h: 56, t: 'GitHub', s: 'push and pull request', lane: 'always' },
  { id: 'gha', x: 200, y: 36, w: 170, h: 56, t: 'GitHub Actions', s: 'OIDC, AI plan review', lane: 'always', ai: true },
  { id: 'cp', x: 404, y: 36, w: 170, h: 56, t: 'CodePipeline', s: 'CodeBuild validate, plan, apply', lane: 'always' },
  { id: 'tf', x: 608, y: 36, w: 160, h: 56, t: 'Terraform', s: 'bootstrap, platform, demo', lane: 'always' },
  { id: 's3', x: 802, y: 36, w: 142, h: 56, t: 'S3 state', s: 'encrypted, native lock', lane: 'always' },
  // Runtime
  { id: 'net', x: 16, y: 186, w: 150, h: 56, t: 'Visitors', s: 'public internet', lane: 'demo' },
  { id: 'alb', x: 236, y: 186, w: 150, h: 56, t: 'ALB + WAF', s: 'health checks, rate limit', lane: 'demo' },
  { id: 'ecs1', x: 440, y: 150, w: 220, h: 52, t: 'ECS Fargate task', s: 'ap-southeast-2a', lane: 'demo' },
  { id: 'ecs2', x: 440, y: 226, w: 220, h: 52, t: 'ECS Fargate task', s: 'ap-southeast-2b', lane: 'demo' },
  { id: 'rem', x: 760, y: 186, w: 184, h: 56, t: 'Guarded remediation', s: 'scale out, rollback, redeploy', lane: 'always' },
  // AI incident loop
  { id: 'cw', x: 16, y: 346, w: 150, h: 56, t: 'CloudWatch alarms', s: '5xx, latency, CPU', lane: 'always' },
  { id: 'eb', x: 200, y: 346, w: 150, h: 56, t: 'EventBridge', s: 'alarm state change', lane: 'always' },
  { id: 'sfn', x: 384, y: 346, w: 170, h: 56, t: 'Step Functions', s: 'incident responder', lane: 'always' },
  { id: 'bedrock', x: 588, y: 346, w: 200, h: 56, t: 'Claude on Bedrock', s: 'Haiku 4.5 chat and RCA', lane: 'always', ai: true },
  // Ops plane
  { id: 'cf', x: 16, y: 442, w: 150, h: 56, t: 'CloudFront + S3', s: 'this console', lane: 'always' },
  { id: 'api', x: 200, y: 442, w: 150, h: 56, t: 'Lambda Ops API', s: 'ChatOps, chaos, demo', lane: 'always' },
  { id: 'ddb', x: 384, y: 442, w: 170, h: 56, t: 'DynamoDB', s: 'aiops-events', lane: 'always' },
  { id: 'sns', x: 588, y: 442, w: 200, h: 56, t: 'SNS email', s: 'incident reports', lane: 'always' },
];

const EDGES = [
  { id: 'gh-gha', d: 'M166 64H200' },
  { id: 'gha-cp', d: 'M370 64H404' },
  { id: 'cp-tf', d: 'M574 64H608' },
  { id: 'tf-s3', d: 'M768 64H802' },
  { id: 'tf-vpc', d: 'M640 92V134', dash: true, label: { x: 648, y: 118, t: 'provisions' } },
  { id: 'net-alb', d: 'M166 214H236', lane: 'demo' },
  { id: 'alb-ecs1', d: 'M386 206C412 206 414 176 440 176', lane: 'demo' },
  { id: 'alb-ecs2', d: 'M386 222C412 222 414 252 440 252', lane: 'demo' },
  { id: 'vpc-cw', d: 'M300 300C300 326 140 318 140 346', lane: 'demo', label: { x: 306, y: 318, t: 'metrics' } },
  { id: 'cw-eb', d: 'M166 374H200' },
  { id: 'eb-sfn', d: 'M350 374H384' },
  { id: 'sfn-bedrock', d: 'M554 374H588' },
  { id: 'bedrock-rem', d: 'M788 374C852 374 852 300 852 242' },
  { id: 'rem-ecs', d: 'M760 214H660', label: { x: 690, y: 206, t: 'ECS API' } },
  { id: 'sfn-ddb', d: 'M469 402V442', label: { x: 476, y: 427, t: 'record' } },
  { id: 'sfn-sns', d: 'M520 402C520 424 640 420 652 442' },
  { id: 'cf-api', d: 'M166 470H200', label: { x: 172, y: 462, t: '/api' } },
  { id: 'api-ddb', d: 'M350 470H384' },
  { id: 'api-chaos', d: 'M330 442C330 426 367 428 367 412V318C367 308 362 303 356 300', dash: true, lane: 'demo', label: { x: 374, y: 322, t: 'chaos' } },
];

// Which nodes and edges each Chaos Lab step traces.
export const TRACE = {
  inject: { nodes: ['cf', 'api', 'alb', 'ecs1', 'ecs2'], edges: ['cf-api', 'api-chaos', 'alb-ecs1', 'alb-ecs2'] },
  alarm: { nodes: ['ecs1', 'ecs2', 'cw', 'eb'], edges: ['vpc-cw', 'cw-eb'] },
  analyze: { nodes: ['eb', 'sfn', 'bedrock'], edges: ['eb-sfn', 'sfn-bedrock'] },
  remediate: { nodes: ['bedrock', 'rem', 'ecs1', 'ecs2'], edges: ['bedrock-rem', 'rem-ecs'] },
  resolved: { nodes: ['sfn', 'ddb', 'sns'], edges: ['sfn-ddb', 'sfn-sns'] },
};

function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text != null) node.textContent = text;
  return node;
}

let root;
const nodeEls = new Map();
const edgeEls = new Map();

export function mountArch(container) {
  root = svg('svg', {
    viewBox: '0 0 960 516',
    class: 'arch',
    role: 'img',
    'aria-labelledby': 'arch-title arch-desc',
  });
  root.append(
    svg('title', { id: 'arch-title' }, 'Architecture of aws-ai-platform-ops'),
    svg('desc', { id: 'arch-desc' },
      'GitHub pushes run GitHub Actions with OIDC and an AI plan review, then CodePipeline and CodeBuild apply Terraform layers with state in encrypted S3. '
      + 'Terraform provisions a VPC across two availability zones with an Application Load Balancer and WAF in front of ECS Fargate tasks. '
      + 'CloudWatch alarms flow through EventBridge to a Step Functions incident responder that asks Claude on Bedrock for a root cause, '
      + 'runs a guarded remediation against ECS, records the event in DynamoDB and emails a report through SNS. '
      + 'This console is served by CloudFront from S3 and calls a Lambda Ops API.'),
  );

  const defs = svg('defs');
  const marker = svg('marker', { id: 'arrow', viewBox: '0 0 8 8', refX: '7', refY: '4', markerWidth: '7', markerHeight: '7', orient: 'auto-start-reverse' });
  marker.append(svg('path', { d: 'M0 0L8 4L0 8z', class: 'arrowhead' }));
  defs.append(marker);
  root.append(defs);

  // Lane captions
  [
    { y: 24, t: 'Delivery' },
    { y: 126, t: 'Runtime, demo layer' },
    { y: 334, t: 'AI incident loop' },
    { y: 430, t: 'Ops plane' },
  ].forEach((l) => root.append(svg('text', { x: 16, y: l.y, class: 'lane' }, l.t)));

  // VPC boundary
  const vpc = svg('g', { class: 'vpc', 'data-lane': 'demo' });
  vpc.append(
    svg('rect', { x: 214, y: 134, width: 466, height: 166, rx: 14 }),
    svg('text', { x: 666, y: 292, 'text-anchor': 'end', class: 'vpc-label' }, 'VPC, 2 AZ, public subnets'),
  );
  root.append(vpc);
  nodeEls.set('vpc', vpc);

  const edgeLayer = svg('g', { class: 'edges' });
  EDGES.forEach((e) => {
    const g = svg('g', { class: `edge${e.dash ? ' dashed' : ''}`, 'data-lane': e.lane || 'always' });
    g.append(svg('path', { d: e.d, class: 'edge-line', 'marker-end': 'url(#arrow)' }));
    g.append(svg('path', { d: e.d, class: 'edge-flow' }));
    if (e.label) g.append(svg('text', { x: e.label.x, y: e.label.y, class: 'edge-label' }, e.label.t));
    edgeLayer.append(g);
    edgeEls.set(e.id, g);
  });
  root.append(edgeLayer);

  const nodeLayer = svg('g', { class: 'nodes' });
  NODES.forEach((n) => {
    const g = svg('g', { class: `node${n.ai ? ' ai' : ''}`, 'data-lane': n.lane, 'data-id': n.id });
    g.append(svg('rect', { x: n.x, y: n.y, width: n.w, height: n.h, rx: 9, class: 'node-box' }));
    g.append(svg('circle', { cx: n.x + 14, cy: n.y + 19, r: 3.5, class: 'node-lamp' }));
    g.append(svg('text', { x: n.x + 26, y: n.y + 24, class: 'node-t' }, n.t));
    g.append(svg('text', { x: n.x + 14, y: n.y + 43, class: 'node-s' }, n.s));
    if (n.ai) g.append(svg('text', { x: n.x + n.w - 12, y: n.y + 24, 'text-anchor': 'end', class: 'node-ai' }, 'Claude'));
    nodeLayer.append(g);
    nodeEls.set(n.id, g);
  });
  root.append(nodeLayer);

  container.replaceChildren(root);
}

// demoUp: true, false or null (unknown)
export function setDemoLive(demoUp) {
  if (!root) return;
  root.dataset.demo = demoUp === true ? 'up' : demoUp === false ? 'down' : 'unknown';
}

export function setApiLive(ok) {
  if (!root) return;
  root.dataset.api = ok ? 'up' : 'down';
}

// steps: map of step -> 'done' | 'active' | 'skipped' | ...
export function traceSteps(states) {
  if (!root) return;
  const hotNodes = new Set();
  const hotEdges = new Set();
  const doneNodes = new Set();
  const doneEdges = new Set();
  let any = false;
  for (const [step, state] of Object.entries(states || {})) {
    const t = TRACE[step];
    if (!t) continue;
    if (state === 'active') {
      any = true;
      t.nodes.forEach((n) => hotNodes.add(n));
      t.edges.forEach((e) => hotEdges.add(e));
    } else if (state === 'done') {
      any = true;
      t.nodes.forEach((n) => doneNodes.add(n));
      t.edges.forEach((e) => doneEdges.add(e));
    }
  }
  root.classList.toggle('tracing', any);
  nodeEls.forEach((g, id) => {
    g.classList.toggle('hot', hotNodes.has(id));
    g.classList.toggle('traced', doneNodes.has(id) && !hotNodes.has(id));
  });
  edgeEls.forEach((g, id) => {
    g.classList.toggle('hot', hotEdges.has(id));
    g.classList.toggle('traced', doneEdges.has(id) && !hotEdges.has(id));
  });
}
