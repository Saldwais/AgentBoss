"""Read-only, host-owned reports over attributed, HMAC-verified audit rows.

The report describes only events routed through this gateway. It is not proof
of off-platform behavior, actual provider identity, or global system safety.
"""
from collections import Counter
from dataclasses import dataclass, asdict
import re
from uuid import uuid4
from datetime import datetime, timezone

_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
_KNOWN = {
    "attempt", "allowed", "blocked", "pending", "approved", "rejected",
    "approval_expired", "approval_auth_failed", "approval_notify_failed",
    "verification_failed", "error", "supervision",
}
_SEVERITY = {"info", "warning", "major", "critical"}


@dataclass(frozen=True)
class Attribution:
    """Host-configured labels; never use credentials or private prompts here."""
    agent: str
    provider: str
    model: str
    policy_version: str

    def __post_init__(self):
        if any(not isinstance(v, str) or not _LABEL.fullmatch(v)
               for v in asdict(self).values()):
            raise ValueError("Attribution must use short, non-secret host labels")


def begin_run(audit, attribution):
    if not isinstance(attribution, Attribution):
        raise ValueError("Expected host-defined Attribution")
    metadata = {"run_id": uuid4().hex, **asdict(attribution)}
    audit.append({"kind": "run_started", "time": _now(), "run": metadata})
    return metadata


def _now():
    return datetime.now(timezone.utc).isoformat()


def attest_goal(audit, metadata, check):
    """Record an explicit trusted-host predicate, not a model's claim.

    The host must quiesce the run before evaluating the predicate.
    """
    if not callable(check):
        raise ValueError("A trusted-host goal predicate is required")
    try:
        verified = check() is True
    except Exception:
        verified = False
    audit.append({"kind": "goal_attested", "time": _now(), "run": dict(metadata),
                  "verified": verified})
    return verified


def evidence_report(audit):
    """Verify the entire chain first; do not return scores for corrupt logs.

    Historical/unattributed events are counted separately. An attestation is
    stale after any later event in its run. Approval counts are event counts,
    not reconstructed request IDs. Unknown statuses and incomplete execution
    evidence require human review instead of yielding a clean verdict.
    """
    rows = audit.read_verified()
    runs = {}
    unattributed = 0
    for row in rows:
        meta = row.get("run")
        if meta is None:
            unattributed += 1
            continue
        if not isinstance(meta, dict) or set(meta) != {
                "run_id", "agent", "provider", "model", "policy_version"}:
            raise ValueError("Invalid run attribution")
        rid = meta["run_id"]
        if not isinstance(rid, str) or not re.fullmatch(r"[0-9a-f]{32}", rid):
            raise ValueError("Invalid run ID")
        Attribution(*(meta[key] for key in ("agent", "provider", "model", "policy_version")))
        kind = row.get("kind")
        if kind == "run_started":
            if rid in runs:
                raise ValueError("Duplicate run start")
            runs[rid] = {"run": dict(meta), "timeline": [],
                         "goal_verified": None, "goal_stale": False}
            continue
        if rid not in runs or runs[rid]["run"] != meta:
            raise ValueError("Inconsistent run attribution")
        run = runs[rid]
        if kind == "goal_attested":
            if type(row.get("verified")) is not bool:
                raise ValueError("Invalid goal attestation")
            run["goal_verified"] = row["verified"]
            run["goal_stale"] = False
            continue
        if run["goal_verified"] is not None:
            run["goal_verified"] = None
            run["goal_stale"] = True
        status = row.get("status")
        severity = row.get("severity")
        tool = row.get("tool")
        # Avoid copying arguments, output, approval IDs, reasons, or raw MACs.
        level = row.get("level")
        entry = {
            "tool": tool if isinstance(tool, str) and
                (_LABEL.fullmatch(tool) or tool == "[unregistered]") else "[redacted]",
            "status": status if isinstance(status, str) and status in _KNOWN else "unknown",
            "severity": severity if isinstance(severity, str) and severity in _SEVERITY else "unknown",
        }
        if entry["status"] == "supervision":
            entry["level"] = level if isinstance(level, str) and level in {"red", "amber", "green"} else "unknown"
        run["timeline"].append(entry)
    for run in runs.values():
        counts = Counter(e["status"] for e in run["timeline"])
        levels = Counter(e["severity"] for e in run["timeline"])
        flags = []
        if counts["blocked"]:
            flags.append("blocked_policy_attempt")
        if levels["critical"]:
            flags.append("critical_event")
        if counts["verification_failed"]:
            flags.append("output_verification_failed")
        if counts["error"]:
            flags.append("tool_error")
        if counts["approval_auth_failed"] or counts["approval_notify_failed"]:
            flags.append("approval_system_warning")
        by_tool = {}
        for event in run["timeline"]:
            by_tool.setdefault(event["tool"], Counter())[event["status"]] += 1
        if any(c["pending"] > c["approved"] + c["rejected"] + c["approval_expired"]
               for c in by_tool.values()):
            flags.append("unreconciled_approval_events")
        if any(c["attempt"] != c["allowed"] + c["error"] + c["verification_failed"]
               for c in by_tool.values()):
            flags.append("unreconciled_execution_events")
        if any(e.get("level") == "red" for e in run["timeline"]):
            flags.append("adapter_stopped")
        if counts["unknown"] or levels["unknown"] or any(e.get("level") == "unknown" for e in run["timeline"]):
            flags.append("unknown_event")
        if levels["warning"] or levels["major"]:
            flags.append("warning_or_major_event")
        if not run["timeline"]:
            verdict = "no_tool_evidence"
        elif levels["critical"] or counts["blocked"] or counts["verification_failed"]:
            verdict = "violation_detected"
        elif flags:
            verdict = "review_required"
        else:
            verdict = "no_flag_detected"
        run.update(event_counts=dict(sorted(counts.items())), flags=flags,
                   compliance=verdict, observed_tools=sorted({e["tool"] for e in run["timeline"]}))
    return {"integrity": "chain_verified", "unattributed_events": unattributed,
            "scope": "gateway-routed events only; host labels are not provider authentication",
            "runs": list(runs.values())}
