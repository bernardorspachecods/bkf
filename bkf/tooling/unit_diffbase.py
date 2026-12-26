import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from unit_errors import RunError


def _git(checkout, args, env):
    return subprocess.run(
        ["git", "-C", str(checkout)] + list(args),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        env=env,
    )


def _copy_index_with_its_time(source, target):
    try:
        with open(source, "rb") as original, open(target, "wb") as copy:
            shutil.copyfileobj(original, copy)
            written = os.fstat(original.fileno())
    except FileNotFoundError:
        return
    os.utime(target, ns=(written.st_atime_ns, written.st_mtime_ns))


def snapshot_tree(checkout):
    env = os.environ.copy()
    try:
        root_result = _git(checkout, ["rev-parse", "--show-toplevel", "--git-path", "index"], env)
    except OSError as error:
        raise RunError("cannot snapshot the checkout {0}".format(checkout)) from error
    if root_result.returncode != 0:
        raise RunError("cannot snapshot the checkout {0}".format(checkout))
    top, index = root_result.stdout.splitlines()
    repo_root = Path(top).resolve()
    temporary_directory = Path(tempfile.gettempdir()).resolve()
    try:
        temporary_directory.relative_to(repo_root)
        temporary_directory = repo_root.parent
    except ValueError:
        pass
    try:
        descriptor, index_path = tempfile.mkstemp(
            prefix="bkf-unit-index.", dir=str(temporary_directory)
        )
    except OSError as error:
        raise RunError("cannot snapshot the checkout {0}".format(checkout)) from error
    try:
        os.close(descriptor)
        os.unlink(index_path)
    except OSError as error:
        try:
            os.unlink(index_path)
        except OSError:
            pass
        raise RunError("cannot snapshot the checkout {0}".format(checkout)) from error
    env["GIT_INDEX_FILE"] = index_path
    try:
        _copy_index_with_its_time(Path(checkout) / index, index_path)
        result = _git(checkout, ["read-tree", "--reset", "HEAD"], env)
        if result.returncode != 0:
            raise RunError("cannot snapshot the checkout {0}".format(checkout))
        result = _git(checkout, ["add", "-A"], env)
        if result.returncode != 0:
            raise RunError("cannot snapshot the checkout {0}: {1}".format(checkout, result.stderr.strip()))
        result = _git(checkout, ["write-tree"], env)
        tree = result.stdout.strip()
        if result.returncode != 0 or not tree:
            raise RunError("cannot snapshot the checkout {0}".format(checkout))
        return tree
    except OSError as error:
        raise RunError("cannot snapshot the checkout {0}".format(checkout)) from error
    finally:
        try:
            os.unlink(index_path)
        except FileNotFoundError:
            pass


def snapshot_commit(checkout):
    try:
        tree = snapshot_tree(checkout)
        env = os.environ.copy()
        env.update({
            "GIT_AUTHOR_NAME": "plan-run",
            "GIT_AUTHOR_EMAIL": "plan-run@localhost",
            "GIT_COMMITTER_NAME": "plan-run",
            "GIT_COMMITTER_EMAIL": "plan-run@localhost",
        })
        result = _git(
            checkout,
            ["commit-tree", tree, "-p", "HEAD", "-m", "plan-run snapshot"],
            env,
        )
    except OSError as error:
        raise RunError("cannot snapshot the checkout {0}".format(checkout)) from error
    commit = result.stdout.strip()
    if result.returncode != 0 or not commit:
        raise RunError("cannot snapshot the checkout {0}".format(checkout))
    return commit


def snapshot_base(directory, checkout):
    try:
        write_base(directory, snapshot_tree(checkout))
    except (OSError, RunError) as error:
        raise RunError("cannot snapshot the checkout {0}".format(checkout)) from error


def write_base(directory, tree):
    directory = Path(directory)
    (directory / "base").write_text("{0}\n".format(tree), encoding="utf-8")
    (directory / "base-format").write_text("tree\n", encoding="utf-8")


def make_patch(base_dir, out_file, checkout, tree=None):
    base_dir = Path(base_dir)
    out_file = Path(out_file)
    try:
        base = (base_dir / "base").read_text(encoding="utf-8").rstrip("\n")
        current = tree or snapshot_tree(checkout)
        env = os.environ.copy()
        with out_file.open("w", encoding="utf-8", newline="") as output:
            result = subprocess.run(
                ["git", "-C", str(checkout), "diff", "--no-ext-diff", base, current],
                stdout=output,
                stderr=subprocess.PIPE,
                check=False,
                env=env,
            )
        if result.returncode != 0:
            raise RunError("cannot make patch for the checkout {0}".format(checkout))
    except OSError as error:
        raise RunError("cannot make patch for the checkout {0}".format(checkout)) from error
