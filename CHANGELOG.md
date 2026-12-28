# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

## [0.25.0]

### Added
- Skill `konzept`: each user interface draft is checked against six questions (grouping, emphasis, effort, disclosure, no manual, defaults) before the human sees the variants.

### Update steps
- Update the plugin and open new sessions.

## [0.24.2]

### Fixed
- Context-load hook: when a session jumped past both thresholds in one turn, no handover was written. Threshold 2 held back the prompt in block mode, so its request reached only the user, never Claude; a held-back helper agent's report was lost. Threshold 2 is now a notice to Claude in every mode: answer the prompt first, then write the handover in the same reply.

### Update steps
- Update the plugin and open new sessions. If your own copy of the session handover rule says that threshold 2 holds back a prompt, remove that.

## [0.24.1]

### Fixed
- Context-load hook: it asked for a handover while helper agents were still running, so the start sentence for the new session came without their results. The first threshold now waits until all have ended; the second one is a notice that names them and asks to wait, and does not hold back the prompt. A helper without a sign of life for 30 minutes no longer counts.

### Update steps
- Update the plugin and open new sessions. Add the paragraph "Helper agents first" from `templates/rules/session-handover.md` to your own rule.

## [0.24.0]

### Added
- Machines view, plan usage: the 5-hour and the 7-day limit now show their period (start, end, share of the time that is over, mark in the bar), so a value like 11 % can be judged. `sf-status maschinen` shows the time left. Without a reported end the line looks as before.

### Update steps
- Update the server and every workbench, then run `sf-status page update` on the main server.

## [0.23.1]

### Fixed
- Chat overview with `questions`: while the user worked through a list with Claude (for example an acceptance), every answer notified `Frage an dich`, because the closing lines knew only "waits for you" and "nothing to do". New closing line `DU BIST DRAN`: the page shows `du bist dran`, without a notification or reminder.

### Update steps
- Update the plugin and open new sessions. Add the third closing line to your own rule (README, section "Questions, finished chats and API errors"); without it nothing changes.

## [0.23.0]

### Added
- Chat overview (macOS): section `alerts` (everything off by default). `mac_repeat` repeats an open question or a broken-off chat on the Mac after 5, 15, 30 and 60 minutes and then hourly; `phone` sends it to the phone through Pushover, always encrypted. Quiet hours 21:00 to 07:00, several questions in one message, permissions only once. With one of them on, open questions are kept for 7 days.
- launchd agent `software-factory.alerts` (template `templates/launchd/alerts.plist`, sub-step (d) of `/setup-workflow`); the chat page says when it has stopped.

### Fixed
- Chat overview with `questions`: a tool that ended while a choice dialog was open made the chat read `arbeitet`.

### Update steps
- Update the plugin and open new sessions. Without the section `alerts` nothing changes. To use it: README, section "Reminders of open questions (Mac and phone)", or run `/setup-workflow` again.

## [0.22.1]

### Fixed
- Chat overview: a chat that changed into a subfolder was listed and notified under the name of that subfolder. Name and window link now stay with the folder the chat was started in (`CLAUDE_PROJECT_DIR`).

### Update steps
- Update the plugin and open new sessions. Coming from 0.21.1 or older: follow the update steps of 0.22.0 too.

## [0.22.0]

### Added
- Chat overview: setting `chats.questions` (default `false`). A chat that ends with a question or opens a choice dialog notifies once per input (`Frage an dich`); a chat that breaks off with an API error notifies with its cause (`abgebrochen (Anmeldung)`); a chat that is only finished reads `fertig` and stays silent; with background work still running it reads `arbeitet (Hintergrund)`. The hook reads the closing line `WARTET AUF DICH` / `NICHTS OFFEN` of the answer, or its last paragraphs, and never stores the text.
- Watcher: a chat that broke off is listed under "Bei dir" (`Chat abgebrochen`).

### Update steps
- Update the plugin, set `"questions": true` in the section `chats` of `~/.claude/software-factory.json` and open new sessions. Without the setting nothing changes.
- Optional: add the closing line rule to your `CLAUDE.md` (README, section "Questions, finished chats and API errors").

## [0.21.1]

### Fixed
- An `azure-devops` project whose code is not in Azure Repos (only its tickets are) was bound to the main server by 0.21.0; its strands may run on workbenches again. Decisive is the host of `origin` in the project folder; an unreadable `origin` still means main server only.

### Update steps
- Coming from 0.20.0 or older: follow the update steps of 0.21.0, with this version.

## [0.21.0]

### Added
- Phone page: a decided approval keeps its card and shows "gestartet" or "wartet" with the reason.
- Phone page: box "Nachricht an den Supervisor" with replies (`sf-status note --source page`, new command `sf-status reply`). A message is never an approval.
- Supervisor writes missing start files: trigger `start-file:<short>` for requested rows, new template `supervisor-start-file.md`.
- Project switch `project set --push-plan on|off` (default off): `run` pushes approvals of a separate planning repository (fast-forward, own commits only, `gitleaks` hook required).
- `page.write_via` `files`: page data goes through `db_write_files` instead of being copied by the model (needs a `claude` CLI with that tool).
- Template `templates/git-hooks/pre-push`: secret scan with gitleaks for any project. `/setup-workflow` offers it in both variants (step 7 (a)).

### Changed
- `approval request` refuses a row without a start file that names its model (rows `zug-...` excepted); page and Watcher show a requested row without a start file without the approve button.
- A start file that appears after the approval wakes the supervisor again (`approved:<short>`).
- Strands of a project with ticket source `azure-devops` run on the main server only: `pick-host` leaves workbenches out, `prepare` and `launch` refuse them.

### Fixed
- Phone page: documents miscopied by the write run (a question stored with the fields of its strand) are detected from the real tool call and sent again; damaged open documents are rewritten.
- Phone page: an answer or approval that could not be recorded for a passing reason was dropped silently; it is now retried, with a notice.
- Phone page: page fields invented by the write run are never recorded and are removed again; one document that stays wrong no longer stops the others.
- A row waiting for memory or a strand slot is tried again 20 minutes after a failed try (was 6 hours), also when a workbench answers again, when the main server is full, and when its short has capital letters.
- A second `done` or `blocked` within 6 hours wakes the supervisor when the strand worked again in between (follow-up, restart).
- A strand reopened by a follow-up takes its strand slot again.
- Done gate: a branch pushed without `-u` counts as pushed; `prepare` no longer makes `origin/<base>` the upstream of a new branch.
- A strand whose tmux session vanished is reported also with a report file still `IN PROGRESS` and before its first report.
- Follow-up 1 of a restarted strand is resent and reported like any other when it does not arrive.
- Train: an unclear answer from the page wakes the supervisor in the same run; a version approved again after its train ended starts again.
- Image reviews asked for on a workbench: the main server fetches the images, so page and Watcher can show them.
- Phone page: a failed image upload is tried again after 15 minutes even if nothing else changes.
- Watcher: the button that takes over the recommendation sends the whole recommendation, not the shortened display text.
- Several refused or delayed page entries of one run give one notice each; notices with the same time and title can be dismissed.
- A stalled workbench strand is reported once, not by both servers.
- `devops hook install` in a clone without a gitleaks `pre-push` left pushes without a secret scan; it now installs the template as `pre-push.gitleaks`.
- Pre-push secret scan: a secret passed with `color.ui=always`, and one added while resolving a merge conflict passed always. Template and the hook of this repository now scan both.
- `devops hook install` says when no secret scan runs before a push (no, a foreign or a non-executable hook).
- One workbench that does not answer no longer blocks starts on the other workbenches, unless the strand was last started there.
- An `azure-devops` project on a server without role `main` gives a notice instead of silently mirroring nothing.

