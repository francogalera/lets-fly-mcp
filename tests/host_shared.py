#!/usr/bin/env python3
"""The container the terminal's commands share, with real Docker, on the host: opened once, reused, isolated, stopped, idle
and replaced. It runs a copy of the repo, so the user's own is left alone. flights airports sends no request.
Usage: host_shared.py REPO"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time


def main():
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(os.path.realpath(tmp), "flights")
        for part in ("bin", "docker", "src"):
            shutil.copytree(os.path.join(sys.argv[1], part), os.path.join(copy, part),
                            ignore=shutil.ignore_patterns("__pycache__"))
        launcher = os.path.join(copy, "bin", "flights")

        def docker(*args):
            return subprocess.run(["docker", *args], capture_output=True, text=True).stdout

        def ours(*args):
            return docker(*args, "--filter", f"label=flights.home={copy}", "--format", "{{.Names}}").split()

        def cores():
            return sorted(name for name in ours("ps") if name.endswith("-core"))

        def left():
            return ours("ps", "-a") + docker("network", "ls", "--filter", f"label=flights.home={copy}", "--format",
                                             "{{.Name}}").split()

        def command(*args):
            return subprocess.Popen([launcher, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)

        def flights(*args):
            started = command(*args)
            out, err = started.communicate(timeout=60)
            assert started.returncode == 0, f"flights {' '.join(args)} exited {started.returncode}: {err}"
            return out

        def inside(code):
            """A command of the shared container that runs code, already in."""
            started = subprocess.Popen(["docker", "exec", "-i", cores()[0], "python", "-I", "-c",
                                        f"import time; from letsfly.cli import shared; shared.enter(); print('in', flush=True); {code}"],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            assert started.stdout.readline() == "in\n", "the container let no command in"
            return started

        def until(done, seconds, what):
            deadline = time.monotonic() + seconds
            while not done():
                assert time.monotonic() < deadline, f"{what} after {seconds} s: {left()}"
                time.sleep(0.1)

        def change(old, new):
            """Other code in bin/flights, as an update brings."""
            with open(launcher, encoding="utf-8") as f:
                text = f.read()
            assert old in text, f"{old} is not in bin/flights"
            # Another file, as an update makes: bash may still be reading this one
            with open(f"{launcher}.new", "w", encoding="utf-8") as f:
                f.write(text.replace(old, new))
            shutil.copymode(launcher, f"{launcher}.new")
            os.replace(f"{launcher}.new", launcher)

        try:
            both = [command("airports", "london") for _ in range(2)]
            for one in both:
                out, err = one.communicate(timeout=60)
                assert one.returncode == 0 and "LHR" in out, f"one of two commands at once exited {one.returncode}: {err}"
            first = cores()
            assert len(first) == 1, f"two commands at once opened {first}"
            flights("airports", "london")
            assert cores() == first, f"a later command opened {cores()}"

            core = json.loads(docker("inspect", first[0]))[0]
            host = core["HostConfig"]
            assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"] and "no-new-privileges" in host["SecurityOpt"] \
                and not core["Mounts"], "the shared core is not isolated"
            session = first[0][:-len("-core")]
            assert list(core["NetworkSettings"]["Networks"]) == [session], "the shared core is on another network"
            assert docker("network", "inspect", session, "-f", "{{.Internal}}").strip() == "true", "its network goes out"
            ipam = json.loads(docker("network", "inspect", session, "-f", "{{json .IPAM.Config}}") or "[]")
            assert ipam and all("Subnet" in c and "Gateway" not in c for c in ipam), f"its network has a host address: {ipam}"

            for pause in (0, 0.05, 0.1, 0.15, 0.2, 0.3):
                until(lambda: len(cores()) == 1, 5, "the session that ended is up")
                docker("exec", cores()[0], "touch", "-d", "@0", "/tmp/flights-commands")  # idle since 1970
                time.sleep(pause)
                assert command("airports", "london").wait(30) == 0, "a command on a session that is ending failed"
            until(lambda: len(cores()) == 1, 5, "the session that ended is up")
            first = cores()

            cut = inside("time.sleep(60)")
            cut.kill()
            until(lambda: "time.sleep(60)" not in docker("top", first[0]), 5, "a command cut on the host runs inside")

            busy = inside("time.sleep(6)")
            change("IDLE=900\n", "IDLE=3\n")
            flights("airports", "london")
            assert len(cores()) == 2, f"the busy session and the new one should run: {cores()}"
            assert busy.wait(20) == 0, "an update cut a running command"
            until(lambda: first[0] not in ours("ps", "-a"), 5, "the old session is up")

            flights("airports", "london")
            until(lambda: not left(), 15, "idle, the session is up")

            # Full, as many searches at once could leave it: the next command goes to another one and the first is left alone
            change("IDLE=3\n", "IDLE=900\n")
            flights("airports", "london")
            full = cores()[0]
            busy = inside("""
import threading
try:
    while True: threading.Thread(target=time.sleep, args=(20,), daemon=True).start()
except RuntimeError: print("full", flush=True)
time.sleep(4)
print("done", flush=True)""")
            assert busy.stdout.readline() == "full\n"
            flights("airports", "london")
            assert full in cores() and len(cores()) == 2, f"the full one and another should run: {cores()}"
            assert busy.stdout.readline() == "done\n", "a command that did not fit cut the one that was running"
            assert flights("stop") == "flights: stopped\n" and not left(), f"flights stop left {left()}"
            assert flights("stop") == "flights: nothing to stop\n"
        finally:
            subprocess.run([launcher, "stop"], capture_output=True)
    print("shared container: ok")


if __name__ == "__main__":
    main()
