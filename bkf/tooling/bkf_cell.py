"""Build and report the warm cell templates of a repository at its HEAD.

`build` makes the template of each agent in the repository's `cell` section unless it already exists, so the first
launch does not pay for it, and prints whether each was built or present. `status` reports whether each template
exists, without building anything.
"""

import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone

import unit_cell
import unit_cell_template
from unit_errors import RunError

OK, USAGE, ERROR = 0, 2, 3
LOG_ROOT = "~/.cache/bkf/cell-build"
AGENTS = unit_cell.AGENT_KITS
PROG = "bkf cell"


def _head_tree(checkout):
    result = subprocess.run(
        ["git", "-C", checkout, "rev-parse", "--verify", "HEAD^{tree}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RunError(result.stderr.strip() or f"not a git checkout with a HEAD: {checkout}")
    return result.stdout.strip()


def _declared(checkout):
    tree = _head_tree(checkout)
    return tree, unit_cell.cell_config(checkout, tree)


def _agents(config, agent):
    if agent is None:
        return list(config["agents"])
    if agent not in config["agents"]:
        raise RunError(f"cell.agents does not list {agent}: {config['agents']}")
    return [agent]


def _build(args):
    checkout = os.path.abspath(args.repo)
    tree, config = _declared(checkout)
    if config is None:
        print("cell: not declared", file=sys.stderr)
        return USAGE
    log_dir = os.path.join(
        os.path.expanduser(LOG_ROOT), datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    )
    os.makedirs(log_dir, exist_ok=True)
    for agent in _agents(config, args.agent):
        tag = unit_cell_template.template_tag(checkout, tree, config, agent)
        present = unit_cell_template.template_exists(tag)
        unit_cell_template.ensure_template(checkout, tree, config, agent, log_dir)
        print(f"template: {tag} ({'present' if present else 'built'})")
    print(f"logs: {log_dir}")
    return OK


def _status(args):
    checkout = os.path.abspath(args.repo)
    tree, config = _declared(checkout)
    if config is None:
        print("cell: not declared")
        return OK
    for agent in config["agents"]:
        tag = unit_cell_template.template_tag(checkout, tree, config, agent)
        state = "present" if unit_cell_template.template_exists(tag) else "missing"
        print(f"template: {tag} ({state})")
    return OK


def _parser():
    parser = argparse.ArgumentParser(prog=PROG, description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="build the warm templates of the repository's HEAD",
                                description="build the warm templates of the repository's HEAD, unless present")
    build.add_argument("--repo", default=".", metavar="DIR", help="repository to build for (default: current)")
    build.add_argument("--agent", choices=AGENTS, help="build only the template of this agent")
    status = commands.add_parser("status", help="report whether the warm templates of HEAD exist",
                                 description="report whether the warm templates of the repository's HEAD exist")
    status.add_argument("--repo", default=".", metavar="DIR", help="repository to report on (default: current)")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    handlers = {"build": _build, "status": _status}
    try:
        return handlers[args.command](args)
    except (OSError, RunError) as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
