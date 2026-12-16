import type { TerminalCliMode } from "../api/sessions";

export interface GrammarCandidate {
  keyword: string;
  help: string;
  argKind?: string;
  children?: GrammarCandidate[];
  switchesToPriv?: boolean;
  allowRemainder?: boolean;
}

const SHOW_PRIV_CHILDREN: GrammarCandidate[] = [
  {
    keyword: "running-config",
    help: "Current operating configuration",
    children: [
      {
        keyword: "interface",
        help: "Show running configuration for one interface",
        children: [{ keyword: "<interface>", help: "Interface name", argKind: "<interface>", allowRemainder: true }],
      },
    ],
  },
  { keyword: "startup-config", help: "Contents of startup configuration" },
];

const SHOW_BASE_CHILDREN: GrammarCandidate[] = [
  { keyword: "version", help: "Simulator version and identity" },
  {
    keyword: "vlan",
    help: "VLAN status",
    children: [{ keyword: "brief", help: "All VLAN status in brief" }],
  },
  {
    keyword: "interfaces",
    help: "Interface status and configuration",
    children: [
      { keyword: "status", help: "Show interface line status" },
      { keyword: "trunk", help: "Show interface trunking information" },
      {
        keyword: "port-channel",
        help: "Show Port-channel summary",
        children: [
          {
            keyword: "<1-64>",
            help: "Channel-group number",
            argKind: "<1-64>",
            children: [{ keyword: "switchport", help: "Show switchport state" }],
          },
        ],
      },
      {
        keyword: "<interface>",
        help: "Interface name",
        argKind: "<interface>",
        children: [{ keyword: "switchport", help: "Show switchport state" }],
      },
    ],
  },
  {
    keyword: "etherchannel",
    help: "EtherChannel information",
    children: [{ keyword: "summary", help: "One-line summary per channel-group" }],
  },
  {
    keyword: "ip",
    help: "IP information",
    children: [
      {
        keyword: "interface",
        help: "IP interface summary",
        children: [{ keyword: "brief", help: "Brief IP status summary" }],
      },
      { keyword: "route", help: "IP routing table" },
    ],
  },
  {
    keyword: "mac",
    help: "MAC forwarding table",
    children: [{ keyword: "address-table", help: "MAC forwarding table" }],
  },
];

const PRIV_SHOW_NODE: GrammarCandidate = {
  keyword: "show",
  help: "Show running system information",
  children: [...SHOW_PRIV_CHILDREN, ...SHOW_BASE_CHILDREN],
};

const USER_SHOW_NODE: GrammarCandidate = {
  keyword: "show",
  help: "Show running system information",
  children: SHOW_BASE_CHILDREN,
};

const SHARED_CONFIG_CHILDREN: GrammarCandidate[] = [
  { keyword: "exit", help: "Exit from current mode" },
  { keyword: "end", help: "Exit to Privileged EXEC" },
  { keyword: "hostname", help: "Set switch hostname", children: [{ keyword: "<name>", help: "Hostname", argKind: "<name>" }] },
  { keyword: "vlan", help: "Configure VLAN", children: [{ keyword: "<1-4094>", help: "VLAN ID", argKind: "<1-4094>" }] },
  {
    keyword: "interface",
    help: "Select an interface to configure",
    children: [
      {
        keyword: "range",
        help: "Interface range configuration",
        children: [{ keyword: "<if-range>", help: "Range (e.g. fa0/1-3)", argKind: "<if-range>", allowRemainder: true }],
      },
      { keyword: "<interface>", help: "Interface name (Fa0/1, Gi0/1, Po1, Vlan10)", argKind: "<interface>", allowRemainder: true },
    ],
  },
  {
    keyword: "do",
    help: "Run EXEC command in configuration mode",
    switchesToPriv: true,
    children: [
      PRIV_SHOW_NODE,
      { keyword: "write", help: "Save running config", children: [{ keyword: "memory", help: "Write to NV memory" }] },
      {
        keyword: "copy",
        help: "Copy configuration",
        children: [{ keyword: "running-config", help: "Source running config", children: [{ keyword: "startup-config", help: "Target startup config" }] }],
      },
      { keyword: "ping", help: "Send echo messages", children: [{ keyword: "<ipv4>", help: "IPv4 target", argKind: "<ipv4>" }] },
    ],
  },
];

