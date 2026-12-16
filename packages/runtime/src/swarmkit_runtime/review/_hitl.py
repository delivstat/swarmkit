"""Inline HITL — pause execution and ask the human in the terminal.

See ``design/details/decision-skills.md`` §Layer 1: inline HITL.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Literal


class HITLDeferredError(Exception):
    """Raised when human defers review (Ctrl+C). Run can be resumed later."""

    def __init__(self, agent_id: str, skill_id: str, reason: str) -> None:
        self.agent_id = agent_id
        self.skill_id = skill_id
        self.reason = reason
        super().__init__(
            f"Review deferred for {agent_id}/{skill_id}: {reason}. "
            f"Use `swarmkit review approve <id>` then `swarmkit run --resume` to continue."
        )


class GateDeferredError(HITLDeferredError):
    """Raised when a funnel's ``approve`` layer parks a run on a multi-party gate.

    A subclass of :class:`HITLDeferredError` on purpose: every caller that already knows how to
    checkpoint-and-exit on a deferral — the CLI marks the job ``deferred`` and prints the resume
    steps — handles this without changing, and the ones that want the gate id can ask for it.
    """

    def __init__(self, agent_id: str, gate_id: str, detail: str = "") -> None:
        self.gate_id = gate_id
        super().__init__(
            agent_id,
            "multi-party-approval",
            f"gate {gate_id!r} awaits approval{f' — {detail}' if detail else ''}",
        )


class RunStoppedError(HITLDeferredError):
    """Raised at a node boundary when a human asked this run to stop.

    A subclass of :class:`HITLDeferredError` for the same reason :class:`GateDeferredError` is one:
    a stop IS a deferral, with a different reason. Every caller that already knows how to
    checkpoint-and-exit on a deferral handles it unchanged, and there is no second resumption path
    to keep in step with the first (design/details/stopping-a-run.md).
    """

    def __init__(self, run_id: str, agent_id: str) -> None:
        self.run_id = run_id
        super().__init__(
            agent_id,
            "stop",
            f"stopped by request before {agent_id!r} ran",
        )


class RunStoppedByAnswerError(RunStoppedError):
    """A person rejected a call to a desktop whose profile says ``on_reject: stop``.

    A stop like any other (job status ``stopped``, desktops ended with the run), with the reason
    the agent and the job's events show (resumable-approvals.md §3).
    """

    def __init__(self, run_id: str, agent_id: str, detail: str) -> None:
        self.run_id = run_id
        HITLDeferredError.__init__(self, agent_id, "stop", detail)


def prompt_human_review(
    *,
    agent_id: str,
    skill_id: str,
    output: dict[str, Any],
    verdict: dict[str, Any] | None,
    reason: str,
    interactive: bool = True,
) -> Literal["approved", "rejected"]:
    """Pause and ask the human to approve or reject.

    Returns ``"approved"`` or ``"rejected"``.

    If the human presses Ctrl+C, raises ``HITLDeferredError`` so the
    runtime can checkpoint state and exit cleanly. The run can be
    resumed after the review is approved.

    If not interactive (stdin is not a TTY), defaults to ``"rejected"``
    — unattended execution should not silently approve.
    """
    if not interactive or not sys.stdin.isatty():
        print(
            f"\n⏸ Review required for {agent_id}/{skill_id}: {reason}",
            file=sys.stderr,
        )
        print("  (non-interactive — auto-rejecting)", file=sys.stderr)
        return "rejected"

    print(f"\n⏸ Review required: {skill_id} on agent '{agent_id}'")
    print(f"  Reason: {reason}")
    print(f"  Output: {json.dumps(output, indent=2)[:500]}")
    if verdict:
        print(f"  Verdict: {json.dumps(verdict, indent=2)[:300]}")
    print()

    while True:
        try:
            choice = input("  [a]pprove  [r]eject  [s]how full output > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n  ⏸ Deferred — run state checkpointed.")
            print("  Approve later with: swarmkit review approve <id>")
            print("  Resume with: swarmkit run --resume")
            raise HITLDeferredError(agent_id, skill_id, reason) from None

        if choice in ("a", "approve"):
            print("  ✓ Approved. Continuing execution.")
            return "approved"
        if choice in ("r", "reject"):
            print("  ✗ Rejected.")
            return "rejected"
        if choice in ("s", "show"):
            print(f"\n  Full output:\n{json.dumps(output, indent=2)}")
            if verdict:
                print(f"\n  Full verdict:\n{json.dumps(verdict, indent=2)}")
            print()
