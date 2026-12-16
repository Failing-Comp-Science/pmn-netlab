import type { GroupColor, LabLink, LabNode, TopologyGroup } from "../types/lab";

export interface TopologyFigureProps {
  nodes: LabNode[];
  links: LabLink[];
  groups: TopologyGroup[];
  caption?: string | null;
  onSelectNode?: (nodeName: string) => void;
}

interface PositionedNode extends LabNode {
  cx: number;
  cy: number;
}

const GROUP_PALETTE: Record<
  GroupColor,
  { fill: string; stroke: string; labelColor: string }
> = {
  blue: { fill: "#EFF6FF", stroke: "#93C5FD", labelColor: "#1D4ED8" },
  green: { fill: "#F0FDF4", stroke: "#86EFAC", labelColor: "#15803D" },
  slate: { fill: "rgba(255, 255, 255, 0.7)", stroke: "#334155", labelColor: "#334155" },
  amber: { fill: "#FFFBEB", stroke: "#FCD34D", labelColor: "#B45309" },
};

function isSwitchLike(type: LabNode["type"]): boolean {
  return type === "iosvl2" || type === "cisco_switch" || type === "switch";
}

function layoutNodes(nodes: LabNode[]): PositionedNode[] {
  const switches = nodes.filter((n) => isSwitchLike(n.type) || n.type === "router" || n.type === "firewall");
  const hosts = nodes.filter((n) => !switches.includes(n));

  return nodes.map((node) => {
    if (typeof node.x === "number" && typeof node.y === "number") {
      return { ...node, cx: node.x, cy: node.y };
    }
    const swIdx = switches.indexOf(node);
    if (swIdx !== -1) {
      const spacing = 800 / (switches.length + 1);
      return { ...node, cx: Math.round(spacing * (swIdx + 1)), cy: 110 };
    }
    const hostIdx = hosts.indexOf(node);
    const spacing = 800 / (hosts.length + 1);
    return { ...node, cx: Math.round(spacing * (hostIdx + 1)), cy: 260 };
  });
}

function InterfacePill({
  x,
  y,
  label,
}: {
  x: number;
  y: number;
  label: string;
}) {
  const width = Math.max(30, label.length * 6.2 + 10);
  const height = 16;
  return (
    <g transform={`translate(${x}, ${y})`}>
      <rect
        x={-width / 2}
        y={-height / 2}
        width={width}
        height={height}
        rx={4}
        fill="#FFFFFF"
        stroke="#CBD5E1"
        strokeWidth={1}
      />
      <text
        textAnchor="middle"
        dominantBaseline="central"
        fontSize={9.5}
        fontWeight={500}
        fill="#334155"
        fontFamily="Inter, system-ui, sans-serif"
      >
        {label}
      </text>
    </g>
  );
}

function CiscoSwitchIcon({ label }: { label: string }) {
  // 3D isometric Cisco switch icon with angled label on front face
  return (
    <g>
      {/* Top face */}
      <polygon
        points="-34,-12 0,-24 34,-12 0,0"
        fill="#60A5FA"
        stroke="#1E40AF"
        strokeWidth={1.2}
        strokeLinejoin="round"
      />
      {/* Left front face */}
      <polygon
        points="-34,-12 0,0 0,20 -34,8"
        fill="#2563EB"
        stroke="#1E40AF"
        strokeWidth={1.2}
        strokeLinejoin="round"
      />
      {/* Right front face */}
      <polygon
        points="0,0 34,-12 34,8 0,20"
        fill="#1D4ED8"
        stroke="#1E40AF"
        strokeWidth={1.2}
        strokeLinejoin="round"
      />
      {/* Directional arrows on top face */}
      <path
        d="M-14,-13 L-4,-16 M-7,-17 L-4,-16 L-6,-13 M4,-10 L14,-13 M11,-14 L14,-13 L12,-10"
        stroke="#FFFFFF"
        strokeWidth={1.5}
        strokeLinecap="round"
        fill="none"
      />
      <path
        d="M-10,-8 L0,-11 M10,-15 L0,-12"
        stroke="#DBEAFE"
        strokeWidth={1.2}
        strokeLinecap="round"
        fill="none"
      />
      {/* Switch label rotated along front-left face */}
      <text
        transform="translate(-17, 6) rotate(19)"
        textAnchor="middle"
        dominantBaseline="central"
        fontSize={10.5}
        fontWeight={700}
        fill="#FFFFFF"
        fontFamily="Inter, system-ui, sans-serif"
      >
        {label}
      </text>
    </g>
  );
}

