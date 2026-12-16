import { describe, expect, it, vi } from "vitest";
import {
  defaultTerminalContext,
  type NodeCommandResponse,
  type TaskCheckState,
} from "../api/sessions";
import type { LabNode } from "../types/lab";
import { completeCommandPrefix, listHelpOptions } from "./cliGrammar";
import {
  LineEditor,
  renderLineRedraw,
  splitPasteLines,
  stringDisplayWidth,
} from "./lineEditor";
import { TerminalSessionController } from "./terminalController";

function dummyTaskState(): TaskCheckState {
  return {
    session_id: "sess-1",
    completed_task_ids: [],
    task_results: {},
    total_tasks: 6,
    all_passed: false,
    flag: null,
    checking: false,
    last_checked_at: null,
  };
}

describe("LineEditor pure state machine", () => {
  it("supports middle insertion, cursor navigation, backspace, and delete boundaries", () => {
    const ed = new LineEditor();
    expect(ed.backspace()).toBe(false);
    expect(ed.deleteAtCursor()).toBe(false);
    expect(ed.moveLeft()).toBe(false);
    expect(ed.moveRight()).toBe(false);

    ed.insertText("sh vlan");
    expect(ed.buffer).toBe("sh vlan");
    expect(ed.cursor).toBe(7);

    // Move left 4 times -> cursor before "vlan" -> insert "ow "
    ed.moveLeft();
    ed.moveLeft();
    ed.moveLeft();
    ed.moveLeft();
    expect(ed.cursor).toBe(3);

    // Backspace removes space before "vlan" -> insert "ow "
    ed.insertText("test ");
    expect(ed.buffer).toBe("sh test vlan");
    expect(ed.cursor).toBe(8);

    // Move Home / End
    ed.moveHome();
    expect(ed.cursor).toBe(0);
    ed.deleteAtCursor(); // deletes 's'
    expect(ed.buffer).toBe("h test vlan");
    ed.insertText("s");
    expect(ed.buffer).toBe("sh test vlan");
    ed.moveEnd();
    expect(ed.cursor).toBe(12);
    expect(ed.moveRight()).toBe(false);
  });

  it("supports Ctrl+W word delete, Ctrl+U to start, and Ctrl+K to end", () => {
    const ed = new LineEditor();
    ed.insertText("switchport trunk allowed vlan 10,20");
    ed.deleteWordBackward();
    expect(ed.buffer).toBe("switchport trunk allowed vlan ");
    ed.deleteWordBackward();
    expect(ed.buffer).toBe("switchport trunk allowed ");

    ed.moveHome();
    ed.moveRight();
    ed.moveRight();
    ed.deleteToStart(); // deletes "sw"
    expect(ed.buffer).toBe("itchport trunk allowed ");
    expect(ed.cursor).toBe(0);

    ed.moveRight();
    ed.deleteToEnd();
    expect(ed.buffer).toBe("i");
    expect(ed.cursor).toBe(1);
  });

  it("maintains bounded history (200) without consecutive duplicates and preserves draft", () => {
    const ed = new LineEditor(200);
    for (let i = 1; i <= 205; i += 1) {
      ed.recordHistory(`vlan ${i}`);
      ed.recordHistory(`vlan ${i}`); // duplicate skipped
    }
    expect(ed.history).toHaveLength(200);
    expect(ed.history[0]).toBe("vlan 6");
    expect(ed.history[199]).toBe("vlan 205");

    ed.insertText("draft");
    expect(ed.historyPrev()).toBe(true);
    expect(ed.buffer).toBe("vlan 205");
    expect(ed.historyPrev()).toBe(true);
    expect(ed.buffer).toBe("vlan 204");
    expect(ed.historyNext()).toBe(true);
    expect(ed.buffer).toBe("vlan 205");
    expect(ed.historyNext()).toBe(true);
    expect(ed.buffer).toBe("draft");
    expect(ed.historyNext()).toBe(false);
  });

  it("handles wide characters and wrapped ANSI redraw cursor positioning", () => {
    expect(stringDisplayWidth("vlan 日本")).toBe(9);
    const seq = renderLineRedraw(
      "SW1(config)# ",
      "1234567890",
      4,
      "1234567890abcdef",
      6,
      20
    );
    // Prompt(13) + nextBuf(16) = 29 on 20 cols -> wraps across rows 0..1; cursor at 13+6=19 (row 0, col 19)
    expect(seq).toContain("SW1(config)# 1234567890abcdef");
    expect(seq).toContain("\x1b[1A"); // Move back up from wrapped row 1 to row 0
    expect(seq).toContain("\x1b[19C"); // Col 19
  });

  it("strips CR and trailing whitespace cleanly in splitPasteLines", () => {
    expect(splitPasteLines("enable  \r\nconfigure terminal\t \r\n")).toEqual([
      "enable",
      "configure terminal",
      "",
    ]);
  });
});

describe("CLI grammar Tab and '?' helpers", () => {
  it("completes unique switch prefixes and exposes next keywords on '?'", () => {
    expect(completeCommandPrefix("switch", "priv", "sh eth sum").text).toBe(
      "sh eth summary "
    );
    const opts = listHelpOptions("switch", "config_if", "sw ");
    expect(opts.map((o) => o.keyword)).toEqual(["mode", "access", "trunk"]);
  });
});

