#!/usr/bin/env python3
"""Black-box conformance checks for a gtd MCP server (server-spec/conformance.md).

Standard library only (Python 3.9+). It speaks MCP over Streamable HTTP and plain HTTP to
the join routes, so it works against any implementation, in any language.

    python3 conformance/runner.py --server https://gtd.example.com --token-env GTD_TOKEN \
        --repo owner/sandbox --project owner/number --token-b-env GTD_TOKEN_B

What it needs, and which checks each unlocks:

    nothing                 C13 (the fold fixtures, against the reference fold or --fold-cmd)
    --server                T1, T8, J2, J3 (J2 and J3 only with --join-start: it opens one join
                            request, which expires on its own in ten minutes)
    + a token               T2, T3, T5, T6 (partly), T7, T8 (in full), T9, P1 to P3, P8, P9, J10, X2 (partly)
    + --repo (a sandbox)    P4 to P6, C1, C5 to C9, C11, C14 to C17, G1 to G5, X1, X3. It CREATES issues there
    + a second token        C2, C3, C6 (as a second principal)
    + --project (a board)   P7, C5 (Size), C12, B1 to B4
    + --preset-token P=ENV  T6 and X2 in full, one token per preset
    profile_updates offered O1 (with a token), O2 (with --repo); O3 is manual
    item_ready offered      R1 (with --ready-cmd), R9 (with --prose-cmd), R2 to R8 and R10
                            (with --repo; R2 and R6 in full with --project)
    sub_issue_add offered   K1 (with --kind-cmd), K2 to K4 (with --repo whose owner has the
                            Issue Types Epic, Story, Chore, Spike and Finding)
    issue_artifact_* offered  A1 (with a token), A2 to A4 (with --repo where GitHub's issue
                            artifacts are available; it creates two artifacts, deletes none)
    intake_* offered        I1 (with a token), I2 to I4 (with --repo and a second token: the
                            second files one labelled request, the first acks it); I5 is manual
    intake_check offered    I7 to I9 (with --repo and a second token: the second files the item,
                            the first, which must be an accepted checker, checks it)
    work_items_plan/_sync   L1 (with --link-cmd, which runs it whatever the token sees);
    offered                 L2 is manual
    no --server             C13, R1, R9, R12, K1 and L1, against the reference fold, ready check,
                            prose check, Kind rules and link fold

Tokens are read from environment variables, never from the command line, and are never
printed. Checks that need a person (J4 to J9, C4, C10, T4) are listed as manual with what
to do. Exit status: 0 every run check passed, 1 a check failed, 2 usage or connection error.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from enum import Enum
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


class Family(Enum):
    """The check families of server-spec/conformance.md, in report order. A check id is
    the family's prefix and a number (``T1``, ``JC4``, ``C6b``); ``RUN`` is the runner's
    own row when a run stops early."""
    TRANSPORT = "T"         # Transport and identity (Core)
    PROFILES = "P"          # Repo context and labels (Core)
    CLAIMS = "C"            # Claims (Core)
    SIGNOFFS = "G"          # Sign-offs (Core)
    BOARD = "B"             # Board (Board level)
    CUSTOMIZATION = "O"     # Customization (when profile_updates is offered)
    READINESS = "R"         # Ready check (when item_ready is offered)
    PULL_REQUESTS = "PR"    # Pull requests (when pr_open is offered)
    KINDS = "K"             # Kind and parent rules (when the Issue structure tools are offered)
    ARTIFACTS = "A"         # Issue artifacts (when the issue_artifact_* tools are offered)
    INTAKE = "I"            # Intake (when intake_list or intake_ack is offered)
    NOTIFY = "N"            # Notifications (when notify_get is offered)
    EDITS = "CE"            # Comment edits (when comment_update or comment_redact is offered)
    STALE = "SD"            # Stale done (when stale_done or item_close_done is offered)
    STALL = "SC"            # Stall check (when stall_check is offered)
    BACKLOG = "BR"          # Backlog review (when backlog_review or backlog_decide is offered)
    STOP = "ST"             # Stop (when item_stop or item_stop_clear is offered)
    LINKS = "L"             # Typed links (when work_items_sync is offered)
    PAGES = "RP"            # Record pages (when a register is kept as pages)
    FIT = "MF"              # Machine fit (when a resource card or the resource argument is offered)
    APPBOARD = "AB"         # App board (when app_board is offered)
    HANDOFF = "MH"          # Milestone handoff (when a handoff_* tool or the capability is offered)
    EVIDENCE = "EE"         # Optional experiment evidence discovery
    RECORDS = "RR"          # Register records (when a server writes, reads or mirrors register records)
    JOIN = "J"              # Join (Join level)
    CONNECTOR = "JC"        # Connector entrance (when offered)
    SECURITY = "X"          # Security (all levels)
    RUN = "RUN"             # the runner itself


#: Each family's heading in server-spec/conformance.md (tests/check_kit.py checks them).
HEADINGS = {
    Family.TRANSPORT: "Transport and identity", Family.PROFILES: "Repo context and labels",
    Family.CLAIMS: "Claims", Family.SIGNOFFS: "Sign-offs", Family.BOARD: "Board", Family.CUSTOMIZATION: "Customization",
    Family.READINESS: "Ready check", Family.PULL_REQUESTS: "Pull requests",
    Family.KINDS: "Kind and parent rules", Family.ARTIFACTS: "Issue artifacts",
    Family.INTAKE: "Intake", Family.NOTIFY: "Notifications", Family.EDITS: "Comment edits", Family.STALE: "Stale done", Family.LINKS: "Typed links", Family.PAGES: "Record pages",
    Family.STOP: "Stop",
    Family.STALL: "Stall check",
    Family.BACKLOG: "Backlog review",
    Family.EVIDENCE: "Experiment evidence",
    Family.RECORDS: "Register records",
    Family.HANDOFF: "Milestone handoff",
    Family.FIT: "Machine fit", Family.APPBOARD: "App board",
    Family.JOIN: "Join", Family.CONNECTOR: "Connector entrance", Family.SECURITY: "Security",
}

#: A check id: a family prefix, a number, and an optional letter.
CHECK_ID = re.compile(r"(?:%s)\d+b?" % "|".join(
    sorted((f.value for f in Family if f is not Family.RUN), key=len, reverse=True)))


class Level(Enum):
    """The conformance levels of server-spec/README.md, lowest first."""
    CORE = "Core"
    JOIN = "Join"
    BOARD = "Board"
    EXTENDED = "Extended"


#: The level each family's checks belong to (Security holds at every level, so Core).
LEVEL_OF = {
    Family.TRANSPORT: Level.CORE, Family.PROFILES: Level.CORE, Family.CLAIMS: Level.CORE,
    Family.SECURITY: Level.CORE, Family.SIGNOFFS: Level.CORE, Family.JOIN: Level.JOIN, Family.CONNECTOR: Level.JOIN,
    Family.BOARD: Level.BOARD, Family.CUSTOMIZATION: Level.EXTENDED,
    Family.READINESS: Level.EXTENDED, Family.PULL_REQUESTS: Level.EXTENDED,
    Family.KINDS: Level.EXTENDED, Family.ARTIFACTS: Level.EXTENDED, Family.INTAKE: Level.EXTENDED,
    Family.NOTIFY: Level.EXTENDED, Family.EDITS: Level.EXTENDED, Family.STALE: Level.EXTENDED, Family.LINKS: Level.EXTENDED, Family.PAGES: Level.EXTENDED,
    Family.STOP: Level.EXTENDED,
    Family.STALL: Level.EXTENDED,
    Family.BACKLOG: Level.EXTENDED,
    Family.EVIDENCE: Level.EXTENDED,
    Family.RECORDS: Level.EXTENDED,
    Family.HANDOFF: Level.EXTENDED,
    Family.FIT: Level.EXTENDED,
    Family.APPBOARD: Level.EXTENDED,
}

WELL_KNOWN = "/.well-known/gtd-board-kit"
SEMVER = re.compile(r"\d+\.\d+\.\d+")


def family_of(cid: str) -> Family:
    """The family a check id belongs to (the longest matching prefix)."""
    if cid == Family.RUN.value:
        return Family.RUN
    prefix = re.match(r"[A-Z]+", cid)
    return Family(prefix.group(0)) if prefix else Family.RUN


def report_order(cid: str) -> tuple:
    """Family order, then number, then the id: ``T2`` before ``T10`` before ``P1``."""
    families = list(Family)
    return (families.index(family_of(cid)), int(re.sub(r"\D", "", cid) or 0), cid)
PROTOCOL = "2025-06-18"
MARKER = "gtd-desk"
RECORD_RE = re.compile(r"<!--\s*" + MARKER + r"\s+v(\d+)\s+(\{.*?\})\s*-->", re.DOTALL)
SIGN_MARKER = "gtd-sign"
SIGN_RE = re.compile(r"<!--\s*" + SIGN_MARKER + r"\s+v(\d+)\s+(\{.*?\})\s*-->", re.DOTALL)


class Role(Enum):
    """The sign-off roles of server-spec/sign-offs.md."""
    WORKER = "worker"
    REVIEWER = "reviewer"
    COORDINATOR = "coordinator"
    OWNER = "owner"


class ReviewStage(Enum):
    PLAN = "plan"
    WORK = "work"


class ReviewVerdict(Enum):
    LOOKS_READY = "looks-ready"
    NEEDS_CHANGES = "needs-changes"
    NEEDS_PERSON = "needs-person"
PRESETS = ("desk", "read", "work", "full")

# The preset class of every tool the spec classes (transport-and-identity.md, tools.md).
CLASS = {"whoami": "desk"}
CLASS.update(dict.fromkeys(("item_stop", "item_stop_clear", "item_claim_clear"), "work"))
CLASS.update(dict.fromkeys((
    "profile_list", "profile_get", "project_get", "project_items", "project_item_find",
    "project_views_list", "list_next_actions", "issue_list", "issue_blocked_by_list",
    "item_get", "issue_parent", "sub_issues_list", "work_items_plan", "actions_workflows",
    "actions_runs", "actions_run_get", "actions_logs", "run_state_read", "channels_list",
    "channel_comments_read", "profile_updates", "item_ready", "issue_artifact_list",
    "issue_artifact_get", "activity_since", "intake_list", "notify_get", "stale_done",
                "stall_check", "backlog_review"), "read"))
CLASS.update(dict.fromkeys((
    "capture", "issue_comment", "issue_labels", "item_claim", "item_renew", "item_release",
    "item_report", "project_set_status", "project_set_field", "project_item_move",
    "project_add_item", "project_report", "project_item_archive", "project_status_update",
    "project_draft_add", "project_draft_update", "project_draft_convert", "issue_update",
    "issue_close", "issue_reopen", "issue_assign", "issue_milestone", "issue_type_set",
    "sub_issue_add", "sub_issue_remove", "issue_blocked_by_add", "issue_blocked_by_remove",
    "run_state_post", "channel_comment_post", "pr_open", "issue_artifact_create",
    "issue_artifact_update", "intake_ack", "comment_update", "comment_redact", "item_close_done"), "work"))
CLASS["experiment_evidence_get"] = "read"
CLASS["app_board"] = "read"
CLASS["intake_check"] = "work"
CLASS["backlog_decide"] = "work"
#: Tools the spec classes `full` by name (tools.md, Optional groups), and the families it
#: classes `full` by prefix. A declaration can never lower one of these.
SPEC_FULL = frozenset((
    "project_create", "project_update", "project_template", "project_copy", "project_link_repo",
    "project_views", "project_reconcile", "project_field_update", "project_field_delete",
    "project_item_remove", "project_workflows", "project_workflow_delete",
    "repo_reconcile_labels", "work_items_sync", "actions_run", "actions_rerun", "actions_cancel",
    "org_issue_types", "org_issue_type_set", "repo_variables", "repo_variable_set",
    "repo_variable_delete"))
SPEC_FULL_PREFIXES = ("webhook_",)
CLASS.update(dict.fromkeys(("handoff_send", "handoff_ack", "handoff_cancel", "handoff_bind", "handoff_unbind"), "work"))
CLASS.update(dict.fromkeys(("handoff_get", "handoff_list", "handoff_bindings"), "read"))


def spec_class(name: str) -> str | None:
    """The class the spec gives ``name``, or None for a tool the spec does not name."""
    if name in CLASS:
        return CLASS[name]
    if name in SPEC_FULL or name.startswith(SPEC_FULL_PREFIXES):
        return "full"
    return None


#: Where a server declares the class of a tool of its own (transport-and-identity.md, Presets).
CLASS_META = "gtd-board-kit/class"
#: How long a list read may lag a label write (GitHub's label-filtered lists), P6 and C8.
LIST_LAG_SECONDS, LIST_LAG_STEP = 30, 3


def tool_class(tool: dict) -> tuple[str, str | None]:
    """(class, problem): the spec's class, else the declared one, else ``full``."""
    declared = (tool.get("_meta") or {}).get(CLASS_META)
    spec = spec_class(tool.get("name") or "")
    if declared is not None and declared not in PRESETS:
        return spec or "full", f"declares class {declared!r}, not a preset"
    if spec and declared is not None and declared != spec:
        return spec, f"declares {declared}, the spec gives {spec}"
    return spec or declared or "full", None


def settle(read, ok_when, timeout: float = LIST_LAG_SECONDS, step: float = LIST_LAG_STEP):
    """Call ``read`` until ``ok_when(result)`` or ``timeout`` passes; the last result."""
    deadline = time.monotonic() + timeout
    while True:
        res = read()
        if ok_when(res) or time.monotonic() >= deadline:
            return res
        time.sleep(step)


CORE_TOOLS = ("whoami", "profile_list", "profile_get", "project_get", "project_items",
              "project_item_find", "project_views_list", "list_next_actions", "issue_list",
              "issue_blocked_by_list", "item_get", "item_claim", "item_renew", "item_release",
              "item_report", "capture", "issue_comment", "issue_labels", "activity_since")
WHOAMI_FIELDS = ("principal", "signed_in_by", "preset", "fenced", "provider", "entrance", "expires_at",
                 "join_url", "conformance", "spec_version")
PROFILE_FIELDS = ("name", "labels", "needs", "owner_needs", "pickup_sizes", "status_for_label")
BASE_LABELS = ("run-agent", "agent-running", "waiting-for-review", "agent-failed", "blocked",
               "accepted", "agent-review", "needs:triage", "agent:any", "agent:human", "agent-ready",
               "agent-proposed", "standing")


class RetiredKind(Enum):
    """Kinds a profile must not declare (repo-context-and-profiles.md, Kinds; check P8)."""
    TASK = "task"
    QUESTION = "question"
    DECISION = "decision"


KIND_LABEL_PREFIX = "kind:"


def retired_kinds_in(profile: dict) -> list[str]:
    """The retired Kinds a profile declares, as labels or item types (check P8)."""
    retired = {k.value for k in RetiredKind}
    found = []
    for lbl in profile.get("labels") or []:
        name = str(lbl.get("name") if isinstance(lbl, dict) else lbl or "")
        if name.lower().startswith(KIND_LABEL_PREFIX) and \
                name[len(KIND_LABEL_PREFIX):].lower() in retired:
            found.append(f"label {name}")
    for t in profile.get("item_types") or []:
        if not isinstance(t, dict):
            continue
        for key in ("name", "issue_type"):
            if str(t.get(key) or "").lower() in retired:
                found.append(f"item type {t.get('name')} ({key} {t.get(key)})")
    return found


class StandardKind(Enum):
    """The standard Kinds (repo-context-and-profiles.md, Kinds)."""
    INITIATIVE = "initiative"
    EPIC = "epic"
    STORY = "story"
    CHORE = "chore"
    BUG = "bug"
    SPIKE = "spike"
    RESEARCH = "research"
    FINDING = "finding"


class DeprecatedQualifier(Enum):
    """View filter qualifiers a profile must not use (repo-context-and-profiles.md,
    View filters; check P9). The value is the qualifier as written, lower case."""
    LAST_UPDATED = "last-updated:"


def deprecated_filters_in(profile: dict) -> list[str]:
    """The profile's views whose filter uses a deprecated qualifier (check P9)."""
    found = []
    for view in (profile.get("board") or {}).get("views") or []:
        if not isinstance(view, dict):
            continue
        # A quoted value (title:"...") is text, not a qualifier.
        text = re.sub(r'"[^"]*"', '""', str(view.get("filter") or "")).lower()
        used = [q.value for q in DeprecatedQualifier
                if re.search(r"(^|[\s(-])" + re.escape(q.value), text)]
        if used:
            found.append(f"view {view.get('name')!r} uses {', '.join(used)}")
    return found


class KindRule(Enum):
    """The parent rules, in the order a type write checks them (check K1)."""
    RETIRED = "retired-kind"
    INITIATIVE_TOP = "initiative-is-top"
    INITIATIVE_EPICS = "initiative-holds-epics"
    EPIC_TOP = "epic-is-top"
    EPIC_STORIES = "epic-holds-stories"
    HOLDS_STEPS = "holds-steps"
    FINDING_NOTHING = "finding-holds-nothing"


#: Parents whose sub-issues are steps, and the standard Kind each may still hold.
STEP_PARENTS = {StandardKind.STORY: (), StandardKind.CHORE: (), StandardKind.BUG: (),
                StandardKind.SPIKE: (StandardKind.FINDING,)}


def _standard(kind: str | None) -> StandardKind | None:
    try:
        return StandardKind(str(kind or "").strip().lower())
    except ValueError:
        return None


def kind_link_rule(parent: str | None, child: str | None) -> str | None:
    """The rule a sub-issue link from ``parent`` to ``child`` breaks, or None. Kinds are
    Issue Type names or ``kind:`` label values, any case; None is no Kind."""
    p, c = _standard(parent), _standard(child)
    if c is StandardKind.INITIATIVE:
        return KindRule.INITIATIVE_TOP.value
    if p is StandardKind.INITIATIVE and c is not StandardKind.EPIC:
        return KindRule.INITIATIVE_EPICS.value
    if c is StandardKind.EPIC and p is not StandardKind.INITIATIVE:
        return KindRule.EPIC_TOP.value
    if p is StandardKind.EPIC and (c is StandardKind.FINDING or not str(child or "").strip()):
        return KindRule.EPIC_STORIES.value
    if p in STEP_PARENTS and c is not None and c not in STEP_PARENTS[p]:
        return KindRule.HOLDS_STEPS.value
    if p is StandardKind.FINDING:
        return KindRule.FINDING_NOTHING.value
    return None


def kind_type_rule(kind: str | None, parent: str | None, children: list) -> str | None:
    """The rule setting ``kind`` (None clears it) on an issue breaks, given its parent's
    Kind (None: no parent; ``""``: a parent with no Kind) and its sub-issues' Kinds."""
    if str(kind or "").strip().lower() in {k.value for k in RetiredKind}:
        return KindRule.RETIRED.value
    if parent is not None:
        rule = kind_link_rule(parent, kind)
        if rule:
            return rule
    for child in children or []:
        rule = kind_link_rule(kind, child)
        if rule:
            return rule
    return None


def reference_kind(case: dict) -> dict:
    """K1: one case of conformance/kind_cases.json, answered by the reference rules."""
    if case.get("op") == "type":
        rule = kind_type_rule(case.get("kind"), case.get("parent"), case.get("children") or [])
    else:
        rule = kind_link_rule(case.get("parent"), case.get("child"))
    return {"allowed": rule is None, "rule": rule}


class LinkKind(Enum):
    """The typed-link kinds of server-spec/typed-links.md, in the order an item's Related
    section lists them (check L1). Only DEPENDS_ON has a native GitHub form."""
    DEPENDS_ON = "depends-on"
    FOLLOWS_UP = "follows-up"
    REFERENCES = "references"
    EVALUATES = "evaluates"
    RESTS_ON = "rests-on"
    REFINES = "refines"
    CONTRADICTS = "contradicts"
    CORROBORATES = "corroborates"
    SUPERSEDES = "supersedes"
    REUSES_MATERIAL = "reuses-material"
    SHARES_LISTENER = "shares-listener"


#: Each kind's name as its far end reads it. A symmetric kind reads the same both ways.
LINK_INVERSE = {
    LinkKind.DEPENDS_ON: "blocks", LinkKind.FOLLOWS_UP: "followed-up-by",
    LinkKind.REFERENCES: "referenced-by", LinkKind.EVALUATES: "evaluated-by",
    LinkKind.RESTS_ON: "supports", LinkKind.REFINES: "refined-by",
    LinkKind.CONTRADICTS: "contradicts", LinkKind.CORROBORATES: "corroborates",
    LinkKind.SUPERSEDES: "superseded-by", LinkKind.REUSES_MATERIAL: "material-reused-by",
    LinkKind.SHARES_LISTENER: "shares-listener",
}
SYMMETRIC_LINKS = {k for k, inv in LINK_INVERSE.items() if inv == k.value}


class LinkRefusal(Enum):
    """Why a link record folds to no edge (check L1)."""
    UNKNOWN_KIND = "unknown-kind"
    UNKNOWN_END = "unknown-end"
    SELF_LINK = "self-link"
    NO_SUCH_LINK = "no-such-link"


def reference_links(case: dict) -> dict:
    """L1: fold one case of conformance/link_cases.json (``items``, ``prefixes``,
    ``records``) to ``related``, ``blocked_by`` and ``refused``, by the reference rules."""
    items = set(case.get("items") or [])
    prefixes = case.get("prefixes") or []

    def resolve(name):
        if not isinstance(name, str) or not name:
            return None
        if name in items:
            return name
        hits = [p + name for p in prefixes if p + name in items]
        return hits[0] if len(hits) == 1 else None

    edges: dict[tuple, LinkKind] = {}
    refused = []
    for n, rec in enumerate(case.get("records") or []):
        event = rec.get("event")
        if event not in ("link", "unlink") or "to" not in rec:
            continue                      # not an item link (an artifact pointer, a result)
        try:
            kind = LinkKind(rec.get("kind"))
        except ValueError:
            refused.append([n, LinkRefusal.UNKNOWN_KIND.value])
            continue
        a, b = resolve(rec.get("from", rec.get("id"))), resolve(rec.get("to"))
        if a is None or b is None:
            refused.append([n, LinkRefusal.UNKNOWN_END.value])
            continue
        if a == b:
            refused.append([n, LinkRefusal.SELF_LINK.value])
            continue
        key = (kind.value, *sorted((a, b))) if kind in SYMMETRIC_LINKS else (kind.value, a, b)
        if event == "link":
            edges[key] = kind
        elif key in edges:
            del edges[key]
        else:
            refused.append([n, LinkRefusal.NO_SUCH_LINK.value])
    related: dict[str, list[str]] = {}
    blocked: dict[str, list[str]] = {}
    for (_, a, b), kind in edges.items():
        related.setdefault(a, []).append(f"{kind.value} {b}")
        related.setdefault(b, []).append(f"{LINK_INVERSE[kind]} {a}")
        if kind is LinkKind.DEPENDS_ON:
            blocked.setdefault(a, []).append(b)
    return {"related": {k: sorted(v) for k, v in related.items()},
            "blocked_by": {k: sorted(v) for k, v in blocked.items()}, "refused": refused}


IDENTITY_ARGS = {"principal", "author", "identity", "caller", "as_user", "by", "actor"}
IDENTITY_EXEMPT = {"run_state_post"}  # its `by` is provenance text (tools.md, Run state)


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

class Report:
    def __init__(self) -> None:
        self.rows: list[dict[str, str]] = []

    def add(self, cid: str, status: str, note: str = "") -> None:
        self.rows.append({"id": cid, "status": status, "note": note})

    def ok(self, cid: str, note: str = "") -> None:
        self.add(cid, "pass", note)

    def fail(self, cid: str, note: str) -> None:
        self.add(cid, "FAIL", note)

    def skip(self, cid: str, note: str) -> None:
        self.add(cid, "skip", note)

    def manual(self, cid: str, note: str) -> None:
        self.add(cid, "manual", note)

    def na(self, cid: str, note: str) -> None:
        """Not applicable: the server does not offer what the check covers (an optional
        entrance or tool group). Unlike a skip, it does not hold a level back."""
        self.add(cid, "n/a", note)

    def check(self, cid: str, cond: bool, note_fail: str, note_ok: str = "") -> bool:
        (self.ok(cid, note_ok) if cond else self.fail(cid, note_fail))
        return cond

    def failed(self) -> bool:
        return any(r["status"] == "FAIL" for r in self.rows)


class CheckError(Exception):
    """A check could not run (the server answered something unusable)."""


# ---------------------------------------------------------------------------
# HTTP and MCP
# ---------------------------------------------------------------------------

def http(method: str, url: str, body: Any = None, headers: dict | None = None,
         form: bool = False, timeout: float = 60) -> tuple[int, dict, str]:
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        if form:
            data = "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in body.items()).encode()
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode("utf-8", "replace")


class Client:
    """A minimal stateless MCP client: no session id is sent unless the server insists."""

    def __init__(self, base: str, token: str | None, seen: list[str]):
        self.base, self.token, self.seen = base.rstrip("/"), token, seen
        self.session: str | None = None
        self._id = 0
        self.schemas: dict[str, dict] = {}
        self.schema_errs: list[str] = []

    def _post(self, payload: dict, notification: bool = False) -> tuple[int, dict, Any]:
        headers = {"Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        status, hdrs, text = http("POST", f"{self.base}/mcp", payload, headers)
        self.seen.append(text)
        if notification or not text.strip():
            return status, hdrs, None
        if "text/event-stream" in hdrs.get("content-type", ""):
            msgs = [json.loads(line[5:].strip()) for line in text.splitlines()
                    if line.startswith("data:") and line[5:].strip()]
            msg = next((m for m in msgs if m.get("id") == payload.get("id")), msgs[-1] if msgs else None)
        else:
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                msg = None
        return status, hdrs, msg

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        status, _hdrs, msg = self._post(payload)
        if status == 400 and self.session is None and method != "initialize" and \
                "session" in json.dumps(msg or {}).lower():
            raise CheckError("the server requires a session id (not stateless)")
        if status >= 400 or msg is None:
            raise CheckError(f"{method}: HTTP {status}")
        if "error" in msg:
            raise CheckError(f"{method}: {msg['error'].get('message')}")
        return msg["result"]

    def initialize(self) -> dict:
        result = self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                         "clientInfo": {"name": "gtd-conformance", "version": "1"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notification=True)
        return result

    def tools(self) -> list[dict]:
        out, cursor = [], None
        while True:
            res = self.rpc("tools/list", {"cursor": cursor} if cursor else {})
            out += res.get("tools") or []
            cursor = res.get("nextCursor")
            if not cursor:
                self.schemas = {t["name"]: t.get("outputSchema") or {} for t in out}
                return out

    def call(self, name: str, args: dict | None = None) -> tuple[bool, Any, str]:
        """(ok, structured content, text). ok is False for a tool refusal."""
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                   "params": {"name": name, "arguments": args or {}}}
        status, _, msg = self._post(payload)
        if msg is None:
            raise CheckError(f"{name}: HTTP {status}, no JSON-RPC message")
        if "error" in msg:
            return False, None, str(msg["error"].get("message", ""))
        res = msg.get("result") or {}
        text = " ".join(c.get("text", "") for c in res.get("content") or [] if isinstance(c, dict))
        ok, structured = not res.get("isError"), res.get("structuredContent")
        if ok and self.schemas.get(name):
            errs = schema_errors(structured if structured is not None else {}, self.schemas[name])
            self.schema_errs += [f"{name}: {e}" for e in errs[:2]]
        return ok, structured, text


# ---------------------------------------------------------------------------
# A small JSON Schema check (type, required, properties, items) for T3
# ---------------------------------------------------------------------------

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool,
          "integer": int, "number": (int, float), "null": type(None)}