function PcMonitorIcon({ label }: { label: string }) {
  return (
    <g>
      {/* Outer monitor frame */}
      <rect
        x={-18}
        y={-18}
        width={36}
        height={24}
        rx={3}
        fill="#334155"
        stroke="#0F172A"
        strokeWidth={1.2}
      />
      {/* Screen */}
      <rect x={-14} y={-14} width={28} height={16} rx={1.5} fill="#E0F2FE" />
      <line x1={-9} y1={-9} x2={7} y2={-9} stroke="#38BDF8" strokeWidth={1.5} />
      <line x1={-9} y1={-5} x2={3} y2={-5} stroke="#7DD3FC" strokeWidth={1.5} />
      {/* Stand */}
      <rect x={-4} y={6} width={8} height={5} fill="#64748B" />
      <rect x={-11} y={11} width={22} height={3} rx={1.5} fill="#475569" />
      {/* Label underneath */}
      <text
        y={25}
        textAnchor="middle"
        fontSize={11}
        fontWeight={600}
        fill="#1E293B"
        fontFamily="Inter, system-ui, sans-serif"
      >
        {label}
      </text>
    </g>
  );
}

function GenericDeviceIcon({ label, type }: { label: string; type: LabNode["type"] }) {
  const fill = type === "firewall" ? "#DC2626" : "#0F2A4A";
  return (
    <g>
      <circle cx={0} cy={-2} r={18} fill={fill} stroke="#1E293B" strokeWidth={1.2} />
      <text
        y={-2}
        textAnchor="middle"
        dominantBaseline="central"
        fontSize={9}
        fontWeight={700}
        fill="#FFFFFF"
      >
        {type.toUpperCase()}
      </text>
      <text y={27} textAnchor="middle" fontSize={11} fontWeight={600} fill="#1E293B">
        {label}
      </text>
    </g>
  );
}

