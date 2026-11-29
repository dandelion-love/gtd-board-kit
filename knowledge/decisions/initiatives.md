---
type: Decision
title: Initiatives hold epics
description: An initiative is a long-lived outcome above epics that holds only epics, has a source document and an ordered plan, never has a PR, and is read by a planning agent before it writes an epic.
tags: [contract, work-items, decomposition, initiative]
status: draft
generated: { by: claude-code/cloud, at: 2026-11-28T17:30:00Z }
---

# Context

A plan can span several epics. The kit stopped at the epic and `epic-is-top` allowed no
parent, so nowhere held the whole plan. A planning session that could not see a plan wrote
an epic that duplicated it.

# Decision

1. **A new level above the epic.** The levels become initiative, epic, story, step (see
   [how work decomposes](decomposition-standard.md)). Its Kind is `initiative`.
2. **An initiative is a long-lived outcome that holds only epics.** Its body has:
   - an outcome statement (one line);
   - a link to its source document;
   - an ordered plan table of its epics (`| # | Epic | Covers | Order |`);
   - an outcome check, one or two criteria a person confirms.
3. **It never has a PR.** Its epics' stories carry the work. It is claimed only to plan
   it, as an epic is.
4. **It is done when** every epic is closed and its own outcome check has passed,
   confirmed by a person.
5. **An initiative is planned by a person with an agent.** Its epics are linked to it as
   sub-issues. An initiative is never a sub-issue, and it holds nothing but epics.
6. **A planning agent reads open initiatives before it writes an epic.** It reads any
   whose scope touches the new epic, then names one as the epic's parent or says `none`
   with a reason. It never writes an epic that duplicates an initiative's epic.
7. **An epic names its initiative.** Its body says `Initiative: #<n>`, or
   `none (<reason>)`. A review reports an epic that says neither.

# How a platform carries it

| Platform | Initiative | Epics under it |
| --- | --- | --- |
| GitHub, organization with Issue Types | Issue Type `Initiative` | sub-issues of the initiative |
| Fallback (no Issue Types) | label `kind:initiative` | an `Initiative: #<n>` line in each epic's body, written like the [typed-link](../model/typed-links.md) Related lines |

A repo that has Issue Types never carries both, as with every Kind.

# Consequences

- [Parent rules](../../server-spec/repo-context-and-profiles.md#kinds) gain
  `initiative-is-top` and `initiative-holds-epics`; `epic-is-top` keeps its name and now
  means an epic's only allowed parent is an initiative. Every link allowed before stays
  allowed.
- The [ready check](../../server-spec/ready-check.md) refuses an initiative as it refuses
  an epic.
- `board-decompose` gains an initiative body and the read-first step, and `board-review`
  checks the epic's initiative line.
- Existing epics need no change: `none (<reason>)` is a valid line.
