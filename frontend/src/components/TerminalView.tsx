import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
} from "react";
import "@xterm/xterm/css/xterm.css";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { RotateCw } from "lucide-react";
import { executeNodeCommand, type NodeCommandResponse } from "../api/sessions";
import type { LabNode, NodeBootStatus } from "../types/lab";
import { TerminalSessionController } from "../utils/terminalController";

export interface TerminalViewHandle {
  getTextContent: () => string;
  resetAll: () => void;
}

export interface TerminalViewProps {
  sessionId: string | null;
  nodes: LabNode[];
  activeNodeName: string;
  nodeStatuses: Record<string, NodeBootStatus>;
  onNodeStatusChange: (nodeName: string, status: NodeBootStatus) => void;
  onSessionExpired?: () => void;
  onStateUpdate?: (resp: NodeCommandResponse) => void;
}

export const TerminalView = forwardRef<TerminalViewHandle, TerminalViewProps>(
  function TerminalView(
    {
      sessionId,
      nodes,
      activeNodeName,
      nodeStatuses,
      onNodeStatusChange,
      onSessionExpired,
      onStateUpdate,
    },
    ref
  ) {
    const containerRef = useRef<HTMLDivElement>(null);
    const termRef = useRef<Terminal | null>(null);
    const fitAddonRef = useRef<FitAddon | null>(null);

    const sessionIdRef = useRef(sessionId);
    sessionIdRef.current = sessionId;
    const nodesRef = useRef(nodes);
    nodesRef.current = nodes;
    const activeNodeRef = useRef(activeNodeName);
    activeNodeRef.current = activeNodeName;
    const onStatusChangeRef = useRef(onNodeStatusChange);
    onStatusChangeRef.current = onNodeStatusChange;
    const onSessionExpiredRef = useRef(onSessionExpired);
    onSessionExpiredRef.current = onSessionExpired;
    const onStateUpdateRef = useRef(onStateUpdate);
    onStateUpdateRef.current = onStateUpdate;

    const controllerRef = useRef<TerminalSessionController | null>(null);
    if (!controllerRef.current) {
      controllerRef.current = new TerminalSessionController({
        getSessionId: () => sessionIdRef.current,
        getNodes: () => nodesRef.current,
        getActiveNode: () => activeNodeRef.current,
        getCols: () => termRef.current?.cols ?? 80,
        writeRaw: (nodeName, data) => {
          if (activeNodeRef.current === nodeName && termRef.current) {
            termRef.current.write(data);
          }
        },
        clearScreen: (nodeName) => {
          if (activeNodeRef.current === nodeName && termRef.current) {
            termRef.current.clear();
          }
        },
        resetDisplayForNode: (nodeName, fullText) => {
          if (activeNodeRef.current === nodeName && termRef.current) {
            termRef.current.reset();
            termRef.current.write(fullText);
          }
        },
        runCommand: executeNodeCommand,
        onStatusChange: (nodeName, st) => onStatusChangeRef.current(nodeName, st),
        onSessionExpired: () => onSessionExpiredRef.current?.(),
        onStateUpdate: (resp) => onStateUpdateRef.current?.(resp),
      });
    }

    useImperativeHandle(
      ref,
      () => ({
        getTextContent: () => {
          const term = termRef.current;
          if (!term) return "";
          const buf = term.buffer.active;
          const lines: string[] = [];
          for (let i = 0; i < buf.length; i += 1) {
            const line = buf.getLine(i);
            if (line) lines.push(line.translateToString(true));
          }
          while (lines.length > 0 && lines[lines.length - 1] === "") {
            lines.pop();
          }
          return lines.join("\n");
        },
        resetAll: () => {
          controllerRef.current?.resetAll();
        },
      }),
      []
    );

    // Initialize xterm.js instance once
    useEffect(() => {
      const el = containerRef.current;
      if (!el) return;

      const term = new Terminal({
        cursorBlink: true,
        fontSize: 13,
        fontFamily:
          '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
        theme: {
          background: "#0A0A0A",
          foreground: "#E5E7EB",
          cursor: "#E5E7EB",
          selectionBackground: "#2563EB66",
        },
        scrollback: 2000,
        convertEol: false,
      });

      const fitAddon = new FitAddon();
      term.loadAddon(fitAddon);
      term.open(el);
      fitAddon.fit();

      termRef.current = term;
      fitAddonRef.current = fitAddon;

      const dataDisposable = term.onData((data) => {
        const nodeName = activeNodeRef.current;
        if (!nodeName) return;
        void controllerRef.current?.handleInput(nodeName, data);
      });

      const resizeDisposable = term.onResize(() => {
        const nodeName = activeNodeRef.current;
        if (nodeName) {
          controllerRef.current?.handleResize(nodeName);
        }
      });

      const resizeObserver = new ResizeObserver(() => {
        try {
          fitAddon.fit();
        } catch {
          // Ignore fit calls while hidden
        }
      });
      resizeObserver.observe(el);

      return () => {
        resizeObserver.disconnect();
        resizeDisposable.dispose();
        dataDisposable.dispose();
        controllerRef.current?.resetAll();
        term.dispose();
        termRef.current = null;
        fitAddonRef.current = null;
      };
    }, []);

    // Reset per-device contexts when sessionId changes
    useEffect(() => {
      controllerRef.current?.resetAll();
    }, [sessionId]);

    // Render active device transcript, prompt & editable buffer on tab switch
    useEffect(() => {
      const term = termRef.current;
      const ctrl = controllerRef.current;
      if (!term || !ctrl || !activeNodeName || !sessionId) return;

      term.reset();
      const entry = ctrl.getOrInitDevice(activeNodeName);
      term.write(`${entry.transcript}${entry.prompt}${entry.editor.buffer}`);
      ctrl.handleResize(activeNodeName);
      onStatusChangeRef.current(activeNodeName, "running");
      fitAddonRef.current?.fit();
      term.focus();
    }, [activeNodeName, sessionId]);

    const activeStatus = nodeStatuses[activeNodeName] ?? "running";

    function handleClearTerminal() {
      if (!activeNodeName) return;
      controllerRef.current?.clearDeviceOutput(activeNodeName);
      termRef.current?.focus();
    }

    return (
      <div className="relative flex flex-1 flex-col overflow-hidden bg-[#0A0A0A]">
        {nodes.length === 0 ? (
          <div className="flex flex-1 items-center justify-center text-xs text-slate-400">
            Select a device to open its console.
          </div>
        ) : (
          <>
            <div
              ref={containerRef}
              onClick={() => termRef.current?.focus()}
              className="flex-1 overflow-hidden p-2.5 pb-10"
              aria-label={`${activeNodeName} terminal console`}
            />

            <div className="absolute bottom-2.5 left-2.5 z-10 flex items-center gap-2">
              <button
                type="button"
                onClick={handleClearTerminal}
                title={`Clear ${activeNodeName} terminal output`}
                aria-label={`Clear ${activeNodeName} terminal output`}
                className="inline-flex h-7 w-7 items-center justify-center rounded border border-slate-700 bg-[#171717] text-slate-300 transition-colors hover:border-slate-500 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#2563EB]"
              >
                <RotateCw className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
              <span className="text-[11px] font-mono text-slate-400">
                {activeStatus === "disconnected"
                  ? `Session inactive (${activeNodeName})`
                  : `Ready • HTTPS (${activeNodeName})`}
              </span>
            </div>
          </>
        )}
      </div>
    );
  }
);

export default TerminalView;
