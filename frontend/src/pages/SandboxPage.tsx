import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  useEdgesState,
  useNodesState,
  type Connection,
} from "@xyflow/react";
import { CheckCircle2, Loader2 } from "lucide-react";
import { getLab, listLabs } from "../api/labs";
import {
  createSandboxSession,
  stopSession,
  type SandboxTopologyPayload,
} from "../api/sessions";
import type {
  GroupColor,
  LabDetail,
  LabLink,
  LabNode,
  LabSummary,
  NodeBootStatus,
  NodeType,
} from "../types/lab";
import {
  SandboxToolbar,
  type SandboxToolMode,
} from "../components/SandboxToolbar";
import type {
  CanvasApiBridge,
  DeviceNodeData,
  SandboxFlowEdge,
  SandboxFlowNode,
} from "../components/SandboxCanvas";
import { SandboxCanvasFallback } from "../components/SuspenseFallbacks";
import { ZoomControls } from "../components/ZoomControls";

const SandboxCanvas = lazy(() => import("../components/SandboxCanvas"));
import { BottomDrawer } from "../components/BottomDrawer";
import { Modal } from "../components/Modal";

const STORAGE_KEY = "netlab:sandbox:saved";

const DEFAULT_IMAGES: Record<NodeType, string> = {
  iosvl2: "cisco-iosvl2",
  cisco_switch: "cisco-switch-unverified",
  switch: "cisco-iosvl2",
  iosv: "cisco-iosv",
  router: "cisco-iosv",
  firewall: "cisco-asav",
  lab_pc: "netlab-lab-pc",
  vpcs: "vpcs",
  server: "ubuntu-server",
};

const NODE_PREFIX: Record<NodeType, string> = {
  iosvl2: "SW",
  cisco_switch: "SW",
  switch: "SW",
  iosv: "R",
  router: "R",
  firewall: "FW",
  lab_pc: "PC",
  vpcs: "PC",
  server: "SRV",
};

interface CanvasSnapshot {
  nodes: SandboxFlowNode[];
  edges: SandboxFlowEdge[];
}

function nextAvailableInterface(
  nodeName: string,
  nodeType: NodeType,
  edges: SandboxFlowEdge[]
): string {
  const used = new Set<string>();
  edges.forEach((e) => {
    if (e.source === nodeName && e.data?.sourceInterface) {
      used.add(e.data.sourceInterface);
    }
    if (e.target === nodeName && e.data?.targetInterface) {
      used.add(e.data.targetInterface);
    }
  });
  const isHost =
    nodeType === "lab_pc" || nodeType === "vpcs" || nodeType === "server";
  for (let i = isHost ? 0 : 1; i < 64; i += 1) {
    const candidate = isHost ? `eth${i}` : `Gi0/${i}`;
    if (!used.has(candidate)) return candidate;
  }
  return isHost ? "eth0" : "Gi0/1";
}

