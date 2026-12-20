import { API_BASE } from "./config";

async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
  try {
    return await fetch(input, init);
  } catch (err) {
    const where = input || "this origin";
    const hint = API_BASE
      ? " Is the backend running on port 8000?"
      : " The server did not answer.";
    throw new Error(
      `Could not reach the API at ${where}.${hint} ` +
        `(${err instanceof Error ? err.message : String(err)})`
    );
  }
}

export interface Topology {
  devices: Array<{
    id: string;
    type: string;
    name?: string;
    x?: number;
    y?: number;
    ip_address?: string;
    gateway?: string;
  }>;
  links: Array<{
    source: string;
    target: string;
    source_ip?: string;
    source_subnet?: string;
    target_ip?: string;
    target_subnet?: string;
    cost?: number;
    bandwidth?: number;
    latency?: number;
    loss_probability?: number;
  }>;
  auto_ip?: boolean;
}

export interface AiRouteRecommendation {
  algorithm: string;
  best_route: string[];
  latency: number | null;
  confidence: number;
  hop_count: number;
  total_cost: number;
  metrics: Record<string, number | null>;
  path?: string[];
  model: string;
  quality_score: number;
  path_ranking: Array<Record<string, unknown>>;
  measurement_basis: string;
  measurement_note: string;
  training_basis: string;
  margin: number;
  measured?: Record<string, unknown> | null;
}

export async function uploadTopology(
  topology: Topology
): Promise<{ topology_id: string; status: string; validation: any }> {
  const response = await apiFetch(`${API_BASE}/upload-topology`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topology }),
  });
  if (!response.ok) throw new Error(`Failed to upload topology: ${response.statusText}`);
  return response.json();
}

export async function getAiRouteRecommendation(
  topologyId: string,
  source: string,
  destination: string
): Promise<AiRouteRecommendation> {
  const response = await apiFetch(`${API_BASE}/api/routing/recommend`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topology_id: topologyId, source, destination }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "route recommendation"));
  return response.json();
}


export interface LabDevice {
  id: string;
  name: string;
  type: "router" | "switch" | "pc" | string;
  status: string;
  container: string;
  addresses: Record<string, string>;
  neighbors: string[];
}

export interface LabLink {
  id: string;
  source: string;
  target: string;
  network: string;
  subnet: string;
  kind: "transit" | "lan";
  members: string[];
}

export interface LabStatus {
  online: boolean;
  device_count: number;
  link_count: number;
  transit_links: number;
  lan_links: number;
  devices: LabDevice[];
  links: LabLink[];
}

export interface MeasuredSegment {
  from: string;
  to: string;
  latency_ms: number | null;
  jitter_ms: number | null;
  packet_loss_percent: number | null;
  reachable: boolean;
  command: string;
}

export interface PathLink {
  container: string;
  interface: string;
  from: string;
  to: string;
  local_ip: string;
  subnet: string;
  kind: string;
  state: string;
  rx_packets: number;
  tx_packets: number;
  rx_bytes: number;
  tx_bytes: number;
  errors: number;
  dropped: number;
  queue_length: number;
  backlog_packets: number;
  qdisc_drops: number;
}

export interface RouteReport {
  path: string[];
  hop_count: number;
  basis: string;
  latency_ms: number | null;
  reachable: boolean;
  measured_segments: number;
  segments: MeasuredSegment[];
  hops: Array<{ hop: number; address: string | null; device: string | null; rtt_ms: number | null }>;
  links: PathLink[];
  computed: {
    bandwidth: number | null;
    bandwidth_basis: string;
    latency: number | null;
    latency_basis: string;
    packet_loss: number | null;
    total_cost: number;
    least_cost?: number | null;
    least_cost_path?: string[] | null;
    cost_gap?: number | null;
    modelled_hops: number;
    path_hops: number;
  };
}

