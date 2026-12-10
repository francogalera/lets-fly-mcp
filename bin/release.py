#!/usr/bin/env python3
"""flights update, rollback and uninstall. Each version lives apart from any checkout, in ~/.local/share/flights/releases/<id>,
with the symlinks current and previous. update installs the latest release with the images it published, also where
nothing is installed yet: the release carries this file, and the README's install pipes it to python3. --from and
install build a checkout. Python 3.9, as macOS ships it, and the standard library only.
Usage: release.py update [--from PATH] | rollback | uninstall | install PATH"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib

REPO = "https://github.com/francogalera/lets-fly-mcp"
# What the release workflow published after its checks: the commit and each image by digest
RELEASE = f"{REPO}/releases/latest/download/images.json"
IMAGE_REF = re.compile(r"ghcr\.io/francogalera/(lets-fly-(?:core|proxy))@sha256:[0-9a-f]{64}")
HOME = os.path.expanduser("~")
# Not XDG_DATA_HOME: the service and some clients start without it, and every caller must find the same folder
ROOT = os.path.join(HOME, ".local", "share", "flights")
RELEASES = os.path.join(ROOT, "releases")
CURRENT, PREVIOUS = os.path.join(ROOT, "current"), os.path.join(ROOT, "previous")
COMMAND = os.path.join(HOME, ".local", "bin", "flights")
# The label of the containers of the copy installed here, and of any copy's: those the terminal's commands share
OURS, ANY = f"flights.home={CURRENT}", "flights.home"
# Marks a version from `update --from`: what replaces it does not keep it as previous, so rollback lands on a stable one
TRIAL = ".trial"


def run(*args, **kwargs):
    """The output of a command, or a stop with its error."""
    r = subprocess.run(args, capture_output=True, text=True, **kwargs)
    if r.returncode:
        sys.exit(f"flights: {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def need(*tools):
    for tool in tools:
        if not shutil.which(tool):
            sys.exit(f"flights: {tool} is missing")


def target(link_path):
    return os.readlink(link_path) if os.path.islink(link_path) else None


def link(to, path):
    """Atomic, so nothing that starts meanwhile finds the link missing."""
    if os.path.lexists(f"{path}.tmp"):
        os.remove(f"{path}.tmp")
    os.symlink(to, f"{path}.tmp")
    os.replace(f"{path}.tmp", path)


def commit_of(path):
    try:
        with tarfile.open(path) as tar:
            return tar.pax_headers.get("comment", "")
    except (tarfile.TarError, EOFError, zlib.error):
        return ""


def latest():
    """The latest release's commit and its images, local tag to reference by digest."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "images.json")
        r = subprocess.run(["curl", "-fsSL", "-o", path, "-w", "%{http_code}", "--connect-timeout", "20",
                            "--max-time", "60", RELEASE], capture_output=True, text=True)
        if r.stdout.strip() == "404":
            sys.exit("flights: there is no release yet, or the latest one has no images.json; nothing changed")
        if r.returncode:
            sys.exit(f"flights: reading the latest release failed: {r.stderr.strip()}; nothing changed")
        try:
            with open(path, encoding="utf-8") as f:
                release = json.load(f)
            commit, images = release["commit"], release["images"]
            valid = re.fullmatch("[0-9a-f]{40}", commit) and images and all(
                IMAGE_REF.fullmatch(ref) and IMAGE_REF.fullmatch(ref).group(1) == tag.split(":")[0]
                for tag, ref in images.items())
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
    if not valid:
        sys.exit(f"flights: {RELEASE} is not a release this version can read; nothing changed")
    return commit, images


def download(folder, commit):
    """The release's commit from GitHub, so no copy of the repo stays here. The tar names its commit."""
    url = f"{REPO}/archive/{commit}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "release.tar.gz")
        run("curl", "-fsSL", "-o", path, "--connect-timeout", "20", "--max-time", "120", url)
        if commit_of(path) != commit:
            sys.exit(f"flights: {url} is not a tar of the release's commit; nothing changed")
        # tar, not tarfile: the safe extraction filter is missing from the Python macOS ships
        run("tar", "-xzf", path, "--strip-components=1", "-C", folder)
    return commit[:12]