### Update steps
- Main server and workbenches need the same version.
- Copy the new template `supervisor-start-file.md` to `<state-dir>/supervisor/start-file.md` and carry the changes of `supervisor-task.md` (`start-file:<short>`, `reply`, missing start file) into the live supervisor task file.
- Run `sf-status page update` on the server that owns the phone page.
- Optional, both off until set: `project set --push-plan on` and `page.write_via` `files`.
- No data migration.
- Customer clones set up without a gitleaks `pre-push`: run `sf-status devops hook install --folder <clone>` once more.
- Clones with the hook text of earlier docs: replace it by `templates/git-hooks/pre-push` (in customer clones the file `pre-push.gitleaks`); install does not overwrite it.

## [0.20.0]

### Added
- `devops pr create --target feature/vX.Y` for mode `own-org`: the draft PR goes to a version branch; `--ticket` is optional there (`AB#<id>` and the work item link only with a ticket).

### Changed
- Azure DevOps hooks and `devops pr` follow the mode: in `own-org` the internals filter is skipped (commit messages, branch names, planning files, PR title, description and replies) and `pr publish` sets no reviewer; the owner's vote stays required. The secret scan (`pre-push.gitleaks`) runs in both modes. The hooks read the mode from `.factory/devops.json` in the clone; a broken file blocks.
- `pre-push` blocks a switch to `own-org` in any mode: a pushed commit that changes `mode` in `.factory/devops.json` away from `customer`, or an uncommitted mode change in the working tree. Only the owner switches the mode, by hand. No reinstall of installed hooks needed.
- `devops hook install` refuses a hooks folder outside the git directory (`core.hooksPath`), exit 2, nothing changed.
- A `mode` that differs between `.factory/devops.json` and the project register is a settings error, and so is `own-org` in `.factory/devops.json` without a mode in the register.

## [0.19.1]

### Fixed
- Azure DevOps assessments: a comment counts as an assessment only when the marker is in its last non-empty line (a quoted marker no longer counts); dates with offsets without a colon are read, unreadable dates fall back to the raw value, and the latest assessment is chosen by date and time.
- `devops context`: customer texts in lists stay on one line; display names are collapsed and cut to 80 characters.
- Decomposition files: parser edge cases (BOM, headings, empty sections) fixed; ids are written back atomically and keep the file's line endings (CRLF and other separators).
- `devops plan` shows titles, reports conflicts only for fields that would change, and needs fewer calls to Boards.
- Write guard in the DevOps client: stricter check of every patch operation (no foreign org or host, parent link only exactly as built by the client); `type_map` is validated and falls back to the defaults; a broken or unreadable `.factory/devops.json` gives a clear error instead of "missing".
- `devops pull` removes stale context files, aborts on HTTP status instead of message text, and raises the new info finding `devops-criteria-check-failed` (with the error type) when the check for changed criteria fails for a ticket; it is retried with the next pull.
- Customer clone `pre-push` hook also checks files brought in by merge commits. No reinstall needed: the installed hooks call `sf-status devops hook`.

## [0.19.0]

### Added
- Azure DevOps on the Mac, skill `devops-zerlegung`: decompose an epic or ticket into features and stories from the owner's own sign-in (`auth` `azure-cli`, `az login`; no password, PAT or agent key on the Mac). Project data in `.factory/devops.json` in the customer clone (role `local` is enough). New commands: `sf-status devops context T-<id>` / `--epic <id>` (read-only context, starts with a data-not-instructions notice), `devops plan <file>` (what would be created or changed, conflicts, `validateOnly`, plan checksum) and `devops apply <file> --plan <checksum> [--overwrite <id>:<fieldref>]` (only in the owner's own terminal after typing `ja`; writes only title, description, acceptance criteria, parent link and adds the tag `FLK-bewerten`; never deletes, closes or changes state, priority, iteration or area). Decomposition files live under `docs/zerlegung/`, the evidence in `.factory/devops-zerlegung.json`.
- `devops pull` raises the notice `devops-criteria-changed` when someone else changes the description or acceptance criteria of an assessed ticket; an agent reassesses only on the owner's word.
- Customer clone hooks: new `pre-commit` hook; `pre-commit` and `pre-push` check `docs/**/*.md` and `.factory/devops-zerlegung.json` for calculation data (effort, amounts, cost and token figures). Run `sf-status devops hook install --folder <clone>` again in existing clones.

### Changed
- The wave plan of an Azure DevOps project needs an absolute `wave_plan` path outside the clone; a path inside the repository is refused.
- Setup: `docs/05-server-setup.md`, section "Azure DevOps", Mac part and checklist.

## [0.18.0]

### Added
- Azure DevOps mode `own-org` (project setting `mode`, default `customer` unchanged; template `templates/server/devops-project-own-org.json`): pull mirrors all User Stories and Bugs with the board states 1:1 and no store of our own. New `sf-status devops create` (Bug or User Story in state New); `devops state` sets `In Progress` or `In Train` on the board; `devops comment` as before. Never written: iteration path, other states, other fields. The notice `devops-assess-waiting` says "was created" instead of "was tagged". Setup and board rights: `docs/05-server-setup.md`, section "Mode own-org".

## [0.17.2]

### Fixed
- Machines view, plan usage: the page's own Haiku runs (read and write, every few minutes) now report the plan usage too. They run with `--output-format stream-json --verbose` and keep the `rate_limit_event` values in `<state-dir>/page/subscription.json`; `sf-status run` takes the newer of this and a strand's status line. Before, the value came only from a running strand with hook data and vanished when none ran. No page update needed.

## [0.17.1]

### Fixed
- Machines view, plan usage (5-hour and 7-day limit): the value now shows its time ("Stand HH:MM" on the page, "(Stand vor N min)" in `sf-status maschinen`) and is hidden once it is older than 1 hour. Before, the last value of a finished launched strand stayed on the page for hours and looked current. Update the page with `sf-status page update`.

## [0.17.0]