describe("TerminalSessionController key handling & multi-line paste sequencing", () => {
  const nodes: LabNode[] = [
    { name: "SW1", type: "cisco_switch", image: "sim", logical_ports: ["FastEthernet0/1"] },
    { name: "PC7", type: "lab_pc", image: "sim", logical_ports: ["nic0"] },
  ];

  function createHarness() {
    let sid: string | null = "sess-1";
    let active = "SW1";
    const written: string[] = [];
    const sentCommands: string[] = [];
    let cleared = 0;

    let runImpl: (
      s: string,
      node: string,
      cmd: string,
      ctx: ReturnType<typeof defaultTerminalContext>
    ) => Promise<NodeCommandResponse> = async (_s, node, cmd, ctx) => {
      sentCommands.push(`${node}:${cmd}`);
      const nextCtx = { ...ctx };
      let prompt = `${node}> `;
      if (cmd === "enable") {
        nextCtx.mode = "priv";
        prompt = `${node}# `;
      } else if (cmd === "configure terminal" || cmd === "conf t") {
        nextCtx.mode = "config";
        prompt = `${node}(config)# `;
      } else if (cmd === "end") {
        nextCtx.mode = "priv";
        prompt = `${node}# `;
      }
      return {
        output_lines: [],
        prompt,
        terminal_context: nextCtx,
        task_states: dummyTaskState(),
        flag: null,
        revision: sentCommands.length + 1,
        expires_at: null,
        server_time: "2026-12-15T12:00:00Z",
        clear_screen: false,
      };
    };

    const ctrl = new TerminalSessionController({
      getSessionId: () => sid,
      getNodes: () => nodes,
      getActiveNode: () => active,
      getCols: () => 80,
      writeRaw: (_node, d) => written.push(d),
      clearScreen: () => {
        cleared += 1;
      },
      resetDisplayForNode: (_node, txt) => written.push(txt),
      runCommand: (s, n, c, ctx) => runImpl(s, n, c, ctx),
      onStatusChange: vi.fn(),
    });

    return {
      ctrl,
      written,
      sentCommands,
      getCleared: () => cleared,
      setActive: (n: string) => {
        active = n;
      },
      setSession: (s: string | null) => {
        sid = s;
      },
      setRunImpl: (fn: typeof runImpl) => {
        runImpl = fn;
      },
    };
  }

  it("handles mid-line cursor editing keys, Tab, '?', Ctrl+L, and Ctrl+Z", async () => {
    const h = createHarness();
    h.ctrl.getOrInitDevice("SW1");

    // Type "en", press Tab -> "enable ", press Enter -> Priv EXEC
    await h.ctrl.handleInput("SW1", "en");
    await h.ctrl.handleInput("SW1", "\t");
    expect(h.ctrl.getOrInitDevice("SW1").editor.buffer).toBe("enable ");
    await h.ctrl.handleInput("SW1", "\r");
    expect(h.sentCommands).toEqual(["SW1:enable"]);
    expect(h.ctrl.getOrInitDevice("SW1").context.mode).toBe("priv");

    // Enter config mode, then press Ctrl+Z -> executes "end"
    await h.ctrl.handleInput("SW1", "conf t");
    await h.ctrl.handleInput("SW1", "\r");
    expect(h.ctrl.getOrInitDevice("SW1").context.mode).toBe("config");

    // Ctrl+L clears screen while keeping typed buffer
    await h.ctrl.handleInput("SW1", "vlan 10");
    await h.ctrl.handleInput("SW1", "\x01"); // Ctrl+A (Home)
    await h.ctrl.handleInput("SW1", "\x0c"); // Ctrl+L
    expect(h.getCleared()).toBe(1);
    expect(h.ctrl.getOrInitDevice("SW1").editor.buffer).toBe("vlan 10");
    expect(h.ctrl.getOrInitDevice("SW1").editor.cursor).toBe(0);

    // Ctrl+Z exits config mode via "end"
    await h.ctrl.handleInput("SW1", "\x1a");
    expect(h.sentCommands).toContain("SW1:end");
    expect(h.ctrl.getOrInitDevice("SW1").context.mode).toBe("priv");

    // Pressing '?' prints help without sending command to backend
    const countBefore = h.sentCommands.length;
    await h.ctrl.handleInput("SW1", "sh ");
    await h.ctrl.handleInput("SW1", "?");
    expect(h.sentCommands).toHaveLength(countBefore);
    expect(h.written.join("")).toContain("running-config");
  });

  it("runs multi-line paste sequentially, ignores busy input, and stops remaining paste on Ctrl+C", async () => {
    const h = createHarness();
    const order: string[] = [];
    let releaseFirst!: () => void;

    h.setRunImpl(async (_s, _n, cmd, ctx) => {
      order.push(`start:${cmd}`);
      if (cmd === "enable") {
        await new Promise<void>((res) => {
          releaseFirst = res;
        });
      }
      order.push(`done:${cmd}`);
      return {
        output_lines: [],
        prompt: "SW1# ",
        terminal_context: { ...ctx, mode: "priv" },
        task_states: dummyTaskState(),
        flag: null,
        revision: 2,
        expires_at: null,
        server_time: "2026-12-15T12:00:00Z",
        clear_screen: false,
      };
    });

    // Paste 3 lines at once; second line MUST NOT start until first completes
    const pastePromise = h.ctrl.handleInput(
      "SW1",
      "enable  \r\nconfigure terminal\t\r\nvlan 10\r\n"
    );
    await Promise.resolve();
    expect(order).toEqual(["start:enable"]);

    // Keystrokes while busy are ignored (except Ctrl+C)
    await h.ctrl.handleInput("SW1", "ignored");
    expect(h.ctrl.getOrInitDevice("SW1").editor.buffer).toBe("");

    // Cancel rest of paste with Ctrl+C while first line is in flight
    await h.ctrl.handleInput("SW1", "\x03");
    releaseFirst();
    await pastePromise;

    expect(order).toEqual(["start:enable", "done:enable"]);
  });
});
