"""IOS-style command grammar tree, prefix matcher, caret diagnostics, and completion.

This module provides a pure data-driven command tree for every simulated switch CLI mode:
- Exact keyword matching wins over prefix matching.
- Unique prefix matching expands abbreviated keywords (e.g. `conf t`, `sw tr enc dot1q`).
- Ambiguous prefixes fail with `% Ambiguous command:  "<input>"`.
- Unrecognized tokens fail with a caret (`^`) aligned under the offending token and
  `% Invalid input detected at '^' marker.` (plus targeted hints for known mistakes).
- Missing arguments fail with `% Incomplete command.`.
- Exposes `complete_switch_prefix` (for Tab) and `list_next_options` (for `?`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.simulation.state import CliMode

ALL_CONFIG_MODES: frozenset[CliMode] = frozenset(
    {"config", "config_vlan", "config_if", "config_if_range"}
)
IF_MODES: frozenset[CliMode] = frozenset({"config_if", "config_if_range"})
EXEC_MODES: frozenset[CliMode] = frozenset({"user", "priv"})


@dataclass(frozen=True)
class TokenSpan:
    text: str
    start_col: int  # 0-based offset from left-trimmed command start
    end_col: int


@dataclass
class GrammarNode:
    """One node in the IOS CLI grammar tree."""

    name: str
    help: str = ""
    children: list["GrammarNode"] = field(default_factory=list)
    arg_kind: Optional[str] = None  # None for keyword; else "<vlan_id>", "<ip>", etc.
    action: Optional[str] = None  # Canonical command identifier when executable
    modes: Optional[frozenset[CliMode]] = None  # None means allowed in parent's modes
    allow_remainder: bool = False  # Consume remaining tokens as multi-token arg
    switches_to_mode: Optional[CliMode] = None  # e.g. `do` evaluates tail as `"priv"`
    hint_fn: Optional[Callable[[list[str]], Optional[str]]] = None

    def keyword_children(self, mode: CliMode) -> list["GrammarNode"]:
        return [
            c
            for c in self.children
            if c.arg_kind is None and (c.modes is None or mode in c.modes)
        ]

    def arg_children(self, mode: CliMode) -> list["GrammarNode"]:
        return [
            c
            for c in self.children
            if c.arg_kind is not None and (c.modes is None or mode in c.modes)
        ]


def tokenize_with_spans(command: str) -> tuple[str, list[TokenSpan]]:
    """Return left-trimmed raw command text and whitespace-delimited token spans."""
    trimmed = command.lstrip()
    spans: list[TokenSpan] = []
    i = 0
    n = len(trimmed)
    while i < n:
        while i < n and trimmed[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not trimmed[i].isspace():
            i += 1
        spans.append(TokenSpan(text=trimmed[start:i], start_col=start, end_col=i))
    return trimmed, spans


def format_caret_error(
    prompt: str,
    col_offset: int,
    message: str = "% Invalid input detected at '^' marker.",
    hint: Optional[str] = None,
) -> str:
    """Format an IOS caret error line aligned beneath `col_offset` after `prompt`."""
    marker = " " * (len(prompt) + max(0, col_offset)) + "^"
    lines = [marker, message]
    if hint:
        lines.append(hint)
    return "\n".join(lines)


def _kw(
    name: str,
    help: str,
    *children: GrammarNode,
    action: Optional[str] = None,
    modes: Optional[frozenset[CliMode]] = None,
    allow_remainder: bool = False,
    switches_to_mode: Optional[CliMode] = None,
    hint_fn: Optional[Callable[[list[str]], Optional[str]]] = None,
) -> GrammarNode:
    return GrammarNode(
        name=name,
        help=help,
        children=list(children),
        arg_kind=None,
        action=action,
        modes=modes,
        allow_remainder=allow_remainder,
        switches_to_mode=switches_to_mode,
        hint_fn=hint_fn,
    )


def _arg(
    arg_kind: str,
    help: str,
    *children: GrammarNode,
    action: Optional[str] = None,
    modes: Optional[frozenset[CliMode]] = None,
    allow_remainder: bool = False,
    hint_fn: Optional[Callable[[list[str]], Optional[str]]] = None,
) -> GrammarNode:
    return GrammarNode(
        name=arg_kind,
        help=help,
        children=list(children),
        arg_kind=arg_kind,
        action=action,
        modes=modes,
        allow_remainder=allow_remainder,
        hint_fn=hint_fn,
    )


def _build_show_subtree(*, include_priv_configs: bool) -> GrammarNode:
    """Build the `show` command subtree shared by EXEC modes and `do show ...`."""
    priv_only = None if include_priv_configs else frozenset()
    children: list[GrammarNode] = []

    if include_priv_configs:
        children.extend(
            [
                _kw(
                    "running-config",
                    "Current operating configuration",
                    _kw(
                        "interface",
                        "Show running configuration for one interface",
                        _arg(
                            "<interface>",
                            "Interface name (e.g. Fa0/1, Gi0/1, Po1, Vlan10)",
                            action="show:running-config-interface",
                            allow_remainder=True,
                        ),
                    ),
                    action="show:running-config",
                ),
                _kw(
                    "startup-config",
                    "Contents of startup configuration",
                    action="show:startup-config",
                ),
            ]
        )

    children.extend(
        [
            _kw("version", "Simulator version and identity", action="show:version"),
            _kw(
                "vlan",
                "VLAN status",
                _kw("brief", "All VLAN status in brief", action="show:vlan-brief"),
            ),
            _kw(
                "interfaces",
                "Interface status and configuration",
                _kw("status", "Show interface line status", action="show:interfaces-status"),
                _kw("trunk", "Show interface trunking information", action="show:interfaces-trunk"),
                _kw(
                    "port-channel",
                    "Show Port-channel interface summary",
                    _arg(
                        "<1-64>",
                        "Channel-group number",
                        _kw(
                            "switchport",
                            "Show switchport configuration for Port-channel",
                            action="show:interfaces-switchport",
                        ),
                        action="show:interfaces-port-channel",
                    ),
                ),
                _arg(
                    "<interface>",
                    "Interface name (e.g. Fa0/1, Gi0/1, Po1)",
                    _kw(
                        "switchport",
                        "Show switchport administrative/operational state",
                        action="show:interfaces-switchport",
                    ),
                ),
            ),
            _kw(
                "etherchannel",
                "EtherChannel information",
                _kw("summary", "One-line summary per channel-group", action="show:etherchannel-summary"),
            ),
            _kw(
                "ip",
                "IP information",
                _kw(
                    "interface",
                    "IP interface status and configuration",
                    _kw("brief", "Brief summary of IP status and configuration", action="show:ip-interface-brief"),
                ),
                _kw("route", "IP routing table", action="show:ip-route"),
            ),
            _kw(
                "mac",
                "MAC forwarding table",
                _kw("address-table", "MAC forwarding table", action="show:mac-address-table"),
            ),
        ]
    )
    return _kw("show", "Show running system information", *children)


def _switchport_hint(remaining_tokens: list[str]) -> Optional[str]:
    if remaining_tokens and "allowed".startswith(remaining_tokens[0].lower()):
        return "Hint: did you mean 'switchport trunk allowed vlan'?"
    if remaining_tokens and "native".startswith(remaining_tokens[0].lower()):
        return "Hint: did you mean 'switchport trunk native vlan'?"
    if remaining_tokens and "encapsulation".startswith(remaining_tokens[0].lower()):
        return "Hint: did you mean 'switchport trunk encapsulation dot1q'?"
    return None


def _channel_mode_hint(_remaining_tokens: list[str]) -> Optional[str]:
    return "Supported channel-group LACP modes: active, passive."


def _build_config_commands() -> list[GrammarNode]:
    """Config commands available across config modes."""
    interface_cmd = _kw(
        "interface",
        "Select an interface to configure",
        _kw(
            "range",
            "Interface range command",
            _arg(
                "<if-range>",
                "Interface range (e.g. fa0/1-3, gi0/1 - 2)",
                action="cfg:interface-range",
                allow_remainder=True,
            ),
            modes=ALL_CONFIG_MODES,
        ),
        _arg(
            "<interface>",
            "Interface name (e.g. Fa0/1, Gi0/1, Po1, Vlan10)",
            action="cfg:interface",
            allow_remainder=True,
            modes=ALL_CONFIG_MODES,
        ),
        modes=ALL_CONFIG_MODES,
    )

    vlan_cmd = _kw(
        "vlan",
        "VLAN commands",
        _arg("<1-4094>", "VLAN ID", action="cfg:vlan", modes=ALL_CONFIG_MODES),
        modes=ALL_CONFIG_MODES,
    )

    hostname_cmd = _kw(
        "hostname",
        "Set system's network name",
        _arg("<name>", "Switch hostname", action="cfg:hostname", modes=ALL_CONFIG_MODES),
        modes=ALL_CONFIG_MODES,
    )

    ip_cmd = _kw(
        "ip",
        "Global / Interface IP configuration subcommands",
        _kw("routing", "Enable IP routing", action="cfg:ip-routing", modes=ALL_CONFIG_MODES),
        _kw(
            "address",
            "Set SVI IP address",
            _arg(
                "<ipv4>",
                "IPv4 address",
                _arg("<mask>", "Subnet mask", action="if:ip-address", modes=IF_MODES),
                modes=IF_MODES,
            ),
            modes=IF_MODES,
        ),
        modes=ALL_CONFIG_MODES,
    )

    name_cmd = _kw(
        "name",
        "ASCII name of the VLAN",
        _arg("<vlan-name>", "VLAN name", action="vlan:name", modes=frozenset({"config_vlan"})),
        modes=frozenset({"config_vlan"}),
    )

    switchport_cmd = _kw(
        "switchport",
        "Set switching mode characteristics",
        _kw(
            "mode",
            "Set trunking mode of the interface",
            _kw("access", "Set trunking mode to ACCESS unconditionally", action="if:sw-mode-access", modes=IF_MODES),
            _kw("trunk", "Set trunking mode to TRUNK unconditionally", action="if:sw-mode-trunk", modes=IF_MODES),
            modes=IF_MODES,
        ),
        _kw(
            "access",
            "Set access mode characteristics of the interface",
            _kw(
                "vlan",
                "Set VLAN when interface is in access mode",
                _arg("<1-4094>", "VLAN ID", action="if:sw-access-vlan", modes=IF_MODES),
                modes=IF_MODES,
            ),
            modes=IF_MODES,
        ),
        _kw(
            "trunk",
            "Set trunking characteristics of the interface",
            _kw(
                "encapsulation",
                "Set trunking encapsulation",
                _kw("dot1q", "Interface uses only 802.1Q trunking encapsulation", action="if:sw-trunk-encap-dot1q", modes=IF_MODES),
                modes=IF_MODES,
            ),
            _kw(
                "allowed",
                "Set allowed VLAN characteristics",
                _kw(
                    "vlan",
                    "Set allowed VLANs on this interface",
                    _kw("all", "All VLANs (default)", action="if:sw-trunk-allowed-all", modes=IF_MODES),
                    _kw("none", "No VLANs", action="if:sw-trunk-allowed-none", modes=IF_MODES),
                    _kw(
                        "add",
                        "Add VLANs to the current list",
                        _arg("<vlan-list>", "Comma/hyphen VLAN list", action="if:sw-trunk-allowed-add", allow_remainder=True, modes=IF_MODES),
                        modes=IF_MODES,
                    ),
                    _kw(
                        "remove",
                        "Remove VLANs from the current list",
                        _arg("<vlan-list>", "Comma/hyphen VLAN list", action="if:sw-trunk-allowed-remove", allow_remainder=True, modes=IF_MODES),
                        modes=IF_MODES,
                    ),
                    _arg("<vlan-list>", "Allowed VLAN list (e.g. 10,20)", action="if:sw-trunk-allowed-set", allow_remainder=True, modes=IF_MODES),
                    modes=IF_MODES,
                ),
                modes=IF_MODES,
            ),
            _kw(
                "native",
                "Set trunking native characteristics",
                _kw(
                    "vlan",
                    "Set native VLAN when interface is in trunking mode",
                    _arg("<1-4094>", "Native VLAN ID", action="if:sw-trunk-native-vlan", modes=IF_MODES),
                    modes=IF_MODES,
                ),
                modes=IF_MODES,
            ),
            modes=IF_MODES,
        ),
        modes=IF_MODES,
        hint_fn=_switchport_hint,
    )

    channel_group_cmd = _kw(
        "channel-group",
        "EtherChannel/port bundling configuration",
        _arg(
            "<1-64>",
            "Channel group number",
            _kw(
                "mode",
                "EtherChannel mode of the interface",
                _kw("active", "Enable LACP unconditionally", action="if:cg-active", modes=IF_MODES),
                _kw("passive", "Enable LACP only if a LACP device is detected", action="if:cg-passive", modes=IF_MODES),
                modes=IF_MODES,
                hint_fn=_channel_mode_hint,
            ),
            modes=IF_MODES,
        ),
        modes=IF_MODES,
    )

    shutdown_cmd = _kw("shutdown", "Shutdown the selected interface", action="if:shutdown", modes=IF_MODES)

    portfast_cmd = _kw(
        "spanning-tree",
        "Spanning Tree Subsystem",
        _kw("portfast", "Enable PortFast on the interface", action="if:portfast", modes=IF_MODES),
        modes=IF_MODES,
    )

    no_cmd = _kw(
        "no",
        "Negate a command or set its defaults",
        _kw("vlan", "Delete a VLAN", _arg("<1-4094>", "VLAN ID", action="cfg:no-vlan", modes=ALL_CONFIG_MODES), modes=ALL_CONFIG_MODES),
        _kw("interface", "Delete Port-channel or SVI interface", _arg("<interface>", "Interface name", action="cfg:no-interface", allow_remainder=True, modes=ALL_CONFIG_MODES), modes=ALL_CONFIG_MODES),
        _kw("hostname", "Restore default hostname", action="cfg:no-hostname", modes=ALL_CONFIG_MODES),
        _kw("ip", "IP negate commands", _kw("routing", "Disable IP routing", action="cfg:no-ip-routing", modes=ALL_CONFIG_MODES), _kw("address", "Clear SVI IP address", action="if:no-ip-address", modes=IF_MODES), modes=ALL_CONFIG_MODES),
        _kw("name", "Revert VLAN name to default", action="vlan:no-name", modes=frozenset({"config_vlan"})),
        _kw("shutdown", "Enable the selected interface", action="if:no-shutdown", modes=IF_MODES),
        _kw("spanning-tree", "Spanning Tree negate", _kw("portfast", "Disable PortFast", action="if:no-portfast", modes=IF_MODES), modes=IF_MODES),
        _kw(
            "channel-group",
            "Remove interface from EtherChannel",
            _arg("<1-64>", "Optional channel group number", action="if:no-cg", modes=IF_MODES),
            action="if:no-cg",
            modes=IF_MODES,
        ),
        _kw(
            "switchport",
            "Reset switchport settings",
            _kw("mode", "Reset interface mode to access", action="if:no-sw-mode", modes=IF_MODES),
            _kw("access", "Reset access properties", _kw("vlan", "Reset access VLAN to VLAN 1", action="if:no-sw-access-vlan", modes=IF_MODES), modes=IF_MODES),
            _kw(
                "trunk",
                "Reset trunk properties",
                _kw("encapsulation", "Reset trunk encapsulation", action="if:no-sw-trunk-encap", modes=IF_MODES),
                _kw("allowed", "Reset allowed VLAN list", _kw("vlan", "Reset allowed VLANs to all", action="if:no-sw-trunk-allowed", modes=IF_MODES), modes=IF_MODES),
                _kw("native", "Reset native VLAN", _kw("vlan", "Reset native VLAN to 1", action="if:no-sw-trunk-native", modes=IF_MODES), modes=IF_MODES),
                modes=IF_MODES,
            ),
            modes=IF_MODES,
        ),
        modes=ALL_CONFIG_MODES,
    )

    priv_show = _build_show_subtree(include_priv_configs=True)
    do_cmd = _kw(
        "do",
        "Run EXEC commands in configuration mode",
        priv_show,
        _kw(
            "write",
            "Write running configuration to memory",
            _kw("memory", "Write to NV memory", action="priv:write-memory"),
            action="priv:write-memory",
        ),
        _kw(
            "copy",
            "Copy from one file to another",
            _kw(
                "running-config",
                "Copy from current system configuration",
                _kw("startup-config", "Copy to startup configuration", action="priv:copy-run-start"),
            ),
        ),
        _kw("ping", "Send echo messages", _arg("<ipv4>", "IPv4 target address", action="priv:ping")),
        modes=ALL_CONFIG_MODES,
        switches_to_mode="priv",
    )

    return [
        interface_cmd,
        vlan_cmd,
        hostname_cmd,
        ip_cmd,
        name_cmd,
        switchport_cmd,
        channel_group_cmd,
        shutdown_cmd,
        portfast_cmd,
        no_cmd,
        do_cmd,
    ]


def build_root_grammar() -> dict[CliMode, GrammarNode]:
    """Build the authoritative grammar root per Cisco CLI mode.

    Adding a command:
    1. Insert `_kw(...)` / `_arg(...)` under the appropriate mode root(s) above.
    2. Set an `action` string (e.g. `'show:version'`).
    3. Handle that `action` in `switch_cli.py`, and mirror its keywords in
       `frontend/src/utils/cliGrammar.ts` for client Tab/`?` completion.
    """
    common_exit = _kw("exit", "Exit from current mode", action="nav:exit")
    common_end = _kw(
        "end",
        "Exit from configure mode to Privileged EXEC",
        action="nav:end",
        modes=frozenset({"priv"}) | ALL_CONFIG_MODES,
    )

    user_root = GrammarNode(
        name="<user>",
        children=[
            _kw("enable", "Turn on privileged commands", action="nav:enable"),
            common_exit,
            _build_show_subtree(include_priv_configs=False),
        ],
    )

    priv_show = _build_show_subtree(include_priv_configs=True)
    priv_root = GrammarNode(
        name="<priv>",
        children=[
            _kw("disable", "Turn off privileged commands", action="nav:disable"),
            _kw(
                "configure",
                "Enter configuration mode",
                _kw("terminal", "Configure from the terminal", action="nav:conf-t"),
            ),
            _kw(
                "write",
                "Write running configuration to memory",
                _kw("memory", "Write to NV memory", action="priv:write-memory"),
                action="priv:write-memory",
            ),
            _kw(
                "copy",
                "Copy from one file to another",
                _kw(
                    "running-config",
                    "Copy from current system configuration",
                    _kw("startup-config", "Copy to startup configuration", action="priv:copy-run-start"),
                ),
            ),
            _kw("ping", "Send echo messages", _arg("<ipv4>", "IPv4 address", action="priv:ping")),
            priv_show,
            common_exit,
            common_end,
        ],
    )

    config_children = [common_exit, common_end, *_build_config_commands()]
    roots: dict[CliMode, GrammarNode] = {
        "user": user_root,
        "priv": priv_root,
    }
    for cfg_mode in ALL_CONFIG_MODES:
        roots[cfg_mode] = GrammarNode(name=f"<{cfg_mode}>", children=config_children)
    return roots


GRAMMAR_ROOTS = build_root_grammar()


@dataclass
class ParseMatch:
    ok: bool
    action: Optional[str] = None
    resolved_keywords: list[str] = field(default_factory=list)
    args: list[str] = field(default_factory=list)
    spans: list[TokenSpan] = field(default_factory=list)
    pipe_expr: Optional[str] = None
    is_do: bool = False
    error_message: Optional[str] = None


def match_keyword(
    candidates: list[GrammarNode],
    token: str,
) -> tuple[Optional[GrammarNode], list[GrammarNode]]:
    """Match `token` against `candidates` using IOS rules (exact first, then unique prefix)."""
    low = token.lower()
    for cand in candidates:
        if low == "wr" and cand.name == "write":
            return cand, [cand]
        if low == "mac-address-table" and cand.name == "mac":
            return cand, [cand]

    exact = [c for c in candidates if c.name == low]
    if exact:
        return exact[0], exact

    prefix = [c for c in candidates if c.name.startswith(low)]
    if len(prefix) == 1:
        return prefix[0], prefix
    return None, prefix


def parse_switch_command(
    mode: CliMode,
    prompt: str,
    raw_command: str,
) -> ParseMatch:
    """Resolve `raw_command` against the grammar tree for `mode`."""
    trimmed, spans = tokenize_with_spans(raw_command)
    if not spans:
        return ParseMatch(ok=True, action="noop")

    # Handle trailing `|` output pipe only for show / `do show` commands
    base_spans = spans
    pipe_expr: Optional[str] = None
    pipe_idx = next((i for i, s in enumerate(spans) if "|" in s.text), None)
    if pipe_idx is not None:
        tok0 = spans[0].text.lower()
        is_show = "show".startswith(tok0) or (
            "do".startswith(tok0)
            and len(spans) > 1
            and "show".startswith(spans[1].text.lower())
        )
        if not is_show:
            s = spans[pipe_idx]
            col = s.start_col + max(0, s.text.find("|"))
            return ParseMatch(
                ok=False,
                spans=spans,
                error_message=format_caret_error(prompt, col),
            )
        raw_before_pipe, raw_after_pipe = trimmed.split("|", 1)
        _, base_spans = tokenize_with_spans(raw_before_pipe)
        pipe_expr = raw_after_pipe.strip()

    eff_mode: CliMode = mode
    node = GRAMMAR_ROOTS[mode]
    idx = 0
    resolved_keywords: list[str] = []
    args: list[str] = []
    is_do = False

    while idx < len(base_spans):
        span = base_spans[idx]
        low = span.text.lower()

        # User EXEC privilege guard for running-config / startup-config
        if (
            eff_mode == "user"
            and node.name == "show"
            and (
                "running-config".startswith(low)
                or low == "running"
                or "startup-config".startswith(low)
                or low == "startup"
            )
            and not "vlan".startswith(low)
            and not "version".startswith(low)
        ):
            return ParseMatch(
                ok=False,
                spans=base_spans,
                error_message="% Privileged EXEC mode required for this command.",
            )

        # Compatibility for single-token `show mac-address-table`
        if node.name == "show" and low == "mac-address-table":
            if idx + 1 < len(base_spans):
                return ParseMatch(
                    ok=False,
                    spans=base_spans,
                    error_message=format_caret_error(prompt, base_spans[idx + 1].start_col),
                )
            return ParseMatch(
                ok=True,
                action="show:mac-address-table",
                resolved_keywords=resolved_keywords + ["mac", "address-table"],
                args=[],
                spans=base_spans,
                pipe_expr=pipe_expr,
                is_do=is_do,
            )

        # Special `show interfaces ...` shorthand:
        # `sh int po1` / `sh int po1 sw` / `sh int fa 0/1 sw` / `sh int f0/1 sw`
        if (
            node.name == "interfaces"
            and len(resolved_keywords) >= 2
            and resolved_keywords[-2:] == ["show", "interfaces"]
        ):
            m_po = re.match(r"^(?:port-channel|po)(\d+)$", low)
            if m_po:
                po_num = m_po.group(1)
                if idx + 1 >= len(base_spans):
                    return ParseMatch(
                        ok=True,
                        action="show:interfaces-port-channel",
                        resolved_keywords=resolved_keywords + ["port-channel", "<1-64>"],
                        args=[po_num],
                        spans=base_spans,
                        pipe_expr=pipe_expr,
                        is_do=is_do,
                    )
                next_span = base_spans[idx + 1]
                sw_node = _kw("switchport", "switchport")
                matched_sw, _ = match_keyword([sw_node], next_span.text)
                if matched_sw is None:
                    return ParseMatch(
                        ok=False,
                        spans=base_spans,
                        error_message=format_caret_error(prompt, next_span.start_col),
                    )
                if idx + 2 < len(base_spans):
                    return ParseMatch(
                        ok=False,
                        spans=base_spans,
                        error_message=format_caret_error(prompt, base_spans[idx + 2].start_col),
                    )
                return ParseMatch(
                    ok=True,
                    action="show:interfaces-switchport",
                    resolved_keywords=resolved_keywords + ["<interface>", "switchport"],
                    args=[f"Port-channel{po_num}"],
                    spans=base_spans,
                    pipe_expr=pipe_expr,
                    is_do=is_do,
                )

            # Support spaced physical interface before `switchport` (e.g. `sh int fa 0/1 sw`)
            if (
                re.match(r"^(fastethernet|fa|f|gigabitethernet|gi|g)$", low)
                and idx + 1 < len(base_spans)
                and re.match(r"^\d+/\d+$", base_spans[idx + 1].text)
            ):
                combined = f"{span.text}{base_spans[idx + 1].text}"
                args.append(combined)
                resolved_keywords.append("<interface>")
                idx += 2
                if idx >= len(base_spans):
                    return ParseMatch(
                        ok=False,
                        spans=base_spans,
                        error_message="% Incomplete command.",
                    )
                next_span = base_spans[idx]
                sw_node = _kw("switchport", "switchport")
                matched_sw, _ = match_keyword([sw_node], next_span.text)
                if matched_sw is None:
                    return ParseMatch(
                        ok=False,
                        spans=base_spans,
                        error_message=format_caret_error(prompt, next_span.start_col),
                    )
                if idx + 1 < len(base_spans):
                    return ParseMatch(
                        ok=False,
                        spans=base_spans,
                        error_message=format_caret_error(prompt, base_spans[idx + 1].start_col),
                    )
                return ParseMatch(
                    ok=True,
                    action="show:interfaces-switchport",
                    resolved_keywords=resolved_keywords + ["switchport"],
                    args=args,
                    spans=base_spans,
                    pipe_expr=pipe_expr,
                    is_do=is_do,
                )

        kw_cands = node.keyword_children(eff_mode)
        matched_kw, prefix_matches = match_keyword(kw_cands, span.text)
        if matched_kw is not None:
            resolved_keywords.append(matched_kw.name)
            if matched_kw.switches_to_mode is not None:
                eff_mode = matched_kw.switches_to_mode
                if matched_kw.name == "do":
                    is_do = True
            node = matched_kw
            idx += 1
            if node.allow_remainder:
                args.extend(s.text for s in base_spans[idx:])
                idx = len(base_spans)
            continue

        if len(prefix_matches) > 1:
            return ParseMatch(
                ok=False,
                spans=base_spans,
                error_message=f'% Ambiguous command:  "{trimmed}"',
            )

        arg_cands = node.arg_children(eff_mode)
        if arg_cands:
            chosen = arg_cands[0]
            if chosen.allow_remainder:
                args.extend(s.text for s in base_spans[idx:])
                node = chosen
                idx = len(base_spans)
                break
            args.append(span.text)
            node = chosen
            idx += 1
            continue

        hint = node.hint_fn([s.text for s in base_spans[idx:]]) if node.hint_fn else None
        return ParseMatch(
            ok=False,
            spans=base_spans,
            error_message=format_caret_error(prompt, span.start_col, hint=hint),
        )

    if node.action is not None:
        return ParseMatch(
            ok=True,
            action=node.action,
            resolved_keywords=resolved_keywords,
            args=args,
            spans=base_spans,
            pipe_expr=pipe_expr,
            is_do=is_do,
        )

    return ParseMatch(
        ok=False,
        spans=base_spans,
        error_message="% Incomplete command.",
    )


def complete_switch_prefix(mode: CliMode, raw_input: str) -> tuple[str, list[str]]:
    """Tab-complete the partial token at the end of `raw_input` using the grammar tree."""
    has_trailing_space = len(raw_input) > 0 and raw_input[-1].isspace()
    _, spans = tokenize_with_spans(raw_input)
    eff_mode: CliMode = mode
    node = GRAMMAR_ROOTS[mode]

    limit = len(spans) if has_trailing_space else max(0, len(spans) - 1)
    for idx in range(limit):
        span = spans[idx]
        kw_cands = node.keyword_children(eff_mode)
        matched_kw, _ = match_keyword(kw_cands, span.text)
        if matched_kw is not None:
            if matched_kw.switches_to_mode is not None:
                eff_mode = matched_kw.switches_to_mode
            node = matched_kw
            if node.allow_remainder:
                return raw_input, []
            continue
        arg_cands = node.arg_children(eff_mode)
        if arg_cands:
            chosen = arg_cands[0]
            if chosen.allow_remainder:
                return raw_input, []
            node = chosen
            continue
        return raw_input, []

    kw_cands = node.keyword_children(eff_mode)
    if has_trailing_space or not spans:
        return raw_input, [c.name for c in kw_cands]

    partial = spans[-1].text.lower()
    matches = [c.name for c in kw_cands if c.name.startswith(partial)]
    if len(matches) == 1:
        prefix_part = raw_input[: len(raw_input) - len(spans[-1].text)]
        return f"{prefix_part}{matches[0]} ", matches
    if len(matches) > 1:
        common = matches[0]
        for cand in matches[1:]:
            while not cand.startswith(common):
                common = common[:-1]
        if len(common) > len(partial):
            prefix_part = raw_input[: len(raw_input) - len(spans[-1].text)]
            return f"{prefix_part}{common}", matches
    return raw_input, matches


def list_next_options(mode: CliMode, raw_input: str) -> list[tuple[str, str]]:
    """Return `(keyword_or_arg, help)` pairs valid after the prefix before `?`."""
    query = raw_input[:-1] if raw_input.endswith("?") else raw_input
    has_trailing_space = len(query) == 0 or query[-1].isspace()
    _, spans = tokenize_with_spans(query)
    eff_mode: CliMode = mode
    node = GRAMMAR_ROOTS[mode]

    limit = len(spans) if has_trailing_space else max(0, len(spans) - 1)
    for idx in range(limit):
        span = spans[idx]
        kw_cands = node.keyword_children(eff_mode)
        matched_kw, _ = match_keyword(kw_cands, span.text)
        if matched_kw is not None:
            if matched_kw.switches_to_mode is not None:
                eff_mode = matched_kw.switches_to_mode
            node = matched_kw
            if node.allow_remainder:
                return []
            continue
        arg_cands = node.arg_children(eff_mode)
        if arg_cands:
            chosen = arg_cands[0]
            if chosen.allow_remainder:
                return []
            node = chosen
            continue
        return []

    options: list[tuple[str, str]] = []
    if has_trailing_space or not spans:
        for c in node.keyword_children(eff_mode):
            options.append((c.name, c.help))
        for a in node.arg_children(eff_mode):
            options.append((a.arg_kind or a.name, a.help))
        if node.action is not None:
            options.append(("<cr>", "Execute command"))
        return options

    partial = spans[-1].text.lower()
    for c in node.keyword_children(eff_mode):
        if c.name.startswith(partial):
            options.append((c.name, c.help))
    return options
