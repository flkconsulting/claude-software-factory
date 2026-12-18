"""Shared pieces of the `sf-status devops ...` commands (extended by later tasks)."""
import json
import sys
from pathlib import Path

GIT_HOST = "dev.azure.com"
GIT_USERNAME = "flk-agent"


def require_main(cfg) -> None:
    """Devops commands run on the main server only; anything else exits with code 2."""
    if getattr(cfg, "role", "") != "main":
        print("sf-status: devops commands run only on the main server (role main); "
              f"this server has role {getattr(cfg, 'role', '')!r}", file=sys.stderr)
        raise SystemExit(2)


def _load_server():
    from .config import load_server_config
    return load_server_config()


def git_credential(settings, token, operation: str, stdin, stdout, stderr) -> int:
    """Git credential helper protocol: answer `get` for dev.azure.com; stdout carries only username/password."""
    request = {}
    for line in stdin.read().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            request[k] = v
    if operation != "get" or request.get("host", GIT_HOST) != GIT_HOST:
        return 0
    from .devops_client import DevopsError
    try:
        secret = token()
    except DevopsError as e:
        print(f"sf-status: {e}", file=stderr)
        return 1
    print(f"username={GIT_USERNAME}", file=stdout)
    print(f"password={secret}", file=stdout)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("devops", help="Azure DevOps helpers (main server only)")
    ds = p.add_subparsers(dest="devops_command", required=True)
    g = ds.add_parser("git-credential", help="git credential helper: prints username/password for dev.azure.com")
    g.add_argument("operation", choices=["get", "store", "erase"])
    g.add_argument("--project", required=True)
    pl = ds.add_parser("pull", help="mirror tickets and versions into planning/TICKETS.md and RELEASES.md")
    pl.add_argument("--project", required=True)
    pl.add_argument("--force", action="store_true", help="overwrite a hand-edited TICKETS.md")
    cr = ds.add_parser("create", help="own-org only: create a Bug or User Story in state New, prints T-<id>")
    cr.add_argument("--project", required=True)
    cr.add_argument("--kind", required=True, choices=["bug", "feature"])
    cr.add_argument("--title", required=True)
    cr.add_argument("--source", default=None)
    st = ds.add_parser("state", help="record a factory state of a ticket (customer: local store only; "
                                     "own-org: in-progress | in-train on the board)")
    st.add_argument("nr", help="ticket number T-<id>")
    st.add_argument("state", help="in-progress | in-train | shipped (own-org: only in-progress | in-train)")
    st.add_argument("--project", required=True)
    cm = ds.add_parser("comment", help="post an assessment (understanding, approach, risks, effort) as a new comment")
    cm.add_argument("nr", help="ticket number T-<id>")
    cm.add_argument("file", help="Markdown file with the four sections")
    cm.add_argument("--project", required=True)
    cx = ds.add_parser("context", help="print the context of a ticket or the tree of an epic (read-only; "
                                       "runs in the clone, no server config needed)")
    cx.add_argument("nr", nargs="?", default=None, help="ticket number T-<id>")
    cx.add_argument("--epic", type=int, default=None, help="epic id: print the tree epic, features, stories")
    cx.add_argument("--folder", default=".", help="repository with .factory/devops.json")
    pn = ds.add_parser("plan", help="show what apply would create or change for a decomposition file "
                                    "(read-only; runs in the clone, no server config needed)")
    pn.add_argument("file", help="decomposition file (Markdown) inside the repository")
    pn.add_argument("--folder", default=".", help="repository with .factory/devops.json")
    ap = ds.add_parser("apply", help="create and change work items from a shown plan (own terminal only; "
                                     "runs in the clone, no server config needed)")
    ap.add_argument("file", help="decomposition file (Markdown) inside the repository")
    ap.add_argument("--plan", required=True, help="plan checksum shown by `plan`")
    ap.add_argument("--overwrite", action="append", default=[], metavar="ID:FIELDREF",
                    help="write a field although the customer changed it (asked again)")
    ap.add_argument("--folder", default=".", help="repository with .factory/devops.json")
    hk = ds.add_parser("hook", help="git hooks of the customer clone (no server config needed)")
    hs = hk.add_subparsers(dest="hook_command", required=True)
    hc = hs.add_parser("commit-msg", help="check a commit message file for internals")
    hc.add_argument("file")
    hs.add_parser("pre-commit", help="check staged planning files (docs/**/*.md, decomposition file) for calculation data")
    hs.add_parser("pre-push", help="check branch names and messages of the commits to push (stdin: git pre-push lines)")
    hi = hs.add_parser("install", help="install commit-msg, pre-commit and pre-push hooks into a clone")
    hi.add_argument("--folder", required=True)
    pr = ds.add_parser("pr", help="pull requests: draft first, publish only after the owner's approval")
    ps = pr.add_subparsers(dest="pr_command", required=True)
    c = ps.add_parser("create", help="create a draft PR (customer: to main with an AB# link; own-org: to --target)")
    c.add_argument("--source", required=True, help="source branch")
    c.add_argument("--ticket", default=None, help="ticket number T-<id> (customer: required; own-org: optional)")
    c.add_argument("--target", default=None, help="own-org: version branch feature/vX.Y (required); customer: not allowed")
    c.add_argument("--title", required=True)
    c.add_argument("--body-file", required=True)
    c.add_argument("--project", required=True)
    for name, text in (("status", "votes, open threads and pipeline of a PR"),
                       ("publish", "publish a draft PR after the owner's approval")):
        x = ps.add_parser(name, help=text)
        x.add_argument("pr_id", type=int)
        x.add_argument("--project", required=True)
    r = ps.add_parser("reply", help="reply in a PR thread")
    r.add_argument("pr_id", type=int)
    r.add_argument("thread_id", type=int)
    r.add_argument("file")
    r.add_argument("--project", required=True)


