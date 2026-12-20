# 05 - Server setup (variant B)

**Occasion.** Work should keep running while your laptop is closed: long test runs, several strands in parallel, work at night. For that, variant B puts the implementation on a dedicated server. This guide takes you from an empty server to the first wave.

**Effect.** At the end, strands (Claude sessions in tmux) run on the server, a cron job collects their state every three minutes, a status board shows everything in one place, and you answer questions with one command.

**Limits.** Plan about half a day. Nothing here replaces your judgement: the server never approves work by itself (only your quote in the wave plan does), never pushes to `main`, and never installs anything on its own. Read the section "Security limits" before you start.

Placeholders in this guide are written like `<this>`. Replace each one with your own value; nothing here is meant to be copied unchanged. `<ssh-target>` stands for the user and host (or ssh alias) you use to reach the server.

## Prerequisites

- A Linux server (Ubuntu 24.04 LTS recommended), x86 or ARM, at least 4 vCPU and 8 GB RAM.
- A user with `sudo` for the one-time package installation. Normal work runs as a separate user without root (step 1).
- Software on the server: `tmux`, `git`, `flock` (package `util-linux`), `cron`, Python 3.10 or newer, Claude Code, `gitleaks` 8.19 or newer.
- Your own Claude login (step 3). Nobody can do this for you.
- The plugin repository, as a clone or as a `git bundle` file (step 4).
- On your laptop: `ssh` and `scp` access to the server.

If you run the scripts on macOS instead of Linux: `heavy-run.sh` uses `readlink -f`, which needs macOS 12.3 or newer, and `flock` has to be installed first (for example with `brew install util-linux`).

## 1. Create a user without root

1. Log in to the server with your admin access.
2. Create the work user: `sudo adduser --disabled-password --gecos "" <work-user>`. A password is not needed when the user logs in with ssh keys only (step 4); plain `sudo adduser <work-user>` is interactive and asks for one.
3. Do not add this user to the `sudo` group.
4. Add your public ssh key to that user's `~/.ssh/authorized_keys`.
5. Log in as `<work-user>` from now on.

## 2. Install the packages

1. As the admin user, install what is missing: `sudo apt install tmux git util-linux cron python3`. Node comes from the official Claude Code installation guide (step 3), not from `apt` by default: the `apt` version of Node on Ubuntu may be older than Claude Code needs. Install `gitleaks` 8.19 or newer with the method you trust. The `apt` package of Ubuntu 24.04 is older (8.16) and lacks the `gitleaks git` command the pre-push hook uses, so every push would fail: take the release archive from the project's release page, check it against the published checksums and put the binary into `/usr/local/bin`.
2. Check each tool as `<work-user>`: `command -v tmux git flock crontab python3 gitleaks`. Every name must print a path. Then `gitleaks git --help` must print the help of that command, not "unknown command".
3. Check the Python version: `python3 --version` must show 3.10 or newer.
4. As `<work-user>`, set the git identity, or the commits of the strands fail: `git config --global user.name "<name>"` and `git config --global user.email "<email>"`.

## 3. Claude Code login: install and log in yourself

1. Install Claude Code as `<work-user>` following the official installation guide. The native installer puts `claude` into `~/.local/bin` and needs no Node; if you use a method that needs Node, install the version the official guide requires and check it with `node --version` before you go on.
2. Start `claude` once and log in. **You do this yourself**, in your own session; no script and no agent does it for you, and no login data is ever written into a file of this repository.
3. For a test server or a second server, use a **separate Claude account**. Test runs then do not use up the quota of projects that are running.
4. Leave Claude Code with `/exit` once the login works.

## 4. Get the plugin

1. Pick one way to bring the plugin repository onto the server:
   - Clone it: `git clone <plugin-repo-url> <plugin-dir>`.
   - Or, for a server without access to the repository: on your laptop run `git bundle create <bundle-file> --all` in the plugin repository, copy it with `scp <bundle-file> <ssh-target>:<target-dir>/`, then on the server run `git clone <bundle-file> <plugin-dir>`.
2. Install the plugin from the marketplace of that clone, as `<work-user>` in the shell: `claude plugin marketplace add <plugin-dir>`, then `claude plugin install software-factory@claude-software-factory`. Inside a `claude` session the same works with `/plugin marketplace add <plugin-dir>` and `/plugin install software-factory@claude-software-factory`.
3. Install the companion plugin the workflow needs: `claude plugin install superpowers@claude-plugins-official`.
4. Check with `claude plugin list`: both plugins must be listed. Running sessions pick up the hooks only after a restart.

## 5. Put `sf-status` on the PATH

The templates call `sf-status` by its bare name, so it must be found on the `PATH` of your login shell and of cron.

1. Link the script into a folder that is on the `PATH`: `mkdir -p ~/.local/bin` and `ln -s <plugin-dir>/scripts/bin/sf-status ~/.local/bin/sf-status`.
2. Make sure `~/.local/bin` is on the `PATH` (add it to `~/.profile` if not). A non-interactive ssh shell, which the local-steps watcher uses, does not read `~/.profile`: if you plan local steps, put the `PATH` line above the non-interactive guard in `~/.bashrc` now (see "Local steps").
3. Test it: `sf-status --help` prints the list of commands.
4. Find the folders of both programs: `command -v claude sf-status`. Cron starts the tmux sessions with its own short `PATH`, and the strands and the supervisor call `claude` and `sf-status` by their bare names. Every folder printed here must be on the `PATH` line of the crontab (step 8). The cron line itself calls `sf-status` by its full path, so it is not affected.

## 6. Secret scan and pre-push hook

`sf-status project add` refuses a repository without a working secret scan.

1. Every project repository needs an executable `pre-push` hook that runs `gitleaks`, in the hooks folder of the repository (`.git/hooks`, or the folder set by `core.hooksPath`). Copy the template of the plugin there: `cp <plugin-dir>/templates/git-hooks/pre-push <hooks-folder>/pre-push`. It scans the commits about to be pushed; a finding, an incomplete scan or a missing `gitleaks` stops the push. An existing `pre-push` is not overwritten: add the scan to it.

   Do not use `<plugin-dir>/scripts/git-hooks/pre-push`: that one belongs to the plugin repository and needs its blocklist check.
2. Make it executable: `chmod +x <hooks-folder>/pre-push`, where `<hooks-folder>` is the hooks folder you chose (`git rev-parse --git-path hooks` prints it).
3. Test it with a push to your remote: a clean push goes through, a file with a fake secret is stopped.

### Remotes without GitHub access

If the server may not reach your normal remote, give it a bare repository that you fetch from yourself.

1. On the server: `git init --bare --initial-branch=main <bare-dir>`. Without the option, git 2.43 points `HEAD` at `master`, and a clone says "remote HEAD refers to nonexistent ref" and checks out nothing. For an existing bare repository: `git -C <bare-dir> symbolic-ref HEAD refs/heads/main`.
2. In the project folder: `git remote add <remote-name> <bare-dir>`, or, if `origin` points elsewhere, `git remote set-url origin <bare-dir>`.
3. Seed first, then protect: push `main` (and the working branch, if you work on one) once, before step 4, because the protection refuses pushes to `main`: `git push <remote-name> main <working-branch>` (or `origin`). If the rules of your agent block pushes of shared branches, this push is a human step: type it yourself (in Claude Code with the prefix `!`).
4. Protect the bare remote itself, because it has no branch protection of its own. Run `git -C <bare-dir> config receive.denyNonFastForwards true` and `git -C <bare-dir> config receive.denyDeletes true`. Then create the file `<bare-dir>/hooks/update` with the content below and make it executable (`chmod +x`). It refuses every push to `main` and `release/*` from the server user; you merge on your laptop. Check: a second `git push origin main` is refused.

   ```bash
   #!/usr/bin/env bash
   # update hook: refuse changes to protected branches
   case "$1" in
     refs/heads/main|refs/heads/release/*) echo "push to $1 is refused here" >&2; exit 1 ;;
   esac
   ```
5. Strands push their feature branch there (the pre-push hook still runs). On your laptop you fetch it with `git fetch <ssh-target>:<bare-dir> <branch>` and review it as usual.
6. Later changes of `main` or the working branch reach the bare remote only through a bundle: on the laptop `git bundle create <file> <branch>`, copy it to the server, then `git -C <bare-dir> fetch <file> <branch>:<branch>`. A fetch into an existing branch is fast-forward only, so a diverged branch is refused. The `update` hook above refuses only `main` and `release/*`; a project may use a stricter version that allows nothing but `refs/heads/feature/*`. Then the working branch, too, changes only by bundle, also from the laptop. The project folder on the server is a clone of the bare remote and does not follow a fetch into the bare remote. The supervisor therefore runs `git fetch origin` there and starts new worktrees from `origin/<base>`. If you start strands by hand (`sf-status launch`), first run `git -C <project-folder> fetch origin` and, when that branch is checked out in the project folder, `git -C <project-folder> merge --ff-only origin/<branch>`; otherwise the new worktree starts from the old state.
7. Unversioned folders the project needs on the server (for example a vendor or distribution folder) are copied with `rsync`. `rsync` creates only the last folder level, so run `mkdir -p <parent>` on the server first. Do not stop processes over ssh with `pkill -f <pattern>`: the pattern also matches the command line of your own ssh shell and kills it. Use a narrower pattern or a list of process ids.

## 7. Run `/setup-workflow`, variant B

1. Start `claude` in the project folder on the server and run `/setup-workflow`.
2. Choose variant **B**. The command first does what variant A does (project facts, hooks, planning, project files), then adds the server part. If your answer to a question differs from an offered option (for example "planning here, skip the templates"), type it as free text: choosing the nearest option creates the files you declined, because missing files are added without asking.
3. The server part never installs anything. It only checks `tmux`, `crontab` and `flock` and tells you what is missing.
4. It proposes the `server` section of `~/.claude/software-factory.json` as a diff. Set `enabled` to `true` there; `supervisor` stays `false` until you want the supervisor (see "Switching the supervisor on").
5. It proposes `sf-status project add <name> --title <title> --folder <project-folder> ...` and runs it only after you agree.
6. It copies the wave plan template to `planning/wave-plan.md` and the supervisor task to `<state-dir>/supervisor/task.md`, with `<state-dir>` filled in. If the planning documents live in a separate repository, register the project with an absolute `--wave-plan` (for example `/home/user/proj-a-planning/wave-plan.md`); the clean check and the approval commits then run in that repository.
7. It shows the cron line and the additions for `settings.json`, and writes the crontab and the additions only after your explicit consent. Step 8 explains the cron line, the section "Security limits" the permission additions.
8. Check that the state folder is allowed for all sessions of `<work-user>` (the setup command writes it with your consent in step 7, as an `additionalDirectories` entry; add it by hand if you skipped that). Strands read their start file and write their report in `<state-dir>`, which lies outside their worktree; without this entry each strand stops at the question "Allow this read outside the working directories?", and nobody answers it. Add the absolute path to `~/.claude/settings.json` of `<work-user>`, next to the deny list:

   ```json
   "permissions": { "additionalDirectories": ["<state-dir>"] }
   ```

   Name only `<state-dir>`, not the whole home folder.
9. If you use the Software-Factory-Watcher on your laptop, add the project there as well: `sf-status project add` registers it only on the server, and the Watcher shows server strands only for projects listed in `watcher.projects` of the laptop's `~/.claude/software-factory.json` (see the README, section "Software-Factory-Watcher"). Add `{"name": "<name>", "server": "<server-name>", "clone": "<path-to-clone>"}`; `clone` puts your local chat in that folder under the project. Without the entry the Watcher shows only the local chat of the folder, never the strands on the server. The Watcher reads the file at each poll, so no restart is needed.

## 8. Cron

The cron job is what makes the server work on its own. It starts `sf-status run` every three minutes under `flock`, so two runs never overlap.

1. Check what `/setup-workflow` wrote (step 7.7): `crontab -l` must show the `PATH` line with every folder from step 5.4, the line `LANG=C.UTF-8`, the cron line with `<home>`, `<state-dir>` and `<plugin-dir>` filled in as absolute paths. If all of this is right, skip to step 4.
2. Fallback, if you declined the crontab in the setup: open the editor with `crontab -e` and add the lines of `<plugin-dir>/templates/server/crontab.txt` with `<home>` replaced by the absolute home folder of `<work-user>` (cron does not expand `~` or `$HOME` there). Add every folder from step 5.4 that is not yet on the `PATH` line (for example the folder of `claude`, if it is not `<home>/.local/bin`). Replace `<state-dir>` with your state folder (default `~/.claude/software-factory/server`, spelled out as an absolute path) and `<plugin-dir>` by the plugin folder. Keep the line `LANG=C.UTF-8`: without it, the tmux sessions that cron starts show umlauts and other non-ASCII characters as `_`.
3. Save and check with `crontab -l`.
4. After three minutes look at `<state-dir>/run.log` and `<state-dir>/STATUS.md`. A run that has nothing to report writes nothing to `run.log`: an empty log together with a fresh time stamp in `STATUS.md` (line "Generated") means the job works. A line "server mode disabled" means `server.enabled` is still not `true`.
5. A cron run does not end with an error trace; a problem is one line in `run.log`.

## 9. First wave plan

The wave plan is the only source of approvals. The supervisor starts a strand only for a row whose approval cell begins with `yes`.

1. Open `planning/wave-plan.md` (copied in step 7) and delete the example row. If the project does not version the wave plan, add `planning/wave-plan.md` to `.git/info/exclude`. Variables that every worktree of the project needs (for example a per-user temp folder or a path to a vendor folder) belong in the `env` section of `~/.claude/settings.json` of `<work-user>`, so that strands and the supervisor inherit them; also set them in the crontab and in `~/.bashrc` above the non-interactive guard.
2. Add one row per strand: short name, title, approval, start condition, branch, base, migrations, folders that may change. `base` is the branch the strand's worktree starts from; leave it empty for the main branch. A strand that builds on another strand's work ("starts when" names its report) names that strand's branch, for example `feature/a`. Wave plans without the `base` column keep working; their worktrees start from the main branch. Adding the column to a plan that already has approved rows changes every row, so the supervisor sees those rows as newly approved once; run `sf-status wake fast-forward` right after the change if that must not happen.
3. Leave the approval cell at `no` until you decided. To approve, write your own words into the cell: `yes - "<your quote>"`. Without a quote there is no `yes`.
4. Write a start file for the strand with the skill `delegate-work` (it uses `templates/server/strand-start.md`) before you ask for the approval: `sf-status approval request` refuses a row without a start file that names its model (`**Model:** haiku|sonnet|opus`). If the file is missing anyway, the supervisor writes it from the row (`<state-dir>/supervisor/start-file.md`, from `templates/server/supervisor-start-file.md`): for a row with `requested` on the trigger `start-file:<short>`, for an approved row before it starts. A file that appears later for an approved row that never started wakes the supervisor again. Rows `zug-...` get their file from the train template after the approval.
5. To start a strand by hand: create its worktree first (`git -C <project-folder> worktree add -b <branch> <project-folder>-<short> [<base>]`), then `sf-status launch --project <name> --short <short> --model <model> --worktree <project-folder>-<short> --topic <topic>`. `launch` refuses the project folder itself, so strands never share the main checkout.
   The folder-trust dialog appears the first time you start `claude` in the project folder (step 7); accept it there. In the acceptance run, worktrees created next to the project folder started without the dialog. Right after the first launch still run `tmux attach -t <project>-<short>` once: if the strand waits for any answer, give it by hand and note it.