export interface ComparisonRow {
  parameter: string;
  ospf: string;
  ai: string;
  dqn?: string;
  winner: "ospf" | "ai" | "dqn" | "tie" | "n/a";
  detail: string;
}

export interface SteerPlan {
  method: RoutingMethod;
  applicable: boolean;
  reason: string;
  already_in_effect?: boolean;
  device?: string;
  container?: string;
  interface?: string;
  subnet?: string;
  next_hop_device?: string;
  next_hop?: string;
  prefix?: string;
  command?: string;
  commands?: string[];
  hops?: Array<{
    device: string;
    container: string;
    interface: string;
    next_hop_device: string;
    next_hop: string;
    prefix: string;
    command: string;
  }>;
  path?: string[];
}

export interface LiveAnalytics {
  available: boolean;
  measured_at: number;
  source: string;
  destination: string;
  methods: RoutingMethod[];
  active_method: RoutingMethod;
  ospf: RouteReport;
  ai: RouteReport;
  dqn?: RouteReport;
  forwarding_method: RoutingMethod | null;
  path_taken: string[];
  path_taken_complete: boolean;
  path_taken_gaps: string[];
  path_taken_matches: Record<RoutingMethod, boolean>;
  active: {
    method: RoutingMethod;
    label: string;
    path: string[];
    in_effect: boolean;
    note: string;
    steer: SteerPlan;
  };
  end_to_end: {
    latency_ms: number | null;
    rtt_min_ms: number | null;
    rtt_max_ms: number | null;
    jitter_ms: number | null;
    packet_loss_percent: number | null;
    hop_count: number | null;
    reachable: boolean;
    target_ip: string;
    packets_sent: number;
    packets_received: number;
    loss_resolution_percent?: number;
    addresses_tried: Array<{ ip: string; reachable: boolean }>;
    hops: Array<{
      hop: number;
      address: string | null;
      device: string | null;
      rtt_ms: number | null;
    }>;
    command: string;
    traceroute_command: string | null;
    traceroute_attempts?: number;
    traceroute_complete?: boolean;
    diagnosis: string | null;
  };
  ai_ranking: Array<{
    path: string[];
    quality: number;
    estimated_latency_ms: number | null;
    estimated_bandwidth_mbps: number | null;
    estimated_packet_loss_percent: number | null;
    total_cost: number | null;
    hop_count: number;
    measured: false;
  }>;
  ai_ranking_basis: string;
  dqn_ranking?: Array<Record<string, unknown>>;
  model: string;
  training_basis: string;
  topology_signature?: string;
  confidence: number;
  comparison: { rows: ComparisonRow[] };
  convergence_link?: { container: string; interface: string } | null;
}

async function describeFailure(response: Response, action: string): Promise<string> {
  let detail = response.statusText;
  try {
    const body = await response.json();
    if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
  } catch {
  }
  return `${action} failed (${response.status}): ${detail}`;
}

export async function getLabStatus(): Promise<LabStatus> {
  const response = await apiFetch(`${API_BASE}/api/lab/status`);
  if (!response.ok) throw new Error(await describeFailure(response, "Lab status"));
  return response.json();
}


export type AddressClass = "A" | "B" | "C";

export const ADDRESS_CLASSES: AddressClass[] = ["A", "B", "C"];

export const MASK_FOR_CLASS: Record<AddressClass, string> = {
  A: "255.0.0.0",
  B: "255.255.0.0",
  C: "255.255.255.0",
};

export const PREFIX_FOR_CLASS: Record<AddressClass, number> = { A: 8, B: 16, C: 24 };

export interface DeployTopologyPayload {
  routers: Array<{ id: string; name: string; type: string; area: number; router_id?: string }>;
  links: Array<{
    id: string;
    source: string;
    target: string;
    cost: number;
    area: number;
    address_class: AddressClass;
    source_ip?: string;
    target_ip?: string;
    subnet?: string;
  }>;
}