def pull(folder, images):
    """The release's images by digest, which docker checks, tagged as the version's launcher names them."""
    tags = run(os.path.join(folder, "bin", "flights"), "images").split()
    if sorted(tags) != sorted(images):
        sys.exit(f"flights: the release declares {', '.join(sorted(images))}, but its code runs {', '.join(tags)}; "
                 "nothing changed")
    pulled = []
    for ref in images.values():
        r = subprocess.run(["docker", "pull", "-q", ref], capture_output=True, text=True)
        if r.returncode:
            # prune only sees the local tags, so an image left under its digest reference would stay for good
            for done in pulled:
                subprocess.run(["docker", "image", "rm", done], capture_output=True, text=True)
            sys.exit(f"flights: pulling {ref} failed: {r.stderr.strip()}; nothing changed")
        pulled.append(ref)
    for tag, ref in images.items():
        run("docker", "tag", ref, tag)
        # The digest reference goes, so prune finds every image of a version by its tag
        subprocess.run(["docker", "image", "rm", ref], capture_output=True, text=True)


def export(source, folder):
    """The checkout as it is, new files included, through an index of its own: the real one stays as it was."""
    top = run("git", "-C", source, "rev-parse", "--show-toplevel")
    git = ("git", "-C", top)
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        run(*git, "read-tree", "HEAD", env=env)
        run(*git, "add", "-A", env=env)
        tree = run(*git, "write-tree", env=env)
        path = os.path.join(tmp, "tree.tar")
        run(*git, "archive", "-o", path, tree)
        run("tar", "-xf", path, "-C", folder)
    sha = run(*git, "rev-parse", "--short=12", "HEAD")
    return sha if tree == run(*git, "rev-parse", "HEAD^{tree}") else f"{sha}-{tree[:12]}"


def why_it_cannot_update(folder):
    """Installed, a version that cannot run its own update and rollback would leave no way out."""
    # release.py first: the launcher of a version without it would take this for a real update
    if not os.path.exists(os.path.join(folder, "bin", "release.py")):
        return "it has no bin/release.py"
    try:
        r = subprocess.run([os.path.join(folder, "bin", "flights"), "update", "--help"], capture_output=True, text=True)
    except OSError as e:
        return str(e)
    output = (r.stderr or r.stdout).strip().splitlines()
    return (output[-1] if output else f"exit {r.returncode}") if r.returncode else None


def place(folder, version, trial):
    """The folder becomes releases/<version>, always the fresh copy: one with that name may be damaged or half gone."""
    path = os.path.join(RELEASES, version)
    stable = os.path.isdir(path) and not os.path.exists(os.path.join(path, TRIAL))
    if trial and not stable:
        open(os.path.join(folder, TRIAL), "w").close()
    if os.path.isdir(path):
        os.rename(path, tempfile.mkdtemp(prefix=".old-", dir=RELEASES))
    os.rename(folder, path)


def switch(version):
    new = os.path.join("releases", version)
    old = target(CURRENT)
    if old and old != new and not os.path.exists(os.path.join(ROOT, old, TRIAL)):
        link(old, PREVIOUS)
    link(new, CURRENT)
    if target(PREVIOUS) == new:
        os.remove(PREVIOUS)


def retire(label=OURS, seconds=5):
    """The shared container of the version left behind ends once its commands do: now, if there are none, so that prune
    finds its image free."""
    def ours(*filters):
        listed = subprocess.run(["docker", "ps", "-q", "--filter", f"label={label}", *filters],
                                capture_output=True, text=True)
        return listed.stdout.split()
    cores = ours("--filter", "label=flights.key")
    if cores:
        subprocess.run(["docker", "kill", "-s", "TERM", *cores], capture_output=True, text=True)
        deadline = time.monotonic() + seconds
        while ours() and time.monotonic() < deadline:
            time.sleep(0.2)


def activate():
    """Run from the version just switched to, whose setup knows what it needs."""
    os.makedirs(os.path.dirname(COMMAND), exist_ok=True)
    link(os.path.join(CURRENT, "bin", "flights"), COMMAND)
    setup = [sys.executable, "-I", os.path.join(CURRENT, "bin", "install_clients.py"), CURRENT]
    if subprocess.run(setup).returncode:
        # Not "run it again": a second rollback would swap back, away from the version it just reached
        sys.exit(f"flights: the version is in place but its setup failed; fix that and run: {shlex.join(setup)}")