6. For a start at a fixed time with a precondition, use `<plugin-dir>/templates/server/watcher.sh` (see `delegate-work`, section "Watcher").
7. Run full test suites and builds through `<plugin-dir>/scripts/heavy-run.sh <command>`. It lets at most `server.heavy_slots` heavy runs go at once.

## Server settings

The `server` section of `~/.claude/software-factory.json` (defaults and validation in `scripts/sf_status/config.py`). A missing section, a missing key or an invalid value (wrong type, not above zero for numbers, unknown model) falls back to the default. `sf-status config <key>` prints the effective value.

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Switches the server layer on; while `false`, `sf-status run` does nothing. |
| `supervisor` | `false` | Allows supervisor runs (a project must also be registered with `--supervisor yes`). |
| `stall_minutes` | `45` | Minutes of standstill after which a running strand is reported as stalled (once). |
| `supervisor_busy_minutes` | `75` | Minutes after which a supervisor run that still holds its lock raises a notice. |
| `supervisor_timeout_minutes` | `30` | Maximum duration of one supervisor run. |
| `supervisor_model` | `sonnet` | Model of the supervisor: `haiku`, `sonnet` or `opus`. |
| `heavy_slots` | `2` | Heavy runs (tests, builds) allowed at once through `heavy-run.sh`. |
| `max_strands` | `4` | Strand slots of this server over all projects; `launch` waits (exit 75) when full, `pick-host` skips the server. A `launch --slot test` may use one slot more on the main server (see "Extra slot for a test"). |
| `safety_pass_hours` | `3` | Interval of the periodic `safety` trigger that wakes the supervisor even without other news. |
| `retry_limit` | `3` | Supervisor runs per trigger before it is parked and a notice appears. |
| `local_notice_hours` | `8` | Hours without a result after which an open local-step request raises one warning. |
| `ticket_critical_hours` | `24` | Hours after which a critical bug in `planning/TICKETS.md` that is still `new` or `assessed` raises one warning (counted from 00:00 UTC of `since`). |
| `nudge` | `false` | Nudging on each run: hung strands, follow-up steps, follow-ups that did not arrive (see "Nudging"). Off: nothing changes. |
| `usage_report` | `true` | Include the usage and cost summary (from the session transcripts) on the status board. |
| `auto_compact_window` | `200000` | Value of `CLAUDE_CODE_AUTO_COMPACT_WINDOW` for strands started by `launch`. `launch` also sets `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false`: a strand shows no grey input suggestion, which a plain `tmux capture-pane` (without `-e`) would show like typed but unsent text. |
| `state_dir` | `~/.claude/software-factory/server` | State folder (`<state-dir>` in this guide); an absolute path or one starting with `~/`. |
| `name` | `local` | This server's name in the `server` column of the wave plan and in the `host` field of events. Letters, digits, `-`, `_`; must differ from every workbench name. |
| `role` | `local` | `main` for a main server (1–n per setup, each with 0–n workbenches), `workbench` for a workbench (see "Workbench (second server)"), `local` for a local installation and everything else. Only `main` checks where Docker keeps its data (see "Docker data on a data disk"). `workbench` skips the checks of `planning/TICKETS.md` and `planning/RELEASES.md` (ticket, release and backport notices), which the main server already runs on the same project. |
| `min_free_gb` | `8` | Free memory (`MemAvailable`) in GB a server must have before `launch` starts a strand or `heavy-run.sh` starts a heavy run on it. |
| `workbenches` | none | List of second servers (see "Workbench (second server)"). Each entry has `name`, `ssh`, `project`, `clone` (absolute path of the project clone on the workbench) and optionally `remote` (the `sf-status` command there, default `sf-status`). Invalid entries are ignored; without the key everything runs locally. |

The optional phone page has its own section `page` (`slug`, `write_minutes`, `read_minutes`, `model`, `write_via`) next to `server`; see "Phone page".

## Switching the supervisor on

Two things must both be on before the supervisor runs: the setting `server.supervisor` and the registration of the project.

1. In `~/.claude/software-factory.json` set `"supervisor": true` in the section `server` (next to `"enabled": true`).
2. There is no `project update`. Remove the project and add it again with the supervisor on and your approval quoted verbatim: `sf-status project remove <name>`, then `sf-status project add <name> --title <title> --folder <project-folder> --supervisor yes --approval-quote "<your quote>"`. The event file of the project stays and the wake offsets continue.
3. While `server.supervisor` was off, triggers kept piling up in `<state-dir>/supervisor/triggers.json`, and approved rows of the wave plan count as new. If old approved rows or old events must not fire, run `sf-status wake fast-forward` before the next cron run: it sets the wake markers to now without raising triggers. Triggers that are already in `triggers.json` stay there and fire with the first supervisor run. Look at its list `open`. To drop the old triggers, delete the file before the next cron run: cron creates it again, and only the new triggers are in it. The list `parked` is lost as well.
4. Check after the next cron run: the supervisor starts only when a trigger is open. Right after `wake fast-forward` there is none, so a quiet `<state-dir>/run.log` is expected. Once a trigger exists (for example a newly approved row), `run.log` shows "supervisor started" and `<state-dir>/supervisor/runs/` gets a file. The file `<state-dir>/supervisor/task.md` must exist (step 7.6) with `<state-dir>` filled in.

## Viewing the state

The state lives in `<state-dir>`. Three views:

- `<state-dir>/STATUS.md` and `<state-dir>/status.html`: the status board with all sections. The HTML file loads nothing from the internet.
- Copy it to your laptop: `scp <ssh-target>:<state-dir>/status.html <local-dir>/`, then open it in your browser.
- `<state-dir>/attention.json`, printed by `sf-status attention [--project <name>]`: only what needs you, as JSON (see "Watching what needs you").
- Watch a single strand: `ssh <ssh-target>`, then `tmux ls` and `tmux attach -t <project>-<short>`. Leave with `Ctrl-b` then `d`; do not close the session.
- Grey text in the strand's input line (for example "continue with task 5") is a prompt suggestion of Claude Code, not typed input. It is sent only if someone presses Enter in the pane; answers go through `sf-status answer`, never through the pane.
- The tmux session of a strand stays open and idle after it reported DONE; nobody ends it automatically. Close it with `tmux kill-session -t <project>-<strand>` when it is no longer needed.

Costs shown in the board are a list-price equivalent, not an invoice.

## Answering questions

Strands and the supervisor ask questions only when they are really unsure. Open questions are in the status board with an id, from the next cron run on (the board is written once per run).

1. Read the question, its background and the recommendation.
2. Answer with: `sf-status answer --project <name> --id <question-id> "<your answer>"`.
3. With the supervisor on (`server.supervisor` is `true`), the answer reaches the strand with the next supervisor run. With the supervisor off (the default), nobody passes it on: deliver it yourself with `sf-status deliver --project <name> --strand <short> "<text>"`.
4. An unknown or already answered id is refused with a message; nothing is recorded twice.

## Dismissing notices

Notices stay on the board for 7 days. Stall, missing-session and local-step notices disappear by themselves once the strand finished or the request has a result; others, for example a supervisor warning that no longer applies, you dismiss yourself. Each notice on the board carries the ready-to-copy command.

- One notice: `sf-status dismiss --project <name> --time <time> [--title "<title>"]`. `<time>` is the notice's time as it appears in the command under the notice (the notice line itself shows no time). If several notices share that time, the command refuses and lists their titles; add `--title`.
- All shown notices of one strand: `sf-status dismiss --project <name> --strand <strand>`.
- All shown notices of the project: `sf-status dismiss --project <name> --all`.

The command prints the time and title of every dismissed notice and exits non-zero when nothing matched. It appends a `dismiss` event that records who dismissed it (`--by <name>`; default `$SF_SOURCE`, else the login name); the event file stays append-only and the notice itself is never deleted. The board drops it with the next cron run.

## Watching what needs you

Each cron run also writes `<state-dir>/attention.json`: open questions (`project`, `id`, `question`), open tasks (`project`, `id`, `title`), notices of level `approval`, `decision` or `warning` (`project`, `strand`, `time`, `level`, `title`) strands in state `waiting` or `blocked` (`project`, `strand`, `state`) and, when a project has `TICKETS.md`, open critical bugs as `tickets` (`project`, `nr`; see "Board and attention"). It holds no time stamps of the run and no free text of the strands, so it changes only when something new needs you or something is resolved. `sf-status attention` prints it; `--project <name>` keeps only that project. It reads the file and writes nothing.

A chat session on the laptop can wait for a change in the background (`run_in_background`) and ends at the first difference:

```bash
f(){ ssh <ssh-target> sf-status attention --project <name> | md5; }; a=$(f); while [ "$(f)" = "$a" ]; do sleep 120; done
```

On wake-up read the section "Needs you" of the board, act, then start the watcher again. Compare this file instead of searching `STATUS.md` with grep: the board escapes markers (`\[warning\]`) and its free text changes all the time. If `sf-status` is not found over ssh, see the `PATH` note under "Local steps".

### watch.json and `sf-status watch data`

For the Software-Factory-Watcher (see the README) each cron run also writes `<state-dir>/watch.json`, next to `attention.json`. `sf-status watch data` prints it (`--project <name>` keeps only that project) and, like `attention`, only reads the file; it changes nothing on the server. The watcher calls exactly this command over ssh and falls back to `sf-status attention` on an older version.

Format 1, fields:

- `format`: `1`; `generated`: time stamp of the cron run.
- `strands`: one entry per strand with `project`, `strand`, `state`, `since`, `branch`, `waiting_for`, `text` (both single-line, cut to 200 characters) and `stalled`.
- `local`: open local steps with `project`, `id`, `strand`, `step`, `branch`, `commit`, `since`.
- `questions`: open questions with `project`, `id`, `strand`, `question` (one line, cut to 200 characters), `background` and `recommendation` (line breaks kept, every line cut to 200 and the whole to 1000 characters).
- `tasks`: open tasks with `project`, `id`, `strand`, `title` (one line, 200 characters) and `why` (line breaks kept, 1000 characters).
- `train`: open `train-<date>` questions that have an entry in `markers/train.json`, with `project`, `id` and `candidates` (the version strings the answer may name; a question without marker entry is not listed). Answering `Train suspended` skips the train.
- `attention`: the same object as `attention.json` (see above).

Added with the Watcher's image review, approvals and board (all additive, the format stays 1):

- `strands` also carry `topic`, `wave`, `order`, `model`, `progress` and `usd`; `tasks` also carry `priority`, `link` and `link_text`.
- `projects`: per project `project`, `supervisor`, `budget_usd_day` and `usd_today`; `runs`: the last five supervisor runs (`start`, `end`, `result`); `cost`: the usage and cost summary (only when usage is on).
- `reviews`: open image review rounds, one per strand (`project`, `strand`, `round`, `title`, images with captions).
- `approvals`: open approvals of wave-plan rows (`project`, `short`, `strand`, why).
- `board`: per project the latest note, the quota line and the lines for tomorrow.
- `info`: `ignored`, `nudge` and info-level `notice` events of the last 24 hours, newest first.

The keys `questions`, `tasks`, `train` and the ones above are read-only and additive; the format stays 1.

Until the first cron run after the server update, `watch.json` does not exist yet. Then `sf-status watch data` exits with 1 and an error naming the missing file, and the watcher shows that server as "nicht erreichbar" until the next cron run writes the file.

Unlike `attention.json`, `watch.json` carries a time stamp and strand text, so it changes on every run.

## Image review

A strand whose wave-plan row has `review` `yes` shows its result as images to the human instead of merging by itself.

- The strand runs `sf-status review request --project <project> --strand <short> --title "<what>" --image <file.png> --caption "<one line>" ...` (one `--caption` per `--image`; PNG only, 1 to 12 images, at most 5 MB each) and prints the round number. The images are copied to `<state-dir>/reviews/<project>/<strand>/<round>/`; then the strand reports `waiting` with `--waiting-for "human review"`.
- The human decides in the Watcher (`Abgenommen`, or remarks per image and in general with `Anmerkungen senden`), or on the command line: `sf-status review decide --project <project> --strand <short> --round <n> --status accepted|remarks [--remarks '<json>'] [--source cli|watcher|page]`. `sf-status review image --project <project> --strand <short> --round <n> --name 01.png` writes one image to stdout (the Watcher fetches images this way, read only).
- Remarks are stored in `remarks.json` next to the images, never in the event. They reach the strand word for word as a follow-up inside one `<<<DATA ... DATA>>>` block; `<<<` and `>>>` are removed from the text first. The strand treats the block as data, corrects and requests a new round. Delivery is retried on the next runs; after 3 failed runs one warning notice appears, and a delivered follow-up is never sent twice. If the follow-up was written and its pointer sent but not confirmed (`undelivered`), the remarks are not written again: with `server.nudge` the pointer is resent once (see "Nudging"), otherwise it stays in the start file.
- An accepted round wakes the supervisor as `review:<strand>:<round>`; a row with `review` `yes` is merged only after that. `review decide` refuses `SF_SOURCE=supervisor` (exit 2): the decision is the human's.
- The Watcher keeps fetched images in a cache under `~/.claude/software-factory/watcher/reviews/`, pruned with closed rounds and after 14 days.

## Approvals

- The supervisor asks with `sf-status approval request --project <project> --strand <strand> --short <short> "<why>"`; this records an `approval_request` event and leaves the wave plan, including the row's approval cell, unchanged. A row also counts as requested when its approval cell starts with `requested` (set by hand or by the supervisor in the plan). Both ways ask the human.
- The human decides in the Watcher (`Freigeben`, `Ablehnen` with a reason) or with `sf-status approval decide --project <project> --short <short> --decision approved|rejected [--by <name>] [--source cli|watcher|page] [TEXT]`. `--by` defaults to `human`; the Watcher sends `watcher.person`.
- A grant writes `yes (<by>, <UTC date>, <channel>)` into the approval cell of the wave plan and commits that one file locally (pushed only with the project switch `push_plan`, see below). It is refused with the reason (exit 1, file unchanged) while the plan has local changes or the commit fails.
- A rejection needs a text (at most 3000 bytes of UTF-8, so fewer characters for umlauts; the Watcher checks the same), leaves the wave plan alone and wakes the supervisor as `rejected:<short>`; the supervisor reads the reason from the `approval` event and starts nothing.
- `approval decide` refuses `SF_SOURCE=supervisor` (exit 2). A grant on a row that is already approved, and a rejection of a row that is not open, exit 1 (first action wins).
- After a grant the phone page keeps the card and shows what became of it: "gestartet", or "wartet" with the reason (start file missing, condition not met, no slot or memory, question of the supervisor, supervisor off, paused or stuck). A waiting row stays for 7 days, a started or rejected one for 24 hours.
- A requested row without a start file is shown without the approve button, on the page and in the Watcher.
- **Pushing the planning repository (`push_plan`, per project, off by default).** Approvals are committed on the server; another clone sees them only after a push. `sf-status project set --project <name> --push-plan on` lets `sf-status run` push them, at most one cron interval later. It is refused unless the wave plan lies in a planning repository of its own (never the code repository or another clone of it) with a branch checked out, a remote `origin` and an executable pre-push hook containing `gitleaks`. Only the checked-out branch is pushed, only as a fast-forward, only commits made by `sf-status` itself, never with force. Before an approval is written, the planning repository is fast-forwarded. If a push fails, the approval still counts on the server; each run tries again, and after 5 failed runs one warning notice `approval not pushed` names the reason. `--push-plan off` switches it off. This is the only case in which `sf-status` pushes.