### Changed
- Phone page, the "for you to do" list: questions are no longer cut so hard (question up to 1000 characters, background and recommendation up to 1000 per line and 3000 in all); an answer may hold 3200 characters / 3500 bytes. "adopt recommendation" sends `Einverstanden mit der Empfehlung zu Frage <id>: <recommendation>`. New button "Im Chat beantwortet" (not for release-train questions) sends `Im Chat beantwortet.`. Rule in `templates/rules/structured-questions.md` and `skills/delegate-work`: a question answered in the chat is closed with `sf-status answer`. Update the page with `sf-status page update`.

## [0.16.1]

### Fixed
- Strand view: a helper agent started in the background no longer drops out of the strand file when the main agent's turn ends (`Stop`, `StopFailure`); it stays listed until `SubagentStop` or 30 minutes without a tool call. Found in the live check of 0.16.0, where every background helper showed as 0.

## [0.16.0]

### Added
- Strand view (off by default, switch `strand_view.enabled` in `~/.claude/software-factory.json`): launched strands get `SF_PROJECT`, `SF_STRAND`, `SF_STATE_DIR` and a status line via `--settings`; the new hook `hooks/strand_watch.py` writes one file per strand under `<state-dir>/strands/<project>/` (tool, short target, helpers, context, cost; no content). The collector joins the servers into `machines.json`; new command `sf-status maschinen [--json]`. The phone page has a machines view with a detail window and trace, written as `board/machines` at most every 6 minutes (falls back to the old view without it). Helper counts now come from the strand files instead of the transcripts; without a strand file (switch off) the count is unknown and the page shows "?" instead of 0, so the helper tile needs `strand_view.enabled`.
- The hook appends a `notice` on `StopFailure` (rate limit, billing, server error; one per strand and kind in 30 minutes) and blocks a `done` strand once when report file or push is missing (fail open). Section "Strand view" in `docs/05-server-setup.md`.

## [0.15.0]

