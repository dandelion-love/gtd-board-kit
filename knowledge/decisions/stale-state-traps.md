---
type: Decision
title: Name the stale-state traps and give each a detector and an owner
description: A board drifts out of date in eight named ways; each has a signal, a detector, a fix and an owner, and a sweep closes only what has evidence.
tags: [hygiene, sweep, stale, board]
status: draft
generated: { by: claude-code/opus-5.5, at: 2026-11-29T12:00:00Z }
---

# Context

A board is a set of claims about the world: this item is held, that one is in review,
this one is done. Each claim is true when written and can stop being true without anyone
writing the correction. Nothing owned the correction, so the board drifted and people
read it as fact.

# Decision

Eight traps are named. Each has a signal, a detector, a fix and an owner. The detector is
an existing tool call or query; where none exists yet, the table says so and the sweep
([board-sweep](../../skills/board-sweep/SKILL.md)) does the look by hand.

| # | Trap | Signal | Detector | Fix | Owner |
| --- | --- | --- | --- | --- | --- |
| T1 | Expired claim never released | the lease is past, no release was written | `item_get` shows `stale` on the claim | close it if the work finished; otherwise a takeover, or the owner drops it | the holder; later the server's auto-release |
| T2 | Status label outlives its state | `agent-running` with no live claim; `waiting-for-review` after the PR merged or closed | `issue_list` with the label, then `item_get` on each (no single tool yet) | remove the label | the holder on release; the sweep otherwise |
| T3 | Merged but open | the PR said `Refs`, not `Closes`, or the criteria are met but nobody closed it | `stale_done` | close as completed citing the PR and the evidence, or write what is left | the sweep, through `item_close_done` |
| T4 | Deployed but unchecked | a live-check criterion with merged code and no recorded check | no tool yet: read open items whose criteria name a live check and whose PR merged | run the check after the deploy and record it on the item | whoever deploys, as a release step |
| T5 | Unheld handoff | released to `any` or a principal, nobody claims it | `stall_check` kind `unheld-handoff` | claim it, or the owner re-points or drops it | the named worker; the owner when `needs_person` |
| T6 | Orphaned by retirement | a mechanism was retired and items whose premise depended on it stay open | no tool yet: search open items for the retired mechanism's name | the owner confirms each drop | the decision that retires it lists its dependents; the sweep searches |
| T7 | Look-alike pair | the same title on two items, one the kit or spec half and one the implementation half | `issue_list` and compare titles | never close as a duplicate on title alone; title each half with its layer | the sweep reports; a person rules |
| T8 | Label trusted over Status | a closed item still carries `agent-ready` | `issue_list` with `state=closed` and the label | remove the label; Status decides claimability | the sweep |

A duplicate asks for the same change in the same layer. Two items with one title that ask
for different layers are a pair, not a duplicate.

# The sweep rule

- A sweep **closes only what has evidence**: a merged PR and every criterion met, as
  `stale_done` says.
- It **drops only on a person's word**. Dropping, calling a duplicate and re-pointing are
  judgements; they go to the person in one question.
- A sweep on a clean board writes nothing: no comment, no report, no label change.

# Prevention

- Release removes the releaser's own status labels (`board-report`).
- A PR names every item it finishes, and the live check after a deploy is recorded on
  each item it checks (`board-claim`, [release and repin](../model/release-and-repin.md)).
- **A decision that retires a mechanism lists the open items that depend on it**, and the
  owner confirms each drop. Without the list, T6 is found only by search.

# Consequences

- A new skill, `board-sweep`, runs the read-only pass and the acts above.
- The sweep works with today's tools. A server detector for T1 and T2 (expired claims and
  leftover labels in the stall check) would replace the look by hand; detectors marked
  "no tool yet" are candidates too.