function buildFlowFromLab(
  lab: LabDetail,
  nodeStatuses: Record<string, NodeBootStatus>,
  darkCanvas: boolean,
  onDeleteNode: (id: string) => void,
  onRenameNode: (id: string, label: string) => void
): CanvasSnapshot {
  const posByNode = new Map<string, { x: number; y: number }>();
  lab.nodes.forEach((n, idx) => {
    const x = typeof n.x === "number" ? n.x : 120 + (idx % 5) * 140;
    const y = typeof n.y === "number" ? n.y : 120 + Math.floor(idx / 5) * 140;
    posByNode.set(n.name, { x, y });
  });

  const groupNodes: SandboxFlowNode[] = lab.groups
    .map((grp) => {
      const coords = grp.nodes
        .map((name) => posByNode.get(name))
        .filter((p): p is { x: number; y: number } => Boolean(p));
      if (coords.length === 0) return null;
      const minX = Math.min(...coords.map((c) => c.x)) - 36;
      const maxX = Math.max(...coords.map((c) => c.x)) + 74;
      const minY = Math.min(...coords.map((c) => c.y)) - 34;
      const maxY = Math.max(...coords.map((c) => c.y)) + 68;
      return {
        id: `group-${grp.id}`,
        type: "groupBoxNode" as const,
        position: { x: minX, y: minY },
        zIndex: -1,
        style: { width: maxX - minX, height: maxY - minY },
        data: {
          label: grp.label,
          color: grp.color,
          onDeleteNode,
          onRenameNode,
        },
      };
    })
    .filter((n): n is NonNullable<typeof n> => Boolean(n));

  const deviceNodes: SandboxFlowNode[] = lab.nodes.map((node) => {
    const pos = posByNode.get(node.name) ?? { x: 200, y: 200 };
    return {
      id: node.name,
      type: "deviceNode" as const,
      position: pos,
      data: {
        label: node.name,
        deviceType: node.type,
        image: node.image,
        status: nodeStatuses[node.name] ?? "booting",
        darkCanvas,
        onDeleteNode,
      },
    };
  });

  // Group parallel links between same node pair for offset rendering
  const pairCounts = new Map<string, number>();
  const pairSeen = new Map<string, number>();
  lab.links.forEach((link) => {
    const key = [link.endpoints[0].node, link.endpoints[1].node]
      .sort()
      .join("::");
    pairCounts.set(key, (pairCounts.get(key) ?? 0) + 1);
  });

  const flowEdges: SandboxFlowEdge[] = lab.links.map((link, idx) => {
    const [a, b] = link.endpoints;
    const key = [a.node, b.node].sort().join("::");
    const pIdx = pairSeen.get(key) ?? 0;
    pairSeen.set(key, pIdx + 1);
    return {
      id: link.id || `edge-${idx}-${a.node}-${b.node}`,
      type: "interfaceEdge",
      source: a.node,
      target: b.node,
      data: {
        sourceInterface: a.interface,
        targetInterface: b.interface,
        portChannel: link.port_channel,
        parallelIndex: pIdx,
        parallelCount: pairCounts.get(key) ?? 1,
        darkCanvas,
      },
    };
  });

  return {
    nodes: [...groupNodes, ...deviceNodes],
    edges: flowEdges,
  };
}

