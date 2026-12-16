import { ApiError } from "../api/labs";
import {
  defaultTerminalContext,
  publishSessionStateUpdate,
  type NodeCommandResponse,
  type TerminalContextState,
} from "../api/sessions";
import type { LabNode, NodeBootStatus } from "../types/lab";
import { completeCommandPrefix, listHelpOptions } from "./cliGrammar";
import { LineEditor, renderLineRedraw, splitPasteLines } from "./lineEditor";
import { playOutputLines } from "./terminalPlayback";

export interface DeviceTerminalSession {
  kind: "switch" | "pc";
  context: TerminalContextState;
  prompt: string;
  transcript: string;
  editor: LineEditor;
  busy: boolean;
  abortController: AbortController | null;
}

export interface TerminalControllerHost {
  getSessionId: () => string | null;
  getNodes: () => LabNode[];
  getActiveNode: () => string;
  getCols: () => number;
  writeRaw: (nodeName: string, data: string) => void;
  clearScreen: (nodeName: string) => void;
  resetDisplayForNode: (nodeName: string, fullText: string) => void;
  runCommand: (
    sessionId: string,
    nodeName: string,
    command: string,
    context: TerminalContextState
  ) => Promise<NodeCommandResponse>;
  onStatusChange: (nodeName: string, status: NodeBootStatus) => void;
  onSessionExpired?: () => void;
  onStateUpdate?: (resp: NodeCommandResponse) => void;
}

export function isPcNodeName(nodes: LabNode[], nodeName: string): boolean {
  const node = nodes.find((n) => n.name === nodeName);
  if (!node) return nodeName.toUpperCase().startsWith("PC");
  const t = node.type.toLowerCase();
  return t === "host" || t === "desktop" || t === "pc" || t === "lab_pc";
}

function initialPrompt(kind: "switch" | "pc", nodeName: string): string {
  return kind === "pc" ? "C:\\>" : `${nodeName}> `;
}

function initialBanner(kind: "switch" | "pc", nodeName: string): string {
  if (kind === "pc") {
    return (
      `NetLab Simulated PC ${nodeName} - networking console\r\n` +
      `Simulated networking lab (stateless HTTPS command runner).\r\n` +
      `Type 'help' for supported commands.\r\n\r\n`
    );
  }
  return (
    `NetLab Console — ${nodeName} (Simulated networking lab)\r\n` +
    `Type 'enable' then 'configure terminal' to begin configuration.\r\n\r\n`
  );
}

export class TerminalSessionController {
  private devices: Record<string, DeviceTerminalSession> = {};
  private readonly host: TerminalControllerHost;

  constructor(host: TerminalControllerHost) {
    this.host = host;
  }

  getOrInitDevice(nodeName: string): DeviceTerminalSession {
    const existing = this.devices[nodeName];
    if (existing) return existing;
    const kind = isPcNodeName(this.host.getNodes(), nodeName) ? "pc" : "switch";
    const entry: DeviceTerminalSession = {
      kind,
      context: defaultTerminalContext(),
      prompt: initialPrompt(kind, nodeName),
      transcript: initialBanner(kind, nodeName),
      editor: new LineEditor(),
      busy: false,
      abortController: null,
    };
    this.devices[nodeName] = entry;
    return entry;
  }

  getDevice(nodeName: string): DeviceTerminalSession | undefined {
    return this.devices[nodeName];
  }

  getFullDisplayBuffer(nodeName: string): string {
    const entry = this.getOrInitDevice(nodeName);
    return `${entry.transcript}${entry.prompt}${entry.editor.buffer}`;
  }

  clearDeviceOutput(nodeName: string): void {
    const entry = this.getOrInitDevice(nodeName);
    entry.transcript = "";
    this.host.resetDisplayForNode(
      nodeName,
      `${entry.prompt}${entry.editor.buffer}`
    );
  }

