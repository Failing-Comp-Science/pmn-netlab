import "@xyflow/react/dist/style.css";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  EdgeLabelRenderer,
  Handle,
  NodeResizer,
  NodeToolbar,
  Position,
  ReactFlow,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeProps,
  type EdgeTypes,
  type Node,
  type NodeProps,
  type NodeTypes,
  type OnEdgesChange,
  type OnNodesChange,
} from "@xyflow/react";
import {
  HardDrive,
  Router,
  Server,
  Shield,
  Trash2,
} from "lucide-react";
import { useEffect } from "react";
import type { GroupColor, NodeBootStatus, NodeType } from "../types/lab";
import type { SandboxToolMode } from "./SandboxToolbar";

export interface DeviceNodeData extends Record<string, unknown> {
  label: string;
  deviceType: NodeType;
  image: string;
  status: NodeBootStatus;
  darkCanvas?: boolean;
  linkSourceActive?: boolean;
  onDeleteNode: (id: string) => void;
}

export interface GroupBoxNodeData extends Record<string, unknown> {
  label: string;
  color: GroupColor;
  onDeleteNode: (id: string) => void;
  onRenameNode?: (id: string, label: string) => void;
}

export interface TextLabelNodeData extends Record<string, unknown> {
  label: string;
  darkCanvas?: boolean;
  onDeleteNode: (id: string) => void;
  onRenameNode?: (id: string, label: string) => void;
}

export interface InterfaceEdgeData extends Record<string, unknown> {
  sourceInterface: string;
  targetInterface: string;
  portChannel?: string | null;
  parallelIndex?: number;
  parallelCount?: number;
  darkCanvas?: boolean;
}

export type SandboxFlowNode =
  | Node<DeviceNodeData, "deviceNode">
  | Node<GroupBoxNodeData, "groupBoxNode">
  | Node<TextLabelNodeData, "textLabelNode">;

export type SandboxFlowEdge = Edge<InterfaceEdgeData, "interfaceEdge">;

const GROUP_STYLES: Record<
  GroupColor,
  { bg: string; border: string; text: string }
> = {
  blue: {
    bg: "rgba(239, 246, 255, 0.72)",
    border: "#93C5FD",
    text: "#1D4ED8",
  },
  green: {
    bg: "rgba(240, 253, 244, 0.72)",
    border: "#86EFAC",
    text: "#15803D",
  },
  amber: {
    bg: "rgba(255, 251, 235, 0.72)",
    border: "#FCD34D",
    text: "#B45309",
  },
  slate: {
    bg: "rgba(255, 255, 255, 0.35)",
    border: "#334155",
    text: "#334155",
  },
};

const STATUS_DOT: Record<NodeBootStatus, string> = {
  running: "#16A34A",
  booting: "#F59E0B",
  reconnecting: "#F59E0B",
  disconnected: "#94A3B8",
};

function DeviceIcon({ type }: { type: NodeType }) {
  if (type === "iosvl2" || type === "cisco_switch" || type === "switch") {
    return (
      <svg viewBox="0 0 64 44" className="h-9 w-11" aria-hidden="true">
        <polygon
          points="8,14 32,4 56,14 32,24"
          fill="#60A5FA"
          stroke="#1E40AF"
          strokeWidth={1.4}
          strokeLinejoin="round"
        />
        <polygon
          points="8,14 32,24 32,38 8,28"
          fill="#2563EB"
          stroke="#1E40AF"
          strokeWidth={1.4}
          strokeLinejoin="round"
        />
        <polygon
          points="32,24 56,14 56,28 32,38"
          fill="#1D4ED8"
          stroke="#1E40AF"
          strokeWidth={1.4}
          strokeLinejoin="round"
        />
        <path
          d="M21,13 L29,10 M35,17 L43,14 M24,18 L32,15 M32,12 L40,9"
          stroke="#FFFFFF"
          strokeWidth={1.5}
          strokeLinecap="round"
        />
      </svg>
    );
  }
  if (type === "lab_pc" || type === "vpcs") {
    return (
      <svg viewBox="0 0 48 40" className="h-9 w-10" aria-hidden="true">
        <rect
          x="6"
          y="4"
          width="36"
          height="24"
          rx="2.5"
          fill="#1E293B"
          stroke="#0F172A"
          strokeWidth="1.4"
        />
        <rect x="9" y="7" width="30" height="18" rx="1" fill="#334155" />
        <rect x="20" y="28" width="8" height="4" fill="#64748B" />
        <rect x="13" y="32" width="22" height="3" rx="1.5" fill="#475569" />
      </svg>
    );
  }
  switch (type) {
    case "router":
      return <Router className="h-5 w-5 text-[#2563EB]" aria-hidden="true" />;
    case "firewall":
      return <Shield className="h-5 w-5 text-red-600" aria-hidden="true" />;
    case "server":
      return <Server className="h-5 w-5 text-[#0F2A4A]" aria-hidden="true" />;
    default:
      return <HardDrive className="h-5 w-5 text-[#1D4ED8]" aria-hidden="true" />;
  }
}