def prune():
    kept = [p for p in (CURRENT, PREVIOUS) if os.path.isdir(p)]
    versions = {os.path.realpath(p) for p in kept}
    tags = {tag for p in kept for tag in run(os.path.join(p, "bin", "flights"), "images").split()}
    for name in os.listdir(RELEASES):
        path = os.path.join(RELEASES, name)
        if os.path.realpath(path) not in versions:
            shutil.rmtree(path, ignore_errors=True)
    listed = run("docker", "image", "ls", "--filter", "reference=lets-fly-core", "--filter", "reference=lets-fly-proxy",
                 "--format", "{{.Repository}}:{{.Tag}}")
    for tag in sorted(set(listed.split()) - tags):
        # Never --force: docker refuses the image of an open session, which goes in a later cleanup
        r = subprocess.run(["docker", "image", "rm", tag], capture_output=True, text=True)
        if r.returncode:
            print(f"flights: kept {tag}: {r.stderr.strip()}", flush=True)


def update(source=None, trial=False):
    need("docker", "tar", "curl" if source is None else "git")
    os.makedirs(RELEASES, exist_ok=True)
    folder = tempfile.mkdtemp(prefix=".new-", dir=RELEASES)
    try:
        if source is None:
            commit, images = latest()
            version = download(folder, commit)
        else:
            version = export(source, folder)
        problem = why_it_cannot_update(folder)
        if problem:
            sys.exit(f"flights: {source or 'the latest release'} cannot run its own update: {problem}; "
                     "nothing changed")
        if source is None:
            print(f"flights: pulling the images of {version}", flush=True)
            pull(folder, images)
        else:
            print(f"flights: building {version}", flush=True)
            if subprocess.run([os.path.join(folder, "bin", "flights"), "build"]).returncode:
                sys.exit("flights: the build failed; nothing changed")
        place(folder, version, trial)
        switch(version)
        retire()
        activate()
        prune()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def rollback():
    need("docker")
    back, here = target(PREVIOUS), target(CURRENT)
    if not here or not back or not os.path.isdir(os.path.join(ROOT, back)):
        sys.exit("flights: there is no previous version")
    # Containers run with --pull never: without its images the version would fail later, in every client
    images = run(os.path.join(ROOT, back, "bin", "flights"), "images").split()
    r = subprocess.run(["docker", "image", "inspect", *images], capture_output=True, text=True)
    if r.returncode:
        build = shlex.join([os.path.join(PREVIOUS, "bin", "flights"), "build"])
        sys.exit(f"flights: cannot go back to {os.path.basename(back)}: {r.stderr.strip()}. Rollback builds nothing; "
                 f"to build them, run: {build}")
    link(back, CURRENT)
    link(here, PREVIOUS)
    retire()
    activate()


def open_sessions():
    """(how many agents have a session open, whether a terminal does). One whose process is gone is only a leftover."""
    agents, terminals = set(), set()
    for row in run("docker", "ps", "--filter", "label=flights.pid", "--format",
                   '{{.Label "flights.pid"}} {{.Label "flights.home"}}').splitlines():
        pid, _, home = row.partition(" ")
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            continue
        except PermissionError:  # another user's
            pass
        (terminals if home else agents).add(pid)
    return len(agents), bool(terminals)