export interface DeployLink {
  id: string;
  source: string;
  target: string;
  subnet: string;
  mask: string;
  address_class: string;
  source_ip: string;
  target_ip: string;
  cost: number;
  area: number;
  network: string;
}

export interface DeployRouter {
  id: string;
  container: string;
  area: number;
  router_id?: string;
  ip?: string;
  name?: string;
}

export interface DeployConvergence {
  converged: boolean;
  waited_seconds: number;
  settled_seconds?: number;
  routes?: Record<string, number>;
  neighbours?: Record<string, number>;
  expected_neighbours?: Record<string, number>;
  detail?: string;
}

export interface DeployResult {
  ok: boolean;
  lab_dir: string;
  replaced_containers: string[];
  routers: DeployRouter[];
  links: DeployLink[];
  areas: number[];
  interfaces: Record<string, Record<string, string>>;
  notes?: string[];
  convergence?: DeployConvergence;
}

export interface DeployState {
  source: "designer" | null;
  running: boolean;
  plan: { routers: DeployRouter[]; links: DeployLink[]; areas: number[] } | null;
  interfaces: Record<string, Record<string, string>> | null;
}

export async function deployLab(
  topology: DeployTopologyPayload,
  waitSeconds = 90
): Promise<DeployResult> {
  const response = await apiFetch(`${API_BASE}/api/lab/deploy`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topology, wait_seconds: waitSeconds }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Deploy"));
  return response.json();
}

export async function getDeployState(): Promise<DeployState> {
  const response = await apiFetch(`${API_BASE}/api/lab/deploy`);
  if (!response.ok) throw new Error(await describeFailure(response, "Lab state"));
  return response.json();
}

export async function teardownDeployedLab(): Promise<{ removed: boolean; detail: string }> {
  const response = await apiFetch(`${API_BASE}/api/lab/deploy/teardown`, { method: "POST" });
  if (!response.ok) throw new Error(await describeFailure(response, "Teardown"));
  return response.json();
}