  resetAll(): void {
    Object.values(this.devices).forEach((entry) => {
      entry.abortController?.abort();
      entry.abortController = null;
      entry.busy = false;
    });
    this.devices = {};
    const active = this.host.getActiveNode();
    if (active && this.host.getSessionId()) {
      const entry = this.getOrInitDevice(active);
      this.host.resetDisplayForNode(
        active,
        `${entry.transcript}${entry.prompt}`
      );
      this.host.onStatusChange(active, "running");
    }
  }

  handleResize(nodeName: string): void {
    const entry = this.devices[nodeName];
    if (!entry) return;
    const redraw = renderLineRedraw(
      entry.prompt,
      entry.editor.buffer,
      entry.editor.cursor,
      entry.editor.buffer,
      entry.editor.cursor,
      this.host.getCols()
    );
    this.host.writeRaw(nodeName, redraw);
  }

  private redrawFrom(
    nodeName: string,
    prevBuf: string,
    prevCursor: number
  ): void {
    const entry = this.getOrInitDevice(nodeName);
    const seq = renderLineRedraw(
      entry.prompt,
      prevBuf,
      prevCursor,
      entry.editor.buffer,
      entry.editor.cursor,
      this.host.getCols()
    );
    this.host.writeRaw(nodeName, seq);
  }

  private appendTranscript(nodeName: string, text: string): void {
    const entry = this.getOrInitDevice(nodeName);
    entry.transcript += text;
    if (entry.transcript.length > 100_000) {
      entry.transcript = entry.transcript.slice(-80_000);
    }
    this.host.writeRaw(nodeName, text);
  }

  private async executeSingleCommand(
    nodeName: string,
    rawCommand: string,
    controller: AbortController
  ): Promise<boolean> {
    const entry = this.getOrInitDevice(nodeName);
    const sid = this.host.getSessionId();
    const trimmed = rawCommand.replace(/\r/g, "").trimEnd();

    this.appendTranscript(nodeName, `${entry.prompt}${trimmed}\r\n`);
    entry.editor.clearLine();

    if (!sid) {
      this.appendTranscript(nodeName, `[NetLab] No active session.\r\n`);
      return false;
    }

    if (!trimmed.trim()) {
      return true;
    }

    entry.editor.recordHistory(trimmed);

    try {
      const resp = await this.host.runCommand(
        sid,
        nodeName,
        trimmed.trim(),
        entry.context
      );
      if (this.host.getSessionId() !== sid || controller.signal.aborted) {
        return false;
      }

      entry.context = resp.terminal_context;
      entry.prompt = resp.prompt || entry.prompt;
      this.host.onStatusChange(nodeName, "running");
      this.host.onStateUpdate?.(resp);
      publishSessionStateUpdate(sid, resp);

      if (resp.clear_screen) {
        entry.transcript = "";
        this.host.clearScreen(nodeName);
      }

      const playback = await playOutputLines(
        resp.output_lines,
        (line) => {
          this.appendTranscript(nodeName, `${line.text}\r\n`);
        },
        { signal: controller.signal }
      );

      if (playback.aborted || controller.signal.aborted) {
        return false;
      }
      return true;
    } catch (err) {
      if (controller.signal.aborted || this.host.getSessionId() !== sid) {
        return false;
      }
      if (err instanceof ApiError) {
        if (err.status === 410 || err.status === 404) {
          this.appendTranscript(
            nodeName,
            `[NetLab] Session expired (${err.status}): ${err.message}\r\n`
          );
          this.host.onStatusChange(nodeName, "disconnected");
          this.host.onSessionExpired?.();
          return false;
        }
        if (err.status === 401 || err.status === 403) {
          this.appendTranscript(
            nodeName,
            `[NetLab] Session unauthorized (${err.status}): ${err.message}\r\n`
          );
          this.host.onStatusChange(nodeName, "disconnected");
          return false;
        }
        if (err.status === 409) {
          this.appendTranscript(
            nodeName,
            `[NetLab] Concurrent edit conflict (409). State synced; retry command.\r\n`
          );
          return true;
        }
        this.appendTranscript(
          nodeName,
          `[NetLab] Error (${err.status}): ${err.message}\r\n`
        );
        return true;
      }
      this.appendTranscript(
        nodeName,
        `[NetLab] Request failed: ${err instanceof Error ? err.message : "network error"}\r\n`
      );
      return false;
    }
  }

