---
name: board-decompose
description: Decompose an epic or outcome into stories, or a story into steps, through the gtd MCP server. Proposes work for a person to promote; never makes work agent-ready.
metadata:
  author: gtd-board-kit
  version: 0.7.0
---

# Decompose work into stories and steps

Read `.gtd/kit/BOARD.md`, then `.gtd/BOARD.local.md` if present; the local file's Kinds,
labels and rules win. The
standard is `.gtd/kit/knowledge/decisions/decomposition-standard.md`: an initiative
holds epics, an epic holds stories, a story holds steps, and a step never has a PR of its own.

Decompose only when pointed at it (BOARD.md rule 4). Writes need the Issue structure group (`issue_type_set`, `sub_issue_add`,
`issue_blocked_by_add`, `issue_update`); without it, post the plan as one `issue_comment` and stop.

**Which level?** One story into steps: only "Steps for one story". An epic or outcome
into stories: sections 1 to 7.

## Steps for one story

Claim the story `explicit` (`board-claim` §1). Read it, then write or extend its
`## Steps` checklist with `issue_update`, keeping the person's text unchanged. Create no
issue: steps have no PR and no claim. A step that needs its own PR is a `chore`:
`capture` it `agent-proposed` and link it blocked-by. Check with `item_ready` (section
6), then `item_release`.

## 1. Read before you write

1. `profile_get`: its Kinds and `pickup_sizes`. Never use a retired Kind (`task`,
   `question`, `decision`).
2. The epic: its body, `sub_issues_list` (stories that already exist) and
   `issue_blocked_by_list`. Extend what is there. For related work, use
   `issue_list(query=...)` if offered; indexed search can miss recent issues.
3. `issue_list` the open issues; read those of Kind `initiative` whose scope touches
   the new epic, before you write it. Name one as the epic's parent or write `none` with
   a reason; never duplicate an epic an initiative lists. Planning an initiative:
   `templates.md`.
4. Planning an epic is work on it: claim it `explicit` (`board-claim` §1, no `branch`).

## 2. The epic's body

Titles and summaries follow `templates.md`; `prose_check` each when offered. The epic body has its sections: Problem, Outcome
check, Scope, Out of scope, Stories, Decisions, Risks and open questions, Release, Gates,
and an `Initiative:` line in Context. The outcome check is one or two checkable criteria,
beyond "every child is closed". Append a missing section as a draft with `issue_update`,
keep the person's text, and say so. Fill the Stories
table in step 5.

## 3. Slice the stories

- **Vertical slices**: each story leaves the system working and merges alone, as one
  PR in one session. Over the largest `pickup_sizes` value? Split it again.
- **New system**: the first story is a walking skeleton, the thinnest end-to-end path.
  An epic that changes an existing, working system skips it.
- **Kind per story**: `story` (a user-visible change), `chore` (technical work with its
  own PR), `bug` (a failing repro), `spike` (timeboxed; its output is a `finding`) or
  `research` (sourced knowledge concepts). Plan no `finding`: a spike or research story
  produces it.
- **Questions** are not stories. One that blocks planning: `board-needs-person` on the
  epic; a `chore` or `spike` only when answering it is work.
- A choice the work will make is a Decision concept in that story's PR, never an issue.

## 4. Write each story

Use the story body in `templates.md`: a line on what changes and why, exactly one
`## Acceptance criteria` heading (numbered `AC1`, `AC2`, ..., each naming its evidence,
at least one error or rejection case), `## Steps`, and `Blocked by` lines only
alongside a native link (step 5). A spike states its timebox and the question it answers.

## 5. Create and link

For each story, in dependency order:

1. `capture(title, note=<body>, repo, labels=["agent-proposed"], profile)` (if the server's
   `capture` accepts `issue_type`, `parent`, `milestone` and `fields`, you may pass them in
   one call; Kind names belong in `issue_type`, never in `labels`).
2. Kind (strictly before `sub_issue_add`): `issue_type_set(number, issue_type=<Kind's type
   name>)`. A repo without Issue Types uses a `kind:<kind>` label through `issue_labels`
   instead, never both.
3. `sub_issue_add(parent=<epic>, child=<number>, repo)` — only after step 2 sets the child's
   Kind, or an epic refuses an untyped child.
4. Each dependency: `issue_blocked_by_add(number, blocker, repo)`. Never make a cycle.
5. With the Board level: call `project_get(project)` once to see which fields exist on this
   board, then `project_add_item` and fill only fields that exist on the board with
   `project_set_field` (using multi-field `fields={...}` when offered) as
   `.gtd/kit/knowledge/model/board-fields.md` says (`Size`, `Priority`, `Target date`, plus
   `Epic`/`Owns`/`Gates`/`Lane` only when `project_get` lists them). A person's value wins.
   Then do the same for the epic itself.

When every story is linked, fill the epic's Stories table with `issue_update`. An item
a sync creates (an experiment from `experiment_record`) exists only once the sync runs
on the default branch: parent it then with `sub_issue_add`, or `capture` a chore for it.

Steps stay a checklist in the story body; sub-issues as steps only where
`.gtd/BOARD.local.md` says so. They are never claimed or given a PR.

## 6. Check each story

When `whoami` lists the Readiness group, call `item_ready(repo, number, project)` on
every story. `needs-refinement`: fix what `missing` names and
check again. `ready-blocked` is fine for a story waiting on a sibling. Without the tool,
say in the report that readiness is unchecked.

## 7. Hand to a person

- Never add `agent-ready` or `run-agent`, never remove `agent-proposed`, never start a
  story you proposed: a person promotes it.
- Ask once, on one screen: the outcome check, then each story's title, Kind, Size and
  blockers, with links.
  - Four stories or more: epic-intent approval comes first.
    `item_report(state="waiting", attention=..., needs=<profile's owner_needs>,
    note="Approve the plan or comment changes")`, and the epic's `Gates` says
    `G1 open: add agent-ready to approve the plan`.
  - Three or fewer: no intent approval; the person adds `agent-ready` to each story.
- `item_release(done=<stories created>, left=<open questions>, next="a person
  promotes the stories")` (pass `remaining` only on servers whose schema has no `left`).
  Comments asking for changes: claim again and revise.
