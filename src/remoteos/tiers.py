"""Tool tier definitions and access control."""

from __future__ import annotations

TOOL_TIERS = {
    "tier1": {
        "Snapshot",
        "AnnotatedSnapshot",
        "Zoom",
        "DisplayInventory",
        "CursorPosition",
        "ElementTree",
        "GetClipboard",
        "GetSystemInfo",
        "ListProcesses",
        "FileList",
        "FileSearch",
        "RegRead",
        "ServiceList",
        "TaskList",
        "EventLog",
        "Ping",
        "PortCheck",
        "NetConnections",
        "OCR",
        "ScreenRecord",
        "Notification",
        "Wait",
        "WaitFor",
        "GetTaskStatus",
        "GetRunningTasks",
    },
    "tier2": {
        "Click",
        "ClickElement",
        "Type",
        "TypeElement",
        "Move",
        "Scroll",
        "Shortcut",
        "HoldKey",
        "FocusWindow",
        "MinimizeAll",
        "App",
        "Scrape",
        "CancelTask",
        "ReconnectSession",
    },
    "tier3": {
        "Shell",
        "FileRead",
        "FileWrite",
        "FileDownload",
        "FileUpload",
        "FileHash",
        "FileRename",
        "FileFetch",
        "KillProcess",
        "RegWrite",
        "ServiceStart",
        "ServiceStop",
        "TaskCreate",
        "TaskDelete",
        "SetClipboard",
        "LockScreen",
        "SelfUpgrade",
    },
}

ALL_TOOLS = TOOL_TIERS["tier1"] | TOOL_TIERS["tier2"] | TOOL_TIERS["tier3"]
_NAME_LOOKUP = {name.lower(): name for name in ALL_TOOLS}

# Tools that are never available on Linux regardless of a display:
#   - Registry tools are Windows-only by nature
#   - ReconnectSession is a Windows RDP-session reconnect
#   - Scrape is platform-agnostic but historically bundled here; kept excluded
#     to avoid changing headless-box behavior in this change
# (ScreenRecord (ffmpeg x11grab, #8) and AnnotatedSnapshot (AT-SPI tree, #7) are
#  now implemented on Linux — they moved into LINUX_DISPLAY_TOOLS below and
#  enable on an X11 session.)
LINUX_ALWAYS_EXCLUDED_TOOLS = {
    "Scrape",
    "RegRead",
    "RegWrite",
    "ReconnectSession",
}

# Display-dependent tools: available on Linux ONLY when a graphical (X11)
# session is detected at runtime; excluded on headless boxes (cam1..4) so their
# behavior is unchanged.
LINUX_DISPLAY_TOOLS = {
    "Snapshot",
    "AnnotatedSnapshot",
    "Zoom",
    "DisplayInventory",
    "CursorPosition",
    "ScreenRecord",
    "OCR",
    "WaitFor",
    "ElementTree",
    "Click",
    "ClickElement",
    "Type",
    "TypeElement",
    "Move",
    "Scroll",
    "Shortcut",
    "HoldKey",
    "FocusWindow",
    "MinimizeAll",
    "App",
    "GetClipboard",
    "SetClipboard",
    "LockScreen",
    "Notification",
}

# Backward-compatible union — the full set excluded on a headless Linux box.
LINUX_EXCLUDED_TOOLS = LINUX_ALWAYS_EXCLUDED_TOOLS | LINUX_DISPLAY_TOOLS


def linux_platform_excludes(mode: str) -> set[str]:
    """What a Linux session of ``mode`` leaves out.

    Wayland keeps the display tools: there each one fails with the message naming what is
    missing (#38), where a tool left out would be only "unknown tool". Headless stays as it was.
    """
    return set(LINUX_ALWAYS_EXCLUDED_TOOLS if mode in ("x11", "wayland") else LINUX_EXCLUDED_TOOLS)