### Added
- Azure DevOps as an optional ticket source per project (`ticket_source` `azure-devops`, default `manual`; variant B, main server only). `sf-status devops pull` mirrors tickets with the tag `FLK-bewerten` into `planning/TICKETS.md` and the iterations into `RELEASES.md`; `devops comment` posts an assessment (understanding, approach, risks, effort S/M/L/XL) as a new comment after a check for internals; `devops pr create|status|publish|reply` handles pull requests (draft first, publish only with the owner's vote 5 or 10; the factory never completes a PR); `devops git-credential` is the git credential helper; `devops hook install --folder <clone>` installs a commit-msg and pre-push check in the customer clone.
- Board notices `devops-access-expiring` (14 days before the PAT expires, also when expired), `devops-hand-edit` and `devops-pull-failed` (3 failed pulls in a row; state in `<state_dir>/devops/<project>.health.json`). A hand-edited mirrored `TICKETS.md` is not overwritten: pull exits 3 until `--force`.
- Azure DevOps final-review fixes: forced first pull ignores manual T-numbers; missing Boards items are omitted instead of failing the pull; timed-out POST/PATCH are not retried; PR create sends `workItemRefs`; the PR watch store keeps `source_branch`, is written under a lock and merged on commit; supervisor task handles `devops-pr:` triggers; release train uses `devops state` for mirrored projects.
- Notices for Azure DevOps projects: `devops-access-expiring` now also warns about the service-principal certificate (14 days before `notAfter` and once expired) and `devops-assess-waiting` (info) lists each mirrored ticket in state `new` that has no assessment yet.
- Section "Azure DevOps" in `docs/05-server-setup.md`: creating and renewing the certificate (`openssl`), finding the identity IDs `owner_id` and `customer_reviewer`, cloning the customer repo with the credential helper, and a new subsection "What the owner does".
- Azure DevOps docs after the live checks: the credential helper is set after an empty `credential.helper` so global helpers (keychain) do not answer first; `workItemRefs` does not link with the narrow account, the link is set by hand; list of what was checked live.
- Effort `XL` in the ticket checks. Template `templates/server/devops-project.json`; section "Azure DevOps" in `docs/05-server-setup.md` with the customer checklist; hint on mirrored tickets in the planning templates.

## [0.14.1]

### Added
- `security-check`: the port scan in module `web` now has a tool: `sf-nmap:7.97-r0`, built locally from `skills/security-check/images/nmap/Dockerfile` (Alpine base pinned by digest, nmap package pinned, runs without root). The image is never pushed to a registry: nmap's licence (NPSL) allows free internal use but not redistributing it inside an image. Build it once per machine with the command in `modules/web.md`.

### Changed
- `security-check`: semgrep runs with `--metrics=off --disable-version-check` and the registry rule packs `p/<language>` plus the project's own rules in `.semgrep/`; `--config auto`, `semgrep login` and `semgrep ci` are not used, so nothing about the scanned code or project leaves the machine.

## [0.14.0]

### Added
- Skill `security-check`: checks a project for security findings in two stages, `quick` (used by `ship-release` in step 4 when the project has a `security-profile.md`) and `deep` (on request). A findings store compares each run with the previous one (new / gone / open) and a release is blocked by any open critical or high finding, new or old, unless it is listed under `Known exceptions` or deferred with a note, a date and who decided. Before every network step `target_check.py` checks the target against the profile: only hosts listed under `## Targets` are allowed, hosts under `## Forbidden targets` are refused, and a profile that strays from the fixed structure (other headings, list markers or wording for a forbidden list) stops the run. The skill ships no scanning tools; each project approves the tools it uses, and missing tools show up as `not checked:` lines. Start from the profile template `templates/security-profile.md`.

## [0.13.9]

### Changed
- Workbench: new value `workbench` for `server.role`. With it, `sf-status run` on a workbench skips the checks of `planning/TICKETS.md` and `planning/RELEASES.md` (ticket, release and backport notices); the main server runs them on the same project already, so before every such notice arrived twice. Set `"role": "workbench"` in the `server` section of each workbench after the plugin update.

### Fixed
- Server setup guide: a workbench does need its own cron job for `sf-status run`; only that run sees the workbench's tmux sessions and nudges hung strands there. The guide said the opposite.

## [0.13.8]

### Added
- Phone page: a new figure "Hilfsagenten" next to "arbeiten" counts the helper agents running in the strands right now, on this server and on the workbenches; each strand card shows its own count. A helper agent counts as running while its transcript (`<session>/subagents/*.jsonl`) changed in the last 5 minutes. The numbers travel in `board/state` and cause no extra page writes: they go out with any other change or with the heartbeat (`write_minutes`, default 20), so they can be up to that old. Takes effect after the plugin update on every server and `sf-status page update`.

## [0.13.7]

### Changed
- Session handover rule and context-load hook: a handover and a new session are the rule again; `/compact` is suggested only in the middle of one task that cannot be cut cleanly (e.g. a running debugging session). Measured on 09.12.2026: `/compact` went from about 102,000 to 82,000 tokens, a new session after a handover started at 63,000. Takes effect after the plugin update; an installed `~/.claude/rules/session-handover.md` changes only when `/software-factory:setup-workflow` is run again and the diff is approved.

## [0.13.6]

### Fixed
- Context-load hook: after `/compact` (same session) it stayed silent for the rest of the session, because each threshold was reported only once. When the load falls below a reported threshold, that threshold is now armed again and reported anew once the history grows past it; the drop is noticed from the first reply after the compaction.

## [0.13.5]

### Changed
- Session handover rule and context-load hook: when only the history has grown long and the same topic continues, the hook now suggests `/compact` with a note on what to keep; on a topic switch, before closing, or when the state must outlive the session it still asks for a handover and a new session. Takes effect after the plugin update; a `~/.claude/rules/session-handover.md` installed earlier gets the new section only when `/software-factory:setup-workflow` is run again and the diff is approved.

## [0.13.4]

### Fixed
- Phone page: an answered question could stay under "Fragen der Straenge an dich" and in the counter "1 Entscheidung von dir gebraucht" for up to 24 hours. The write tool (Haiku) had sent `open: true` instead of the requested `false` and still reported success; the server trusted the count and never sent the document again. The read run now also returns `open`, and a document whose `open` differs from the written copy is written again on the next run.

## [0.13.3]

### Fixed
- Phone page: "Erledigt" on a task of the supervisor was refused (`strand id 'supervisor' is reserved`), and every later click was dropped without a word. `sf-status task --done` now accepts a recorded task of that strand, as answers already do; a `--done` for an unknown task under `supervisor` stays refused. After the update, a click refused before stays marked `rejected` in `page/state.json` and needs clearing once on the server that owns the page.
- Mod `kontextlast` 0.1.1: after `/clear` or `/resume` the status line kept the load of the old conversation until the next turn, because Claude Code raises no `session.start` there. The mod now resets the line on `session.end` with reason `clear` or `resume`; the next measurement fills it again. (`session.load` would fit better but is unknown to Claude Code 2.1.332 and would keep the mod from loading there.)

## [0.13.2]

### Changed
- Screenshot acceptance against the approved draft: after the pick the concept names the chosen variant per screen (`Approved draft: <path>#<variant>`, skill `konzept`). Strands with a user interface get it in their start file (`delegate-work`, `templates/server/strand-start.md`) and present per screen the pair draft | built, with every deviation and its reason in the report and, on request, a clickable version through their test environment. At least three variants come only when no draft was picked (`docs/03-working-method.md`, step 7).

## [0.13.1]

### Fixed
- Stall detection for strands on a workbench: the main server never got a screen fingerprint when the workbench had registered the project under another spelling of its folder than the `clone` in the workbench entry (for example the real folder behind a symlink, while the strand worktrees are named after the symlink). The board then never reported a stalled workbench strand. `sf-status export` takes `--clone <path>`, and the main server passes the `clone` of its workbench entry. Main server and workbenches must run the same version (as before).

## [0.13.0]

### Added
- `sf-status page update [--slug] [--model] [--force]`: republishes the page template into the existing phone page (same link, title, database and assets) and checks the page afterwards. It remembers the template it published per page and does nothing when the template did not change. Run it on the server that owns the page after every update of the Factory.
- `server.role` (`main` or `local`, default `local`). On a `main` server `sf-status run` warns once when Docker keeps its data on the same disk as `/`; the move is described in `docs/05-server-setup.md`, section "Docker data on a data disk".

### Changed
- Strand slots per server: `server.max_strands` now limits the running strands of this server over all projects (before: per project); workbench entries take an optional `max_strands` (default 4). `launch` with a full target server waits (exit 75, notice "waiting for a free slot"), `pick-host` skips full servers and servers whose sessions cannot be read, `launch --slot test` may use one slot more on the main server. The status board and the phone page show "n/m" strands per server.
- Cleanup (every role, every reachable workbench): besides containers it now removes images of finished strands (tags `<project>-<short>` and `<project>-<short>-*`), old test builds `X.Y.Z-test.N` (per repository and version only the highest `N` stays) and build cache older than 72 hours. Containers are removed with `docker rm -f -v` (anonymous volumes go, named volumes stay). Release tags, `probe`, unknown tags and images in use are never removed.

## [0.12.2]

### Changed
- Phone page: the strands (grouped by wave) now come before the notices.
- Documentation: after an update of the Factory, republish the phone page from the template when it changed (`docs/05-server-setup.md`, "After an update of the Factory"); skill `ship-release` names this step for every page built from a project template. A workbench keeps no phone page of its own.
- `sf-status launch` starts strands with `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false`. The grey input suggestion of Claude Code looked like typed but unsent text in a plain `tmux capture-pane`, and nobody watches a strand anyway.

## [0.12.1]

### Fixed
- `sf-status run`: every run failed with `TypeError: 'tuple' object is not callable` as soon as a project had `planning/RELEASES.md` and at least one strand report (0.12.0 regression: the backport check shadowed the workbench reachability check in `collect`).

### Changed
- `sf-status`: the wave plan may live in its own planning repository (absolute `wave_plan`, e.g. `--wave-plan /home/user/proj-a-planning/wave-plan.md`); the clean check and the approval commit run in the repository of the wave plan file, so the project repository stays untouched.

## [0.12.0]

### Added
- Workbench (second server): `server.workbenches` and `server.name` in the configuration; `server-a` starts strands on a second server over ssh and collects their events, reports and memory every cron run (`sf-status export`, hidden helper `sf-status arrived`). The workbench never needs a key for `server-a`. Notice "workbench unreachable" after two failed pickups in a row.
- Memory brake: `server.min_free_gb` (default 8) with a reservation of 5 GB for 10 minutes per start; memory per server on the status board.
- `sf-status prepare --host ... --project ... --short ... --branch ... [--base ...]` creates a strand's worktree here or on a workbench.
- Optional column `server` in the wave plan; an empty cell or a missing column picks a host (`pick-host`) by free memory. Train, rollout, test-server and rollback rows always use the own server.
- Cleanup of containers of finished strands (compose project `<project>-<short>`) and of testcontainers/ryuk containers older than 2 hours.
- `sf-status deliver --host` overrides the host of a follow-up.
- Documentation: section "Workbench (second server)" in `docs/05-server-setup.md`.

### Changed
- `sf-status launch` ends with exit code 75 (waiting, no error) when the target server has too little free memory or its memory cannot be read.
- `heavy-run.sh` waits for `min_free_gb` of free memory as well as for a free slot.

## [0.11.0]

### Added
- Skill `humanize-de`: removes AI traces from German text (website, LinkedIn, letters) with few targeted edits. Twelve patterns (dash chains, fake candour, announcement sentences, piled-up antitheses and more), a threshold of 0-2 hits below which the text comes back unchanged, one edit per hit, and claims, headings and lists that stay untouched. Before/after pairs in `skills/humanize-de/examples.md`.

## [0.10.5]

### Changed
- Skill `konzept` and working method: for a user interface the skill `frontend-design` leads the design, ahead of house style guides and other design skills, and a concept or a reworked screen comes with at least three clearly different variants; what the human picks becomes the new house rule.

## [0.10.4]

### Added
- Skill `frontend-design`: distinctive visual design for new or reworked user interfaces, taken over unchanged from the `frontend-design` plugin 1.1.1 (`claude-plugins-official`, Anthropic) with its Apache-2.0 licence file. If that plugin is installed too, the same skill appears twice; one of the two can be removed.

## [0.10.3]

### Fixed
- `sf-status deliver` no longer reports `undelivered` for a follow-up that arrived. Claude Code uses the alternate screen, so tmux keeps no scrollback, and in a small window the pointer is visible for less than a second. The transcript of the strand's session (found through `~/.claude/sessions/<pid>.json`) now counts as proof too, also for a message waiting in the queue.
- Nudging: an `undelivered` follow-up that is in the transcript is marked `delivered` instead of being sent a second time.

## [0.10.2]

### Added
- Skill `konzept`: `/software-factory:konzept <topic>` starts a new concept (brainstorming with questions one at a time, a concept with clickable drafts, a fresh reviewer, then the approval). It does not switch the session model.

## [0.10.1]

### Fixed
- Phone page write: a delete group whose documents already left the page (project removed, notice gone) no longer fails forever. The write prompt now says to skip `db_write` and answer `ok` with `written` 0 when no op is left to send, so the stale paths leave `written` in `page/state.json` and the next documents are written again.

## [0.10.0]

### Added
- Phone page (stage 3b of the Watcher work, off by default): setting section `page` (`slug`, `write_minutes` 20, `read_minutes` 10, `model` haiku) in `~/.claude/software-factory.json`; `sf-status run` writes the state of the supervisor, strands, questions, tasks, notices, image reviews and approvals to a private Claude artifact and reads your answers from it (one short Haiku call per change, per `write_minutes` and per `read_minutes`; tool limits, page text treated as data, failures only as notices). Answers become events with `source: page` under the existing first-wins rules. New commands `sf-status page init [--slug S] [--model M]` and `sf-status page baseline`; template `templates/page/index.html`. Docs: `docs/05-server-setup.md` section "Phone page", README. Without `page.slug` nothing changes.

## [0.9.2]

### Fixed
- Watcher `Info` tab: info-level notices of the last 24 hours no longer drop out when more than 50 notices (any level) are shown; the 50-notice cap applies to the notice list only.
- Watcher window: clicking the tray icon or a notification while the window is already in front keeps the selected tab; only opening a hidden or minimized window switches to `Bei dir`.
- Watcher window: a long project name without break points no longer widens the window past 640 px; project chips are cut off with an ellipsis and show the full name as a tooltip.

## [0.9.1]

### Fixed
- Watcher app tests in CI: `npm test` runs `node --test "test/*.test.js"` instead of `node --test test/`; Node 22 (CI) loaded the folder as a module and failed, newer Node versions accepted it.
- Watcher app test `PYTHONPATH set to root/scripts, env preserved` failed on Windows, where the copied environment keeps the key as `Path`; the test now finds the key regardless of case (the app was not affected).
- `sf-status` on Windows (as used by the Watcher app) failed at import since 0.2.2: the supervisor imported the POSIX-only `fcntl` module. The import is now conditional; the supervisor itself still runs only on the (Linux) server and says so if started elsewhere.

## [0.9.0]

### Added
- Watcher window findings: question and train cards show `Frage <id>` and train cards show the background, notice cards show the level in German (`Freigabe`, `Entscheidung`, `Warnung`, `Info`), a card with a result shows only one sent line, and info-level notices (not dismissed, last 24 hours) are listed in the `Info` tab (`info` list of the watch data; older Watchers ignore the new kind). Question cards with a recommendation get `Empfehlung &uuml;bernehmen`, which sends the recommendation as the answer right away.
- Watcher window redesign: wider window (1000 &times; 760, resizable, at least 640 &times; 480), tabs `Bei dir`, `L&auml;uft`, `Fertig`, `Info`, `Termine` with counts, project filter chips, one card per entry with type badge, project, strand or wave-plan row, priority and time, labelled input fields and the sent/result message inside the card; colours and light/dark follow the status page design. Opening the window always shows `Bei dir`. Pure view helpers in `watcher/src/window/view.js` with tests.
- `sf-status project set --clear-budget` removes the daily budget of a project (`--budget-usd-day 0` stays refused); it cannot be combined with `--budget-usd-day`. Docs: `approval request` records an event and leaves the wave-plan approval cell unchanged; a cell starting with `requested` also counts as a request.
- Fixes from the final review of the Watcher stage 3a: `follow-up:<id>` triggers now reach the supervisor (the trigger pattern allowed no hyphen in its first part); the follow-up `<step>` is free text (one line, at most 200 characters) instead of an id; image review remarks whose pointer was sent but not confirmed are no longer written again (the pointer is resent by `nudge`); lines starting with `#` in remarks are escaped so they cannot shift follow-up numbers; answers, rejection reasons and notes are limited to 3000 UTF-8 bytes (was 2000 characters, which could exceed the event limit) in CLI and Watcher; the Watcher window shows the task priority `high`, the strand topic and the supervisor run time in local time; a rejected approval whose short is no valid id raises a notice instead of being dropped silently; test names are neutral.
- Project settings and wave-plan columns for the Watcher stage 3a: `sf-status project add|set` take `--docker-prefix`, `--ports A-B` and `--budget-usd-day` (prefixes and port ranges of two projects must not collide); `project add --folder-root ROOT` checks that the folder lies under `ROOT/<company>/`. The wave plan gains the optional column `review` and the approval cell state `requested`. New event kinds are validated (`note`, `quota`, `tomorrow`, `follow_up`, `review_request`, `review`, `approval`, `ignored`, `nudge`).
- Templates and docs for the Watcher stage 3a: `strand-start.md` (section "Image review", `note`, `tomorrow`, `follow-up`, task `--priority`/`--link`), `supervisor-task.md` (triggers `review:<strand>:<round>`, `rejected:<short>`, `follow-up:<id>`, `note:<id>`; merge only after an accepted review; `approval decide` and `review decide` are the human's), `wave-plan.md` (column `review`, `requested`); `docs/05-server-setup.md` (sections "Image review", "Approvals", "Nudging", "Notes, quota, tomorrow", "Project limits", "Two channels"; `nudge` setting; extended `watch.json` fields; update the server before the Watcher); README (`watcher.person`, new actions); CI runs `tests/sf_status/test_watch_images.py`. The size limits of the supervisor task (8 KB) and the strand start file (5 KB) in the template tests were raised accordingly.
- Watcher window: image review (button `Bilder laden`, thumbnails with large view, remarks per image and in general, `Abgenommen`, `Anmerkungen senden`), approvals (`Freigeben`, `Ablehnen` with reason), note to the supervisor, project board/quota/cost lines, strand facts, task priority and `Link &ouml;ffnen` (https only), and a collapsed `Info` group. Images are read-only fetches (PNG-checked, 5 MB) shown as data URLs; every write still needs your click and the confirmation dialog in the main process.
- Watcher core (`sf-status watch`): new items for image reviews (`accept`, `remarks`), approvals (`grant`, `reject`) and the supervisor (`note`), strand facts, task priority/link, board and cost lines, and an `info` group (ignored actions, nudges); `watch image --key K --name NN.png` fetches a review image over ssh into a cache under `reviews/` (PNG-checked, 5 MB, pruned with closed rounds and after 14 days); setting `watcher.person` (default `human`) names the approver. All write forms now send `--source watcher`, so the server must be updated before the Watcher. Pending marks are written to a per-process temp file and merged on pruning.
- `server.nudge true` now acts on each `sf-status run` (new `nudge.py`, state in `markers/nudge.json`): a strand idle with a hung background shell is nudged at most once per hour (event `nudge`, warning notice after 40 minutes without done); a `follow_up` whose strand reached its `done`/`blocked` state wakes the supervisor (`follow_up_due`) or becomes a task for the human (`fu-<id>`, unless an open task has the same title); a follow-up that did not arrive (`undelivered`) is resent once after 5 minutes and reported after 15. Order in `run`: train answers, review remarks, nudge, wake. Without the setting nothing changes.
- `sf-status approval request|decide`: the supervisor asks for the approval of a wave-plan row (`approval request --project P --strand S --short K WHY`); the human decides (`approval decide --project P --short K --decision approved|rejected [--by NAME] [--source cli|watcher|page] [TEXT]`). A grant writes `yes (<by>, <UTC date>, <source>)` into the approval cell and commits that file locally (never pushed; refused with the reason while the plan has local changes or the commit fails, the file is put back). A rejection (text required, at most 2000 characters) leaves the plan alone and wakes the supervisor as `rejected:<short>`. `decide` refuses `SF_SOURCE=supervisor`; a decision on an already approved or not open row exits 1 and leaves an `ignored` event. `watch.json` gains `approvals`.
- `sf-status review request|image|decide`: image review rounds (1 to 12 PNGs, 5 MB each, stored under `reviews/<project>/<strand>/<round>/`). Remarks are kept in `remarks.json`, never in the event, and reach the strand word for word inside one `<<<DATA ... DATA>>>` block (`<<<`/`>>>` removed; up to 3 delivery tries, then one warning notice). `decide` refuses `SF_SOURCE=supervisor`; a second decision exits 1 and leaves an `ignored` event; an accepted round wakes the supervisor as `review:<strand>:<round>`. `watch.json` gains `reviews`.
- `sf-status note|quota|tomorrow|follow-up`: board note (`--to supervisor` prints a note id and wakes the supervisor as `note:<id>`), quota line (`--clear`), up to six lines for tomorrow, and follow-up steps (need `server.nudge true`; `follow_up_due` wakes as `follow-up:<id>`). `task` gains `--priority`, `--link`, `--link-text`; `answer`, `task --done` and `dismiss` gain `--source cli|watcher|page`. First action wins: a second answer, task done or dismiss exits 1 and leaves an `ignored` event. `watch.json` gains `board` and `info` and the task fields `priority`, `link`, `link_text`.
- `watch.json` (additive): strands gain `topic`, `wave`, `order`, `model`, `progress`, `usd`; new top-level `projects`, `runs` and `cost`. `usage` gains `by_strand`; `sf-status start --order`; `launch` records the model in the `start` event; a project with `budget_usd_day` gets one `cost budget exceeded` notice per UTC day.
- `watch.json` (format 1, additive): new keys `questions` (with background and recommendation), `tasks` (with strand and why) and `train` (candidates from `markers/train.json`) for the watcher's actions.
- Software-Factory-Watcher, stage 1 (folder `watcher/`, Electron tray app, display only): shows per project what runs, what waits for you and what is finished, plus due reminders and the age of each server's data; one notification for new items; autostart; state only under `~/.claude/software-factory/watcher/`. Unsigned build; acceptance on macOS, CI builds and tests on macOS, Windows and Linux (job `watcher`, which now also runs `tests/sf_status/test_watch_act.py`).
- `sf-status watch data|snapshot|show`: `data` prints the new read-only `watch.json` (format 1, written on each cron run); `snapshot` and `show` fetch all configured servers (JSON or text) and work without Electron.
- `sf-status watch act --key KEY --action answer|approve|suspend|done|dismiss [--value TEXT | --value-stdin]`: sends one watcher action to its server over ssh (one attempt, every value shell-quoted, answer text via stdin) and prints `{ok, message}`; accepted actions are remembered in `pending.json` until the server's next run shows them as done.
- New optional settings section `watcher` (`interval_seconds`, `ssh`, `ssh_timeout_seconds`, `servers`, `projects`); docs in the README, section "Software-Factory-Watcher", and in `docs/05-server-setup.md`.
- Software-Factory-Watcher, stage 2 (the window acts): buttons Antworten, Freigeben, Zug aussetzen, Erledigt and Wegklicken per item, each behind a confirmation dialog in the main process; accepted items read "gesendet, wartet auf Server" until the server's next run; commands (`git tag`, `git push`) are only shown with a copy button, the main process copies from its own snapshot and never runs them; input survives a poll; IPC accepts only the app's own window. README: new subsection "Handeln".
- Watcher snapshot: items carry `actions`, `commands` and pending state; stalled strands and critical tickets show as items for you; a stale snapshot or a train question with a new candidate list is refused without ssh.
- Watcher app: the core timeout follows `ssh_timeout_seconds`; server lines turn stale with "Stand von HH:MM" when the core fails; autostart on first start only in the packaged app and not when the settings file is unreadable; shown notifications are kept until clicked or closed; notification text names the project.

### Fixed
- `deliver`: a follow-up counts as delivered only when its pointer is in the scrollback and no longer in the input field (a dimmed suggestion is not input). A pointer stuck in the field gets one Enter, never a second typing; if it still sits there after the wait, `deliver` exits 1 and appends an `undelivered` event. New `launch.resend` for a repeated pointer.
- Train answer `Train suspended` now skips the train as documented (skip word `suspended`).

## [0.8.1]

### Fixed
- Chat overview: the window link carries `?windowId=_blank`, so a project that is not open in any window opens in a new window instead of replacing the project in the last active Cursor or VS Code window; an open project's window still comes forward.
- README, chat overview limits: closing a Cursor window ends the chat (`SessionEnd`) and removes its row; checked by hand on macOS. The Windows toast is still not tested by hand.

## [0.8.0]

### Added
- Chat overview (off by default, setting `chats`: `enabled`, `notify`, `silent_minutes`, `editor`): hook `hooks/chat_state.py` keeps one small state file per running chat (event, tool name, folder, times; never prompts or commands); the page `~/.claude/software-factory/chats/index.html` shows working, waiting for permission, waiting for a question, waiting for you and still chats with a window link for Cursor or VS Code; `/software-factory:chats` opens it; desktop notification for permission requests on macOS, Linux and Windows. Setup option (c) in `/setup-workflow`; docs in the README, section "Chat overview".
- Stage A of fewer permission prompts: `docs/03-working-method.md` recommends Claude Code's `/fewer-permission-prompts` per project, with a short list of what never goes on the allow list. This repository's own `.claude/settings.json` allows the read-only commands `tmux capture-pane`, `tmux ls`, `claude plugin validate`, `claude plugin list` and `crontab -l`.

## [0.7.0]

### Added
- Wait-loop hook `hooks/wait_loop.py` (PreToolUse, matcher `Bash`): rejects a command that combines an `until`/`while` loop with `pgrep -f` (also `--full`, combined flags such as `-af`) or `ps … | grep`, because such a loop finds its own shell and never ends; the message points to the project's wait helper (e.g. `scripts/warte-auf.sh`) or `run_in_background`. Follows `mode` (block/warn) like the model-choice hook. A mere mention inside a quoted string (e.g. a commit message) also counts.
- Weekly release train (variant B, per project, default off): settings `train_day`, `train_time`, `train_tz`, `train_skip` through `sf-status project add|set`; `sf-status run` detects the cut-off and wakes the supervisor with `train:<date>` (catch-up 24 hours, marker `markers/train.json`); the supervisor asks one question with `sf-status train question` (`train-<date>`); a clear answer is evaluated without a model and `sf-status` writes and commits the wave plan row `zug-<version>`; one train strand per project; board line "Next train". Templates `templates/server/supervisor-train.md` and `train-start.md`, section "Release train" in `skills/ship-release`, setup option in `/setup-workflow`, docs in `docs/05-server-setup.md`.
- Readers for `planning/TICKETS.md` and `planning/RELEASES.md` (tolerant: BOM, CRLF, comments, unknown columns) and checks on both files. Findings raise one notice per ticket and finding (marker `markers/tickets.json`); they carry only fixed words, numbers and versions. The check also runs without a release train, as soon as a file exists. Projects without these files see no change.
- Setting `server.ticket_critical_hours` (default 24): a critical bug that is still `new` or `assessed` after this time raises one warning.
- Backport check: for versions in state `testing` or `accepted`, `git cherry <line> release/<version>` finds commits missing on the line; one warning per commit, read only, a missing branch is not an error.
- `sf-status backport --project <name> --version <version>` and `sf-status tickets [--project <name>] [--train <date>]`.
- Board section "Tickets" (open bugs, next versions, new tickets) and the key `tickets` in `attention.json` for open critical bugs.
- Optional wave plan column `tickets`.
- Templates `templates/planning/TICKETS.md` and `RELEASES.md`; docs in `docs/05-server-setup.md`, section "Tickets".

## [0.6.4]

### Changed
- `sf-status dismiss` records who dismissed in the optional field `by` of the `dismiss` event: `--by <name>`, default `$SF_SOURCE`, else the login name. Older events without `by` stay valid.
- `collect.sort_events` is now public; the CLI no longer reaches into the private `collect._sorted`.

### Fixed
- `STATUS.md`: the dismiss command under a notice whose title contains backticks (```` ``` ````) no longer breaks out of its code block; the fence is now longer than any backtick run in the command.

## [0.6.3]

### Added
- `sf-status attention [--project <name>]`: prints `<state-dir>/attention.json`, which each cron run now writes next to the board. It lists only what needs the human (open questions, open tasks, notices of level approval/decision/warning, strands waiting or blocked) with stable fields, so a watcher on the laptop can compare it instead of grepping `STATUS.md`.

## [0.6.2]

### Added
- `sf-status dismiss --project <name> (--time <iso> [--title <t>] | --strand <s> | --all)`: a human removes notices from the status board. It appends a `dismiss` event (the event file stays append-only); `collect` hides the dismissed notices, and the board shows the ready-to-copy command under each notice (`STATUS.md` and `status.html`).

## [0.6.1]

### Fixed
- Docs: the week view command is `/software-factory:termine` (plugin commands carry the plugin name); README and the 0.6.0 entry said `/termine`.

## [0.6.0]

### Added
- Mod `termine` 0.1.0 as a separate plugin (`plugins/termine/`): shows the next open appointment from the reminders file in the status line (`Termin heute 14:00 ...`, next 7 days, overdue never). Tests: `plugins/termine/hooks/register.test.ts`, `tests/test_termine_mod.py` (shared example lines with `reminders.py`).
- `reminders.py --html` and the command `/software-factory:termine`: read-only week view of the reminders as a self-contained page (`~/.claude/software-factory/termine.html`), opened in the browser on macOS.
- Optional time of day in the reminders file (`- [ ] YYYY-MM-DD[ HH:MM] | <project or *> | <text>`): shown by the hook and `--notify`, entries sorted by day, all-day first, then time. Test variable `SF_REMINDERS_NOW`. Files without times keep working unchanged.

### Changed
- Documentation brought up to date before the repository goes public (Stage 2 described as implemented, server settings table, kontextlast README).

## [0.5.0]

### Added
- Mod `kontextlast` 0.1.0 as a separate plugin in the marketplace (`plugins/kontextlast/`): shows the context load and the distance to the next threshold in the status line, thresholds from `context_thresholds`. Tests: `plugins/kontextlast/hooks/register.test.ts` (`claude plugin test`), `tests/test_kontextlast_mod.py`.

## [0.4.1]

### Fixed
- Pre-push hook fails closed when gitleaks reports an error: gitleaks 8.30 exits 0 although its git call failed (`ERR error="stderr is not empty"`), so the push went through unscanned. An `ERR` line in its output now aborts the push (`tests/test_pre_push.py`).

### Changed
- Report rule: `<TOPIC> DONE` only once nothing waits for the user. While an acceptance or decision lies with them the first line stays `<TOPIC> IN PROGRESS`, and the session is not closed (`delegate-work`, `strand-start.md`, `supervisor-task.md`, server guide). Before, a strand reported DONE while waiting for acceptance, its tmux session was closed, and the answer needed a restart.

## [0.4.0]

### Added
- Reminders hook `hooks/reminders.py` (UserPromptSubmit): reports open entries of the reminders file that are due for the project of the session (and `*`), once per session and day; marker files `reminders-<session>-<date>` in the state folder.
- `reminders.py --notify`: one macOS notification for the due entries of all projects.
- Template `templates/launchd/reminders.plist`: launchd agent `software-factory.reminders`, daily at 09:07 and at login.
- `/setup-workflow` step 3: optional reminders file and, on macOS after consent, the notification agent (with the way back).
- After a plugin update, rerun the setup step (or copy `reminders.py` and `sf_config.py` again) so the copy in `~/.claude/software-factory/bin/` is current.
- Setting `reminders_file` (default `~/.claude/reminders.md`); global rule "Reminders across sessions" in `templates/CLAUDE.md`.

### Changed
- Report first line while a session works: `<TOPIC> IN PROGRESS`; a new follow-up sets it back before anything else, the second line names the last follow-up handled (`follow-up <n>`). Before a wait of more than an hour or a long measurement the session writes a checkpoint into its report (`skills/delegate-work`, `templates/server/strand-start.md`, `templates/server/supervisor-task.md`).
- `docs/05-server-setup.md`: lessons from migrating an existing project: seed push as a human step and later base sync by bundle and `git fetch`, `mkdir -p` before `rsync`, narrower `pkill` patterns, free-text answers in `/setup-workflow`, worktree-wide `env` and an untracked wave plan, exactly one local watcher per project, a code generation hint and asking before cleanup deletions, correct wording that the supervisor starts only with an open trigger.
- `docs/05-server-setup.md`: evidence paragraph "Migration of an existing project".
- `templates/server/supervisor-task.md`: the supervisor runs `git fetch origin` in the project folder and creates new worktrees from `origin/<base>` (or `origin/<main branch>`), so a base sync by bundle into the bare remote is enough.
- `docs/05-server-setup.md`: project folder after a base sync, prompt suggestions in strand panes, stopping the old watcher.

### Fixed
- `scripts/local-watch.sh`: `kill` ends the watcher at once, also during its poll interval (the sleep is waited for in the background).

## [0.3.1]

### Fixed
- `sf-status deliver` watches the pane during its wait and accepts the first sighting of the pointer. Before, it looked once after 20 s and reported "did not arrive" (no `delivered` event) when a fast strand had already answered and scrolled the pointer out of view.

### Changed
- `docs/05-server-setup.md`: corrections from a dry run on a fresh server: non-interactive `adduser`, git identity of the work user, bare remote with `--initial-branch=main` and seeding `main` before protecting it, cron section as a check of what `/setup-workflow` wrote (manual `crontab -e` as fallback), `PATH` for the non-interactive ssh shell, closing idle strand sessions.
- `docs/05-server-setup.md`: evidence paragraph "Local steps dry run" (happy path, negative cases, deviations).

## [0.3.0]

### Added
- Local steps: events `local_request` and `local_result`; commands `sf-status local request`, `local pending` and `local result` (a request is refused if the commit is not the head of `origin/<branch>` or the strand already has an open one); trigger `local:<id>` for delivery with the supervisor on.
- Board section "Waiting for local step"; strands waiting for `local <id>` are exempt from the stall check while that request is open; setting `server.local_notice_hours` (default 8) gives one warning notice per request, hidden once a result exists; marker `markers/local.json`.
- `scripts/local-watch.sh`: ssh poller for the local chat session (exit codes 10, 11, 12; per-call ssh timeout).
- Rules for local steps in the strand start, supervisor task, project `AGENTS.md` template and skill `delegate-work`.
- `docs/05-server-setup.md`: section "Local steps".
- `sf-status deliver` reads the follow-up text from stdin when the text is `-` (like `local result`), so free text never passes through the remote shell.

## [0.2.2]

### Changed
- workflow-retrospective: session transcripts as a source, tool-before-text principle, review of always-loaded agent instructions.

## [0.2.1]

### Fixed
- Project entries are checked strictly (types, duplicate names); an invalid entry is refused instead of being read as "supervisor on". `sf-status` without `HOME` prints one line instead of a traceback. The strand id `server` is reserved.
- Finished and blocked strands free their `max_strands` slot, so the supervisor can launch again while their tmux pane is still open.
- Projects and worktrees are stored and compared by their real paths, so symlinked folders map to the right project. Projects registered through a symlinked path before 0.2.1 keep working; re-registering stores the real path.
- The supervisor timeout ends the whole process group of the `claude` run, including children that ignore TERM.
- `heavy-run.sh` forwards TERM and INT to the command (Ctrl-C reaches the command and its children), passes stdin through, and releases the slot only after the command has ended.
- `project add`, `project remove` and `project list` refuse an unreadable or invalid `projects.json` with one `sf-status:` line and exit 1, instead of overwriting or silently ignoring it.
- The status page escapes backslashes and strips C1 and bidirectional control characters.
- Cache writes in the usage report are counted from the `cache_creation` sub-dictionary.

## [0.2.0]

### Added
- Stage 2, variant B (local plus server), additional and switchable off: without a `server` section or with `server.enabled` not `true`, nothing of it acts.
- `sf-status` (`scripts/bin/sf-status`, package `scripts/sf_status/`): append-only event log, project registration with a gitleaks pre-push check, state collector with stall detection (reported once per stall), deterministic `STATUS.md` and escaped, self-contained `status.html`, usage and model report (list-price equivalent, not an invoice), wake triggers and wave plan parser (columns read by the header row; column `base` names the branch a strand's worktree starts from), one cron run, short supervisor run per trigger bundle with retry limit (cron and supervisor change `triggers.json` only under a shared lock), strand launch in tmux and follow-up delivery, answers to questions.
- `scripts/heavy-run.sh`: heavy-run limiter with `server.heavy_slots` slots.
- `templates/server/`: supervisor task, wave plan, strand start file, watcher script, cron line (with `LANG=C.UTF-8`) and a best-effort deny list for `settings.json`.
- Skill `delegate-work`: server mode and watcher.
- `docs/05-server-setup.md`: server setup guide.
- `/setup-workflow` variant B: checks `tmux`, `crontab`, `flock`, proposes the `server` settings, project registration, wave plan, supervisor task, cron line and permission additions (written only after consent).

### Changed
- Plugin and marketplace manifests: version 0.2.0.
- `docs/04` and README describe variant B as available.

## [0.1.0]

Stage 1 (variant A).

### Added
- Plugin and marketplace manifests (version 0.1.0).
- Skill pre-check: five evidence questions before planning or implementing, without scoring.
- Skill error-index: per-project JSONL index of solved error causes with a search/append script that rejects obvious secrets; planning template ERRORS.jsonl.
- Documentation (docs/01 to docs/04), README and CI workflow (tests on Python 3.10 and 3.13, secret and blocklist scan; the blocklist is a maintainer-only list of terms that must never be published, see README).
- README section "Companion plugins and tools" (required: superpowers, git, gh, gitleaks, Python 3.10+; recommended: context7, claude-md-management, playwright) and a check step in `/setup-workflow` that reports missing items without installing them.

### Changed
- Project templates: pointers to pre-check and the error index; definition of done requires every requirement checked off.
