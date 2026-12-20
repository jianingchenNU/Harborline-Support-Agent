"""The tool allowlist of one SOP run (FR-SOP-02, plan §4.3, §7; M5.2).

The tools a model may be offered and called are the SOP's `read_tools` (registry) that are read
tools of the caller (`agent.tools.mcp_caller.READ_ONLY_TOOLS`) or `kb_search`. An SOP's
`actions` (write tools) are never in it: "In M5a only read tools are called; no write tool is
ever called" (owner, changelog v1.1.15). A sender that is not verified keeps only the tools
that return no account data (contracts/mcp-tools.md "Acting buyer") and `kb_search`
(constitution IX: unverified senders get no account data). A code-only read tool
(`CODE_ONLY_READ_TOOLS`, M6.1c) is never in it, even when a spec names it.
"""

from __future__ import annotations

from agent.tools.mcp_caller import CODE_ONLY_READ_TOOLS, READ_ONLY_TOOLS
from policy.sops.registry import SopSpec

KB_SEARCH = "kb_search"
# Tools that return no account data (contracts/mcp-tools.md "Acting buyer"; the worker's own
# `find_contact_by_email` is never offered to a model).
NO_ACCOUNT_TOOLS: frozenset[str] = frozenset({"get_product", "search_products", "get_fx_rate"})


def allowed_tools(spec: SopSpec, *, sender_verified: bool) -> frozenset[str]:
    """The tools of one run of `spec`: never a write tool, never anything outside the read
    tools, only the no-account tools (and `kb_search`) for an unverified sender."""
    usable = (READ_ONLY_TOOLS if sender_verified else NO_ACCOUNT_TOOLS) | {KB_SEARCH}
    return (frozenset(spec.read_tools) & usable) - CODE_ONLY_READ_TOOLS


__all__ = ["KB_SEARCH", "NO_ACCOUNT_TOOLS", "allowed_tools"]