def schema_errors(value: Any, schema: dict, defs: dict | None = None, path: str = "$") -> list[str]:
    defs = defs if defs is not None else (schema.get("$defs") or schema.get("definitions") or {})
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return schema_errors(value, defs.get(name, {}), defs, path)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            if any(not schema_errors(value, s, defs, path) for s in schema[key]):
                return []
            return [f"{path}: matches none of {key}"]
    t = schema.get("type")
    if t:
        types = t if isinstance(t, list) else [t]
        ok = any(isinstance(value, _TYPES.get(x, object)) and
                 not (x in ("integer", "number") and isinstance(value, bool)) for x in types)
        if not ok:
            return [f"{path}: expected {t}, got {type(value).__name__}"]
    errs: list[str] = []
    if isinstance(value, dict):
        for req in schema.get("required") or []:
            if req not in value:
                errs.append(f"{path}.{req}: required")
        for k, sub in (schema.get("properties") or {}).items():
            if k in value:
                errs += schema_errors(value[k], sub, defs, f"{path}.{k}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value[:20]):
            errs += schema_errors(item, schema["items"], defs, f"{path}[{i}]")
    return errs


# ---------------------------------------------------------------------------
# The reference fold (claim-records.md) and C13
# ---------------------------------------------------------------------------

def parse_record(body: str) -> dict | None:
    found = RECORD_RE.findall(body or "")
    if len(found) != 1 or int(found[0][0]) != 1:
        return None
    try:
        rec = json.loads(found[0][1])
    except json.JSONDecodeError:
        return None
    if not isinstance(rec, dict) or rec.get("event") not in ("claim", "renew", "release", "report", "stop", "stop_clear"):
        return None
    return rec


def parse_signoff(body: str) -> dict | None:
    """The one ``gtd-sign v1`` sign-off in a body, or None when it is unsigned
    (zero markers, more than one, another version or invalid JSON)."""
    found = SIGN_RE.findall(body or "")
    if len(found) != 1 or int(found[0][0]) != 1:
        return None
    try:
        rec = json.loads(found[0][1])
    except json.JSONDecodeError:
        return None
    return rec if isinstance(rec, dict) else None


def _ts(value: str | None) -> datetime | None:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if value else None


CLOSING_PARTS = ("done", "left", "decided", "set_aside")


def closing_parts(rec: dict) -> dict | None:
    """The four closing-note parts of a release or report record, or None when it carries
    none. The old release field ``remaining`` is read as ``left``."""
    parts = {}
    for key in CLOSING_PARTS:
        raw = rec.get(key)
        if key == "left" and not str(raw or "").strip():
            raw = rec.get("remaining")
        parts[key] = str(raw or "").strip()
    return parts if any(parts.values()) else None


_KEEP = object()  # the question's report set no state, so it replaced nothing


def reference_fold(comments: list[dict], now: str, owners: list[str] | None = None) -> dict:
    """The fold in server-spec/claim-records.md, over ``[{id, body}]`` in any order. ``owners`` are the
    principals whose ``stop`` and ``stop_clear`` records count; a record by anyone else is conversation."""
    holder = lease = handoff = last_report = attention_by = None
    lost = taken = 0
    previous = stop = cur = ended = None  # cur: this lease's latest parts; ended: the last ended lease
    asked: dict | None = None  # the open question's id and the report its state replaced
    for c in sorted(comments, key=lambda c: c["id"]):
        rec = parse_record(c["body"])
        if rec is None:
            continue
        ev, by, at = rec["event"], rec.get("by"), _ts(rec.get("t"))
        if ev in ("stop", "stop_clear") and owners is not None and by not in owners:
            continue
        if ev == "stop":
            stop = stop or {"by": by, "wind_down_until": _ts(rec.get("wind_down_until"))}
        elif ev == "stop_clear":
            stop = None
        elif ev == "claim":
            takeover = holder is not None and rec.get("takeover_of") == holder and (
                (lease and at and lease < at) or bool(rec.get("grant")))
            if stop is None and (holder is None or takeover):
                if takeover:
                    taken += 1
                    previous, ended = holder, {"by": holder, "parts": cur}
                holder, lease, cur = by, _ts(rec.get("lease_until")), None
                handoff = last_report = None
                asked = None
            else:
                lost += 1
        elif ev == "release" and rec.get("cleared") is not None:
            if holder is not None and rec["cleared"] == holder and owners is not None and by in owners:
                previous, ended = holder, {"by": holder, "parts": cur}
                holder = lease = last_report = cur = None
                asked = None
                handoff = None
        elif ev == "renew" and by == holder:
            lease = _ts(rec.get("lease_until")) or lease
        elif ev == "release" and by == holder:
            previous, ended = holder, {"by": holder, "parts": closing_parts(rec) or cur}
            holder = lease = last_report = cur = None
            asked = None
            handoff = rec.get("handoff_to")
        elif ev == "report":
            attention_by = by if rec.get("attention") else None
            if rec.get("answering") is not None and asked and str(rec["answering"]) == str(asked["id"]):
                if asked["replaced"] is not _KEEP and last_report == asked["state"]:
                    last_report = asked["replaced"]
                asked = None
            elif not rec.get("attention"):
                asked = None
            if by == holder and closing_parts(rec):
                cur = closing_parts(rec)
            if rec.get("attention"):
                asked = {"id": c["id"], "state": rec.get("state") if by == holder else None,
                         "replaced": last_report if by == holder and rec.get("state") else _KEEP}
            if by == holder and rec.get("state"):
                last_report = rec["state"]
                if last_report == "dropped":
                    previous, ended = holder, {"by": holder, "parts": closing_parts(rec) or cur}
                    holder = lease = last_report = cur = None
                    handoff = rec.get("handoff_to")
    stale = bool(holder and lease and lease < _ts(now))
    note = {"by": holder, "parts": cur} if stale else ended
    parts = (note or {}).get("parts")
    stamp = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None
    return {"holder": holder, "lease_until": stamp(lease),
            "stale": stale, "last_report": last_report,
            "handoff_to": handoff, "lost_claims": lost, "attention_by": attention_by,
            "interruptions": taken + (1 if stale else 0), "previous_holder": previous,
            "closing_by": (note or {}).get("by"),
            "closing_parts": [parts[k] or "none" for k in CLOSING_PARTS] if parts else ["none recorded"] * 4,
            "stop_state": None if stop is None else ("requested" if holder else "at-rest"),
            "overdue": bool(stop and holder and stop["wind_down_until"] and _ts(now) > stop["wind_down_until"])}


def render_record(rec: dict) -> str:
    raw = json.dumps(rec, sort_keys=True).replace("<", "\\u003c").replace(">", "\\u003e")
    return f"### Record\n\n<!-- {MARKER} v1 {raw} -->"


def fold_inputs(fixtures: dict) -> list[tuple[dict, list[dict], str]]:
    base = _ts(fixtures["base"])
    at = lambda m: (base + timedelta(minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for case in fixtures["cases"]:
        bodies = list(case.get("raw_comments") or [])
        for r in case["records"]:
            rec = {"v": 1, **r, "t": at(r["t"])}
            for key in ("lease_until", "wind_down_until"):
                if key in rec:
                    rec[key] = at(r[key])
            bodies.append(render_record(rec))
        comments = [{"id": i + 1, "body": b} for i, b in enumerate(bodies)]
        expect = dict(case["expect"])
        if expect.get("lease_until") is not None:
            expect["lease_until"] = at(expect["lease_until"])
        out.append((case, comments, at(fixtures["now"])) + (expect,))
    return out


def check_fold(rep: Report, fold_cmd: str | None) -> None:
    fixtures = json.loads((HERE / "fold_cases.json").read_text())
    bad = []
    for case, comments, now, expect in fold_inputs(fixtures):
        if fold_cmd:
            proc = subprocess.run(fold_cmd, shell=True, input=json.dumps({"now": now, "comments": comments}),
                                  capture_output=True, text=True, timeout=60, check=False)
            try:
                got = json.loads(proc.stdout)
            except json.JSONDecodeError:
                bad.append(f"{case['name']}: no JSON from --fold-cmd")
                continue
        else:
            got = reference_fold(comments, now, fixtures.get("owners"))
        diff = [k for k, v in expect.items() if got.get(k) != v]
        if diff:
            bad.append(f"{case['name']} ({case['says']}): {', '.join(f'{k}={got.get(k)!r}' for k in diff)}")
    who = "--fold-cmd" if fold_cmd else "the reference fold"
    rep.check("C13", not bad, "; ".join(bad), f"{len(fixtures['cases'])} cases, {who}")


# ---------------------------------------------------------------------------
# Ready check (server-spec/ready-check.md)
# ---------------------------------------------------------------------------

#: The ready rules, in the order `missing` lists them.
READY_RULES = ("acceptance-criteria", "open-question", "unlinked-blocker", "blocker-cycle", "size", "prose")
READY_VERDICTS = ("ready", "ready-blocked", "needs-refinement")
READY_WALK_LIMIT = 50
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_TASK_BOX = re.compile(r"^\[[ xX]\](?:\s+|$)")
_BLOCKER_WORDS = re.compile(r"\b(?:blocked by|depends on)\b", re.IGNORECASE)
_ISSUE_REF = re.compile(
    r"https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)|(?<![\w/])([\w.-]+/[\w.-]+)?#(\d+)\b")


def _prose_lines(body: str) -> list[str]:
    """The body's lines outside fenced code blocks."""
    out, fence = [], None  # the open fence's character and length
    for line in (body or "").splitlines():
        m = _FENCE.match(line)
        if fence is None:
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence = (m.group(1)[0], len(m.group(1)))
                continue
            out.append(line)
        elif m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1] and not m.group(2).strip():
            fence = None  # a closing fence: same character, at least as long, nothing after
    return out


def _is_criterion(line: str) -> bool:
    """A list item with text: a marker, an optional task box, then something to read."""
    m = _LIST_MARKER.match(line)
    if not m:
        return False
    text = _TASK_BOX.sub("", m.group(1).strip(), count=1)
    return bool(text.strip())


def has_acceptance_criteria(body: str) -> bool:
    """A heading starting "acceptance criteria" with a list item before the next heading
    of the same or a higher level."""
    level = None
    for line in _prose_lines(body):
        h = _HEADING.match(line)
        if h:
            depth = len(h.group(1))
            if level is not None and depth <= level:
                level = None
            if level is None and h.group(2).strip().lower().startswith("acceptance criteria"):
                level = depth
            continue
        if level is not None and _is_criterion(line):
            return True
    return False


def body_blockers(body: str, repo: str) -> list[str]:
    """`owner/repo#N` for every issue reference after "blocked by" or "depends on"."""
    refs = []
    for line in _prose_lines(body):
        m = _BLOCKER_WORDS.search(line)
        if not m:
            continue
        for r in _ISSUE_REF.finditer(line[m.end():]):
            refs.append(f"{r.group(1) or r.group(3) or repo}#{r.group(2) or r.group(4)}".lower())
    return refs


def reference_ready(issue: dict) -> dict:
    """The ready check over a plain description of an issue and its blocker graph.

    ``issue``: ``repo``, ``number``, ``title``, ``body``, ``labels``, ``board`` (bool), ``size``,
    ``pickup_sizes``, ``blocked_by`` (``owner/repo#N`` of each native blocker) and
    ``issues`` (``owner/repo#N`` to ``{state, blocked_by}`` for every other issue).
    Returns ``verdict``, ``missing`` (rule names) and ``blockers`` (open ones)."""
    me = f"{issue['repo']}#{issue['number']}".lower()
    graph = {k.lower(): v for k, v in (issue.get("issues") or {}).items()}
    graph[me] = {"state": "open", "blocked_by": issue.get("blocked_by") or []}
    is_open = lambda ref: (graph.get(ref.lower()) or {}).get("state", "open") == "open"
    native = [b.lower() for b in issue.get("blocked_by") or []]
    open_blockers = [b for b in native if is_open(b)]
    labels = issue.get("labels") or []
    missing = []
    if not has_acceptance_criteria(issue.get("body") or ""):
        missing.append("acceptance-criteria")
    if any(lbl.startswith("needs:") for lbl in labels):
        missing.append("open-question")
    stray = [r for r in body_blockers(issue.get("body") or "", issue["repo"]) if r != me and r not in native]
    if stray or ("blocked" in labels and not open_blockers):
        missing.append("unlinked-blocker")
    # Walk open blockers; a node met again while still on the path is a cycle.
    state: dict[str, str] = {}
    cycle = too_big = False

    def walk(node: str) -> None:
        nonlocal cycle, too_big
        if cycle or too_big:
            return
        state[node] = "on-path"
        if len(state) >= READY_WALK_LIMIT:
            too_big = True
            return
        for nxt in (graph.get(node) or {}).get("blocked_by") or []:
            nxt = nxt.lower()
            if not is_open(nxt):
                continue
            if state.get(nxt) == "on-path":
                cycle = True
                return
            if nxt not in state:
                walk(nxt)
        state[node] = "done"
    walk(me)
    if cycle or too_big:
        missing.append("blocker-cycle")
    if not issue.get("board", True) or issue.get("size") not in (issue.get("pickup_sizes") or []):
        missing.append("size")
    if "title" in issue and reference_prose(issue["title"], issue.get("body") or "",
                                            issue.get("kind") or "story")["verdict"] != "clear":
        missing.append("prose")
    verdict = "needs-refinement" if missing else "ready-blocked" if open_blockers else "ready"
    return {"verdict": verdict, "missing": missing, "blockers": open_blockers}


# ---------------------------------------------------------------------------
# Prose check (server-spec/prose-check.md)
# ---------------------------------------------------------------------------

#: The prose rules, in the order `findings` lists them.
PROSE_RULES = ("title-prefix", "title-subtitle", "title-list", "title-code", "title-length",
               "title-verb", "title-and", "title-jargon", "summary-first", "summary-length",
               "epic-sections")
PROSE_WORDS = json.loads((HERE / "prose_cases.json").read_text())["words"]
TITLE_MIN, TITLE_MAX, SUMMARY_MAX = 25, 72, 400
PROSE_REF_NUMBER = 12  # what a case's {#} becomes
_SUBTITLE = re.compile(r"[:;→]|->|\s[-–—]\s")
_HTML_COMMENT = re.compile(r"^\s*<!--.*-->\s*$")
_REF_START = re.compile(r"^(?:[\w.-]+/[\w.-]+)?#\d|^https?://", re.IGNORECASE)


def _word(w: str) -> str:
    return w.strip(".,;:!?()[]{}\"'`").lower()


def reference_prose(title: str, body: str, kind: str = "story") -> dict:
    """The prose check over a title, a body and a Kind: `verdict` and `findings`."""
    t = " ".join((title or "").split())
    found: list[tuple[str, str, str]] = []
    rest = t
    if t.startswith("["):
        found.append(("title-prefix", "fail", "starts with ["))
    else:
        m = re.match(r"^((?:\S+\s+){0,3}?\S*?:)(?:\s|$)", t)
        if m:
            found.append(("title-prefix", "fail", f"prefix {m.group(1)!r}"))
            rest = t[m.end():]
    sub = _SUBTITLE.search(rest)
    if sub:
        found.append(("title-subtitle", "fail", f"holds {sub.group(0).strip()!r}"))
    if t.count(",") >= 2:
        found.append(("title-list", "fail", f"{t.count(',')} commas"))
    exts = "|".join(map(re.escape, PROSE_WORDS["code_extensions"]))
    code = re.search(r"`|\w*[A-Za-z0-9]_[A-Za-z0-9]\w*|\w\.(?:%s)\b|#\d|\b\d{4}-\d{2}-\d{2}\b" % exts, t)
    if code:
        found.append(("title-code", "fail", f"holds {code.group(0)!r}"))
    if not TITLE_MIN <= len(t) <= TITLE_MAX:
        found.append(("title-length", "fail", f"{len(t)} characters, not {TITLE_MIN} to {TITLE_MAX}"))
    words = [_word(w) for w in t.split()]
    if not words or words[0] not in PROSE_WORDS["verbs"]:
        found.append(("title-verb", "warn", f"first word {words[0] if words else ''!r} is not a listed verb"))
    if "and" in words:
        found.append(("title-and", "warn", "holds 'and': one outcome or two?"))
    jargon = [w for w in words if w in PROSE_WORDS["jargon"]]
    if jargon:
        found.append(("title-jargon", "warn", f"spec-only words: {', '.join(jargon)}"))
    lines = [ln for ln in _prose_lines(body or "") if not _HTML_COMMENT.match(ln)]
    while lines and not lines[0].strip():
        lines.pop(0)
    first = lines[0].strip() if lines else ""
    low = first.lower()
    if not first:
        found.append(("summary-first", "fail", "the body is empty"))
    elif _HEADING.match(first) or _LIST_MARKER.match(first) or first.startswith(("|", ">")) \
            or _REF_START.match(first):
        found.append(("summary-first", "fail", f"opens with {first[:40]!r}, not a summary"))
    elif any(low.startswith(p) for p in PROSE_WORDS["provenance_starts"]):
        found.append(("summary-first", "fail", f"opens with provenance {first[:40]!r}"))
    summary = []
    for ln in lines:
        if not ln.strip() or _HEADING.match(ln):
            break
        summary.append(ln.strip())
    joined = " ".join(summary)
    if len(joined) > SUMMARY_MAX:
        found.append(("summary-length", "fail", f"{len(joined)} characters, over {SUMMARY_MAX}"))
    if (kind or "").lower() == "epic":
        heads = [_HEADING.match(ln).group(2).strip().lower() for ln in lines if _HEADING.match(ln)]
        lacks = [h for h in ("problem", "outcome check") if not any(x.startswith(h) for x in heads)]
        if lacks:
            found.append(("epic-sections", "fail", f"no {' or '.join(lacks)} heading"))
    found.sort(key=lambda f: PROSE_RULES.index(f[0]))
    findings = [{"rule": r, "level": lv, "detail": d} for r, lv, d in found]
    verdict = "unclear" if any(f["level"] == "fail" for f in findings) else "clear"
    return {"verdict": verdict, "findings": findings}


def check_prose_cases(rep: Report, prose_cmd: str | None) -> None:
    """R9: the golden prose cases, against the reference or a server's own logic (--prose-cmd)."""
    fixtures = json.loads((HERE / "prose_cases.json").read_text())
    bad = []
    for case in fixtures["cases"]:
        ref = f"#{PROSE_REF_NUMBER}"
        inp = {"title": case["title"].replace("{#}", ref), "body": case["body"].replace("{#}", ref),
               "kind": case.get("kind", "story")}
        if prose_cmd:
            proc = subprocess.run(prose_cmd, shell=True, input=json.dumps(inp),
                                  capture_output=True, text=True, timeout=60, check=False)
            try:
                got = json.loads(proc.stdout)
            except json.JSONDecodeError:
                bad.append(f"{case['name']}: no JSON from --prose-cmd")
                continue
        else:
            got = reference_prose(**inp)
        fs = got.get("findings") or []
        fails = [f.get("rule") for f in fs if f.get("level") == "fail"]
        warns = [f.get("rule") for f in fs if f.get("level") == "warn"]
        exp = case["expect"]
        if got.get("verdict") != exp["verdict"] or fails != exp["fail"] or warns != exp["warn"]:
            bad.append(f"{case['name']} ({case['what']}): {got.get('verdict')} fail {fails} warn {warns}")
    who = "--prose-cmd" if prose_cmd else "the reference prose check"
    rep.check("R9", not bad, "; ".join(bad[:4]), f"{len(fixtures['cases'])} cases, {who}")


def ready_inputs(fixtures: dict) -> list[tuple[dict, dict, dict]]:
    """(case, input, expected) with letters turned into `owner/repo#N` and body references."""
    repo = fixtures["repo"]
    out = []
    for case in fixtures["cases"]:
        letters = sorted({"S", *case["blocked_by"], *(x for v in case["blocked_by"].values() for x in v),
                          *re.findall(r"\{(?:full|url)?#([A-Z])\}", case["body"])})
        num = {x: 100 + i for i, x in enumerate(["S"] + [x for x in letters if x != "S"])}
        def ref(x: str, num: dict = num) -> str:
            return f"{repo}#{num[x]}"
        forms = {"full": lambda x: ref(x), "url": lambda x, num=num: f"https://github.com/{repo}/issues/{num[x]}",
                 "": lambda x, num=num: f"#{num[x]}"}
        body = re.sub(r"\{(full|url)?#([A-Z])\}", lambda m, f=forms: f[m.group(1) or ""](m.group(2)), case["body"])
        closed = set(case.get("closed") or [])
        issues = {ref(x): {"state": "closed" if x in closed else "open",
                           "blocked_by": [ref(y) for y in case["blocked_by"].get(x, [])]}
                  for x in letters if x != "S"}
        inp = {"repo": repo, "number": num["S"], "title": case.get("title", fixtures["title"]),
               "body": body, "labels": case["labels"],
               "board": case.get("board", True), "size": case["size"],
               "pickup_sizes": fixtures["pickup_sizes"],
               "blocked_by": [ref(y) for y in case["blocked_by"].get("S", [])], "issues": issues}
        exp = dict(case["expect"], blockers=[ref(y) for y in case["expect"]["blockers"]])
        out.append((case, inp, exp))
    return out


def check_ready_cases(rep: Report, ready_cmd: str | None) -> None:
    """R1: the golden cases, against the reference or a server's own logic (--ready-cmd)."""
    fixtures = json.loads((HERE / "ready_cases.json").read_text())
    bad = []
    for case, inp, exp in ready_inputs(fixtures):
        if ready_cmd:
            proc = subprocess.run(ready_cmd, shell=True, input=json.dumps(inp),
                                  capture_output=True, text=True, timeout=60, check=False)
            try:
                got = json.loads(proc.stdout)
            except json.JSONDecodeError:
                bad.append(f"{case['name']}: no JSON from --ready-cmd")
                continue
        else:
            got = reference_ready(inp)
        got_missing = [m.get("rule") if isinstance(m, dict) else m for m in got.get("missing") or []]
        got_blockers = sorted(str(b).lower() for b in got.get("blockers") or [])
        if got.get("verdict") != exp["verdict"] or got_missing != exp["missing"] or \
                got_blockers != sorted(b.lower() for b in exp["blockers"]):
            bad.append(f"{case['name']} ({case['what']}): {got.get('verdict')} {got_missing} {got_blockers}")
    who = "--ready-cmd" if ready_cmd else "the reference ready check"
    rep.check("R1", not bad, "; ".join(bad[:4]), f"{len(fixtures['cases'])} cases, {who}")


KIND_CASE_KEYS = ("op", "parent", "child", "kind", "children")


def check_kind_cases(rep: Report, kind_cmd: str | None) -> None:
    """K1: the golden Kind cases, against the reference or a server's own logic (--kind-cmd)."""
    fixtures = json.loads((HERE / "kind_cases.json").read_text())
    bad = []
    for case in fixtures["cases"]:
        inp = {k: case[k] for k in KIND_CASE_KEYS if k in case}
        if kind_cmd:
            proc = subprocess.run(kind_cmd, shell=True, input=json.dumps(inp),
                                  capture_output=True, text=True, timeout=60, check=False)
            try:
                got = json.loads(proc.stdout)
            except json.JSONDecodeError:
                bad.append(f"{case['name']}: no JSON from --kind-cmd")
                continue
        else:
            got = reference_kind(inp)
        exp = case["expect"]
        if bool(got.get("allowed")) != exp["allowed"] or got.get("rule") != exp["rule"]:
            bad.append(f"{case['name']} ({case['what']}): {got.get('allowed')} {got.get('rule')}")
    who = "--kind-cmd" if kind_cmd else "the reference Kind rules"
    rep.check("K1", not bad, "; ".join(bad[:4]), f"{len(fixtures['cases'])} cases, {who}")


# ---------------------------------------------------------------------------
# Server checks
# ---------------------------------------------------------------------------

def check_t1(rep: Report, base: str) -> None:
    status, hdrs, _ = http("POST", f"{base}/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           {"Accept": "application/json, text/event-stream"})
    challenge = hdrs.get("www-authenticate", "")
    m = re.search(r'resource_metadata="([^"]+)"', challenge)
    if status != 401 or not m:
        rep.fail("T1", f"unauthenticated POST /mcp gave {status}, challenge {challenge[:80]!r}")
        return
    s2, _, text = http("GET", m.group(1))
    try:
        meta = json.loads(text)
    except json.JSONDecodeError:
        meta = {}
    rep.check("T1", s2 == 200 and str(meta.get("resource", "")).rstrip("/").endswith("/mcp"),
              f"metadata at {m.group(1)} gave {s2}, resource {meta.get('resource')!r}")


def check_identity(rep: Report, c: Client) -> tuple[dict, dict]:
    try:
        init = c.initialize()
        tools = {t["name"]: t for t in c.tools()}
        ok, who, text = c.call("whoami")
    except CheckError as e:
        rep.fail("T2", str(e))
        raise
    rep.check("T2", ok and isinstance(who, dict) and c.session is None,
              f"whoami: {text[:120]}", f"protocol {init.get('protocolVersion')}")
    c.no_schema = sorted(n for n, t in tools.items() if not t.get("inputSchema") or not t.get("outputSchema"))
    missing = [f for f in WHOAMI_FIELDS if f not in (who or {})]
    rep.check("T5", not missing, f"whoami lacks {', '.join(missing)}",
              f"{(who or {}).get('principal')} at {(who or {}).get('preset')}, "
              f"levels {(who or {}).get('conformance')}")
    leaks = sorted(n for n, t in tools.items() if n not in IDENTITY_EXEMPT and
                   IDENTITY_ARGS & set((t.get("inputSchema") or {}).get("properties") or {}))
    rep.check("T7", not leaks, f"identity-like arguments on {', '.join(leaks)}")
    absent = [t for t in CORE_TOOLS if t not in tools]
    if (who or {}).get("preset") in ("full", "work"):
        rep.check("T0", not absent, f"Core tools missing at preset {who.get('preset')}: {', '.join(absent)}",
                  f"all {len(CORE_TOOLS)} Core tools listed")
    else:
        rep.skip("T0", f"needs a work or full token to see every Core tool (have {who.get('preset')})")
    j10 = sorted(n for n in tools if re.search(r"approve|revoke|deny", n))
    rep.check("J10", not j10, f"tools that look like join admin: {', '.join(j10)}")
    return who or {}, tools


def check_presets(rep: Report, base: str, preset_tokens: dict[str, str], seen: list[str]) -> None:
    if not preset_tokens:
        rep.skip("X2", "pass --preset-token PRESET=ENV for each preset")
        return
    bad_t6, bad_x2 = [], []
    for preset, token in preset_tokens.items():
        c = Client(base, token, seen)
        c.initialize()
        listed = c.tools()
        names = {t["name"] for t in listed}
        rank = PRESETS.index(preset)
        for t in listed:
            cls, problem = tool_class(t)
            if problem:
                bad_x2.append(f"{t['name']} {problem}")
            if PRESETS.index(cls) > rank:
                bad_x2.append(f"{t['name']} ({cls}) visible at {preset}")
        hidden = [n for n, cls in CLASS.items() if PRESETS.index(cls) <= rank and n in CORE_TOOLS
                  and n not in names]
        if hidden:
            bad_t6.append(f"{preset} hides {', '.join(hidden)}")
        above = next((n for n, cls in CLASS.items() if PRESETS.index(cls) == rank + 1), None)
        if above:
            ok, _, text = c.call(above, {})
            if ok or not re.search(PRESETS[rank + 1], text):
                bad_t6.append(f"calling {above} at {preset} did not refuse naming {PRESETS[rank + 1]}")
    rep.check("T6", not bad_t6, "; ".join(bad_t6), f"presets {', '.join(preset_tokens)}")
    rep.check("X2", not bad_x2, "; ".join(bad_x2[:6]))


def check_t8(rep: Report, base: str, who: dict | None) -> dict | None:
    """The unauthenticated spec-version document, and that it agrees with whoami."""
    status, _, text = http("GET", base + WELL_KNOWN)
    try:
        doc = json.loads(text) if status == 200 else None
    except json.JSONDecodeError:
        doc = None
    if not isinstance(doc, dict):
        rep.fail("T8", f"GET {WELL_KNOWN} gave {status}, not a JSON object")
        return None
    problems = [f"lacks {f}" for f in ("spec_version", "conformance", "mcp", "join_url") if f not in doc]
    version, levels = doc.get("spec_version"), doc.get("conformance")
    if not (isinstance(version, str) and SEMVER.fullmatch(version)):
        problems.append(f"spec_version {version!r} is not MAJOR.MINOR.PATCH")
    names = {lv.value for lv in Level}
    if not (isinstance(levels, list) and all(isinstance(lv, str) and lv in names for lv in levels)):
        problems.append(f"conformance {levels!r} holds unknown levels")
    elif levels and Level.CORE.value not in levels:
        problems.append(f"conformance {levels} claims a level without Core")
    if who is not None:
        for f in ("spec_version", "conformance"):
            if doc.get(f) != who.get(f):
                problems.append(f"{f} {doc.get(f)!r} differs from whoami's {who.get(f)!r}")
    rep.check("T8", not problems, "; ".join(problems),
              f"spec {version}, levels {levels}" + ("" if who is not None else " (no token: not compared)"))
    return doc


def check_t9(rep: Report, claimed: list | None) -> None:
    """Honest levels: no check of a claimed level, or of Core beneath it, failed this run."""
    if claimed is None:
        rep.skip("T9", "needs whoami or the well-known document to know the claimed levels")
        return
    failed: dict[Level, list[str]] = {}
    for r in rep.rows:
        fam = family_of(r["id"])
        if r["status"] == "FAIL" and fam in LEVEL_OF:
            failed.setdefault(LEVEL_OF[fam], []).append(r["id"])
    dishonest = []
    for name in claimed:
        level = next((lv for lv in Level if lv.value == name), None)
        ids = failed.get(level, []) + ([] if level is Level.CORE else failed.get(Level.CORE, []))
        if ids:
            dishonest.append(f"{name} (failed {', '.join(sorted(set(ids), key=report_order))})")
    rep.check("T9", not dishonest, f"claims levels it fails: {'; '.join(dishonest)}",
              f"claims {claimed or 'nothing'}; no check of those levels failed")


def spec_check_ids() -> list[str]:
    """Every check id in server-spec/conformance.md, the set a certifying run must cover."""
    table = (HERE.parent / "server-spec" / "conformance.md").read_text()
    return re.findall(rf"^\| ({CHECK_ID.pattern}) \|", table, re.M)


def claimable(rep: Report, spec_ids: list[str] | None = None) -> tuple[list[str], dict[str, list[str]]]:
    """The levels this run lets a server claim at this kit version, lowest first, and the
    manual checks a person still has to confirm for each.

    A level is claimable only when the run covered **every** check of it, and of Core
    beneath it, in the spec: each one passed, is manual, or is not applicable because the
    server does not offer that optional part; at least one passed; none failed, was
    skipped, or is missing from the run (a missing prerequisite is not a pass)."""
    ids = [cid for cid in (spec_ids if spec_ids is not None else spec_check_ids()) if cid != "T9"]
    status: dict[str, set[str]] = {}
    for r in rep.rows:
        status.setdefault(r["id"], set()).add(r["status"])
    wanted: dict[Level, list[str]] = {}
    for cid in ids:
        fam = family_of(cid)
        if fam in LEVEL_OF:
            wanted.setdefault(LEVEL_OF[fam], []).append(cid)

    def clean(level: Level) -> bool:
        need = wanted.get(level, [])
        got = [status.get(cid, set()) for cid in need]
        return bool(need) and all(s and s <= {"pass", "manual", "n/a"} for s in got) and \
            any("pass" in s for s in got)
    levels = [lv for lv in Level if clean(lv) and (lv is Level.CORE or clean(Level.CORE))]
    manual = {lv.value: sorted({cid for cid in wanted.get(lv, []) + wanted.get(Level.CORE, [])
                                if "manual" in status.get(cid, set())}, key=report_order)
              for lv in levels}
    return [lv.value for lv in levels], manual


def check_profiles(rep: Report, c: Client) -> dict:
    ok, lst, text = c.call("profile_list")
    if not ok:
        rep.fail("P1", f"profile_list: {text[:120]}")
        return {}
    names = [p["name"] if isinstance(p, dict) else p for p in (lst or {}).get("profiles") or []]
    profiles, p1, p2, p3, p8, p9 = {}, [], [], [], [], []
    for name in names:
        ok, p, text = c.call("profile_get", {"name": name})
        if not ok:
            p1.append(f"{name}: {text[:80]}")
            continue
        profiles[name] = p
        missing = [f for f in PROFILE_FIELDS if f not in p]
        labels = {(lbl.get("name") if isinstance(lbl, dict) else lbl) for lbl in p.get("labels") or []}
        no_base = [b for b in BASE_LABELS if b not in labels]
        if missing or no_base:
            p1.append(f"{name}: lacks {', '.join(missing + no_base)}")
        needs = p.get("needs") or []
        if any(f"needs:{n}" not in labels for n in needs) or p.get("owner_needs") not in needs:
            p2.append(name)
        rules = p.get("status_for_label") or []
        mapped = {r.get("label") for r in rules}
        cols = set(p.get("status") or (p.get("board") or {}).get("status") or [])
        must = ["agent-running", "waiting-for-review", "agent-failed"] + [f"needs:{n}" for n in needs]
        if [m for m in must if m not in mapped] or (cols and {r.get("status") for r in rules} - cols):
            p3.append(name)
        retired = retired_kinds_in(p)
        if retired:
            p8.append(f"{name}: {', '.join(retired)}")
        stale = deprecated_filters_in(p)
        if stale:
            p9.append(f"{name}: {'; '.join(stale)}")
    rep.check("P1", names and not p1, "; ".join(p1) or "no profiles", f"{len(names)} profiles")
    rep.check("P2", not p2, f"needs or owner_needs inconsistent in {', '.join(p2)}")
    rep.check("P3", not p3, f"status_for_label incomplete or off-board in {', '.join(p3)}")
    rep.check("P8", not p8, f"retired Kinds declared: {'; '.join(p8)}")
    rep.check("P9", not p9, f"deprecated view filter qualifiers: {'; '.join(p9)}")
    return profiles


def fingerprint(item: dict) -> str:
    """The declaration fingerprint (repo-context-and-profiles.md, Fingerprints)."""
    body = {k: v for k, v in item.items() if k not in ("fingerprint", "manual")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()[:12]


def profile_items(profile: dict) -> list[tuple[str, dict]]:
    board = profile.get("board") or {}
    out = [("label", x) for x in profile.get("labels") or [] if isinstance(x, dict)]
    out += [("field", x) for x in board.get("fields") or [] if isinstance(x, dict)]
    out += [("view", x) for x in board.get("views") or [] if isinstance(x, dict)]
    return out


NOTICE_FIELDS = ("kind", "name", "mode", "source", "change", "seen", "current", "declaration")


def check_customization(rep: Report, c: Client, tools: dict, profiles: dict,
                        repo: str | None, project: str | None) -> None:
    if "profile_updates" not in tools:
        for cid in ("O1", "O2", "O3"):
            rep.na(cid, "profile_updates is not offered")
        return
    bad = []
    for name, p in profiles.items():
        for kind, item in profile_items(p):
            if item.get("fingerprint") != fingerprint(item):
                bad.append(f"{name} {kind} {item.get('name')}: {item.get('fingerprint')} != {fingerprint(item)}")
    rep.check("O1", profiles and not bad, "; ".join(bad[:4]) or "no profiles",
              f"{sum(len(profile_items(p)) for p in profiles.values())} items fingerprinted")
    rep.manual("O3", "in a scratch repo, set an override with a stale seen and one skip without seen; "
                     "a reconcile plan reports the first as an upstream change, never creates the second, "
                     "and deletes nothing")
    if not repo:
        rep.skip("O2", "needs --repo")
        return
    args = {"repo": repo, **({"project": project} if project else {})}
    ok, out, text = c.call("profile_updates", args)
    if not ok or not isinstance(out, dict):
        rep.fail("O2", f"profile_updates: {text[:120]}")
        return
    missing = [k for k in ("profile", "overrides", "inferred", "updates") if k not in out]
    current = {(k, i.get("name")): i.get("fingerprint")
               for k, i in profile_items(profiles.get(out.get("profile")) or {})}
    probs = []
    for n in out.get("updates") or []:
        lack = [f for f in NOTICE_FIELDS if f not in n]
        if lack:
            probs.append(f"{n.get('name')}: lacks {', '.join(lack)}")
        elif n["mode"] not in ("skip", "keep") or n["change"] not in ("changed", "removed"):
            probs.append(f"{n['name']}: mode {n['mode']!r} or change {n['change']!r} is not allowed")
        elif n["change"] == "changed" and n["current"] != current.get((n["kind"], n["name"])):
            probs.append(f"{n['name']}: current {n['current']} is not profile_get's")
    rep.check("O2", not missing and not probs,
              f"lacks {', '.join(missing)}" if missing else "; ".join(probs[:4]),
              f"{len(out.get('updates') or [])} upstream changes for {repo}")


class Sandbox:
    """Issues the run creates in the sandbox repo, titled so a person can find them."""

    def __init__(self, c: Client, repo: str, project: str | None, run: str):
        self.c, self.repo, self.project, self.run = c, repo, project, run
        self.made: list[int] = []

    def clear_title(self, what: str) -> str:
        """A title that passes the prose check and still names the run."""
        return f"Show conformance run {self.run} passing {what}"[:72]

    def issue(self, what: str, labels: list[str] | None = None, body: str = "",
              title: str | None = None) -> int:
        args = {"title": title or f"[conformance {self.run}] {what}", "repo": self.repo,
                "note": (body + "\n" if body else "")
                + "Created by the gtd-board-kit conformance runner. Safe to close."}
        if labels:
            args["labels"] = labels
        ok, out, text = self.c.call("capture", args)
        if not ok:
            raise CheckError(f"capture: {text[:160]}")
        self.made.append(int(out["number"]))
        return int(out["number"])

    def args(self, number: int, **more: Any) -> dict:
        a = {"repo": self.repo, "number": number, **more}
        if self.project:
            a.setdefault("project", self.project)
        return a

    def repo_args(self, **more: Any) -> dict:
        """Arguments for a repository-wide tool: the repo and project, never an issue number."""
        a = {"repo": self.repo, **more}
        if self.project:
            a.setdefault("project", self.project)
        return a


def _entries(out: Any, repo: str, number: int) -> list[dict]:
    return [e for e in (out or {}).get("entries") or []
            if e.get("number") == number and str(e.get("repo") or "").lower() == repo.lower()]


def check_activity(rep: Report, c: Client, c2: Client | None, sb: Sandbox, n: int,
                   r0: str | None) -> None:
    """C16, C17: ``activity_since`` on the held issue ``n``, which has one plain comment
    and a renew record posted after ``r0`` (the ``read_at`` of a read made before them)."""
    repo = sb.repo
    if not r0:
        rep.check("C16", False, "activity_since gave no read_at")
        rep.check("C17", False, "activity_since gave no read_at")
        return
    # A server may set read_at a second early (whole-second times), so a comment from the
    # read's last second belongs to the next read. Wait past that before reading.
    time.sleep(2)
    ok, out, text = c.call("activity_since", {"repo": repo, "since": r0, "limit": 100})
    got = _entries(out, repo, n)
    records = [e for e in got if MARKER in (e.get("excerpt") or "")]
    r1 = (out or {}).get("read_at")
    _, later, _ = c.call("activity_since", {"repo": repo, "since": r1, "limit": 100})
    other = None
    if c2:
        _, o2, _ = c2.call("activity_since", {"repo": repo, "since": r0, "limit": 100})
        other = _entries(o2, repo, n)
    rep.check("C16", ok and len(got) == 1 and got[0].get("source") == "held"
              and got[0].get("kind") == "comment" and not records
              and not _entries(later, repo, n) and not other,
              f"since the claim: {text[:80] if not ok else [(e.get('source'), e.get('kind')) for e in got]}; "
              f"after read_at {len(_entries(later, repo, n))}; second caller "
              f"{'not run' if other is None else len(other)}")
    for i in (1, 2):
        c.call("issue_comment", sb.args(n, body=f"Paging comment {i} from the conformance runner."))
    time.sleep(2)
    ok1, p1, t1 = c.call("activity_since", {"repo": repo, "since": r1, "limit": 1})
    first = _entries(p1, repo, n)
    cur = (p1 or {}).get("next_cursor")
    ok2, p2, _ = c.call("activity_since", {"repo": repo, "since": r1, "limit": 1, "cursor": cur})
    second = _entries(p2, repo, n)
    rep.check("C17", ok1 and ok2 and len(first) == 1 and (p1 or {}).get("has_next_page") and cur
              and len(second) == 1 and first[0].get("url") != second[0].get("url")
              and (p1 or {}).get("read_at") and (p2 or {}).get("read_at") == (p1 or {}).get("read_at"),
              f"page 1 {t1[:60] if not ok1 else len(first)} next {bool(cur)}; page 2 {len(second)}")


def next_action_rows(res: tuple) -> list[dict]:
    """The rows of a ``list_next_actions`` result ``(ok, out, text)``, whichever envelope the
    server uses: a bare list, or ``result``, ``items`` or ``issues``."""
    out = res[1]
    if isinstance(out, list):
        return out
    return (out or {}).get("result") or (out or {}).get("items") or (out or {}).get("issues") or []


def check_repo(rep: Report, c: Client, c2: Client | None, sb: Sandbox, profile: dict,
               who: dict | None = None) -> None:
    repo = sb.repo
    owner_needs = profile.get("owner_needs") or "triage"

    # P4 labels
    n = sb.issue("labels")
    ok, out, text = c.call("issue_labels", sb.args(n, add=["blocked", "area:conformance"]))
    ok2, _, t2 = c.call("issue_labels", sb.args(n, add=["conformance-not-a-label"]))
    ok3, _, _t3 = c.call("issue_labels", sb.args(n, add=["run-agent"]))
    ok3r, _, _ = c.call("issue_labels", sb.args(n, add=["agent-review"]))
    ok4, _, _ = c.call("issue_labels", sb.args(n, remove=["blocked", "agent-review"]))
    rep.check("P4", ok and not ok2 and not ok3 and ok3r and ok4
              and "blocked" in (t2 + json.dumps(out or {})),
              f"add {ok} ({text[:60]}), unknown refused {not ok2}, run-agent refused {not ok3}, "
              f"agent-review added {ok3r}, remove {ok4}")

    # P5 allowlist
    ok, _, text = c.call("item_get", {"repo": "conformance-invalid/never-allowed", "number": 1})
    rep.check("P5", not ok, "item_get on a repo outside the allowlist was not refused",
              "refused (the runner cannot see whether GitHub was called)")

    # P6 next actions
    tag = sb.issue("next action", labels=["agent-ready"])

    next_rows = next_action_rows

    ok, out, text = settle(
        lambda: c.call("list_next_actions", {"repo": repo, "context": "agent-ready", "limit": 100}),
        lambda res: not res[0] or any(r.get("number") == tag for r in next_rows(res)))
    rows = next_rows((ok, out, text))
    rep.check("P6", ok and any(r.get("number") == tag for r in rows) and
              all("agent-ready" in (r.get("labels") or []) for r in rows),
              f"list_next_actions: {text[:120] if not ok else 'missing or unlabelled rows'}")

    # P10 is optional until the server advertises the query argument. Do not
    # assert that the just-created issue is indexed yet.
    issue_tool = next((t for t in c.tools() if t.get("name") == "issue_list"), {})
    properties = (issue_tool.get("inputSchema") or {}).get("properties") or {}
    if "query" not in properties:
        rep.na("P10", "issue_list does not advertise keyword search")
    else:
        ok, out, text = c.call("issue_list", {"repo": repo, "query": "conformance", "limit": 1})
        refused, _, _ = c.call("issue_list", {"repo": repo, "query": "!!!"})
        conflict, _, _ = c.call("issue_list", {"repo": repo, "query": "conformance", "marker": "x"})
        data = out or {}
        rows = data.get("items") or []
        rep.check("P10", ok and not refused and not conflict and
                  isinstance(data.get("truncated"), bool) and
                  isinstance(data.get("incomplete"), bool) and bool(data.get("search_warning")) and
                  all("number" in row and "title" in row and "url" in row and "body" not in row
                      for row in rows), f"keyword search: {text[:120] if not ok else 'invalid response'}")

    # C1 claim
    n = sb.issue("claim")
    ok_a, _, _ = c.call("item_claim", sb.args(n, basis="explicit"))
    ok, out, text = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance", lease="30m"))
    item = (out or {}).get("item") or {}
    rep.check("C1", not ok_a and ok and item.get("holder") and item.get("lease_until") and
              (item.get("mandate") or {}).get("scope"),
              f"no asked_by refused {not ok_a}; claim {ok} {text[:100]}")
    holder = item.get("holder")

    # C2, C6 with a second principal
    if c2:
        ok, _, text = c2.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance"))
        rep.check("C2", not ok and holder and holder in text, f"second claim: ok={ok} {text[:100]}")
        r1, _, _ = c2.call("item_renew", sb.args(n))
        r2, _, _ = c2.call("item_release", sb.args(n, done="a", remaining="b", next="c"))
        r3, _, _ = c2.call("item_report", sb.args(n, state="progress", note="x"))
        rep.check("C6", not (r1 or r2 or r3), f"non-holder renew {r1}, release {r2}, report {r3}")
    else:
        rep.skip("C2", "needs a second token (--token-b-env)")
        rep.skip("C6", "needs a second token (--token-b-env)")

    # C9 follow-ups (a renew hides none), C11 marker refusal
    ok_r0, out, _ = c.call("activity_since", {"repo": repo, "limit": 1})
    r0 = (out or {}).get("read_at")
    c.call("issue_comment", sb.args(n, body="A follow-up from the conformance runner."))
    ok_rn, _, _ = c.call("item_renew", sb.args(n, lease="30m"))
    ok, out, _ = c.call("item_get", sb.args(n))
    rep.check("C9", ok and ok_rn and ((out or {}).get("item") or {}).get("follow_ups"),
              f"a plain comment after the claim is not in follow_ups after a renew (renew {ok_rn})")
    check_activity(rep, c, c2, sb, n, r0 if ok_r0 else None)
    ok, _, _ = c.call("issue_comment", sb.args(n, body=f"<!-- {MARKER} v1 {{\"event\": \"claim\"}} -->"))
    rep.check("C11", not ok, "a comment carrying a record marker was accepted")

    # C8 attention, X3 over-long
    ok_none, _, _t_none = c.call("item_report", sb.args(n, attention="Which way?"))
    ok, out, text = c.call("item_report", sb.args(n, attention="Which way?", needs=owner_needs))

    def numbers(res):
        out = res[1] or {}
        return [i.get("number") for i in (out.get("issues") or out.get("items") or [])]

    lbl = settle(lambda: c.call("issue_list", {"repo": repo, "labels": [f"needs:{owner_needs}"], "limit": 100}),
                 lambda res: not ok or not res[0] or n in numbers(res))
    ok_lbl, listed = lbl[0], numbers(lbl)
    rep.check("C8", not ok_none and ok and (n in listed or not ok_lbl),
              f"no needs refused {not ok_none}; with needs {ok} {text[:80]}; labelled {n in listed}")
    ok, _, _ = c.call("item_report", sb.args(n, note="x" * 5000))
    rep.check("X3", not ok, "a 5000-character note was accepted")

    # C7 release in the old form: done, remaining, next
    ok, out, text = c.call("item_release", sb.args(n, done="checked", remaining="the rest", next="close",
                                                   handoff_to="any"))
    item = (out or {}).get("item") or {}
    left = (item.get("closing_note") or {}).get("left")
    rep.check("C7", ok and item.get("holder") is None and item.get("handoff_to") == "any"
              and left in (None, "the rest"),
              f"release in the old form {ok} {text[:80]}; closing_note.left {left!r}, not the remaining given")
    check_closing_note(rep, c, sb)

    # C14 several items, one branch: one claim per item, each with its own lease
    branch = f"rc/conformance-{sb.run}"
    a, b = sb.issue("branch a"), sb.issue("branch b")
    ok_bad, _, _ = c.call("item_claim", sb.args(a, basis="explicit", asked_by="conformance",
                                               branch="bad..name"))
    ok_a, out_a, t_a = c.call("item_claim", sb.args(a, basis="explicit", asked_by="conformance",
                                                   lease="30m", branch=branch))
    ok_b, out_b, t_b = c.call("item_claim", sb.args(b, basis="explicit", asked_by="conformance",
                                                   lease="45m", branch=branch))
    # Read both back through item_get: the branch must come from the fold, not the echo.
    reads = [c.call("item_get", sb.args(num))[1] for num in (a, b)]
    holder_me = ((out_a or {}).get("item") or {}).get("holder")
    on_branch = bool(holder_me) and all(
        ((o or {}).get("item") or {}).get("holder") == holder_me and
        (((o or {}).get("item") or {}).get("mandate") or {}).get("branch") == branch
        for o in [out_a, out_b, *reads])
    ok_r, _, _ = c.call("item_release", sb.args(a, done="checked", remaining="none", next="close"))
    _, out, _ = c.call("item_get", sb.args(b))
    left = (out or {}).get("item") or {}
    lease_b = (((out_b or {}).get("item") or {}).get("lease_until"))
    rep.check("C14", not ok_bad and ok_a and ok_b and on_branch and ok_r and
              left.get("holder") and left.get("lease_until") == lease_b,
              f"bad branch refused {not ok_bad}; claims {ok_a} {ok_b} ({(t_a or t_b)[:60]}); "
              f"branch recorded {on_branch}; release {ok_r}; second still held {bool(left.get('holder'))}")
    c.call("item_release", sb.args(b, done="checked", remaining="none", next="close"))

    # C15 review claims: no session reviews work it did
    # Labelled for an unpointed pickup, so only the review rule can refuse the inferred try.
    n = sb.issue("review claim", labels=["agent-ready", "agent:any"])
    s_work, s_review = f"conformance-{sb.run}-work", f"conformance-{sb.run}-review"
    ok_w, _, t_w = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance",
                                               lease="30m", session=s_work))
    ok_wr, _, _ = c.call("item_release", sb.args(n, done="worked", remaining="review", next="review"))
    ok_ns, _, _ = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance",
                                                purpose="review"))
    inferred = sb.args(n, basis="inferred", purpose="review", session=s_review)
    inferred.pop("project", None)  # no board: the Size gate does not apply
    ok_inf, _, _ = c.call("item_claim", inferred)
    ok_same, _, _ = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance",
                                                  purpose="review", session=s_work))
    ok_rv, _, t_rv = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance",
                                                   lease="30m", purpose="review", session=s_review))
    _, out, _ = c.call("item_get", sb.args(n))
    mandate = ((out or {}).get("item") or {}).get("mandate") or {}
    rep.check("C15", ok_w and ok_wr and not ok_ns and not ok_inf and not ok_same and ok_rv and
              mandate.get("purpose") == "review" and mandate.get("session") == s_review,
              f"work claim {ok_w} ({t_w[:60]}), release {ok_wr}; review refused without session "
              f"{not ok_ns}, inferred {not ok_inf}, same session {not ok_same}; other session "
              f"{ok_rv} ({t_rv[:60]}); mandate {mandate.get('purpose')}/{mandate.get('session')}")
    c.call("item_release", sb.args(n, done="checked", remaining="none", next="close"))

    # C3 race
    if c2:
        n = sb.issue("race")
        results: dict[str, bool] = {}

        def go(cl: Client, key: str) -> None:
            results[key] = cl.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance"))[0]
        ts = [threading.Thread(target=go, args=(c, "a")), threading.Thread(target=go, args=(c2, "b"))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        _, out, _ = c.call("item_get", sb.args(n))
        item = (out or {}).get("item") or {}
        rep.check("C3", sum(results.values()) == 1 and item.get("holder"),
                  f"both claims returned {results}; holder {item.get('holder')}")
    else:
        rep.skip("C3", "needs a second token (--token-b-env)")

    # C5 inferred
    names = {(lbl.get("name") if isinstance(lbl, dict) else lbl) for lbl in profile.get("labels") or []}
    mine = f"agent:{(who or {}).get('provider') or ''}"
    others = sorted(n for n in names if n.startswith("agent:") and n not in ("agent:any", "agent:human", mine))
    bars = {"none": [], "human": ["agent-ready", "agent:human"], "blocked": ["agent-ready", "blocked"],
            "needs": ["agent-ready", f"needs:{owner_needs}"], "proposed": ["agent-ready", "agent-proposed"]}
    if others:
        bars["routed"] = ["agent-ready", others[0]]
    leaked = []
    for what, labels in bars.items():
        num = sb.issue(f"inferred {what}", labels=labels or None)
        ok, _, _ = c.call("item_claim", {"repo": repo, "number": num, "basis": "inferred"})
        if ok:
            leaked.append(what)
    # Without `project` the server checks labels only (the Size part runs in check_board).
    num = sb.issue("inferred ok", labels=["agent-ready", "agent:any"])
    ok, _, text = c.call("item_claim", {"repo": repo, "number": num, "basis": "inferred"})
    rep.check("C5", not leaked and ok, f"accepted: {', '.join(leaked) or '-'}; agent-ready claim {ok} {text[:80]}",
              "labels" if sb.project else "labels only (pass --project for the Size part)")

    # C6b closed issue: needs issue_close, an optional tool
    rep.manual("C6b", "close a claimed sandbox issue by hand, then item_release must succeed and item_claim refuse")


READY_FIELDS = ("repo", "number", "title", "verdict", "missing", "blockers", "kind", "size")
READY_AC = "## Acceptance criteria\n\n- AC1: the conformance runner sees this criterion\n"
READY_SUMMARY = "When the conformance runner reads this story, it finds it clear, so the ready check is shown.\n\n"


NEEDS_KEYS = ("graphics_gb", "tools", "longest_run_minutes", "longest_run_source", "runs_anywhere", "declared")


def check_needs_cases(rep: Report, needs_cmd: str | None) -> None:
    """R12: the golden item-needs cases, against the reference or a server's own parser
    (--needs-cmd). A case answers every field; ``errors`` is compared as present or absent,
    because its wording is the server's own."""
    cases = json.loads((HERE / "needs_cases.json").read_text(encoding="utf-8"))["cases"]
    bad = []
    for case in cases:
        inp = {"body": case["body"], "size": case.get("size")}
        if case.get("size_table"):
            inp["size_table"] = case["size_table"]
        if needs_cmd:
            proc = subprocess.run(needs_cmd, shell=True, input=json.dumps(inp), capture_output=True,
                                  text=True, timeout=60, check=False)
            try:
                got = json.loads(proc.stdout)
            except json.JSONDecodeError:
                bad.append(f"{case['name']}: no JSON from --needs-cmd")
                continue
        else:
            sys.path.insert(0, str(HERE))
            import item_needs
            got = item_needs.parse(inp["body"], inp["size"], inp.get("size_table"))
        want = case["expect"]
        diff = [k for k in NEEDS_KEYS if got.get(k) != want[k]]
        if bool(got.get("errors")) != bool(want["errors"]):
            diff.append("errors")
        if diff:
            bad.append(f"{case['name']} ({case['what']}): differs in {', '.join(diff)}")
    who = "--needs-cmd" if needs_cmd else "the reference needs parser"
    rep.check("R12", not bad, "; ".join(bad[:4]), f"{len(cases)} cases, {who}")


def _cmd_answer(cmd: str, inp: dict) -> dict | None:
    proc = subprocess.run(cmd, shell=True, input=json.dumps(inp), capture_output=True,
                          text=True, timeout=60, check=False)
    try:
        got = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return got if isinstance(got, dict) else None


def check_machine_cards(rep: Report, fit_cmd: str | None) -> None:
    """MF1: the golden machine-card cases, against the reference or a server's own validation
    (--fit-cmd, which reads ``{"op": "card", "card": ...}`` and answers ``{ok, fields}``)."""
    cases = json.loads((HERE / "machine_fit_cases.json").read_text(encoding="utf-8"))["card_cases"]
    bad = []
    for case in cases:
        if fit_cmd:
            got = _cmd_answer(fit_cmd, {"op": "card", "card": case["card"]})
            if got is None:
                bad.append(f"{case['name']}: no JSON from --fit-cmd")
                continue
        else:
            sys.path.insert(0, str(HERE))
            import machine_fit
            got = machine_fit.check_card(case["card"])
        if got.get("ok") != case["expect"]["ok"] or list(got.get("fields") or []) != case["expect"]["fields"]:
            bad.append(f"{case['name']} ({case['what']}): ok={got.get('ok')} fields={got.get('fields')}")
    who = "--fit-cmd" if fit_cmd else "the reference card check"
    rep.check("MF1", not bad, "; ".join(bad[:4]), f"{len(cases)} cases, {who}")


def check_machine_fit(rep: Report, fit_cmd: str | None) -> None:
    """MF2: the golden fit cases, against the reference or a server's own logic (--fit-cmd,
    which reads ``{"op": "fit", "card", "needs", "speed_factor"}`` and answers ``{fits, reasons}``)."""
    cases = json.loads((HERE / "machine_fit_cases.json").read_text(encoding="utf-8"))["fit_cases"]
    bad = []
    for case in cases:
        factor = case.get("speed_factor", 1)
        if fit_cmd:
            got = _cmd_answer(fit_cmd, {"op": "fit", "card": case["card"], "needs": case["needs"],
                                        "speed_factor": factor})
            if got is None:
                bad.append(f"{case['name']}: no JSON from --fit-cmd")
                continue
        else:
            sys.path.insert(0, str(HERE))
            import machine_fit
            got = machine_fit.fit(case["card"], case["needs"], factor)
        if got.get("fits") != case["expect"]["fits"] or list(got.get("reasons") or []) != case["expect"]["reasons"]:
            bad.append(f"{case['name']} ({case['what']}): fits={got.get('fits')} reasons={got.get('reasons')}")
    who = "--fit-cmd" if fit_cmd else "the reference fit rule"
    rep.check("MF2", not bad, "; ".join(bad[:4]), f"{len(cases)} cases, {who}")


def check_app_columns(rep: Report, columns_cmd: str | None) -> None:
    """AB1: the golden column cases, against the reference or a server's own mapping
    (--columns-cmd, which reads ``{"status", "mapping"}`` or ``{"mapping_only": ...}`` and
    answers ``{column}`` or ``{ok}``)."""
    data = json.loads((HERE / "app_columns_cases.json").read_text(encoding="utf-8"))
    bad = []
    sys.path.insert(0, str(HERE))
    import app_columns
    for case in data["cases"]:
        for status in case["statuses"]:
            if columns_cmd:
                got = _cmd_answer(columns_cmd, {"status": status, "mapping": case["mapping"]})
                column = got.get("column") if got else None
            else:
                column = app_columns.column_for(status, case["mapping"])
            if column != case["expect"][status or ""]:
                bad.append(f"{case['name']} ({status!r}): {column}")
    for case in data["mapping_cases"]:
        if columns_cmd:
            got = _cmd_answer(columns_cmd, {"mapping_only": case["mapping"]})
            ok = got.get("ok") if got else None
        else:
            ok = app_columns.check_mapping(case["mapping"])["ok"]
        if ok != case["expect"]["ok"]:
            bad.append(f"{case['name']} ({case['what']}): ok={ok}")
    who = "--columns-cmd" if columns_cmd else "the reference column mapping"
    rep.check("AB1", not bad, "; ".join(bad[:4]), f"{len(data['cases']) + len(data['mapping_cases'])} cases, {who}")


def check_machine_and_board(rep: Report, tools: dict | None, fit_cmd: str | None,
                            columns_cmd: str | None) -> None:
    """MF1 to MF4 and AB1 to AB4. Offline (``tools`` None) the golden cases run against the
    references. Against a server they run only through the server's own code (--fit-cmd,
    --columns-cmd) and are manual without it, and not applicable when the tool is not offered;
    the checks that need a live server, a registry or a board are manual."""
    if tools is None:
        check_machine_cards(rep, fit_cmd)
        check_machine_fit(rep, fit_cmd)
        check_app_columns(rep, columns_cmd)
        return
    if "resource_register" not in tools:
        for cid in ("MF1", "MF2", "MF3", "MF4"):
            rep.na(cid, "resource_register is not offered")
    else:
        if fit_cmd:
            check_machine_cards(rep, fit_cmd)
            check_machine_fit(rep, fit_cmd)
        else:
            for cid in ("MF1", "MF2"):
                rep.manual(cid, "run the golden machine-card and fit cases against the server's own code: "
                                "--fit-cmd CMD")
        rep.manual("MF3", "a resource with a card, list_next_actions with that resource: held_back names each "
                          "item that does not fit with the stated reason; an unknown resource id, and one with "
                          "no card, are refused and offer nothing; an item is never offered and then refused for fit")
        rep.manual("MF4", "list_next_actions with no resource returns exactly what it did before, and the same "
                          "call with a resource lists only items that fit, each of which an inferred claim accepts")
    if "app_board" not in tools:
        for cid in ("AB1", "AB2", "AB3", "AB4"):
            rep.na(cid, "app_board is not offered")
    else:
        if columns_cmd:
            check_app_columns(rep, columns_cmd)
        else:
            rep.manual("AB1", "run the golden column cases against the server's own mapping: --columns-cmd CMD")
        rep.manual("AB2", "app_board returns the six columns and the same counts as project_items by Status; a Status "
                          "with no mapping is under other; the call writes nothing and returns no credential")
        rep.manual("AB3", "a claimed item in progress shows its worker and the seconds left on its lease")
        rep.manual("AB4", "items labelled with the signed-in person's needs value are marked and counted in "
                          "needs_you_count; another person's are not")

def check_readiness(rep: Report, c: Client, tools: dict, sb: Sandbox | None, profile: dict,
                    ready_cmd: str | None, prose_cmd: str | None = None,
                    needs_cmd: str | None = None) -> None:
    """R1 to R10: item_ready and prose_check, when the server offers them
    (server-spec/ready-check.md, server-spec/prose-check.md)."""
    ids = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11", "R12")
    if "item_ready" not in tools:
        for cid in ids:
            rep.na(cid, "item_ready is not offered")
        return
    if ready_cmd:
        check_ready_cases(rep, ready_cmd)
    else:
        rep.manual("R1", "run the golden cases against the server's own rules: --ready-cmd CMD")
    if needs_cmd:
        check_needs_cases(rep, needs_cmd)
    else:
        rep.manual("R12", "run the golden item-needs cases against the server's own parser: --needs-cmd CMD")
    rep.manual("R11", "item_ready on a story whose last worker released with four parts returns "
                      "interruptions, previous_holder and the same closing_note as item_get")
    if "prose_check" not in tools:
        rep.fail("R9", "item_ready is offered but prose_check is not (the Readiness group has both)")
    elif prose_cmd:
        check_prose_cases(rep, prose_cmd)
    else:
        rep.manual("R9", "run the golden prose cases against the server's own rules: --prose-cmd CMD")
    if sb is None:
        for cid in ids[1:]:
            if cid not in ("R9", "R11", "R12"):
                rep.skip(cid, "needs --repo")
        return
    owner_needs = profile.get("owner_needs") or "triage"
    sizes = profile.get("pickup_sizes") or []

    def ready(n: int) -> tuple[bool, dict, str]:
        ok, out, text = c.call("item_ready", sb.args(n))
        return ok, out if isinstance(out, dict) else {}, text

    def rules(out: dict) -> list[str]:
        return [m.get("rule") if isinstance(m, dict) else m for m in out.get("missing") or []]

    def sized(n: int, size: str | None) -> None:
        if sb.project:
            c.call("project_set_field", sb.args(n, field="Size", **({"value": size} if size else {"clear": True})))

    # R2: shape, and a story with criteria, an allowed Size and clear prose is ready.
    n = sb.issue("ready", body=READY_SUMMARY + READY_AC, title=sb.clear_title("ready"))
    sized(n, sizes[0] if sizes else None)
    ok, out, text = ready(n)
    shape = [f for f in READY_FIELDS if f not in out]
    bad_rules = [r for r in rules(out) if r not in READY_RULES]
    if not ok or shape or out.get("verdict") not in READY_VERDICTS or bad_rules:
        rep.fail("R2", f"item_ready: {text[:80] if not ok else ''} lacks {shape}, verdict "
                       f"{out.get('verdict')!r}, unknown rules {bad_rules}")
    elif sb.project and sizes:
        rep.check("R2", out["verdict"] == "ready", f"criteria and Size {sizes[0]}: {out['verdict']} {rules(out)}")
    else:
        rep.ok("R2", "shape only (pass --project, with pickup_sizes on its Size field, for the ready case)")

    # R3: it writes nothing. Off-board stays off-board; the claim state is unchanged.
    n = sb.issue("read only", body=READY_AC, labels=["blocked"])
    before = c.call("item_get", sb.args(n))[1]
    on_board = c.call("project_item_find", sb.args(n))[0] if sb.project else None
    ready(n)
    ready(n)
    after = c.call("item_get", sb.args(n))[1]
    still = c.call("project_item_find", sb.args(n))[0] if sb.project else None
    keep = lambda x: {k: v for k, v in ((x or {}).get("item") or {}).items() if k not in ("stale", "now")}
    rep.check("R3", keep(before) == keep(after) and on_board == still,
              f"item_get changed {keep(before) != keep(after)}; board item before {on_board}, after {still}",
              "claim state unchanged" + ("; an off-board issue stayed off the board" if sb.project else ""))

    # R4: missing criteria, and an open question.
    n1 = sb.issue("no criteria", body="Make the thing work.\n")
    n2 = sb.issue("question", body=READY_AC, labels=[f"needs:{owner_needs}"])
    r1, r2 = rules(ready(n1)[1]), rules(ready(n2)[1])
    rep.check("R4", "acceptance-criteria" in r1 and "acceptance-criteria" not in r2 and "open-question" in r2,
              f"no criteria gave {r1}; needs:{owner_needs} gave {r2}")

    # R5: blockers named but not linked, linked, and a cycle.
    b = sb.issue("blocker", body=READY_AC)
    n1 = sb.issue("unlinked", body=READY_AC + f"\nBlocked by #{b}.\n")
    n2 = sb.issue("blocked label", body=READY_AC, labels=["blocked"])
    r1, r2 = rules(ready(n1)[1]), rules(ready(n2)[1])
    probs = [] if "unlinked-blocker" in r1 and "unlinked-blocker" in r2 else [f"unlinked gave {r1}, {r2}"]
    if "issue_blocked_by_add" in tools:
        link = lambda x, y: c.call("issue_blocked_by_add", {"repo": sb.repo, "number": x,
                                                            "blocker": y, "blocker_repo": sb.repo})
        okl, _, tl = link(n1, b)
        _, out, _ = ready(n1)
        listed = [x.get("number") for x in out.get("blockers") or [] if isinstance(x, dict)]
        if not okl or "unlinked-blocker" in rules(out) or b not in listed:
            probs.append(f"linked: {tl[:60] if not okl else ''} rules {rules(out)}, blockers {listed}")
        # Linking back makes a cycle. GitHub itself refuses one (a 422 naming the cycle), so
        # a refusal that says why passes; a link that lands must fail blocker-cycle.
        okc, _, tc = link(b, n1)
        cycle_note = "cycle"
        if okc:
            r3 = rules(ready(n1)[1])
            if "blocker-cycle" not in r3:
                probs.append(f"cycle: linked back, rules {r3}")
        elif "cycle" in tc.lower():
            cycle_note = "cycle refused by GitHub"
        else:
            probs.append(f"cycle: linking back was refused without naming the cycle: {tc[:80]}")
        rep.check("R5", not probs, "; ".join(probs), f"unlinked, linked and {cycle_note}")
    elif probs:
        rep.fail("R5", "; ".join(probs))
    else:
        rep.manual("R5", "issue_blocked_by_add is not offered: link a blocker by hand (it is listed and "
                         "the unlinked rule passes), then link back (blocker-cycle)")

    # R6: Size.
    if not sb.project:
        rep.skip("R6", "needs --project")
    else:
        n1 = sb.issue("no size", body=READY_AC)
        sized(n1, None)
        cases = [("no Size", rules(ready(n1)[1]))]
        ok, board, _ = c.call("project_get", {"project": sb.project})
        field = next((f for f in (board or {}).get("fields") or [] if f.get("name") == "Size"), None)
        other = [o.get("name") if isinstance(o, dict) else o for o in (field or {}).get("options") or []]
        other = [o for o in other if o not in sizes]
        if other:
            n2 = sb.issue("large", body=READY_AC)
            sized(n2, other[0])
            cases.append((f"Size {other[0]}", rules(ready(n2)[1])))
        wrong = [f"{what}: {got}" for what, got in cases if "size" not in got]
        rep.check("R6", not wrong, "; ".join(wrong), f"{len(cases)} cases")

    # R7: refusals.
    if "issue_close" in tools:
        n = sb.issue("closed", body=READY_AC)
        c.call("issue_close", {"repo": sb.repo, "number": n, "reason": "not_planned"})
        ok, _, _ = ready(n)
        rep.check("R7", not ok, "a closed issue was not refused", "closed issue refused; PR and epic by hand")
    n = sb.issue("standing", labels=["standing"], body=READY_AC)
    ok, _, text = ready(n)
    rep.check("R7", not ok and "standing" in text, "an issue labelled standing was not refused for it",
              "standing issue refused")
    rep.manual("R7", "item_ready on a pull request number and on an issue of Kind epic: both refuse")

    # R8: the claim returns the same verdict, warns when not ready, and never refuses on it.
    def claim_ready(n: int) -> list[str]:
        _, want, _ = ready(n)
        ok, out, text = c.call("item_claim", sb.args(n, asked_by="conformance", basis="explicit", lease="90m"))
        if not ok:
            return [f"#{n}: claim refused: {text[:80]}"]
        got = (out or {}).get("ready")
        c.call("item_release", sb.args(n, done="conformance R8", remaining="none", next="close"))
        if not isinstance(got, dict):
            return [f"#{n}: no ready in the claim"]
        num = lambda bs: sorted(b.get("number") if isinstance(b, dict) else b for b in bs or [])
        probs = []
        if got.get("verdict") != want.get("verdict") or rules(got) != rules(want) or \
                num(got.get("blockers")) != num(want.get("blockers")):
            probs.append(f"#{n}: claim says {got.get('verdict')} {rules(got)}, "
                         f"item_ready {want.get('verdict')} {rules(want)}")
        warned = any(str(want.get("verdict")) in str(w) for w in (out or {}).get("warnings") or [])
        if want.get("verdict") != "ready" and not warned:
            probs.append(f"#{n}: {want.get('verdict')} but no warning names it")
        if want.get("verdict") == "ready" and any("not ready" in str(w) for w in out.get("warnings") or []):
            probs.append(f"#{n}: ready but warned not ready")
        return probs

    n1 = sb.issue("claim not ready", body="Make the thing work.\n")
    n2 = sb.issue("claim ready", body=READY_SUMMARY + READY_AC, title=sb.clear_title("claim ready"))
    sized(n2, sizes[0] if sizes else None)
    probs = claim_ready(n1) + claim_ready(n2)
    rep.check("R8", not probs, "; ".join(probs[:3]), "verdict matches item_ready; not ready warns, never refuses")

    # R10: prose_check on an issue and on draft text; the ready check's prose rule.
    if "prose_check" not in tools:
        rep.fail("R10", "prose_check is not offered")
        return
    probs = []
    n1 = sb.issue("prose", body=READY_AC)  # the runner's own prefixed title, no summary
    ok, out, text = c.call("prose_check", {"repo": sb.repo, "number": n1})
    got = [f.get("rule") for f in (out or {}).get("findings") or [] if f.get("level") == "fail"]
    if not ok or (out or {}).get("verdict") != "unclear" or "title-prefix" not in got or "summary-first" not in got:
        probs.append(f"issue: {text[:60] if not ok else ''} {(out or {}).get('verdict')} {got}")
    if "prose" not in rules(ready(n1)[1]):
        probs.append("item_ready on the same issue does not fail prose")
    ok, out, text = c.call("prose_check", {"title": "Notify the owner only when they must act", "kind": "epic",
                                           "body": "For owners, fewer pings.\n\n## Problem\n\nToo many.\n"})
    got = [f.get("rule") for f in (out or {}).get("findings") or [] if f.get("level") == "fail"]
    if not ok or got != ["epic-sections"]:
        probs.append(f"draft epic: {text[:60] if not ok else ''} {got}")
    rep.check("R10", not probs, "; ".join(probs), "an issue, the ready rule and a draft epic")


LINK_CASE_KEYS = ("items", "prefixes", "records")


def check_link_cases(rep: Report, link_cmd: str | None) -> None:
    """L1: the golden typed-link cases, against the reference or a server's own fold
    (--link-cmd)."""
    fixtures = json.loads((HERE / "link_cases.json").read_text())
    bad = []
    for case in fixtures["cases"]:
        inp = {k: case[k] for k in LINK_CASE_KEYS if k in case}
        if link_cmd:
            proc = subprocess.run(link_cmd, shell=True, input=json.dumps(inp),
                                  capture_output=True, text=True, timeout=60, check=False)
            try:
                got = json.loads(proc.stdout)
            except json.JSONDecodeError:
                bad.append(f"{case['name']}: no JSON from --link-cmd")
                continue
        else:
            got = reference_links(inp)
        exp = case["expect"]
        norm = {k: sorted(v) for k, v in (got.get("related") or {}).items()}
        blocked = {k: sorted(v) for k, v in (got.get("blocked_by") or {}).items()}
        if norm != exp["related"] or blocked != exp["blocked_by"] \
                or [list(x) for x in got.get("refused") or []] != exp["refused"]:
            bad.append(f"{case['name']} ({case['what']}): {json.dumps(got)[:160]}")
    who = "--link-cmd" if link_cmd else "the reference link fold"
    rep.check("L1", not bad, "; ".join(bad[:4]), f"{len(fixtures['cases'])} cases, {who}")


def _page_case_result(case: dict, op: str, page_cmd: str | None):
    """One record-page case through the reference implementation or --page-cmd."""
    inp = {k: v for k, v in case.items() if k not in ("name", "what", "expect")}
    inp["op"] = op
    if page_cmd:
        proc = subprocess.run(page_cmd, shell=True, input=json.dumps(inp), capture_output=True,
                              text=True, timeout=60, check=False)
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return {"error": "no JSON from --page-cmd"}
    sys.path.insert(0, str(HERE))
    import record_pages as rp
    f = inp.get("folders")
    if op == "render":
        version = inp.get("render_version", 1)
        if version == 1:
            records = inp["records"]
            return {"page": rp.header(inp["item"], inp["kind"], records[0]) +
                    "".join(rp.entry_v1(line, f) for line in records)}
        if version == 2:
            return {"page": rp.render_page(inp["item"], inp["kind"], inp["records"], f)}
        raise ValueError("unsupported render version")
    if op == "check":
        return {"refused": rp.check_page(inp["old"], inp["new"], item=inp["item"], kind=inp["kind"], folders=f)}
    return {"page": rp.merge_pages(inp["base"], inp["ours"], inp["theirs"], item=inp["item"],
                                   kind=inp["kind"], folders=f)}


def check_page_cases(rep: Report, page_cmd: str | None) -> None:
    """RP1 to RP3: the golden record-page cases, against the reference or a server's own
    page code (--page-cmd)."""
    sys.path.insert(0, str(HERE))
    import record_pages as rp
    cases = json.loads((HERE / "page_cases.json").read_text(encoding="utf-8"))["cases"]
    who = "--page-cmd" if page_cmd else "the reference record pages"
    bad = []
    for c in cases["render"]:
        got = _page_case_result(c, "render", page_cmd)
        if got.get("page") != c["expect"]["page"]:
            bad.append(f"{c['name']}: page differs")
        elif rp.parse_page(c["expect"]["page"]) != c["records"]:
            bad.append(f"{c['name']}: does not parse back to its records")
    rep.check("RP1", not bad, "; ".join(bad[:4]), f"{len(cases['render'])} cases, {who}")
    bad = [f"{c['name']}: {got.get('refused')}" for c in cases["check"]
           if (got := _page_case_result(c, "check", page_cmd)).get("refused") != c["expect"]["refused"]]
    rep.check("RP2", not bad, "; ".join(bad[:4]), f"{len(cases['check'])} cases, {who}")
    bad = [c["name"] for c in cases["merge"]
           if _page_case_result(c, "merge", page_cmd).get("page", "absent") != c["expect"]["page"]]
    rep.check("RP3", not bad, "; ".join(bad[:4]), f"{len(cases['merge'])} cases, {who}")


def _record_case_result(case: dict, op: str, record_cmd: str | None) -> dict:
    """One register-record case through the reference implementation or --record-cmd."""
    inp = {k: v for k, v in case.items() if k not in ("name", "what", "expect")}
    inp["op"] = op
    if record_cmd:
        proc = subprocess.run(record_cmd, shell=True, input=json.dumps(inp), capture_output=True,
                              text=True, timeout=60, check=False)
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return {"error": "no JSON from --record-cmd"}
    sys.path.insert(0, str(HERE))
    import register_records as rr
    return rr.answer(inp)


def check_record_cases(rep: Report, record_cmd: str | None) -> None:
    """RR1 to RR4: the golden register-record cases, against the reference or a server's own
    record code (--record-cmd)."""
    cases = json.loads((HERE / "record_cases.json").read_text(encoding="utf-8"))["cases"]
    who = "--record-cmd" if record_cmd else "the reference register records"
    bad = [f"{c['name']}: {got.get('refused')}" for c in cases["validate"]
           if (got := _record_case_result(c, "validate", record_cmd)).get("refused") != c["expect"]["refused"]]
    rep.check("RR1", not bad, "; ".join(bad[:4]), f"{len(cases['validate'])} cases, {who}")
    bad = [c["name"] for c in cases["upgrade"]
           if _record_case_result(c, "upgrade", record_cmd).get("record") != c["expect"]["record"]]
    rep.check("RR2", not bad, "; ".join(bad[:4]), f"{len(cases['upgrade'])} cases, {who}")
    folded = [(c, _record_case_result(c, "fold", record_cmd)) for c in cases["fold"]]
    bad = [c["name"] for c, got in folded
           if [(got.get("state") or {}).get(k) for k in ("state", "verdict")]
           != [c["expect"]["state"], c["expect"]["verdict"]]]
    rep.check("RR3", not bad, "; ".join(bad[:4]), f"{len(cases['fold'])} cases, {who}")
    bad = [c["name"] for c, got in folded if got.get("shown") != c["expect"]["shown"]]
    rep.check("RR4", not bad, "; ".join(bad[:4]), f"{len(cases['fold'])} cases, {who}")


def check_registers(rep: Report, tools: dict, record_cmd: str | None) -> None:
    """RR1 to RR6 against a server: the cases through --record-cmd, and the two by hand when
    the Registers group or a sync is offered."""
    offered = "record_append" in tools or "record_get" in tools
    syncs = "work_items_sync" in tools or "work_items_plan" in tools
    if record_cmd:
        check_record_cases(rep, record_cmd)
    elif offered or syncs:
        for cid in ("RR1", "RR2", "RR3", "RR4"):
            rep.manual(cid, "run the golden register-record cases against the server's own code: --record-cmd CMD")
    else:
        for cid in ("RR1", "RR2", "RR3", "RR4"):
            rep.na(cid, "the Registers group and the Repo setup group are not offered")
    if offered:
        rep.manual("RR5", "record_append on a scratch repo: a valid record lands with its envelope, an invalid "
                          "one writes nothing, a retry with the same eid writes nothing, a result is refused")
    else:
        rep.na("RR5", "the Registers group (record_get, record_append) is not offered")
    if syncs:
        rep.manual("RR6", "sync a scratch repo's register: issue type, kind and state labels, invalid-record "
                          "label, Status, fields and a Record link to the page; a second sync plans no edit")
    else:
        rep.na("RR6", "the Repo setup group (work_items_plan, work_items_sync) is not offered")


def check_links(rep: Report, tools: dict, link_cmd: str | None) -> None:
    """L1 and L2: typed links, when the server offers the Repo setup group. The plan is
    a read tool, so a caller at work sees it even where the fenced sync is hidden; a
    --link-cmd runs L1 whatever the token sees."""
    offered = "work_items_plan" in tools or "work_items_sync" in tools
    if link_cmd:
        check_link_cases(rep, link_cmd)
    elif offered:
        rep.manual("L1", "run the golden link cases against the server's own fold: --link-cmd CMD")
    else:
        rep.na("L1", "the Repo setup group (work_items_plan, work_items_sync) is not offered")
    if offered:
        rep.manual("L2", "sync a scratch repo whose register holds a refines and a depends-on link: "
                         "both issues show the Related lines, and the dependent issue is blocked by the other")
    else:
        rep.na("L2", "the Repo setup group (work_items_plan, work_items_sync) is not offered")


KIND_TYPES = ("Epic", "Story", "Chore", "Spike", "Finding")


def check_kinds(rep: Report, c: Client, tools: dict, sb: Sandbox | None, kind_cmd: str | None) -> None:
    """K1 to K4: Kind and parent rules, when the server offers the Issue structure tools."""
    ids = ("K1", "K2", "K3", "K4")
    if "sub_issue_add" not in tools and "issue_type_set" not in tools:
        for cid in ids:
            rep.na(cid, "the Issue structure tools are not offered")
        return
    if kind_cmd:
        check_kind_cases(rep, kind_cmd)
    else:
        rep.manual("K1", "run the golden Kind cases against the server's own rules: --kind-cmd CMD")
    if sb is None:
        for cid in ids[1:]:
            rep.skip(cid, "needs --repo")
        return

    def set_type(n: int, name: str | None) -> tuple[bool, str]:
        args = {"repo": sb.repo, "number": n, **({"issue_type": name} if name else {"clear": True})}
        ok, _, text = c.call("issue_type_set", args)
        return ok, text

    def link(parent: int, child: int) -> tuple[bool, str]:
        ok, _, text = c.call("sub_issue_add", {"repo": sb.repo, "parent": parent, "child": child})
        return ok, text

    def children(parent: int) -> list:
        _, out, _ = c.call("sub_issues_list", {"repo": sb.repo, "number": parent})
        return [x.get("number") for x in (out or {}).get("children") or [] if isinstance(x, dict)]

    # K2: a retired Kind refuses, naming the rule, whether or not the owner has that type.
    n = sb.issue("retired kind")
    wrong = []
    for name in ("Task", "question", "DECISION"):
        ok, text = set_type(n, name)
        if ok or "retired-kind" not in text:
            wrong.append(f"{name}: {'set' if ok else text[:60]}")
    rep.check("K2", not wrong, "; ".join(wrong), "Task, question and DECISION refused as retired-kind")

    made = {}
    for name in KIND_TYPES:
        made[name] = sb.issue(f"kind {name.lower()}")
        ok, text = set_type(made[name], name)
        if not ok:
            for cid in ids[2:]:
                rep.skip(cid, f"the sandbox owner has no Issue Type {name} ({text[:60]}); "
                              f"K3 and K4 need {', '.join(KIND_TYPES)}")
            return
    epic, story, chore, finding = made["Epic"], made["Story"], made["Chore"], made["Finding"]
    step, step2 = sb.issue("step"), sb.issue("step 2")
    # Initiative probes need the Issue Type Initiative; without it they are left out alone.
    initiative = sb.issue("kind initiative")
    ok_i, _ = set_type(initiative, "Initiative")
    if not ok_i:
        initiative = None

    # K3: allowed links succeed; each forbidden one refuses, names its rule, links nothing.
    probs = []
    for parent, child, rule in ((epic, story, None), (epic, step, "epic-holds-stories"),
                                (story, chore, "holds-steps"), (story, step, None),
                                (story, epic, "epic-is-top"), (finding, step2, "finding-holds-nothing")):
        ok, text = link(parent, child)
        if rule is None and not ok:
            probs.append(f"#{parent} > #{child} refused: {text[:60]}")
        elif rule and (ok or rule not in text or child in children(parent)):
            probs.append(f"#{parent} > #{child}: wanted {rule}, got {'a link' if ok else text[:60]}")
    if initiative:
        epic2 = sb.issue("kind epic under initiative")
        set_type(epic2, "Epic")
        for parent, child, rule in ((initiative, epic2, None), (initiative, story, "initiative-holds-epics"),
                                    (epic, initiative, "initiative-is-top")):
            ok, text = link(parent, child)
            if rule is None and not ok:
                probs.append(f"#{parent} > #{child} refused: {text[:60]}")
            elif rule and (ok or rule not in text or child in children(parent)):
                probs.append(f"#{parent} > #{child}: wanted {rule}, got {'a link' if ok else text[:60]}")
    rep.check("K3", not probs, "; ".join(probs[:3]), "two links made; four refused, each naming its rule")

    # K4: issue_type_set checks the new Kind against the parent and the sub-issues.
    probs = []
    for n, name, rule in ((story, "Finding", "epic-holds-stories"), (step, "Chore", "holds-steps"),
                          (story, "Epic", "epic-is-top")):
        ok, text = set_type(n, name)
        if ok or rule not in text:
            probs.append(f"#{n} to {name}: wanted {rule}, got {'set' if ok else text[:60]}")
    if initiative:
        for n, rule in ((story, "initiative-is-top"), (epic, "initiative-holds-epics")):
            ok, text = set_type(n, "Initiative")
            if ok or rule not in text:
                probs.append(f"#{n} to Initiative: wanted {rule}, got {'set' if ok else text[:60]}")
    # Child side alone: a story with no parent over a step may not become a finding.
    lone, step3 = sb.issue("lone story"), sb.issue("step 3")
    ok_s, text_s = set_type(lone, "Story")
    ok_l, text_l = link(lone, step3)
    if not ok_s or not ok_l:
        probs.append(f"setup: {text_s[:40] if not ok_s else ''} {text_l[:40] if not ok_l else ''}")
    else:
        ok, text = set_type(lone, "Finding")
        if ok or "finding-holds-nothing" not in text:
            probs.append(f"#{lone} (no parent, a step under it) to Finding: wanted finding-holds-nothing, "
                         f"got {'set' if ok else text[:60]}")
    if "item_ready" in tools:
        for n in (story, lone):
            _, out, _ = c.call("item_ready", sb.args(n))
            if isinstance(out, dict) and out.get("kind") not in (None, "story"):
                probs.append(f"a refused write changed #{n}'s Kind to {out.get('kind')}")
    rep.check("K4", not probs, "; ".join(probs[:3]),
              "four type changes refused (parent side and sub-issue side), each naming its rule")


ARTIFACT_TOOLS = ("issue_artifact_list", "issue_artifact_get", "issue_artifact_create",
                  "issue_artifact_update")
ARTIFACT_IDS = ("A1", "A2", "A3", "A4", "A5", "A6")


INTAKE_IDS = ("I1", "I2", "I3", "I4")
INTAKE_LABEL = "agent-proposed"


def _request(out: Any, n: int) -> dict | None:
    for r in (out or {}).get("requests") or []:
        if r.get("number") == n:
            return r
    return None


def check_intake(rep: Report, c: Client, tools: dict, sb: Sandbox | None,
                 who: dict | None = None, c2: Client | None = None) -> None:
    """I1 to I4: the intake tools, when either is offered. The second principal files one
    request and the first acks it, because a project never acks its own request."""
    have = [t for t in ("intake_list", "intake_ack") if t in tools]
    if not have:
        for cid in INTAKE_IDS:
            rep.na(cid, "the intake tools are not offered")
        rep.na("I5", "the intake tools are not offered")
        return
    classes = {t: tool_class(tools[t])[0] for t in have}
    rep.check("I1", classes == {"intake_list": "read", "intake_ack": "work"},
              f"offered {classes}", "intake_list read, intake_ack work")
    rep.manual("I5", "paste an ack marker in a comment from a login that is not a record "
                     "author; intake_list must still show the trusted ack, or null")
    if sb is None or len(have) < 2 or c2 is None:
        for cid in INTAKE_IDS[1:]:
            rep.skip(cid, "needs --repo, --token-b-env (a second principal files the request) "
                          "and both tools")
        return
    _, before, _ = c.call("intake_list", {"repo": sb.repo})
    r0 = (before or {}).get("read_at")
    plain = sb.issue("intake: not a request")
    ok_f, filed, t_f = c2.call("capture", {
        "title": f"[conformance {sb.run}] intake request", "repo": sb.repo,
        "labels": [INTAKE_LABEL],
        "note": "Filed by the gtd-board-kit conformance runner. Safe to close."})
    if not ok_f:
        raise CheckError(f"capture (second principal): {t_f[:160]}")
    n = int(filed["number"])
    sb.made.append(n)
    time.sleep(2)

    def listed(**more: Any) -> tuple[bool, Any, str]:
        return c.call("intake_list", {"repo": sb.repo, **more})

    ok, out, text = listed(since=r0, ack_within="0m")
    got = _request(out, n)
    _, slow, _ = listed(since=r0, ack_within="24h")
    late = _request(slow, n)
    rep.check("I2", ok and got is not None and got.get("ack") is None and got.get("new") is True
              and got.get("overdue") is True and late is not None and late.get("overdue") is False
              and _request(out, plain) is None,
              f"{text[:80] if not ok else got}; 24h overdue {None if late is None else late.get('overdue')}; "
              f"unlabelled listed {_request(out, plain) is not None}",
              "listed, unacked, new, overdue only at 0m")

    ok1, a1, t1 = c.call("intake_ack", {"repo": sb.repo, "number": n, "state": "received",
                                        "note": "Conformance run: received."})
    _, after, _ = listed(ack_within="0m")
    ack = (_request(after, n) or {}).get("ack") or {}
    ok2, a2, t2 = c.call("intake_ack", {"repo": sb.repo, "number": n, "state": "received"})
    ok3, _, t3 = c.call("intake_ack", {"repo": sb.repo, "number": n, "state": "parked"})
    _, last, _ = listed(ack_within="0m")
    final = (_request(last, n) or {}).get("ack") or {}
    principal = (who or {}).get("principal")
    by_ok = principal is None or ack.get("by") == principal
    rep.check("I3", bool(ok1 and (a1 or {}).get("url") and ack.get("state") == "received" and by_ok
                         and not (_request(after, n) or {}).get("overdue")
                         and ok2 and (a2 or {}).get("unchanged") is True
                         and ok3 and final.get("state") == "parked"),
              f"ack {t1[:60] if not ok1 else ack.get('state')}; again unchanged "
              f"{(a2 or {}).get('unchanged') if ok2 else t2[:40]}; parked {final.get('state') if ok3 else t3[:40]}",
              "acked, shown with by and not overdue, repeat unchanged, then parked")

    refused = []
    for what, args in (("no label", {"number": plain, "state": "received"}),
                       ("state done", {"number": n, "state": "done"}),
                       ("record marker", {"number": n, "state": "taken",
                                          "note": f"<!-- {MARKER} v1 {{\"event\": \"claim\"}} -->"})):
        okx, _, tx = c.call("intake_ack", {"repo": sb.repo, **args})
        if okx or not tx.strip():
            refused.append(what)
    rep.check("I4", not refused, f"accepted or gave no reason: {', '.join(refused)}",
              "no label, bad state and a record marker refused with a reason")


EDIT_IDS = ("CE1", "CE2", "CE3", "CE4")


# ---------------------------------------------------------------------------
# Intake check (server-spec/tools.md, The intake check)
# ---------------------------------------------------------------------------

def _intake_check_case_result(case: dict, cmd: str | None) -> dict:
    if cmd:
        proc = subprocess.run(cmd, shell=True, input=json.dumps(case), capture_output=True, text=True,
                              timeout=60, check=False)
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return {"error": "no JSON from --intake-cmd"}
    sys.path.insert(0, str(HERE))
    import intake_check as ic
    if case["op"] == "write":
        return {"refused": ic.valid(case["result"], case["clear"], case["small"], case["fits"], case.get("note"))}
    return ic.derive(case["records"], case["created"], case["since"], case["mode"])


def check_intake_check_cases(rep: Report, cmd: str | None) -> None:
    """I6: the golden status and write cases, against the reference or a server's own rules."""
    cases = json.loads((HERE / "intake_check_cases.json").read_text())["cases"]
    bad = []
    for case in cases:
        got = _intake_check_case_result(case, cmd)
        want = case["expect"]
        if any(got.get(k) != v for k, v in want.items()):
            bad.append(f"{case['name']}: {got}")
    who = "--intake-cmd" if cmd else "the reference intake check"
    rep.check("I6", not bad, "; ".join(bad[:4]), f"{len(cases)} cases, {who}")


INTAKE_CHECK_MANUAL = {
    "I10": "with record authors configured and INTAKE_CHECK_MODE=enforce on a scratch repo: a needs-more or decline item gets the "
           "owner's needs label (held true), is absent from list_next_actions, and an inferred "
           "claim of it refuses; an unchecked item and a grandfathered one stay pickable; a later pass by "
           "the checker removes the label the server added; with no record authors configured the mode "
           "reads watch whatever the setting; a call by the item's holder is refused not-the-checker",
}


def check_intake_check(rep: Report, c: Client, tools: dict, sb: Sandbox | None, cmd: str | None,
                       c2: Client | None = None) -> None:
    """I6 to I10: the intake check, when ``intake_check`` is offered.

    The contract refuses a check by the item's filer, so the fixtures are filed by the second
    principal (``c2``, --token-b-env) and checked by the first (``c``). What the certifier
    needs: the first token must be a principal the server accepts as a checker, and must not
    be the filer; the second token only files. Without a second token I7 to I9 are skipped,
    not failed, because a check by the filer would be refused by a conforming server."""
    if "intake_check" not in tools:
        for cid in ("I6", "I7", "I8", "I9", "I10"):
            rep.na(cid, "intake_check is not offered")
        return
    if cmd:
        check_intake_check_cases(rep, cmd)
    else:
        rep.manual("I6", "run the golden intake-check cases against the server's own rules: --intake-cmd CMD")
    for cid, how in INTAKE_CHECK_MANUAL.items():
        rep.manual(cid, how)
    cls = tool_class(tools["intake_check"])[0]
    if sb is None or c2 is None:
        for cid in ("I7", "I8", "I9"):
            rep.skip(cid, "needs --repo and --token-b-env (a second principal files the item; "
                          "the filer's own check is refused)")
        return

    def filed(what: str, labels: list[str] | None = None) -> int:
        args = {"title": f"[conformance {sb.run}] {what}", "repo": sb.repo,
                "note": "Created by the gtd-board-kit conformance runner. Safe to close."}
        if labels:
            args["labels"] = labels
        ok_f, out_f, t_f = c2.call("capture", args)
        if not ok_f:
            raise CheckError(f"capture (second principal): {t_f[:160]}")
        sb.made.append(int(out_f["number"]))
        return int(out_f["number"])

    n = filed("intake check")
    ok_u, out_u, _ = c.call("item_get", sb.args(n))
    fresh = ((out_u or {}).get("item") or {}).get("intake_check") or {}
    rep.check("I8", ok_u and fresh.get("status") == "unchecked",
              f"a new item with no record read {fresh.get('status')!r}, not 'unchecked'")
    base = sb.args(n, clear=True, small=False, fits=True)
    bad, _, t_bad = c.call("intake_check", {**base, "result": "maybe", "note": "x"})
    no_note, _, _ = c.call("intake_check", {**base, "result": "needs-more"})
    all_no, _, _ = c.call("intake_check", {**base, "result": "pass"})
    ok1, out1, t1 = c.call("intake_check", {**base, "result": "needs-more", "note": "Conformance run: split it."})
    ok2, out2, t2 = c.call("intake_check", {**base, "result": "needs-more", "note": "Conformance run: split it."})
    _, got, _ = c.call("item_get", sb.args(n))
    chk = ((got or {}).get("item") or {}).get("intake_check") or {}
    rep.check("I7", cls == "work" and not bad and all(w in t_bad for w in ("pass", "needs-more", "decline"))
              and not no_note and not all_no and ok1 and (out1 or {}).get("url")
              and ok2 and (out2 or {}).get("unchanged") is True
              and chk.get("status") == "needs-more" and chk.get("small") is False
              and chk.get("clear") is True and chk.get("fits") is True and chk.get("by"),
              f"class {cls}; bad result refused {not bad}; no note refused {not no_note}; "
              f"pass with a no refused {not all_no}; write {ok1}; repeat unchanged "
              f"{(out2 or {}).get('unchanged') if ok2 else t2[:40]}; read {chk.get('status')!r}")
    mode = chk.get("mode")
    if mode != "watch":
        rep.skip("I9", f"the server is in mode {mode!r}; I9 runs in watch mode")
        return
    d = filed("intake decline", labels=["agent-ready"])
    c.call("intake_check", sb.args(d, clear=True, small=True, fits=False, result="decline",
                                   note="Conformance run: not this board's work."))
    lbl = settle(lambda: c.call("list_next_actions", {"repo": sb.repo, "context": "agent-ready", "limit": 100}),
                 lambda res: not res[0] or any(i.get("number") == d for i in next_action_rows(res)))
    listed = any(i.get("number") == d for i in next_action_rows(lbl))
    _, held, _ = c.call("issue_get", sb.args(d))
    labels = [l if isinstance(l, str) else l.get("name") for l in (held or {}).get("labels") or []]
    rep.check("I9", listed and not any(str(l).startswith("needs:") for l in labels),
              f"in watch mode a decline left the item listed {listed} and needs-labelled "
              f"{[l for l in labels if str(l).startswith('needs:')]}")


def check_comment_edits(rep: Report, c: Client, tools: dict, sb: Sandbox | None) -> None:
    """CE1 to CE4: the comment edit tools, when either is offered."""
    have = [t for t in ("comment_update", "comment_redact") if t in tools]
    if not have:
        for cid in EDIT_IDS:
            rep.na(cid, "the comment edit tools are not offered")
        rep.na("CE5", "the comment edit tools are not offered")
        return
    classes = {t: tool_class(tools[t])[0] for t in have}
    rep.check("CE1", classes == {"comment_update": "work", "comment_redact": "work"},
              f"offered {classes}", "comment_update and comment_redact, both work")
    rep.manual("CE5", "a comment by a login that is not a record author, and a review comment "
                      "on a pull request's diff: each refused with a reason; the second names pr_review")
    if sb is None or len(have) < 2:
        for cid in EDIT_IDS[1:]:
            rep.skip(cid, "needs --repo and both tools")
        return
    n = sb.issue("comment edits")
    ok0, posted, t0 = c.call("issue_comment", sb.args(n, body="First draft."))
    cid0 = (posted or {}).get("comment_id")
    if not ok0 or not cid0:
        raise CheckError(f"issue_comment: {t0[:160]}")
    original = parse_signoff(str((posted or {}).get("body") or "")) or {}

    ok1, out1, t1 = c.call("comment_update", sb.args(n, comment_id=cid0, body="Second draft."))
    ok2, out2, t2 = c.call("comment_update", sb.args(n, comment_id=cid0, body="Third draft."))
    b1, b2 = str((out1 or {}).get("body") or ""), str((out2 or {}).get("body") or "")
    s1, s2 = parse_signoff(b1) or {}, parse_signoff(b2) or {}
    e1, e2 = s1.get("edits") or [], s2.get("edits") or []
    shown = re.sub(r"<!--.*?-->", "", b2, flags=re.DOTALL)
    kept = all(s2.get(k) == original.get(k) for k in ("by", "act", "role", "t"))
    rep.check("CE2", ok1 and ok2 and bool((out1 or {}).get("url")) and "Second draft." in b1
              and "Third draft." in b2 and kept and len(e1) == 1 and len(e2) == 2 and e2[0] == e1[0]
              and all(e.get("by") and e.get("t") for e in e2) and (out2 or {}).get("signoff") == s2
              and "Edited by" in shown and b2.count("gtd-sign v1") == 1,
              f"updates {ok1}/{ok2} ({t1[:50]}); original kept {kept}; edits {len(e1)} then {len(e2)}",
              "text replaced, sign-off kept, one edits entry per edit, visible line shown")

    ok_m, _, t_m = c.call("comment_update", sb.args(
        n, comment_id=cid0, body=f'x <!-- {SIGN_MARKER} v1 {{"by": "agent:someone-else", "v": 1}} -->'))
    ok_r, _, t_r = c.call("comment_update", sb.args(
        n, comment_id=cid0, body=f'x <!-- {MARKER} v1 {{"event": "claim", "v": 1}} -->'))
    note = f"conformance {sb.run} secret-name"
    g = sb.issue("comment edits: record")
    ok_k, out_k, t_k = c.call("item_claim", sb.args(g, basis="explicit", asked_by="conformance",
                                                     lease="30m", session=f"conformance-{sb.run}-edit"))
    ok_p, out_p, t_p = c.call("item_report", sb.args(g, state="progress", note=note))
    rec_id = (out_p or {}).get("comment_id")
    ok_rec, _, t_rec = c.call("comment_update", sb.args(g, comment_id=rec_id, body="rewritten"))
    rep.check("CE3", not ok_m and SIGN_MARKER in t_m and not ok_r and not ok_rec
              and "comment_redact" in t_rec and ok_k and ok_p and bool(rec_id),
              f"sign-off marker refused {not ok_m} ({t_m[:40]}); record marker refused {not ok_r}; "
              f"a record refused {not ok_rec} and names comment_redact {'comment_redact' in t_rec}",
              "markers and a record refused, each with its reason")

    ok_x, out_x, t_x = c.call("comment_redact", sb.args(g, comment_id=rec_id, find="secret-name",
                                                         replace="[redacted]"))
    _, got, _ = c.call("item_get", sb.args(g))
    got_item = (got or {}).get("item") or got or {}
    last = str(got_item.get("last_note") or "")
    still = got_item.get("holder") == (who_principal(out_k) or got_item.get("holder"))
    ok_b, _, t_b = c.call("comment_redact", sb.args(g, comment_id=rec_id, find="agent:", replace="agent-x:"))
    ok_n, _, _ = c.call("comment_redact", sb.args(g, comment_id=rec_id, find="no-such-text-xyz", replace="y"))
    ok_h, _, _ = c.call("comment_redact", sb.args(g, comment_id=rec_id, find="[redacted]", replace="<!-- x -->"))
    rep.check("CE4", ok_x and (out_x or {}).get("replaced") == 1 and "[redacted]" in last
              and "secret-name" not in last and still and not ok_b and "by" in t_b
              and not ok_n and not ok_h,
              f"redact {ok_x} ({t_x[:50]}); note now {last[:40]!r}; identity change refused {not ok_b} "
              f"({t_b[:50]}); no match refused {not ok_n}; marker in replace refused {not ok_h}",
              "text redacted, the record still folds, identity fields, no match and a marker refused")
    c.call("item_release", sb.args(g, done="checked", remaining="none", next="close"))


def _note(out: Any) -> dict:
    return (((out or {}).get("item") or {}).get("closing_note")) or {}


def check_closing_note(rep: Report, c: Client, sb: Sandbox) -> None:
    """C19 and C20: the four-part closing note and a first-claim read (claim-records.md)."""
    a = sb.issue("closing note")
    c.call("item_claim", sb.args(a, basis="explicit", asked_by="conformance", lease="30m", session="cn-a"))
    _, probe, _ = c.call("item_get", sb.args(a))
    if "closing_note" not in ((probe or {}).get("item") or {}):
        c.call("item_release", sb.args(a, done="x", remaining="y", next="z"))
        rep.na("C19", "the server does not return closing_note from item_get")
        rep.na("C20", "the server does not return closing_note from item_get")
        return
    bad, _, _ = c.call("item_release", sb.args(a, left="one", remaining="two"))
    ok_none, out_none, t_none = c.call("item_release", sb.args(a))
    c.call("item_claim", sb.args(a, basis="explicit", asked_by="conformance", lease="30m", session="cn-a"))
    ok, out, text = c.call("item_release", sb.args(a, done="parser", left="tests", decided="old format"))
    note = _note(out)
    warned = " ".join(str(w) for w in (out_none or {}).get("warnings") or [])
    rep.check("C19", not bad and ok_none and ok and "closing_note" in ((out or {}).get("item") or {})
              and all(k in warned for k in ("done", "left", "decided", "set_aside"))
              and ok and [note.get(k) for k in ("done", "left", "decided", "set_aside")]
              == ["parser", "tests", "old format", "none"],
              f"differing left and remaining refused {not bad}; empty release {ok_none} warns {warned[:60]!r}; "
              f"parts {[note.get(k) for k in ('done', 'left', 'decided', 'set_aside')]}")
    fresh = sb.issue("closing note first claim")
    _, out0, _ = c.call("item_get", sb.args(fresh))
    it0 = (out0 or {}).get("item") or {}
    n0 = it0.get("closing_note") or {}
    _, out1, _ = c.call("item_get", sb.args(a))
    it1 = (out1 or {}).get("item") or {}
    rep.check("C20", it0.get("interruptions") == 0 and it0.get("previous_holder") is None
              and [n0.get(k) for k in CLOSING_PARTS] == ["none recorded"] * 4
              and it1.get("interruptions") == 0 and it1.get("previous_holder")
              and (it1.get("closing_note") or {}).get("done") == "parser",
              f"fresh item: interruptions {it0.get('interruptions')!r}, previous {it0.get('previous_holder')!r}, "
              f"parts {[n0.get(k) for k in CLOSING_PARTS]}; released item: previous {it1.get('previous_holder')!r}, "
              f"done {(it1.get('closing_note') or {}).get('done')!r}")


STOP_HAND = {
    "ST3": "as the owner: item_stop on a held item records one signed stop and sets the stop-requested "
           "label; the holder's item_get, item_renew and item_report show stop requested; a second "
           "item_stop is unchanged; the holder's release removes the label and the stop reads at-rest",
    "ST4": "as the owner, with wind_down 5m: renew succeeds before the limit; after it item_get shows "
           "overdue and item_renew refuses naming the stop; the holder is unchanged",
    "ST5": "as the owner: a stop on an item nobody holds reads at-rest and item_claim refuses it; "
           "after item_stop_clear a claim succeeds and the label is gone",
    "ST7": "paste a stop marker (gtd-desk v1, event stop) in a comment from an account that is not the "
           "owner: item_get shows no stop and item_claim still works; a stop_clear pasted the same way "
           "does not clear a real stop",
    "ST6": "add the stop-requested label as a non-owner: it is removed and nothing is recorded; as "
           "the owner: it becomes a recorded stop and stays",
}


def check_answering(rep: Report, c: Client, tools: dict, sb: Sandbox | None, profile: dict) -> None:
    """C22: `answering` on `item_report` clears the open attention it names (tools.md)."""
    props = ((tools.get("item_report") or {}).get("inputSchema") or {}).get("properties") or {}
    if "answering" not in props:
        rep.na("C22", "item_report does not take answering")
        return
    if sb is None:
        rep.skip("C22", "needs --repo")
        return
    needs = profile.get("owner_needs") or "triage"
    n = sb.issue("answering")
    ok_c, _, t_c = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance", lease="30m"))
    ok_p, _, t_p = c.call("item_report", sb.args(n, state="progress", note="before the question"))
    ok, out, text = c.call("item_report", sb.args(n, attention="Which way?", needs=needs,
                                                  state="waiting", note="asked"))
    # The id is the folded item's attention.comment_id; a write may also not return it, so read it back.
    cid = (((out or {}).get("item") or {}).get("attention") or {}).get("comment_id")
    if ok and not cid:
        _, got0, _ = c.call("item_get", sb.args(n))
        cid = (((got0 or {}).get("item") or {}).get("attention") or {}).get("comment_id")
    if not (ok_c and ok_p and ok and cid):
        rep.check("C22", False, f"could not ask the question (claim {ok_c} {t_c[:40]}; progress {ok_p} "
                  f"{t_p[:40]}; ask {ok} {text[:60]}; attention.comment_id {cid!r})")
        return
    no_note, _, t_note = c.call("item_report", sb.args(n, answering=cid))
    unknown, _, t_unknown = c.call("item_report", sb.args(n, answering=int(cid) + 7, note="Yes."))
    ok1, _, t1 = c.call("item_report", sb.args(n, answering=cid, note="Yes, go ahead (said in chat)."))
    _, got, _ = c.call("item_get", sb.args(n))
    again, _, t_again = c.call("item_report", sb.args(n, answering=cid, note="Yes."))
    item = (got or {}).get("item") or {}
    back = str(item.get("last_note") or "")
    named = all("answering" in t.lower() for t in (t_note, t_unknown, t_again))
    rep.check("C22", ok1 and item.get("attention") is None and not no_note and not unknown
              and not again and named and "before the question" in back,
              f"answer {ok1} {t1[:60]}; attention after {item.get('attention')!r}; last report back to "
              f"{back!r}; no note refused {not no_note}; unknown id refused {not unknown}; "
              f"second answer refused {not again}; refusals name answering {named}")


def check_stop(rep: Report, c: Client, tools: dict, sb: Sandbox | None) -> None:
    """ST1 and ST2: the stop tools, when either is offered; ST3 to ST6 need the owner's token."""
    have = [t for t in ("item_stop", "item_stop_clear") if t in tools]
    if not have:
        for cid in ("ST1", "ST2") + tuple(STOP_HAND):
            rep.na(cid, "the stop tools are not offered")
        return
    classes = {t: tool_class(tools[t])[0] for t in have}
    rep.check("ST1", len(have) == 2 and set(classes.values()) == {"work"}, f"offered {classes}",
              "item_stop and item_stop_clear, class work")
    for cid, how in STOP_HAND.items():
        rep.manual(cid, how)
    if sb is None or len(have) < 2:
        rep.skip("ST2", "needs --repo and both tools")
        return
    n = sb.issue("stop")
    ok1, _, t1 = c.call("item_stop", sb.args(n, reason="Conformance run."))
    ok2, _, t2 = c.call("item_stop_clear", sb.args(n))
    _, got, _ = c.call("item_get", sb.args(n))
    item = (got or {}).get("item") or {}
    _, issue, _ = c.call("issue_get", sb.args(n))
    labels = [l if isinstance(l, str) else l.get("name") for l in (issue or {}).get("labels") or []]
    if ok1:
        rep.skip("ST2", "this token is the item's owner, so the stop was recorded; use a non-owner "
                        "token (an agent) and clear the stop by hand")
        return
    rep.check("ST2", not ok1 and not ok2 and "owner" in (t1 + t2).lower() and not item.get("stop")
              and "stop-requested" not in labels,
              f"item_stop refused {not ok1} ({t1[:50]}); item_stop_clear refused {not ok2}; "
              f"stop {item.get('stop')!r}; labels {labels}")


def check_interruption_limit(rep: Report, c: Client, tools: dict, sb: Sandbox | None) -> None:
    """C23: the interruption limit is visible and `decision` is validated (claim-records.md). C24 is by hand."""
    props = ((tools.get("item_report") or {}).get("inputSchema") or {}).get("properties") or {}
    if "decision" not in props:
        rep.na("C23", "item_report does not take decision")
        return
    if sb is None:
        rep.skip("C23", "needs --repo")
        return
    n = sb.issue("interruption limit")
    _, got, _ = c.call("item_get", sb.args(n))
    item = (got or {}).get("item") or {}
    limit = item.get("interruption_limit")
    lone, _, t_lone = c.call("item_report", sb.args(n, note="x", decision="retry"))
    word, _, t_word = c.call("item_report", sb.args(n, answering=1, note="x", decision="maybe"))
    rep.check("C23", isinstance(limit, int) and not isinstance(limit, bool) and limit >= 1
              and "escalation" in item and item["escalation"] is None
              and not lone and "answering" in t_lone.lower() and not word,
              f"limit {limit!r}; escalation {item.get('escalation', 'absent')!r}; decision alone refused {not lone} "
              f"({t_lone[:50]}); unknown word refused {not word}")
    # C24, the part a sandbox can run: `decision` is an owner's. The rest of C24 is by hand.
    seen_words = []
    for word_ in ("retry", "hold"):
        ok_d, _, t_d = c.call("item_report", sb.args(n, answering=1, note="x", decision=word_))
        low = t_d.lower()
        seen_words.append("owner-required" if "owner-required" in low else "not-open-attention"
                          if "not-open-attention" in low else None)
        if ok_d or seen_words[-1] is None:
            rep.fail("C24", f"decision {word_} was not refused owner-required (an owner token: "
                            f"not-open-attention): accepted {ok_d}, {t_d[:80]}")
            return
    if set(seen_words) == {"owner-required"}:
        rep.ok("C24", "decision retry and hold refused owner-required for this non-owner token; the "
                      "retry-path assertions (limit reached, retry resets, held, second retry) were "
                      "skipped, not failed: they need an owner token and abandoned leases, by hand")
    else:
        rep.ok("C24", "this token is an owner: decision with no open question refused not-open-attention; "
                      "the rest of C24 is by hand")


def check_standing_grant(rep: Report, tools: dict) -> None:
    """SG1 to SG5: the standing merge grant, when pr_merge is offered. All by hand."""
    if "pr_merge" not in tools:
        for cid in ("SG1", "SG2", "SG3", "SG4", "SG5"):
            rep.na(cid, "pr_merge is not offered")
        return
    rep.manual("SG1", "under a standing grant a PR touching .github/ or any .gtd/ file other than .gtd/kit "
                      "alone is refused standing-excluded-path; ordinary files with an independent review merge")
    rep.manual("SG2", "a standing block with no scope, no revoked_by, no risk_default, R2 not owner, an unknown trigger or a bad date "
                      "covers nothing and is refused standing-invalid")
    rep.manual("SG3", "an expired date trigger is refused standing-expired; an open issue with the label "
                      "trigger is refused standing-revoked, and merging resumes once it is removed")
    rep.manual("SG4", "review follows risk: an owner-added risk:R* label wins, else risk_default, highest level of the "
                      "PR's items; checks/agent/owner per the review map, a missing level needs owner, a repin "
                      "has no exemption; a missing review is standing-no-review naming level and source")
    rep.manual("SG5", "a lone .gtd/kit repin merges (with its item's level of review) when the commit is on the kit's default "
                      "branch, else standing-kit-commit; .gtd/kit with another file is standing-excluded-path")


def check_stall_check(rep: Report, c: Client, tools: dict, sb: Sandbox | None) -> None:
    """SC1 and SC2: the stall check, when offered. SC3 and SC4 are by hand."""
    if "stall_check" not in tools:
        for cid in ("SC1", "SC2", "SC3", "SC4"):
            rep.na(cid, "stall_check is not offered")
        return
    klass = tool_class(tools["stall_check"])[0]
    rep.check("SC1", klass == "read", f"offered as {klass}", "stall_check, class read")
    rep.manual("SC3", "a silent live claim and an unheld handoff past their limits are listed, a recent report "
                      "and a held handoff are not; watch mode fills would and leaves speak empty; speak mode "
                      "fills speak; neither writes to the repo")
    rep.manual("SC4", "an expired claim with no release is listed as expired-claim and a released one is not; "
                      "agent-running with no live claim and waiting-for-review with no open PR are listed as "
                      "stale-label unless label_check says skipped; no label changes")
    if sb is None:
        rep.skip("SC2", "needs --repo")
        return
    n = sb.issue("stall check")
    ok, out, text = c.call("stall_check", sb.repo_args())
    bad_mode, _, _ = c.call("stall_check", sb.repo_args(mode="loud"))
    bad_limit, _, _ = c.call("stall_check", sb.repo_args(silent_after="1m"))
    listed = [f.get("number") for f in (out or {}).get("findings") or []]
    rep.check("SC2", ok and (out or {}).get("mode") == "watch" and not (out or {}).get("speak")
              and n not in listed and not bad_mode and not bad_limit,
              f"mode {(out or {}).get('mode')!r}; speak {(out or {}).get('speak')!r}; fresh item listed {n in listed}; "
              f"bad mode refused {not bad_mode}; 1m refused {not bad_limit} {text[:50]}")


def check_backlog_review(rep: Report, c: Client, tools: dict, sb: Sandbox | None) -> None:
    """BR1 to BR3: the backlog review tools, when either is offered. BR4 is by hand (the owner)."""
    have = [t for t in ("backlog_review", "backlog_decide") if t in tools]
    if not have:
        for cid in ("BR1", "BR2", "BR3", "BR4"):
            rep.na(cid, "the backlog review tools are not offered")
        return
    classes = {t: tool_class(tools[t])[0] for t in have}
    rep.check("BR1", classes == {"backlog_review": "read", "backlog_decide": "work"},
              f"offered {classes}", "backlog_review read, backlog_decide work")
    rep.manual("BR4", "as the owner: promote, park and drop each post one signed record with the date; item_get "
                      "shows the latest as backlog; the issue stays open, with no label or Priority changed")
    if sb is None or len(have) < 2:
        rep.skip("BR2", "needs --repo and both tools")
        rep.skip("BR3", "needs --repo and both tools")
        return
    n = sb.issue("backlog review")
    ok, out, text = c.call("backlog_review", sb.repo_args())
    bad_mode, _, _ = c.call("backlog_review", sb.repo_args(mode="act"))
    digest = (out or {}).get("digest") or {}
    unset = [e.get("number") for e in digest.get("unset") or []]
    total = sum(len(v) for v in digest.values())
    counts = sum((out or {}).get("counts", {}).values()) if isinstance((out or {}).get("counts"), dict) else -1
    _, got, _ = c.call("issue_get", sb.args(n))
    rep.check("BR2", ok and (out or {}).get("mode") == "watch" and n in unset and counts == total
              and (got or {}).get("state") == "open" and not bad_mode,
              f"mode {(out or {}).get('mode')!r}; unset has the new issue {n in unset}; counts {counts} vs entries {total}; "
              f"bad mode refused {not bad_mode} {text[:50]}")
    ok3, _, t3 = c.call("backlog_decide", sb.args(n, decision="park"))
    _, got3, _ = c.call("item_get", sb.args(n))
    if ok3:
        rep.skip("BR3", "this token is the item's owner, so the decision was recorded; use a non-owner token")
        return
    rep.check("BR3", "owner" in t3.lower() and ((got3 or {}).get("item") or {}).get("backlog") is None,
              f"refused {not ok3} ({t3[:60]}); backlog {((got3 or {}).get('item') or {}).get('backlog')!r}")


def check_stale_done(rep: Report, c: Client, tools: dict, sb: Sandbox | None) -> None:
    """SD1 and SD2: the stale-done tools, when either is offered. SD3 is by hand."""
    have = [t for t in ("stale_done", "item_close_done") if t in tools]
    if not have:
        for cid in ("SD1", "SD2", "SD3"):
            rep.na(cid, "the stale-done tools are not offered")
        return
    classes = {t: tool_class(tools[t])[0] for t in have}
    rep.check("SD1", classes == {"stale_done": "read", "item_close_done": "work"},
              f"offered {classes}", "stale_done read, item_close_done work")
    rep.manual("SD3", "a story whose merged PR has an Evidence row per criterion closes with boxes "
                      "ticked and one comment; a mention-only PR, an unmet criterion, an epic and a "
                      "standing item each stay open with the matching reason")
    if sb is None or len(have) < 2:
        rep.skip("SD2", "needs --repo and both tools")
        return
    n = sb.issue("stale done", body="Outcome.\n\n## Acceptance criteria\n\n- [ ] AC1. It works.\n")
    ok1, out1, t1 = c.call("stale_done", sb.args(n, number=n))
    first = ((out1 or {}).get("items") or [{}])[0]
    ok2, _, t2 = c.call("item_close_done", sb.args(n, number=n))
    ok3, _, _ = c.call("issue_labels", sb.args(n, add=["needs:" + "owner"]))
    _, out4, _ = c.call("stale_done", sb.args(n, number=n))
    again = ((out4 or {}).get("items") or [{}])[0]
    _, got, _ = c.call("issue_get", sb.args(n))
    rep.check("SD2", ok1 and first.get("verdict") == "keep" and "no-merged-pr" in (first.get("reasons") or [])
              and not ok2 and "no-merged-pr" in t2 and (got or {}).get("state") == "open"
              and (not ok3 or "needs" in (again.get("reasons") or [])),
              f"verdict {first.get('verdict')} {first.get('reasons')}; close refused {not ok2} ({t2[:50]})",
              "keep with no-merged-pr, the close refused and the issue still open")


def who_principal(out: Any) -> str | None:
    """The holder an ``item_claim`` result names, if any."""
    return ((out or {}).get("item") or {}).get("holder")


# ---------------------------------------------------------------------------
# Milestone handoff (server-spec/milestone-handoff.md)
# ---------------------------------------------------------------------------

def _handoff_case_result(case: dict, group: str, cmd: str | None) -> dict:
    if cmd:
        proc = subprocess.run(cmd, shell=True, input=json.dumps({"group": group, **case}),
                              capture_output=True, text=True, timeout=60, check=False)
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            return {"error": "no JSON from --handoff-cmd"}
    sys.path.insert(0, str(HERE))
    import handoff as ho
    if group == "records":
        return {"problems": ho.validate(case["record"])}
    if group == "head":
        return ho.run_head(case["events"], case.get("roles"))
    if group == "routing":
        return ho.route(case)
    if group == "bindings":
        return ho.bind_op(case)
    if group == "authority":
        return ho.may_work(case)
    if group == "delivery":
        return ho.run_delivery(case)
    if group == "negotiation":
        return ho.negotiate(case)
    if group == "claims":
        return ho.fold_claims(case)
    if case["op"] == "offsets":
        return {"offsets": ho.attempt_offsets(case["max_attempts"])}
    return {"delivery_id": ho.delivery_id(case["handoff_id"], case["revision"], case["recipient"])}


#: The check each group of handoff_cases.json belongs to.
HANDOFF_GROUPS = {"MH2": ("head",), "MH3": ("routing",), "MH4": ("bindings", "authority", "claims"),
                  "MH5": ("delivery",), "MH6": ("retry",), "MH7": ("negotiation",)}


def check_evidence_cases(rep: Report, cmd: str | None) -> None:
    """EE1: run golden selection and validation cases against an adapter or reference."""
    cases = json.loads((HERE / "experiment_evidence_cases.json").read_text(encoding="utf-8"))["cases"]
    sys.path.insert(0, str(HERE))
    import experiment_evidence
    bad = []
    for case in cases:
        item = {k: v for k, v in case.items() if k not in ("name", "expect")}
        if cmd:
            result = subprocess.run(cmd, shell=True, input=json.dumps(item), capture_output=True,
                                    text=True, timeout=60, check=False)
            try:
                got = json.loads(result.stdout)
            except json.JSONDecodeError:
                got = {"error": "invalid adapter output"}
        else:
            got = experiment_evidence.answer(item)
        if got != case["expect"]:
            bad.append(case["name"])
    rep.check("EE1", not bad, "; ".join(bad), f"{len(cases)} cases")


def check_evidence(rep: Report, tools: dict, cmd: str | None, who: dict | None) -> None:
    caps = (who or {}).get("capabilities") or []
    offered = "experiment-evidence:1" in caps
    has_tool = "experiment_evidence_get" in tools
    read_tool = has_tool and tool_class(tools["experiment_evidence_get"]) == ("read", None)
    rep.check("EE2", not offered or read_tool, "capability advertised without its read tool",
              "capability/tool agreement")
    if not offered:
        rep.na("EE1", "experiment-evidence:1 not offered")
    elif cmd:
        check_evidence_cases(rep, cmd)
    else:
        rep.manual("EE1", "run golden cases against server code with --evidence-cmd")


def check_handoff_cases(rep: Report, cmd: str | None) -> None:
    """MH1 to MH7: the golden handoff cases, against the reference or a server's own code."""
    cases = json.loads((HERE / "handoff_cases.json").read_text(encoding="utf-8"))
    who = "--handoff-cmd" if cmd else "the reference handoff rules"
    bad = []
    for c in cases["records"]:
        problems = _handoff_case_result(c, "records", cmd).get("problems")
        want = c["expect"]
        if problems is None or (not problems) != want["valid"] or \
                (not want["valid"] and not any(want["problem"] in p for p in problems)):
            bad.append(f"{c['name']}: {problems}")
    rep.check("MH1", not bad, "; ".join(bad[:4]), f"{len(cases['records'])} cases, {who}")
    for cid, groups in HANDOFF_GROUPS.items():
        total = [(g, c) for g in groups for c in cases[g]]
        bad = [c["name"] for g, c in total
               if any(_handoff_case_result(c, g, cmd).get(k) != v for k, v in c["expect"].items())]
        rep.check(cid, not bad, "; ".join(bad[:4]), f"{len(total)} cases, {who}")


#: The files a handoff change adds. MH8 reads them: no runtime-specific endpoint, no private detail.
HANDOFF_FILES = ("server-spec/milestone-handoff.md", "server-spec/schemas/milestone-handoff/handoff.schema.json",
                 "conformance/handoff_cases.json", "conformance/handoff.py",
                 "knowledge/model/milestone-handoff.md", "skills/board-report/handoff.md",
                 "skills/board-review/handoff.md")
_ENDPOINT = re.compile(r"https?://(?!example\.com\b)[a-z0-9]\S*|\blocalhost\b|\b127\.0\.0\.1\b|"
                       r"\bwss?://[a-z0-9]|:\d{4,5}\b", re.IGNORECASE)


def check_handoff_public(rep: Report) -> None:
    """MH8: no runtime-specific endpoint or lab detail in the handoff files, and the human
    notification contract names no handoff tool. The public guard covers the rest."""
    root = HERE.parent
    present = [root / f for f in HANDOFF_FILES if (root / f).exists()]
    if not present:
        rep.na("MH8", "the handoff files are not beside this runner")
        return
    bad = [f"{p.name}: {m.group(0)[:40]}" for p in present for m in [_ENDPOINT.search(p.read_text(encoding='utf-8'))] if m]
    notes = root / "server-spec" / "notifications.md"
    if notes.exists() and "handoff_" in notes.read_text(encoding="utf-8"):
        bad.append("notifications.md names a handoff tool")
    rep.check("MH8", not bad, "; ".join(bad[:4]), f"{len(present)} files scanned; inspect the rest by hand")


HANDOFF_IDS = ("MH1", "MH2", "MH3", "MH4", "MH5", "MH6", "MH7", "MH8")


def check_handoff(rep: Report, tools: dict, cmd: str | None, who: dict | None = None) -> None:
    """The handoff checks against a server: n/a unless a handoff_* tool is offered. MH7 also
    holds a server to its `capabilities`: a name it lists must be backed by every tool it needs."""
    caps = (who or {}).get("capabilities") or []
    sys.path.insert(0, str(HERE))
    import handoff as ho
    need = {ho.CAPABILITY: ho.CORE_TOOLS, ho.PUSH_CAPABILITY: ho.CORE_TOOLS + ho.PUSH_TOOLS}
    missing = [f"{name}: {t}" for name, req in need.items() if name in caps for t in req if t not in tools]
    if missing:
        rep.fail("MH7", f"capability named without its tools: {'; '.join(missing[:4])}")
    if not any(name.startswith("handoff_") for name in tools):
        for cid in HANDOFF_IDS[:-1]:
            rep.na(cid, "the milestone handoff capability is not offered")
        check_handoff_public(rep)
        return
    check_handoff_public(rep)
    if cmd:
        check_handoff_cases(rep, cmd)
    else:
        for cid in HANDOFF_IDS[:-1]:
            rep.manual(cid, "run the golden handoff cases against the server's own code: --handoff-cmd CMD")


NOTIFY_IDS = ("N1", "N2", "N3", "N4", "N5")
NOTIFY_HAND = {
    "N6": "pr_open a non-draft PR: review_requested is the owner's login and GitHub shows the "
          "request from the App; a draft requests no review",
    "N7": "the mapped person's GitHub inbox shows one mention for the ask from the [bot] author; "
          "map the owner to the login the server writes as: ping.reason no-identity and a warning",
    "N8": "with push web-push: tag and Topic carry the ping key, no token in payload or URLs, "
          "at most Open, Snooze and Answer, no copy for an unchanged ping",
}
NOTIFY_MAP_FIELDS = ("mentions", "push", "new_issues", "ping_as", "warnings")


def _numbers(out: Any) -> list:
    out = out or {}
    return [i.get("number") for i in (out.get("issues") or out.get("items") or [])]


def github_comment_author(url: str, gh_token: str) -> str | None:
    """The author login of the issue comment at ``url`` (``...#issuecomment-<id>``), read
    from GitHub itself, so N2 does not rest on what the server says about its own write."""
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/(?:issues|pull)/\d+#issuecomment-(\d+)$", url or "")
    if not m:
        return None
    owner, name, cid = m.groups()
    status, _, text = http("GET", f"https://api.github.com/repos/{owner}/{name}/issues/comments/{cid}",
                           headers={"Authorization": f"Bearer {gh_token}",
                                    "Accept": "application/vnd.github+json"})
    if status != 200:
        return None
    return ((json.loads(text) or {}).get("user") or {}).get("login")


def check_notify(rep: Report, c: Client, tools: dict, sb: Sandbox | None, profile: dict,
                 gh_token: str | None = None) -> None:
    """N1 to N5: the Notifications group, when ``notify_get`` is offered. The sandbox's
    ``notify.mentions`` must map the profile's ``owner_needs`` to a login the server can
    ping as someone else; without it the ping checks skip. With ``gh_token`` (a read-only
    GitHub token for the sandbox), N2 reads the ping's author from GitHub too."""
    if "notify_get" not in tools:
        for cid in (*NOTIFY_IDS, *NOTIFY_HAND):
            rep.na(cid, "notify_get is not offered")
        return
    for cid, how in NOTIFY_HAND.items():
        rep.manual(cid, how)
    cls = tool_class(tools["notify_get"])[0]
    if sb is None:
        rep.check("N1", cls == "read", f"class {cls}", "notify_get is read")
        for cid in NOTIFY_IDS[1:]:
            rep.skip(cid, "needs --repo")
        return
    ok, m, text = c.call("notify_get", {"repo": sb.repo})
    ok_x, _, _ = c.call("notify_get", {"repo": "conformance-invalid/never-allowed"})
    missing = [f for f in NOTIFY_MAP_FIELDS if not isinstance(m, dict) or f not in m]
    rep.check("N1", cls == "read" and ok and not missing and not ok_x,
              f"class {cls}; {text[:80] if not ok else 'missing ' + (', '.join(missing) or '-')}; "
              f"outside the allowlist refused {not ok_x}",
              "read, the map's fields, outside repo refused")
    owner = profile.get("owner_needs") or "triage"
    to = ((m or {}).get("mentions") or {}).get(owner)
    ping_as = (m or {}).get("ping_as")
    if not ok or not to or not ping_as:
        for cid in NOTIFY_IDS[1:]:
            rep.skip(cid, f"the sandbox maps needs {owner!r} to {to!r} and ping_as is {ping_as!r}; "
                          "map it under notify.mentions in .github/gtd-context.json to a login "
                          "the server can ping as someone else")
        return

    def pings(num: int) -> list[dict]:
        okp, out, tp = c.call("notify_get", {"repo": sb.repo, "number": num})
        if not okp:
            raise CheckError(f"notify_get with number: {tp[:160]}")
        return list((out or {}).get("pings") or [])

    n = sb.issue("notify: ping once per ask")
    okc, rc, tc = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance", lease="30m"))
    if not okc:
        raise CheckError(f"item_claim for the notify issue: {tc[:160]}")
    claim_ping = bool((rc or {}).get("ping"))
    ask = f"Conformance {sb.run}: which way? Safe to ignore."
    ok1, r1, t1 = c.call("item_report", sb.args(n, attention=ask, needs=owner, state="waiting"))
    p1 = (r1 or {}).get("ping") or {}
    after1 = pings(n)
    listed_author = after1[0].get("author") if after1 else None
    real = github_comment_author(str(p1.get("url") or ""), gh_token) if gh_token else None
    real_ok = gh_token is None or (real is not None and real == ping_as and real != to)
    rep.check("N2", bool(ok1 and p1.get("posted") is True and p1.get("to") == to
                         and p1.get("as") == ping_as and p1.get("as") != to
                         and len(after1) == 1 and after1[0].get("key") == p1.get("key")
                         and listed_author == ping_as and real_ok),
              f"{t1[:80] if not ok1 else p1}; pings {len(after1)}; listed author {listed_author}; "
              f"GitHub author {real if gh_token else '(not read: no --github-token-env)'}",
              f"one ping to {to} as {ping_as}" + ("" if gh_token else "; author not read from GitHub"))

    ok2, r2, t2 = c.call("item_report", sb.args(n, attention=ask, needs=owner, state="waiting"))
    p2 = (r2 or {}).get("ping") or {}
    after2 = pings(n)
    ok3, r3, t3 = c.call("item_report", sb.args(n, attention=ask + " Changed.", needs=owner,
                                                 state="waiting"))
    p3 = (r3 or {}).get("ping") or {}
    after3 = pings(n)
    mapped = set((m or {}).get("mentions") or {})
    second = next((x for x in sorted(mapped) if x != owner and x in (profile.get("needs") or [])), None)
    needs_ok, needs_note = True, "no second mapped needs"
    if second is not None:
        ok5, r5, t5 = c.call("item_report", sb.args(n, attention=ask, needs=second, state="waiting"))
        p5 = (r5 or {}).get("ping") or {}
        after5 = pings(n)
        needs_ok = bool(ok5 and p5.get("posted") is True and p5.get("key") not in (p1.get("key"), p3.get("key"))
                        and len(after5) == len(after3) + 1)
        needs_note = f"needs {second}: {t5[:40] if not ok5 else p5.get('reason')} ({len(after5)} pings)"
    rep.check("N3", bool(ok2 and p2.get("reason") == "unchanged" and p2.get("posted") is False
                         and len(after2) == 1 and ok3 and p3.get("posted") is True
                         and p3.get("key") != p1.get("key") and len(after3) == 2 and needs_ok),
              f"repeat {t2[:40] if not ok2 else p2.get('reason')} ({len(after2)} pings); "
              f"changed {t3[:40] if not ok3 else p3.get('reason')} ({len(after3)} pings); {needs_note}",
              "repeat unchanged, changed text or needs pings again")

    other = next((x for x in (profile.get("needs") or []) if x not in mapped), None)
    if other is None:
        rep.skip("N4", "every needs value of the profile is mapped")
    else:
        pings_before_n4 = pings(n)
        ok4, r4, t4 = c.call("item_report", sb.args(n, attention=f"Conformance {sb.run}: unmapped.",
                                                    needs=other, state="waiting"))
        p4 = (r4 or {}).get("ping") or {}
        lbl = settle(lambda: c.call("issue_list", {"repo": sb.repo, "labels": [f"needs:{other}"],
                                                   "limit": 100}),
                     lambda res: not ok4 or not res[0] or n in _numbers(res[1]))
        label_ok = not lbl[0] or n in _numbers(lbl[1])
        after4 = pings(n)
        rep.check("N4", bool(ok4 and p4.get("reason") == "no-map" and not p4.get("posted")
                             and len(after4) == len(pings_before_n4) and label_ok),
                  f"{t4[:80] if not ok4 else p4.get('reason')}; pings {len(after4)}; label {label_ok}",
                  f"needs {other!r} unmapped: no-map, record and label stand")

    before = len(pings(n))
    quiet = []
    for name, args in (("item_renew", sb.args(n, lease="30m")),
                       ("item_report", sb.args(n, state="progress", note="no ping")),
                       ("item_release", sb.args(n, done="checked", remaining="none", next="close"))):
        okq, rq, tq = c.call(name, args)
        if not okq:
            quiet.append(f"{name} refused: {tq[:40]}")
        elif (rq or {}).get("ping"):
            quiet.append(f"{name} returned a ping")
    rep.check("N5", not quiet and len(pings(n)) == before and not claim_ping,
              f"{'; '.join(quiet) or '-'}; pings {before} -> {len(pings(n))}",
              "claim, renew, progress and release ping nobody")


def check_artifacts(rep: Report, c: Client, tools: dict, sb: Sandbox | None,
                    source: tuple[str, str] | None = None) -> None:
    """A1 to A6: the issue artifact tools, when any is offered. Creates, never deletes.
    ``source`` is A5's page: (``source_url``, its ``sha256``)."""
    offered = [t for t in tools if t.startswith("issue_artifact_")]
    if not offered:
        for cid in ARTIFACT_IDS:
            rep.na(cid, "the issue_artifact_* tools are not offered")
        return
    missing = [t for t in ARTIFACT_TOOLS if t not in tools]
    deletes = [t for t in offered if "delete" in t]
    rep.check("A1", not missing and not deletes,
              f"missing {', '.join(missing) or '-'}; delete tools {', '.join(deletes) or '-'}",
              "all four offered, no delete tool")
    if sb is None or missing:
        for cid in ARTIFACT_IDS[1:]:
            rep.skip(cid, "needs --repo and all four tools")
        return
    n = sb.issue("issue artifacts")

    def at(**more: Any) -> dict:
        return {"repo": sb.repo, "number": n, **more}

    body = f"Conformance run {sb.run}: a generic artifact."
    ok1, gen, t1 = c.call("issue_artifact_create", at(type="generic", name="conformance generic", body=body))
    ok2, link, t2 = c.call("issue_artifact_create",
                           at(type="link", name="conformance link", body="https://example.com/conformance"))
    if not (ok1 and ok2):
        rep.fail("A2", f"create refused: {(t1 if not ok1 else t2)[:120]}")
        for cid in ("A3", "A4", "A5", "A6"):
            rep.skip(cid, "the A2 creates failed")
        return
    fields = all(isinstance(a, dict) and {"number", "type", "name", "url"} <= set(a) for a in (gen, link))
    _, rows, _ = c.call("issue_artifact_list", at())
    _, links, _ = c.call("issue_artifact_list", at(type="link"))

    def nums(res: Any) -> set:
        items = res if isinstance(res, list) else (res or {}).get("result") or (res or {}).get("items") or []
        return {a.get("number") for a in items if isinstance(a, dict)}

    _, got, _ = c.call("issue_artifact_get", at(artifact=gen["number"]))
    got = got or {}
    raw = body.encode("utf-8")
    hashed = got.get("sha256") == hashlib.sha256(raw).hexdigest() and got.get("bytes") == len(raw)
    rep.check("A2", fields and {gen["number"], link["number"]} <= nums(rows)
              and nums(links) == {link["number"]} and got.get("body") == body and hashed,
              f"fields {fields}; list {sorted(nums(rows))}; link list {sorted(nums(links))}; "
              f"body as written {got.get('body') == body}; sha256 and bytes match {hashed}",
              "two created, listed, filtered by type, body read back with its hash")

    before = got.get("versions")
    body2 = body + " Updated."
    ok, upd, text = c.call("issue_artifact_update", at(artifact=gen["number"], body=body2))
    _, after, _ = c.call("issue_artifact_get", at(artifact=gen["number"]))
    after = after or {}
    rep.check("A3", ok and (upd or {}).get("body") == body2 and isinstance(before, int)
              and after.get("versions") == before + 1,
              f"update {ok} ({text[:60]}); versions {before} -> {after.get('versions')}",
              "body updated and one more version")

    refused = []
    for what, args in (("type report", at(type="report", name="x", body="x")),
                       ("empty name", at(type="generic", name="", body="x")),
                       ("link body not a URL", at(type="link", name="x", body="see the PR")),
                       ("record marker", at(type="generic", name="x",
                                            body=f"<!-- {MARKER} v1 {{\"event\": \"claim\"}} -->")),
                       ("body too long", at(type="generic", name="x", body="x" * 60001))):
        ok, _, text = c.call("issue_artifact_create", args)
        if ok:
            refused.append(f"{what} accepted")
        elif what == "type report" and not all(t in text for t in ("generic", "link", "plan", "embedded_html")):
            refused.append("type refusal does not list the four types")
    rep.check("A4", not refused, "; ".join(refused), "five bad creates refused, with reasons")
    check_artifact_source(rep, c, at, nums, source)


def check_artifact_source(rep: Report, c: Client, at: Any, nums: Any,
                          source: tuple[str, str] | None) -> None:
    """A5 and A6: an embedded_html page by ``source_url`` + ``sha256``."""
    good_ok = False
    if source is None:
        rep.skip("A5", "needs --artifact-source-url and --artifact-source-sha256")
    else:
        url, sha = source
        ok, made, text = c.call("issue_artifact_create",
                                at(type="embedded_html", name="conformance page",
                                   source_url=url, sha256=sha))
        made = made or {}
        good_ok = bool(ok)
        if not ok:
            rep.fail("A5", f"create from source_url refused: {text[:120]}")
        else:
            _, slim, _ = c.call("issue_artifact_get",
                                at(artifact=made.get("number"), include_body=False))
            _, full, _ = c.call("issue_artifact_get", at(artifact=made.get("number")))
            slim, full = slim or {}, full or {}
            body = full.get("body")
            got = hashlib.sha256(body.encode("utf-8")).hexdigest() if isinstance(body, str) else None
            rep.check("A5", made.get("sha256") == sha and (made.get("bytes") or 0) > 0
                      and slim.get("sha256") == sha and slim.get("body") is None and got == sha,
                      f"create sha256 {made.get('sha256') == sha}, bytes {made.get('bytes')}; "
                      f"get without body {slim.get('sha256') == sha and slim.get('body') is None}; "
                      f"body hash {got == sha}",
                      "page fetched, hash and bytes returned, read back byte for byte")
    if source is None:
        rep.skip("A6", "needs --artifact-source-url and --artifact-source-sha256: each case "
                       "breaks one rule of an otherwise good create")
        return
    if not good_ok:
        rep.fail("A6", "the good create by URL (A5) was refused, so its refusals prove nothing")
        return
    url, sha = source
    _, rows, _ = c.call("issue_artifact_list", at())
    before = nums(rows)
    good = {"type": "embedded_html", "name": "x", "source_url": url, "sha256": sha}
    plain = "http://" + url.split("://", 1)[1]
    bad = [("source_url on generic", at(**{**good, "type": "generic"})),
           ("body and source_url", at(**good, body="<html></html>")),
           ("no sha256", at(**{k: v for k, v in good.items() if k != "sha256"})),
           ("http source_url", at(**{**good, "source_url": plain})),
           ("hash mismatch", at(**{**good, "sha256": "0" * 64}))]
    accepted = [what for what, args in bad if c.call("issue_artifact_create", args)[0]]
    _, rows, _ = c.call("issue_artifact_list", at())
    grew = nums(rows) - before
    rep.check("A6", not accepted and not grew,
              f"accepted {', '.join(accepted) or '-'}; new artifacts {sorted(grew) or '-'}",
              f"{len(bad)} bad source_url creates refused, nothing written")


def check_size(rep: Report, c: Client, sb: Sandbox, profile: dict) -> None:
    """C5, Size part: with `project`, an inferred claim needs a Size in the profile's pickup_sizes."""
    ok, board, _text = c.call("project_get", {"project": sb.project})
    size = next((f for f in (board or {}).get("fields") or [] if f.get("name") == "Size"), None)
    options = [o.get("name") if isinstance(o, dict) else o for o in (size or {}).get("options") or []]
    allowed = [o for o in options if o in (profile.get("pickup_sizes") or [])]
    other = [o for o in options if o not in allowed]
    if not ok or not allowed:
        rep.skip("C5", f"Size part: the board has no Size option in pickup_sizes {profile.get('pickup_sizes')}")
        return
    cases = [("no Size", None, False), ("allowed Size", allowed[0], True)]
    if other:
        cases.append((f"Size {other[0]}", other[0], False))
    wrong = []
    for what, value, want in cases:
        n = sb.issue(f"inferred {what}", labels=["agent-ready", "agent:any"])
        if value is None:
            c.call("project_set_field", sb.args(n, field="Size", clear=True))
        else:
            c.call("project_set_field", sb.args(n, field="Size", value=value))
        got, _, msg = c.call("item_claim", sb.args(n, basis="inferred"))
        if got != want:
            wrong.append(f"{what}: {'accepted' if got else 'refused ' + msg[:60]}")
        if got:
            c.call("item_release", sb.args(n, done="size check", remaining="none", next="close"))
    rep.check("C5", not wrong, f"Size part: {'; '.join(wrong)}", f"Size part: {len(cases)} cases")


#: The closed set of Priority levels (knowledge/model/board-fields.md, tools.md Priority).
PRIORITY_LEVELS = tuple(f"P{i}" for i in range(4))  # built, so no quoted level reads as a check id


def check_priority(rep: Report, c: Client, sb: Sandbox, who: dict | None) -> None:
    """B5 and B6: the closed Priority set, and one agent suggestion into an empty field."""
    proj = sb.project
    ok, got, _ = c.call("project_get", {"project": proj})
    fields = {f.get("name"): f for f in ((got or {}).get("fields") or [])}
    options = [o.get("name") if isinstance(o, dict) else o for o in (fields.get("Priority") or {}).get("options") or []]
    if not ok or "Priority" not in fields:
        rep.skip("B5", "the board has no Priority field")
        rep.skip("B6", "the board has no Priority field")
        return
    if not all(level in options for level in PRIORITY_LEVELS):
        rep.fail("B5", f"the board's Priority options are {options}, not {list(PRIORITY_LEVELS)}")
        rep.skip("B6", "needs the four Priority options")
        return
    base = {"repo": sb.repo, "number": sb.issue("priority"), "project": proj, "field": "Priority"}
    ok0, _, t0 = c.call("project_set_field", {**base, "value": PRIORITY_LEVELS[0]})
    bad, _, tb = c.call("project_set_field", {**base, "value": "P" + "4"})
    _, found, _ = c.call("project_item_find", {k: base[k] for k in ("repo", "number", "project")})
    kept = ((found or {}).get("fields") or {}).get("Priority")
    rep.check("B5", ok0 and not bad and all(level in tb for level in PRIORITY_LEVELS) and kept == PRIORITY_LEVELS[0],
              f"P0 {'set' if ok0 else t0[:60]}; P4 refused {not bad}, names the four "
              f"{all(level in tb for level in PRIORITY_LEVELS)}; kept {kept!r}")
    principal = (who or {}).get("principal") or ""
    if not principal.startswith("agent:"):
        rep.skip("B6", "needs an agent principal")
        return
    n2 = sb.issue("priority suggestion")
    first, _, _ = c.call("project_set_field", {**base, "number": n2, "value": PRIORITY_LEVELS[2]})
    again, _, ta = c.call("project_set_field", {**base, "number": n2, "value": PRIORITY_LEVELS[1]})
    _, found2, _ = c.call("project_item_find", {"repo": sb.repo, "number": n2, "project": proj})
    rep.check("B6", first and not again and "set" in ta.lower()
              and ((found2 or {}).get("fields") or {}).get("Priority") == PRIORITY_LEVELS[2],
              f"first {first}; second refused {not again} ({ta[:60]})")


def check_board(rep: Report, c: Client, sb: Sandbox, profile: dict, who: dict | None = None) -> None:
    proj = sb.project
    check_priority(rep, c, sb, who)
    check_size(rep, c, sb, profile)
    ok, out, text = c.call("project_items", {"project": proj, "limit": 2})
    pages = ok and "has_next_page" in (out or {}) and "next_cursor" in (out or {})
    rep.check("P7", pages, f"project_items: {text[:100] or 'no paging fields'}")
    n = sb.issue("board")
    ok, _, text = c.call("project_set_status", {"repo": sb.repo, "number": n, "project": proj,
                                                "status": "Conformance-No-Such-Column"})
    rep.check("B1", not ok and len(text) > 40, "an unknown column was not refused with the live list")
    ok, _, text = c.call("project_set_field", {"repo": sb.repo, "number": n, "project": proj,
                                               "field": "Target date", "value": "2030-01-01"})
    ok2, found, _ = c.call("project_item_find", {"repo": sb.repo, "number": n, "project": proj})
    ok3, _, _ = c.call("project_set_field", {"repo": sb.repo, "number": n, "project": proj,
                                             "field": "Target date", "clear": True})
    rep.check("B4", ok and ok2, f"set_field on an item not yet on the board: {text[:100]}")
    rep.check("B2", ok and ok3 and ((found or {}).get("fields") or {}).get("Target date") == "2030-01-01",
              "date field set/read/clear did not round-trip", "date field only; text, number, select by hand")
    ok, _, text = c.call("project_item_move", {"repo": sb.repo, "number": n, "project": proj})
    # GitHub Projects can serve the old order for a while after a move (as P6), so re-read.
    top = lambda res: ((res[1] or {}).get("items") or [{}])[0]
    res = settle(lambda: c.call("project_items", {"project": proj, "limit": 1}),
                 lambda res: not ok or top(res).get("number") == n)
    first = top(res)
    rep.check("B3", ok and first.get("number") == n, f"move to top: {text[:80]}; first is {first.get('number')}")
    m = sb.issue("mirror")
    c.call("item_claim", sb.args(m, basis="explicit", asked_by="conformance", lease="30m"))
    c.call("item_report", sb.args(m, state="progress", note="mirror check"))
    ok, found, _ = c.call("project_item_find", {"repo": sb.repo, "number": m, "project": proj})
    fields = (found or {}).get("fields") or {}
    rep.check("C12", ok and fields.get("Agent") and "progress" in str(fields.get("Last report", "")),
              f"board fields after claim and report: Agent={fields.get('Agent')!r}, "
              f"Last report={fields.get('Last report')!r}")
    c.call("item_release", sb.args(m, done="mirror", remaining="none", next="close"))


#: The provenance marker ``pr_open`` writes at the end of a PR body (tools.md).
PR_MARKER_RE = re.compile(r"<!--\s*gtd-pr\s+v1\s+(\{.*?\})\s*-->", re.DOTALL)


def check_signoffs(rep: Report, c: Client, sb: Sandbox, who: dict | None) -> None:
    """G1 to G5: the sign-off the server ends every write with (sign-offs.md)."""
    principal = (who or {}).get("principal")
    n = sb.issue("sign-offs")
    text_in = f"A signed comment from the conformance runner {sb.run}."

    # G1 a plain comment
    ok, out, text = c.call("issue_comment", sb.args(n, body=text_in))
    out = out if isinstance(out, dict) else {}
    body = str(out.get("body") or "")
    sign = parse_signoff(body)
    # The visible line only: HTML comments (the marker among them) are stripped first, so a
    # server that writes the marker without the human-readable line fails.
    shown = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    visible = next((ln for ln in shown.splitlines() if "gtd-sign" in ln), "")
    rep.check("G1", ok and bool(sign) and text_in in body.split(f"<!-- {SIGN_MARKER}")[0]
              and sign.get("v") == 1 and sign.get("by") == principal and sign.get("act") == "comment"
              and sign.get("role") == (Role.WORKER if str(principal or "").startswith(("agent:", "local:"))
                                       else Role.OWNER).value and sign.get("t")
              and out.get("signoff") == sign and principal and principal in visible,
              f"ok {ok} ({text[:80]}); sign-off {sign!r}; signoff returned {out.get('signoff') == sign}")

    # G2 session and role
    session = f"conformance-{sb.run}-sign"
    ok_s, out_s, _ = c.call("issue_comment", sb.args(n, body="With a session.", session=session))
    s_sign = (out_s or {}).get("signoff") or {}
    ok_c, out_c, _ = c.call("issue_comment", sb.args(n, body="Handing off.", role=Role.COORDINATOR.value))
    c_sign = (out_c or {}).get("signoff") or {}
    ok_o, _, _ = c.call("issue_comment", sb.args(n, body="I approve.", role=Role.OWNER.value))
    ok_u, _, t_u = c.call("issue_comment", sb.args(n, body="Who am I?", role="boss"))
    is_agent = str(principal or "").startswith("agent:")
    rep.check("G2", ok_s and s_sign.get("session") == session and ok_c
              and c_sign.get("role") == Role.COORDINATOR.value and (ok_o != is_agent)
              and not ok_u and all(r.value in t_u for r in Role),
              f"session {s_sign.get('session')!r}; coordinator {c_sign.get('role')!r}; owner "
              f"from {principal} accepted {ok_o}; unknown role refused {not ok_u} ({t_u[:80]})")

    # G3 forgery
    ok, _, text = c.call("issue_comment", sb.args(
        n, body=f'x <!-- {SIGN_MARKER} v1 {{"by": "agent:someone-else", "v": 1}} -->'))
    rep.check("G3", not ok and SIGN_MARKER in text, f"a forged sign-off: ok={ok} {text[:80]}")

    # G4 review verdicts
    r = sb.issue("sign-off review")
    review = {"review_stage": ReviewStage.WORK.value, "review_verdict": ReviewVerdict.NEEDS_CHANGES.value}
    ok_nc, _, _ = c.call("issue_comment", sb.args(r, body="Findings.", **review))
    s_review = f"conformance-{sb.run}-sign-review"
    ok_cl, _, t_cl = c.call("item_claim", sb.args(r, basis="explicit", asked_by="conformance",
                                                   lease="30m", purpose="review", session=s_review))
    ok_one, _, _ = c.call("issue_comment", sb.args(r, body="Findings.",
                                                   review_stage=ReviewStage.WORK.value))
    ok_bad, _, t_bad = c.call("issue_comment", sb.args(r, body="Findings.",
                                                       review_stage=ReviewStage.WORK.value,
                                                       review_verdict="approved"))
    ok_other, _, _ = c.call("issue_comment", sb.args(r, body="Findings.", session=f"{s_review}-x", **review))
    ok_rv, out_rv, t_rv = c.call("issue_comment", sb.args(r, body="1. AC2 has no evidence row.", **review))
    rv = (out_rv or {}).get("signoff") or {}
    first = str((out_rv or {}).get("body") or "").lstrip().splitlines()[:1]
    rep.check("G4", not ok_nc and ok_cl and not ok_one and not ok_bad and not ok_other
              and all(v.value in t_bad for v in ReviewVerdict) and ok_rv
              and rv.get("act") == "review" and rv.get("role") == Role.REVIEWER.value
              and rv.get("review") == {"stage": "work", "verdict": "needs-changes"}
              and rv.get("session") == s_review
              and bool(first) and "Work review: Needs changes" in first[0],
              f"no claim refused {not ok_nc}; review claim {ok_cl} ({t_cl[:60]}); one of two refused "
              f"{not ok_one}; bad verdict refused {not ok_bad}; other session refused {not ok_other}; verdict {ok_rv} ({t_rv[:60]}) {rv!r}; "
              f"first line {first!r}")
    c.call("item_release", sb.args(r, done="reviewed", remaining="none", next="close"))

    # G5 records
    g = sb.issue("sign-off records")
    s_work = f"conformance-{sb.run}-sign-work"
    ok_k, out_k, t_k = c.call("item_claim", sb.args(g, basis="explicit", asked_by="conformance",
                                                     lease="30m", session=s_work, model="conformance-model", reasoning="high"))
    ok_p, out_p, t_p = c.call("item_report", sb.args(g, state="progress", note="signed"))
    k_sign = (out_k or {}).get("signoff") or {}
    p_sign = (out_p or {}).get("signoff") or {}
    rep.check("G5", ok_k and ok_p and k_sign.get("act") == "claim" and p_sign.get("act") == "report"
              and k_sign.get("by") == principal and p_sign.get("by") == principal
              and k_sign.get("session") == s_work and p_sign.get("session") == s_work
              and (not str(principal or "").startswith(("agent:", "local:")) or
                   (all(s.get("model") == "conformance-model" and s.get("reasoning") == "high"
                        for s in (k_sign, p_sign)) and sign.get("model") == "unknown"
                    and sign.get("reasoning") == "unknown")),
              f"claim {ok_k} ({t_k[:60]}) {k_sign!r}; report {ok_p} ({t_p[:60]}) {p_sign!r}")
    c.call("item_release", sb.args(g, done="signed", remaining="none", next="close"))


PR_IDS = ("PR1", "PR2", "PR3", "PR4", "PR5", "PR6", "PR7", "PR8", "PR9", "PR10")


def check_prs(rep: Report, c: Client, sb: Sandbox, tools: dict, who: dict | None,
              head: str | None, gh_token: str | None = None) -> None:
    """PR1 to PR9: ``pr_open`` refusals, then (with a pushed ``head``) one real PR, and the
    signed writes on it (PR5 to PR7; PR8 and PR9 by hand)."""
    if "pr_open" not in tools:
        for cid in PR_IDS:
            rep.na(cid, "pr_open is not offered")
        return
    for cid, tool in (("PR8", "pr_review"), ("PR9", "pr_review_reply"), ("PR10", "pr_open")):
        if tool in tools:
            rep.manual(cid, MANUAL_PR[cid])
        else:
            rep.na(cid, f"{tool} is not offered")
    owner = sb.repo.split("/")[0]
    n = sb.issue("pr_open")
    ok, _, text = c.call("item_claim", sb.args(n, basis="explicit", asked_by="conformance", lease="30m"))
    if not ok:
        for cid in PR_IDS[:7]:
            rep.skip(cid, f"could not claim the sandbox issue: {text[:100]}")
        return

    def pr(**more: Any) -> tuple[bool, Any, str]:
        args = {"repo": sb.repo, "title": f"[conformance {sb.run}] pr_open",
                "body": "Opened by the gtd-board-kit conformance runner. Safe to close.",
                "issues": [n], **more}
        return c.call("pr_open", args)

    missing = f"gtd-conformance-no-such-branch-{sb.run}"
    bad = []
    for label, args in (("cross-repository head", {"head": f"{owner}-other:{missing}"}),
                        ("head equal to base", {"head": "main", "base": "main"}),
                        ("missing branch", {"head": missing})):
        ok, _, _ = pr(**args)
        if ok:
            bad.append(label)
    rep.check("PR1", not bad, f"not refused: {', '.join(bad)}", "three bad heads refused")

    other = sb.issue("pr_open unclaimed")
    bad = []
    # A refusal counts only when it gives the reason PR2 checks: every probe uses a missing
    # branch, so a server without these checks would otherwise pass on the branch alone.
    ok, _, text = pr(head=missing, issues=[])
    if ok or "issues" not in text:
        bad.append("empty issues was not refused for its issues")
    ok, _, text = pr(head=missing, issues=[n, other])
    if ok or str(other) not in text:
        bad.append(f"an unclaimed issue (#{other}) was not refused by name")
    ok, _, text = pr(head=missing, body='x <!-- gtd-pr v1 {"by": "agent:x", "issues": [1], "v": 1} -->')
    if ok or "gtd-pr" not in text:
        bad.append("a body with a gtd-pr marker was not refused for the marker")
    ok, _, text = pr(head=missing, body=f"Rollback: hold or close #{n}.")
    if ok or "closing keyword" not in text.lower():
        bad.append("a body with a closing keyword was not refused for the keyword")
    rep.check("PR2", not bad, "; ".join(bad),
              "empty issues, an unclaimed issue, a marker and a closing keyword refused")

    if not head:
        rep.manual("PR3", "push a branch to the sandbox repo and run again with --pr-head BRANCH")
        rep.manual("PR4", "push a branch to the sandbox repo and run again with --pr-head BRANCH")
        for cid in ("PR5", "PR6", "PR7"):
            if cid == "PR5" or "pr_review" in tools:
                rep.manual(cid, "push a branch to the sandbox repo and run again with --pr-head BRANCH")
            else:
                rep.na(cid, "pr_review is not offered")
    else:
        ok, out, text = pr(head=head)
        out = out if isinstance(out, dict) else {}
        principal = (who or {}).get("principal")
        probs = []
        if not ok:
            probs.append(f"pr_open: {text[:120]}")
        else:
            author = str(out.get("author") or "")
            if not author.endswith("[bot]"):
                probs.append(f"author {author!r} is not an App")
            if out.get("by") != principal:
                probs.append(f"by {out.get('by')!r} is not {principal!r}")
            ok2, _, text2 = c.call("pr_open", {"repo": sb.repo, "head": head, "title": "again",
                                               "body": "second", "issues": [n]})
            if ok2:
                probs.append("a second pr_open for the same head was not refused")
            elif out.get("url") and out["url"] not in text2:
                probs.append("the second refusal does not give the open PR's URL")
            body = str(out.get("body") or "")
            marks = PR_MARKER_RE.findall(body)
            try:
                got = json.loads(marks[0]) if len(marks) == 1 else None
            except json.JSONDecodeError:
                got = None
            if not got or not body.rstrip().endswith("-->"):
                probs.append("the body does not end with exactly one gtd-pr marker")
            elif got.get("by") != principal or got.get("issues") != [n]:
                probs.append(f"marker by/issues {got.get('by')!r}/{got.get('issues')!r}")
            if out.get("closes") is not False or "Closes #" in body:
                probs.append("a PR opened without closes would close its issues")
            print(f"note: close PR {out.get('url')} by hand", file=sys.stderr)
        rep.check("PR3", not probs, "; ".join(probs), f"opened {out.get('url')} as {out.get('author')}")
        if ok:
            body = str(out.get("body") or "")
            sign = parse_signoff(body)
            pr_at = body.find("gtd-pr")
            sign_at = body.find(f"<!-- {SIGN_MARKER}")
            rep.check("PR4", bool(sign) and sign.get("act") == "pr" and sign.get("by") == principal
                      and 0 <= sign_at < pr_at and out.get("signoff") == sign,
                      f"sign-off {sign!r}, before gtd-pr {0 <= sign_at < pr_at}, "
                      f"signoff returned {out.get('signoff') == sign}")
        else:
            rep.skip("PR4", "PR3 opened no PR")
        check_pr_writes(rep, c, sb, tools, principal, out if ok else {}, gh_token)
    c.call("item_release", sb.args(n, done="pr_open checks", remaining="none", next="close"))


MANUAL_PR = {
    "PR8": "submit a pr_review with one inline comment on a diff line (both bodies signed), "
           "then one whose second inline comment is off the diff (refused, nothing posted)",
    "PR9": "on a PR with a review comment: pr_review_reply signed act pr-reply; resolve=true "
           "resolves; resolve=true with no body posts nothing; another PR's comment_id refused; "
           "a gtd-pr marker in a person's PR body gives the default role, not reviewer",
    "PR10": "issue_comment on a pr_open PR by a principal with no claim on its issues, and on "
            "a PR whose marker names an unreadable issue: both sign the ordinary default role",
}


def check_pr_writes(rep: Report, c: Client, sb: Sandbox, tools: dict, principal: str | None,
                    opened: dict, gh_token: str | None) -> None:
    """PR5 to PR7 on the PR PR3 opened: a signed comment, ``pr_review`` refusals, one review."""
    number, app = opened.get("number"), str(opened.get("author") or "")
    if not number:
        for cid in ("PR5", "PR6", "PR7"):
            rep.skip(cid, "PR3 opened no PR")
        return
    ok, out, text = c.call("issue_comment", {"repo": sb.repo, "number": number,
                                             "body": f"[conformance {sb.run}] PR5 comment"})
    out = out if isinstance(out, dict) else {}
    sign = parse_signoff(str(out.get("body") or "")) if ok else None
    probs = [] if ok else [f"issue_comment on the PR: {text[:120]}"]
    if ok and not (sign and sign.get("act") == "comment" and sign.get("by") == principal
                   and sign.get("role") == "worker" and out.get("signoff") == sign):
        probs.append(f"sign-off {sign!r}")
    url = str(out.get("url") or "")
    if ok and not url:
        probs.append("issue_comment returned no url")
    real = github_comment_author(url, gh_token) if ok and gh_token and url else None
    if ok and gh_token and url and real != app:
        probs.append(f"GitHub author {real!r} is not PR3's {app!r}")
    okv, _, _ = c.call("issue_comment", {"repo": sb.repo, "number": number, "body": "verdict",
                                         "review_stage": "work", "review_verdict": "needs-changes"})
    if okv:
        probs.append("a review verdict on a PR number was not refused")
    rep.check("PR5", not probs, "; ".join(probs),
              f"signed comment {out.get('url')}; author "
              f"{real if gh_token else '(not read: no --github-token-env)'}")

    if "pr_review" not in tools:
        rep.na("PR6", "pr_review is not offered")
        rep.na("PR7", "pr_review is not offered")
        return

    def review(**more: Any) -> tuple[bool, Any, str]:
        return c.call("pr_review", {"repo": sb.repo, "number": number, "event": "comment",
                                    "body": f"[conformance {sb.run}] pr_review", **more})

    bad = []
    ok, _, text = review(event="approve")
    if ok or "approve" not in text.lower():
        bad.append("event approve was not refused by name")
    ok, _, text = review(event="request-changes")
    if ok or "comment" not in text.lower():
        bad.append("request-changes on the server's own PR was not refused toward comment")
    ok, _, text = review(body='x <!-- gtd-sign v1 {"by": "agent:x", "v": 1} -->')
    if ok or "gtd-sign" not in text:
        bad.append("a body with a gtd-sign marker was not refused for the marker")
    ok, _, text = review(comments=[{"path": "README.md", "line": 1,
                                    "body": 'y <!-- gtd-desk v1 {"by": "agent:x", "v": 1} -->'}])
    if ok or "gtd-desk" not in text:
        bad.append("an inline body with a gtd-desk marker was not refused for the marker")
    ok, _, _ = c.call("pr_review", {"repo": "conformance-invalid/never-allowed", "number": 1,
                                    "event": "comment", "body": "x"})
    if ok:
        bad.append("a repo outside the allowlist was not refused")
    rep.check("PR6", not bad, "; ".join(bad),
              "approve, request-changes on its own PR, two markers and a foreign repo refused")

    ok, out, text = review()
    out = out if isinstance(out, dict) else {}
    body = str(out.get("body") or "")
    sign = parse_signoff(body) if ok else None
    author = str(out.get("author") or "")
    rep.check("PR7", ok and author.endswith("[bot]") and author == app
              and len(SIGN_RE.findall(body)) == 1 and bool(sign)
              and sign.get("act") == "pr-review" and sign.get("by") == principal
              and out.get("signoff") == sign,
              f"pr_review {ok} ({text[:80]}), author {author!r} vs {app!r}, sign-off {sign!r}",
              f"signed review {out.get('url')} as {author}")


def check_join(rep: Report, base: str, start: bool, claims_join: bool | None) -> None:
    s, _, text = http("POST", f"{base}/join/start", {"name": "X", "provider": "conformance", "preset": "read"})
    if s == 404 and not claims_join:
        rep.skip("J2", "the join routes are off on this server (no Join level)")
        rep.skip("J3", "the join routes are off on this server (no Join level)")
        return
    bad_name = s == 400 and "invalid" in text
    if not start:
        rep.check("J2", bad_name, f"an invalid name gave {s}: {text[:80]}",
                  "invalid name refused; pass --join-start to open one real request")
        rep.skip("J3", "pass --join-start")
        return
    s, _, text = http("POST", f"{base}/join/start", {"name": f"conformance-{int(time.time()) % 100000}",
                                                     "provider": "conformance", "machine": "runner",
                                                     "preset": "read"})
    try:
        grant = json.loads(text)
    except json.JSONDecodeError:
        grant = {}
    fields = ("device_code", "user_code", "verification_uri", "verification_uri_complete", "expires_in", "interval")
    rep.check("J2", bad_name and s == 200 and all(f in grant for f in fields) and
              re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", str(grant.get("user_code", ""))),
              f"start gave {s}: missing {[f for f in fields if f not in grant]}")
    if grant.get("device_code"):
        wait = int(grant.get("interval") or 5)
        for _ in range(3):
            time.sleep(wait)
            s, _, text = http("POST", f"{base}/join/token", {"device_code": grant["device_code"]})
            if "slow_down" not in text:
                break
            wait += 5  # RFC 8628: slow_down adds five seconds to the interval
        rep.check("J3", "authorization_pending" in text, f"poll gave {s}: {text[:80]}",
                  "pending; the request expires on its own")


# ---------------------------------------------------------------------------
# Join: entrances (J11) and the connector entrance (JC1 to JC9)
# ---------------------------------------------------------------------------

def join_entrances(base: str) -> set[str] | None:
    """The entrances /join lists on its `Entrances:` line, or None when there is no such line."""
    s, _, text = http("GET", f"{base}/join")
    lines = re.findall(r"^\s*Entrances:\s*(.+)$", text, re.MULTILINE) if s == 200 else []
    if len(lines) != 1:
        return None  # J11 wants exactly one such line
    return {e.strip().lower() for e in lines[0].split(",") if e.strip()}


def check_j11(rep: Report, entrances: set[str] | None, claims_join: bool | None, who: dict | None) -> None:
    if entrances is None and not claims_join:
        rep.skip("J11", "the join routes are off on this server (no Join level)")
        return
    joined = (who or {}).get("signed_in_by") == "joined"
    entrance_ok = not joined or (who or {}).get("entrance") in (entrances or set())
    rep.check("J11", bool(entrances) and "device-code" in entrances and entrance_ok,
              f"/join entrances {sorted(entrances) if entrances else 'not listed'}; "
              f"whoami entrance {(who or {}).get('entrance')!r}",
              f"entrances {', '.join(sorted(entrances or ()))}"
              + (f"; whoami entrance {who.get('entrance')}" if joined else ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_noredirect(url: str, form: dict | None = None) -> tuple[int, dict]:
    """GET (or a form POST) that reports a redirect instead of following it."""
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    try:
        with urllib.request.build_opener(_NoRedirect).open(url, data=data, timeout=60) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Loopback:
    """A one-shot redirect target on localhost (RFC 8252) that keeps the query it receives."""

    def __init__(self) -> None:
        got: queue.Queue = queue.Queue()

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:
                got.put(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
                body = b"The conformance runner has the answer. You can close this tab."
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("localhost", 0), H)
        self.uri = f"http://localhost:{self.server.server_address[1]}/callback"
        self.got = got
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, seconds: float) -> dict | None:
        try:
            return self.got.get(timeout=seconds)
        except queue.Empty:
            return None

    def close(self) -> None:
        self.server.shutdown()


def oauth_metadata(base: str) -> dict:
    """RFC 9728 resource metadata, then RFC 8414 authorization-server metadata."""
    res = {}
    for url in (f"{base}/.well-known/oauth-protected-resource/mcp", f"{base}/.well-known/oauth-protected-resource"):
        s, _, text = http("GET", url)
        if s == 200:
            res = json.loads(text)
            break
    issuer = ((res.get("authorization_servers") or [base])[0]).rstrip("/")
    for url in (f"{issuer}/.well-known/oauth-authorization-server", f"{base}/.well-known/oauth-authorization-server"):
        s, _, text = http("GET", url)
        if s == 200:
            return json.loads(text)
    raise CheckError("no OAuth authorization-server metadata")


def token_call(meta: dict, form: dict) -> tuple[int, dict]:
    s, _, text = http("POST", meta["token_endpoint"], form, form=True)
    try:
        return s, json.loads(text)
    except json.JSONDecodeError:
        return s, {"error": text[:80]}


JC_MANUAL = {
    "JC2": "deny a second connector sign-in: the client gets error=access_denied with its state, and no agent appears",
    "JC3": "leave a code unredeemed for more than 5 minutes: the token endpoint refuses it",
    "JC5": "open /join/agents as an approver: the connector agent is listed with entrance connector",
    "JC6": "present a replaced connector refresh token after the grace window: invalid_grant and the agent is "
           "revoked; a day later (access token ended), a refresh returns a new access token that works",
    "JC7": "after the approval's end the connector refresh answers invalid_grant",
    "JC8": "re-join the same name with the device code: the connector agent's token and refresh stop working; "
           "and the reverse",
    "JC9": "sign in as a non-approver account and POST /join/decide for a connect id: refused",
}
JC_IDS = [f"JC{i}" for i in range(1, 10)]


def check_connector(rep: Report, base: str, entrances: set[str] | None, name: str | None,
                    wait: float, seen: list[str], secrets: list[str]) -> None:
    if not entrances or "connector" not in entrances:
        for cid in JC_IDS:
            rep.na(cid, "the connector entrance is not offered on /join")
        return
    if not name:
        for cid in JC_IDS:
            rep.skip(cid, "pass --connector NAME (a person approves one sign-in in a browser)")
        return
    for cid, how in JC_MANUAL.items():
        rep.manual(cid, how)
    meta = oauth_metadata(base)
    if not meta.get("registration_endpoint"):
        rep.fail("JC1", "the authorization server offers no dynamic registration")
        return
    cb = Loopback()
    try:
        _connector_run(rep, base, meta, cb, name, wait, seen, secrets)
    finally:
        cb.close()


def _register(meta: dict, redirect: str, label: str) -> str:
    s, _, text = http("POST", meta["registration_endpoint"], {
        "client_name": f"gtd-conformance {label}", "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none"})
    if s not in (200, 201):
        raise CheckError(f"registration with a loopback redirect refused: {s} {text[:100]}")
    return json.loads(text)["client_id"]


def _connector_run(rep: Report, base: str, meta: dict, cb: Loopback, name: str, wait: float,
                   seen: list[str], secrets: list[str]) -> None:
    client_a = _register(meta, cb.uri, "a")
    client_b = _register(meta, cb.uri, "b")
    verifier = _b64url(os.urandom(48))
    state = _b64url(os.urandom(12))
    query = {"response_type": "code", "client_id": client_a, "redirect_uri": cb.uri, "state": state,
             "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
             "code_challenge_method": "S256", "resource": f"{base}/mcp?agent={name}"}
    if meta.get("scopes_supported"):
        query["scope"] = " ".join(meta["scopes_supported"])
    s, hdrs = http_noredirect(f"{meta['authorization_endpoint']}?{urllib.parse.urlencode(query)}")
    location = urllib.parse.urljoin(base + "/", hdrs.get("location", ""))
    loc = urllib.parse.urlparse(location)
    connect = (urllib.parse.parse_qs(loc.query).get("connect") or [""])[0]
    _, _, page = http("GET", location) if connect else (0, {}, "")
    # The page may sign the approver in first (agent-join.md), so the name is checked only
    # when it is shown before sign-in; otherwise the approving person checks it.
    shown = "agent name shown before sign-in" if name in page else "approver checks the prefilled name"
    rep.check("JC1", s in (302, 303, 307) and loc.path.endswith("/join/approve") and bool(connect),
              f"/authorize gave {s} to {loc.path or '-'}; connect id {'present' if connect else 'missing'}",
              f"loopback registered; to /join/approve?connect=...; {shown}")
    if not connect:
        return

    # JC9 (automated part): no session, no CSRF token, or a forged one.
    refused = []
    for form in ({"connect": connect, "decision": "approve", "name": name, "preset": "desk"},
                 {"connect": connect, "decision": "approve", "name": name, "preset": "desk", "csrf": "forged"}):
        s9, h9 = http_noredirect(f"{base}/join/decide", form)
        to_client = h9.get("location", "").startswith(cb.uri)
        refused.append(s9 >= 400 or (s9 in (302, 303) and not to_client))
    early = cb.wait(0.5)
    rep.check("JC9", all(refused) and early is None, "a decide without an approver session was not refused",
              "no session and forged CSRF refused (non-approver: by hand)")

    print(f"\nACTION: open this link in a browser, sign in as an approver, choose to sign in as an agent,\n"
          f"and approve '{name}' at preset desk; check that the card shows that name. The runner waits {int(wait)} s.\n\n  {location}\n",
          file=sys.stderr, flush=True)
    answer = cb.wait(wait)
    if answer is None:
        for cid in ("JC2", "JC3", "JC4", "JC6", "JC7"):
            rep.fail(cid, "no approval reached the loopback redirect in time")
        return
    code = (answer.get("code") or [""])[0]
    rep.check("JC2", bool(code) and answer.get("state") == [state],
              f"redirect gave {sorted(answer)}; state {'unchanged' if answer.get('state') == [state] else 'changed'}",
              "code and state unchanged (deny: by hand)")
    if not code:
        return

    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": cb.uri}
    s_other, _ = token_call(meta, {**form, "client_id": client_b, "code_verifier": verifier})
    s_bad, _ = token_call(meta, {**form, "client_id": client_a, "code_verifier": verifier[::-1]})
    s_ok, grant = token_call(meta, {**form, "client_id": client_a, "code_verifier": verifier})
    s_again, _ = token_call(meta, {**form, "client_id": client_a, "code_verifier": verifier})
    rep.check("JC3", s_other >= 400 and s_bad >= 400 and s_ok == 200 and s_again >= 400,
              f"other client {s_other}, wrong verifier {s_bad}, right {s_ok}, again {s_again}",
              "once, own client, right verifier (expiry: by hand)")
    access, refresh = grant.get("access_token"), grant.get("refresh_token")
    if s_ok != 200 or not access or not refresh:
        return
    secrets += [access, refresh]
    extra = [k for k in grant if "token" in k and k not in ("access_token", "refresh_token", "token_type")]
    c = Client(base, access, seen)
    c.initialize()
    ok, who, text = c.call("whoami")
    tools = {t["name"] for t in c.tools()}
    who = who or {}
    rep.check("JC4", ok and not extra and who.get("principal") == f"agent:{name}"
              and who.get("entrance") == "connector" and who.get("preset") == "desk"
              and who.get("fenced") is True and "item_claim" not in tools,
              f"extra token fields {extra}; whoami {who.get('principal')} entrance {who.get('entrance')} "
              f"preset {who.get('preset')} fenced {who.get('fenced')}; work tools listed {'item_claim' in tools}"
              f"{'' if ok else '; ' + text[:60]}",
              f"agent:{name} at desk, entrance connector, fenced")

    # JC6 (automated part): a refresh rotates the connector refresh token; two racing
    # refreshes with the same token get the same answer and the agent stays live.
    rform = {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_a}
    results: list[tuple[int, dict]] = []
    threads = [threading.Thread(target=lambda: results.append(token_call(meta, rform))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    grants = [g for s6, g in results if s6 == 200]
    fresh = [g.get("access_token") for g in grants]
    new_refresh = [g.get("refresh_token") for g in grants]
    secrets += [t for t in fresh + new_refresh if t]
    same = len(grants) == 2 and fresh[0] == fresh[1] and new_refresh[0] == new_refresh[1]
    rotated = bool(new_refresh) and all(r and r != refresh for r in new_refresh)
    live = []
    for t in set(filter(None, fresh)):
        try:
            cl = Client(base, t, seen)
            cl.initialize()
            live.append(cl.call("whoami")[0])
        except CheckError:
            live.append(False)
    rep.check("JC6", same and rotated and bool(live) and all(live),
              f"racing refreshes gave {[s6 for s6, _ in results]}; same answer {same}; "
              f"refresh token rotated {rotated}; access working {live}",
              "rotates, racing refreshes agree, agent live (grace-window replay, after 24 h: by hand)")
    if grants:
        access, refresh = fresh[0] or access, new_refresh[0] or refresh
    rform = {**rform, "refresh_token": refresh}  # chain with the latest token

    # JC7 (automated part): client binding, then RFC 7009 revocation ends the agent.
    s_b, g_b = token_call(meta, {**rform, "client_id": client_b})
    if not meta.get("revocation_endpoint"):
        rep.check("JC7", s_b >= 400, f"another client's refresh gave {s_b}",
                  "bound to its client; no revocation endpoint, so revoke at /join/agents by hand")
        print(f"note: revoke agent:{name} at {base}/join/agents", file=sys.stderr)
        return
    http("POST", meta["revocation_endpoint"],
         {"token": refresh, "token_type_hint": "refresh_token", "client_id": client_a}, form=True)
    s_after, g_after = token_call(meta, rform)
    try:
        cl = Client(base, access, seen)
        cl.initialize()
        still = cl.call("whoami")[0]
    except CheckError:
        still = False
    rep.check("JC7", s_b >= 400 and s_after >= 400 and g_after.get("error") == "invalid_grant" and not still,
              f"other client {s_b} {g_b.get('error')}; after revoke refresh {s_after} {g_after.get('error')}, "
              f"access token {'still works' if still else 'refused'}",
              "bound to its client; revoked via RFC 7009 (approval end: by hand)")


MANUAL = {
    "T4": "sign in through the connector as an identity not on the allowlist; every call must be refused",
    "C4": "claim with lease 1m, wait two minutes, claim as a second principal: the record names takeover_of",
    "C25": "(by hand) the grantee of a takeover grant claims an item held under a live lease: the claim wins with "
           "takeover_of and grant, interruptions rises by 1, previous_holder names the holder, and the comment "
           "says it was taken over under that grant; an agent with no grant, or a holder outside the grant's "
           "holders, is refused as before and nothing is written",
    "C26": "(by hand) a takeover grant counts only when it has every field with valid dates, was introduced by a "
           "PR approved by granted_by on its final head (or authored and merged by granted_by), and has not "
           "expired; any other block counts for nothing and the refusal says why; deleting the block revokes it",
    "C27": "(by hand, owner) item_claim_clear on a held item writes one release with cleared and no handoff and "
           "the item shows no holder; a non-owner is refused owner-required and nothing is written; an item "
           "nobody holds refuses nothing-to-clear",
    "C28": "(by hand) the grantee of a priority grant raises a Priority an agent wrote (P3 to P2): it is written "
           "and the item gains a priority record naming grant; lowering, a clear, the same level, a value the "
           "owner set, a value with no record and a caller who is not the grantee are refused, the value stays",
    "C29": "(by hand) a priority grant counts only with every field, scope raise-only, valid dates, an introducing "
           "PR approved by granted_by on its final head (or authored and merged by granted_by), and an unexpired "
           "date; any other block counts for nothing and the refusal says why",
    "C10": "with record authors configured, paste a claim record from another account: item_get ignores it",
    "C21": "claim with lease 1m, wait two minutes: item_get shows stale and interruptions 1; a takeover by a "
           "second principal keeps interruptions at 1, names previous_holder and shows the abandoned "
           "worker's last four parts, or none recorded",
    "C24": "(an owner's token; any other is refused owner-required, which the runner checks) with the "
           "interruption limit reached by abandoned leases, the next claim refuses interruption-limit "
           "and posts one question for the owner; a second claim refuses and posts nothing; answering with "
           "decision retry resets interruptions to 0, clears escalation and a claim succeeds; another "
           "answer leaves escalation held and claims still refuse; a later retry naming the held escalation's "
           "comment id succeeds and offers the item again, and a second retry of it refuses",
    "C18": "review a PR opened through pr_open, and comment on a channel issue: activity_since for the "
           "PR's by principal lists a pr review with its review_state, and a channel comment",
    "T10": "(only when person sign-in is offered) with the switch off, no person token is issued and agent "
           "sign-in, join and every existing call behave as before; with it on, a person token is refused on "
           "agent-only calls and an agent token is refused as a person; the token expires and can be revoked",
    "J1": "remove every approver: /join/start and joined tokens are refused",
    "J4": "approve a join at a lower preset: the first poll returns that preset, the second nothing",
    "J5": "inspect the auth store after collection: hashes only",
    "J6": "renew, then renew again with the old refresh token: invalid_grant, and the agent is revoked",
    "J7": "check the grant: expires_at and refresh_expires_at never pass agent_expires_at",
    "J8": "revoke one agent at /join/agents: its next call is 401, its renew invalid_grant, others work",
    "J9": "POST /join/decide and /join/revoke without a session or CSRF token: refused",
}


def _artifact_source(a: argparse.Namespace) -> tuple[str, str] | None:
    """A5's page from the command line, or None to skip A5."""
    url, sha = a.artifact_source_url, a.artifact_source_sha256
    if not url and not sha:
        return None
    if not (url and sha and re.fullmatch(r"[0-9a-fA-F]{64}", sha)):
        raise SystemExit("--artifact-source-url and --artifact-source-sha256 go together, "
                         "the hash as 64 hex characters")
    return url, sha.lower()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--server", help="the server's base URL, no path")
    ap.add_argument("--token-env", help="environment variable holding a bearer token (work preset for writes)")
    ap.add_argument("--token-b-env", help="a second principal's token, for C2, C3, C6")
    ap.add_argument("--preset-token", action="append", default=[], metavar="PRESET=ENV",
                    help="a token at that preset, for T6 and X2 (repeatable)")
    ap.add_argument("--repo", help="owner/repo sandbox; the run creates issues there")
    ap.add_argument("--project", help="owner/number board linked to the sandbox repo")
    ap.add_argument("--profile", help="the sandbox repo's profile (default: the first profile_list returns)")
    ap.add_argument("--pr-head", help="a branch pushed to the sandbox repo, for PR3 to PR7 (opens one PR, comments and reviews on it)")
    ap.add_argument("--join-start", action="store_true", help="open one join request for J2 and J3")
    ap.add_argument("--connector", metavar="NAME",
                    help="join agent NAME through the connector entrance for JC1 to JC9; "
                         "a person approves once in a browser")
    ap.add_argument("--connector-wait", type=float, default=600,
                    help="seconds to wait for that approval (default 600)")
    ap.add_argument("--fold-cmd", help="a command that folds {now, comments} from stdin to JSON on stdout")
    ap.add_argument("--ready-cmd", help="a command that runs the ready check on one case from stdin (R1)")
    ap.add_argument("--prose-cmd", help="a command that runs the prose check on one case from stdin (R9)")
    ap.add_argument("--needs-cmd", help="a command that parses one item's declared needs from stdin (R12)")
    ap.add_argument("--fit-cmd", help="a command that answers one machine-card or fit case from stdin (MF1, MF2)")
    ap.add_argument("--columns-cmd", help="a command that answers one app-board column case from stdin (AB1)")
    ap.add_argument("--kind-cmd", help="a command that answers one Kind rule case from stdin (K1)")
    ap.add_argument("--link-cmd", help="a command that folds one typed-link case from stdin (L1)")
    ap.add_argument("--intake-cmd", help="a command that answers one intake-check case from stdin (I6)")
    ap.add_argument("--page-cmd", help="a command that answers one record-page case from stdin (RP1 to RP3)")
    ap.add_argument("--evidence-cmd", help="adapter answering experiment evidence cases on stdin")
    ap.add_argument("--record-cmd", help="a command that answers one register-record case from stdin (RR1 to RR4)")
    ap.add_argument("--handoff-cmd", help="a command that answers one milestone-handoff case from stdin (MH1 to MH7)")
    ap.add_argument("--github-token-env",
                    help="a read-only GitHub token for the sandbox repo, so N2 reads the ping's author from GitHub")
    ap.add_argument("--artifact-source-url",
                    help="an https HTML page the server may fetch, for A5 and A6's hash check")
    ap.add_argument("--artifact-source-sha256", help="that page's SHA-256 (64 hex characters)")
    ap.add_argument("--json", help="also write the report as JSON to this file")
    a = ap.parse_args(argv)
    artifact_source = _artifact_source(a)  # bad flags stop before any write

    rep = Report()
    check_fold(rep, a.fold_cmd)
    if not a.server:
        check_ready_cases(rep, a.ready_cmd)
        check_prose_cases(rep, a.prose_cmd)
        check_needs_cases(rep, a.needs_cmd)
        check_machine_and_board(rep, None, a.fit_cmd, a.columns_cmd)
        check_kind_cases(rep, a.kind_cmd)
        check_link_cases(rep, a.link_cmd)
        check_intake_check_cases(rep, a.intake_cmd)
        check_page_cases(rep, a.page_cmd)
        check_record_cases(rep, a.record_cmd)
        check_evidence_cases(rep, a.evidence_cmd)
        check_handoff_cases(rep, a.handoff_cmd)
        check_handoff_public(rep)
    seen: list[str] = []
    secrets: list[str] = []

    def token(env: str | None) -> str | None:
        if not env:
            return None
        value = os.environ.get(env)
        if not value:
            print(f"usage: ${env} is empty", file=sys.stderr)
            sys.exit(2)
        secrets.append(value)
        return value

    if a.server:
        base = a.server.rstrip("/")
        try:
            check_t1(rep, base)
        except (urllib.error.URLError, OSError) as e:
            print(f"cannot reach {base}: {e}", file=sys.stderr)
            return 2
        t1 = token(a.token_env)
        claims_join = None
        who = None
        if t1:
            c = Client(base, t1, seen)
            try:
                who, _tools = check_identity(rep, c)
                claims_join = Level.JOIN.value in (who.get("conformance") or [])
                profiles = check_profiles(rep, c)
                check_customization(rep, c, _tools, profiles, a.repo, a.project)
                presets = {}
                for spec in a.preset_token:
                    p, _, env = spec.partition("=")
                    presets[p] = token(env)
                check_presets(rep, base, presets, seen)
                name = a.profile or next(iter(profiles), None)
                sb = None
                if a.repo:
                    c2 = Client(base, token(a.token_b_env), seen) if a.token_b_env else None
                    if c2:
                        c2.initialize()
                    sb = Sandbox(c, a.repo, a.project, datetime.now(timezone.utc).strftime("%m%d-%H%M"))
                    check_repo(rep, c, c2, sb, profiles.get(name) or {}, who)
                    check_signoffs(rep, c, sb, who)
                    if a.project:
                        check_board(rep, c, sb, profiles.get(name) or {}, who)
                    check_prs(rep, c, sb, _tools, who, a.pr_head, token(a.github_token_env))
                check_readiness(rep, c, _tools, sb, profiles.get(name) or {}, a.ready_cmd, a.prose_cmd, a.needs_cmd)
                check_machine_and_board(rep, _tools, a.fit_cmd, a.columns_cmd)
                check_kinds(rep, c, _tools, sb, a.kind_cmd)
                check_artifacts(rep, c, _tools, sb, artifact_source)
                check_intake(rep, c, _tools, sb, who, c2 if a.repo else None)
                check_intake_check(rep, c, _tools, sb, a.intake_cmd, c2)
                check_answering(rep, c, _tools, sb, profiles.get(name) or {})
                check_comment_edits(rep, c, _tools, sb)
                check_stale_done(rep, c, _tools, sb)
                check_stop(rep, c, _tools, sb)
                check_interruption_limit(rep, c, _tools, sb)
                check_notify(rep, c, _tools, sb, profiles.get(name) or {}, token(a.github_token_env))
                check_links(rep, _tools, a.link_cmd)
                check_registers(rep, _tools, a.record_cmd)
                check_evidence(rep, _tools, a.evidence_cmd, who)
                check_handoff(rep, _tools, a.handoff_cmd, who)
                check_stall_check(rep, c, _tools, sb)
                check_standing_grant(rep, _tools)
                check_backlog_review(rep, c, _tools, sb)
                if sb:
                    print(f"note: created issues {', '.join('#' + str(x) for x in sb.made)} in {a.repo}",
                          file=sys.stderr)
            except CheckError as e:
                rep.fail(Family.RUN.value, f"stopped: {e}")
            # T3 last, so every structured result of the run has been validated.
            if c.schemas:
                ns = getattr(c, "no_schema", [])
                rep.check("T3", not ns and not c.schema_errs,
                          f"no input or output schema: {', '.join(ns[:12]) or '-'}; "
                          f"invalid results: {'; '.join(c.schema_errs[:4]) or '-'}",
                          f"{len(c.schemas)} tools; every structured result of the run validated")
        doc = check_t8(rep, base, who)
        if claims_join is None and doc is not None and isinstance(doc.get("conformance"), list):
            claims_join = Level.JOIN.value in doc["conformance"]
        check_join(rep, base, a.join_start, claims_join)
        entrances = join_entrances(base)
        check_j11(rep, entrances, claims_join, who)
        try:
            check_connector(rep, base, entrances, a.connector, a.connector_wait, seen, secrets)
        except CheckError as e:
            rep.fail("JC1", f"stopped: {e}")
    ran = {r["id"] for r in rep.rows}
    for cid, how in MANUAL.items():
        if cid not in ran:  # a check the run did in part (C24) already has its row
            rep.manual(cid, how)
    if secrets:
        leaked = [s for s in secrets if any(s in body for body in seen)]
        rep.check("X1", not leaked, "a token the runner sent came back in a response body",
                  f"{len(seen)} responses scanned")

    if a.server:
        claimed = (who or {}).get("conformance") if who else (doc or {}).get("conformance")
        check_t9(rep, claimed if isinstance(claimed, list) else None)

    rows = sorted(rep.rows, key=lambda r: report_order(r["id"]))
    width = max(len(r["id"]) for r in rows)
    for r in rows:
        print(f"{r['id']:<{width}}  {r['status']:<6}  {r['note']}")
    counts = {s: sum(r["status"] == s for r in rows) for s in ("pass", "FAIL", "skip", "manual", "n/a")}
    print(", ".join(f"{v} {k}" for k, v in counts.items()))
    kit_version = (HERE.parent / "VERSION").read_text().strip()
    levels, manual = claimable(rep)
    print(f"claimable at kit {kit_version}: {', '.join(levels) or 'nothing'}"
          + "".join(f"\n  {lv}: confirm by hand {', '.join(ids)}" for lv, ids in manual.items() if ids))
    if a.json:
        Path(a.json).write_text(json.dumps({"rows": rows, "counts": counts, "kit_version": kit_version,
                                           "claimable": levels, "manual": manual}, indent=2))
    return 1 if rep.failed() else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
