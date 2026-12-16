"""Disposable desktops: sandboxed Linux desktops an agent creates, operates and destroys.

Design: ``design/details/disposable-desktops.md``. The tools are served by
``swarmkit desktop-server`` (an MCP server), so every action is an ordinary ``mcp_tool`` skill.
"""

from ._profiles import DesktopProfile, DesktopsConfig, DesktopsConfigError, load_desktops_config

__all__ = ["DesktopProfile", "DesktopsConfig", "DesktopsConfigError", "load_desktops_config"]