def uninstall():
    """Takes out all that update put on this machine and all that flights kept since. The clients go first and the
    program last, so one that stops halfway can run again."""
    if sys.argv[0] == "-":
        sys.exit("flights: run flights uninstall instead: the one that comes in a pipe cannot reach the clients")
    need("docker")
    if not os.path.isdir(ROOT):
        sys.exit("flights is not installed, so there is nothing to remove")
    agents, terminal = open_sessions()
    if not agents:
        retire(ANY, 10)
        agents, terminal = open_sessions()
    if agents:
        sys.exit(f"flights: {agents} agent session{'s are' if agents > 1 else ' is'} open. Close the apps that use flights, "
                 "such as Claude Code, Claude Desktop, Codex or ChatGPT Desktop, and run it again; nothing was removed")
    if terminal:
        sys.exit("flights: a search is running in a terminal. Run it again when it ends; nothing was removed")
    left = run("docker", "ps", "-aq", "--filter", "label=flights.pid").split()
    if left:
        subprocess.run(["docker", "rm", "-f", *left], capture_output=True, text=True)
    subprocess.run(["docker", "network", "prune", "-f", "--filter", "label=flights.pid"], capture_output=True, text=True)
    # This copy's script, and not current's: one from before uninstall would set the clients up again
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    clients = [sys.executable, "-I", os.path.join(here, "bin", "install_clients.py"), here, "remove"]
    if subprocess.run(clients).returncode:
        sys.exit("flights: fix the client that failed and run flights uninstall again; the program, its images and "
                 "what it saved are still here")
    done = remove_images()
    # bin/flights keeps its logs in XDG_STATE_HOME and the rest always in the first
    state = os.path.join(HOME, ".local", "state")
    for folder in dict.fromkeys([state, os.environ.get("XDG_STATE_HOME") or state]):
        done = remove_folder(os.path.join(folder, "flights")) and done
    if not remove_program() or not done:
        sys.exit("flights: uninstalled, except what it says it kept")
    print("flights: uninstalled")


def remove_images():
    """Whether every image went; a checkout's carry the same names."""
    names, kept = {}, False
    filters = [arg for name in ("lets-fly-core", "lets-fly-proxy")
               for ref in (name, f"ghcr.io/francogalera/{name}") for arg in ("--filter", f"reference={ref}")]
    for row in run("docker", "image", "ls", "--no-trunc", *filters, "--format", "{{.ID}} {{.Repository}}:{{.Tag}}").splitlines():
        image, name = row.split(" ", 1)
        names.setdefault(image, []).append(name)
    for image, tags in names.items():
        # --force, which takes every name it has at once; docker still refuses one a container runs
        r = subprocess.run(["docker", "image", "rm", "-f", image], capture_output=True, text=True)
        kept = kept or bool(r.returncode)
        print(f"Image: {', '.join(tags)} {f'kept: {r.stderr.strip()}' if r.returncode else 'removed'}")
    return not kept


def remove_program():
    """Whether it is gone. The version in use goes last, so while another one stays the command can try again."""
    running = os.path.realpath(CURRENT)
    others = [path for path in (os.path.join(RELEASES, name) for name in os.listdir(RELEASES))
              if os.path.realpath(path) != running] if os.path.isdir(RELEASES) else []
    if not all([remove_folder(path) for path in others]) or not remove_folder(ROOT):
        return False
    if target(COMMAND) == os.path.join(CURRENT, "bin", "flights"):
        os.remove(COMMAND)
        print(f"Command: {COMMAND} removed")
    return True


def remove_folder(path):
    """Whether it is gone."""
    if not os.path.lexists(path):
        return True
    try:
        shutil.rmtree(path)
    except OSError as e:
        print(f"Folder: {path} kept: {e}")
        return False
    print(f"Folder: {path} removed")
    return True


def warn_path():
    folder = os.path.dirname(COMMAND)
    if folder not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"Warning: {folder} is not on PATH; add it or the subagent will not find 'flights'", file=sys.stderr)


def main():
    cli = argparse.ArgumentParser(prog="flights", description="Installs versions of flights apart from any checkout, and takes them out.")
    sub = cli.add_subparsers(dest="command", required=True)
    up = sub.add_parser("update", help="install the latest release, or with --from a checkout to try it")
    up.add_argument("--from", dest="source", metavar="PATH", help="the checkout, new files and changes included")
    sub.add_parser("rollback", help="back to the previous version, without building")
    sub.add_parser("uninstall", help="remove flights from this machine", description="Removes flights from this machine "
                   "and from the apps that use it, with everything it saved. It does not ask first, and links in old "
                   "answers stop working.")
    sub.add_parser("install", help="install a checkout as a stable version, as install.sh does").add_argument("source")
    args = cli.parse_args()
    if args.command == "uninstall":
        return uninstall()
    if args.command == "rollback":
        rollback()
    else:
        update(args.source, trial=args.command == "update" and args.source is not None)
        warn_path()
    previous = target(PREVIOUS)
    print(f"flights: on {os.path.basename(target(CURRENT))}, "
          f"{'previous ' + os.path.basename(previous) if previous else 'no previous version'}")


if __name__ == "__main__":
    main()
