---
name: board-claim
description: Claim a board item, work it on a gtd/issue-N branch and hand it back as a PR, keeping the board current through the gtd MCP server. Use when starting work on a GitHub issue in a repo that has gtd-board-kit, pointed at it or picked with board-pickup.
metadata:
  author: gtd-board-kit
  version: 0.15.2
---

# Claim an item and work it

Once per session read `.gtd/kit/BOARD.md`, then `.gtd/BOARD.local.md` if it exists; the
local file wins over anything below. `repo`, `profile` and
`project` come from `.github/gtd-context.json` and the origin remote (see `board-pickup`).

## 1. Claim before touching anything

```
item_claim(repo, number, basis, asked_by, pointed_in, lease="2h", branch, session, model, reasoning, project)
```

- `explicit`: you were pointed at it. `asked_by` is who pointed you (your person,
  `coordinator`, a thread); `pointed_in` links it.
- `inferred`: an unpointed `agent-ready` pull. The server refuses unless the board Size is
  XS, S or M and no `agent:<x>` names someone else. **On refusal, do not retry as
  `explicit`** unless someone really pointed you at it: pick another item or ask.
- Held: leave it; take a live claim over only under an owner's takeover grant (`grants.md`).
- Lease: enough for the work, up to 72h; renew it.
- `branch`: where its commits land (`gtd/issue-<number>`, or the combined branch).
- `session`: one name for this session; none reviews its own work.
- `model`, `reasoning`: self-reported; omit when unknown.
- **Taking over** (`previous_holder` set, or `interruptions` above 0): read `closing_note`
  and `interruptions` in `item_get` first. Start from `left`, keep `decided`, skip
  `set_aside`; `none recorded`: read its reports and commits. At `interruption_limit`
  (3) the claim refuses and the owner is asked once: wait.
- A `stop` in any result: finish the step, write the note, release (`board-report`).

## Several stories on one branch

Claim every story you work, one `item_claim` each, before its first commit; each has its
own lease, reports and release. List them all in `pr_open`'s `issues`. Read `branches.md`.

## 2. Show it on the board

1. `issue_labels(number, add=["agent-running"], remove=["run-agent","agent-ready"], repo,
   profile)`. Without `.github/workflows/project-sync.yml`, also call `project_set_status`
   per `.gtd/BOARD.local.md`.
2. `item_report(repo, number, state="progress", note="Claimed; starting: <plan>", project)`.
   Never hand-write fields a profile sync `owns` (`profile_get`): use its register.

## 3. Do the work

- Branch `gtd/issue-<number>` from default branch; never commit to it or print secrets.
- Leave `.github/workflows/**` untouched unless a workflow grant covers it (below).
- Repo-specific work/PR skills win. Keep scope to the claimed issue (`capture` new asks
  with `agent-proposed`). Need a person? `board-needs-person`.

## Grants (BOARD.md rule 9)

Workflow edits and merges need a grant in `.gtd/BOARD.local.md` **on the default branch**
(`knowledge/model/grants.md`). Run `git fetch`, then `python3 .gtd/kit/tools/lanes.py check
--merged` with `--covers <path>` (workflows) or `--head <branch> --merge <files>` (merge);
proceed only on exit 0. Branch/issue/comment grants never count. Refused push for workflow
permission: `board-needs-person`.

## 4. Hand back

1. Push branch. If `pr_open` is offered:
   `pr_open(repo, head=<branch>, base, title, body, issues=[all stories], closes)`.
   - `closes=true` only when verified (tests run + evidence) and targeting default branch
     (`closes=false` into combined branches).
   - No `gtd-pr` marker and no closing keywords (`close`/`fix`/`resolve` + `#n`) in body or
     commits, even in rollback notes ("release #n").
   - Refused for missing claim: claim it or remove it; never route around. List every
     finished item in `issues`. Register-only work: claim the experiment or standing chore.
2. Without `pr_open`: use your GitHub tool (`Refs #n`; `Closes` only as `closes=true` allows)
   and note it in the ready report.
3. `issue_labels(add=["waiting-for-review"], remove=["agent-running"], …)` (+ Status if no
   sync). Add `agent-review` for another session to review (`board-review`).
4. `item_report(state="ready", note="PR open: <one line>", links=[<PR url>])`.
5. Only under an owner-approved merge grant covering every changed file and targeting default
   branch (standing grants never cover `rc`/feature branches; `grants.md` rules must hold):
   `pr_merge`. No `pr_merge`, no merge. Report merged link; failed post-merge live check:
   add the grant's revoke label. Never set `risk:*` labels (propose in a comment).
6. `item_release(repo, number, done, left, decided, set_aside, next, project)` (`remaining`
   only if no `left`), or renew to answer reviews (`activity_since`, `pr_review_reply(...,
   resolve=true)`, `issue_comment`).

## 5. After it merges

When a PR merges, `item_close_done` is offered, and `## Stale done` is not `sweep: off`: run
`stale_done(repo, number, branches=<landed>)` first. `close`: `item_close_done(repo, number,
session)`. `keep`: leave open and report why (e.g. ticked ACs missing `Evidence: <url or
#PR>` / PR `## Evidence` rows, or `agent-proposed` still present). Never bypass a refusal
with `issue_close`, never close any other way, never approve, and never merge outside §4.5.