def _settings_of(project):
    """DevopsSettings of a project, parsed now. ValueError names the field."""
    from pathlib import Path
    from . import devops_settings
    base = devops_settings.read_repo_data(project.folder, missing_ok=True)
    repo_mode, register_mode = base.get("mode"), (project.devops or {}).get("mode")
    if repo_mode is not None and register_mode is not None and repo_mode != register_mode:
        # the hooks see only the repo file: both sources must agree on what the customer may see
        raise ValueError("devops.mode differs between .factory/devops.json and the project register")
    if repo_mode == "own-org" and register_mode is None:  # a checked-in file alone must not lift the filter
        raise ValueError("devops.mode own-org in .factory/devops.json needs the same mode in the project register")
    return devops_settings.parse({**base, **project.devops}, Path.home(), folder=Path(project.folder))


def check_layout(project) -> str | None:
    """Reason if the planning folder lies inside the repository (operational files stay outside), else None."""
    import os
    from pathlib import Path
    from . import planning
    pdir = Path(os.path.realpath(planning.planning_dir(project)))
    folder = Path(os.path.realpath(project.folder))
    if pdir == folder or folder in pdir.parents:
        return "wave_plan must be an absolute path outside the repository"
    return None


def _client_for(settings):
    from . import devops_auth
    from .devops_client import DevopsClient, UrllibTransport
    transport = UrllibTransport()
    return DevopsClient(settings, devops_auth.make_token(settings, transport), transport)


def wake_client_for(project):
    """Client for the wake-up check of one project (settings errors raise ValueError, caught by the caller)."""
    return _client_for(_settings_of(project))


def _find_mirror_project(cfg, name: str):
    """Project with ticket source azure-devops, or None (message printed)."""
    from . import projects
    project = next((p for p in projects.load(cfg.state_dir) if p.name == name), None)
    if project is None:
        print(f"sf-status: project {name!r} is not registered", file=sys.stderr)
        return None
    if project.ticket_source != "azure-devops":
        print(f"sf-status: project {name!r} has ticket source {project.ticket_source!r}; "
              "devops commands only work with azure-devops", file=sys.stderr)
        return None
    reason = check_layout(project)
    if reason:
        print(f"sf-status: project {name!r}: {reason}", file=sys.stderr)
        return None
    return project


