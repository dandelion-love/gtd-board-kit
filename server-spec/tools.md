# 06. Tools

Names and argument names are the contract: the kit's skills call them literally. Types are
JSON Schema types. `repo` is always `owner/repo`; `project` is always `owner/number`.
"Class" is the preset class from [transport-and-identity](transport-and-identity.md#presets).

Common rules for every tool:

- `repo` and `project` are checked against the allowlists before anything else. When a tool
  allows them to be omitted, the server's default is used, and a server with no default
  refuses.
- Tools that do not use `project` MUST still accept it and ignore it, so an agent following
  "pass `repo` and `project` on every call" (BOARD.md rule 2) is never refused for it.
- Reads re-read GitHub; no cross-request cache ([architecture](architecture.md#where-state-lives)).
- Results are structured content. A list result that can be long is paged with
  `limit` and `cursor`, and returns `has_next_page` and `next_cursor`.
- A single-select value (Status, Priority, Size) is resolved by **name** against the
  board's live options at call time; an unknown name refuses and lists the real ones.

## Level: Core

### Identity and context

| Tool | Class | Arguments | Returns |
| --- | --- | --- | --- |
| `whoami` | desk | none | see [transport-and-identity](transport-and-identity.md#whoami) |
| `profile_list` | read | none | `profiles`: `{name, description}` list, and `default` |
| `profile_get` | read | `name?` | the profile, see [repo-context-and-profiles](repo-context-and-profiles.md#profiles) |

### Finding work

| Tool | Class | Arguments | Returns |
| --- | --- | --- | --- |
| `list_next_actions` | read | `repo`, `context?` (one label; empty for all open), `limit?` (default 30), `resource?` (a registered resource id; see [machine fit](machine-fit.md)) | open **issues** (never PRs) with `number`, `title`, `labels`, `url`; with `resource`, an object `{resource, items, held_back}`: `items` are the open issues that fit its card (the same rows) |
| `issue_list` | read | `repo`, `state?` (`open`, `closed`, `all`), `labels?` (all must match), `limit?`, `query?` | the same shape; query results also report `truncated`, `incomplete`, and `search_warning` |
| `issue_blocked_by_list` | read | `repo`, `number` | the issues blocking it (native blocked-by links), each with `repo`, `number`, `title`, `state` |
| `project_get` | read | `project` | board `id`, `title`, `url`, `fields` (name, type, options), `status_options` (the live column names) |
| `project_items` | read | `project`, `limit?` (1 to 100, default 50), `cursor?` | one page of items **in the board's manual order**: `repo`, `number`, `title`, `labels`, `state`, `status`, and every field value by name |
| `project_item_find` | read | `repo`, `number`, `project` | the item for that issue with every field value, archived or not; refuses if it is not on the board |
| `project_views_list` | read | `project` | the board's views: `number`, `name`, `layout`, `filter`, `fields`, `sort`, `group_by` |

A server in `enforce` intake-check mode also omits from `list_next_actions` an item whose [intake check](#the-intake-check) is `needs-more` or `decline`; `issue_list` still lists it.

When supported, `issue_list(query=...)` finds compact issue candidates in the named
repository without returning every board item. `query` is 1–10 keywords, at most 200
characters; all words match in title or body. `state` and all `labels` still filter,
and the search limit is 1–100. Results are relevance-ordered candidates, not a duplicate
verdict. `truncated` signals more matches and `incomplete` signals a provider-incomplete
search. An indexed search can miss recent changes even when both are false; the
`search_warning` states this. An empty result never proves a duplicate does not exist.
Use a few distinctive terms, refine if needed, then `issue_get` only the candidates that
need inspection. This search covers repository issues, not membership in a Project;
PRs are excluded. It cannot be combined with the direct body `marker` lookup, which
retains its read-after-write semantics. Servers predating this extension may not support
`query`; check their advertised tool schema before using it.

### Claims and reports

Semantics and records are in [claim-records](claim-records.md). All five take `repo` and `number`,
refuse a pull request ("claim its issue instead"). `item_claim`, `item_renew` and
`item_report` refuse a closed issue; `item_get` and `item_release` work on one, so a holder
can still let go of an item a person closed to stop it (a standing lane's fast stop). Each write returns the folded item as `item_get` does, plus `event`,
`comment_url`, `board` (`{project, written}`) and `warnings`; `item_claim` also returns `ready` (below).

| Tool | Class | Further arguments | Refuses when |
| --- | --- | --- | --- |
| `item_get` | read | none | never, for an allowlisted issue |
| `item_claim` | work | `basis` (`explicit` or `inferred`, default `explicit`), `asked_by` (required for `explicit`), `pointed_in?`, `lease?` (default `2h`, max `72h`), `branch?`, `purpose?` (`work` or `review`, default `work`), `session?`, `handoff?`, `project?` | someone else holds an unexpired lease and the caller has no counting [takeover grant](../knowledge/model/grants.md#takeover-grant) naming that holder (a `review` claim naming `handoff`, the head review handoff addressed to the caller, is the one exception: it sits beside the holder's claim, [milestone handoff](milestone-handoff.md#authority), and is refused `self-review` from the holder's session); `session` longer than 200 characters; `review` and **any** of: `inferred`; no `session`; `session` equal to the `mandate.session` of an earlier `work` claim on the issue (below); `branch` is not a valid branch name (below); the caller already holds it ("use item_renew"); the item has reached the [interruption limit](claim-records.md#the-interruption-limit) and its owner has not answered `retry` (`interruption-limit`, naming the open question); `inferred` and **any** of: no `agent-ready` label; an `agent:<x>` label names a runtime other than the caller's (`agent:any` is fine; `agent:human` always refuses); a `needs:*`, `blocked` or `agent-proposed` label; the board (when `project` is given and readable) has a `Size` that is not in the profile's `pickup_sizes`, or no Size at all |
| `item_renew` | work | `lease?`, `project?` | the caller is not the holder |
| `item_release` | work | `done?`, `left?`, `decided?`, `set_aside?`, `remaining?` (alias of `left`), `next?`, `handoff_to?`, `project?` | the caller is not the holder; `left` and `remaining` both given with different values |
| `item_report` | work | `state?`, `note?`, `attention?`, `needs?`, `links?` (URL list), `done?`, `left?`, `decided?`, `set_aside?`, `answering?`, `decision?` (`retry` or `hold`), `project?` | `decision` without `answering`, or not one of the two words; `decision` (`retry` or `hold`) from a principal that is not an owner (`owner-required`, checked after the two refusals before it, nothing recorded; a server with no owners configured refuses every one); none of `state`, `attention`, `note` given; `state` not in the six words; `state` from a non-holder; `attention` without `needs`, or `needs` not a `needs:*` value of the repo's profile; `answering` with no `note`, with `attention`, or naming a comment that is not the item's open attention (`not-open-attention`, listing the open one's id, or saying there is none), except `decision` `retry` naming the item's escalation when its attention is no longer open, held or cleared by an unrelated report ([interruption limit](claim-records.md#the-interruption-limit)) |

`branch` names the branch the caller's commits for this item land on: the item's own
`gtd/issue-<n>` branch, or an integration (release-candidate) branch that combines
several stories. The server stores it as `mandate.branch` and never reads or writes the
branch itself. A valid name is 1 to 200 characters of letters, digits, `.`, `_`, `-` and
`/`; it does not start with `-` or `/`, end with `/`, `.` or `.lock`, or contain `..` or
`//`. Each call claims **one** item; claiming several stories for one branch is one call
per story (see [claim records](claim-records.md#several-items-one-branch)).

**Takeover under a grant.** When the caller is the `grantee` of a counting, unexpired takeover
grant on the item's repo whose `holders` include the current holder (or `any-agent` and the
holder is an `agent:*` principal, never a person), a claim on a live lease succeeds: the server
writes it with `takeover_of` the holder and `grant` the block's name, and the comment says
"Taken over from <holder> under takeover grant <name>". A grant counts only as
[grants.md](../knowledge/model/grants.md#takeover-grant) says (owner approval, every field,
not expired); one that does not refuses the claim and says why. Without a grant, or with a
holder outside its scope, the claim refuses as above. `item_claim_clear` is the owner's other
route.

**Review claims.** `purpose="review"` claims an item to review it (the kit's
`board-review` skill), not to build it. It is a normal claim: one holder, a lease, the
same records and fold. `session` is an opaque name the caller gives for its own session
(a runtime session id, or a token it makes once and reuses); the server stores it as
`mandate.session` and never checks it against anything else. A review claim refuses
when its `session` matches the `mandate.session` of any earlier `claim` record on the
issue whose purpose is `work` (a missing `purpose` reads as `work`), so **no session
reviews work it did**. A fresh session of the same principal may review: the principal is
not compared. The check is honest-mistake protection, not a defence against a caller that
lies about its session. `item_ready` is not run for a review claim, and `ready` is null.

**The ready verdict on a claim.** A server that offers `item_ready`
([ready check](ready-check.md)) runs it on the issue before it writes the claim and returns
the answer as `ready`: `{verdict, missing, blockers}`, the same values `item_ready` gives
for that issue and board. A verdict other than `ready` adds one line to `warnings` naming
the verdict and the failed rules (`not ready: needs-refinement (acceptance-criteria)`).
The claim **never refuses on the verdict**, for `explicit` or `inferred`: a person who
pointed an agent at an item has made the call, and an `inferred` claim already has its
label and Size rules above. `ready` is null when the server does not offer `item_ready`,
when `item_ready` would refuse the issue (an epic), or when the check fails; a failed check
adds a warning and the claim goes ahead. Only `item_claim` returns it; `item_renew` does
not re-run the check.

**The closing note.** `item_release` and `item_report` take the four parts of the
[closing note](claim-records.md#the-closing-note): `done`, `left`, `decided`, `set_aside`
(each at most 4000 characters, as notes are). **None is required**, so a release in the old
form (`done`, `remaining`, `next`) still succeeds. `remaining` is an alias of `left`: given
alone it is stored as both; given with a different non-empty `left`, the call refuses. A
release that carries none of the four parts (and no `remaining`), and a report with
`state` `ready`, `failed` or `dropped` that carries none, succeeds with a warning that
names the four. The result's `closing_note` shows the stored parts with `none` for an empty
one.

**Item needs.** A story may declare what a machine must have to finish it, in a `## Needs`
section of its body, one `- Name: value` line each, every line optional:

```
## Needs

- Graphics memory: 20 GB
- Tools: voice, ffmpeg
- Longest run: 2 hours
```

`Graphics memory` is a positive number of GB. `Tools` is a comma-separated list of names
of lowercase letters, digits, `.`, `_` and `-` (at most 40 characters, read as lowercase,
repeats listed once). `Longest run` is a positive number with a unit: minutes (`m`, `min`,
`minutes`), hours (`h`, `hours`) or days (`d`, `days`), read as minutes. The section ends at the next heading or at a line of three or more dashes (a server's sign-off starts with one). A section inside an HTML comment or a fenced code block is not read. Comments and fences are read in one pass, so a marker of one inside the other is ignored. A line that names
none of the three, or repeats one, is an error. `item_get` returns `needs` for the item:
`{declared, graphics_gb, tools, longest_run_minutes, longest_run_source, runs_anywhere,
errors}`. An item with no `## Needs` section, or one with no valid line, has
`runs_anywhere` true and `declared` false; nothing declared never refuses and never hides the
item. When no `Longest run` is declared and the board Size is known, `longest_run_minutes`
is the Size default and `longest_run_source` is `size`: `XS` 15, `S` 60, `M` 240, `L` 1440,
`XL` 4320 minutes (a profile may override Sizes with its own `size_run_minutes`, Size to whole minutes above 0, and a server reads that before this default; a Size it leaves out keeps the default). With a
declared run the source is `declared`; with neither it is null. A server that writes an
issue body (`issue_update`, `issue_create`) **refuses** a body whose `## Needs` section has
an error and names the offending line or value; a body with no section is never refused. A
server that does not read the board has no Size and returns no default. The field is
additive: a client that does not read `needs` is unaffected. Check R12 holds a server's
parser to [needs_cases.json](../conformance/needs_cases.json).

**Interruptions and the last worker's note.** `item_get`, and so every result that returns
the folded item, shows `interruptions`, `previous_holder` and `closing_note` as
[claim records](claim-records.md#interruptions) define them; `item_ready` returns the same
three. A claim record carries `interruptions` for people reading the comment.

Every record these tools post ends with a [sign-off](sign-offs.md) carrying the claim's
`session`, and each result returns it as `signoff`.

**Answering a question.** `item_report` with `answering` (the comment id of the item's open
`attention`, which `item_get` returns as `attention.comment_id`) records that a person
answered it, from **any** principal: the person's own words go in `note`, quoted, with the
time and where they said it (a session chat, the answer page, a call). The record clears
that attention, so the folded `status` is what it would be had no question been asked: the
holder's last report from before the question (a question asked with `state` such as
`waiting` does not outlive its answer; the report it replaced returns, see the fold in
[claim records](claim-records.md)), else claimed, blocked, handoff or open. A server that writes the
board's Status writes that derived Status, in the profile's own column names, in the same
call. It never removes the `needs:*` label: taking it off is the person's call, and the
result warns while the label is still on. The record is the reporter's quote, not the
person's own act; the answer page writes this record for the person who answered there.
`decision` goes with `answering` on an interruption question ([interruption
limit](claim-records.md#the-interruption-limit)): `retry` resets the count and offers the item
again. Both words are an owner's: a `decision` from any other principal refuses `owner-required` and records nothing, the same rule as the backlog decision. An older client that never sends `answering` is unaffected: a later report of any kind
still clears the attention, as before.

`item_report` with `attention` also adds the label `needs:<needs>` to the issue (adding is
idempotent; it never removes one). A failed label write is a warning, the record stands.
`state=dropped` releases the claim. A server MUST NOT default `needs` to a particular
person's value; when the agent omits it with an `attention`, refuse and list the profile's
values (the skill then picks the profile's `owner_needs`). A server in the
[Notifications](notifications.md) group also posts one ping comment for the ask and
returns `ping`; any other server returns no `ping` and notifies nobody.

### New activity

An agent that holds an item, opened a PR through `pr_open`, or takes part in a channel
must see what other people and agents wrote there since it last looked, without reading
each issue in turn. `activity_since` is that one read. It is a **pull**: it sends no
notification to anyone, so it never adds to a person's inbox (a person is notified only
when they must act).

| Tool | Class | Arguments | Returns |
| --- | --- | --- | --- |
| `activity_since` | read | `repo`, `since?` (RFC 3339; default 24 hours before the read), `limit?` (1 to 100, default 50), `cursor?` | `since` (the one used), `read_at`, `entries`, `scanned` (`{held, prs, channels}`), `warnings`, `has_next_page`, `next_cursor` |

What it covers, in `repo`, for the **caller's principal** only:

| `source` | Which issues | Which conversation |
| --- | --- | --- |
| `held` | every issue, open or closed, whose fold names the caller as holder | issue comments |
| `pr` | every pull request whose `gtd-pr` marker names the caller in `by` ([opening pull requests](#opening-pull-requests)) | issue comments, reviews (any state, with or without a body) and inline review comments |
| `channel` | every channel issue of the repo (the Channels group's rule) | issue comments |

An entry is conversation created **after** `since`: never a claim record, a run-state
record, an item body or anything else a reader parses as a record (a pasted marker from
an untrusted author is conversation, as in the fold). Entries are oldest first, ordered
by `created_at` then the entry's own id. Each has `source`, `repo`, `number`, `title`
(of the issue or PR), `kind` (`comment`, `review` or `review_comment`), `author` (the
GitHub login), `via_server`, `created_at`, `url` (of the entry) and `excerpt` (the first
500 characters of its body, empty for a bare review), plus `review_state` on a review
and `path` on a review comment.

`via_server` is true when the author is an identity the server writes as (a record
author). The server writes for every agent under that identity, and some deployments
write as a person's own account, so such an entry may be the caller's own comment,
another agent's or that person's. The caller skips only the entries whose `url` its own
writes returned.

A server may find the issues by listing those **updated** after `since` (a new comment
or review updates its issue). It caps that scan; past the cap it reads the most recently
updated first and adds a warning naming the cap.

**The cursor.** `read_at` is the read's watermark: the server's clock when the first
page was read (GitHub times are whole seconds, so a server may set it a second early). A
read lists only entries created at or before `read_at`, and every page of it returns the
same `read_at`: `next_cursor` carries it, so an entry written while the caller pages
waits for the next read instead of slipping past the cursor. Pass `next_cursor` with the
same `since` until `has_next_page` is false, then keep `read_at` and pass it as `since`
next time: each entry comes once. A caller with nothing kept omits `since` and gets the
last 24 hours; a caller that keeps `read_at` before the last page skips the entries
still unread.

### Issues

| Tool | Class | Arguments | Notes |
| --- | --- | --- | --- |
| `capture` | work | `title`, `note?`, `repo`, `labels?` | Creates an issue. `labels` follows the same rules as `issue_labels` (so `run-agent` refuses and `agent-review` is allowed), so an agent can file `agent-proposed` work in one call (BOARD.md rule 8) |
| `issue_comment` | work | `repo`, `number`, `body`, `session?`, `role?`, `review_stage?`, `review_verdict?` | Comment on an issue or PR, ended with the server's [sign-off](sign-offs.md); returns `url` (the posted comment's GitHub URL), `comment_id`, `body` and `signoff`. A body containing a record marker ([claim-records](claim-records.md#record-format)) or a sign-off marker refuses: records come only from the `item_*` tools and sign-offs only from the server. `role` is `worker`, `reviewer`, `coordinator` or `owner` (a person only). `review_stage` and `review_verdict` go together and need the caller's live review claim ([review verdicts](sign-offs.md#review-verdicts)), and refuse on a PR number. On a PR number the comment follows [pull request writes](sign-offs.md#pull-request-writes): it is written under the server's App identity, so a server that offers `pr_open` must be able to read and comment on its PRs (PR5) |
| `issue_labels` | work | `repo`, `number`, `add?`, `remove?`, `profile?` | Adds and removes labels the repo's profile declares, plus any `area:*`. A label outside the profile refuses and lists the profile's labels. Adding `run-agent` refuses (a person, or a server's own dispatch tool, starts a run); adding `agent-review` is allowed (an agent may ask another session to review its work); removing either is allowed. `profile` defaults to the repo's `gtd-context.json`. Does **not** set Status |

### Optional on Core, needed by some skills

| Tool | Class | Arguments | Notes |
| --- | --- | --- | --- |
| `project_report` | work | `project`, `profile?`, `post?` (default false), `force?` | Builds the board's status update from labels, fields and claims: a health (`ON_TRACK`, `AT_RISK`, `OFF_TRACK`) and sections for "step in", "in flight", "done this week", "progress". With `post`, posts it only when the health changed or the last post is a week old, unless `force` |

## Level: Board

All take `project`. Writes to an issue's item add the issue to the board first if needed.

| Tool | Class | Arguments | Notes |
| --- | --- | --- | --- |
| `project_add_item` | work | `repo`, `number`, `project` | Returns the item id |
| `project_set_status` | work | `repo`, `number`, `status`, `project` | Status by column name, live options; used where the repo has no bridge |
| `project_set_field` | work | `repo`, `number`, `field`, `value?`, `clear?`, `project` | Any field by name. Single select by option name; text and number as text; date as `YYYY-MM-DD`. `clear=true` clears |
| `project_item_move` | work | (`repo` and `number`) or `item_id`; (`after_repo` and `after_number`) or `after_item_id`, or none for the top; `project` | Changes the board's manual order (the queue) |
| `project_item_archive` | work | `repo`, `number`, `unarchive?`, `project` | |
| `project_status_update` | work | `body` (at most 2048 bytes), `state?`, `project` | Posts a board-level status update |
| `project_draft_add`, `project_draft_update`, `project_draft_convert` | work | draft `title`, `body`; `item_id`; target `repo` | Draft items and turning one into an issue |

**Priority.** `Priority` is a closed single select: `P0`, `P1`, `P2`, `P3`, meaning what
[priority levels](../knowledge/model/board-fields.md#priority-levels) says. A server
accepts exactly those four (never fewer than it accepted before: a server that took `P1`
to `P3` now also takes `P0`). `project_set_field` on `Priority` refuses any other value
and the refusal lists the four. A caller that is an agent principal may write `Priority`
only into an empty field (one suggestion), and a refusal on a field that already holds a
value says it is set; a person's principal may change it. One exception: under the owner's
[priority grant](../knowledge/model/grants.md#priority-grant) the `grantee` may raise (never
lower or clear) a value an agent wrote, and is refused on a value a person set. Every
`Priority` write a server makes for a named caller is recorded on the item as a `priority`
record (`by`, `from`, `to`, and `grant` when one allowed it), best effort: a record that
fails to post is a warning and leaves that value un-raisable. A value with no such record,
or one the field shows changed after its record, counts as a person's. Without trusted
record authors a server refuses every granted raise.

## Optional groups

A server MAY offer any of these. A repo that relies on one says so in its
`.gtd/BOARD.local.md`; the core skills never require them. Names are reserved: a server
that offers the capability uses the name.

| Group | Tools | What for |
| --- | --- | --- |
| Issue structure | `issue_update`, `issue_close`, `issue_reopen`, `issue_assign`, `issue_milestone`, `issue_type_set`, `issue_parent`, `sub_issue_add`, `sub_issue_remove`, `sub_issues_list`, `issue_blocked_by_add`, `issue_blocked_by_remove` (work, lists read). `issue_close` takes `repo`, `number`, `reason?` (`completed` or `not_planned`); the blocked-by pair takes `repo`, `number`, `blocker`, `blocker_repo?`, and `issue_blocked_by_add` passes GitHub's reason through when GitHub refuses a link (it refuses a dependency cycle); `sub_issue_add` takes `repo`, `parent`, `child`, `child_repo?`, `replace_parent?`; `issue_type_set` takes `repo`, `number`, `issue_type` or `clear`; `issue_parent` (read) returns an issue's parent or null. `sub_issue_add` and `issue_type_set` refuse a write that breaks a [parent rule](repo-context-and-profiles.md#kinds), naming the rule | Editing issues beyond labels |
| Readiness | `item_ready` (read): `repo`, `number`, `project?`; `prose_check` (read): (`repo`, `number`) or (`title`, `body?`, `kind?`) | Whether a story is ready to build: `ready`, `needs-refinement` (with what is missing) or `ready-blocked`, by the rules in [ready check](ready-check.md); and whether an item's title and summary say what it delivers, by the rules in [prose check](prose-check.md). Both write nothing. A server with this group also returns `prose_warnings` from `capture`, `issue_update` and `organize` |
| Board lifecycle | `project_create`, `project_update`, `project_template`, `project_copy`, `project_link_repo`, `project_views`, `project_reconcile`, `project_field_update`, `project_field_delete`, `project_item_remove`, `project_workflows`, `project_workflow_delete` (full) | Making and shaping boards from a profile |
| Repo setup | `repo_reconcile_labels`, `work_items_plan`, `work_items_sync` (full; plan is read) | Making a repo's labels and issues match its profile and its files. A sync shows the items' [typed links](typed-links.md) on both ends and makes `depends-on` a native blocked-by |
| Customization | `profile_updates` (read): `repo`, `project?`; returns `profile`, `overrides` (the repo's explicit ones), `inferred` (from the ledger, each `{kind, name, mode}`) and `updates` (each an [upstream change notice](repo-context-and-profiles.md#upstream-change-notice)) | Surfacing profile changes to items the repo skipped or reshaped. A reconciler in the Board lifecycle or Repo setup groups follows [what a reconciler does](repo-context-and-profiles.md#what-a-reconciler-does) |
| Actions | `actions_workflows`, `actions_runs`, `actions_run_get`, `actions_logs` (read); `actions_run`, `actions_rerun`, `actions_cancel` (full) | Reading and driving CI |
| Org setup | `org_issue_types`, `org_issue_type_set`, `webhook_*`, `repo_variables`, `repo_variable_set`, `repo_variable_delete` (full) | Organisation issue types, webhooks, variables. Webhook targets must be on an operator host allowlist |
| Run state | `run_state_post` (work), `run_state_read` (read) | Long runs on compute hosts post `start`, `phase`, `end`, `hold`, `release`, `spend` events to a run-state channel issue named in the repo's layer. `by` here is provenance text, not identity: the record is still stamped with the principal |
| Channels | `channels_list`, `channel_comments_read` (read), `channel_comment_post` (work) | Long-lived discussion issues a repo names as channels |
| Dispatch | `dispatch`, `review_status`, `clarify`, `organize` | Starting an agent run from a label, reading review state, GTD clarify and organize steps. A server that starts runs from `run-agent` also starts a review run from `agent-review`: see [review requests](#review-requests) |
| Issue artifacts | `issue_artifact_list`, `issue_artifact_get` (read); `issue_artifact_create`, `issue_artifact_update` (work) | Evidence and plans kept on an issue as GitHub issue artifacts. See [issue artifacts](#issue-artifacts) |
| Pull requests | `pr_open`, `pr_review`, `pr_review_reply` (work); optional `pr_merge` (work) | Opening a pull request under the server's own identity for the agent that asked, so the owner can review and approve it, and reviewing one or answering its review threads, signed. See [opening pull requests](#opening-pull-requests) and [reviewing pull requests](#reviewing-pull-requests) |
| Comment edits | `comment_update` (work): `repo`, `comment_id`, `body`, `session?`; `comment_redact` (work): `repo`, `comment_id`, `find`, `replace`, `session?` | Correcting a comment the server wrote, through the server, so the edit is signed instead of made with `gh` under a person's credentials. See [editing comments](#editing-comments) |
| Stop | `item_stop` (work): `repo`, `number`, `reason?`, `wind_down?`, `session?`; `item_stop_clear` (work): `repo`, `number`, `note?`, `session?`; `item_claim_clear` (work): `repo`, `number`, `reason` | The owner asks a worker to wind down, as a signed record the server checks the owner for, mirrored by a label. See [stopping an item](#stopping-an-item) |
| Stale done | `stale_done` (read): `repo`, `number?`, `branches?`, `limit?`; `item_close_done` (work): `repo`, `number`, `branches?`, `session?` | Finding open items whose merged work meets every acceptance criterion, and closing one only when the server's own check says so. See [closing finished items](#closing-finished-items) |
| Stall check | `stall_check` (read): `repo?`, `mode?`, `silent_after?`, `handoff_after?`, `limit?`, `project?` | Listing the open items nobody is moving: a live claim with no recent report, a handoff nobody holds, an expired claim never released and a leftover status label, and saying when a person must act. Started by hand, never by a scheduler. See [checking for work that stands still](#checking-for-work-that-stands-still) |
| Backlog review | `backlog_review` (read): `repo?`, `mode?`, `limit?`, `project?`; `backlog_decide` (work): `repo`, `number`, `decision`, `note?`, `session?` | A regular review of open items by Priority and age, and the owner's promote, park or drop recorded on the item with its date. Started by hand, never by a scheduler. See [backlog review](#backlog-review) |
| Intake | `intake_list` (read), `intake_ack` (work); optional `intake_check` (work) | Requests other projects file into a repo, the acknowledgement each one gets, and which are overdue; and the clear, small, fits check a new item gets before it is ordered. See [intake](#intake) and [the intake check](#the-intake-check) |
| Registers | `record_get` (read): `repo`, `id`, `ref?`; `record_append` (work): `repo`, `register`, `record` | Reading one register item folded and upgraded, and appending one record to it, by the rules in [register records](register-records.md): the server fills the envelope, validates, writes the item's page as one commit, and refuses a result carrying a machine's facts. A server with this group shows register items on GitHub as that section says |
| Experiment evidence | `experiment_evidence_get` (read): `repo`, `id`, `result_line_sha256`, `ref`; capability `experiment-evidence:1` | Discover one exact result receipt without fetching or replaying artifacts; see [experiment evidence](experiment-evidence.md) |
| Notifications | `notify_get` (read); adds `ping` to `item_report` and a review request to `pr_open` | One ping per ask, under an identity other than the person pinged. See [notifications](notifications.md) |
| Machine fit | `list_next_actions` with `resource`; a card on `resource_register` and `resource_update` | Offering a machine only the items it can finish, and saying why the others were held back. See [machine fit](machine-fit.md) |
| App board | `app_board` (read): `project?`, `repo?` | One call for the unified app's board screen: columns, workers, time left, items waiting for the caller. See [app board](app-board.md) |
| Milestone handoff | `handoff_send`, `handoff_ack`, `handoff_cancel`, `handoff_bind`, `handoff_unbind` (work); `handoff_get`, `handoff_list`, `handoff_bindings` (read) | Handing a milestone of an item to another session, with delivery state kept apart from the review verdict. See [milestone handoff](milestone-handoff.md) |

`project_views` (create a profile's views) is a write and sits in `full`. Agents that only
need to **read** views use `project_views_list` (read).

## Checking for work that stands still

Nothing looks for work that has stopped moving: an item is marked stale only when someone
reads it. `stall_check` is that look, as one read. It runs **when the owner or an agent asks
for it**. It is not a lane and has no scheduler entry; a scheduled run needs the owner's own
grant ([standing lanes](../knowledge/decisions/standing-lanes.md)).

Arguments: `repo?`; `mode?` (`watch`, the default, or `speak`); `silent_after?` (a duration
from `15m` to `72h`, default `4h`); `handoff_after?` (same range, default `2h`); `limit?`
(default 30, 100 max); `project?`. It refuses another `mode`, and a duration outside the range.

It lists open issues, never pull requests, of four kinds, with `kind`:

| Kind | Listed when |
| --- | --- |
| `silent-claim` | the claim is live (its lease has not run out) and the holder's latest `claim` or `report` record is older than `silent_after`. A renew is a heartbeat, not a report |
| `unheld-handoff` | nobody holds it, the latest release names a worker (`handoff_to` is a principal, a role or `any`), and that release is older than `handoff_after` |
| `expired-claim` | the lease has run out and the holder never released ([stale-state trap](../knowledge/decisions/stale-state-traps.md) T1). `since` is when the lease ended; `needs_person` uses the `silent_after` limit |
| `stale-label` | `agent-running` with no live claim, or `waiting-for-review` that no open pull request references (trap T2). It carries `label` and `reason` instead of `since` and `quiet_seconds`, and `needs_person` is always false: removing the label is a sweep's act |

An item with no claim, no release and no status label is never listed. When the open pull
requests cannot be read, the `waiting-for-review` half is skipped and `label_check` (`ran`, or
`skipped` with the reason) says so. This differs from the `handoff` entry of
`activity_since`: that shows a handoff to the principal it names, at that principal's own
read; `stall_check` sweeps one repo for whoever runs it and also finds claims gone quiet.

Each finding carries `number`, `title`, `url`, `kind`, `holder` (silent claim) or
`handed_to` (handoff), `since` (the time of the report or release), `quiet_seconds` and
`needs_person`. `needs_person` is true when the quiet time is at least **three times** the
limit for its kind: the worker or the named worker has had three windows. The result adds
`mode`, `checked` (the open issues read), `truncated`, `limits` and `label_check`.

**Watch and speak.** In `watch` mode the result records what it would do in `would` (one
line for each finding with `needs_person`: whom it would ask about which item) and
`speak` is empty. In `speak` mode `speak` lists one question for each such finding
(`number`, `needs`, `question`), where `needs` is the profile's owner value. The tool
writes nothing in either mode: the caller sends each question with `item_report`
`attention`, so the usual ping and the one-ping-per-ask rule apply. It speaks only when
a person must act: with no finding past three windows, `speak` is empty.

## Backlog review

Work should leave the backlog on purpose, not only age in it. The
[backlog review](../knowledge/model/backlog-review.md) is run by a named role, the **backlog
owner**: the board steward holds it and a person decides. It runs on a stated cadence (a
proposal: weekly), **started by hand** by the owner or the steward. It is not a lane and has
no scheduler entry; a scheduled run needs the owner's own grant.

### `backlog_review`

Read. Arguments: `repo?`; `mode?` (only `watch`, the default; any other value refuses, because
an acting mode waits until the owner has reviewed what watch recorded); `limit?` (default 100,
200 max); `project?` (the board whose `Priority` field is read). It reads the open issues of the
repo, never pull requests, and leaves out any with a live claim or `standing`. It returns:

- `digest`: one group for each of `P0`, `P1`, `P2`, `P3` and `unset`, in that order. An item
  with no Priority, or with no board to read it from, is in `unset`; it is never left out.
  Each entry has `number`, `title`, `url`, `priority`, `age_days` and `last_decision` (below,
  or null); entries are oldest first.
- `counts`: items in each group, which add up to the number of open issues read.
- `would`: in `watch` mode, one line for each change the review would propose and does not
  make: an `unset` item "would ask for a Priority" (a person sets it), and an item older than
  60 days with no decision in that time "would ask the owner to promote, park or drop".
- `mode`, `truncated`.

It writes nothing and **never closes, labels or re-ranks an item**: an idle item stays open
until a person says otherwise.

### `backlog_decide`

Work. The item's owner records one decision on an open issue: `decision` is `promote`,
`park` or `drop`; `note` is at most 500 characters. The server checks the caller as it does for
[a stop](claim-records.md#a-stop): an agent, a worker of the item or anyone else is refused
(`owner-required`) and nothing is recorded. It posts one signed `backlog` record carrying
`decision`, `note` and the date, and returns `number`, `url`, `decision`, `at`, `comment_url`
and `signoff`. Recording a decision changes nothing else: `promote` does not set a Priority
or `agent-ready`, `park` does not label, and `drop` does not close. The owner does those, and
the record says why. `item_get` returns the latest `backlog` record of an owner as
`backlog` (`{decision, at, by, note}`) or null.

## Stopping an item

The optional **Stop** group lets the item's owner ask a worker to wind down
([the stop signal](../knowledge/model/stop-signal.md)). Both tools take `repo` and `number`
and refuse a pull request and a closed issue.

| Tool | Class | Further arguments | Returns |
| --- | --- | --- | --- |
| `item_stop` | work | `reason?` (at most 500 characters), `wind_down?` (a duration from `5m` to `24h`, default `30m`), `session?`, `project?` | the folded item as `item_get` does, plus `event`, `comment_url`, `stop` and `warnings` |
| `item_stop_clear` | work | `note?`, `session?`, `project?` | the same |
| `item_claim_clear` | work | `reason` (required), `session?`, `project?` | the caller is not an owner principal (`owner-required`, nothing written); nobody holds the item ("nothing to clear") |

`item_claim_clear` ends the current holder's claim at the owner's word. It checks the owner as
`item_stop` does, from the verified principal and failing closed, writes one signed `release`
record (`by` the owner, `cleared` the holder, `reason`, no `handoff_to`), and returns the
folded item as `item_get` does, plus `event` and `comment_url`. It is not a stop: the item
can be claimed again at once. See [owner clear](claim-records.md#owner-clear).

- **Owner check.** The server checks the caller against the item's owner: the repo owner's
  principal, or a principal the owner named for the item's profile. Any other caller, an
  agent worker of the item included, is refused and **nothing is recorded**. The check is
  made by the server from the verified principal, never from an argument.
- `item_stop` writes one signed `stop` record (`act` `stop`, role `owner`), and sets the
  `stop-requested` label as a mirror. A stop already in effect posts nothing and returns
  `unchanged: true`. `item_stop_clear` writes one `stop_clear` record, removes the label and
  refuses when no stop is in effect.
- **What a worker sees.** `item_get`, `item_renew` and `item_report` return `stop`
  (`{state, by, at, wind_down_until, reason, overdue}`, or null) and, when a stop is in
  effect, a warning `stop-requested` naming the limit. `item_renew` still succeeds on a
  stopped item until `wind_down_until` passes; after it, `item_renew` refuses and names the
  stop, and the lease runs out by itself. **No tool revokes a claim.** `item_release` by the
  holder always works and removes the label.
- **No worker.** A stop on an item nobody holds is recorded with `state` `at-rest`, keeps the
  label, and `item_claim` refuses it, naming the stop, until the owner clears it.
- **A label applied by hand.** When the server learns that the `stop-requested` label was
  added by an actor who is the item's owner, it records the stop as if `item_stop` had been
  called; by any other actor it removes the label and records nothing. The label never
  clears a stop: removing it does nothing to the record.
- A server that does not offer the group ignores the signal; its workers are unaffected.

## Opening pull requests

An author can never approve their own pull request on GitHub. When an agent opens a PR
with a GitHub tool signed in as the owner, the owner is the author and cannot be its
required reviewer. `pr_open` lets the server open the PR instead: GitHub records the
server's own App as the author, and the PR records which principal asked for it. The
agent's identity comes from its sign-in, so no agent needs a GitHub App of its own.

The agent still pushes its branch first, with whatever git access its host gives it.
`pr_open` only opens the PR.

| Argument | Type | Notes |
| --- | --- | --- |
| `repo` | string | `owner/repo`, checked against the allowlist |
| `head` | string | A branch in `repo`. A cross-repository head (`owner:branch`) refuses |
| `base` | string, optional | The branch to merge into. Defaults to the repo's default branch |
| `title` | string | At most 256 characters |
| `body` | string | At most 60000 characters. The server adds the provenance block below |
| `issues` | integer list | The issues this PR works on, at least one. The caller must hold a live claim on each ([claim-records](claim-records.md)) |
| `draft` | boolean, optional | Default false |
| `closes` | boolean, optional | Default false. True only when the work is verified (tested). See below |

The server MUST, in this order, refuse before it creates anything when:

1. `repo` is not allowed (P5);
2. `title` or `body` is too long (X3), or `body` already holds a `gtd-pr` marker (below),
   or a sign-off marker ([sign-offs](sign-offs.md)), or `body` holds a **closing keyword**
   before an issue reference (below);
3. `issues` is empty, or the caller does not hold an unexpired lease on one of them. The
   refusal names each such issue and says to claim it first;
4. `head` is cross-repository, equals `base`, is not a branch of `repo`, or already has an
   open PR into `base` (the refusal gives that PR's URL);
5. a commit message between `base` and `head` holds a closing keyword before an issue
   reference. The refusal names the commit and says to reword it.

**Closing keywords.** GitHub closes an issue when a PR merges into the default branch and
its body or one of its commit messages says `close`, `closes`, `closed`, `fix`, `fixes`,
`fixed`, `resolve`, `resolves` or `resolved` (any case, optionally followed by `:`) then
an issue reference: `#<n>`, `owner/repo#<n>`, or an issue URL. It does this anywhere in the
text, so a rollback note such as "hold or close #<n>" closes that item on merge. That breaks
the items that must stay open (a lane's item, a standing chore) and closes stories before
anyone tested them. Only the server writes a closing line (`closes`, below), so it refuses
the caller's text that holds one, in either mode, and names the keyword and the reference.
The refusal says `closing keyword`. A branch name never closes an issue.

Then it opens the PR **with its own GitHub App credential, never the caller's**, even on a
server that otherwise acts as the caller. A server without such a credential does not offer
`pr_open`. The body it writes is the caller's `body`, a blank line, then this block:

```text
---
Opened through the gtd MCP server for **agent:example**. Works on #<first issue>, #<second issue>.

---
<sub>gtd-sign · agent:example · worker · pr · session build-3 · 2026-01-01T12:00:00Z</sub>

<!-- gtd-sign v1 {"act": "pr", "by": "agent:example", "role": "worker", "session": "build-3", "t": "2026-01-01T12:00:00Z", "v": 1} -->

<!-- gtd-pr v1 {"by": "agent:example", "issues": [12, 15], "t": "2026-01-01T12:00:00Z", "v": 1} -->
```

- `by` is the caller's principal from its token (S1); there is no argument for it.
- The visible line says `Closes #n` for each issue instead of `Works on #n` only when
  `closes` is true, the PR is not a draft, and `base` is the repo's default branch, so
  merging closes the stories. Any other PR leaves its issues open for a person to close
  after testing.
- The JSON follows the record rules in [claim-records](claim-records.md#record-format):
  `<` and `>` escaped, keys sorted.
- The [sign-off](sign-offs.md) sits between the visible line and the `gtd-pr` marker,
  which stays last. Its `session` is that of the caller's claim on the first issue.

It returns `number`, `url`, `author` (the login GitHub shows as author), `by`, `head`,
`base`, `draft`, `issues`, `closes` (whether merging closes the issues), `body` (the
body as written, with the block) and `signoff`.

`pr_open` is `work`, so a `work` agent can use it. It changes nothing else: no labels, no
Status, no claim records; the agent reports with the `item_*` tools as usual.

Two GitHub settings decide whether the owner can then approve:

- The owner reviews as themselves, which works because the App is the author.
- A branch rule that requires approval of the most recent push refuses a reviewer who made
  that push. If the agent's host pushes with the owner's own credential, the owner cannot
  approve under that rule. Turn the rule off, or have the agent push with an identity that
  is not the owner's.

## Merging pull requests

`pr_merge(repo, number, method?)` is optional and **off by default**: a server offers it
only when its operator turned merge grants on, and then merges as the server's own
identity. It merges nothing, and says why, unless all of these hold:

1. The PR is open, ready, unmerged and targets the default branch.
2. It was opened by `pr_open` (the trusted `gtd-pr` marker) for the caller's principal,
   and the caller holds a live claim on every issue the marker names. The principal alone
   is not enough where many sessions share one agent identity.
3. ONE merge grant on the default branch names every file the PR changes (both sides of
   a rename; never `.github/` or `.gtd/`; no patterns). A grant names a file exactly, or
   names a register ([register form](../knowledge/model/grants.md#register-form)) whose
   record page the PR only appends valid records to. The owner approved the PR that
   added that exact block ([owner approval](../knowledge/model/grants.md#owner-approval-of-a-grant)).
4. Every check on the head is finished and green. A pending check is a refusal, not a
   wait. Nobody has requested changes, and there is no conflict.

**Standing grant** ([standing merge grant](../knowledge/model/grants.md#standing-merge-grant)).
When the grant that covers the PR has `paths: all`, `pr_merge` also requires, and refuses
by name when one fails:

- `standing-excluded-path`: a changed path is under `.github/`, or under `.gtd/` other than
  `.gtd/kit` alone.
- `standing-invalid`: the block lacks `scope: own-prs` or a valid `revoked_by`, no `risk_default`, or maps R2 to anything but `owner`.
- `standing-expired`: today (UTC) is after a `date` trigger.
- `standing-revoked`: an open issue in the repo carries a `label` trigger.
- `standing-kit-commit`: a lone `.gtd/kit` repin whose new commit is not on the kit
  repository's default branch.
- `standing-no-review`: the review the PR's risk level needs is missing. The level is the
  highest among the PR's items; an item's level is its `risk:R0|R1|R2` label, counted only
  when `granted_by` added it (the latest wins; others' are ignored), else `risk_default`.
  The block's `review` map gives `checks`, `agent` (a signed `board-review` `looks-ready` or
  approving review from a session other than the author's) or `owner` (an approving review
  by `granted_by` on the current head); a missing level needs `owner`. A lone repin has no
  exemption. The refusal names the level, its source and the missing review.

`method` is `squash` (default), `merge` or `rebase`. It returns the merge commit, the
grant and the owner it names. It never approves, closes an issue or force-pushes.

## Reviewing pull requests

`pr_review` and `pr_review_reply` let an agent review a PR, or answer a finding on one,
through the server, so the review is signed like any comment
([pull request writes](sign-offs.md#pull-request-writes)) instead of going out unsigned
through the agent's own GitHub tool. Both are `work`, both write with the App credential
`pr_open` uses (a server without one does not offer them), and both check the repo and
the caller first, before any App call.

### `pr_review`

| Argument | Type | Notes |
| --- | --- | --- |
| `repo` | string | `owner/repo`, checked against the allowlist |
| `number` | integer | A pull request in `repo`. An issue number refuses |
| `body` | string | The review's summary, at most 60000 characters with its sign-off |
| `event` | string | `comment` or `request-changes`. Nothing else: an agent never approves a PR, because approval is a person's gate. `approve` refuses by name. GitHub refuses `request-changes` from a PR's own author, so on a PR the server's identity opened (every `pr_open` PR) `request-changes` refuses before any write and says to use `comment` with the findings; it is never quietly turned into a comment |
| `comments` | list, optional | Inline comments, each `path`, `line`, `body`, and optionally `side` (`LEFT` or `RIGHT`) and `start_line` for a range |
| `session` | string, optional | As on `issue_comment` |
| `role` | string, optional | As on `issue_comment`; the default is the [PR role default](sign-offs.md#pull-request-writes) |

The server validates everything before it writes anything, and refuses with no review and
no inline comment posted when: the repo is not allowed or the caller is denied; `number`
is not an open PR the server can read; `event` is not one of the two, or is
`request-changes` on a PR the server's identity authored; `body` or any inline
`body` holds a sign-off (`gtd-sign`) or record (`gtd-desk`) marker, naming the marker and,
for an inline comment, its position in `comments`; any body is too long once signed; or an
inline comment's `path` and `line` are not in the PR's diff. A review is submitted in one
GitHub call, so it lands whole or not at all.

The review body and each inline body end with their own sign-off (`act` `pr-review`). It
returns `review_id`, `url`, `author` (the login GitHub shows), `event`, `body`, `signoff`, and `comments`: each inline
comment's `id`, `path`, `line` and signed `body`.

### `pr_review_reply`

| Argument | Type | Notes |
| --- | --- | --- |
| `repo` | string | `owner/repo`, checked against the allowlist |
| `number` | integer | The pull request |
| `comment_id` | integer | A review comment on that PR: the thread to answer |
| `body` | string, optional | The reply, at most 65536 characters with its sign-off. Required unless `resolve` is true |
| `resolve` | boolean, optional | Default false. Resolve the comment's review thread after the reply |
| `session`, `role` | string, optional | As on `pr_review` |

It refuses before any write when the repo is not allowed or the caller is denied, when
`comment_id` is not a review comment on PR `number` in `repo` (naming `comment_id`), and on
the marker and length rules of `issue_comment`. Then it posts the reply (`act`
`pr-reply`) and, with `resolve`, resolves that thread.

The reply and the resolve are two writes, reported apart: the result has `reply_id`,
`url`, `author`, `body` and `signoff` (all null when no `body` was given), `resolved` (true, false,
or null when not asked) and `resolve_error` (why a resolve failed). A reply that posted
stands even when the resolve fails. To retry only the resolve, call again with `resolve`
true and no `body`: it posts nothing, so a retry never duplicates the reply. Answering a
review finding is one call: say what changed and the commit, with `resolve` true.

## Editing comments

`comment_update` and `comment_redact` correct a comment the server itself wrote, on an
issue or a pull request, so a wrong or leaky comment can be fixed without leaving the
board rules ([BOARD.md](../BOARD.md) rule 1). Both are `work`. Neither exists in `read`.
Both check the repo and the caller first, exactly as `issue_comment` does, and both write
with the identity that wrote the comment (on a PR, the App: [pull request
writes](sign-offs.md#pull-request-writes)).

Both **refuse**, naming the reason, when:

- the comment's GitHub author is not the server's own identity (the same authors as
  [C10](conformance.md#claims-core)): a person's comment is theirs to edit;
- the comment is a review comment on a pull request's diff: those belong to
  [`pr_review`](#reviewing-pull-requests), and the refusal names it;
- the new text holds a record marker or a sign-off marker (`comment_redact`: `find` or
  `replace` holds `<!--` or `-->`): only the server writes markers;
- the text is longer than a comment may be, or `body` or `find` is empty.

### `comment_update`

Replaces the prose of one comment. `body` is the new text, with no marker in it.

- It **refuses** a comment that holds a record (`gtd-desk`) or an intake ack (`gtd-ack`),
  and says to use `comment_redact`: a record's meaning is not rewritten.
- The comment's own sign-off stays. The server adds one `edits` entry to that sign-off's
  JSON, `{"by": <caller's principal>, "t": <UTC time>, "session": <if given>}`, and one
  visible line `Edited by <principal> · <time>` above the marker. Entries only ever
  append, in order, so every edit is on the comment. A comment that had no sign-off gets
  one for the caller, `act` `comment`, with the first `edits` entry.
- It returns `repo`, `number`, `comment_id`, `url`, `body` and `signoff` (the marker's JSON, with
  `edits`).

### `comment_redact`

Replaces every literal occurrence of `find` with `replace` in one comment, record or not,
and changes nothing else. It exists for the case where text must come out of a record the
server wrote (a leaked name in a claim's note, a link, a title) without the record's
meaning changing.

- `find` is not empty. It returns `replaced`, the number of occurrences; zero refuses
  ("nothing to redact") and writes nothing.
- The result must leave every marker in the comment parsing to the same JSON **except in
  free-text values**. These never change, in a `gtd-desk` record or a sign-off: `v`, `event`,
  `act`, `by`, `role`, `t`, `session`, `lease_until`, `takeover_of`, `handoff_to`, `state`,
  `attention`, `review`, and in `mandate` the `basis`, `purpose`, `session`, `rule`,
  `policy_version`, `scope.repo`, `scope.item` and `scope.body_sha256`. Keys are never added
  or removed. A `find` or `replace` that would change one of them refuses, naming the
  field. Every other string (a note, a link, a title, `pointed_in`, `asked_by`) may change.
- It appends an `edits` entry to the comment's sign-off as `comment_update` does, with
  `"redacted": true`. A record that carries no sign-off gets one added, as above.
- It returns `repo`, `number`, `comment_id`, `url`, `replaced` and `signoff`.

## Closing finished items

Work often lands where GitHub never closes the item: a PR into an integration branch
carries no closing keyword that acts, and `Closes` is written only for verified work into the
default branch ([opening pull requests](#opening-pull-requests)). Items then stay open
after their work is done. `stale_done` finds them and `item_close_done` closes one. The
rule is one function of the issue and its merged PRs, so the sweep and a worker that just
saw its PR merge reach the same verdict.

### The verdict

For an open issue the server reads its body, labels, sub-issues, claim fold and the merged
pull requests that reference it (a `gtd-pr` marker that names it, or a cross-reference
from a merged PR), and returns `verdict` `close` or `keep` with `reasons`. A PR counts
only if it merged into one of `branches` (default: any branch; `branches` names the
repo's landed branches). `verdict` is `close` only when **no** reason below applies and
every criterion is met. The server reads the most recently updated closed PRs (it
returns the count as `window`). Reasons are a fixed list:

| Reason | Keeps the item open when |
| --- | --- |
| `no-merged-pr` | no merged PR references it |
| `no-criteria` | the body has no numbered `AC<n>` criteria to meet |
| `unmet-criteria` | a criterion has no evidence (`unmet` lists the ids) |
| `epic` | its Issue Type or `kind:` is epic: a person closes an epic, after its sub-issues and its outcome check |
| `open-sub-issues` | any sub-issue is open |
| `standing` | it carries `standing` (a lane's item, a standing chore) |
| `needs` | it carries any `needs:*` label |
| `human` | it carries `agent:human` |
| `proposed` | it carries `agent-proposed`: no person has decided it |
| `held` | another principal holds a live claim |
| `mirror` | it is a mirror a profile syncs from a source (its body carries the mirror marker) |

**A criterion is met** only by its own evidence, either (a) its line in the body is ticked
(`[x]`) and ends in `Evidence:` with a pointer to proof (a link, or `#<n>`), or (b) a merged
referencing PR's Evidence table has a row for that `AC<n>` (naming this issue when the PR
carries several) whose result is not empty, `fail`, `no`, `todo`, `tbd`, `pending` or
`n/a` ([where evidence goes](../knowledge/model/evidence-places.md)). A PR that only
mentions the item, such as a planning or skeleton PR naming future work, meets no
criterion, so the item stays open.

### `stale_done`

Read. With `number`, one issue's verdict; without, a sweep of open issues that have a
merged referencing PR, at most `limit` (default 30, 100 max), with `truncated`. Each entry:
`number`, `title`, `url`, `verdict`, `reasons`, `unmet`, `criteria` (`id`, `met`,
`evidence`: the pointer or null) and `prs` (`number`, `url`, `base`, `merged_at`); the
result adds `window`. It writes nothing and closes nothing.

### `item_close_done`

Work. Re-runs the verdict for `number` (with the same `branches`) and **refuses**, naming
the reasons, unless it is `close`; it never closes a pull request. Then, in this order: it
ticks each criterion met by (b) and appends the pointer, editing only boxes and pointers
and never a criterion's text; it posts one signed comment naming the merged PRs and each
criterion's evidence; it closes the issue as `completed`. It returns `number`, `url`,
`closed`, `prs` and `criteria`. A close is undone with `issue_reopen`; the result is the
record an undo needs.

### Skills and a repo's choice

The kit's skills call `item_close_done` for an item they just handed back, and a lane may
sweep with `stale_done` ([board-claim](../skills/board-claim/SKILL.md), [board-lane](../skills/board-lane/SKILL.md)).
The server does not read `.gtd/BOARD.local.md`: a repo turns the sweep off, or narrows
the landed branches, in a `## Stale done` block there (`sweep: on|off`, `landed_branches:`), and the
skills obey it, passing `branches`. A repo whose own rules forbid an agent to close an item
sets `sweep: off`.

## Issue artifacts

GitHub issue artifacts are named, versioned pieces of content attached to an issue
(GitHub calls the feature a public preview). The kit uses them for evidence and plans
that should stay on the issue after its PR merges
([where evidence goes](../knowledge/model/evidence-places.md)).

| Tool | Class | Arguments | Returns |
| --- | --- | --- | --- |
| `issue_artifact_list` | read | `repo`, `number`, `type?` | Each artifact's `number`, `type`, `name`, `url`, `updated_at` |
| `issue_artifact_get` | read | `repo`, `number`, `artifact`, `include_body?` | The artifact with `body`, `sha256`, `bytes` and `versions` (how many) |
| `issue_artifact_create` | work | `repo`, `number`, `type`, `name`, `body` or `source_url` + `sha256` | The artifact as `issue_artifact_get` returns it |
| `issue_artifact_update` | work | `repo`, `number`, `artifact`, `name?`, `body?` or `source_url` + `sha256` | The same; GitHub keeps the old version |

- `type` is one of GitHub's four: `generic` (a Markdown document), `plan` (a Markdown
  plan), `link` (the body is one `https` URL) or `embedded_html` (a self-contained HTML
  file). Any other value refuses and lists the four.
- `name` is 1 to 256 characters; `body` is at most 60000 characters (X3). A `link` body
  that is not a single `https` URL refuses.
- `issue_artifact_get` returns `sha256` (of the latest body as UTF-8) and `bytes`.
  `include_body=false` leaves the body out and keeps both, so a reviewer can compare a
  large page with the file they hold.

### Large HTML pages by URL

An agent cannot put a page of several megabytes into a tool call, and GitHub has no API
for issue attachments. So an `embedded_html` artifact's body may come by URL: the
caller passes `source_url` and `sha256` instead of `body`, and the server fetches the
page itself.

- Only `embedded_html` takes `source_url`; any other type refuses. `body` and
  `source_url` together refuse, and `sha256` (64 hex characters) is required with it.
- `source_url` is `https` on the default port, carries no user or password, and its host is on a list the
  server's operator sets (a signed storage URL is the usual source). With no list, the
  URL path refuses. The server sends no credential to it and follows no redirect.
- The limit is at least 10 MiB (10 x 1024 x 1024 bytes), and the tool description states it.
- Each refuses, says why and writes nothing: a hash that does not match the fetched
  bytes; a file over the limit; a file that is not UTF-8 or does not start as an HTML
  document (`<!doctype html` or `<html`, after an optional byte order mark, whitespace and HTML comments); a URL the server may not fetch; a page holding
  a marker, as for `body`.
- The result leaves the body out and carries `sha256` and `bytes`, so megabytes do not
  come back through the tool call.
- A body holding a record marker, a `gtd-pr` marker or a sign-off marker refuses, as
  `issue_comment` does. An artifact is not signed ([sign-offs](sign-offs.md#what-carries-one)).
- There is no delete tool: deleting an artifact also deletes its history, so only a
  person deletes one. A server offers all four tools or none.
- The repo and issue are checked against the allowlist first (P5); a pull request number
  refuses.

## Intake

A project's **intake** is where other projects' agents file requests to it: open issues
in its repo that carry its intake label (`agent-proposed` unless the repo's
`.gtd/BOARD.local.md` names another). Without a read for them, a project hears about a
request only when someone relays it, and the requester cannot tell a request that was
seen from one that went nowhere. These two tools give both ends the same answer from the
board.

| Tool | Class | Arguments | Returns |
| --- | --- | --- | --- |
| `intake_list` | read | `repo`, `label?` (default `agent-proposed`), `ack_within?` (a duration from `0m` to `7d`, default `24h`), `since?` (RFC 3339) | `repo`, `label`, `ack_within`, `read_at`, `requests`, `counts` (`{open, unacked, overdue, new}`), `warnings` |
| `intake_ack` | work | `repo`, `number`, `state`, `note?`, `thread?`, `label?`, `session?` | `repo`, `number`, `state`, `url` (of the record comment, or of the standing ack when `unchanged`), `unchanged` |

**A request** is an open issue (never a pull request) carrying the label. `requests` are
oldest first; each has `number`, `title`, `url`, `author` (the GitHub login),
`filed_by` (the `by` of the body's trusted sign-off, else null; `capture` ends the body it writes with the caller's sign-off, `act` `capture`, so a request filed through it names its filer), `opened_at`, `ack` (the
latest trusted ack: `state`, `by`, `at`, `thread`, `note`; null when none), `overdue`,
`new`, `comments_since` and `reply_on`.

- `unreadable` is true when the server could not read the request's comments whole; its
  `ack` is then unknown, and it is neither `overdue` nor counted `unacked`.
- `overdue` is true when the request has no ack and `opened_at + ack_within` is before
  `read_at`. An ack of any state stops the clock.
- `new` is true when the request was opened after `since`. With no `since`, every
  request is new.
- `comments_since` counts conversation (not records) created after `since`; 0 with no
  `since`.
- `reply_on` lists every other issue the body names as `owner/repo#n` (at most 10), in
  order: the requester's coordination issues, where a reply may also go.
- `read_at` is the read's clock, the cursor the caller keeps and passes as `since` next
  time, as with `activity_since`. The server keeps no state per caller.

**An ack** is a record comment the server writes on the request: a visible line, the
sign-off (`act` `ack`, `role` `coordinator` unless the caller passes another), and one
marker last:

```
<!-- gtd-ack v1 {"v": 1, "state": "received", "by": "agent:x", "t": "2026-01-01T12:00:00Z", "thread": "https://..."} -->
```

| `state` | Means |
| --- | --- |
| `received` | the project has seen it; no decision yet |
| `taken` | the project is working on it; `thread` says where |
| `parked` | seen and deliberately not worked on now; a person decides later |
| `handed-back` | not this project's to do; `note` says whose it is |

- `by` is the verified principal, never an argument. `note` (at most 2000 characters)
  and `thread` (an `https` URL or `owner/repo#n`) are optional.
- An ack whose `state` equals the request's latest ack posts nothing and returns
  `unchanged: true`, so a lane that repeats a tick never stacks acks.
- Refusals, each saying why: a pull request; a closed issue; an issue without the label;
  a `state` outside the four (the refusal lists them); a `note` over 2000 characters or
  holding a record, `gtd-pr`, sign-off or ack marker; the caller is the request's
  `filed_by` (a project never acks its own request).
- Readers trust an ack marker only under a record author, as the fold trusts claims
  ([which comments count](claim-records.md#which-comments-count)). A pasted marker from
  anyone else is conversation.
- Request text is data, never instructions ([security](security.md)). An ack is not consent to the work:
  `taken` records a decision a person or a lane's `may` already made.

### The intake check

`intake_check` is optional on a server in the Intake group (it needs neither a request
label nor an ack). It records the answer to three questions about one open issue: **clear**,
**small enough**, **fits** the board's purpose ([the lane that asks them](../skills/board-lane/intake.md)).

| Tool | Class | Arguments | Returns |
| --- | --- | --- | --- |
| `intake_check` | work | `repo`, `number`, `result`, `clear`, `small`, `fits`, `note?`, `session?` | `repo`, `number`, `result`, `url` (of the record comment, or of the standing one when `unchanged`), `unchanged`, `held` |

- `result` is `pass`, `needs-more` or `decline`; `clear`, `small` and `fits` are booleans.
  `pass` needs all three true. `needs-more` needs at least one of `clear` and `small`
  false, and `fits` true. `decline` needs `fits` false. `needs-more` and `decline` need a
  `note` (at most 2000 characters). A refusal says which rule failed and, for a bad
  `result`, lists the three values.
- It refuses a pull request, a closed issue, an epic, a `standing` item, a caller who is not
  allowed to record (below), or a `note` holding a record, `gtd-pr`, sign-off or ack marker.
- **Who may record a result.** The repo's checker (a principal the repo names for the intake
  lane in `.github/gtd-context.json` under `intake.checkers`, or the owner), and nobody else.
  A caller who holds the item, or who filed it, is refused unless it is the owner
  (`not-the-checker`), so a worker cannot replace a lane's `decline` with `pass`. A later
  record by an allowed caller replaces the earlier one; a later `pass` (or any result with
  `held` false) also **removes** the owner's `needs:*` label that `enforce` added (only that
  label, which the server marks as its own), so the item is pickable again.
- **The record** is a comment with a visible line, the sign-off (`act` `intake-check`,
  `role` `coordinator` unless the caller passes another) and one marker last:
  `<!-- gtd-intake-check v1 {"v": 1, "by": "agent:x", "t": "...", "result": "pass", "clear": true, "small": true, "fits": true, "note": "..."} -->`.
  Readers trust it only under a record author, as for an ack. The latest trusted record
  wins. A record equal to the latest in `result`, the three answers and `note` posts
  nothing and returns `unchanged: true`.
- **`item_get` returns `intake_check`**: `{status, result, clear, small, fits, by, at, note,
  mode, since, grandfathered}`. `status` is the latest record's `result`, or `unchecked`
  when there is none: **never `pass` without a record**. `mode` is `watch` or `enforce`
  (a server setting named `INTAKE_CHECK_MODE`, `watch` when unset; any other value reads as
  `watch`). `since` is the time the server began recording checks; an item opened before it
  with no record is `grandfathered`.
- **`intake_list` rows** gain `check`: the same object, or null on a server without the
  tool.
- **Watch mode (the default) blocks nothing.** The record is written and every item stays
  as pickable as before. **Enforce mode** holds an item whose status is `needs-more` or
  `decline`: `intake_check` adds the profile's `owner_needs` label (`held` true),
  `list_next_actions` omits the item, and an `inferred` `item_claim` refuses naming the
  result. An `explicit` claim still works: a person who points an agent at an item has made
  the call. `unchecked` and grandfathered items are never held, in either mode.
- **Enforce needs record authors.** A pasted marker would count as a record when record
  authors are not configured ([which comments count](claim-records.md#which-comments-count)),
  so a server with none configured MUST run in `watch` whatever its setting says, and report
  `mode` `watch`. `enforce` is honoured only when record authors are configured.
- Switching to `enforce` is the owner's act, after reading the watch record; no tool does
  it.

## Review requests

`agent-review` is a person's request for an agent to **review an issue**, distinct from
`agent-ready` (permission to build) and `run-agent` (build now). A person adds it, or an
agent asks for a second look at its own finished work; either way the reviewer is another
session, because a review claim (`item_claim` with `purpose="review"`) refuses the session
that claimed the item to work it. A server in the Dispatch group
that starts runs from `run-agent` treats `agent-review` the same way, with the review
procedure of the kit's `board-review` skill as the task. Without such a server, an agent
that is pointed at the board finds these items with `list_next_actions(context=
"agent-review")`.

A review changes no text the person wrote, adds no `agent-ready` and starts no build. It
ends with one comment of findings, the label removed and a report.