  private async runLineSequence(
    nodeName: string,
    commands: string[],
    overridePromptDisplay?: string
  ): Promise<void> {
    const entry = this.getOrInitDevice(nodeName);
    const controller = new AbortController();
    entry.busy = true;
    entry.abortController = controller;

    // Move screen cursor past user's already-echoed active line before writing transcript lines
    const preLen = entry.prompt.length + entry.editor.buffer.length;
    if (overridePromptDisplay === undefined && entry.editor.cursor < entry.editor.length) {
      this.redrawFrom(nodeName, entry.editor.buffer, entry.editor.cursor);
    }
    void preLen;
    // Erase the uncommitted visual prompt+buffer so executeSingleCommand prints clean prompt+line
    const redrawClear = renderLineRedraw(
      "",
      `${entry.prompt}${entry.editor.buffer}`,
      `${entry.prompt}${entry.editor.buffer}`.length,
      "",
      0,
      this.host.getCols()
    );
    this.host.writeRaw(nodeName, redrawClear);

    try {
      for (const cmd of commands) {
        if (controller.signal.aborted) break;
        const ok = await this.executeSingleCommand(nodeName, cmd, controller);
        if (!ok) break;
      }
      if (!controller.signal.aborted) {
        this.host.writeRaw(nodeName, `${entry.prompt}${entry.editor.buffer}`);
      }
    } finally {
      if (entry.abortController === controller) {
        entry.abortController = null;
      }
      entry.busy = false;
    }
  }

