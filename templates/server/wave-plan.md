# Wave plan

Purpose: the only source of approvals for the supervisor. It starts a strand only for a row whose approval cell begins with `yes` and whose "starts when" condition is met.

Approval: the human's words verbatim go into the cell `approval` of the row, for example `yes - "<quote>"`. Without a quote there is no `yes`.

Approval cell: a cell starting with `requested` means the human is asked (`sf-status approval request` does the same through an event and does not edit this cell); `yes (<by>, <date>, <channel>)` is written by `sf-status` when the human grants it. Both count as no `yes` until a quote or that entry stands there. A requested row is offered for approval only once its start file with a `**Model:**` line exists (rows `zug-...` excepted).

Column `review` is optional: `yes` means the strand's result is reviewed as images by the human (`sf-status review request`) and merged only after "accepted"; empty means no review.

Base: the branch the strand's worktree starts from. Leave it empty for the main branch. A strand that builds on another strand's work names that strand's branch here, so its worktree already contains the work.

Columns `migrations` and `may change` are the strand's ownership: the migration numbers it reserves and the folders or files it may change (`none` if neither). They are there so that parallel strands do not collide.

Column `tickets` is optional: the ticket numbers from `planning/TICKETS.md` the strand works on, for example `T-1, T-2`. It is for people only; the supervisor ignores it.

| short | strand | approval | review | starts when | branch | base | migrations | may change | tickets |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| example | Example strand | no |  | after report `<state-dir>/reports/<project>/<other-short>.md` starts with `<OTHER> DONE` | feature/example | feature/other | none | src/example/ |  |