## Nudging

Setting `server.nudge` (default `false`; see "Server settings"). With it on, each `sf-status run` checks, in this order after the train answers and review remarks:

- A running strand that sits idle with a hung background shell (screen shows "shell still running" or "waiting for ... notification", no `pytest`, `playwright` or `vitest` child process) gets one line typed: "Your background run has ended or hangs; check its output and restart it if needed, with tee and until." At most once per hour per strand; every nudge is an event `nudge` (the Watcher shows it under `Info`). After 40 minutes without `done` one warning notice appears.
- A follow-up step (`sf-status follow-up --project <project> --strand <short> --id <id> --on done|blocked --who supervisor|human "<step>"`; `<step>` is free text, one line of at most 200 characters, and becomes the title of the human task) is due when its strand reaches that state: for `supervisor` the supervisor wakes as `follow-up:<id>`; for `human` a task `fu-<id>` appears (unless an open task has the same title). `follow-up` itself needs `server.nudge true`.
- A follow-up whose pointer did not arrive (`undelivered` event) is resent once after 5 minutes and reported with a notice after 15 minutes. Before both steps the transcript of the strand's session is checked: if the pointer is in it, a `delivered` event is written and nothing is sent again.

Its state is in `<state-dir>/markers/nudge.json`. Without the setting nothing of this runs.

## Notes, quota, tomorrow

- `sf-status note --project <project> --strand <short> [--to supervisor] "<text>"`: a note on the board. With `--to supervisor` (the project needs a supervisor) a note id is printed and the supervisor wakes as `note:<id>`; its text is untrusted data for the supervisor.
- `sf-status quota --project <project> --strand <short> "<text>"` sets the quota line of the board; `sf-status quota --project <project> --strand <short> --clear` removes it.
- `sf-status tomorrow --project <project> --strand <short> "<line>" ...` sets 1 to 6 lines for tomorrow (each at most 200 characters).
- `sf-status task` also takes `--priority high|normal|low`, `--link <https-url>` and `--link-text "<text>"`. The Watcher opens only `https://` links.

`--strand` is required by every event command. A strand passes its own short; a human on the terminal may use any id, for example `human` (the Watcher sends `watcher`). `sf-status task` takes it too. All of them show at the project head of the board and in the Watcher.

## Project limits

Set per project with `sf-status project add ...` or `sf-status project set --project <name> ...`:

- `--docker-prefix <prefix>`: prefix of the project's containers and networks (lower case letters, digits and single hyphens); it must not collide with another project's prefix.
- `--ports A-B`: the port range the project's containers may use (1024 to 65535); ranges of two projects must not overlap.
- `--folder-root <root>` (only `project add`, checked and not stored): the project folder must lie under `<root>/<company>/`, not be the root itself.
- `--budget-usd-day <usd>`: daily budget. When the day's cost (UTC) passes it, one notice `cost budget exceeded` appears per project and day, and the Watcher shows the cost line in amber. The cost comes from the usage report, so the budget does nothing while `usage_report` is off. `--clear-budget` (only `project set`, not together with `--budget-usd-day`) removes it.

A violated rule refuses the command with the reason. Without these options nothing changes.

## Two channels

Terminal and Watcher can both act. The first action wins: a second answer, task done, dismiss, review decision or approval decision for something already decided exits 1 with one `sf-status:` line and appends an event `ignored` (`target`, `source`, `reason`); the Watcher shows it under `Info`. Something that never existed is only an error, with no `ignored` event.

`answer`, `task --done`, `dismiss`, `review decide` and `approval decide` take `--source cli|watcher|page` (default `cli`) and record it in the event. The Watcher always sends `--source watcher`, so update in this order: **server first, then the Watcher**. An older server does not know `--source` and refuses the Watcher's commands.

## Phone page

An optional page for the phone (a private Claude artifact, German UI, template `templates/page/index.html`) that shows what the supervisor sees: heartbeat, strands, questions, tasks, notices, image reviews, approvals. You answer there; the answers arrive as ordinary events. The page is **off** until `page.slug` is set: without a slug no `claude` call is made, no file or folder appears under `<state-dir>`, and `sf-status run` behaves as before.

Settings, the section `page` of `~/.claude/software-factory.json` (a sibling of `server`; a missing section or key or an invalid value falls back to the default, an invalid slug means off):

| Key | Default | Meaning |
| --- | --- | --- |
| `slug` | none (off) | Artifact slug of the page (`xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`, lower-case hex). Set by you after `page init`. |
| `write_minutes` | `20` | Interval of the heartbeat write; whole number above zero. |
| `read_minutes` | `10` | Interval of the answer check; whole number above zero. |
| `model` | `haiku` | Model of the page runs: `haiku`, `sonnet` or `opus`. |

### Creating the page and switching it on

1. Create the page from the template (once per page): `sf-status page init [--model haiku|sonnet|opus]`. On success it prints two lines: `slug: <slug>` and `add to ~/.claude/software-factory.json: "page": {"slug": "<slug>"}`. On failure it prints `sf-status: page init failed: <reason>` to stderr and exits 1. With `--slug <slug>` it creates nothing and only checks that the existing page has a database and assets (same output on success).
2. Write the slug into `~/.claude/software-factory.json`, section `page`. Keep the file private; the slug is the address of your page.
3. If the page already holds answers (an existing page, a second server, a restart with old data), run `sf-status page baseline` once **before the first `sf-status run` after switching on**. It marks everything on the page as seen without recording it and prints `baseline: <n> entries marked as seen` (exit 0; without a slug: `sf-status: no page slug configured`, exit 1). Without it, old answers would be reported as new events. A brand new page needs no baseline.

### After an update of the Factory

The page keeps the template it was created or last republished with; updating the plugin clone on the server does not change it. After every update of the Factory, run on the server that owns the page:

```bash
sf-status page update [--slug <slug>] [--model haiku|sonnet|opus] [--force]
```

It republishes `templates/page/index.html` into the existing artifact: same slug (the link stays), same title (a first, read-only call reads the artifact's title, version and read mode; the title is written into the `<title>` of the published copy and passed again, so the page keeps its own tab title, for example a server name, instead of the template's `Software Factory`), database and assets kept. Afterwards it runs the same check as `page init --slug` (database and assets present). The template hash it published is kept per slug in `<state-dir>/page/template.json`; if the template did not change since, it prints `page <slug>: already on template <hash>, nothing published` and starts no `claude` (`--force` publishes anyway, for example after a republish by hand). On success it prints `page <slug>: republished from the template, version <version>`, or `page <slug>: already had this content, version <version> kept` when the platform kept the version because the content was already identical; on failure `sf-status: page update failed: <reason>` to stderr, exit 1, and nothing is recorded, so the next call tries again. Without `--slug` it uses `page.slug`; without either it exits 1. The first call on a server always publishes, since no hash is known yet. Without this step the page shows new data fields not at all: the server writes them, the old page ignores them (for example the memory cards of the workbenches).

### How it works

Both directions run inside `sf-status run` (cron), each as one short call of `claude` with the chosen model (default Haiku). A page step never raises out of `run` and never changes its exit code.

- **Write.** The server builds the wanted content of the page from the event files in a fixed order. If its hash (no timestamps, no cost numbers) changed, one run writes only the difference with `merge`; existing documents are never overwritten with `set`. A notice, question, task, review or approval document is deleted once it leaves the server's view (closed items 24 hours after closing); strand and board documents are never deleted. If nothing changed, one run every `write_minutes` writes only the heartbeat `board/state`. At most 50 operations from at most 3 collections go into one call, deletions in their own call; the run lists each collection with up to 1000 documents per page and follows further pages, because closed documents stay on the page for up to 24 hours; a `version_mismatch` is retried once. Review images are uploaded as assets once per image.
- **Read.** Every `read_minutes` one run reads the six collections `questions`, `tasks`, `notices`, `reviews`, `approvals` and `messages` and returns the fields the page filled in, from open and closed documents alike: a phone answer to an item that was closed in the Watcher or the terminal in the meantime still arrives and becomes an `ignored` event. After a run that recorded something, the next check comes after 5 minutes. A read run whose tool calls fail (for example the page is not found) reports an error and counts as a failed read, never as "nothing new". The read run never writes to the page. It also returns `open` of every document that has one: where that differs from what `state.json` says was written, the server forgets the written copy (log: `n healed`) and the next write sends the document again. The write tool can alter a value and still report success (seen once: `open: false` sent as `true`, so an answered question stayed on the page).
- **What was really written.** The write run copies the data into the tool call by hand and can miscopy it while reporting success (16.12.: a question document got the fields of its strand and was unreadable on the phone; in a sample of 2894 runs 23 of 77 question writes differed from the order). `sf-status` therefore compares the real call, taken from the run's output, with the order; a differing document is sent again whole, up to two times; if it stays wrong, only this document is left out and tried again every 30 minutes (one notice after the third time). Quotes, dashes and spaces of another kind do not count as a difference. A page field (`answer`, `decision`, ...) that the write run invented, on any document and also in a failed run, is put into quarantine: the read run never records it, and it is removed from the page afterwards. What you enter yourself carries a new time and always counts. `board/*` is not compared: it is rewritten with every heartbeat. With `page.write_via` `files` the data goes from files (`db_write_files`) and the model passes only paths on; use it once the `claude` CLI on the server offers that tool (2.1.346 does, 2.1.318 does not). An open document that lacks `open` on the page in two reads in a row is written again.
- **Failed recording.** An action that `sf-status` cannot take for a passing reason (for example an approval while the wave plan has local changes) is tried again with each read, up to 20 times; after 3 tries a notice appears.
- **Message to the supervisor.** The box "Nachricht an den Supervisor" records a note (`sf-status note --to supervisor --source page`) and wakes the supervisor as `note:<id>`; it answers with `sf-status reply --note <id>`, shown under the message. A message is never an approval; approvals come only from the button.
- **Tool limits.** The write run may use only `db_list`, `db_get`, `db_write` and `upload_asset` (6 turns, 120 s timeout). The read run may use only `db_list` and `db_get` (10 turns, 240 s timeout). `page update` reads with `get_artifact` only (`dontAsk`, 3 turns, 120 s) and publishes with `list_files` and `publish_files` only (6 turns, 240 s timeout). The read run and `page init --slug` run with `--permission-mode dontAsk`: the listed artifact tools are pre-approved, and any other tool call is refused without asking and counts as a failed run. The write and upload runs, `page init` and the publishing call of `page update` run with `--permission-mode auto`, because `db_write`, `upload_asset` and `declare_capabilities` are refused under `dontAsk` and `default` when no human is there to approve them. `--disallowedTools` names every built-in tool the CLI offers (shell, files, web, agents, schedules, tool search, ...) and all other artifact tools, so the session holds only the listed artifact tools. An upload run, `page init` and `page update` attach files only if the session may read them, and the artifact tools never attach a file under `~/.claude` (where the state dir lives by default). So each run copies its files (the images of the upload, or `index.html`) into a fresh private temp folder (mode 0700), runs `claude` there and removes the folder afterwards. Each copy gets one `Read(//<absolute path>)` rule, and `Read` is then left out of `--disallowedTools`, since a deny rule would beat the allow rules. A path with characters of the rule syntax (comma, brackets, wildcards) or `..` never starts `claude`. Not covered by these flags: a tool of another MCP server that the server user's own settings pre-approve (`permissions.allow` in `~/.claude/settings.json`) could still run, so keep such entries out of that user's settings. The slug is fixed only in the instruction text; the artifact tools themselves accept any slug of the account. `claude` runs in `<state-dir>/page` with `CLAUDE_CODE_ARTIFACT=1`. `--tools` is not used: with any value the CLI does not start the artifact server.
- **Failures.** Three failed writes for the same content produce one notice, level `warning`, strand `server`, title `Seite nicht beschreibbar`, then writing pauses for 30 minutes before the next try. Three failed reads produce one notice `Antworten von der Seite kommen nicht an`, then one try every 30 minutes. A notice appears once per series of failures; a success ends the series without a second notice. A page answer that `sf-status` refuses outright (for example text that does not fit an event line after escaping; texts are cut to 3000 bytes counted as escaped JSON) produces one notice `Antwort von der Seite abgewiesen` naming the document; send it again in the terminal or the Watcher. Calls are logged (outcome, no page content) in `<state-dir>/page/calls.jsonl`; state is in `<state-dir>/page/state.json` and belongs to the configured slug: after a change of `page.slug` the server forgets what it wrote to and uploaded for the old page (failure series and pauses included) and writes the new page in full; answers already marked as seen stay seen.

### What is on the page

Documents of the page database; fields written by the page are marked **page**, everything else is written by the server.

| Path | Server fields | Page fields |
| --- | --- | --- |
| `board/state` | `updated`, `note`, `quota`, `cost`, `runs`, `events` (info items, at most 30), `hosts` (only with workbenches: `name`, `role`, `free_gb`, `total_gb`, `reserved_gb`, `min_free_gb`, `brake`, `strands`), `helpers` (running helper agents per `<project>-<strand>`, only strands with at least one, or `null` = unknown when the strand has no strand file, shown as "?" on the page; counted from the strand files, so the tile needs `strand_view.enabled`; a changed count alone causes no write, so it goes out with the next change or heartbeat) | none |
| `board/tomorrow` | `time`, `lines` (at most 6) | none |
| `strands/<project>-<strand>` | `project`, `strand`, `state` (`running`, `waiting`, `blocked`, `done`), `stalled`, `text`, `topic`, `wave`, `order`, `branch`, `model`, `progress`, `usd`, `waiting_for`, `host`, `unreachable`, `updated` | none |
| `questions/<project>-<id>` | `project`, `strand`, `id`, `question`, `background`, `recommendation`, `open`, `since` | **page** `answer`, `answered_at` |
| `tasks/<project>-<id>` | `project`, `strand`, `id`, `title`, `why`, `priority`, `link`, `link_text`, `created`, `open`, `since` | **page** `done`, `done_at` |
| `notices/<time>-<hash>` | `project`, `strand`, `time`, `level`, `title`, `text` | **page** `dismissed`, `dismissed_at` |
| `reviews/<project>-<strand>` | `project`, `strand`, `round`, `title`, `images` (`name`, `caption`, `asset_id`), `open` | **page** `decision` (`round`, `status` `accepted` or `remarks`, `general`, `images`, `at`) |
| `approvals/<project>-<short>` | `project`, `short`, `strand`, `text`, `open`, `since`, `ready`, `supervised` (open) or `result`, `reason`, `detail`, `decided` (decided) | **page** `decision` (`value` `approved` or `rejected`, `text`, `at`) |
| `messages/<project>` | `project`, `open`, `handled` (the `sent_at` taken last; frees the field), `thread` (last 5 messages of 72 hours with their replies); only projects with a supervisor | **page** `message`, `sent_at` |