  async handleInput(nodeName: string, data: string): Promise<void> {
    if (!nodeName || !data) return;
    const entry = this.getOrInitDevice(nodeName);

    // 1. Ctrl+C (\x03): cancel paste / playback / input line immediately
    if (data === "\x03") {
      if (entry.busy && entry.abortController) {
        entry.abortController.abort();
        entry.abortController = null;
        entry.busy = false;
      }
      const cancelled = `${entry.prompt}${entry.editor.buffer}^C\r\n`;
      entry.editor.clearLine();
      entry.transcript += cancelled;
      this.host.writeRaw(nodeName, `^C\r\n${entry.prompt}`);
      return;
    }

    // Ignore all other input while command or ping stream or paste is in flight
    if (entry.busy) {
      return;
    }

    // 2. Multi-line paste detection (any chunk > 1 char containing CR or LF)
    if (data.length > 1 && /[\r\n]/.test(data)) {
      const rawLines = splitPasteLines(data);
      // Trim trailing blank line caused by clipboard ending with '\n'
      while (rawLines.length > 0 && rawLines[rawLines.length - 1] === "") {
        rawLines.pop();
      }
      const linesToRun: string[] = [];
      for (let i = 0; i < rawLines.length; i += 1) {
        const line = i === 0 && entry.editor.buffer
          ? `${entry.editor.buffer}${rawLines[0]}`
          : rawLines[i];
        if (line.trim().length > 0) {
          linesToRun.push(line);
        }
      }
      if (linesToRun.length > 0) {
        await this.runLineSequence(nodeName, linesToRun);
      }
      return;
    }

    // 3. Ctrl+Z (\x1a): on switch in config* mode, behave like `end`
    if (data === "\x1a") {
      if (
        entry.kind === "switch" &&
        entry.context.mode.startsWith("config")
      ) {
        await this.runLineSequence(nodeName, ["end"]);
      }
      return;
    }

    // 4. Enter (\r or \n)
    if (data === "\r" || data === "\n") {
      const cmd = entry.editor.buffer;
      await this.runLineSequence(nodeName, [cmd]);
      return;
    }

    // 5. Ctrl+L (\x0c): clear screen, keep current edited line & cursor
    if (data === "\x0c") {
      entry.transcript = "";
      this.host.clearScreen(nodeName);
      const seq = renderLineRedraw(
        entry.prompt,
        "",
        0,
        entry.editor.buffer,
        entry.editor.cursor,
        this.host.getCols()
      );
      this.host.writeRaw(nodeName, seq);
      return;
    }

    // Snapshot previous editor state for ANSI redraw
    const prevBuf = entry.editor.buffer;
    const prevCursor = entry.editor.cursor;

    // 6. Cursor movement keys & line editing controls
    if (data === "\x1b[D" || data === "\x02") {
      if (entry.editor.moveLeft()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x1b[C" || data === "\x06") {
      if (entry.editor.moveRight()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (
      data === "\x1b[H" ||
      data === "\x1bOH" ||
      data === "\x1b[1~" ||
      data === "\x01"
    ) {
      if (entry.editor.moveHome()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (
      data === "\x1b[F" ||
      data === "\x1bOF" ||
      data === "\x1b[4~" ||
      data === "\x05"
    ) {
      if (entry.editor.moveEnd()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x7f" || data === "\b") {
      if (entry.editor.backspace()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x1b[3~" || data === "\x04") {
      if (entry.editor.deleteAtCursor()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x17") {
      if (entry.editor.deleteWordBackward()) {
        this.redrawFrom(nodeName, prevBuf, prevCursor);
      }
      return;
    }
    if (data === "\x15") {
      if (entry.editor.deleteToStart()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x0b") {
      if (entry.editor.deleteToEnd()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x1b[A" || data === "\x1bOA") {
      if (entry.editor.historyPrev()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }
    if (data === "\x1b[B" || data === "\x1bOB") {
      if (entry.editor.historyNext()) this.redrawFrom(nodeName, prevBuf, prevCursor);
      return;
    }

    // 7. Tab completion
    if (data === "\t") {
      const completed = completeCommandPrefix(
        entry.kind,
        entry.context.mode,
        entry.editor.buffer
      );
      if (completed.text !== entry.editor.buffer) {
        entry.editor.setBuffer(completed.text);
        this.redrawFrom(nodeName, prevBuf, prevCursor);
      } else if (completed.options.length > 1) {
        const listLine = `\r\n${completed.options.join("  ")}\r\n`;
        entry.transcript += `${entry.prompt}${entry.editor.buffer}${listLine}`;
        this.host.writeRaw(nodeName, `${listLine}${entry.prompt}${entry.editor.buffer}`);
      }
      return;
    }

    // 8. Context `?` help at end of current command
    if (data === "?" && entry.editor.cursor === entry.editor.length) {
      const options = listHelpOptions(
        entry.kind,
        entry.context.mode,
        entry.editor.buffer
      );
      if (options.length > 0) {
        const lines = options.map((opt) => `  ${opt.keyword.padEnd(18)} ${opt.help}`);
        const block = `?\r\n${lines.join("\r\n")}\r\n`;
        entry.transcript += `${entry.prompt}${entry.editor.buffer}${block}`;
        this.host.writeRaw(nodeName, block);
        const seq = renderLineRedraw(
          entry.prompt,
          "",
          0,
          entry.editor.buffer,
          entry.editor.cursor,
          this.host.getCols()
        );
        this.host.writeRaw(nodeName, seq);
        return;
      }
    }

    // Ignore other unhandled ANSI control sequences
    if (data.startsWith("\x1b")) {
      return;
    }

    // 9. Insert printable text (supporting mid-line insertion & wide chars)
    const cleanText = data.replace(/[\x00-\x1f\x7f]/g, "");
    if (!cleanText) return;
    entry.editor.insertText(cleanText);
    this.redrawFrom(nodeName, prevBuf, prevCursor);
  }
}