def pull_project(cfg, project, now, force: bool = False, client_factory=None) -> int:
    """One mirror run with exit codes: 0 ok, 1 network/API, 2 settings, 3 hand edit."""
    from . import devops_pull
    from .devops_client import DevopsError
    try:
        settings = _settings_of(project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        devops_pull.update_health(cfg.state_dir, project.name, False)
        return 2
    try:
        client = (client_factory or _client_for)(settings)
        result = devops_pull.pull(project, settings, client, cfg.state_dir, now, force=force)
    except DevopsError as e:
        print(f"sf-status: devops pull failed: {e}", file=sys.stderr)
        devops_pull.update_health(cfg.state_dir, project.name, False)
        return 1
    except OSError as e:
        print(f"sf-status: devops pull failed: {type(e).__name__}", file=sys.stderr)
        devops_pull.update_health(cfg.state_dir, project.name, False)
        return 1
    devops_pull.update_health(cfg.state_dir, project.name, True, result.notes)
    if "hand-edit" in result.notes and not force:
        print("sf-status: TICKETS.md was edited by hand; nothing written (use --force to overwrite)", file=sys.stderr)
        return 3
    print(f"pulled {result.tickets} tickets, {'changed' if result.changed else 'unchanged'}")
    return 0


def comment_project(cfg, project, nr: str, path: str, client_factory=None) -> int:
    """Post the assessment file as a new comment: 0 sent, 1 rejected or failed, 2 usage/unknown ticket."""
    import re
    from . import devops_guard, planning
    from .devops_client import DevopsError
    m = re.fullmatch(r"T-(\d+)", nr or "")
    table = planning.load_tickets(project)
    if m is None or table is None or nr not in {t.nr for t in table.rows}:
        print(f"sf-status: {nr!r} is not a ticket of the mirrored TICKETS.md of {project.name!r}", file=sys.stderr)
        return 2
    try:
        text = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError) as e:
        print(f"sf-status: cannot read {path}: {type(e).__name__}", file=sys.stderr)
        return 2
    try:
        settings = _settings_of(project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    reasons = devops_guard.check_assessment(text, settings.language)
    if not settings.own_org:  # own-org: no customer in the loop, D-/Q-/F- numbers are fine
        reasons += devops_guard.check_internals(text)
    if reasons:
        print("sf-status: comment rejected, nothing sent:", file=sys.stderr)
        for r in reasons:
            print(f"  - {r}", file=sys.stderr)
        return 1
    try:
        (client_factory or _client_for)(settings).add_comment(int(m.group(1)), devops_guard.render_comment(text, settings.language))
    except DevopsError as e:
        print(f"sf-status: devops comment failed: {e}", file=sys.stderr)
        return 1
    print(f"commented on {nr}")
    return 0


OWN_ORG_STATES = {"in-progress": "In Progress", "in-train": "In Train"}


def create_project(cfg, project, args, client_factory=None) -> int:
    """Create an item (own-org only): 0 created (prints T-<id>), 1 network/API, 2 usage/settings."""
    from .devops_client import DevopsError
    try:
        settings = _settings_of(project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    if not settings.own_org:
        print("sf-status: devops create works only with mode own-org", file=sys.stderr)
        return 2
    try:
        new_id = (client_factory or _client_for)(settings).create_own_item(args.kind, args.title, args.source)
    except DevopsError as e:
        print(f"sf-status: devops create failed: {e}", file=sys.stderr)
        return 1
    print(f"T-{new_id}")
    return 0


def own_org_state(project, nr: str, state: str, client_factory=None) -> int | None:
    """own-org `state`: 0 set, 1 network/API, 2 usage. None when the project is not own-org (customer path)."""
    import re
    from .devops_client import DevopsError
    try:
        settings = _settings_of(project)
    except ValueError as e:
        raw = getattr(project, "devops", None)
        if isinstance(raw, dict) and raw.get("mode") == "own-org":  # never fall back to the local store
            print(f"sf-status: {e}", file=sys.stderr)
            return 2
        return None  # customer `state` never needed settings; keep it working without them
    if not settings.own_org:
        return None
    m = re.fullmatch(r"T-(\d+)", nr or "")
    if m is None or state not in OWN_ORG_STATES:
        print("sf-status: own-org accepts a ticket T-<id> and only the states in-progress or in-train",
              file=sys.stderr)
        return 2
    try:
        (client_factory or _client_for)(settings).set_state(int(m.group(1)), OWN_ORG_STATES[state])
    except DevopsError as e:
        print(f"sf-status: devops state failed: {e}", file=sys.stderr)
        return 1
    print(f"{nr}: {state}")
    return 0


def pr_project(cfg, project, args, client_factory=None) -> int:
    """PR subcommands: 0 ok, 1 refused or failed, 2 usage/settings/unknown target."""
    from . import devops_pr
    from .devops_client import DevopsError
    try:
        settings = _settings_of(project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    try:
        client = (client_factory or _client_for)(settings)
        cmd = args.pr_command
        if cmd == "create":
            got = devops_pr.create(project, client, args.source, args.ticket, args.title, Path(args.body_file),
                                   target=getattr(args, "target", None))
            if isinstance(got.get("pullRequestId"), int):
                devops_pr.record(cfg.state_dir, project.name, client, got["pullRequestId"], source=args.source)
            print(f"created draft PR {got.get('pullRequestId')}")
        elif cmd == "status":
            st = devops_pr.status(client, args.pr_id)
            print(f"votes: {st.votes}\nopen threads: {st.open_threads}\npipeline: {st.pipeline}")
        elif cmd == "publish":
            devops_pr.publish(project, client, args.pr_id)
            print(f"published PR {args.pr_id}")
        else:
            devops_pr.reply(client, args.pr_id, args.thread_id, Path(args.file))
            print(f"replied in thread {args.thread_id}")
    except devops_pr.PrError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return e.code
    except DevopsError as e:
        print(f"sf-status: devops pr {args.pr_command} failed: {e}", file=sys.stderr)
        return 1
    return 0


def _print_reasons(what: str, reasons) -> None:
    print(f"sf-status: {what} blocked, internal information must not reach the customer:", file=sys.stderr)
    for r in reasons:
        print(f"  - {r}", file=sys.stderr)


def _hook_mode(folder) -> str | None:
    """Mode of the clone for the hooks, or None after printing why the check is blocked (fail closed)."""
    from . import devops_hooks
    try:
        return devops_hooks.repo_mode(Path(folder) if folder is not None else devops_hooks.toplevel())
    except ValueError as e:
        print(f"sf-status: {e}; check blocked", file=sys.stderr)
        return None


def hook_commit_msg(path: str, folder=None) -> int:
    """0 clean or mode own-org, 1 blocked, unreadable or mode unknown (fail closed)."""
    from . import devops_hooks
    mode = _hook_mode(folder)
    if mode != "customer":
        return 0 if mode == "own-org" else 1
    try:
        text = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError) as e:
        print(f"sf-status: cannot read {path}: {type(e).__name__}", file=sys.stderr)
        return 1
    reasons = devops_hooks.check_commit_message(devops_hooks.strip_git_comments(text))
    if reasons:
        _print_reasons("commit", reasons)
        return 1
    return 0


def hook_pre_commit(git=None, folder=None) -> int:
    """0 clean or mode own-org, 1 blocked, git failed or mode unknown (fail closed)."""
    import subprocess
    from . import devops_hooks
    mode = _hook_mode(folder)
    if mode != "customer":
        return 0 if mode == "own-org" else 1

    def run_git(args):
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout

    git = git or run_git
    try:
        paths = [x for x in git(["diff", "--cached", "-z", "--name-only", "--diff-filter=ACMR"]).split("\0") if x]
        reasons = devops_hooks.check_files(paths, lambda p: git(["show", f":{p}"]))
    except (OSError, UnicodeDecodeError, subprocess.CalledProcessError) as e:
        print(f"sf-status: pre-commit check failed: {type(e).__name__}", file=sys.stderr)
        return 1
    if reasons:
        _print_reasons("commit", reasons)
        return 1
    return 0


def hook_pre_push(stdin, git=None, folder=None) -> int:
    """0 clean or mode own-org, 1 blocked, git failed or mode unknown (fail closed)."""
    import subprocess
    from . import devops_hooks
    lines = stdin.read().splitlines()  # read all input first: git writes it whatever the mode
    mode = _hook_mode(folder)
    if mode is None:
        return 1

    def run_git(args):
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout

    git = git or run_git
    refs = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 3:
            refs.append((parts[0], parts[1], parts[2]))
        elif len(parts) == 2:
            refs.append((parts[0], parts[1]))
    try:
        switch = devops_hooks.check_mode_switch(refs, git, mode)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"sf-status: pre-push mode check failed ({type(e).__name__}); check blocked", file=sys.stderr)
        return 1
    if switch:
        print("sf-status: push blocked, only the owner switches devops.mode, by hand outside the factory:",
              file=sys.stderr)
        for r in switch:
            print(f"  - {r}", file=sys.stderr)
        return 1
    if mode == "own-org":
        return 0
    try:
        reasons = devops_hooks.check_push(refs, git)
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"sf-status: pre-push check failed: {type(e).__name__}", file=sys.stderr)
        return 1
    if reasons:
        _print_reasons("push", reasons)
        return 1
    return 0


