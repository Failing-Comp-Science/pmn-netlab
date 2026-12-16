export type NodeType =
  | "iosvl2"
  | "iosv"
  | "cisco_switch"
  | "switch"
  | "router"
  | "firewall"
  | "lab_pc"
  | "vpcs"
  | "server";

export type GroupColor = "blue" | "green" | "slate" | "amber";

export interface LabMetadata {
  id: string;
  title: string;
  category: string;
  course: string;
  difficulty: "beginner" | "intermediate" | "advanced";
  estimated_minutes: number;
  objective: string;
  key_term?: string | null;
  key_term_tooltip?: string | null;
  figure_caption?: string | null;
  scenario_description?: string | null;
  hints: string[];
}

export interface LabSolution {
  summary?: string | null;
  configs: Record<string, string>;
}

export interface TopologyGroup {
  id: string;
  label: string;
  color: GroupColor;
  nodes: string[];
}

export interface PcAddressing {
  ip: string;
  prefix_len: number;
  gateway: string;
  target_vlan: number;
}

export interface LabNode {
  name: string;
  type: NodeType;
  image: string;
  role?: string | null;
  group?: string | null;
  logical_ports?: string[];
  addressing?: PcAddressing | null;
  x?: number | null;
  y?: number | null;
}

export interface LinkEndpoint {
  node: string;
  interface: string;
}

export interface LabLink {
  id?: string | null;
  endpoints: [LinkEndpoint, LinkEndpoint];
  port_channel?: string | null;
  label?: string | null;
}

export interface LabTaskPublic {
  id: string;
  title: string;
  description?: string | null;
  check_count: number;
}

export interface LabSummary {
  id: string;
  title: string;
  category: string;
  course: string;
  difficulty: "beginner" | "intermediate" | "advanced";
  estimated_minutes: number;
  objective: string;
  node_count: number;
  task_count: number;
}

export interface TargetSviPublic {
  device: string;
  vlan: number;
  ip: string;
  prefix_len: number;
}

export interface LabDetail {
  schema_version: number;
  metadata: LabMetadata;
  active_duration_seconds?: number;
  groups: TopologyGroup[];
  nodes: LabNode[];
  links: LabLink[];
  target_svis?: TargetSviPublic[];
  startup_configs?: Record<string, string>;
  tasks: LabTaskPublic[];
  flag_length: number;
  flag_placeholder: string;
}

export type NodeBootStatus =
  | "booting"
  | "running"
  | "reconnecting"
  | "disconnected";