function DeviceNodeComponent({ id, data, selected }: NodeProps<Node<DeviceNodeData>>) {
  return (
    <div className="group relative flex flex-col items-center">
      <NodeToolbar isVisible={selected} position={Position.Top} offset={8}>
        <button
          type="button"
          aria-label={`Delete ${data.label}`}
          title={`Delete ${data.label}`}
          onClick={(e) => {
            e.stopPropagation();
            data.onDeleteNode(id);
          }}
          className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-red-200 bg-white text-red-600 shadow-md hover:bg-red-50"
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </NodeToolbar>

      <div
        className={`relative flex h-11 w-12 items-center justify-center rounded-md transition-all ${
          data.linkSourceActive
            ? "ring-2 ring-[#2563EB]/60"
            : selected
              ? "ring-2 ring-[#2563EB]/45"
              : ""
        }`}
      >
        <DeviceIcon type={data.deviceType} />

        {/* Status dot */}
        <span
          title={data.status}
          className="absolute bottom-0.5 left-0.5 h-2.5 w-2.5 rounded-full border border-white"
          style={{ backgroundColor: STATUS_DOT[data.status] }}
        />

        <Handle
          type="target"
          position={Position.Top}
          style={{ top: "50%", left: "50%", transform: "translate(-50%, -50%)" }}
          className="!h-2.5 !w-2.5 !border-white !bg-[#2563EB] !opacity-0 group-hover:!opacity-100"
        />
        <Handle
          type="source"
          position={Position.Bottom}
          style={{ top: "50%", left: "50%", transform: "translate(-50%, -50%)" }}
          className="!h-2.5 !w-2.5 !border-white !bg-[#2563EB] !opacity-0 group-hover:!opacity-100"
        />
      </div>

      <span
        className={`mt-1 rounded px-1 text-[11px] font-semibold ${
          data.darkCanvas ? "text-slate-200" : "text-[#1E293B]"
        }`}
      >
        {data.label}
      </span>
    </div>
  );
}

function GroupBoxNodeComponent({
  id,
  data,
  selected,
}: NodeProps<Node<GroupBoxNodeData>>) {
  const palette = GROUP_STYLES[data.color] ?? GROUP_STYLES.blue;
  return (
    <div
      className="relative h-full w-full rounded-xl"
      style={{
        backgroundColor: palette.bg,
        border: `1.5px solid ${selected ? "#2563EB" : palette.border}`,
      }}
    >
      <NodeResizer
        isVisible={selected}
        minWidth={160}
        minHeight={110}
        lineClassName="!border-[#2563EB]"
        handleClassName="!h-2.5 !w-2.5 !rounded-xs !border-[#2563EB] !bg-white"
      />
      <NodeToolbar isVisible={selected} position={Position.Top} offset={6}>
        <button
          type="button"
          aria-label={`Delete group ${data.label}`}
          onClick={(e) => {
            e.stopPropagation();
            data.onDeleteNode(id);
          }}
          className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-red-200 bg-white text-red-600 shadow-md hover:bg-red-50"
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </NodeToolbar>

      <div className="flex justify-center pt-2">
        <input
          type="text"
          value={data.label}
          aria-label="Group box label"
          onChange={(e) => data.onRenameNode?.(id, e.target.value)}
          className="w-40 bg-transparent text-center text-xs font-semibold focus:rounded focus:bg-white/80 focus:outline-none"
          style={{ color: palette.text }}
        />
      </div>
    </div>
  );
}

function TextLabelNodeComponent({
  id,
  data,
  selected,
}: NodeProps<Node<TextLabelNodeData>>) {
  return (
    <div className="relative">
      <NodeToolbar isVisible={selected} position={Position.Top} offset={6}>
        <button
          type="button"
          aria-label="Delete text label"
          onClick={(e) => {
            e.stopPropagation();
            data.onDeleteNode(id);
          }}
          className="inline-flex h-7 w-7 items-center justify-center rounded-md border border-red-200 bg-white text-red-600 shadow-md hover:bg-red-50"
        >
          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </NodeToolbar>
      <input
        type="text"
        value={data.label}
        aria-label="Canvas text label"
        onChange={(e) => data.onRenameNode?.(id, e.target.value)}
        className={`rounded border px-2 py-1 text-xs font-medium focus:outline-none ${
          selected ? "border-[#2563EB]" : "border-transparent"
        } ${
          data.darkCanvas
            ? "bg-slate-800/70 text-slate-100"
            : "bg-white/85 text-[#1E293B]"
        }`}
      />
    </div>
  );
}