export function TopologyFigure({
  nodes,
  links,
  groups,
  caption,
  onSelectNode,
}: TopologyFigureProps) {
  if (nodes.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-[#CBD5E1] bg-[#F8FAFC] py-8 text-center text-xs text-[#64748B]">
        No topology nodes defined for this lab.
      </div>
    );
  }

  const positioned = layoutNodes(nodes);
  const nodeMap = new Map(positioned.map((n) => [n.name, n]));

  // Group parallel links between identical node pairs so EtherChannel links sit side-by-side
  const pairGroups = new Map<string, LabLink[]>();
  for (const link of links) {
    const [a, b] = link.endpoints;
    const key = [a.node, b.node].sort().join("::");
    const list = pairGroups.get(key) ?? [];
    list.push(link);
    pairGroups.set(key, list);
  }

  const minX = Math.min(...positioned.map((n) => n.cx)) - 75;
  const maxX = Math.max(...positioned.map((n) => n.cx)) + 75;
  const minY = Math.min(...positioned.map((n) => n.cy)) - 58;
  const maxY = Math.max(...positioned.map((n) => n.cy)) + 68;
  const vbWidth = Math.max(420, maxX - minX);
  const vbHeight = Math.max(240, maxY - minY);

  return (
    <figure className="flex flex-col items-center">
      <div className="w-full overflow-x-auto">
        <svg
          viewBox={`${minX} ${minY} ${vbWidth} ${vbHeight}`}
          className="mx-auto h-auto w-full max-w-[740px] select-none"
          role="img"
          aria-label={caption || "Lab network topology diagram"}
        >
          {/* 1. Group containers */}
          {groups.map((group) => {
            const members = group.nodes
              .map((name) => nodeMap.get(name))
              .filter((n): n is PositionedNode => Boolean(n));
            if (members.length === 0) return null;

            const gx1 = Math.min(...members.map((m) => m.cx)) - 44;
            const gx2 = Math.max(...members.map((m) => m.cx)) + 44;
            const gy1 = Math.min(...members.map((m) => m.cy)) - 42;
            const gy2 = Math.max(...members.map((m) => m.cy)) + 44;
            const palette = GROUP_PALETTE[group.color] ?? GROUP_PALETTE.slate;

            return (
              <g key={group.id}>
                <rect
                  x={gx1}
                  y={gy1}
                  width={gx2 - gx1}
                  height={gy2 - gy1}
                  rx={8}
                  fill={palette.fill}
                  stroke={palette.stroke}
                  strokeWidth={1.2}
                />
                <text
                  x={(gx1 + gx2) / 2}
                  y={gy1 + 15}
                  textAnchor="middle"
                  fontSize={10.5}
                  fontWeight={600}
                  fill={palette.labelColor}
                  fontFamily="Inter, system-ui, sans-serif"
                >
                  {group.label}
                </text>
              </g>
            );
          })}

          {/* 2. Links and interface pills */}
          {Array.from(pairGroups.entries()).map(([pairKey, groupLinks]) => {
            const count = groupLinks.length;
            const firstA = nodeMap.get(groupLinks[0].endpoints[0].node);
            const firstB = nodeMap.get(groupLinks[0].endpoints[1].node);
            const bundleName = groupLinks.find((l) => l.port_channel)?.port_channel;

            return (
              <g key={pairKey}>
                {groupLinks.map((link, idx) => {
                  const a = nodeMap.get(link.endpoints[0].node);
                  const b = nodeMap.get(link.endpoints[1].node);
                  if (!a || !b) return null;

                  const dx = b.cx - a.cx;
                  const dy = b.cy - a.cy;
                  const len = Math.hypot(dx, dy) || 1;
                  const nx = -dy / len;
                  const ny = dx / len;
                  const offset = (idx - (count - 1) / 2) * 20;

                  const x1 = a.cx + nx * offset;
                  const y1 = a.cy + ny * offset;
                  const x2 = b.cx + nx * offset;
                  const y2 = b.cy + ny * offset;

                  const isMultiSwitch =
                    !isVpcsInterface(link.endpoints[0].interface) &&
                    !isVpcsInterface(link.endpoints[1].interface);

                  const pill1T = isMultiSwitch ? 0.24 : 0.36;
                  const pill2T = isMultiSwitch ? 0.76 : 0.68;

                  return (
                    <g key={link.id || `${pairKey}-${idx}`}>
                      <line
                        x1={x1}
                        y1={y1}
                        x2={x2}
                        y2={y2}
                        stroke="#1E293B"
                        strokeWidth={2}
                        strokeLinecap="round"
                      />
                      {!isVpcsInterface(link.endpoints[0].interface) && (
                        <InterfacePill
                          x={x1 + (x2 - x1) * pill1T}
                          y={y1 + (y2 - y1) * pill1T}
                          label={link.endpoints[0].interface}
                        />
                      )}
                      {!isVpcsInterface(link.endpoints[1].interface) && (
                        <InterfacePill
                          x={x1 + (x2 - x1) * pill2T}
                          y={y1 + (y2 - y1) * pill2T}
                          label={link.endpoints[1].interface}
                        />
                      )}
                    </g>
                  );
                })}

                {bundleName && firstA && firstB && (
                  <g
                    transform={`translate(${(firstA.cx + firstB.cx) / 2}, ${
                      (firstA.cy + firstB.cy) / 2
                    })`}
                  >
                    {count > 1 && (
                      <ellipse
                        cx={0}
                        cy={0}
                        rx={8}
                        ry={18}
                        fill="none"
                        stroke="#2563EB"
                        strokeWidth={1.5}
                      />
                    )}
                    <rect
                      x={-16}
                      y={-9}
                      width={32}
                      height={18}
                      rx={5}
                      fill="#FFFFFF"
                      stroke="#2563EB"
                      strokeWidth={1.2}
                    />
                    <text
                      textAnchor="middle"
                      dominantBaseline="central"
                      fontSize={10}
                      fontWeight={700}
                      fill="#2563EB"
                      fontFamily="Inter, system-ui, sans-serif"
                    >
                      {bundleName}
                    </text>
                  </g>
                )}
              </g>
            );
          })}

          {/* 3. Nodes rendered above links */}
          {positioned.map((node) => (
            <g
              key={node.name}
              transform={`translate(${node.cx}, ${node.cy})`}
              onClick={() => onSelectNode?.(node.name)}
              className={onSelectNode ? "cursor-pointer" : undefined}
              role={onSelectNode ? "button" : undefined}
              tabIndex={onSelectNode ? 0 : undefined}
              aria-label={onSelectNode ? `Open ${node.name} terminal` : undefined}
              onKeyDown={(e) => {
                if (onSelectNode && (e.key === "Enter" || e.key === " ")) {
                  e.preventDefault();
                  onSelectNode(node.name);
                }
              }}
            >
              <title>
                {node.name} ({node.type})
                {node.role ? ` — ${node.role}` : ""}
              </title>
              {isSwitchLike(node.type) ? (
                <CiscoSwitchIcon label={node.name} />
              ) : node.type === "lab_pc" ||
                node.type === "vpcs" ||
                node.type === "server" ? (
                <PcMonitorIcon label={node.name} />
              ) : (
                <GenericDeviceIcon label={node.name} type={node.type} />
              )}
            </g>
          ))}
        </svg>
      </div>

      {caption && (
        <figcaption className="mt-2 text-center text-xs italic text-[#64748B]">
          {caption}
        </figcaption>
      )}
    </figure>
  );
}

function isVpcsInterface(iface: string): boolean {
  const lower = iface.toLowerCase();
  return lower.startsWith("eth") || lower === "f0" || lower.startsWith("nic");
}
