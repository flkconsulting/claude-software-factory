# software-factory

A transferable way of working with Claude Code, packaged as a plugin: guard hooks for the model choice of helper agents and for the context load of long sessions, rule and project templates, ten skills for delegating work, shipping releases, running retrospectives, checking evidence before planning (`pre-check`), keeping an error index (`error-index`), starting a new concept (`konzept`), designing user interfaces (`frontend-design`, taken over from Anthropic's plugin of the same name), removing AI traces from German text (`humanize-de`), security checks of a project (`security-check`) and decomposing customer tickets in Azure DevOps (`devops-zerlegung`), and a guided setup command for new projects.

Two variants: **A** runs everything on one machine, with subagents and git worktrees (Stage 1). **B** adds a server with tmux strands, a status board and an optional supervisor (Stage 2, additional and switchable off). See [Server](#server).

## Install

```text
/plugin marketplace add flkconsulting/claude-software-factory
/plugin install software-factory@claude-software-factory
```

Restart Claude Code (or start a new session) so the hooks take effect.

The hooks are active in every project as soon as the plugin is enabled, with `mode: block` by default. Agent calls without `model` - also from other plugins - are rejected, and so are Bash wait loops with `pgrep -f` or `ps … | grep`. To only get hints, create `~/.claude/software-factory.json` with `{"mode": "warn"}`; to stop them, disable the plugin.

## Companion plugins and tools

The working method (concept, then plan, then implementation, with a fresh review before every approval) builds on skills that this plugin does not ship. Install them alongside; `/setup-workflow` checks what is missing and suggests the commands, but never installs anything itself.

| Kind | Name | Why | Install |
| --- | --- | --- | --- |
| Required plugin | `superpowers` | brainstorming, writing-plans, subagent-driven-development, requesting-code-review, verification-before-completion, using-git-worktrees: the concept → plan → implementation chain and the check before approvals | `/plugin install superpowers@claude-plugins-official` |
| Recommended plugin | `context7` | current official library documentation (question 3 of `pre-check`) | `/plugin install context7@claude-plugins-official` |
| Recommended plugin | `claude-md-management` | keeps `CLAUDE.md`/`AGENTS.md` lean and up to date | `/plugin install claude-md-management@claude-plugins-official` |
| Recommended plugin | `playwright` | screenshots for visual acceptance of user interfaces | `/plugin install playwright@claude-plugins-official` |
| Required tool | `git`, `gh`, Python 3.10+ | worktrees, pull requests, hooks | package manager of your system |
| Required tool | `gitleaks` | secret scan before every push | package manager of your system |
| Variant B tools | `tmux`, `cron` (`crontab`), `flock` | strands, the cron run, heavy-run slots | package manager of the server (macOS: `flock` from `util-linux`) |

If the official marketplace is not available in your installation, add it first with `/plugin marketplace add anthropics/claude-plugins-official`.

## Set up a project

Run the setup command inside the project you want to equip (namespaced form: `/software-factory:setup-workflow`):

```text
/setup-workflow
```

It asks one question at a time, detects project facts from the repository, and shows every file (or diff) before writing it. It never overwrites silently and never writes to `~/.claude/` without your explicit consent. It produces:

- `AGENTS.md` and `CLAUDE.md` for the project, and an optional `planning/` folder (including the empty error index `planning/ERRORS.jsonl`);
- a proposal for `~/.claude/CLAUDE.md` and `~/.claude/rules/`;
- the per-user settings file `~/.claude/software-factory.json`;
- on request, the reminders file `~/.claude/reminders.md` and, on macOS, the daily notification agent (see [Reminders](#reminders)).

## Server

Variant B (Stage 2) runs longer work on a dedicated server: strands in tmux, a cron run every three minutes, a status board (`STATUS.md`, `status.html`), an optional supervisor that starts only approved strands, and a limiter for heavy runs. Choose variant B in `/setup-workflow`; it checks `tmux`, `crontab` and `flock`, never installs anything, and writes the cron line and permission additions only after your consent. The server layer is off until `server.enabled` is `true` in `~/.claude/software-factory.json`. Steps that cannot run on the server are announced by a strand and run in your local chat session, woken by `scripts/local-watch.sh` (see "Local steps" in the server setup). Step by step: [Server setup](docs/05-server-setup.md).

## What is in the box

| Building block | What it does | Where |
| --- | --- | --- |
| Model-choice hook | Rejects (block) or warns about helper-agent dispatches that do not name a model | `hooks/model_choice.py` |
| Wait-loop hook | Rejects (block) or warns about Bash wait loops (`until`/`while`) with `pgrep -f` or `ps … \| grep`, which find their own shell and never end | `hooks/wait_loop.py` |
| Context-load hook | Reports once per threshold when a session history gets large and asks for a handover; `/compact` only in the middle of a task that cannot be cut cleanly. While helper agents run, the first notice waits until they are done and the second one names them | `hooks/context_load.py` |
| Reminders hook | Tells the session about due reminders of its project, once a day; optional daily macOS notification | `hooks/reminders.py` |
| Mod `kontextlast` (separate plugin) | Shows the context load and the distance to the next threshold in the status line | `plugins/kontextlast/` |
| Mod `termine` (separate plugin) | Shows the next open appointment from the reminders file in the status line | `plugins/termine/` |
| `/setup-workflow` | Guided installation of rules, settings and project templates | `commands/setup-workflow.md` |
| Skill `delegate-work` | Start file, limits, model choice, worktree, report format for delegated work | `skills/delegate-work/` |
| Skill `ship-release` | Release checklist with backup, way back and acceptance list | `skills/ship-release/` |
| Skill `workflow-retrospective` | Key figures and at most three evidenced improvements | `skills/workflow-retrospective/` |
| Skill `pre-check` | Five evidence questions before a plan or implementation, no scoring | `skills/pre-check/` |
| Skill `error-index` | Searchable per-project list of solved error causes with a small script | `skills/error-index/` |
| Skill `konzept` | Starts a new concept: `/software-factory:konzept <topic>` runs brainstorming with single questions, a concept with clickable drafts and a fresh reviewer before the approval | `skills/konzept/` |
| Skill `frontend-design` | Distinctive visual design for new or reworked user interfaces (design plan, review against the brief, build, self-critique); unchanged copy of `frontend-design` 1.1.1 from `claude-plugins-official`, Apache-2.0 | `skills/frontend-design/` |
| Skill `humanize-de` | Removes AI traces from German text (website, LinkedIn, letters) with few targeted edits: twelve patterns, a threshold below which the text comes back unchanged, and untouchable claims, headings and lists | `skills/humanize-de/` |
| Skill `security-check` | Security check of a project in two stages (`quick` for releases, `deep` on request) with a project profile, a findings store and run comparison; tools are not shipped and are approved per project | `skills/security-check/` |
| Skill `devops-zerlegung` | Context of a customer ticket, decomposition file, plan and the `apply` command for the owner's own terminal (Azure DevOps) | `skills/devops-zerlegung/` |
| Templates | Global and project instructions, planning folder, rules (model choice, session handover, briefing, final report, structured questions) | `templates/` |
| `sf-status` | Server state, status board, wake triggers, supervisor run, strand launch and answers, optional workbench (second server, see [the server setup](docs/05-server-setup.md#workbench-second-server)) (variant B); `sf-status maschinen` shows memory, load and strands per server (strand view) | `scripts/bin/sf-status`, `scripts/sf_status/` |
| Heavy-run limiter | Runs a heavy command only while one of N slots is free and enough memory is available (variant B) | `scripts/heavy-run.sh` |
| Server templates | Supervisor task, wave plan, strand start file, watcher, cron line, deny list (variant B) | `templates/server/` |
| Local-step watcher | Polls the server over ssh and wakes the local chat session when a strand announces a step that must run locally (variant B) | `scripts/local-watch.sh` |
| Secret scan helpers | Pre-push hook and a blocklist check for this repository's own contributors | `scripts/` |

## Settings

Per-user settings live in `~/.claude/software-factory.json`; hook state in `~/.claude/software-factory/state/` (context-load markers, and `reminders-<session>-<date>` markers that are pruned after their day).

```json
{
  "mode": "block",
  "context_thresholds": [150000, 300000],
  "reminders_file": "~/.claude/reminders.md"
}
```

- `mode`: `block` (default) enforces the rules; `warn` only shows hints.
- `context_thresholds`: two increasing token counts. The first asks for a handover at the next natural break, the second asks for one immediately.
- `reminders_file`: path of the reminders file (default `~/.claude/reminders.md`). Give an absolute path or one starting with `~/`; relative paths resolve against the working folder of the process. A missing file means no output. Format: see [Reminders](#reminders).
- `chats` (optional): the [chat overview](#chat-overview), a section `{"enabled": false, "notify": true, "silent_minutes": 10, "editor": "auto", "questions": false}`. `enabled` (default `false`) switches it on; `notify` switches the notifications; `silent_minutes` is the quiet time after which a working chat is shown as "still"; `editor` is `auto`, `cursor` or `vscode` and picks the window link; `questions` (default `false`) tells questions, finished chats and API errors apart, see [Questions, finished chats and API errors](#questions-finished-chats-and-api-errors).
- `alerts` (optional, macOS): [reminders of open questions](#reminders-of-open-questions-mac-and-phone) on the Mac and on the phone, everything off by default.
- `watcher` (optional): the [Software-Factory-Watcher](#software-factory-watcher), a section with `interval_seconds`, `ssh`, `ssh_timeout_seconds`, `person`, `servers` and `projects`. Without it the watcher shows nothing.
- `server` (optional, variant B): a section with `enabled` (default `false`) and further settings; see the [settings table in the server setup](docs/05-server-setup.md#server-settings). Without it nothing of Stage 2 is active.

An unreadable or invalid file falls back to the defaults; a hook never fails with an error.

## Reminders

A reminder that must outlive a session goes as one line into the reminders file (default `~/.claude/reminders.md`, setting `reminders_file`):

```text
- [ ] 2026-12-04 | my-project | check the acceptance of release train 2
- [ ] 2026-12-01 | * | renew the domain
- [ ] 2026-12-05 14:00 | my-project | call the customer
```

- Format: `- [ ] YYYY-MM-DD[ HH:MM] | <project or *> | <text>`. `[x]` marks an entry done; lines that do not match are ignored.
- The time of day is optional (`HH:MM`, 00:00 to 23:59). An invalid time (`25:99`, `9:00`, `24:00`) makes the whole line invalid. Entries without a time are all day and sort before timed entries of the same day. The time is only displayed: an entry is due from its day on. The hook and `--notify` show the time also for overdue entries. Existing files stay valid without any change.
- `<project>` is the name of the folder that holds `.git` (case-insensitive); `*` applies to every project.
- The reminders hook reports open entries that are due (the day is today or earlier) at the first prompt of a session, once per session and day. Outside a repository only `*` entries are reported. A missing file means no output.
- `python3 hooks/reminders.py --notify` shows one macOS notification for the due entries of all projects. `/setup-workflow` can install it as a launchd agent (`software-factory.reminders`, daily at 09:07 and at login) after your consent; it copies `reminders.py` and `sf_config.py` to `~/.claude/software-factory/bin/`.
- `python3 hooks/reminders.py --html` (or `/software-factory:termine` in a session; plugin commands carry the plugin name, a bare `/termine` does not exist) writes a read-only week view to `~/.claude/software-factory/termine.html` (overdue open entries on top, then today and the next six days, grouped per day; done entries and later days are not shown). On macOS the page opens in the browser, elsewhere only the path is printed. The page is self-contained and cannot edit entries; edit the reminders file instead.
- The [Software-Factory-Watcher](#software-factory-watcher) also shows due reminders. If you use it, you can remove the launchd agent with the way back below; the watcher then shows due reminders as notifications, so the daily notification is no longer needed. To install the agent again, run `/setup-workflow` again.
- After a plugin update, rerun the setup step (or copy the two files again) so the copy in `~/.claude/software-factory/bin/` is current.
- Way back for the agent: `launchctl bootout gui/$(id -u)/software-factory.reminders`, then delete `~/Library/LaunchAgents/software-factory.reminders.plist`. Optional cleanup: `~/.claude/software-factory/bin/` and the log `~/.claude/software-factory/state/reminders-launchd.log`.

### Known limitation

If the context-load hook holds back the first prompt of a day (block mode, threshold 2), the reminders shown with that prompt are lost for that session that day; the daily notification still covers them if the macOS agent is installed.

## Context load in the status line (mod)

`kontextlast` is a separate plugin in the same marketplace: a Claude Code mod (hooks module in TypeScript) that keeps the session's context load in the status line under the prompt, measured like the context-load hook and against the same `context_thresholds`:

```text
Kontext 94k · bis 1: 56k
⚠ Kontext 160k · Schwelle 1 · bis 2: 140k
⚠ Kontext 310k · Schwelle 2: neue Sitzung
```

Install it next to `software-factory`; the context-load hook keeps its notice and block, the mod only shows the figure:

```text
/plugin install kontextlast@claude-software-factory
```

The mod API is early access in Claude Code and may change between releases; `software-factory` itself does not depend on it. Way back: `/plugin uninstall kontextlast@claude-software-factory`. The text of the mod is German by design. Details: [plugins/kontextlast/README.md](plugins/kontextlast/README.md).

## Next appointment in the status line (mod)

`termine` is a separate plugin in the same marketplace: a Claude Code mod that shows the next open appointment from the reminders file (`reminders_file` in `~/.claude/software-factory.json`, default `~/.claude/reminders.md`) in the status line under the prompt. Only appointments within the next 7 days are shown; overdue ones never are, and when nothing is left (or the file is missing) the line stays empty:

```text
Termin heute 14:00 Kunde X
Termin morgen 09:30 Zahnarzt
Termin Fr 04.12. 14:00 Kunde X
Termin heute Rechnung pruefen
```

The last form is an all-day entry without a time. The line rule is the one of `hooks/reminders.py`, present twice (Python and TypeScript); a shared table of example lines in `plugins/termine/hooks/register.test.ts` is checked by both test suites. Install it like `kontextlast`:

```text
/plugin install termine@claude-software-factory
```

The mod API is early access in Claude Code and may change between releases; `software-factory` itself does not depend on it. Way back: `/plugin uninstall termine@claude-software-factory`. The status text is German by design. Details: [plugins/termine/README.md](plugins/termine/README.md).

## Chat overview

One page shows all running Claude chats of this machine and which of them wait for you, so you do not have to look through every editor window.

Off by default. Switch it on in `~/.claude/software-factory.json`:

```json
{
  "chats": {"enabled": true}
}
```

It takes effect in new sessions (hooks are read at session start). `/software-factory:chats` (or `python3 hooks/chat_state.py --html`) writes the page `~/.claude/software-factory/chats/index.html`, opens it in the default browser (macOS `open`, Linux `xdg-open`, Windows `os.startfile`; a failure is ignored) and prints its path. The page is self-contained (with [reminders](#reminders-of-open-questions-mac-and-phone) on it also reads `heartbeat.js` from the same folder), reloads itself every 5 seconds and cannot change anything. The page text is German by design.

- States, most urgent first: `wartet auf Freigabe` (a permission prompt is open; the tool is named in the last column), `wartet auf dich (Frage)` (the chat asked you a question), `still seit <N> Min`, `wartet auf dich` (the answer is finished or the chat just started), `arbeitet`. The tab title shows the number of waiting chats, for example `(2) Claude-Chats`; an empty list reads `Keine laufenden Chats.`
- The "still" rule: a working chat with no open tool call and no event for `silent_minutes` (default 10) is shown as `still seit <N> Min`. With a tool call still open (for example a long build) it stays `arbeitet`, and from `silent_minutes` on it reads `arbeitet: <tool> seit <N> Min`. A failed tool call closes the tool like a finished one.
- Window link: the project name links to the folder in the editor window (`cursor://file/<path>?windowId=_blank` or `vscode://file/<path>?windowId=_blank`), which brings that window forward; a folder that is not open gets a new window instead of replacing the project in the last active one. `editor: auto` takes Cursor when Cursor's environment variables are set and VS Code otherwise; `cursor` or `vscode` fixes it. Chats started in a terminal (`CLAUDE_CODE_ENTRYPOINT=cli`) get no link.
- Notifications: when a chat starts waiting for a permission, one desktop notification `Claude-Chats` / `<project>: wartet auf Freigabe (<tool>)` appears, at most one per chat every 30 seconds; `notify: false` turns them off. macOS: `osascript` (like the reminders, macOS lists them under "Script Editor"; allow notifications for it in System Settings, Notifications). Linux: `notify-send`; without it, no notification. Windows: a toast through PowerShell without extra modules (not tested by hand).
- What is stored, per chat in `~/.claude/software-factory/chats/<session>.json`: the last event, tool name, project folder (where the chat was started, also after a `cd`), project name (folder name), times, `CLAUDE_CODE_ENTRYPOINT` and the editor. With `questions` also the kind of an API error and the times of the last question, failure and background work. Never prompts, commands, tool input or messages. The hook prints nothing, always ends with exit 0 and records failures only as event name, tool name and error class in `chats/errors.log` (last 200 lines). The hook decides nothing about permissions. Files of chats without an event for 24 hours are deleted. Way back: `"enabled": false`; optionally delete `~/.claude/software-factory/chats/`.
- Limits: the `Notification` event does not arrive from the editor extension and is not used; waiting is derived from `PermissionRequest`, `AskUserQuestion`, `Stop` and, with `questions`, `StopFailure`. Closing a Cursor window ends its chat (`SessionEnd`) and removes the row (checked on macOS); a chat that ends without `SessionEnd` is removed at the next page rebuild after 24 hours. On Windows, `python3` must be on the `PATH`; this applies to all hooks of the plugin.

### Questions, finished chats and API errors

Without this setting every answer that ends reads `wartet auf dich`, whether Claude asks something or is just done, and only permissions raise a notification. With it, a chat that needs you says so once, and a chat that is only finished stays silent:

```json
{
  "chats": {"enabled": true, "questions": true}
}
```

| What happens | Page | Notification |
| --- | --- | --- |
| The answer ends with a question, or Claude opens a choice dialog (`AskUserQuestion`) | `wartet auf dich (Frage)` | `<project>: Frage an dich` |
| The answer ends with the closing line `DU BIST DRAN` (your next step in work you are doing right now, for example an acceptance) | `du bist dran` (not counted in the tab title) | none, and no reminder |
| The answer ends without a question | `fertig` (last in the list, not counted in the tab title) | none |
| The same, but background work still runs | `arbeitet (Hintergrund)`, never `still` | none |
| The answer breaks off with an API error | `abgebrochen (<cause>)`; cause: `Anmeldung`, `Limit`, `Abrechnung`, `Serverfehler` or `Fehler` | `<project>: abgebrochen (<cause>)` |

- Closing line: the hook looks for the last line of the answer that starts with one of these three (bold, list and quote marks in front are fine, code blocks are ignored). Put the rule into your own `CLAUDE.md` or a file in `~/.claude/rules/`, so that Claude ends every answer with one of them:

  ```text
  **WARTET AUF DICH:** <question or action needed>
  **DU BIST DRAN:** <next step, while you are working through a list in this chat>
  **NICHTS OFFEN:** Du musst nichts tun.
  ```

- `DU BIST DRAN` is for steps without a new decision. A new question or approval still needs `WARTET AUF DICH`; a question already asked and still open is not a new one.
- Without a closing line, the last three paragraphs decide: a question mark or a phrase such as "soll ich", "sag mir", "let me know" or "should I" means a question, anything else means finished. An answer without text counts as a question.
- One notification per input of yours: if finished background work or the report of a helper agent wakes the chat and it ends with a question again, it stays silent. Answering or declining a choice dialog counts as input. Prompts sent by `/loop` or a schedule look like typed ones, so each round may notify again. Permissions notify as before.
- Runs without a human (`CLAUDE_CODE_ENTRYPOINT` starting with `sdk-`, for example `claude -p`) show their state but never notify about questions or errors. Limit: a `claude -p` started by a chat inherits the entry point of that chat and can notify like it; put `env -u CLAUDE_CODE_ENTRYPOINT` in front to avoid that.
- The text of the answer is read to decide this and never stored.
- A chat that just started also reads `fertig`.
- If the Software-Factory-Watcher runs on the same machine, it reports questions too, so a question notifies twice.
- Way back: `"questions": false`.

### Reminders of open questions (Mac and phone)

macOS only. A question notifies once; if you were away or in another window, it is lost. With `alerts` the Mac repeats it and the phone gets it, encrypted, until you react. It needs `chats.enabled` and `chats.questions`:

```json
{
  "chats": {"enabled": true, "questions": true},
  "alerts": {"mac_repeat": true, "phone": true}
}
```

| Field | Default | Meaning |
| --- | --- | --- |
| `mac_repeat` | `false` | repeat on the Mac |
| `phone` | `false` | send to the phone through Pushover |
| `repeat_minutes` | `[5, 15, 30, 60]` | when the Mac repeats, counted from the question; then every hour |
| `phone_after_minutes` | `5` | the phone gets it after this time without a reaction |
| `phone_idle_minutes` | `2` | screen locked, or no input for this long: the phone gets it at once (within about 30 seconds) |
| `phone_retry_minutes` | `15` | how often the phone repeats (1 to 180) |
| `phone_hours` | `3` | how long the phone repeats at most (1 to 3, the limit of Pushover) |
| `quiet_from`, `quiet_to` | `"21:00"`, `"07:00"` | quiet hours without reminders on Mac and phone; what is still open comes at the end. The first notification of a question comes as always. Equal times mean no quiet hours |

An invalid value falls back to its default. With one of the two switches on, open questions and broken-off chats are kept for 7 days instead of 24 hours.

- A question is settled when you type into the chat, answer its dialog or close the chat. Looking at the window does not count. Several open questions come as one message (`2 Chats warten auf dich: proj-a, proj-b`). Messages name project and kind, never content.
- Confirming on the phone silences the phone only; the Mac goes on. What was not confirmed comes to the phone again the next morning.
- Permissions are repeated once on the Mac and sent once to the phone: no event says that a permission was granted, so more would be false alarms during long runs.
- `"notify": false` in `chats` also silences the repeats on the Mac, not the phone.

**The service.** launchd starts one short run every 30 seconds (`software-factory.alerts`); there is no permanent process. `/setup-workflow` installs it after your consent. It copies only `hooks/alerts_launcher.py` to `~/.claude/software-factory/bin/`; the launcher looks up the installed plugin each time, so updates need no new copy. If the runs stop, the chat page says so after 3 minutes (`Es wird nicht mehr erinnert`). Commands, with `L=~/.claude/software-factory/bin/alerts_launcher.py`:

- `python3 $L --list` shows what is open, `python3 $L --dismiss <project>` ends the reminders of what is open there now, `python3 $L --test-phone` sends "Test" and prints `ok` or the reason.

**Pushover.** Create an account and an application on pushover.net (Pushover sees the name of the application, so choose a neutral one) and install the app on the phone. Create a key with `openssl rand -hex 32` and enter it in the app for encryption. Store the three values in the keychain; each command asks for its value, so nothing lands in the shell history:

```bash
security add-generic-password -U -s software-factory.pushover -a token -w
security add-generic-password -U -s software-factory.pushover -a user -w
security add-generic-password -U -s software-factory.pushover -a key -w
```

- Pushover sees when and how often a message comes, not its title or text. If a message cannot be encrypted, it is not sent.
- Without a network the Mac goes on and the phone message follows. If Pushover rejects a message (wrong key, quota), the Mac says so once (`Handy-Meldung geht nicht (<reason>)`) and it is tried again every hour. If the answer of Pushover is lost, the message may have arrived, so the next try comes after 15 minutes.
- Stored in `~/.claude/software-factory/state/chat-remind.json`: session ids, times and Pushover receipts, no project names and no text.
- Limits: while the Mac sleeps, nothing new is sent. A running Software-Factory-Watcher deletes state files after 24 hours, open questions too, and still reports questions itself.
- Way back: `"mac_repeat": false, "phone": false` (a message still ringing on the phone is ended by the next run). To remove the service afterwards: `launchctl bootout gui/$(id -u)/software-factory.alerts`, then delete `~/Library/LaunchAgents/software-factory.alerts.plist`. Optional cleanup: `~/.claude/software-factory/bin/alerts_launcher.py`, the log `~/.claude/software-factory/state/alerts-launchd.log` and the keychain entries (`security delete-generic-password -s software-factory.pushover -a <token|user|key>`).

## Software-Factory-Watcher

A small tray app (folder `watcher/`) that shows what needs you across your servers, without a chat window. Its window (1000 &times; 760, resizable) has five tabs: Bei dir (open questions, tasks, notices, reviews, approvals and local steps that wait for you; high priority first, then oldest), L&auml;uft (strands that work), Fertig (finished), Info (events, notes and tomorrow lines) and Termine. Every entry is a card with its type, its project and, where known, its strand; every input field is labelled. Chips above the cards filter all tabs by project. Each time the window opens it shows Bei dir; a window already in front keeps its tab. It also shows your due [reminders](#reminders) and, per server, the age of the data. When something new needs you, one notification appears. Since stage 2 the window can also act (see [Handeln](#handeln)); it never starts a strand, runs a tag or push, or changes code.

Requirements: Python 3.10 or newer as `python3` (override with `SF_WATCHER_PYTHON`). An app started from Finder or at login gets only a bare `PATH`, so the app adds `/opt/homebrew/bin` and `/usr/local/bin` in front; if your Python lives elsewhere, set `SF_WATCHER_PYTHON` to its full path. You also need ssh access to the server as for `scripts/local-watch.sh` (key login, no password prompt).

Settings, a section `watcher` in `~/.claude/software-factory.json` (all keys optional except the lists you want to watch):

```json
{
  "watcher": {
    "interval_seconds": 120,
    "ssh": "ssh",
    "ssh_timeout_seconds": 90,
    "person": "human",
    "servers": [{"name": "<server-name>", "target": "<ssh-host>", "remote": "sf-status"}],
    "projects": [{"name": "<project>", "server": "<server-name>", "clone": "<path-to-clone>"}]
  }
}
```

- `interval_seconds` (default 120): how often the servers are asked; `ssh` (default `ssh`) and `ssh_timeout_seconds` (default 90) set the ssh command and its timeout per call.
- `person` (`watcher.person`, default `human`): the name written into an approval you grant (`yes (<person>, <date>, watcher)`); letters, spaces, dots and hyphens, at most 40 characters.
- `servers`: `name` is your label, `target` the ssh host, `remote` the `sf-status` command on the server (default `sf-status`).
- `projects`: `name` as on the server, `server` the label from `servers`, `clone` the local clone; it maps local chats to the project. Local steps come with stage 3; until then a local item has no button. Invalid entries are dropped and reported in the app.

Build and start (Node.js 22 or newer):

```text
cd watcher && npm ci && npm run dist
```

The app is not signed. On macOS open it the first time with a right click, then Open, or remove the quarantine flag: `xattr -dr com.apple.quarantine "<path>/Software-Factory-Watcher.app"`. The tray menu has "Beim Anmelden starten" for autostart.

- The server needs a Factory version with `sf-status watch data` (see [the server setup](docs/05-server-setup.md#watching-what-needs-you)). An older server still answers with `sf-status attention`: the watcher then shows only what waits for you, and the server line says "ohne laufende Str&auml;nge (sf-status zu alt)".
- Server line: "Stand vor N min" (age of the data), with "veraltet" when it is too old; "nicht erreichbar: &lt;error&gt;" when the call failed; "nicht erreichbar: &lt;error&gt; &ndash; Stand vor N min veraltet" when an earlier good state is still shown. Stale data stays visible with its age.
- Acceptance is done on macOS only. Windows and Linux are built and tested in CI on every pull request but not checked by hand.
- Without the app: `PYTHONPATH=scripts python3 -m sf_status watch show` prints the same state as text (it never marks anything as seen); `watch snapshot` prints it as JSON.
- Way back: quit the app, untick "Beim Anmelden starten", delete the app, delete `~/.claude/software-factory/watcher/`. Optionally remove the `watcher` section from the settings.

### Handeln

Each item can carry buttons. Every button opens a confirmation dialog first (made by the app's main process, not by the page); only "Senden" sends anything (the answer dialog names the project and the question and shows your text as it is sent), and "Abbrechen" sends nothing.

- Antworten: answers an open question with your text (at most 3000 bytes of UTF-8). The text reaches the server as one literal argument, so quotes, `$(...)`, umlauts and a leading `-` are harmless. `Empfehlung &uuml;bernehmen` sends the question's recommendation as the answer right away.
- Freigeben and Zug aussetzen: for a release-train question (`train-<date>`). Freigeben approves one of the offered versions; Zug aussetzen answers `Train suspended`, which skips the train. These buttons need a server with this version; an older server shows the hint "Zugfreigabe im Watcher braucht ein aktuelles sf-status auf dem Server" instead.
- Erledigt: marks a task as done.
- Bilder laden, Abgenommen, Anmerkungen senden: for an image review (see [the server setup](docs/05-server-setup.md#image-review)). Bilder laden fetches the images read only; remarks per image and in general go to the strand word for word; Abgenommen accepts the round and wakes the supervisor.
- Freigeben and Ablehnen (with a reason) on an approval of a wave-plan row: a grant writes `yes (<person>, <date>, watcher)` into the plan and commits it locally on the server.
- A note to the supervisor (free text) from the project head.
- Every one of these sends `--source watcher`; update the server before the Watcher. The window also shows the note, quota and tomorrow lines, cost against budget, the strand facts, task priority and `Link &ouml;ffnen` (https only), and the group `Info` (ignored actions, nudges and info notices).
- Wegklicken: dismisses a notice (approval, decision or warning).

After a successful send the item reads "gesendet, wartet auf Server" and disappears with the server's next run (the server's cron run, every three minutes). Until then it has no buttons; after an hour without confirmation the mark expires. If the server refuses (for example because you answered in a terminal in the meantime) or cannot be reached, the error appears at the item, nothing is marked as sent and the button works again. Only one action runs at a time.

Tag and push commands in a task or recommendation (lines starting with `git tag` or `git push`, without any of `; & | $ ` < > ( )`, without a line break and not cut off with `...`) are only shown with a "Kopieren" button that puts exactly that line on the clipboard. The watcher never runs them, and never pushes, tags, starts Claude or approves a permission prompt.

Without the app, the same action runs on the command line (one ssh attempt, the value of `--value-stdin` read from stdin as UTF-8; prints `{"ok": ..., "message": ...}`):

```text
PYTHONPATH=scripts python3 -m sf_status watch act --key "<key from watch snapshot>" --action answer --value-stdin
```

`--action` is one of `answer`, `approve`, `suspend`, `done`, `dismiss`; `answer` and `approve` take `--value TEXT` or `--value-stdin`, the others take no value. Accepted actions are remembered in `~/.claude/software-factory/watcher/pending.json`.

## Phone page

An optional page for the phone (a private Claude artifact with a German UI) shows strands, questions, tasks, notices, image reviews and approvals of a server and takes your answers. It is off until `page.slug` is set in `~/.claude/software-factory.json`. Create it with `sf-status page init`, write the printed slug into the `page` section and, on a server whose page already holds answers, run `sf-status page baseline` once before the first `run`. After an update of the Factory, `sf-status page update` brings a new page template onto the existing page. Answers become ordinary events (`source: page`); the first decision wins, as in the terminal and the Watcher. Setup, settings, schema, security and cost: [the server setup](docs/05-server-setup.md#phone-page).

### Strand view (optional)

With `"strand_view": {"enabled": true}` in `~/.claude/software-factory.json`, launched strands record what they do (hook `strand_watch.py`, status line `sf-status statusline`; numbers and tool names only, no content). `sf-status maschinen` prints memory, load, strands and helper agents per server; the phone page shows the same with a trace per strand. The hook also reports aborts (rate limit, billing, server error) as notices and holds back a `done` strand whose report file or push is missing. Switch it off with `enabled: false`. Setup, files and way back: [the server setup](docs/05-server-setup.md#strand-view).

## Documentation

The `docs/` folder explains where the method comes from and how to apply it:

1. [Development in seven stages](docs/01-development-in-seven-stages.md)
2. [Lessons learned](docs/02-lessons-learned.md)
3. [The working method](docs/03-working-method.md)
4. [Transferring the method](docs/04-transferring-the-method.md)
5. [Server setup](docs/05-server-setup.md)

## Development

Requirements: Python 3.10 or newer; the hooks use only the standard library.

```text
uvx --python 3.10 pytest -q
claude plugin test plugins/kontextlast          # mod tests; pytest runs them too where claude is installed
claude plugin test plugins/termine
git config core.hooksPath scripts/git-hooks   # maintainers only: pre-push secret scan
```

The pre-push hook is meant for maintainers: it needs `gitleaks` and a private blocklist (`.blocklist` or `SF_BLOCKLIST_FILE`). The blocklist is a maintainer-only list of terms (for example internal names) that must never be published; the pre-push hook and a CI job check the working tree and history against it. Contributors and forks can skip it; CI scans every pull request for secrets, and runs the blocklist check for maintainer pushes and branches of this repository (it is skipped on fork pull requests, where the list is not available).

## License

Code: MIT, see `LICENSE`. Documentation in `docs/`: CC BY 4.0, see `LICENSE-docs`.

The skill in `skills/frontend-design/` is taken over unchanged from the `frontend-design` plugin (version 1.1.1) by Anthropic in `anthropics/claude-plugins-official` and stays under the Apache License 2.0, see `skills/frontend-design/LICENSE.txt`.

Author: FLK Consulting UG.