function InterfaceEdgeComponent({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  data,
  selected,
}: EdgeProps<SandboxFlowEdge>) {
  const count = data?.parallelCount ?? 1;
  const idx = data?.parallelIndex ?? 0;

  const dx = targetX - sourceX;
  const dy = targetY - sourceY;
  const len = Math.hypot(dx, dy) || 1;
  const nx = -dy / len;
  const ny = dx / len;
  const offset = (idx - (count - 1) / 2) * 18;

  const sx = sourceX + nx * offset;
  const sy = sourceY + ny * offset;
  const tx = targetX + nx * offset;
  const ty = targetY + ny * offset;

  const edgePath = `M ${sx} ${sy} L ${tx} ${ty}`;

  const p1x = sx + (tx - sx) * 0.24;
  const p1y = sy + (ty - sy) * 0.24;
  const p2x = sx + (tx - sx) * 0.76;
  const p2y = sy + (ty - sy) * 0.76;
  const midX = (sx + tx) / 2;
  const midY = (sy + ty) / 2;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        style={{
          stroke: selected ? "#2563EB" : data?.darkCanvas ? "#64748B" : "#475569",
          strokeWidth: selected ? 2.4 : 1.6,
        }}
      />
      <EdgeLabelRenderer>
        {data?.sourceInterface && (
          <div
            style={{
              transform: `translate(-50%, -50%) translate(${p1x}px, ${p1y}px)`,
            }}
            className="nodrag nopan pointer-events-none absolute rounded border border-green-300 bg-green-50 px-1 py-0.5 text-[9px] font-semibold leading-none text-[#15803D] shadow-2xs"
          >
            {data.sourceInterface}
          </div>
        )}
        {data?.targetInterface && (
          <div
            style={{
              transform: `translate(-50%, -50%) translate(${p2x}px, ${p2y}px)`,
            }}
            className="nodrag nopan pointer-events-none absolute rounded border border-green-300 bg-green-50 px-1 py-0.5 text-[9px] font-semibold leading-none text-[#15803D] shadow-2xs"
          >
            {data.targetInterface}
          </div>
        )}
        {data?.portChannel && idx === 0 && (
          <div
            style={{
              transform: `translate(-50%, -50%) translate(${midX}px, ${midY}px)`,
            }}
            className="nodrag nopan pointer-events-none absolute rounded border border-[#2563EB] bg-white px-1.5 py-0.5 text-[9.5px] font-bold leading-none text-[#2563EB] shadow-2xs"
          >
            {data.portChannel}
          </div>
        )}
      </EdgeLabelRenderer>
    </>
  );
}

const NODE_TYPES: NodeTypes = {
  deviceNode: DeviceNodeComponent,
  groupBoxNode: GroupBoxNodeComponent,
  textLabelNode: TextLabelNodeComponent,
};

const EDGE_TYPES: EdgeTypes = {
  interfaceEdge: InterfaceEdgeComponent,
};

export interface CanvasApiBridge {
  zoomIn: () => void;
  zoomOut: () => void;
  fitView: () => void;
}

export interface SandboxCanvasProps {
  nodes: SandboxFlowNode[];
  edges: SandboxFlowEdge[];
  activeTool: SandboxToolMode;
  darkCanvas: boolean;
  onNodesChange: OnNodesChange<SandboxFlowNode>;
  onEdgesChange: OnEdgesChange<SandboxFlowEdge>;
  onConnect: (connection: Connection) => void;
  onNodeClick: (node: SandboxFlowNode) => void;
  onNodeDoubleClick: (node: SandboxFlowNode) => void;
  onZoomChange: (zoomPercent: number) => void;
  onRegisterApi: (api: CanvasApiBridge) => void;
}

function FlowControllerBridge({
  onRegisterApi,
}: {
  onRegisterApi: (api: CanvasApiBridge) => void;
}) {
  const { zoomIn, zoomOut, fitView } = useReactFlow();

  useEffect(() => {
    onRegisterApi({
      zoomIn: () => zoomIn({ duration: 150 }),
      zoomOut: () => zoomOut({ duration: 150 }),
      fitView: () => fitView({ padding: 0.22, duration: 200 }),
    });
  }, [zoomIn, zoomOut, fitView, onRegisterApi]);

  return null;
}

export function SandboxCanvas({
  nodes,
  edges,
  activeTool,
  darkCanvas,
  onNodesChange,
  onEdgesChange,
  onConnect,
  onNodeClick,
  onNodeDoubleClick,
  onZoomChange,
  onRegisterApi,
}: SandboxCanvasProps) {
  return (
    <div
      className={`relative flex-1 ${
        darkCanvas ? "bg-[#0F172A]" : "bg-white"
      } ${activeTool === "link" ? "cursor-crosshair" : ""}`}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        className={darkCanvas ? "!bg-[#0F172A]" : "!bg-white"}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        onNodeClick={(_event, node) => onNodeClick(node as SandboxFlowNode)}
        onNodeDoubleClick={(_event, node) =>
          onNodeDoubleClick(node as SandboxFlowNode)
        }
        onMove={(_event, viewport) =>
          onZoomChange(Math.round(viewport.zoom * 100))
        }
        fitView
        fitViewOptions={{ padding: 0.22 }}
        minZoom={0.2}
        maxZoom={2}
        deleteKeyCode={["Delete", "Backspace"]}
        proOptions={{ hideAttribution: true }}
      >
        <FlowControllerBridge onRegisterApi={onRegisterApi} />
        <Background
          variant={BackgroundVariant.Lines}
          gap={28}
          size={1}
          color={darkCanvas ? "#1E293B" : "#F1F5F9"}
        />
      </ReactFlow>
    </div>
  );
}

export default SandboxCanvas;