const IF_CHILDREN: GrammarCandidate[] = [
  {
    keyword: "switchport",
    help: "Set switching mode characteristics",
    children: [
      {
        keyword: "mode",
        help: "Set trunking mode",
        children: [
          { keyword: "access", help: "Access mode" },
          { keyword: "trunk", help: "Trunk mode" },
        ],
      },
      {
        keyword: "access",
        help: "Set access mode properties",
        children: [{ keyword: "vlan", help: "Access VLAN", children: [{ keyword: "<1-4094>", help: "VLAN ID", argKind: "<1-4094>" }] }],
      },
      {
        keyword: "trunk",
        help: "Set trunking properties",
        children: [
          { keyword: "encapsulation", help: "Trunk encapsulation", children: [{ keyword: "dot1q", help: "802.1Q encapsulation" }] },
          {
            keyword: "allowed",
            help: "Allowed VLANs on trunk",
            children: [
              {
                keyword: "vlan",
                help: "VLAN list",
                children: [
                  { keyword: "all", help: "All VLANs" },
                  { keyword: "none", help: "No VLANs" },
                  { keyword: "add", help: "Add VLANs", children: [{ keyword: "<vlan-list>", help: "VLAN list", argKind: "<vlan-list>", allowRemainder: true }] },
                  { keyword: "remove", help: "Remove VLANs", children: [{ keyword: "<vlan-list>", help: "VLAN list", argKind: "<vlan-list>", allowRemainder: true }] },
                ],
              },
            ],
          },
          { keyword: "native", help: "Native VLAN", children: [{ keyword: "vlan", help: "VLAN ID", children: [{ keyword: "<1-4094>", help: "VLAN ID", argKind: "<1-4094>" }] }] },
        ],
      },
    ],
  },
  {
    keyword: "channel-group",
    help: "EtherChannel bundling",
    children: [
      {
        keyword: "<1-64>",
        help: "Channel group ID",
        argKind: "<1-64>",
        children: [
          {
            keyword: "mode",
            help: "LACP mode",
            children: [
              { keyword: "active", help: "Active LACP" },
              { keyword: "passive", help: "Passive LACP" },
            ],
          },
        ],
      },
    ],
  },
  { keyword: "shutdown", help: "Disable interface" },
  { keyword: "spanning-tree", help: "Spanning Tree settings", children: [{ keyword: "portfast", help: "Enable PortFast" }] },
];

function rootsForMode(mode: TerminalCliMode): GrammarCandidate[] {
  if (mode === "user") {
    return [
      { keyword: "enable", help: "Turn on privileged commands" },
      { keyword: "exit", help: "Exit EXEC" },
      USER_SHOW_NODE,
    ];
  }
  if (mode === "priv") {
    return [
      { keyword: "disable", help: "Turn off privileged commands" },
      { keyword: "configure", help: "Enter configuration mode", children: [{ keyword: "terminal", help: "Configure from terminal" }] },
      { keyword: "write", help: "Save running config", children: [{ keyword: "memory", help: "Write to NV memory" }] },
      {
        keyword: "copy",
        help: "Copy configuration",
        children: [{ keyword: "running-config", help: "Source running config", children: [{ keyword: "startup-config", help: "Target startup config" }] }],
      },
      { keyword: "ping", help: "Send echo messages", children: [{ keyword: "<ipv4>", help: "Target IPv4 address", argKind: "<ipv4>" }] },
      PRIV_SHOW_NODE,
      { keyword: "exit", help: "Exit to User EXEC" },
      { keyword: "end", help: "End EXEC session" },
    ];
  }

  const ipNode: GrammarCandidate =
    mode === "config_if" || mode === "config_if_range"
      ? {
          keyword: "ip",
          help: "IP configuration",
          children: [
            { keyword: "routing", help: "Enable IP routing" },
            { keyword: "address", help: "Set SVI IP address", children: [{ keyword: "<ipv4>", help: "IPv4", argKind: "<ipv4>", children: [{ keyword: "<mask>", help: "Mask", argKind: "<mask>" }] }] },
          ],
        }
      : {
          keyword: "ip",
          help: "IP configuration",
          children: [{ keyword: "routing", help: "Enable IP routing" }],
        };

  const noNode: GrammarCandidate = {
    keyword: "no",
    help: "Negate a command",
    children: [
      { keyword: "vlan", help: "Delete VLAN" },
      { keyword: "interface", help: "Delete Port-channel or SVI" },
      { keyword: "ip", help: "Negate IP command", children: [{ keyword: "routing", help: "Disable IP routing" }, ...(mode === "config_if" || mode === "config_if_range" ? [{ keyword: "address", help: "Remove SVI IP" }] : [])] },
      ...(mode === "config_vlan" ? [{ keyword: "name", help: "Reset VLAN name" }] : []),
      ...(mode === "config_if" || mode === "config_if_range"
        ? [
            { keyword: "shutdown", help: "Enable interface" },
            { keyword: "spanning-tree", help: "Negate STP", children: [{ keyword: "portfast", help: "Disable PortFast" }] },
            { keyword: "channel-group", help: "Remove channel-group" },
            { keyword: "switchport", help: "Reset switchport properties" },
          ]
        : []),
    ],
  };

  if (mode === "config_vlan") {
    return [
      ...SHARED_CONFIG_CHILDREN,
      ipNode,
      { keyword: "name", help: "Set VLAN name", children: [{ keyword: "<vlan-name>", help: "VLAN name", argKind: "<vlan-name>" }] },
      noNode,
    ];
  }

  if (mode === "config_if" || mode === "config_if_range") {
    return [...SHARED_CONFIG_CHILDREN, ipNode, ...IF_CHILDREN, noNode];
  }

  return [...SHARED_CONFIG_CHILDREN, ipNode, noNode];
}