def parse_tool_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def normalize_tool_names(tool_names: list[str]) -> list[str]:
    normalized = []
    unknown = []
    for name in tool_names:
        hit = _NAME_LOOKUP.get(name.lower())
        if hit:
            normalized.append(hit)
        else:
            unknown.append(name)
    if unknown:
        allowed = ", ".join(sorted(ALL_TOOLS))
        raise ValueError(f"Unknown tools: {', '.join(unknown)}. Allowed tools: {allowed}")
    return normalized


def resolve_enabled_tools(
    *,
    enable_tier3: bool = False,
    disable_tier2: bool = False,
    enable_all: bool = False,
    explicit_tools: list[str] | None = None,
    exclude_tools: list[str] | None = None,
    platform_excludes: set[str] | None = None,
) -> set[str]:
    """Resolve active tools.

    Precedence: explicit tools > tier toggles.
    """
    explicit_tools = explicit_tools or []
    exclude_tools = exclude_tools or []

    if explicit_tools:
        enabled = set(normalize_tool_names(explicit_tools))
    elif enable_all:
        enabled = set(ALL_TOOLS)
    else:
        enabled = set(TOOL_TIERS["tier1"])
        if not disable_tier2:
            enabled |= TOOL_TIERS["tier2"]
        if enable_tier3:
            enabled |= TOOL_TIERS["tier3"]

    if exclude_tools:
        enabled -= set(normalize_tool_names(exclude_tools))

    if platform_excludes:
        enabled -= platform_excludes

    return enabled


def get_tier_names(enabled_tools: set[str]) -> list[str]:
    enabled_tiers = []
    if TOOL_TIERS["tier1"] & enabled_tools:
        enabled_tiers.append("1")
    if TOOL_TIERS["tier2"] & enabled_tools:
        enabled_tiers.append("2")
    if TOOL_TIERS["tier3"] & enabled_tools:
        enabled_tiers.append("3")
    return enabled_tiers


def _get_registered_tools(mcp) -> dict[str, object]:
    # fastmcp 2.x
    tool_mgr = getattr(mcp, "_tool_manager", None)
    tools = getattr(tool_mgr, "_tools", None)
    if isinstance(tools, dict):
        return tools

    # fastmcp 3.x
    provider = getattr(mcp, "_local_provider", None)
    components = getattr(provider, "_components", None)
    if isinstance(components, dict):
        out: dict[str, object] = {}
        for comp_key, comp in components.items():
            if not isinstance(comp_key, str) or not comp_key.startswith("tool:"):
                continue
            name = getattr(comp, "name", None)
            if not isinstance(name, str) or not name:
                name = comp_key.split(":", 1)[1].split("@", 1)[0]
            out[name] = comp
        return out

    raise RuntimeError("Unsupported fastmcp internals: cannot locate registered tools")


def _remove_tool(mcp, name: str) -> None:
    # fastmcp 2.x
    tool_mgr = getattr(mcp, "_tool_manager", None)
    tools = getattr(tool_mgr, "_tools", None)
    if isinstance(tools, dict):
        tools.pop(name, None)
        return

    # fastmcp 3.x
    provider = getattr(mcp, "_local_provider", None)
    components = getattr(provider, "_components", None)
    if isinstance(components, dict):
        keys_to_remove = [
            k
            for k, v in components.items()
            if isinstance(k, str)
            and k.startswith("tool:")
            and ((getattr(v, "name", None) == name) or k.split(":", 1)[1].split("@", 1)[0] == name)
        ]
        for k in keys_to_remove:
            components.pop(k, None)


def filter_tools(mcp, enabled_tools: set[str]) -> dict[str, int]:
    all_tools = list(_get_registered_tools(mcp).keys())
    total_count = len(all_tools)
    for name in all_tools:
        if name not in enabled_tools:
            _remove_tool(mcp, name)
    return {"enabled": len(enabled_tools), "disabled": total_count - len(enabled_tools), "total": total_count}
