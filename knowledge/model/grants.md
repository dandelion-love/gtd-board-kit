---
type: Pattern
title: Grants that widen rule 9
description: Rule 9 says never merge and never touch workflows; a person may widen it only by a named grant merged into BOARD.local.md, checked by lanes.py against the default branch.
tags: [grants, merge, workflows, rule-9]
status: draft
generated: { by: claude-code/cloud, at: 2026-11-04T00:40:00Z }
---

# Rule

Kit rule 9 has two defaults an agent cannot change: it never merges, and it never creates
or edits `.github/workflows/**`. A repo's owner widens either one only with a **grant**:
a named block in `.gtd/BOARD.local.md` that lists exact paths and says who granted it,
when, and where. A grant counts only once it is on the default branch **and the owner
approved the PR that added it**. A grant on a branch, in an issue or in a comment grants
nothing. An agent may *propose* a grant block in a PR, but the proposal never counts
by itself: the only record of the owner's authority is the owner's own approving review
(or the owner authoring and merging the PR), never text an agent wrote. An agent never
merges the PR that adds its own grant, and never widens or moves a grant.

`python3 .gtd/kit/tools/lanes.py check --merged ...` is the authority on *which files a
grant names*. Run `git fetch` first; it reads `origin/HEAD` and never the working copy. It
reads files, not reviews, so it cannot tell whether the owner approved the PR that added
a grant: that proof is checked by a server's `pr_merge` (below), and an agent with no
`pr_merge` does not merge.

### Owner approval of a grant

A grant counts only if the PR that introduced that exact block into the default branch
has an approving review by `granted_by` on its final head, or was authored and merged by
`granted_by`. Editing a block makes it a new grant that needs its own approval. A grant
with no findable introducing PR counts for nothing. A grant merged before this rule
stops counting until a PR re-adds it with the owner's approval; there is no
grandfathering, so the record is clean.

## Workflow grants

`### grant: <name>` under `## Workflow grants`, with `paths` (each under
`.github/workflows/`, named, never the whole folder), `granted_by`, `date`, `link` and an
optional `also`. Before touching a workflow file, `lanes.py check --merged --covers <path>`
must exit 0. Never add a `secrets.*` reference, widen `permissions:`, or add a
`pull_request_target` or `workflow_run` trigger unless `also` names it. Say in the PR body
which grant covers which file.

## Merge grants

`### merge: <name>` under `## Merge grants`, with `paths` (exact files, never a folder or
pattern, never under `.github/` or `.gtd/`) and/or `registers` (below), `granted_by`,
`date`, `link` and an optional `also` for extra conditions. An agent may merge a PR only when all of these hold:

1. **One** merged merge grant names **every** file the PR changes:
   `lanes.py check --merged --merge $(git diff --name-only --no-renames origin/HEAD...<head>)`
   exits 0. `--no-renames` lists both sides of a rename, so a file moved into a granted
   path from anywhere else is caught. Two grants that each cover part of a PR do not add up.
2. The PR is one the agent opened with `pr_open` for an item it holds, and targets the
   default branch.
3. Every required check is green on the PR's current head, nobody has requested changes,
   and the PR has no merge conflict. Anything the grant's `also` adds holds too.

4. **The grant counts**: the owner approved the PR that added it (above).