NO_SCAN = ("no secret scan before a push: the hooks folder needs an executable pre-push that runs gitleaks "
           "(template: templates/git-hooks/pre-push in the plugin)")


def hook_install(folder: str) -> int:
    """0 installed (foreign hooks reported on stderr), 2 not a git clone or hooks folder outside .git."""
    import subprocess
    from . import devops_hooks
    try:
        done = devops_hooks.install(Path(folder))
        foreign = devops_hooks.skipped(Path(folder))
    except devops_hooks.HooksPathError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        if devops_hooks.no_scan(Path(folder)):
            print(f"sf-status: {NO_SCAN}", file=sys.stderr)
        return 2
    except (OSError, subprocess.CalledProcessError):
        print(f"sf-status: {folder} is not a git clone", file=sys.stderr)
        return 2
    for p in done:
        print(f"installed {p}")
    for p in foreign:
        print(f"sf-status: kept foreign hook {p}; the check is not active for it", file=sys.stderr)
    if devops_hooks.no_scan(Path(folder)):
        print(f"sf-status: {NO_SCAN}", file=sys.stderr)
    return 0


def context_client(settings):
    return _client_for(settings)


def context_command(args) -> int:
    """0 printed, 1 network/API, 2 settings or usage."""
    import re
    from . import devops_context, devops_settings
    from .devops_client import DevopsError
    m = re.fullmatch(r"T-(\d+)", args.nr or "")
    if (m is None) == (args.epic is None):
        print("sf-status: give either a ticket number T-<id> or --epic <id>", file=sys.stderr)
        return 2
    try:
        settings = devops_settings.load_repo(Path(args.folder))
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    try:
        client = context_client(settings)
        text = (devops_context.render_ticket(client, int(m.group(1)), settings) if m
                else devops_context.render_epic(client, args.epic, settings))
    except DevopsError as e:
        print(f"sf-status: devops context failed: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(text)
    return 0


def _plan_inputs(args):
    """(folder, settings, rel_path, decomposition, evidence); ValueError carries the message for the user."""
    from . import devops_settings, devops_zerlegung
    folder = Path(args.folder).resolve()
    settings = devops_settings.load_repo(folder)
    path = (folder / args.file).resolve()  # relative to --folder; absolute paths stay as given
    try:
        rel_path = path.relative_to(folder).as_posix()
    except ValueError:
        raise ValueError("the decomposition file must lie inside the repository") from None
    try:
        decomp = devops_zerlegung.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"cannot read {args.file}: {type(e).__name__}") from None
    except devops_zerlegung.ZerlegungError as e:
        raise ValueError(f"{args.file}: {e}") from None
    try:
        evidence = devops_zerlegung.load_evidence(folder)
    except OSError as e:
        raise ValueError(f"cannot read {devops_zerlegung.EVIDENCE}: {type(e).__name__}") from None
    except ValueError:
        raise ValueError(f"{devops_zerlegung.EVIDENCE} is not valid JSON") from None
    return folder, settings, rel_path, decomp, evidence


