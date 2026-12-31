#!/usr/bin/env python3
"""The scripts bin/flights runs with the host's python3 load on Python 3.9, the one Apple's Command Line Tools bring, with
the standard library alone. Loading runs no function, so the schema check the selftest needs is also called once.
Usage: host_python39.py REPO PYTHON39_IMAGE"""
import glob
import os
import re
import subprocess
import sys


def main(repo, image):
    tar = subprocess.Popen(["tar", "-c", "-C", repo, "--exclude=__pycache__", "bin", "src/letsfly", "tests"],
                           stdout=subprocess.PIPE)
    # -S leaves out the image's own packages, so only the standard library can be imported
    done = subprocess.run(["docker", "run", "--rm", "-i", "--pull", "never", "--network", "none", "--read-only", "--tmpfs",
                           "/tmp:size=64m", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=256m",
                           "--pids-limit=128", "--entrypoint", "sh", image, "-c",
                           "mkdir /tmp/r && tar -x --no-same-owner -C /tmp/r && "
                           "exec python3 -I -S /tmp/r/tests/host_python39.py --inside /tmp/r"], stdin=tar.stdout)
    tar.stdout.close()
    sys.exit(tar.wait() or done.returncode)


def scripts(repo):
    """Every script in bin/ and every one bin/flights runs with python3, by its path in the repo."""
    with open(os.path.join(repo, "bin", "flights"), encoding="utf-8") as f:
        text = re.sub(r"(?m)^\s*#.*", "", f.read())
    calls = re.findall(r'\bpython3 -I (?:"\$HERE/([^"]+\.py)"|-c )', text)
    assert len(calls) == len(re.findall(r"\bpython3\b", text)), "bin/flights runs python3 in a way this check cannot read"
    return sorted({name for name in calls if name}
                  | {os.path.relpath(path, repo) for path in glob.glob(os.path.join(repo, "bin", "*.py"))})


def inside(repo):
    failed = []
    # Loaded, not run: its __main__ block stays out. install_clients.py reads the repo's path when it loads
    load = "import runpy, sys; del sys.argv[0]; runpy.run_path(sys.argv[0], run_name='loaded'); print('loaded')"
    for name in scripts(repo):
        done = subprocess.run([sys.executable, "-I", "-S", "-c", load, os.path.join(repo, name), repo], capture_output=True,
                              text=True)
        if not done.stdout.endswith("loaded\n"):
            failed.append(f"{name}: {(done.stderr.strip() or 'it exits when loaded').splitlines()[-1]}")
    try:
        sys.path.insert(0, os.path.join(repo, "src"))
        from letsfly.mcp.check import problems
        schema = {"type": "object", "properties": {"price": {"anyOf": [{"type": "number"}, {"type": "null"}]}}}
        found = problems({"price": 1.5}, schema), problems({"price": "x"}, schema)
        assert found == ([], [("price", "price: expected number")]), found
    except Exception as e:  # noqa: BLE001
        failed.append(f"the schema check: {type(e).__name__}: {e}")
    if failed:
        sys.exit("\n".join(["host scripts on Python 3.9:", *failed]))
    print("host scripts on Python 3.9: ok")


if __name__ == "__main__":
    if sys.argv[1] == "--inside":
        inside(sys.argv[2])
    else:
        main(*sys.argv[1:])