const PC_HELP_OPTIONS: Array<{ keyword: string; help: string }> = [
  { keyword: "help", help: "Show supported commands" },
  { keyword: "ipconfig", help: "Display IPv4 configuration (or /all, /renew, /release, /flushdns)" },
  { keyword: "ifconfig", help: "Display Linux-style adapter configuration" },
  { keyword: "ping", help: "Simulate ICMP ping (<ipv4> [-n <1-10>])" },
  { keyword: "arp", help: "Display or clear ARP table (-a | -d *)" },
  { keyword: "route", help: "Display IPv4 route table (route print)" },
  { keyword: "refresh", help: "Reapply assigned IP and clear ARP cache" },
  { keyword: "cls", help: "Clear terminal screen" },
  { keyword: "exit", help: "Keep session active" },
];

function resolveToken(candidates: GrammarCandidate[], token: string): GrammarCandidate | null {
  const low = token.toLowerCase();
  const kws = candidates.filter((c) => !c.argKind);
  if (low === "wr") {
    const wr = kws.find((c) => c.keyword === "write");
    if (wr) return wr;
  }
  const exact = kws.find((c) => c.keyword === low);
  if (exact) return exact;
  const prefix = kws.filter((c) => c.keyword.startsWith(low));
  if (prefix.length === 1) return prefix[0];
  if (prefix.length > 1) return null;
  const arg = candidates.find((c) => Boolean(c.argKind));
  return arg ?? null;
}

export function completeCommandPrefix(
  kind: "switch" | "pc",
  mode: TerminalCliMode,
  input: string
): { text: string; options: string[] } {
  if (kind === "pc") {
    // Windows cmd does not abbreviate commands, so only complete unique full PC base keywords
    const trimmed = input.trimStart();
    if (!trimmed || /\s/.test(trimmed)) return { text: input, options: [] };
    const low = trimmed.toLowerCase();
    const matches = PC_HELP_OPTIONS.filter((o) => o.keyword.startsWith(low)).map((o) => o.keyword);
    if (matches.length === 1) {
      const lead = input.slice(0, input.length - trimmed.length);
      return { text: `${lead}${matches[0]} `, options: matches };
    }
    return { text: input, options: matches };
  }

  const trailingSpace = input.length > 0 && /\s$/.test(input);
  const tokens = input.trim().length === 0 ? [] : input.trim().split(/\s+/);
  let candidates = rootsForMode(mode);
  const limit = trailingSpace ? tokens.length : Math.max(0, tokens.length - 1);

  for (let i = 0; i < limit; i += 1) {
    const matched = resolveToken(candidates, tokens[i]);
    if (!matched || matched.allowRemainder) {
      return { text: input, options: [] };
    }
    candidates = matched.children ?? [];
  }

  const kwNames = candidates.filter((c) => !c.argKind).map((c) => c.keyword);
  if (trailingSpace || tokens.length === 0) {
    return { text: input, options: kwNames };
  }

  const last = tokens[tokens.length - 1];
  const lowLast = last.toLowerCase();
  const matches = kwNames.filter((k) => k.startsWith(lowLast));
  if (matches.length === 1) {
    const prefix = input.slice(0, input.length - last.length);
    return { text: `${prefix}${matches[0]} `, options: matches };
  }
  if (matches.length > 1) {
    let common = matches[0];
    for (const m of matches.slice(1)) {
      while (!m.startsWith(common)) {
        common = common.slice(0, -1);
      }
    }
    if (common.length > lowLast.length) {
      const prefix = input.slice(0, input.length - last.length);
      return { text: `${prefix}${common}`, options: matches };
    }
  }
  return { text: input, options: matches };
}

export function listHelpOptions(
  kind: "switch" | "pc",
  mode: TerminalCliMode,
  inputBeforeQuestion: string
): Array<{ keyword: string; help: string }> {
  if (kind === "pc") {
    const partial = inputBeforeQuestion.trim().toLowerCase();
    if (!partial) return PC_HELP_OPTIONS;
    return PC_HELP_OPTIONS.filter((o) => o.keyword.startsWith(partial));
  }

  const trailingSpace = inputBeforeQuestion.length === 0 || /\s$/.test(inputBeforeQuestion);
  const tokens = inputBeforeQuestion.trim().length === 0 ? [] : inputBeforeQuestion.trim().split(/\s+/);
  let candidates = rootsForMode(mode);
  const limit = trailingSpace ? tokens.length : Math.max(0, tokens.length - 1);

  for (let i = 0; i < limit; i += 1) {
    const matched = resolveToken(candidates, tokens[i]);
    if (!matched) return [];
    if (matched.allowRemainder) return [{ keyword: matched.keyword, help: matched.help }];
    candidates = matched.children ?? [];
  }

  if (trailingSpace || tokens.length === 0) {
    return candidates.map((c) => ({ keyword: c.keyword, help: c.help }));
  }
  const lowLast = tokens[tokens.length - 1].toLowerCase();
  return candidates
    .filter((c) => !c.argKind && c.keyword.startsWith(lowLast))
    .map((c) => ({ keyword: c.keyword, help: c.help }));
}
