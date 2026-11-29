---
name: board-sweep
description: Sweep a repo's board for stale state - expired claims, leftover status labels, merged-but-open items, unchecked deploys, unheld handoffs, orphans of a retired mechanism, look-alike pairs - through the gtd MCP server. Use when asked to sweep, tidy or check the board's hygiene, or when a board reads out of date. Closes only with evidence; judgement goes to a person.
metadata:
  author: gtd-board-kit
  version: 0.2.0
---

# Sweep the board

Read `.gtd/kit/BOARD.md`, then `.gtd/BOARD.local.md`, first if you have not this session.
The traps, detectors and owners are in `.gtd/kit/knowledge/decisions/stale-state-traps.md`
(T1 to T8). A sweep is started by hand or by a lane's grant, never by itself.

## 1. Read first; write nothing

1. `stall_check(repo)`: `silent-claim`, `unheld-handoff` (T5), `expired-claim` (T1) and
   `stale-label` (T2), where the server lists them; otherwise step 3 finds T1 and T2.
2. `stale_done(repo)`: merged but open (T3). Honour a `## Stale done` block in
   `.gtd/BOARD.local.md` (`sweep: off` means report, never close).
3. `issue_list` open items with `agent-running`, `waiting-for-review`, `blocked`; then
   `item_get` on each held one: a lease past with no release is T1; a label with no live
   claim, or a PR already merged or closed, is T2.
4. `issue_list` closed items with `agent-ready` or `run-agent` (T8).
5. Open items whose criteria name a live check, with merged code and no recorded check
   (T4); open items naming a mechanism a decision retired (T6); open items with one
   title (T7).

## 2. Findings table

One row per item: `# | trap | evidence | proposed act`. No findings: write nothing, say
"board clean" in your reply, and stop. No comment, report or label change.

## 3. Act

- **Close** (T3) only with evidence: `item_close_done` when `stale_done` says `close`.
  Otherwise write what is left.
- **Remove a leftover label** (T2, T8) with `issue_labels`. Never touch a live claim's.
- **T1 and T5**: a finished item is closed as above; an unfinished one is left for a
  takeover (`board-claim`). Never release another holder's claim.
- **Judgement goes to the person** in one question that lists the items: a drop, a
  duplicate, a re-point, a retired mechanism's dependents, an unchecked deploy to run
  (`board-needs-person`). Drop only on their word. Never close a duplicate on title
  alone: a duplicate asks for the same change in the same layer.

## 4. Report

Counts by trap: found, closed, labels removed, sent to the person. One line each; no
secrets.
