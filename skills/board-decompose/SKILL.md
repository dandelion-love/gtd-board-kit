---
name: board-decompose
description: Decompose an epic or outcome into stories, or a story into steps, through the gtd MCP server. Proposes work for a person to promote; never makes work agent-ready.
metadata:
  author: gtd-board-kit
  version: 0.7.2
---

# Decompose work into stories and steps

Read `.gtd/kit/BOARD.md`, then `.gtd/BOARD.local.md` if present (local rules win).
Standard: `.gtd/kit/knowledge/decisions/decomposition-standard.md` — initiative → epic →
story → step (steps never have a PR).

Decompose only when pointed at it (BOARD.md rule 4). Writes need `issue_type_set`,
`sub_issue_add`, `issue_blocked_by_add`, `issue_update`; without them, post the plan as one
`issue_comment` and stop.

**Which level?** Story into steps: only "Steps for one story". Epic/outcome into stories:
sections 1 to 7.

## Steps for one story

Claim `explicit` (`board-claim` §1). Extend its `## Steps` checklist with `issue_update`,
keeping the person's text. Create no issue (steps have no PR/claim). A step needing its own
PR is a `chore`: `capture` it `agent-proposed` and link blocked-by. Check `item_ready` (§6),
then `item_release`.

## 1. Read before you write

1. `profile_get`: Kinds and `pickup_sizes`. Never use retired Kinds (`task`, `question`,
   `decision`).
2. Epic: body, `sub_issues_list`, `issue_blocked_by_list`. Extend what exists; use
   `issue_list(query=...)` if offered (indexed search can miss recent issues).
3. `issue_list` open `initiative` issues whose scope touches the epic; name one as parent or
   write `none` with a reason; never duplicate an epic. Initiatives: `templates.md`.
4. Claim the epic `explicit` (`board-claim` §1, no `branch`).

## 2. The epic's body

Follow `templates.md` (`prose_check` when offered). Required sections: Problem, Outcome
check (1–2 checkable criteria beyond "every child is closed"), Scope, Out of scope, Stories,
Decisions, Risks and open questions, Release, Gates, and `Initiative:` in Context. Append
missing sections as drafts with `issue_update`, keeping the person's text. Fill Stories in
step 5.

## 3. Slice the stories

- **Vertical slices**: each leaves the system working and merges alone in one PR/session.
  Over the largest `pickup_sizes` value? Split again.
- **New system**: start with a walking skeleton; skip when changing an existing system.
- **Kind**: `story` (user-visible), `chore` (technical PR), `bug` (failing repro), `spike`
  (timeboxed; outputs a `finding`), or `research` (sourced concepts). Never plan a `finding`.
- **Questions**: not stories (`board-needs-person` on epic; `chore`/`spike` only if work).
- Design choices go in Decision concepts on the story's PR, never issues.

## 4. Write each story

Use `templates.md`: 1-line summary, one `## Acceptance criteria` heading (numbered `AC1`…
with evidence + at least one error/rejection case), `## Steps`, and `Blocked by` lines only
with native links (§5). A spike states its timebox and question.

## 5. Create and link

For each story, in dependency order:

1. `capture(title, note=<body>, repo, labels=["agent-proposed"], profile)` (if `capture`
   accepts `issue_type`, `parent`, `milestone`, `fields`, pass them in one call; Kind names
   go in `issue_type`, never `labels`).
2. Kind (strictly before `sub_issue_add`): `issue_type_set(number, issue_type=<Kind>)`, or
   `kind:<kind>` label when a repo lacks Issue Types (never both).
3. `sub_issue_add(parent=<epic>, child=<number>, repo)` — only after step 2 sets Kind, or an
   epic refuses an untyped child.
4. Dependencies: `issue_blocked_by_add(number, blocker, repo)` (no cycles).
5. Board: call `project_get(project)` once for live fields, then `project_add_item` and set
   only fields that exist via `project_set_field` (multi-field `fields={...}` when offered;
   see `board-fields.md`: `Size`, `Priority`, `Target date`, plus `Epic`/`Owns`/`Gates`/`Lane`
   only when listed by `project_get`). A person's value wins. Repeat for the epic.

Then fill the epic's Stories table (`issue_update`). Sync-created items (from
`experiment_record`) exist only after default-branch sync: parent then or `capture` a chore.
Keep steps as a checklist unless `.gtd/BOARD.local.md` says otherwise (never claimed/PRed).

## 6. Check each story

If `whoami` lists Readiness, run `item_ready(repo, number, project)` on each story; fix
`needs-refinement` (`ready-blocked` is fine for sibling waits). Without it, note unchecked.

## 7. Hand to a person

- Never add `agent-ready`/`run-agent`, remove `agent-proposed`, or start proposed stories.
- Present on one screen: outcome check + each story's title, Kind, Size, blockers, links.
  - 4+ stories: request G1 intent approval first (`item_report(state="waiting", attention=…,
    needs=<owner_needs>, note="Approve the plan or comment changes")`; set `Gates` to
    `G1 open: add agent-ready to approve the plan`).
  - <=3 stories: person adds `agent-ready` to each story.
- `item_release(done=<stories>, left=<open questions>, next="a person promotes the stories")`
  (`remaining` only if schema lacks `left`). Revisions: claim again and update.