With workbenches configured, the page and `status.html` show one dark memory card per host above all strands (free GB of total, bar with the `min_free_gb` mark, brake line: `ok`, `low` = no starts, waiting, `unknown`, `unreachable` = workbench unreachable) and a host chip on each strand; `STATUS.md` and `status.html` get a "Hosts" section before "Needs you" and a `host` column in the strand table. Without workbenches nothing changes.

`open` is written by the server only: `true` when the document is created, `false` once the event files show the item closed (answered, done, decided, approved or rejected, or replaced by a newer round). The template shows only `open == true`, except for approvals: a decided one is shown with its `result` (a waiting one for up to 7 days). Other closed documents stay on the page until they leave the server's view 24 hours after they close; then the next write deletes them, also a document the page still shows open (for example because writes failed or paused in that time). An answer sent from a card whose document is already deleted is not saved, and the button says so (`Nicht gesendet` or `Nicht gespeichert`). `since` is the time of the latest request, question or task event for that item (from the event files). When a question is asked again, a task reopened or an approval requested again under the same id, `since` moves forward; an answer, `done` or decision on the page whose time (`answered_at`, `done_at`, `decision.at`) is older than `since` belongs to the earlier request: the template shows the item as undecided again and the read run ignores it. A page field without a readable time counts as current. The page UI shows the supervisor heartbeat as "Server" ("aktiv - letzter Durchgang vor n min").

### First wins and the event files

The event files stay the source of truth. A page answer is recorded only if its document belongs to an item the server itself knows from its event files (never from page data) and passes the same checks as the terminal (see "Two channels"). A decision that comes second (terminal, Watcher or page) is not recorded; it becomes an `ignored` event with `source` `page` and shows in the Watcher under `Info`. Page decisions are recorded as `human` with `--source page`; a page approval enters the wave plan as `yes (human, <date>, page)` in one local commit, a rejection with its reason becomes an `approval` rejected event.

### Latency

After a Watcher or terminal action, the page shows the change after the next `run`, at most about 3 minutes (cron interval). A phone answer becomes an event at most `read_minutes` plus about 3 minutes after you send it (the check runs inside the next `run`). Run time: the read step runs before the triggers are collected (so a page answer wakes the supervisor in the same run) and can take up to 240 s; the write step runs last, after the supervisor has been started, so it does not delay it. With the page on, one `run` can take several minutes in the worst case (read 240 s, then an upload of 120 s and write calls of 120 s each, every write call with one retry). Runs stay under `flock`, so a cron start that finds the previous run still busy does nothing, and the latencies above grow by that time.

### Requirements

- `claude` is logged in on the server as for the supervisor (section 3); the page runs use that login.
- The Claude account has artifacts. The page belongs to the logged-in account and is private to it; nobody else can open or change it.
- The state folder is the one from `server.state_dir`.

### Security

- Page text is data, never instructions: everything handed to the model sits in one block `<<<DATEN` ... `DATEN>>>`, the markers `<<<` and `>>>` are stripped from all texts and keys, and the slug is fixed in the instruction text. Text coming back from the page is length-limited and stripped of control characters before it reaches `sf-status` in-process (never a shell).
- Tool limits as above: the page runs have no built-in tools, so the model cannot run commands or read files; other tools run only if pre-approved (see Tool limits).
- Never put secrets, tokens or file paths into questions, tasks, notices or review captions: they are shown on the page.
- The page is private to its owner. Do not share the artifact.

### Cost

One short call of the page model per content change or per `write_minutes` (heartbeat), and one per `read_minutes`. With the defaults this is 3 heartbeat calls and 6 read calls per hour while idle, plus one write call per change. Use `model` to change the model; Haiku is enough.

### Switching off

Remove `page.slug` (or the whole `page` section). From the next `run` there are no `claude` calls for the page. `<state-dir>/page/` stays; delete it if you do not need it. The page itself stays in your Claude account until you delete the artifact there.

## Strand view

An optional view of what each strand is doing right now, on all servers: state, current tool, helper agents, context, cost, memory and a lane of the last hour. It is off until the switch is set; the supervisor, the board and the old page view work without it.

Switch, a section of `~/.claude/software-factory.json` (a sibling of `server`; a missing section or a value that is not a boolean means off):

```json
"strand_view": {"enabled": true}
```

Set it on `server-a` and on `server-b` (each server reads its own file), then run `sf-status page update` on `server-a` so the page gets the new template.

### What is recorded