An agent merges only through the server's `pr_merge`
([tools](../../server-spec/tools.md#merging-pull-requests)), which checks 1 to 4 itself,
and reports `ready` with the merged PR's link, then releases the item. If any condition
fails, or the server offers no `pr_merge`, it leaves the PR for a person, as without a
grant. A merge grant never covers approving a PR, closing an issue by hand, or a force push.

### Register form

A grant may name a register instead of listing each record page, so that registering
a new item or appending to one needs no new grant. `registers` lists names; each name is
a `### register: <name>` block under `## Register pages` in the same file, with `kind`
(`experiment`, `benchmark` or `finding`), `folder` (one plain folder, no pattern, never
under `.github/` or `.gtd/`), `layout` (`flat` or `item-folder`), and optionally `type`
and `links`, the page front matter type and link map the repo's own page check uses
([record pages](../../server-spec/record-pages.md)). A changed file is covered by a
register only when **all** of these hold:

1. The path is a record page of that register: `<folder>/<id>.md` (flat) or
   `<folder>/<id>/README.md` (item folders), with a valid id. Nothing else in the folder
   is covered.
2. The change is addendum-only by the page rule: the page grows by whole rendered entries
   or is a new page rendered from its records. An edit to existing text, a removed entry
   or a deleted page is refused.
3. Every added record validates against the register-records schema
   ([register records](../../server-spec/register-records.md)), with the page's earlier
   records as context, and is for the page's item.

`lanes.py check --merged --head <ref> --merge <files>` reads each page at the default
branch and at `<ref>` and applies this; without `--head`, only exact `paths` count. One
grant must still cover every changed file, and a grant may mix `paths` and `registers`.

This is no wider than exact files. A record page can only gain validated records, so the
form covers no code, no rule, no edit of an existing record and no page outside the
folder; the same change to an exact-file register would be a line appended to a file the
grant already names. The `## Register pages` block is under `.gtd/`, which no grant
covers, so a person decides where the pages are and an agent cannot move them. The grant
block itself counts only with the owner's approval, as above.

### Standing merge grant

A repo's owner may grant a **standing** merge permission instead of naming files, so an
agent can merge its own PRs without a person clicking each one:

```
### merge: standing
- scope: own-prs
- paths: all
- risk_default: R1
- review:
  - R0: checks
  - R1: agent
  - R2: owner
- revoked_by:
  - date: 2026-12-31
  - label: standing-merge-off
- granted_by: <owner login>
- date: 2026-11-29
- link: <url where the owner granted it>
```

**Shape (a malformed block counts for nothing).** A block is standing when `paths: all`
(a scalar, never a list). It then must have `scope: own-prs` and a `revoked_by` with at
least one trigger, a `risk_default` (`R0`, `R1` or `R2`) and, optionally, a `review` map from
risk level to what that level needs: `checks`, `agent` or `owner`. A level missing from the map
needs `owner`, and `R2` must be `owner` (a block that maps it to `checks` or `agent` is invalid;
the [risk levels](../decisions/risk-levels.md) say R2 asks a person). Triggers: `date: YYYY-MM-DD` (the grant stops after that day, UTC) and/or
`label: <name>` (the grant stops while any open issue in the repo carries that label). No
`revoked_by`, an unknown trigger or a malformed date makes the block invalid, and
`lanes.py check` says why. `granted_by`, `date` and `link` are required, as for every
merge grant. `paths: all` is allowed only with `scope: own-prs`; exact-file grants are
unchanged, and the owner-approval rule above applies to this block unchanged.

**What it covers.** Every changed file except the fixed exclusions, which no grant can
widen: anything under `.github/`; anything under `.gtd/` (so `.gtd/BOARD.local.md` is never
covered, and an agent never merges a change to its own grants), except the submodule
pointer `.gtd/kit`, which is covered only when it is the only changed path in the PR (a
repin) and, on a server that can read the kit repository, the new commit is on that
repository's default branch.

**Conditions** for `pr_merge` under a standing grant, on top of conditions 2 to 4 above:

1. **Not revoked**: today is not after any `date` trigger, and no open issue carries a
   `label` trigger.
2. **Review by risk level**, set by the owner, not fixed in the block. The PR's level is
   the highest level among the items it works on. An item's level is its `risk:R0`,
   `risk:R1` or `risk:R2` label, and the label counts only when `granted_by` added it (the
   latest one the owner added wins); a risk label added by anyone else is ignored. An
   item with no owner-set label takes `risk_default`. The `review` map then says what that
   level needs: `checks` (the conditions above only), `agent` (also a signed `board-review`
   verdict `looks-ready`, or an approving GitHub review, from a session other than the PR's
   author session; the author's own never counts) or `owner` (also an approving review by
   `granted_by` on the PR's current head). There is no exemption for a repin: its item's
   level decides. An agent never adds, changes or removes a `risk:*` label; it may propose a
   level in a comment. The refusal names the level, where it came from and the review
   missing.
3. Each refusal names the failed condition.

`lanes.py` judges only the block's shape, the file rules and a `date` trigger. It cannot see reviews, risk labels, labels,
the PR's dates or kit commits, so a server's `pr_merge` checks the rest.

**Why each exists.** The exclusions keep an agent from widening its own authority or
changing CI. `revoked_by` makes the grant end by itself and gives the owner a switch that
needs no PR: add the label and merging stops. Review follows the risk the owner sets per item, because a fixed rule
is too loose for risky work and too tight for routine work; owner-only labels stop an agent
lowering its own bar, and the author cannot be its own reviewer. After a merged change fails a live check, the agent adds the grant's revoke label
to the item, so a bad merge stops further ones.

## Takeover grant

An owner may let one agent take over another agent's claim while its lease is still live,
which is otherwise refused. It is `### takeover: <name>` under `## Takeover grants`:

```
## Takeover grants

### takeover: <name>
- grantee: agent:builder-v2
- holders:
  - agent:builder
- expires: 2026-12-31
- granted_by: <owner login>
- date: 2026-11-29
- link: <url where the owner granted it>
```

`holders` is a list of principals, or the single value `any-agent` (any `agent:*` holder,
never a person). Required: `grantee` (an `agent:*` principal), `holders`, `expires`
(`YYYY-MM-DD`, UTC; the grant stops after that day), `granted_by`, `date` and `link`. A
block missing one, or with a bad date, counts for nothing and the refusal says why;
`example-*` names are skipped. It counts only if the PR that introduced that exact block was
approved by `granted_by` on its final head, or authored and merged by `granted_by`
([owner approval](#owner-approval-of-a-grant)). The owner revokes it by deleting the block in
a later PR; it also ends when `expires` passes.

The server checks this when the `grantee` calls `item_claim` on an item held under a live
lease, and writes the claim with `takeover_of` and `grant` (the block's name). A caller that
is not the `grantee`, or a holder outside `holders`, is refused as without a grant. A
takeover counts one interruption like any other. The owner's other route is
`item_claim_clear`, which ends the holder's claim without naming a grantee. See
[takeover under a grant](../../server-spec/claim-records.md#takeover-under-a-grant).

## Priority grant

An agent writes `Priority` only into an empty field, once. An owner may let one agent raise
a `Priority` that an agent wrote, for example to follow a re-ranking the owner asked for.
It is `### priority: <name>` under `## Priority grants`:

```
## Priority grants

### priority: <name>
- grantee: agent:builder
- scope: raise-only
- expires: 2026-12-31
- granted_by: <owner login>
- date: 2026-11-29
- link: <url where the owner granted it>
```

Required: `grantee` (an `agent:*` principal), `scope` (only `raise-only`), `expires`,
`granted_by`, `date` and `link`, with the same dates, `example-*` rule and
[owner approval](#owner-approval-of-a-grant) as a takeover grant. The owner revokes it by
deleting the block; it also ends when `expires` passes.

The server checks it when the `grantee` calls `project_set_field` on a `Priority` that is
set. It accepts a strictly higher level (`P3` to `P2`, `P2` to `P1`; `P0` is highest) only
when the current value was written by an agent: the newest `priority` record on the item set
it, its `by` is an `agent:*` principal, and the field has not changed since. It refuses
lowering, a clear, and a value a person set (a person's record, a value with no record, or
an edit made in GitHub after the record, beyond two minutes of clock slack). The write is
recorded with the grant's name, and that agent-written value may be raised again while the
grant lasts. A server with no trusted record authors (`DESK_RECORD_AUTHORS`) cannot tell who
wrote a value, so there the grant counts for nothing and the refusal says so.

# Why

Owner approval closes the hole found on 2026-11-04: a grant whose only record was text
the agent wrote. A server-side checks gate closes the other: a merge went through with
its checks still pending because the agent's own wait returned early.

Some work is mechanical and frequent: an agent appending a line to a register the
owner reviews later. Waiting hours for a person's merge leaves the board stale (a card
says Running long after the run is done). Exact paths keep the grant from covering code
or rules, and the merged-only check keeps an agent from granting itself.

The pull request check's daily audit (`templates/workflows/gtd-pr-check.yml`) still lists
every merge by an agent, so a person sees each granted merge the next day.