def plan_command(args) -> int:
    """0 plan shown, 1 network/API, 2 file or settings."""
    from . import devops_plan
    from .devops_client import DevopsError
    try:
        _, settings, rel_path, decomp, evidence = _plan_inputs(args)
        client = context_client(settings)
        plan = devops_plan.compute(rel_path, decomp, evidence, client, settings)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    except DevopsError as e:
        print(f"sf-status: devops plan failed: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(devops_plan.render(plan))
    return 0


def apply_command(args, stdin=None, stdout=None) -> int:
    """0 done (also when declined), 1 network/API, 2 usage, terminal, file, settings or changed plan."""
    from . import devops_apply
    from .devops_client import DevopsError
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        tty = stdin.isatty() and stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    if not tty:
        print("sf-status: apply needs your own terminal; run it there yourself", file=sys.stderr)
        return 2
    overwrite = set()
    for raw in args.overwrite:
        wid, sep, ref = raw.partition(":")
        if not (sep and wid.isdigit() and ref):
            print(f"sf-status: --overwrite needs <id>:<fieldref>, got {raw!r}", file=sys.stderr)
            return 2
        overwrite.add((int(wid), ref))
    result = None
    try:
        folder, settings, rel_path, _, _ = _plan_inputs(args)
        client = context_client(settings)
        result = devops_apply.apply(folder, rel_path, args.plan, client, settings, overwrite,
                                    lambda q: devops_apply.confirm(stdin, stdout, q))
    except (ValueError, devops_apply.ApplyError) as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    except DevopsError as e:
        print(f"sf-status: devops apply failed: {e}; ids written so far are in the file and in "
              f"{'.factory/devops-zerlegung.json'}", file=sys.stderr)
        return 1
    print(f"created {len(result.created)}, updated {len(result.updated)}, skipped {len(result.skipped)}")
    for line in result.skipped:
        print(f"skipped {line}")
    for wid in result.reassess:
        print(f"#{wid}: assessed \u2013 reassessment needed (the server shows a notice after the next pull)")
    return 0


def run(args) -> int:
    from . import devops_auth, devops_pull, effects
    from .devops_client import UrllibTransport
    if args.devops_command == "hook":  # runs in the customer clone, independent of the server config
        if args.hook_command == "commit-msg":
            return hook_commit_msg(args.file)
        if args.hook_command == "pre-commit":
            return hook_pre_commit()
        if args.hook_command == "pre-push":
            return hook_pre_push(sys.stdin)
        return hook_install(args.folder)
    if args.devops_command == "context":  # runs in the customer clone (role local), no server config
        return context_command(args)
    if args.devops_command == "plan":  # same: runs in the clone
        return plan_command(args)
    if args.devops_command == "apply":  # same: runs in the clone, own terminal
        return apply_command(args)
    try:
        cfg = _load_server()
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    require_main(cfg)
    if args.devops_command == "pull":
        project = _find_mirror_project(cfg, args.project)
        return 2 if project is None else pull_project(cfg, project, effects.now(), args.force)
    if args.devops_command == "comment":
        project = _find_mirror_project(cfg, args.project)
        return 2 if project is None else comment_project(cfg, project, args.nr, args.file)
    if args.devops_command == "pr":
        project = _find_mirror_project(cfg, args.project)
        return 2 if project is None else pr_project(cfg, project, args)
    if args.devops_command == "create":
        project = _find_mirror_project(cfg, args.project)
        return 2 if project is None else create_project(cfg, project, args)
    if args.devops_command == "state":
        project = _find_mirror_project(cfg, args.project)
        if project is None:
            return 2
        done = own_org_state(project, args.nr, args.state)
        if done is not None:
            return done
        try:
            devops_pull.set_factory_state(cfg.state_dir, args.project, args.nr, args.state)
        except ValueError as e:
            print(f"sf-status: {e}", file=sys.stderr)
            return 2
        print(f"{args.nr}: {args.state}")
        return 0
    from pathlib import Path
    from . import devops_settings, projects
    project = next((p for p in projects.load(cfg.state_dir) if p.name == args.project), None)
    if project is None or project.ticket_source != "azure-devops":
        print(f"sf-status: project {args.project!r} is not registered with ticket source azure-devops",
              file=sys.stderr)
        return 1
    try:
        settings = devops_settings.parse(project.devops, Path.home(), folder=Path(project.folder))
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    token = devops_auth.make_token(settings, UrllibTransport())
    return git_credential(settings, token, args.operation, sys.stdin, sys.stdout, sys.stderr)


def _fail(cfg, project) -> None:
    from . import devops_pull
    try:
        devops_pull.update_health(cfg.state_dir, project.name, False)
    except Exception:  # the health file must not hide the real failure
        pass


def run_scheduled(cfg, items, now, log, client_factory=None) -> None:
    """Pull of every azure-devops project that is due (interval_minutes); main server only; never raises."""
    if getattr(cfg, "role", "") != "main":
        return
    from . import devops_pull
    from .devops_client import DevopsError
    for project in items:
        if project.ticket_source != "azure-devops":
            continue
        try:
            settings = _settings_of(project)
            marker = devops_pull._store(cfg.state_dir, project.name).with_suffix(".pulled")
            try:
                if now.timestamp() - marker.stat().st_mtime < settings.interval_minutes * 60:
                    continue
            except OSError:
                pass
            result = devops_pull.pull(project, settings, (client_factory or _client_for)(settings), cfg.state_dir, now)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(now.strftime("%Y-%m-%dT%H:%M:%SZ") + "\n", encoding="utf-8")
            devops_pull.update_health(cfg.state_dir, project.name, True, result.notes)
            if "hand-edit" in result.notes:
                log(cfg.state_dir, f"devops pull {project.name}: TICKETS.md edited by hand, nothing written")
            elif result.changed:
                log(cfg.state_dir, f"devops pull {project.name}: {result.tickets} tickets, changed")
        except DevopsError as e:
            _fail(cfg, project)
            log(cfg.state_dir, f"devops pull {project.name} failed: {e}")
        except Exception as e:  # a failing mirror must not stop the run
            _fail(cfg, project)
            log(cfg.state_dir, f"devops pull {project.name} failed: {type(e).__name__}")