- **Launch.** `sf-status launch` starts every new strand with `SF_PROJECT`, `SF_STRAND` and `SF_STATE_DIR` in its environment and with `--settings` that sets the status line `sf-status statusline` (refresh every 30 s). Strands started before the update have no such environment and stay unseen. The folder of a strand must be trusted in Claude Code beforehand (otherwise there are no hooks and no status line).
- **Hook.** `hooks/strand_watch.py` (plugin hook) listens to `PreToolUse`, `PostToolUse`, `Stop`, `SubagentStart`, `SubagentStop`, `StopFailure` and `Notification` (`permission_prompt`). It writes one small file per strand, `<state-dir>/strands/<project>/<strand>.json`: tool name, short target (file name without path, agent type or `Tests`), times, counts, helper agents and the numbers of the status line (context %, cost, rate limits). Never prompts, commands, file contents or messages. Without the three variables, with an invalid id or with the switch off, the hook and the status line do nothing. The hook always ends with exit 0 and writes nothing to the terminal; its own errors go to `<state-dir>/strands/errors.log` (event name and error class only). A helper agent stays listed until it reports its end, also after the main agent's turn ends (a helper started in the background keeps running); one that never reports its end drops out after 30 minutes without a tool call.
- **Collector.** `sf-status run` joins the strand files of this server with the part picked up from the workbench (`export` now carries `machine`) and writes `<state-dir>/machines.json`: per host memory, load, strands (state, tool, lane, helpers, context, cost) and the subscription limits (newest of a strand's status line and the last page run, which keeps them in `<state-dir>/page/subscription.json`; hidden after 1 hour). Status line numbers older than 10 minutes are not shown; "System and other" on the page is memory that no strand uses. A workbench with an older Factory delivers no `machine`: it shows "keine Daten", the rest is unchanged.

### Looking at it

- Terminal: `sf-status maschinen` prints one block per host and one line per strand, helpers indented; `--json` prints `machines.json` as it is. Without a file (switch off or no run yet) it prints a hint and exits 1.
- Page: the new view (hosts, strands, detail window with the trace) appears when `board/machines` exists; without it the page shows the previous view, no error. `board/machines` follows a coarse change (hosts, strands, states, tools, helper count, memory in half GB) at most every 6 minutes (360 s); lane, times, context, cost and load are written along but never trigger a write. The heartbeat (every `write_minutes`) is not throttled by this and keeps `board/state` and `board/machines` fresh.

### What it also does

- **Abort notice.** On `StopFailure` with `rate_limit`, `billing_error` or `server_error` the hook appends a `notice` (level `warning`), at most one per strand and error kind in 30 minutes.
- **Done gate.** On `Stop`, when the last report of the strand says `done` but the report file or the push (compared with `@{u}`) is missing, the hook blocks the stop once per report with a reason. The second time, or when Git does not answer in time, it only appends a notice and lets the strand stop (fail open). No upstream counts as "not pushed". Only `strand_watch.py` blocks; the chat hook `chat_state.py` never does.
- **Probe.** Before building this, a test strand showed that the hooks (also those of helper agents, with `agent_id`) and the status line run unobserved, without anyone attending. `StopFailure` could not be provoked; it is covered by tests and the Claude Code documentation only.
- **Cost.** About 0.0045 USD per write run of the page model (Haiku, list price); the throttle of 6 minutes keeps the change-triggered writes at roughly 10 runs per hour at most; the heartbeat runs come on top.

### Way back

Set `"strand_view": {"enabled": false}` (or remove the section) on each server. Hooks and status line then write nothing and the done gate and abort notices stop. The collector stops the machine view: it writes no `machines.json` and removes a stale one, so `sf-status maschinen` prints its "no machines.json" hint. At the next page write `board/machines` is deleted from the page and the page shows the previous memory view again. Files under `<state-dir>/strands/` can be deleted by hand. Strands need not be restarted.

## Local steps

Some steps cannot run on the server, for example building and installing a VS Code extension. A strand announces such a step, a chat session on your laptop runs it and reports the result back. The server never sends command text: the request carries only the step name, and the local session runs only what the project's `AGENTS.md` lists for that step.

Prerequisites:

- A shared remote that both the server and the laptop can reach. The strand pushes its branch there before it announces the step; the request is refused if the commit is not the head of `origin/<branch>`.
- `ssh <ssh-target>` works from the laptop without a prompt (key login).
- `sf-status` is found by a non-interactive ssh shell. Such a shell does not read `~/.profile`, so the `PATH` line from the section on the `sf-status` command may not apply. Either put that line above the non-interactive guard in `~/.bashrc`, or use the full path: set `SF_LOCAL_WATCH_REMOTE=~/.local/bin/sf-status` (or the full path on your server) for the watcher and use the same path in the ssh commands below. Test it with `ssh <ssh-target> sf-status local pending --project <name>`; it prints nothing when no step is open. If the watcher exits 11, its stderr line ends with the last line of the ssh error (for example `command not found`).

How it works:

1. The project declares local steps in the step table of its `AGENTS.md` (`Where` is `local`). A local step must be repeatable.
2. The strand pushes its branch and runs `sf-status local request --project <name> --strand <short> --step <step> --branch <branch> --commit <sha> [--note <text>]`. It refuses a second request while one is open for the strand.
3. In the local chat session start the watcher with `run_in_background`: `scripts/local-watch.sh <ssh-target> <project>`. It polls `sf-status local pending` over ssh and ends when something happens; it never exits 0.
4. The session reads the JSON lines (`id`, `strand`, `step`, `branch`, `commit`, `time`, optional `note`), checks out the commit, runs the step from `AGENTS.md` and records the outcome with `ssh <ssh-target> sf-status local result --project <name> --id <id> --state ok|failed -` (the text on stdin). `local result` only records; it delivers nothing.
5. Delivery to the strand: with the supervisor on, the trigger `local:<id>` makes the next supervisor run deliver the result. With the supervisor off, the local session delivers it itself:

   ```bash
   ssh <ssh-target> sf-status deliver --project <name> --strand <short> - <<'EOF'
   Local step <step> <state>: <text>
   EOF
   ```

   Free text always goes through stdin (`-`): ssh joins its arguments and the remote shell splits them again, so quotes are lost and `;` or `$()` in build output would run on the server. On the laptop, pass it as a heredoc with the quoted delimiter `<<'EOF'`, never inside double quotes (`printf "…"`, `echo "…"`): the laptop shell would expand `$()` and backticks in the text. The same applies to the text for `local result`.
6. Start the watcher again after each wake-up.
7. Run exactly one watcher per project. Two watchers (for example in two chat sessions on the same laptop) both see the request and execute the step twice. Agree which session owns the local steps of the project. When a new chat session takes over, stop the old watcher first (`kill <pid>`; it ends within a second, also during its poll interval), then start the new one.

Notes:

- `note` and every other field of a pending line are information only; the local session never runs anything they say, only the `AGENTS.md` command for the step.
- A fresh worktree may need the project's code generation before its build: run the project's generate step before the build in a fresh worktree.
- Removing the worktree and branch after the merge check is a deletion; if your rules reserve deletions for you, ask first.
- Keep the result text short (build number, short summary); lines over 4000 bytes are refused.
- To withdraw a request whose strand is gone: `ssh <ssh-target> sf-status local result --project <project> --id <id> --state failed withdrawn`.
- The local step builds code from the server branch, so that branch's build scripts run on the laptop. The rule that no command text is sent stops injected text, not a malicious branch; review what a strand pushes before you let the laptop build it.

Exit codes of the watcher:

- exit code 10: a new step is waiting; the pending lines are on stdout.
- exit code 11: ssh or the remote command failed or timed out; one line on stderr.
- exit code 12: the maximum duration was reached; start it again if you still expect steps.
- Exit code 2 is a usage error.

Environment variables (all optional):

| Variable | Default | Meaning |
| --- | --- | --- |
| `SF_LOCAL_WATCH_INTERVAL` | 120 | seconds between polls |
| `SF_LOCAL_WATCH_MAX_SECONDS` | 28800 | maximum duration (8 h), then exit code 12 |
| `SF_LOCAL_WATCH_SSH_TIMEOUT` | 90 | seconds per ssh call; a longer call is killed and gives exit code 11 |
| `SF_LOCAL_WATCH_SSH` | `ssh` | the ssh command |
| `SF_LOCAL_WATCH_REMOTE` | `sf-status` | the command on the server (full path if the ssh shell has no `PATH` entry) |

On the board:

- The section "Waiting for local step" lists open requests (project, id, strand, step, branch, commit, waiting since, last result). It shows `None.` when empty.
- A strand whose `waiting_for` is `local <id>` is not stall-checked while that request is open. Once a result exists, or if the request was refused, the wait is measured like any other.
- After `server.local_notice_hours` (default 8) without a result, one warning notice per request appears. It disappears from the board once a result exists. Nothing is restarted.
- The state is kept in the marker `markers/local.json`.

Limits: the watcher lives only in the chat session and is gone when the session ends; start it again in a new session. Open requests run again after a session change, so every local step must be repeatable.

## Tickets

A project can keep its tickets and releases in two files in its planning folder (the folder of the wave plan file): `TICKETS.md` and `RELEASES.md`. The templates are in `templates/planning/`. The cron run reads them read only, checks them and shows them on the board. The check also runs without a release train, as soon as the file exists. A project without these files sees no change: no notice, no marker, no board section and no `tickets` key in `attention.json`.

`TICKETS.md` has one row per ticket. Required columns: `nr` (`T-<number>`), `since` (`YYYY-MM-DD`), `kind` (`bug` or `feature`), `rank` (bug: `critical`, `high`, `normal`; feature: `high`, `normal`, `low`), `state` and `version`. Optional columns: `effort` (`S`, `M`, `L`), `source` (anonymized, for example "customer A, mail") and `summary`. States: `new`, `assessed`, `planned`, `in-progress`, `in-train`, `shipped`, `deferred`, `rejected`; from `planned` on a target `version` is required. The first column of the header row is fixed: `nr`. A table whose header row does not start with it is not recognised, and every required column is reported as missing. A row with an empty `nr` is kept and reported as `number-invalid`.

`RELEASES.md` holds two tables under the headings `## Versions` and `## Deliveries`. Versions: required `version`, `line` (the work branch the version is built from) and `state` (`planned`, `testing`, `accepted`, `released`); optional `train` (date of the release train) and `notes`. Deliveries: required `customer` (anonymized, for example "customer A") and `version`; optional `planned`, `done` (both `YYYY-MM-DD`) and `notes`. The first column of the header row is fixed: `version` for versions, `customer` for deliveries; otherwise the table is not recognised and every required column is reported missing. Only a level 1 or level 2 heading ends a section; a `###` subheading stays inside it.

Who writes which state (short form of the rules in the planning README): anyone may add a ticket as `new`. Agents never write `assessed`, `planned`, `deferred` or `rejected`; these are set only on the user's instruction. Ticket numbers run on and are never reused. Do not put real customer names or free text with secrets into either file.

The readers are tolerant: unknown columns and surplus cells are ignored, a BOM, CRLF line ends, HTML comments and a file with only the header row cause no error and no finding.

### Checks

Every finding carries only fixed words, numbers, versions and commit short forms, never text from `summary`, `source` or `notes`.

- Ticket fields: `number-invalid`, `number-duplicate`, `kind-unknown`, `rank-unknown`, `effort-unknown`, `state-unknown`, `since-invalid`, `column-missing-<name>` for a missing required column.
- Ticket and version: `version-missing` (state needs a version), `version-test-suffix` (a `-test.N` build instead of the release version), `version-unknown` (version not in `RELEASES.md`; checked only when that file exists).
- Critical bugs: `critical-unplanned` is raised for a ticket with `kind` `bug`, `rank` `critical` and state `new` or `assessed` once `ticket_critical_hours` (settings table above) have passed since 00:00 UTC of `since`. It is a warning and so appears in "Needs you".
- Releases: `line-missing`, `state-unknown`, `version-invalid` (empty version), `version-duplicate`, `column-missing-<name>`, and for deliveries `customer-missing` (empty customer), `delivery-version-unknown` and `delivery-version-unreleased`.

All findings are level `info` except `critical-unplanned` and `backport-missing`, which are `warning`.

### Notices

A finding raises one notice once per ticket and finding, not once per run. The notice is titled `ticket <id>: <code>` or `release <version>: <code>` and stays on the board until it is 7 days old or dismissed (`sf-status dismiss`). The marker `markers/tickets.json` forgets a finding once it is solved; if it comes back, it is reported again. Marker keys are `<project>/<id>/<code>` for tickets (`id` is `T-<n>`, `row<n>` when the number is invalid, `tickets-file` for file findings). Release findings use ids prefixed with `release-`: `release-<version>`, `release-row<n>`, `release-delivery<n>`, `releases-file`.

At most 20 notices are raised per project and run, warnings first. If more findings are new, one further notice `<n> more findings` says so; all of them are still recorded in the marker, so the rest never appears later.

Findings on rows without a valid number or version (`row<n>`, `delivery<n>`) are keyed by position. Inserting or removing rows above them changes the key, so the same finding can notify again.

### Backport check

For every version in state `testing` or `accepted`, the cron run compares the release branch with its line using `git cherry <line> release/<version>` in the project folder. Lines starting with `+` are commits that are on `release/<version>` but not on the line. Each missing commit raises one warning `backport <version>: <sha12> missing`, once per commit (marker key `<project>/backport-<version>/<sha12>/missing`). The check only reads. A missing branch, a git failure or a `line` or `version` that does not look like a plain branch or version name means "not checkable": no error and no notice, and commits reported earlier are not reported again when the branch comes back. The same holds for a run in which `RELEASES.md` is unreadable or has no `version` column: earlier backport keys are kept. Values from the file are validated before they reach git.

### Board and attention

When a project has `TICKETS.md`, `STATUS.md` and `status.html` get the section "Tickets" (after "Waiting for local step", before "Strands") with, per project, the open bugs, the next versions (state `planned` or `testing`, with their tickets) and the new tickets that are not yet assessed. `attention.json` gets the key `tickets`, a list of `{project, nr}` for open critical bugs; the key is absent when there are none.

The optional column `tickets` of the wave plan (`templates/server/wave-plan.md`) names the tickets a strand works on. It is free text for the human and not part of the row hash.

### Commands

```bash
sf-status tickets [--project <name>] [--train <YYYY-MM-DD>]
sf-status backport --project <name> --version <version>
```

`sf-status tickets` prints one JSON line per ticket (the project and all ticket columns); `--train` keeps only tickets whose version carries that train date in `RELEASES.md`. It exits 0 also when there are no files, 1 for an unknown project and 2 for a bad date. `sf-status backport` prints one JSON line per missing commit (`version`, `line`, `commit`) and exits 1 when something is missing, 0 when nothing is, and 2 when the project or the version is unknown or not checkable (one line `sf-status: ...` on stderr). A release step can use it as a precondition.

## Azure DevOps

A project can take its tickets (project setting `ticket_source`, default `manual`, other value `azure-devops`) from the customer's Azure DevOps (Boards and Repos) instead of a hand-kept `TICKETS.md`. This is a second way next to the manual one, not a replacement: a project without the setting works unchanged. Variant B only, and only on the main server (role `main`); the access lives only there. Commands on another role exit 2. Without `"role": "main"` nothing is mirrored: `project set --ticket-source azure-devops` says so, and the board shows one notice "tickets are not mirrored".

Strands of such a project also run only on the main server when its code is in Azure Repos too (host of `origin` in the project folder: `dev.azure.com`, `ssh.dev.azure.com` or `*.visualstudio.com`; an `origin` that cannot be read counts as Azure), because a workbench has no access to fetch or push there. If only the tickets come from Azure and the code is hosted elsewhere, for example on GitHub, workbenches are used as usual. For a project bound to the main server `pick-host` never names a workbench, `prepare` and `launch` refuse one, and a row waits until the main server has memory and a free slot. Leave the `server` cell of these rows empty.

The factory mirrors the tickets, posts assessments as comments and opens pull requests. It never changes fields, never sets priority or iteration and never completes or merges a pull request. Checks, train list and wave plan work on the mirrored `TICKETS.md` exactly as on a manual one.

### Account and rights at the customer

- **Service principal (default, `auth` `service-principal`):** an app registration in the customer's Entra ID, added in the customer's Azure DevOps as a service principal with the Basic access level. It signs in with a certificate that exists only on our main server.
- **Fallback (`auth` `pat`):** if no service principal is possible, a user "FLK Agent" with an organisation-bound PAT. Scopes: Work Items Read & Write, Code Read & Write, Build Read. Lifetime at most 90 days; `pat_expires` (`YYYY-MM-DD`) is required and may lie at most 90 days ahead.
- **Rights of the account:** view work items and "Edit work item comments in this node" only (no field changes); Contribute and Contribute to pull requests in the repo; Build read. Inherited rights from the Contributors group, above all "Edit work items in this node", are set to Deny. The real limit is these narrow rights, not the file permissions on our side.
- **Branch policy on `main` (customer):** only by pull request, at least one reviewer, no self-approval, votes reset on a new push. The number of reviewers is the customer's decision.
- **IP release:** if the customer has Conditional Access with an IP restriction for non-interactive access, our server IPs must be released (also for service principal, PAT and REST).

### Setting up

1. Create the credential outside any repository with mode 600, for example `~/.claude/software-factory/devops/proj-a.cert` (a PEM file with the private key and the certificate for the service principal, or the PAT as the only content of the file). Settings are refused if the file lies inside the project folder, is unreadable or has another mode. Do this before the first talk with the customer; for the service principal:

   ```bash
   mkdir -p ~/.claude/software-factory/devops
   openssl req -x509 -newkey rsa:2048 -nodes -keyout <key.pem> -out <cert.pem> -days 365 -subj "/CN=flk-agent-proj-a"
   umask 077
   cat <key.pem> <cert.pem> > ~/.claude/software-factory/devops/proj-a.cert
   chmod 600 ~/.claude/software-factory/devops/proj-a.cert
   rm <key.pem>
   ```

   Only `<cert.pem>` (the public part) goes to the customer, who uploads it to the app registration (Certificates & secrets). Renewal: repeat these steps before the notice deadline; the customer adds the new certificate, then you replace the credential file.
2. Copy `templates/server/devops-project.json` to a private place outside the repo and fill it in. Fields: `org`, `project`, `repo`, `auth`, `credential`, `tenant` and `client_id` (with `service-principal`), `owner_id` (identity ID of the owner; his vote is the approval for publishing), `customer_reviewer` (identity ID, set when a PR is published; how to find both: below), `language` (`de` or `en`, default `de`; the language of the assessment headings), `tag` (default `FLK-bewerten`), `interval_minutes` (default 10), optional `rank_map`, `state_map`, `iteration_root`, `source_label`, and `pat_expires` with `pat`.
   Identity IDs: for `owner_id`, sign in to Azure DevOps as the owner and open `https://dev.azure.com/<org>/_apis/connectionData` in the browser; the ID is `authenticatedUser.id`. For `customer_reviewer` open `https://vssps.dev.azure.com/<org>/_apis/identities?searchFilter=General&filterValue=<email>&queryMembership=None&api-version=7.1` (Identities - Read Identities, 7.1); the ID is `value[0].id`.
3. Get the customer repo into the project folder. The credential helper reads the project settings, and `project add` needs an existing git folder with a secret-scan pre-push hook, so the order is fixed. First `git init <folder>`, then the gitleaks `pre-push` hook in `<folder>/.git/hooks` (section 6, step 1). Then register the project and attach the JSON file of step 2 (step 4 below):

   ```bash
   sf-status project add proj-a --title "<title>" --folder <abs-folder> --wave-plan <abs-path outside the clone>
   sf-status project set --project proj-a --ticket-source azure-devops --devops-json <file>
   ```

   The wave plan must not lie inside the customer clone. `sf-status project set --project proj-a --wave-plan <abs-path>` fixes an existing registration.

   Only then fetch, with the helper passed for this one call:

   ```bash
   git -C <folder> remote add origin https://dev.azure.com/<org>/<project>/_git/<repo>
   git -C <folder> -c credential.helper= -c "credential.https://dev.azure.com.helper=!sf-status devops git-credential --project proj-a" fetch origin
   git -C <folder> checkout main
   ```

   Without a registered project the helper has no settings and the fetch fails. The empty `credential.helper=` clears helpers set globally (for example a keychain): git asks them first, and a stored password would answer instead of the token.
4. The `project set` of step 3 validates the settings at once. The way back is `--ticket-source manual`; the mirrored file then stays as a normal `TICKETS.md`.
5. Set the git credential helper in the customer clone so that `git` uses the token instead of a stored password: first `git -C <folder> config credential.helper ''` (clears global helpers for this clone), then `git -C <folder> config credential.https://dev.azure.com.helper '!sf-status devops git-credential --project proj-a'`. The helper answers `get` for `dev.azure.com` with the user `flk-agent` and a fresh token; `store` and `erase` do nothing.
6. Install the hooks: `sf-status devops hook install --folder <customer-clone>` (see "Hooks in the customer clone"). The gitleaks `pre-push` hook from step 3 is moved to `pre-push.gitleaks` and chained: both the internals check and the secret scan run on every push. Without a gitleaks hook in the clone, install writes the plugin's template as `pre-push.gitleaks`.

### Mirror: pull

The cron run (`sf-status run`) pulls every `azure-devops` project every `interval_minutes`; by hand: `sf-status devops pull --project proj-a [--force]`. Selected are the work items with the tag `FLK-bewerten` (the owner sets it after the talk with the customer) plus all already mirrored ones. Nothing is pushed to us; Azure DevOps cannot reach our servers. Already mirrored items that were deleted or hidden in Boards are skipped (`errorPolicy=omit`). The first pull over an existing manual `TICKETS.md` needs `--force`; the manual T-numbers are then ignored, never read as Boards IDs. Timed-out writes (comment, PR create, publish, reply) are not repeated automatically: the call fails with "check before retrying"; reads and `PUT` are retried twice.

- `planning/TICKETS.md` is written with a first line `<!-- mirrored from Azure DevOps, do not edit; hash:... -->`. `nr` is `T-<Boards ID>`; `kind`: Bug is `bug`, anything else `feature`; `version` is the last part of the iteration path and must read `X.Y.Z`; `effort` is the size (S, M, L, XL) of the latest assessment comment.
- Priority to rank (default, per project in `rank_map`): bug 1 `critical`, 2 `high`, 3 and 4 `normal`; feature 1 and 2 `high`, 3 `normal`, 4 `low`.
- Boards state to state (default, per project in `state_map`): New `new`, Active `planned`, Resolved `in-train`, Closed `shipped`, Removed `rejected`. The states `in-progress`, `in-train` and `shipped` of the factory are kept in its own store and mixed in when the file is written; set one with `sf-status devops state T-<id> <state> --project proj-a`. Boards stays untouched.
- **Hand edit:** a mirrored `TICKETS.md` that was changed by hand is not overwritten. Pull writes nothing and exits 3 until `--force` is given. The board shows the notice `devops-hand-edit`.
- Exit codes of `devops pull`: 0 ok, 1 network or API error, 2 settings or project problem, 3 hand edit.

### Mode own-org

Setting `mode` (default `customer`; the only other value is `own-org`, anything else is a settings error, exit 2). Use `own-org` when the Azure DevOps project is our own organisation and its board is the single source of truth for tickets. Start from `templates/server/devops-project-own-org.json` (`auth` `service-principal`; `customer_reviewer` and `tag` are not needed).

What changes against `customer`:

- **All items:** pull mirrors every User Story and Bug of the project, not only tagged ones. There is no store of our own: `<state_dir>/devops/<project>.json` is neither read nor written, `TICKETS.md` is a mirror of the board.
- **States 1:1:** New `new`, Assessed `assessed`, Planned `planned`, In Progress `in-progress`, In Train `in-train`, Shipped `shipped`, Deferred `deferred`, Rejected `rejected`. A board state not in this table gives a pull note and the ticket is mirrored as `new`.
- **Rank** from Priority: bug 1 `critical`, 2 `high`, 3 `normal`; feature 2 `high`, 3 `normal`, 4 `low`. **Fields:** source from `Custom.Quelle` (else `source_label`), effort from `Custom.Aufwand` (S, M, L), summary is the title without cutting. **Version** is the last part of the iteration path if it reads `X.Y.Z`, `X.Y` or `Vn`.
- **Writes**, and only these: `sf-status devops create --project <p> --kind bug|feature --title <text> [--source <text>]` creates a Bug or User Story in state New and prints `T-<id>` (if the answer is lost, the outcome is reported as unclear, the board must be checked, nothing is retried automatically; exit 1); `sf-status devops state T-<id> in-progress|in-train --project <p>` sets the board state (any other state exits 2 before any network call); `sf-status devops comment` posts an assessment as before. The factory never writes the iteration path, any other state or any other field after creating. The sentence "never changes fields" above holds for mode `customer` only.
- Commands other than `hook` still need role `main`. A hand-edited `TICKETS.md` is not overwritten (exit 3, `--force` overrides), as in `customer`.
- **Hooks and pull requests follow the mode:** in `own-org` they skip the internals filter (see "Pull requests" and "Hooks in the customer clone"). The hooks read the mode only from `.factory/devops.json` in the clone, so put `"mode": "own-org"` there as well; without it the hooks check as in `customer`. If the clone file and the project register both name a mode and they differ, or the clone file says `own-org` and the register names no mode, every command that reads the settings stops with a settings error (exit 2).

Rights in the project (own organisation): put the agent account (service principal) into a group `<agents-group>` with the Contributors permissions. Add the process rule "Restrict the transition to state" for the states Assessed, Planned, Shipped, Deferred and Rejected with "Current user is not member of group `<owner-group>`" (the owner's group), so the agents cannot set these states. The iteration cannot be restricted by a rule; it is protected only by the code, which never writes it.

### Notices

Raised by the cron run for `azure-devops` projects (the state of the pulls is in `<state_dir>/devops/<project>.health.json`):

- `devops-access-expiring`: 14 days before `pat_expires`, and again as a warning once it has passed. Renew the PAT and update the settings. With a service principal the same notice follows the end date (`notAfter`) of the certificate in the credential file (keys `devops/cert-expiring`, `devops/cert-expired`): create a new certificate, give the customer the public part for the app registration, then replace the credential file.
- `devops-assess-waiting` (info): a mirrored ticket in state `new` has no assessment yet, one notice per ticket (key `devops/assess-waiting/T-<id>`). Start an assessment strand.
- `devops-hand-edit`: the mirrored `TICKETS.md` was edited by hand.
- `devops-pull-failed`: the last 3 pulls in a row failed (warning). Check access and network; the reason is in `run.log`.

### What the owner does

In order, in daily work:

1. Agree priority and iteration with the customer and set the tag `FLK-bewerten` in Boards. The account of the factory cannot set fields.
2. On the notice `devops-assess-waiting` start an assessment strand (wave plan row and approval as usual).
3. The assessment comment goes to the customer directly after the internals filter; the owner does not see it first.
4. Review the draft PR and vote 5 or 10 with your own account, again after every rework (a new push resets the vote).
5. Complete the PR (owner or customer); the factory never does.
6. Answer the train question.
7. After shipping, set the Boards state (Resolved or Closed) by hand or ask the customer. The factory never changes it, so Boards shows the old state until then.
8. React to the notices above.

### Assessment comment

`sf-status devops comment T-<id> <file> --project proj-a` posts the assessment as a new comment; an old comment is never changed. The file is Markdown with exactly four `##` sections in this order, in the project language: German `Verst?ndnis`, `L?sungsweg`, `Risiken`, `Aufwand` (write the `?` as the German umlauts a and o with diaeresis; this file keeps to ASCII); English `Understanding`, `Approach`, `Risks`, `Effort`. The effort section must contain exactly one line `Aufwand: <size>` (English `Effort: <size>`), where `<size>` is exactly one of `S`, `M`, `L`, `XL` (no hours or days). It must be the only line of that section that starts with the label; the label is matched without regard to case. Other text may stand in the section around that line. The adapter adds a note that the comment comes from the FLK agents. A rejected file sends nothing and lists the reasons (exit 1); exit 2 means an unknown ticket, unreadable file or wrong settings.

In mode `customer` the same internals filter applies to everything the customer sees (comments, PR title and description, thread replies, commit messages, branch names); in mode `own-org` it does not apply. It blocks hours and minutes, days or weeks in estimate wording, paths under `planning/`, D-, Q- and F-numbers, model names, token and cost information.

### Pull requests

```bash
sf-status devops pr create --project proj-a --source <branch> --ticket T-<id> --title <title> --body-file <file>
sf-status devops pr status <pr-id> --project proj-a
sf-status devops pr publish <pr-id> --project proj-a
sf-status devops pr reply <pr-id> <thread-id> <file> --project proj-a
```

Review flow:

1. An agent creates the PR as a **draft** to `main`; the title gets `AB#<id>` as a readable marker, and the create call also sends `workItemRefs`. With the narrow account (no "Edit work items in this node") Azure Repos creates the PR but drops the link without an error (checked live in the test organisation). So the link is set by hand in the PR (Work items, +) by the owner or the customer, if wanted; `AB#<id>` in the title stays the marker. The customer is not asked to review.
2. The owner reviews and votes. `pr publish` only goes ahead with the owner's vote 5 (approved with suggestions) or 10 (approved), recognised by `owner_id`; a vote of another identity does not count.
3. Then the PR leaves draft and the customer reviewer is entered, who is thereby asked to review.
4. The agents answer review comments and pipeline failures with new commits in the same PR and with `pr reply`. `pr status` prints the votes, the open threads and the pipeline result.
5. A new push resets the votes (branch policy of the customer). The owner then has to vote again before anything is published; this applies after every rework.
6. The customer or the owner completes the PR, never the factory.

Mode `own-org` (our own organisation, no customer reads along):

```bash
sf-status devops pr create --project proj-a --source <branch> --target feature/vX.Y [--ticket T-<id>] --title <title> --body-file <file>
```

- The target is required and must be a version branch `feature/vX.Y`; anything else exits 2 and nothing is sent. In `customer`, `--target` is not allowed and `--ticket` is required.
- The ticket is optional; only with a ticket the title gets `AB#<id>` and the create call sends `workItemRefs`.
- No internals filter on title, description, branch and thread replies; `pr publish` never enters a reviewer. The owner's vote 5 or 10 is still required before `pr publish`.

Exit codes of `devops pr`: 0 ok, 1 refused or failed (for example no approval, internals found), 2 usage, settings or unknown target.

**Wake-up:** `pr create` puts the PR under watch (`<state_dir>/devops/<project>.prs.json`, with its state at that moment and the `source_branch`; reads and writes of the file run under a lock, so a PR created during a query is kept). Each cron run on the main server compares the watched PRs of `azure-devops` projects with that state and wakes the supervisor with `devops-pr:<project>:<pr-id>:<event>`, where the event is `thread:<id>` (new open thread), `pipeline-failed` or `owner-vote` (the owner's vote is new or was reset; votes of other identities never wake). Triggers carry only these fixed words and numbers, never comment text. A PR leaves the watch when it is completed or abandoned. The supervisor finds the strand to wake by `source_branch` (`templates/server/supervisor-task.md`); on `owner-vote` that strand runs `pr status` and `pr publish`. A failed query counts like a failed pull (`devops-pull-failed`).

### Branch policy in own-org

In `own-org` the agents work through a draft PR to a version branch; the branch policy makes the owner's review binding: without a review policy the PR requirement alone would let the agent complete its own PR.

Flow:

1. The agent pushes its own branch (D-, Q- and F-numbers are allowed in `own-org`) and creates the draft: `sf-status devops pr create --project proj-a --source <branch> --target feature/vX.Y [--ticket T-<id>] --title <title> --body-file <file>` (as in "Pull requests").
2. The owner reviews the draft and votes 5 or 10.
3. `sf-status devops pr publish <pr-id> --project proj-a` leaves draft; no reviewer is entered. The step is still needed: a draft cannot be completed, and `pr publish` checks the owner's vote before it lifts the draft. The strand runs it after the wake-up `owner-vote`.
4. The owner completes the PR. The factory never completes it.
5. Rework: a new push resets the approval votes (policy setting below); the owner votes again, before `pr publish` if the PR is still a draft, otherwise before completing it (`pr publish` refuses a PR that is no longer a draft).

Policy per branch:

| Branch | Policy |
| --- | --- |
| `main` and `feature/vX.Y` | Branch policy with match kind `exact` (a `prefix` on `feature/` would also lock the agents' own branches): turn **Require a minimum number of reviewers** on, 1 reviewer, **Allow requestors to approve their own changes** off, and under **When new changes are pushed** **Reset all approval votes (does not reset votes to reject or wait)**. There is no separate switch for "PR required" and "branch not deletable": Azure Repos enforces both as soon as a required policy is set on the branch. A single agent account then cannot approve or complete the PR alone. With several agent accounts one could approve the PR of another: in the same branch policies select **+** next to **Automatically included reviewers**, enter the owner, choose **Required** and leave the path filter empty (all PRs). |
| `release/<version>` | No policy (variant b): the agents may push it for the release train. Variants: (a) policy like `feature/vX.Y`, then no direct pushes; (c) a `prefix` policy on `release/`. |
| The agents' own `feature/...` branches | No policy. |

Rights per role:

| Who | May | May not |
| --- | --- | --- |
| Agent account (group `<agents-group>`, Contributors rights) | Push its own branches, create and update draft PRs, comment | `Bypass policies when pushing`, `Bypass policies when completing pull requests`, `Edit policies`, `Manage permissions`, `Force push` on the protected branches |
| Owner | Vote, complete PRs, set policies | |
| Factory (code) | Create drafts, publish after the owner's vote | Complete a PR, change a policy |

Branch creators: Microsoft documents that the creator of a branch gets explicit Allow for Contribute, Force push, Manage permissions (when the repository setting **Permissions management** is on) and Remove others' locks ("Set branch permissions"). So:

- The owner creates `main` and `feature/vX.Y`, never the agent account; otherwise it could grant itself `Bypass policies when pushing` there and the table above would be false for that branch. Turn off **Permissions management** as well; if the agent account did create such a branch, turn it off first and then remove the account's explicit Allow entries on that branch.
- `release/<version>` is cut by the strand (variant b), so the agent account gets `Force push` on it and can rewrite or delete it. Variant b therefore leaves release branches unprotected on the Azure side. Do not rely on a `Force push` Deny for `<agents-group>` on the `release/` folder: the creator's permissions are set directly on the branch and, according to Microsoft, override inherited ones. If you want protection, turn off **Permissions management** first (otherwise the creator can grant the right again), then either the owner creates `release/<version>` (the agents can still push to it) or the owner removes the agent account's explicit `Force push` Allow on that branch after each cut.
- Check the result under Repos > Branches > ... > **Branch security**: select the agent account and read the state of `Force push` and `Manage permissions`. How an inherited Deny and the creator's explicit Allow combine was not verified live.

Where to set it: in the portal under Repos > Branches > ... > Branch policies, and under Project settings > Repositories > Security (Microsoft Learn: "Branch policies and settings", "Set Git repository permissions"). Check a branch: `az repos policy list --repository-id <id> --branch main`. Check the secret scan: `ls <hooks-dir>/pre-push.gitleaks` (executable file present).

### Hooks in the customer clone

`sf-status devops hook install --folder <customer-clone>` installs `commit-msg`, `pre-push` and `pre-commit` (templates in `templates/server/devops-hooks/`). They call `sf-status devops hook commit-msg|pre-push`, which check commit messages and branch names against the internals filter. If the clone already has the gitleaks `pre-push` hook (section 6), install moves it to `pre-push.gitleaks`; without one it writes the plugin's template (`templates/git-hooks/pre-push`) there. Then it writes a `pre-push` that runs the devops check first and then `pre-push.gitleaks` with the same input; if either fails the push is aborted, and a missing `sf-status` or `pre-push.gitleaks` aborts it too. Running install again changes nothing. `sf-status project add` accepts such a chained hook only while `pre-push.gitleaks` is executable and runs gitleaks. Other hooks of foreign origin are kept and reported (`kept foreign hook`); the check is not active for them, and behind a foreign `pre-push` without gitleaks no secret scan runs either (reported too). A clone set up before 0.21.0 without the gitleaks hook has no secret scan: run install once more. The hooks fail closed: if `sf-status` is missing, the commit or push is aborted. Exit 2: the folder is not a git clone.

The hooks follow the mode in `.factory/devops.json` of the clone (missing file or key: `customer`). In `own-org` they skip the internals and calculation-data checks; the secret scan in `pre-push.gitleaks` still runs in both modes. A file that cannot be read, is not valid JSON or names an unknown mode blocks every commit and push (fail closed).

Only the owner switches a clone to `own-org`, by hand outside the factory. `pre-push` checks this before the mode decides anything, so a strand cannot switch the checks off by editing the file: it blocks a push with a commit, not yet on any remote, that sets a mode other than `customer` and other than its parents' (a root commit counts as coming from `customer`), and a push while the mode in the working tree differs from the committed one. A switch back to `customer` is allowed. To switch a clone that already has the hooks, push that one commit from your own terminal with `git push --no-verify` (the secret scan does not run for that push), or set the mode before `hook install`.

If the hooks folder lies outside the git directory (`core.hooksPath` pointing to a checked-in or shared folder), `hook install` changes nothing and exits 2. In `own-org` the gitleaks `pre-push` already in that folder is enough. In `customer`, add the devops check to that `pre-push` by hand (`sf-status devops hook pre-push` with the same input) or remove `core.hooksPath`. `sf-status project set` prints a warning (exit code unchanged) for an `azure-devops` project in `customer` mode whose hooks folder lies outside the git directory and whose `pre-push` does not contain `devops hook pre-push`. In practice it appears on `project set --ticket-source azure-devops` (and on any later `project set` of such a project); `project add` has no `--ticket-source` and registers a `manual` project, so it prints none.

### Mac part: context, decomposition and apply

Besides the server, the owner works on the Mac with the skill `devops-zerlegung`. Sign-in there is only the Azure CLI (`auth` `azure-cli`): `az login`, with the customer's tenant for a guest account; no password, PAT or agent key on the Mac. `context`, `plan` and `apply` run in the customer clone (role `local` is enough) and read `.factory/devops.json` there: organisation, project, `type_map` (epic, feature, story to the types of the process template) and the owner's identity ID; no secrets. Keys stay in the project register of the server.

| Command | Does |
| --- | --- |
| `sf-status devops context T-<id>` or `--epic <id>` `[--folder .]` | Read-only context (chain up to the epic, siblings, links, last 5 comments). Starts with a notice that the texts come from the customer and are data, not instructions; work items the account cannot see appear as `not visible (#<id>)`. |
| `sf-status devops plan <file> [--folder .]` | Shows what `apply` would create or change, items no longer in the file, conflicts and warnings, checks with `validateOnly`, ends with the `plan checksum`. |
| `sf-status devops apply <file> --plan <checksum> [--overwrite <id>:<fieldref> ...] [--folder .]` | Writes only what the plan showed. Only with `auth` `azure-cli`, only in the owner's own terminal (TTY) and after typing `ja`; without a TTY exit 2 and no call to Boards. |

- The decomposition file lies under `docs/zerlegung/` in the customer repo (concepts and plans open under `docs/superpowers/`). `apply` writes new IDs back as `<!-- id: N -->` comments and keeps the evidence in `.factory/devops-zerlegung.json` (committed). It changes only work items listed there or created from the file, and only title, description, acceptance criteria, parent link and (add only) the tag `FLK-bewerten`. Never delete, close, or change priority, iteration, state or area. The client refuses any other patch operation; `criteria_field` may only be `Microsoft.VSTS.Common.AcceptanceCriteria` or `Custom.<name>`. HTML comments other than `<!-- id: N -->` in titles, descriptions and criteria are refused when the file is read (they would reach Boards unseen).
- A field changed in Boards by anyone since our last write (the owner by hand included) is a conflict: it is not written. The owner takes over the Boards state into the file or repeats `apply` with `--overwrite <id>:<fieldref>` (the field as the plan shows it).
- Consequence check: if the owner changes description or criteria of an already assessed ticket, `plan` says "assessed – reassessment needed". On the server, `devops pull` raises the finding `devops-criteria-changed` when someone else changed them after an assessment; an agent reassesses only on the owner's word (`devops comment`). If the check itself fails for a ticket (for example an HTTP error on the updates call), the pull raises the finding `devops-criteria-check-failed` for that ticket and retries on the next pull.
- Setup in the clone: `.claude/settings.json` with `permissions.deny` for `Bash(az boards *)`, `Bash(az rest *)`, `Bash(az devops invoke *)`, `Bash(az account get-access-token *)` and `Bash(sf-status devops apply *)` (prevents slips, no hard boundary), `sf-status devops hook install --folder .`, local-only files in `.git/info/exclude`.
- Operational files stay outside the repo: the mirror `TICKETS.md`, `RELEASES.md`, the wave plan, supervisor approval commits and context files live in the factory's storage on the server. The wave plan therefore needs an absolute `wave_plan` path outside the clone (`--wave-plan /abs/path/wave-plan.md`); a path inside the repository is refused.
- The pre-commit and pre-push hooks check `docs/**/*.md` and `.factory/devops-zerlegung.json` for calculation data (effort in hours or days, amounts with currency, cost and token figures); code is not checked. Assessments name sizes only.
- Limit: a command in the chat could fetch a token through the Azure CLI itself; the deny rules do not stop that on purpose.

### Customer checklist (first talk, before the start)

- [ ] App registration (service principal) in the Entra ID, added in Azure DevOps with the Basic access level; our certificate stored.
- [ ] Rights as above, inherited Contributors rights on Deny.
- [ ] If no service principal is possible: user "FLK Agent" and the PAT policy (maximum lifetime) clarified.
- [ ] IP release, if Conditional Access is active.
- [ ] Branch policy on `main` (PR only, no self-approval, reset votes on a new push); the customer decides the number of reviewers.
- [ ] Customer reviewer named.
- [ ] Tag `FLK-bewerten` agreed.
- [ ] Iterations kept as versions `X.Y.Z`.
- [ ] AVV (data processing agreement) concluded before the start: customer code and tickets lie on our servers and go to Anthropic.
- [ ] The owner's user may create and change work items in the areas of the decomposition.
- [ ] The owner's access from the Mac is allowed, if Conditional Access with an IP list is active.
- [ ] Process template named (Agile, Scrum, CMMI, Basic) and the type mapping (`type_map`) fixed.
- [ ] Note to the customer: concepts and plans lie openly in the repo under `docs/`.
- [ ] The Mac is covered by the AVV (FileVault, screen lock); the clone is deleted at the end of the project.

### Limits

- The internals filter does not catch numbers written as words ("zwei Stunden"); days and weeks only count in estimate wording ("Aufwand 3 Tage"). The care of the owner and the narrow rights of the account remain the real protection.
- The credential file is readable by the agents on the server; they use it only through the adapter and the credential helper, never in logs, comments or error messages. There is no hard separation.
- Checked live in the test organisation: the git credential helper with a service-principal token (clone, push), `errorPolicy=omit`, adding the reviewer, and the reset of votes on a new push. Not checked: a real pipeline status (the test organisation has no pipeline).
- The PR is not linked to the ticket with the narrow account (see Review flow, step 1).
- Only the main server; no webhooks (the pull is polled).

## Release train

A project can run a weekly release train (variant B only, default off). Once a week the supervisor asks which version goes onto the test environment; after the answer a strand builds it. The train needs `--supervisor yes`.

| Setting | Values | Default |
| --- | --- | --- |
| `train` (`on` or `off`) | `--train on` or `--train off` | off |
| `train_day` | `mon` to `sun` (`--train-day`) | `tue` |
| `train_time` | `HH:MM` (`--train-time`) | `18:00` |
| `train_tz` | a time zone name (`--train-tz`) | `Europe/Berlin` |
| `train_skip` | comma separated dates `YYYY-MM-DD` (`--train-skip`; `""` clears) | none |

Set them with `sf-status project add ...` or later with `sf-status project set --project <name> --train on --train-day tue --train-time 18:00 --train-tz Europe/Berlin --train-skip 2026-12-29`. `sf-status project list` shows `train=<day> <time> <tz>` only when the train is on. Daylight saving time is handled: 18:00 stays 18:00 local time.

### Flow

1. At the cut-off (day and time in the zone) `sf-status run` raises the trigger `train:<date>`. A cut-off is caught up for 24 hours; of several missed dates only the latest counts. A date in `train_skip` gives the info `Train <date> skipped`, a missed one the warning `Train <date> missed`. The first sighting after switching the train on records a missed date silently. The marker is `markers/train.json`.
2. The supervisor prepares the train list (`sf-status tickets --train <date>`, `git log` of each line) and asks one question with `sf-status train question --project <name> --date <date> --background ... --recommendation ... "<text>"`. The text names every candidate version, one per line (first `planned` version of each line in `RELEASES.md`). Ids: `train-<date>`, then `train-<date>-2`, ...
3. The answer is evaluated without a model. Exactly one candidate version as a word, no question mark, no `|`, no negation, waiting or condition word (for example `but`, `only`, `after`, `if`, `tomorrow`): approved. "Train suspended" without a candidate: suspended. Anything else is unclear and wakes the supervisor (`answer:train-...`) to ask back. Train answers come from the human, never from the supervisor: `sf-status answer` refuses a `train-...` id in the supervisor session.
4. On approval `sf-status` writes the wave plan row `zug-<version with dashes>` (approval `yes - "<words>"`, branch `release/<version>`, base = the line) and commits only that file locally. Without `push_plan` it never pushes.
5. The supervisor starts the strand through the normal start path, with the start file from `<state-dir>/supervisor/train-start.md`. `sf-status launch` refuses a second `zug-` strand: one train strand per project.
6. `sf-status run` waits with the notice `Train <date> waits: <reason>` while a train strand is open, the wave plan has local changes or the commit fails (the row is unstaged, the file restored, retry in the next run).
7. The strand cuts `release/<version>`, builds, runs the trial run, backs up and rolls out to the test environment (only if `AGENTS.md` names a command), and asks for the acceptance. Findings become tickets; fixes go only on `release/<version>` as `-test.N` builds and are brought back to the line as a step of their own.
8. The release comes only after an acceptance without findings and an empty `sf-status backport` (`git cherry`, see "Backport check"). Tag and push are commands for the human.

The board shows `Next train: <date> - <in> in / <working> in progress / <waiting> waiting for you` and `On the test environment: ...`. A critical bug (`safety` trigger) in a candidate version leads to a question "critical bug T-<n>". Setup: `/setup-workflow` step 10 (a); the push permission for `release/*` is a decision of the human, never force-push, never `main`.

## Workbench (second server)

Occasion: one server runs out of memory when several strands and test stacks run at once. A workbench is a second server that runs strands and heavy runs for the same project. Effect: `server-a` (the main server, with the supervisor and the cron job) starts strands on `server-b` over ssh and collects their state; `server-b` has no supervisor. It does have its own cron job: only `sf-status run` on `server-b` sees its local tmux sessions, so the nudge of a hung strand and the "idle" notice for strands there come from that run (the notices reach `server-a` with the pickup). Limit: only strands are distributed. The release train, the rollout, the test-server steps and rollback stay on `server-a`.

### Setting up the workbench

1. On `server-b` do steps 1 to 6 of this guide for the same project: user without root, packages, `claude` login (by hand), plugin, `sf-status` on the PATH, and a clone of the project with the pre-push hook and gitleaks installed in that clone.
2. Register the project with `sf-status project add ... --supervisor no`. The workbench has no supervisor: do not switch `server.supervisor` on. Do run step 8 (the cron job for `sf-status run`) there.
3. Give `server-b` its own `~/.claude/software-factory.json` with at least `heavy_slots`, `min_free_gb` and `"role": "workbench"` in the `server` section: the limits apply per server, and the role keeps `server-b` from repeating the ticket and release notices of `server-a`.
4. Check that `sf-status` runs in a non-interactive ssh session (`ssh <ssh-target> sf-status config name`).
5. On `server-a` add the workbench to the `server` section:

```json
"name": "server-a",
"min_free_gb": 8,
"workbenches": [
  {"name": "server-b", "ssh": "<ssh-target>", "project": "proj-a", "clone": "/home/user/proj-a"}
]
```

`ssh` must be a key-based login that works without a prompt (`BatchMode`). Strand slots are counted per server: `server.max_strands` of the main server and the optional key `max_strands` of a workbench entry (default 4; an invalid value counts as 4) each limit the running strands on that server over all projects. When the target server is full, `launch` starts nothing and exits with 75 (notice "<short>: waiting for a free slot", mark `markers/slots.json`; the supervisor tries the row again when a `done:` or `blocked:` trigger frees a slot). `pick-host` only chooses a host that has a free slot and passes the memory brake; a workbench whose tmux listing cannot be read is never chosen, and if no host qualifies it exits with 75. `launch --host <workbench>` needs an answer only from that workbench; another silent one stops the start only if the strand's last start was there, because its session may still run. The status board shows `n/m` strands per server (`?/m` while a workbench cannot be read).

```json
{"name": "server-b", "ssh": "<ssh-target>", "project": "proj-a", "clone": "/home/user/proj-a", "max_strands": 6}
```

#### Extra slot for a test

`sf-status launch --slot test` lets a test strand use one slot more than `max_strands` on the main server, so a full server does not block an acceptance test. It is accepted on the main server only; on a workbench `launch --slot test` exits with 1. The memory brake still applies.

### Collecting instead of pushing

`server-a` fetches; `server-b` never calls `server-a`. Every cron run (every 3 minutes) `server-a` asks each workbench for new events, reports, stall signals (including the number of running helper agents per strand session) and its memory with `sf-status export --project <name> --since <byte offset> --clone <clone>` (`clone` from its workbench entry) and merges them into its own event file (field `host` names the server). A broken answer or a timeout counts as a failed pickup and never blocks the local part of the run. Raw transcripts never travel over ssh. After 2 failed pickups in a row a notice "workbench unreachable" appears once; when a pickup works again, one recovery notice follows.

Do not give `server-b` a key or a login for `server-a`. Check it from the workbench; this command must fail:

```
ssh -o BatchMode=yes <ssh-target-of-server-a> true
```

If it succeeds, remove the key from `server-b`.

### Same version on both servers

The Factory versions on `server-a` and `server-b` must match (the export format is not negotiated). Update both plugin clones together; with a different version, `server-a` logs one warning "sf-status version differs" and picks up nothing from that workbench (it does not count as unreachable).

Only `server-a` writes a phone page. If `server-b` has its own `page` section (for example from an earlier setup as a separate server), remove it from the `software-factory.json` there; otherwise two pages show the same project.

### Server column in the wave plan

The wave plan gets an optional column `server`: the name of the server the strand runs on. An empty cell or a missing column means "pick-host": `sf-status pick-host --project <name> --short <short>` prints the server that has a free strand slot and, among those, the most free memory that passes the memory brake (exit 75 if none does; one notice per waiting phase). Rows of the release train, rollout, test-server and rollback always run on the own server (`server-a`), never on pick-host: the supervisor starts these rows with `launch --host server-a --slot test` (one extra slot, see "Extra slot for a test"). The template `templates/server/wave-plan.md` is unchanged; add the column by hand. Adding it to a plan with approved rows changes every row, so run `sf-status wake fast-forward` once right after adding it, as for the `base` column.

Commands that take the host:

- `sf-status prepare --host <name> --project <name> --short <short> --branch <branch> [--base <base>]` creates the worktree `<folder>-<short>` on that server and prints its path (without `--host`: here).
- `sf-status launch ... --host <name>` starts the strand there.
- `sf-status deliver --host <name> ...` overrides the host of a follow-up; by default it goes to the host of the strand's start event.
- `sf-status export --project <name> --since <n> --clone <clone>` is what `server-a` runs over ssh on the workbench; `--clone` lets the workbench find the strand worktrees named after the clone path `server-a` knows (for example a symlink), even when the project is registered there under its real folder; `sf-status arrived` is a hidden helper used the same way (it checks over ssh whether a follow-up arrived).

### Memory brake

Before a strand starts, `launch` reads `MemAvailable` of the target server. Below `min_free_gb` (8 GB) it starts nothing and exits with 75: that is waiting, not an error, the supervisor tries again on the next run. Each accepted start reserves 5 GB for 10 minutes, so two simultaneous starts cannot both take the last free memory. If the memory cannot be read (empty or unreadable answer, ssh timeout), `launch` also starts nothing (message "cannot read free memory of <host>", exit 75) and the status board shows "unknown". `heavy-run.sh` waits for `min_free_gb` as well as for a free slot, says "waiting for free memory" once, and does not block when it cannot read `/proc/meminfo`. A waiting row (memory or slot) raises `memory:<short>` as soon as a server it may use has both, and again every 20 minutes while it still waits.

### Cleanup

The cron run removes what finished strands leave behind. It applies to every role, also a local installation, and to every reachable workbench.

**Containers.** Only containers whose compose project equals `<project>-<short>` or starts with `<project>-<short>-` are touched; if several strands match, the longest name wins, and only that strand's state counts (state is its last start or report event; `done` and `blocked` mean finished). Also removed are testcontainers ryuk containers (image `testcontainers/ryuk`) older than 2 hours. The command is `docker rm -f -v`: anonymous volumes of the container go with it, named volumes stay. Foreign containers are never touched. This relies on the compose project name being the worktree folder name `<project>-<short>`, which holds when the basename of the project folder equals the project name. If your stack names its compose project differently, nothing is removed.

**Images and build cache.** After the containers:

- Images of a finished strand: tags equal to `<project>-<short>` or starting with `<project>-<short>-` (same matching as for containers).
- Test builds `X.Y.Z-test.N`: per repository and version only the highest `N` stays.
- Build cache older than 72 hours is pruned; after images were removed, dangling images are pruned too.

Never removed: release tags, the tag `probe`, tags the cleanup does not know, and every image that a remaining container (also a stopped one) uses. Images are removed with `docker rmi`, never forced.

### Workbench unreachable

The notice "workbench unreachable" (after 2 failed pickups in a row) means: check `ssh <ssh-target> sf-status config name` by hand, the network, disk and memory of `server-b`. Strands there keep running; their events arrive when the pickup works again (`export` reports a reset if the event file there shrank, and `server-a` then reads it from the start without duplicates). Until then the board shows the last known state.

### Way back

Remove the `workbenches` entry from the configuration and empty the `server` column: everything runs locally as before. Let running strands on `server-b` finish first, or fetch them with `sf-status export`; their events stay in the event file on `server-a` (field `host`). `server-b` itself is not touched.

Skills and rules outside this repository (for example project skills that start strands or roll out versions) are adapted separately; this guide does not change them.

## Docker data on a data disk

A main server (`server.role` = `main`) keeps Docker's data (`data-root`) on its own data disk, not on the system disk: images, build cache and volumes of many strands fill the system disk quickly and stop the server. Workbenches and local installations keep the default `/var/lib/docker`.

On a main server, `sf-status run` warns once with a notice "Docker data on the system disk" when `docker info` reports a root directory on the same disk as `/`. The warning is rearmed when the data has moved and later moves back. Without `"role": "main"` in the `server` section nothing is checked.

Move Docker's data (as admin; no strand with containers may be running, let them finish first):

1. `sudo systemctl stop docker docker.socket`
2. `sudo rsync -aHAX /var/lib/docker/ <data-disk>/docker/`
3. Set the root in `/etc/docker/daemon.json` (merge with existing keys): `{"data-root": "<data-disk>/docker"}`
4. `sudo systemctl start docker`
5. Check: `docker info --format '{{.DockerRootDir}}'` prints `<data-disk>/docker`, and `docker images` lists the images.

Way back: stop Docker (as in step 1), remove `daemon.json` (or the `data-root` key), start Docker. `/var/lib/docker` stays in place until you have accepted the move; delete it only after that.

## Switching off

You can stop the server layer at any time; variant A and the hooks keep working.

- Pause only the supervisor: create the file `<state-dir>/supervisor/pause`. Delete it to continue.
- Stop everything: set `server.enabled` to `false` in `~/.claude/software-factory.json`. From the next cron run `sf-status run` only writes "server mode disabled" to the log.
- Optional: remove the cron line with `crontab -e`.
- Running strands are not stopped by this. End them with `tmux kill-session -t <project>-<short>` if you want that.
- Finished strands (done or blocked) keep their tmux pane open but no longer count toward the strand slots (`max_strands`). Close a pane with `tmux kill-session -t <project>-<short>` once its report has been read and nothing waits for you; a strand whose acceptance or decision is still yours stays open (its report on `IN PROGRESS`).

## Security limits

- **Permissions.** Strands and the supervisor run with `claude --permission-mode auto`, with the model named explicitly. Never `--dangerously-skip-permissions`. Permission prompts of other sessions are not approved by any session.
- **Deny list.** `<plugin-dir>/templates/server/settings.json` is a deny list for the work user (push to `main` or `release/*`, force push, `--no-verify` on push and commit, `git reset --hard`, `git clean`, forced `rm`). Add its entries to the `settings.json` of the work user, with `<state-dir>` replaced by the absolute state folder (`sf-status config state_dir`). It is a **best-effort** list: patterns can be bypassed by other wording.
- **What each guard does.** The pre-push hook (step 6) only scans for secrets; it does not stop a push to `main`, and `git push --no-verify` skips it (which is why that flag is on the deny list). What actually stops a push to a protected branch is the protection of the remote: branch protection on GitHub, or the `update` hook of the bare remote (section "Remotes without GitHub access"). Without one of them nothing prevents it.
- **Approval.** Only your quote in the wave plan approves a strand. The supervisor never invents an approval.
- **Secrets.** Never put secrets into start files, notices, reports or the wave plan. Use the environment or the key store of the work user. Wake triggers and supervisor prompts contain only fixed words and ids, never free text from events.
- **No root.** The work user has no `sudo`. Packages are installed by you, as admin, outside the session.
- **No automatic restart.** A stalled strand is reported exactly once; nothing restarts it for you.
- **Confidential data.** Keep customer data off the server; use test data.
- **Phone page.** The page is a private artifact of the logged-in account. Page text is treated as data (markers stripped, limited, cleaned of control characters), the page runs may only read and write the page database and upload images, and answers count only for items the event files already know. Never put secrets or paths into anything shown on the page. See "Phone page".

## Evidence from the acceptance run

The guide was followed on a fresh server (Ubuntu 24.04, x86, 4 vCPU, 8 GB) with a small sample application for time tracking: two strands on Sonnet, strand B starting after strand A, a question from B to the human, and an artificial stall. Every deviation from this guide was fixed in it. Excerpts, shortened:

Wave plan rows (approval quotes shortened):

```text
| a | Master data ...   | yes - "<quote>" | now                                      | feature/a | ...
| b | Time tracking ... | yes - "<quote>" | after report .../a.md starts with A DONE | feature/b | ...
```

`run.log` after the supervisor was switched on:

```text
<time> supervisor started, 3 triggers open      (approved:a, approved:b, safety)
<time> supervise: ok                            (a launched; b not, "A DONE" missing)
<time> supervisor started, 2 triggers open      (done:a, answer:supervisor-1; b launched)
<time> supervisor started, 1 triggers open      (stall:probe; only noted)
<time> supervisor started, 2 triggers open      (answer:b-1, done:b)
```

Event lines (shortened):

```text
{"kind": "stall", "minutes": 6, "strand": "probe", ...}
{"kind": "question", "id": "b-1", "strand": "b", "question": "When a booking would exceed the remaining budget ...", "recommendation": "Refuse ..."}
{"kind": "answer", "question_id": "b-1", "text": "<human's words>"}
{"kind": "report", "state": "done", "strand": "b", "text": "B DONE: 38 tests green, pushed feature/b"}
```

Report heads:

```text
A DONE
Status: master data implemented, pushed to origin feature/a (secret scan: no leaks).
Evidence: tests/test_master_data.py 17 passed; full suite via heavy-run 18 passed

B DONE
Status: time tracking implemented, pushed to origin feature/b.
Evidence: feature/a brought in via ff-only (the acceptance run predates the `base` column); full suite via heavy-run 38 passed
Decisions: over-budget booking refused, as the human answered question b-1
```

Status board at the end: both strands `done` with their branches, no open questions, the last supervisor runs with their triggers, and usage by model and by project (list-price equivalent).

What the run showed beyond the plan:

- The first strand stopped at a permission question for reading its start file outside the worktree. The stall check reported it exactly once after `stall_minutes`, the supervisor asked the human instead of answering the prompt, and nothing was restarted. The fix is step 7.8 (state folder in `additionalDirectories`).
- Strand B read the answer to its question from the event file itself and finished before the next supervisor run, so the supervisor did not deliver it (correctly: the strand was done). The delivery path `sf-status deliver` is covered by the tests, not by this run.
- Bare remote: a push to `main` was refused by the `update` hook, a clean feature push went through, a file with a fake key was stopped by the pre-push hook.

### Local steps dry run

The section "Local steps" was run on a second fresh server of the same class with the same sample application: one strand on Haiku with one local step (`mac-tests` in `AGENTS.md`), supervisor on, `stall_minutes` 5, `local_notice_hours` 1, the watcher on the local machine with a 30 s interval. Happy path, shortened:

```text
local_request <strand>-l1 mac-tests        (strand raised it, then reported waiting "local <strand>-l1")
watcher exit 10 after 23 s                 (the pending line on stdout)
local result ok "1 passed"                 (local session: fetch, worktree, ff-only to the commit, the AGENTS.md command)
supervisor trigger local:<strand>-l1       (next cron run, about 3 min)
delivered                                  (follow-up 1 in the strand's pane)
report done "<STRAND> DONE: mac-tests ok"  (under 20 s after delivery)
```

Negative cases, all as designed:

- An unknown step name ran nothing locally and ended as `failed` with "unknown step <name>".
- A commit that is not the head of `origin/<branch>` was refused with exit 1 and no event; a branch name starting with `-` was refused by the schema.
- A second request for a strand with an open one was refused, naming the open id; after `failed` the next id counted on (`-l2`). Withdrawing with `--state failed withdrawn` worked once, a second time it was refused.
- The watcher exited 11 on an ssh failure and 12 at its maximum duration, never 0.
- A strand waiting for `local <id>` was not stall-checked while the request was open (about one hour); a strand waiting for something else was. After `local_notice_hours` exactly one warning notice appeared for the request; once the result was in, it left the board (the event stays) and the stall check resumed (one `stall` event at the first cron run after `stall_minutes`; the supervisor judged it and restarted nothing).
- With no start file for a strand, `sf-status deliver` was refused and the supervisor noted it without retrying.

Deviations and their fixes: `sf-status deliver` reported "did not arrive" although a fast strand had answered and scrolled the pointer away (fixed: it watches the pane during its wait, 0.3.1); guide corrections (`adduser --disabled-password`, git identity of the work user, `git init --bare --initial-branch=main`, seeding `main` before protecting it, cron as a check, the `PATH` line, closing idle strand sessions). Environment only: stall checks cover live tmux sessions, so probe strands need one.

### Migration of an existing project

An existing project was moved onto variant B with local steps: a separate work user without sudo next to an admin user that keeps another project, a bare remote, a first real strand with two local steps, the supervisor switched on afterwards, the old path retired after acceptance.

Deviations and their fixes:

- The seed push of `main` and the working branch was blocked by the agent's rules and had to be typed by the human (section "Remotes without GitHub access", step 3).
- The working branch on the bare remote changed afterwards only by bundle and `git fetch`, because the project used a stricter `update` hook that allows only `feature/*` (step 6 there).
- `rsync` of an unversioned folder failed because its parent folder did not exist (`mkdir -p` first); `pkill -f <pattern>` over ssh also matched the own ssh shell.
- An answer in `/setup-workflow` that differed from the offered option was typed as the option only, and the declined files were created (type it as free text).
- Two local watchers for one project saw the same request (exactly one per project, section "Local steps").
- After `wake fast-forward` the supervisor did not start and `run.log` stayed quiet: it starts only with an open trigger (fixed wording in "Switching the supervisor on", step 4).
- A fresh local worktree needed the project's code generation before its build; removing it after the merge check was asked first, as a deletion.
- After a base sync by bundle the bare remote was current, but the project folder on the server still had the old working branch; a strand would have started without the newly committed spec and plan. Fixed by hand with a fast-forward there; the supervisor now fetches and starts from `origin/<base>` (section "Remotes without GitHub access", step 6).
- Stopping the old watcher with `kill` waited for its poll interval, because bash runs the trap only after a foreground `sleep` ends (fixed: the interval sleep runs in the background and is waited for).
- Prompt suggestions in the strand's input line looked like typed answers (note in "Viewing the state").

### Phone page acceptance

The phone page was accepted on a test server next to a running older control setup, with a new private test page (`page init`), project `proj-a`, `write_minutes` 5 and `read_minutes` 3, answers given on a phone. All nine checks passed; the older setup and its page showed no change during the whole run.

- Question, task, notice, image review (accepted and with remarks) and approval (approved with a plan commit `yes (human, <date>, page)`, rejected with reason) arrived as events with `source: page`.
- Two channels: a Watcher answer closed the card at the next write, the phone answer to the same question arrived at the next read as `ignored` (`already answered`, source `page`).
- Failures: with a page that does not exist, three failed writes gave one notice `Seite nicht beschreibbar` and three failed reads one notice `Antworten von der Seite kommen nicht an`; `run` kept running, and with the page restored both directions worked again without a further notice.
- Off: without `page.slug` no `claude` call and no new line in `page/calls.jsonl`; a Watcher answer worked as before.

Findings fixed during the run:
- The claude.ai frame refuses `confirm()`, so "Freigeben" was never sent (now a two-tap confirm inside the page).
- The read run skipped every document without `open: true`, which dropped dismissed notices (they carry no `open` field) and phone answers to items closed in the meantime (now it takes every document with page fields; closed items are deleted 24 hours after closing).
- A read run whose tool calls failed answered "nothing new", so the read notice never came (now it reports `result` and counts as failed).
- An unknown `page.model` falls back to `haiku` without a message; to provoke failures use a page that does not exist.

### Cut-over of a running project

A running project (`proj-a`, control setup on `server-a`, many strands over weeks) was moved from an older control setup to the Factory in stages: mirror, shadow run, seed, cut-over with a way back, then the coupled scripts. The old setup stayed the source of truth until the switch.

Mirror and shadow run:

- A wrapper in the old setup's own repo forwarded its commands (report, question, task, note, start, tomorrow, quota) to `sf-status`; a switch file turned it on per project, so it was deployed off first, then on. Mapping gaps found by review: the strand name `supervisor` is reserved in `sf-status` (old names pass unchanged), question ids that are not `<strand>-<n>` are skipped and logged, priorities map to `high`/`normal`/`low`.
- The shadow run wrote to a test page, with the supervisor off. Checks twice a day: events of both systems matched per strand and kind (118 events matched), no traceback, last state per strand equal. Known skips: automatic reports and image reviews written straight to the old page, notes to the supervisor while it was off.
- Seed: the wave plan carried only open rows (`ja` became `yes` verbatim); finished legacy rows were dropped, an unapproved row stayed parked. Running strands got a `start` and `report` event, open tasks were created with priority and `--why`.

Cut-over (one script, log kept, supervisor `nudge` on):

- Backups of state, config, settings and the old page HTML first; then the old cron lines were commented out, the supervisor switched on, `heavy_slots` raised, stale triggers moved aside, `wake fast-forward`.
- Way back: a prepared script restores the backups and the old cron lines from the saved crontab, and the old page is republished from the saved HTML. It was never run.
- The phone page was republished with the template into the existing artifact (capabilities kept), so the phone link did not change.
- The state directory had to be in `additionalDirectories` of the work user's `settings.json`, otherwise strands and supervisor stop at read prompts.

Step 8 acceptance: a question answered on the phone and one in the Watcher (`source` `page` and `watcher`), an approval committed on the planning branch, a strand report on the board, a plausible supervisor log, and the cost below.

Coupled scripts moved over: the plan pages script and its helper read `STATUS.md`, `attention.json` and the wave plan instead of the frozen old files (errors via `sf-status notice`; the next cron run was checked); the registry check reports with `sf-status report`; the skills and docs that named the old commands were rewritten after a text draft was approved.

Strands already running at the switch kept their old brief. Each got a pointer start file (`start/proj-a/<short>.md`), its tmux session was renamed to `<project>-<short>` (the Factory expects that name), and a follow-up asked it to also write `reports/proj-a/<short>.md` with `DONE` or `BLOCKED`.

Cost over 24 h (list-price equivalent): the old control setup with its page about 12 USD a day; with the Factory 5.0 USD (supervisor 16 runs 3.04, page 1.96). The separate plan-page job was unchanged.

Findings fixed during the run:
- A page write failed endlessly after `project remove` because the delta held only deletes of documents no longer listed, and the write prompt left them out, so no `db_write` was possible (now: if no op is left, no `db_write` and `written 0`; 0.10.1). Stale notices needed the same fix.
- `deliver` reported "undelivered" although the pointer had arrived: Claude Code uses the alternate screen, so tmux history is empty and in a 9-line window the pointer is visible for under a second, shorter than the 1 s poll. The session transcript is now accepted as proof, also before a resend (0.10.3).
- Question ids of the old setup that were not `<strand>-<n>` were not mirrored (the wrapper maps `<strand>-<n>`, others are logged).

Open after the run:
- Two sets of heavy-run locks (old and new) exist until the old strands have finished.
- Chat-started strands count against the strand slots (`max_strands`), contrary to the brief.
- Wave names are grouped case-sensitively on the page (cosmetic).