export async function previewAddresses(
  topology: DeployTopologyPayload
): Promise<DeployResult> {
  const response = await apiFetch(`${API_BASE}/api/lab/plan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topology }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Address plan"));
  return response.json();
}

export type RoutingMethod = "ospf" | "ai" | "dqn";

export const ROUTING_METHOD_LABELS: Record<RoutingMethod, string> = {
  ospf: "OSPF",
  ai: "Predicted (Random Forest)",
  dqn: "Predicted (DQN)",
};

export async function getLiveAnalytics(
  source: string,
  destination: string,
  method: RoutingMethod = "ospf",
  packetCount = 12
): Promise<LiveAnalytics> {
  const response = await apiFetch(`${API_BASE}/api/analytics/live`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source,
      destination,
      method,
      packet_count: packetCount,
    }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Live measurement"));
  return response.json();
}

export async function setRoutingMethod(
  source: string,
  destination: string,
  method: RoutingMethod,
  apply: boolean
): Promise<{
  ok: boolean;
  applied: boolean;
  device: string;
  routers: string[];
  message: string;
  commands?: string[];
  removed?: string[];
}> {
  const response = await apiFetch(`${API_BASE}/api/lab/route`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source, destination, method, apply }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Routing method"));
  return response.json();
}

export async function measureLabPath(
  source: string,
  destination: string,
  count = 5
): Promise<{
  latency_ms: number | null;
  jitter_ms: number | null;
  packet_loss_percent: number | null;
  hop_count: number | null;
  reachable: boolean;
  target_ip: string;
  command: string;
  raw: { ping: { command: string; samples: number[] } };
}> {
  const response = await apiFetch(`${API_BASE}/api/lab/measure`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source, destination, count }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Measurement"));
  return response.json();
}

export interface ModelEvaluation {
  available: boolean;
  model?: string;
  accuracy?: number;
  accuracy_percent?: number;
  confusion_matrix?: { labels: string[]; matrix: number[][] };
  per_class?: Record<string, { precision: number; recall: number; f1: number; support: number }>;
  train_rows?: number;
  test_rows?: number;
  measured_rows?: number;
  split?: string;
  classes_present?: string[];
  notes?: string;
  reason?: string;
}

export interface DatasetStats {
  total: number;
  measured: number;
  synthetic: number;
  measured_ratio: number;
  labels: Record<string, number>;
  ready_for_training: boolean;
  ready_reason: string;
  min_training_rows: number;
  topologies?: number;
  unscoped_measured?: number;
  rf_evaluation?: ModelEvaluation;
  dqn_evaluation?: ModelEvaluation;
}

export async function getDatasetStats(): Promise<DatasetStats> {
  const response = await apiFetch(`${API_BASE}/api/dataset`);
  if (!response.ok) throw new Error(await describeFailure(response, "Dataset stats"));
  return response.json();
}

export async function collectDataset(
  maxPairs = 66
): Promise<{ status: string; pairs_requested: number; message: string }> {
  const response = await apiFetch(`${API_BASE}/api/dataset/collect`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ max_pairs: maxPairs }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Dataset collection"));
  return response.json();
}

export async function applyImpairment(params: {
  device: string;
  interface?: string;
  delay?: number;
  loss?: number;
  jitter?: number;
  bandwidth?: number;
  clear?: boolean;
}): Promise<{ applied?: boolean; cleared?: boolean; errors: string[] }> {
  const response = await apiFetch(`${API_BASE}/api/lab/impair`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ interface: "eth0", ...params }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Impairment"));
  return response.json();
}

export async function setLinkState(
  device: string,
  iface: string,
  up: boolean
): Promise<{ ok: boolean; state: string; output: string }> {
  const response = await apiFetch(`${API_BASE}/api/lab/link`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device, interface: iface, up }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Link state"));
  return response.json();
}

export interface BandwidthResult {
  container: string;
  sample_seconds: number;
  total_seconds?: number;
  samples?: number;
  rx_bytes: number;
  tx_bytes: number;
  throughput_mbps: number;
  throughput_min_mbps?: number;
  throughput_max_mbps?: number;
  throughput_samples_mbps?: number[];
  spread_percent?: number;
  utilization_percent: number | null;
  utilization_basis?: string;
  measured_interface?: string | null;
  per_interface?: Record<string, { rx_bytes: number; tx_bytes: number }>;
  source?: string;
  destination?: string;
  peers_pinged?: string[];
  reachable?: boolean;
  note?: string;
}

export interface LabPingResult {
  device: string;
  target: string;
  source: string;
  command: string;
  reachable: boolean;
  sent: number;
  received: number;
  loss_percent: number;
  rtt_min_ms: number | null;
  rtt_avg_ms: number | null;
  rtt_max_ms: number | null;
  jitter_ms: number | null;
  replies: string[];
  output: string;
  exit_code: number;
}

export async function pingLabDevice(
  device: string,
  target: string,
  count = 5
): Promise<LabPingResult> {
  const response = await apiFetch(`${API_BASE}/api/lab/ping`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device, target, count }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "ping"));
  return response.json();
}

export async function measureBandwidth(
  source: string,
  destination: string,
  duration = 2
): Promise<BandwidthResult> {
  const response = await apiFetch(`${API_BASE}/api/lab/bandwidth`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source, destination, duration }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Throughput"));
  return response.json();
}

export interface OspfAreaInterface {
  interface: string;
  state: string;
  area: number;
  area_dotted: string;
  address: string | null;
  network_type: string | null;
  cost: number | null;
  router_id: string | null;
}

export interface OspfAreaRouter {
  device: string;
  container: string;
  router_id: string | null;
  interfaces: OspfAreaInterface[];
  areas: number[];
  areas_dotted: string[];
  role: string;
  backbone: boolean;
  operational: boolean;
}

export interface OspfAreaInventory {
  backbone_area: number;
  backbone_dotted: string;
  routers: OspfAreaRouter[];
  areas: number[];
  areas_dotted: string[];
  abrs: string[];
  errors: { device: string; error: string }[];
}

export async function getOspfAreas(): Promise<OspfAreaInventory> {
  const response = await apiFetch(`${API_BASE}/api/lab/ospf/areas`);
  if (!response.ok) throw new Error(await describeFailure(response, "OSPF areas"));
  return response.json();
}

export interface OspfAreaPreview {
  preview: true;
  device: string;
  interface: string;
  from_area: number;
  from_area_dotted: string;
  to_area: number;
  to_area_dotted: string;
  address: string | null;
  would_become_abr: boolean;
  was_abr: boolean;
  at_risk_pairs: { source: string; destination: string; peer: string }[];
  at_risk_count: number;
  warning: string;
}

export interface OspfAreaApplied {
  preview: false;
  device: string;
  interface: string;
  from_area_dotted: string;
  to_area_dotted: string;
  role: string;
  areas_dotted: string[];
  adjacent_now: string[];
  message: string;
}

export async function setOspfArea(
  device: string,
  iface: string,
  area: string,
  preview: boolean
): Promise<OspfAreaPreview | OspfAreaApplied> {
  const response = await apiFetch(`${API_BASE}/api/lab/ospf/area`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device, interface: iface, area, preview }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "OSPF area"));
  return response.json();
}

export interface TrafficGenerator {
  device: string;
  container: string;
  targets: string[];
  interval_seconds: number;
  started_at: number;
  running_seconds: number;
  pids: number[];
  running: boolean;
}

export async function setTraffic(
  device: string,
  running: boolean,
  interval = 0.2
): Promise<{
  ok: boolean;
  already_running?: boolean;
  was_running?: boolean;
  killed?: string[];
  generator?: TrafficGenerator;
  message: string;
}> {
  const response = await apiFetch(`${API_BASE}/api/lab/traffic`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ device, running, interval }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Traffic generator"));
  return response.json();
}

export async function getTraffic(): Promise<{ generators: TrafficGenerator[] }> {
  const response = await apiFetch(`${API_BASE}/api/lab/traffic`);
  if (!response.ok) throw new Error(await describeFailure(response, "Traffic generator"));
  return response.json();
}

export interface ConvergenceResult {
  convergence_ms: number | null;
  detected: boolean;
  link?: { container: string; interface: string };
  post_recovery_latency_ms: number | null;
  post_recovery_loss_percent: number | null;
  link_restored?: boolean;
  link_was_down_before?: boolean;
  alternate_path_exists?: boolean;
  destination_avoided_failed_link?: boolean;
  note?: string | null;
  baseline_reachable?: boolean;
  recovered_reachable?: boolean;
  failure_detected_ms?: number | null;
  recovery_from_failure_ms?: number | null;
  link_down_confirmed?: boolean;
  poll_attempts?: number;
  error?: string;
}

export async function measureConvergence(
  source: string,
  destination: string,
  link?: { container: string; interface: string },
  timeout = 60
): Promise<ConvergenceResult> {
  const response = await apiFetch(`${API_BASE}/api/lab/convergence`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source, destination, ...(link ?? {}), timeout }),
  });
  if (!response.ok) throw new Error(await describeFailure(response, "Convergence"));
  return response.json();
}

export interface LabReachability {
  probed: number;
  reachable_pairs: number;
  pairs: Array<{
    source: string;
    destination: string;
    reachable: boolean;
    latency_ms: number | null;
    error?: string;
  }>;
  examples: string[];
}

export async function getLabReachability(maxProbes = 400): Promise<LabReachability> {
  const response = await apiFetch(`${API_BASE}/api/lab/reachability?max_probes=${maxProbes}`);
  if (!response.ok) throw new Error(await describeFailure(response, "Reachability"));
  return response.json();
}
