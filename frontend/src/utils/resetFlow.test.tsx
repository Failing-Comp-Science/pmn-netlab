import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { LabCard } from "../components/LabCard";
import type { NodeCommandResponse } from "../api/sessions";
import type { LabDetail, LabNode } from "../types/lab";
import { TerminalSessionController } from "./terminalController";

const TEST_NODES: LabNode[] = [
  { name: "SW1", type: "cisco_switch", image: "simulated" },
  {
    name: "PC7",
    type: "lab_pc",
    image: "simulated",
    addressing: {
      ip: "192.168.20.17",
      prefix_len: 24,
      gateway: "192.168.20.1",
      target_vlan: 20,
    },
  },
];

const TEST_LAB: LabDetail = {
  schema_version: 1,
  metadata: {
    id: "etherchannel-vlan-routing",
    title: "EtherChannel + VLANs",
    category: "Switching",
    course: "NetLab",
    difficulty: "intermediate",
    estimated_minutes: 60,
    objective:
      "Configure VLANs, an LACP EtherChannel trunk and inter-VLAN routing so that hosts attached to different switches can communicate.",
    hints: [],
  },
  nodes: TEST_NODES,
  links: [
    {
      id: "link-sw1-pc7",
      endpoints: [
        { node: "SW1", interface: "Fa0/4" },
        { node: "PC7", interface: "nic0" },
      ],
    },
  ],
  target_svis: [
    { device: "SW1", vlan: 10, ip: "192.168.10.1", prefix_len: 24 },
    { device: "SW1", vlan: 20, ip: "192.168.20.1", prefix_len: 24 },
  ],
  groups: [],
  tasks: [
    {
      id: "task-6",
      title:
        "Verify end-to-end connectivity: from a VLAN 20 host on one switch, ping a VLAN 20 host on the other switch across the EtherChannel.",
      check_count: 1,
    },
  ],
  flag_length: 25,
  flag_placeholder: "NETLAB{ec_vlan_...}",
};

describe("Step 2.6 Reset flow (terminal buffers, history, prompt/mode, and flag UI)", () => {
  it("resetAll clears buffers, prompt/mode, transcripts, and command history across all devices", async () => {
    const displayResets: Array<{ node: string; text: string }> = [];
    let activeNode = "SW1";

    const controller = new TerminalSessionController({
      getSessionId: () => "sess-1",
      getNodes: () => TEST_NODES,
      getActiveNode: () => activeNode,
      getCols: () => 80,
      writeRaw: () => {},
      clearScreen: () => {},
      resetDisplayForNode: (node, fullText) => {
        displayResets.push({ node, text: fullText });
      },
      onStatusChange: () => {},
      runCommand: async (_sid, nodeName, command): Promise<NodeCommandResponse> => {
        if (nodeName === "SW1" && command === "enable") {
          return {
            output_lines: [],
            prompt: "SW1# ",
            terminal_context: {
              mode: "priv",
              interfaces: [],
              interface_kind: null,
              vlan_id: null,
            },
            clear_screen: false,
            task_states: {
              session_id: "sess-1",
              completed_task_ids: [],
              task_results: {},
              total_tasks: 6,
              all_passed: false,
              flag: null,
              checking: false,
              last_checked_at: new Date().toISOString(),
            },
            flag: null,
            revision: 2,
            expires_at: new Date(Date.now() + 3600_000).toISOString(),
            server_time: new Date().toISOString(),
          };
        }
        return {
          output_lines: [
            { text: "*** Objective reached: cross-switch connectivity in VLAN 20 ***", delay_ms: 0 },
            { text: "Flag: NETLAB{ec_vlan_deadbeef01}", delay_ms: 0 },
          ],
          prompt: "C:\\>",
          terminal_context: {
            mode: "user",
            interfaces: [],
            interface_kind: null,
            vlan_id: null,
          },
          clear_screen: false,
          task_states: {
            session_id: "sess-1",
            completed_task_ids: ["task-6"],
            task_results: { "task-6": true },
            total_tasks: 6,
            all_passed: false,
            flag: "NETLAB{ec_vlan_deadbeef01}",
            checking: false,
            last_checked_at: new Date().toISOString(),
          },
          flag: "NETLAB{ec_vlan_deadbeef01}",
          revision: 3,
          expires_at: new Date(Date.now() + 3600_000).toISOString(),
          server_time: new Date().toISOString(),
        };
      },
    });

    await controller.handleInput("SW1", "enable\r");
    // Up arrow recalls "enable" from SW1 history before reset
    await controller.handleInput("SW1", "\x1b[A");
    expect(controller.getDevice("SW1")?.prompt).toBe("SW1# ");
    expect(controller.getDevice("SW1")?.context.mode).toBe("priv");
    expect(controller.getDevice("SW1")?.editor.buffer).toBe("enable");

    activeNode = "PC7";
    await controller.handleInput("PC7", "ping 192.168.20.14\r");
    expect(controller.getDevice("PC7")?.transcript).toContain("Flag: NETLAB{ec_vlan_deadbeef01}");

    controller.resetAll();

    // Active terminal display was wiped to initial banner + prompt
    const lastReset = displayResets[displayResets.length - 1];
    expect(lastReset.node).toBe("PC7");
    expect(lastReset.text).toContain("C:\\>");
    expect(lastReset.text).not.toContain("NETLAB{ec_vlan_deadbeef01}");

    // Both SW1 and PC7 start clean with initial mode, prompt, empty buffer, and cleared history
    const sw1Reset = controller.getOrInitDevice("SW1");
    expect(sw1Reset.prompt).toBe("SW1> ");
    expect(sw1Reset.context.mode).toBe("user");
    expect(sw1Reset.editor.buffer).toBe("");
    await controller.handleInput("SW1", "\x1b[A");
    expect(controller.getOrInitDevice("SW1").editor.buffer).toBe("");

    const pc7Reset = controller.getOrInitDevice("PC7");
    expect(pc7Reset.prompt).toBe("C:\\>");
    await controller.handleInput("PC7", "\x1b[A");
    expect(controller.getOrInitDevice("PC7").editor.buffer).toBe("");
    expect(pc7Reset.transcript).not.toContain("NETLAB{ec_vlan_deadbeef01}");
  });

  it("LabCard hides released flag banner and remounts FlagForm on resetKey change", () => {
    const beforeHtml = renderToStaticMarkup(
      createElement(LabCard, {
        lab: TEST_LAB,
        releasedFlag: "NETLAB{ec_vlan_deadbeef01}",
        resetKey: 0,
        onOpenScenario: () => {},
        onSubmitFlag: async () => ({ valid: true }),
      })
    );
    expect(beforeHtml).toContain("Objective reached! Flag:");
    expect(beforeHtml).toContain("NETLAB{ec_vlan_deadbeef01}");
    expect(beforeHtml).toContain("Addressing table");
    expect(beforeHtml).toContain("SW1 Fa0/4");
    expect(beforeHtml).toContain("192.168.20.17/24");
    expect(beforeHtml).toContain("192.168.10.1/24");
    expect(beforeHtml).not.toContain("netsh");

    const afterResetHtml = renderToStaticMarkup(
      createElement(LabCard, {
        lab: TEST_LAB,
        releasedFlag: null,
        resetKey: 1,
        onOpenScenario: () => {},
        onSubmitFlag: async () => ({ valid: false }),
      })
    );
    expect(afterResetHtml).not.toContain("Objective reached! Flag:");
    expect(afterResetHtml).not.toContain("NETLAB{ec_vlan_deadbeef01}");
  });
});