export function SandboxPage({ initialLabId }: { initialLabId?: string }) {
  const [title, setTitle] = useState("Untitled");
  const [saveStatus, setSaveStatus] = useState<"saved" | "saving" | "unsaved">("saved");
  const [activeColor, setActiveColor] = useState<GroupColor>("blue");
  const [activeTool, setActiveTool] = useState<SandboxToolMode>("select");
  const [linkSourceId, setLinkSourceId] = useState<string | null>(null);
  const [darkCanvas, setDarkCanvas] = useState(false);
  const [zoomPercent, setZoomPercent] = useState(100);

  const [nodes, setNodes, onNodesChange] = useNodesState<SandboxFlowNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<SandboxFlowEdge>([]);
  const [startupConfigs, setStartupConfigs] = useState<Record<string, string>>({});
  const [undoStack, setUndoStack] = useState<CanvasSnapshot[]>([]);
  const [redoStack, setRedoStack] = useState<CanvasSnapshot[]>([]);

  // Backend free-form session & terminal drawer
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessionStatus, setSessionStatus] = useState<
    "idle" | "starting" | "running" | "error"
  >("idle");
  const [nodeStatuses, setNodeStatuses] = useState<Record<string, NodeBootStatus>>({});
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [openTabNames, setOpenTabNames] = useState<string[]>([]);
  const [activeTabName, setActiveTabName] = useState("");

  // Modals & UI feedback
  const [loadingInitial, setLoadingInitial] = useState(Boolean(initialLabId));
  const [openModalVisible, setOpenModalVisible] = useState(false);
  const [availableLabs, setAvailableLabs] = useState<LabSummary[]>([]);
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedbackText, setFeedbackText] = useState("");
  const [toast, setToast] = useState<{ message: string; kind: "success" | "error" } | null>(null);

  const canvasApiRef = useRef<CanvasApiBridge | null>(null);
  const autoLoadedLabRef = useRef<string | null>(null);

  const showToast = useCallback((message: string, kind: "success" | "error" = "success") => {
    setToast({ message, kind });
    window.setTimeout(() => {
      setToast((curr) => (curr?.message === message ? null : curr));
    }, 3200);
  }, []);

  const pushHistory = useCallback(
    (currNodes: SandboxFlowNode[], currEdges: SandboxFlowEdge[]) => {
      setUndoStack((prev) => [
        ...prev.slice(-24),
        { nodes: currNodes, edges: currEdges },
      ]);
      setRedoStack([]);
      setSaveStatus("unsaved");
    },
    []
  );

  const handleDeleteNode = useCallback((nodeId: string) => {
    setNodes((prevNodes) => {
      setEdges((prevEdges) => {
        pushHistory(prevNodes, prevEdges);
        return prevEdges.filter(
          (e) => e.source !== nodeId && e.target !== nodeId
        );
      });
      return prevNodes.filter((n) => n.id !== nodeId);
    });
    setOpenTabNames((prev) => prev.filter((name) => name !== nodeId));
    setActiveTabName((prev) => (prev === nodeId ? "" : prev));
  }, [pushHistory]);

  const handleRenameNode = useCallback((nodeId: string, nextLabel: string) => {
    setNodes((prev) =>
      prev.map((n) =>
        n.id === nodeId ? ({ ...n, data: { ...n.data, label: nextLabel } } as SandboxFlowNode) : n
      )
    );
    setSaveStatus("unsaved");
  }, []);

  // Build SandboxTopologyPayload from current React Flow graph
  const buildTopologyPayload = useCallback(
    (
      flowNodes: SandboxFlowNode[],
      flowEdges: SandboxFlowEdge[],
      topoTitle: string,
      configs: Record<string, string>
    ): SandboxTopologyPayload => {
      const deviceFlowNodes = flowNodes.filter(
        (n): n is Extract<SandboxFlowNode, { type: "deviceNode" }> =>
          n.type === "deviceNode"
      );
      const labNodes: LabNode[] = deviceFlowNodes.map((n) => ({
        name: n.id,
        type: n.data.deviceType,
        image: n.data.image,
        x: Math.round(n.position.x),
        y: Math.round(n.position.y),
      }));
      const labNodeNames = new Set(labNodes.map((n) => n.name));
      const labLinks: LabLink[] = flowEdges
        .filter((e) => labNodeNames.has(e.source) && labNodeNames.has(e.target))
        .map((e) => ({
          id: e.id,
          endpoints: [
            { node: e.source, interface: e.data?.sourceInterface || "Gi0/1" },
            { node: e.target, interface: e.data?.targetInterface || "Gi0/1" },
          ],
          port_channel: e.data?.portChannel ?? null,
        }));
      const filteredConfigs: Record<string, string> = {};
      labNodes.forEach((n) => {
        if (configs[n.name]) filteredConfigs[n.name] = configs[n.name];
      });
      return {
        title: topoTitle || "Untitled",
        nodes: labNodes,
        links: labLinks,
        groups: [],
        startup_configs: filteredConfigs,
      };
    },
    []
  );

  const startSessionForTopology = useCallback(
    async (
      flowNodes: SandboxFlowNode[],
      flowEdges: SandboxFlowEdge[],
      topoTitle: string,
      configs: Record<string, string>
    ) => {
      const payload = buildTopologyPayload(flowNodes, flowEdges, topoTitle, configs);
      if (payload.nodes.length === 0) {
        showToast("Add at least one device node before starting a session.");
        return null;
      }
      setSessionStatus("starting");
      try {
        if (sessionId) {
          await stopSession(sessionId).catch(() => {});
        }
        const snap = await createSandboxSession(payload);
        setSessionId(snap.session_id);
        setSessionStatus("running");
        const runningMap: Record<string, NodeBootStatus> = {};
        payload.nodes.forEach((n) => {
          runningMap[n.name] = "running";
        });
        setNodeStatuses(runningMap);
        return snap.session_id;
      } catch (err) {
        setSessionStatus("error");
        showToast(
          err instanceof Error
            ? err.message
            : "Failed to start sandbox session.",
          "error"
        );
        return null;
      }
    },
    [buildTopologyPayload, sessionId, showToast]
  );

  const loadLabIntoSandbox = useCallback(
    async (labIdToLoad: string) => {
      setLoadingInitial(true);
      try {
        const detail = await getLab(labIdToLoad);
        const initialStatuses: Record<string, NodeBootStatus> = {};
        detail.nodes.forEach((n) => {
          initialStatuses[n.name] = "booting";
        });
        setTitle(detail.metadata.title);
        const configs = detail.startup_configs || {};
        setStartupConfigs(configs);
        setNodeStatuses(initialStatuses);
        const built = buildFlowFromLab(
          detail,
          initialStatuses,
          darkCanvas,
          handleDeleteNode,
          handleRenameNode
        );
        setNodes(built.nodes);
        setEdges(built.edges);
        setUndoStack([]);
        setRedoStack([]);
        setOpenTabNames([]);
        setActiveTabName("");
        setDrawerOpen(false);
        setSaveStatus("saved");

        await startSessionForTopology(
          built.nodes,
          built.edges,
          detail.metadata.title,
          configs
        );
      } catch (err) {
        showToast(
          err instanceof Error ? err.message : "Could not load topology."
        );
      } finally {
        setLoadingInitial(false);
      }
    },
    [
      darkCanvas,
      handleDeleteNode,
      handleRenameNode,
      showToast,
      startSessionForTopology,
    ]
  );

  // Initial load from ?lab= or saved localStorage or empty canvas
  useEffect(() => {
    listLabs()
      .then(setAvailableLabs)
      .catch(() => {});

    if (initialLabId && autoLoadedLabRef.current !== initialLabId) {
      autoLoadedLabRef.current = initialLabId;
      loadLabIntoSandbox(initialLabId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialLabId]);

  // Propagate live nodeStatuses / darkCanvas / linkSourceId into device nodes
  useEffect(() => {
    setNodes((prev) =>
      prev.map((n) => {
        if (n.type === "deviceNode") {
          const nextStatus = nodeStatuses[n.id] ?? n.data.status;
          const nextLinkSrc = activeTool === "link" && linkSourceId === n.id;
          if (
            nextStatus === n.data.status &&
            Boolean(n.data.darkCanvas) === darkCanvas &&
            Boolean(n.data.linkSourceActive) === nextLinkSrc
          ) {
            return n;
          }
          return {
            ...n,
            data: {
              ...n.data,
              status: nextStatus,
              darkCanvas,
              linkSourceActive: nextLinkSrc,
            },
          };
        }
        if (n.type === "textLabelNode" && Boolean(n.data.darkCanvas) !== darkCanvas) {
          return { ...n, data: { ...n.data, darkCanvas } };
        }
        return n;
      })
    );
    setEdges((prev) =>
      prev.map((e) =>
        Boolean(e.data?.darkCanvas) === darkCanvas
          ? e
          : { ...e, data: { ...e.data!, darkCanvas } }
      )
    );
  }, [nodeStatuses, darkCanvas, activeTool, linkSourceId]);

  const connectDevices = useCallback(
    (sourceId: string, targetId: string) => {
      if (sourceId === targetId) return;
      const srcNode = nodes.find((n) => n.id === sourceId);
      const dstNode = nodes.find((n) => n.id === targetId);
      if (
        !srcNode ||
        !dstNode ||
        srcNode.type !== "deviceNode" ||
        dstNode.type !== "deviceNode"
      ) {
        return;
      }

      pushHistory(nodes, edges);
      const srcIface = nextAvailableInterface(
        sourceId,
        srcNode.data.deviceType,
        edges
      );
      const dstIface = nextAvailableInterface(
        targetId,
        dstNode.data.deviceType,
        edges
      );
      const pairKey = [sourceId, targetId].sort().join("::");
      const existingSamePair = edges.filter(
        (e) => [e.source, e.target].sort().join("::") === pairKey
      );
      const nextCount = existingSamePair.length + 1;

      const updatedExisting = edges.map((e) => {
        if ([e.source, e.target].sort().join("::") !== pairKey) return e;
        return {
          ...e,
          data: { ...e.data!, parallelCount: nextCount },
        };
      });

      const newEdge: SandboxFlowEdge = {
        id: `edge-${Date.now()}-${sourceId}-${targetId}`,
        type: "interfaceEdge",
        source: sourceId,
        target: targetId,
        data: {
          sourceInterface: srcIface,
          targetInterface: dstIface,
          parallelIndex: nextCount - 1,
          parallelCount: nextCount,
          darkCanvas,
        },
      };

      setEdges([...updatedExisting, newEdge]);
    },
    [darkCanvas, edges, nodes, pushHistory]
  );

  const onConnect = useCallback(
    (connection: Connection) => {
      if (connection.source && connection.target) {
        connectDevices(connection.source, connection.target);
      }
    },
    [connectDevices]
  );

  function handleAddDevice(deviceType: NodeType) {
    pushHistory(nodes, edges);
    const prefix = NODE_PREFIX[deviceType] || "N";
    const existingIds = new Set(nodes.map((n) => n.id));
    let idx = 1;
    while (existingIds.has(`${prefix}${idx}`)) idx += 1;
    const name = `${prefix}${idx}`;
    const count = nodes.filter((n) => n.type === "deviceNode").length;

    const newNode: SandboxFlowNode = {
      id: name,
      type: "deviceNode",
      position: { x: 180 + (count % 5) * 110, y: 160 + Math.floor(count / 5) * 100 },
      data: {
        label: name,
        deviceType,
        image: DEFAULT_IMAGES[deviceType],
        status: sessionStatus === "running" ? "booting" : "disconnected",
        darkCanvas,
        onDeleteNode: handleDeleteNode,
      },
    };
    setNodes((prev) => [...prev, newNode]);
    setNodeStatuses((prev) => ({
      ...prev,
      [name]: sessionStatus === "running" ? "booting" : "disconnected",
    }));
  }

  function handleAddTextLabel() {
    pushHistory(nodes, edges);
    const id = `label-${Date.now()}`;
    setNodes((prev) => [
      ...prev,
      {
        id,
        type: "textLabelNode",
        position: { x: 260, y: 110 },
        data: {
          label: "Annotation",
          darkCanvas,
          onDeleteNode: handleDeleteNode,
          onRenameNode: handleRenameNode,
        },
      },
    ]);
  }

  function handleAddGroupBox() {
    pushHistory(nodes, edges);
    const id = `group-${Date.now()}`;
    const count = nodes.filter((n) => n.type === "groupBoxNode").length + 1;
    setNodes((prev) => [
      {
        id,
        type: "groupBoxNode",
        position: { x: 140 + count * 20, y: 120 + count * 20 },
        zIndex: -1,
        style: { width: 260, height: 180 },
        data: {
          label: `vlan ${count * 10}`,
          color: activeColor,
          onDeleteNode: handleDeleteNode,
          onRenameNode: handleRenameNode,
        },
      },
      ...prev,
    ]);
  }

  function handleUndo() {
    if (undoStack.length === 0) return;
    const prev = undoStack[undoStack.length - 1];
    setRedoStack((r) => [...r, { nodes, edges }]);
    setUndoStack((u) => u.slice(0, -1));
    setNodes(prev.nodes);
    setEdges(prev.edges);
  }

  function handleRedo() {
    if (redoStack.length === 0) return;
    const next = redoStack[redoStack.length - 1];
    setUndoStack((u) => [...u, { nodes, edges }]);
    setRedoStack((r) => r.slice(0, -1));
    setNodes(next.nodes);
    setEdges(next.edges);
  }

  function handleNodeClick(node: SandboxFlowNode) {
    if (activeTool !== "link" || node.type !== "deviceNode") return;
    if (!linkSourceId) {
      setLinkSourceId(node.id);
      return;
    }
    if (linkSourceId !== node.id) {
      connectDevices(linkSourceId, node.id);
    }
    setLinkSourceId(null);
  }

  async function handleNodeDoubleClick(node: SandboxFlowNode) {
    if (node.type !== "deviceNode") return;
    let activeSid = sessionId;
    if (!activeSid) {
      activeSid = await startSessionForTopology(
        nodes,
        edges,
        title,
        startupConfigs
      );
      if (!activeSid) return;
    }

    setDrawerOpen(true);
    setOpenTabNames((prev) =>
      prev.includes(node.id) ? prev : [...prev, node.id]
    );
    setActiveTabName(node.id);
  }

  function handleCloseTab(name: string) {
    setOpenTabNames((prev) => {
      const next = prev.filter((t) => t !== name);
      if (activeTabName === name) {
        setActiveTabName(next[next.length - 1] ?? "");
      }
      if (next.length === 0) {
        setDrawerOpen(false);
      }
      return next;
    });
  }

  function handleFileAction(action: "new" | "open" | "save" | "export") {
    if (action === "new") {
      if (sessionId) {
        stopSession(sessionId).catch(() => {});
        setSessionId(null);
      }
      setSessionStatus("idle");
      setTitle("Untitled");
      setNodes([]);
      setEdges([]);
      setStartupConfigs({});
      setUndoStack([]);
      setRedoStack([]);
      setOpenTabNames([]);
      setActiveTabName("");
      setDrawerOpen(false);
      setSaveStatus("saved");
      return;
    }

    if (action === "open") {
      setOpenModalVisible(true);
      return;
    }

    const payload = buildTopologyPayload(nodes, edges, title, startupConfigs);
    if (action === "save") {
      setSaveStatus("saving");
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
      window.setTimeout(() => {
        setSaveStatus("saved");
        showToast("Topology saved locally.");
      }, 250);
      return;
    }

    if (action === "export") {
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${(title || "untitled").toLowerCase().replace(/\s+/g, "-")}.json`;
      a.click();
      URL.revokeObjectURL(url);
      showToast("Exported topology JSON.");
    }
  }

  const deviceNodes = useMemo(
    () =>
      nodes
        .filter(
          (n): n is Extract<SandboxFlowNode, { type: "deviceNode" }> =>
            n.type === "deviceNode"
        )
        .map(
          (n): LabNode => ({
            name: n.id,
            type: (n.data as DeviceNodeData).deviceType,
            image: (n.data as DeviceNodeData).image,
          })
        ),
    [nodes]
  );

  const runningCount = useMemo(
    () =>
      deviceNodes.filter((n) => (nodeStatuses[n.name] ?? "disconnected") === "running")
        .length,
    [deviceNodes, nodeStatuses]
  );

  const selectedCount = useMemo(
    () => nodes.filter((n) => n.selected).length,
    [nodes]
  );

  return (
    <div className="relative flex h-screen w-screen flex-col overflow-hidden bg-[#F8FAFC] text-[#1E293B]">
      {/* Fixed vertical Feedback tab on left edge */}
      <button
        type="button"
        onClick={() => setFeedbackOpen(true)}
        className="fixed left-0 top-1/2 z-40 rounded-r-md bg-[#2563EB] px-1.5 py-3 text-[11px] font-semibold tracking-wide text-white shadow-md transition-colors hover:bg-[#1D4ED8] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
        style={{
          writingMode: "vertical-rl",
          transform: "translateY(-50%) rotate(180deg)",
        }}
      >
        Feedback
      </button>

      {toast && (
        <div
          role="status"
          aria-live="polite"
          className={`fixed right-4 top-16 z-50 flex items-center gap-2 rounded-lg px-4 py-2 text-xs font-semibold text-white shadow-lg ${
            toast.kind === "error" ? "bg-red-600" : "bg-[#16A34A]"
          }`}
        >
          <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
          <span>{toast.message}</span>
        </div>
      )}

      {/* Main canvas area */}
      <div className="relative flex min-h-0 flex-1 flex-col">
        <SandboxToolbar
          title={title}
          onTitleChange={(next) => {
            setTitle(next);
            setSaveStatus("unsaved");
          }}
          saveStatus={saveStatus}
          activeColor={activeColor}
          onColorChange={setActiveColor}
          activeTool={activeTool}
          onToolChange={(tool) => {
            setActiveTool(tool);
            setLinkSourceId(null);
          }}
          onAddDevice={handleAddDevice}
          onAddTextLabel={handleAddTextLabel}
          onAddGroupBox={handleAddGroupBox}
          onFileAction={handleFileAction}
          canUndo={undoStack.length > 0}
          canRedo={redoStack.length > 0}
          onUndo={handleUndo}
          onRedo={handleRedo}
          sessionStatus={sessionStatus}
          onStartOrSyncSession={() =>
            startSessionForTopology(nodes, edges, title, startupConfigs)
          }
        />

        {loadingInitial ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 bg-[#F8FAFC]">
            <Loader2 className="h-7 w-7 animate-spin text-[#2563EB]" aria-hidden="true" />
            <p className="text-xs font-medium text-[#64748B]">
              Loading topology into Sandbox...
            </p>
          </div>
        ) : (
          <Suspense fallback={<SandboxCanvasFallback />}>
            <SandboxCanvas
              nodes={nodes}
              edges={edges}
              activeTool={activeTool}
              darkCanvas={darkCanvas}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodeClick={handleNodeClick}
              onNodeDoubleClick={handleNodeDoubleClick}
              onZoomChange={setZoomPercent}
              onRegisterApi={(api) => {
                canvasApiRef.current = api;
              }}
            />
          </Suspense>
        )}

        {/* Link mode helper pill */}
        {activeTool === "link" && (
          <div className="pointer-events-none absolute left-1/2 top-16 z-20 -translate-x-1/2 rounded-full border border-[#BFDBFE] bg-[#EFF6FF] px-3 py-1 text-xs font-medium text-[#1D4ED8] shadow-xs">
            {linkSourceId
              ? `Select target device to link from ${linkSourceId}`
              : "Click source device, then target device to connect"}
          </div>
        )}

        {/* Bottom-left status pill */}
        <div
          aria-live="polite"
          className="pointer-events-none absolute bottom-3 left-6 z-20 rounded-md border border-[#E2E8F0] bg-white/95 px-3 py-1.5 text-xs font-medium text-[#475569] shadow-xs"
        >
          {deviceNodes.length} {deviceNodes.length === 1 ? "node" : "nodes"} ·{" "}
          {runningCount} running · {selectedCount} selected
        </div>

        {/* Bottom-right zoom controls */}
        <div className="absolute bottom-3 right-4 z-20">
          <ZoomControls
            zoomPercent={zoomPercent}
            darkCanvas={darkCanvas}
            onFitView={() => canvasApiRef.current?.fitView()}
            onZoomOut={() => canvasApiRef.current?.zoomOut()}
            onZoomIn={() => canvasApiRef.current?.zoomIn()}
            onToggleTheme={() => setDarkCanvas((d) => !d)}
            onFeedback={() => setFeedbackOpen(true)}
          />
        </div>
      </div>

      {/* Bottom Terminal Drawer */}
      <BottomDrawer
        open={drawerOpen}
        sessionId={sessionId}
        allNodes={deviceNodes}
        startupConfigs={startupConfigs}
        openTabNames={openTabNames}
        activeTabName={activeTabName}
        nodeStatuses={nodeStatuses}
        onSelectTab={setActiveTabName}
        onCloseTab={handleCloseTab}
        onCloseDrawer={() => setDrawerOpen(false)}
        onNodeStatusChange={(name, status) =>
          setNodeStatuses((prev) =>
            prev[name] === status ? prev : { ...prev, [name]: status }
          )
        }
        onSessionExpired={() => {
          setSessionId(null);
          setSessionStatus("idle");
          startSessionForTopology(nodes, edges, title, startupConfigs);
        }}
      />

      {/* File -> Open Modal */}
      <Modal
        open={openModalVisible}
        title="Open Saved Lab Topology"
        onClose={() => setOpenModalVisible(false)}
        maxWidthClass="max-w-md"
      >
        <div className="space-y-2">
          {availableLabs.length === 0 ? (
            <p className="text-xs text-[#64748B]">
              No saved lab definitions found.
            </p>
          ) : (
            availableLabs.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setOpenModalVisible(false);
                  loadLabIntoSandbox(item.id);
                }}
                className="w-full rounded-lg border border-[#E2E8F0] bg-white p-3 text-left transition-colors hover:border-[#2563EB] hover:bg-[#EFF6FF]"
              >
                <div className="text-xs font-semibold text-[#1E293B]">
                  {item.title}
                </div>
                <div className="mt-1 text-[11px] text-[#64748B]">
                  {item.node_count} nodes · {item.course}
                </div>
              </button>
            ))
          )}
        </div>
      </Modal>

      {/* Feedback Modal */}
      <Modal
        open={feedbackOpen}
        title="Send Sandbox Feedback"
        onClose={() => setFeedbackOpen(false)}
        maxWidthClass="max-w-md"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setFeedbackOpen(false);
            setFeedbackText("");
            showToast("Thank you for your feedback!");
          }}
          className="space-y-3"
        >
          <textarea
            rows={4}
            required
            value={feedbackText}
            onChange={(e) => setFeedbackText(e.target.value)}
            placeholder="Share feedback or report an issue in Sandbox..."
            className="w-full rounded-md border border-[#E2E8F0] p-2.5 text-xs text-[#1E293B] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setFeedbackOpen(false)}
              className="h-8 rounded-md border border-[#E2E8F0] px-3 text-xs font-medium text-[#1E293B]"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="h-8 rounded-md bg-[#2563EB] px-3 text-xs font-semibold text-white hover:bg-[#1D4ED8]"
            >
              Submit Feedback
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
