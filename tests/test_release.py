"""flights update and rollback with every command faked and the files real: the order, the release checks, a failed
build or pull, the cleanup."""
import contextlib
import gzip
import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")
REAL_RUN = subprocess.run
A, B, C, D = (letter * 40 for letter in "abcd")


def load(name, home, argv=("x",)):
    """A fresh copy of a script in bin/, which reads HOME and argv when it loads."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(BIN, f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(sys, "argv", list(argv)):
        spec.loader.exec_module(module)
    return module


def tar_of(path, tags, mode, prefix="", commit=None, updater=True):
    headers = {"comment": commit} if commit else {}
    files = {"tags": "\n".join(tags), **({"bin/release.py": ""} if updater else {})}
    with tarfile.open(path, mode, format=tarfile.PAX_FORMAT, pax_headers=headers) as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{prefix}{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def ref(tag):
    """The digest reference a release declares for a local tag."""
    name, version = tag.split(":")
    return f"ghcr.io/francogalera/{name}@sha256:{version.encode().hex()[:64].ljust(64, '0')}"


class Machine:
    """Answers every command release.py runs. A version's tar holds the tags of its images; the release declares its
    commit and an image by digest per tag."""

    def __init__(self, root):
        self.root, self.log, self.images, self.in_use = root, [], set(), set()
        self.commit, self.tags, self.tree, self.head_tree = None, (), "t" * 40, "t" * 40
        self.build_fails = self.setup_fails = self.no_launcher = False
        self.updater = self.update_runs = True
        self.download, self.release, self.pull_fails, self.pulled = None, None, set(), set()
        # The containers of the installed copy's shared session, and the id of its core while no search holds it
        self.shared, self.idle = [], True
        # How many looks the shared session lasts once ended; the pid behind each other session; the names an image has
        # besides its tag; whether a client cannot be taken out
        self.lasts, self.agents, self.names, self.client_fails = 0, [], {}, False
        # The shared session is a checkout's
        self.elsewhere = False

    def current(self):
        path = os.path.join(self.root, "current")
        return os.readlink(path) if os.path.islink(path) else None

    def __call__(self, args, **kwargs):
        args = list(args)
        name = os.path.basename(args[0])
        out, code, err = "", 0, ""
        if name == "curl" and args[-1].endswith("/images.json"):
            if self.release is None:
                return subprocess.CompletedProcess(args, 22, "404", "curl: (22) The requested URL returned error: 404")
            with open(args[args.index("-o") + 1], "w", encoding="utf-8") as f:
                f.write(self.release if isinstance(self.release, str) else json.dumps(self.release))
            out = "200"
        elif name == "curl":
            path = args[args.index("-o") + 1]
            if self.download is not None:
                with open(path, "wb") as f:
                    f.write(self.download)
            else:
                tar_of(path, self.tags, "w:gz", "lets-fly-mcp-x/", self.commit, self.updater)
            self.log.append(("download", args[-1].rsplit("/", 1)[1]))
        elif name == "docker" and args[1] == "pull":
            self.log.append(("pull", self.current()))
            if args[3] in self.pull_fails:
                code, err = 1, "manifest unknown"
            else:
                self.pulled.add(args[3])
        elif name == "docker" and args[1] == "tag":
            code = int(args[2] not in self.pulled)
            if not code:
                self.images.add(args[3])
        elif name == "docker" and args[1:3] == ["image", "rm"] and args[3].startswith("ghcr.io/"):
            self.pulled.discard(args[3])
        elif name == "tar":
            return REAL_RUN(args, **kwargs)
        elif name == "git":
            out = self.git(args[3:])
        elif name == "flights" and args[1] == "build":
            self.log.append(("build", self.current()))
            code = int(self.build_fails)
            if not code:
                self.images |= set(self.tags)
        elif name == "flights" and args[1] == "update":
            if self.no_launcher:
                raise FileNotFoundError(args[0])
            code = int(not self.update_runs)
            err = "SyntaxError: invalid syntax" if code else ""
        elif name == "flights" and args[1] == "images":
            with open(os.path.join(os.path.dirname(os.path.dirname(args[0])), "tags"), encoding="utf-8") as f:
                out = f.read()
        elif name == "docker" and args[1:3] == ["ps", "-aq"]:
            out = "\n".join(f"container-{pid}" for pid in self.agents)
        elif name == "docker" and args[1] == "ps" and "label=flights.pid" in args:
            out = "\n".join([f"{pid} " for pid in self.agents] + [f"{os.getpid()} /a copy" for _ in self.shared])
        elif name == "docker" and args[1] == "ps":
            assert args[3:5] in (["--filter", f"label=flights.home={self.root}/current"],
                                 ["--filter", "label=flights.home"]), args
            if not self.idle and self.lasts:
                self.lasts -= 1
                self.shared = self.shared if self.lasts else []
            if self.elsewhere and args[4] != "label=flights.home":
                return subprocess.CompletedProcess(args, 0, "", "")
            out = "\n".join(self.shared[:1] if "label=flights.key" in args else self.shared)
        elif name == "docker" and args[1] == "kill":
            self.log.append(("kill", args[2:], self.current()))
            if self.idle:
                self.shared = []
        elif name == "docker" and args[1] in ("rm", "network"):
            self.log.append((f"docker {args[1]}", args[2:]))
        elif name == "docker" and args[1:3] == ["image", "ls"] and "--no-trunc" in args:
            out = "\n".join(f"id-{tag} {name}" for tag in sorted(self.images) for name in (tag, *self.names.get(tag, ())))
        elif name == "docker" and args[1:4] == ["image", "rm", "-f"]:
            tag = args[4][len("id-"):]
            self.log.append(("rm", args[3:]))
            if tag in self.in_use:
                code, err = 1, "conflict: cannot be forced"
            else:
                self.images.discard(tag)
        elif name == "docker" and args[1:3] == ["image", "ls"]:
            out = "\n".join(sorted(self.images))
        elif name == "docker" and args[1:3] == ["image", "rm"]:
            self.log.append(("rm", args[3:]))
            if args[3] in self.in_use:
                code, err = 1, "conflict: unable to delete"
            else:
                self.images.discard(args[3])
        elif name == "docker" and args[1:3] == ["image", "inspect"]:
            code = int(not set(args[3:]) <= self.images)
            err = "No such image" if code else ""
        elif args[2:3] and args[2].endswith("install_clients.py") and args[4:] == ["remove"]:
            self.log.append(("remove clients", self.current()))
            code = int(self.client_fails)
        elif args[2:3] and args[2].endswith("install_clients.py"):
            self.log.append(("setup", self.current()))
            code = int(self.setup_fails)
        else:
            raise AssertionError(f"unexpected command: {args}")
        return subprocess.CompletedProcess(args, code, out, err)

    def git(self, args):
        if args[:1] == ["archive"]:
            tar_of(args[2], self.tags, "w", updater=self.updater)
            return ""
        return {("rev-parse", "--show-toplevel"): "/checkout", ("write-tree",): self.tree,
                ("rev-parse", "--short=12", "HEAD"): (self.commit or "")[:12],
                ("rev-parse", "HEAD^{tree}"): self.head_tree}.get(tuple(args), "")


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="with space ")
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.release = load("release", self.home)
        self.root = self.release.ROOT
        self.machine = Machine(self.root)
        for patch in (mock.patch.object(subprocess, "run", self.machine),
                      mock.patch.object(sys, "stdout", io.StringIO()),
                      mock.patch.object(self.release.shutil, "which", return_value="/usr/bin/x")):
            patch.start()
            self.addCleanup(patch.stop)

    def version(self, commit, core=None, proxy="lets-fly-proxy:1"):
        self.machine.commit = commit
        self.machine.tags = (core or f"lets-fly-core:{commit[0]}", proxy)
        self.machine.release = {"commit": commit, "images": {tag: ref(tag) for tag in self.machine.tags}}

    def update(self, commit, **tags):
        self.version(commit, **tags)
        self.release.update()

    def refused(self, says):
        """update stops, says why, and leaves the installed version as it was."""
        before = self.links(), self.folders()
        with self.assertRaises(SystemExit) as stop:
            self.release.update()
        self.assertIn(says, str(stop.exception))
        self.assertIn("nothing changed", str(stop.exception))
        self.assertEqual((self.links(), self.folders()), before)

    def try_out(self, commit, tree, **tags):
        self.version(commit, **tags)
        self.machine.tree = tree
        self.release.update("/checkout", trial=True)

    def links(self):
        return tuple(os.readlink(os.path.join(self.root, n)) if os.path.islink(os.path.join(self.root, n)) else None
                     for n in ("current", "previous"))

    def folders(self):
        return sorted(os.listdir(os.path.join(self.root, "releases")))

    def steps(self, kind):
        return [step for step in self.machine.log if step[0] == kind]

    def test_it_pulls_the_release_before_switching_and_sets_up_after(self):
        self.update(A)
        self.update(B)
        log = [step for step in self.machine.log if step[0] in ("build", "pull", "setup")]
        self.assertEqual(log, [("pull", None), ("pull", None), ("setup", "releases/aaaaaaaaaaaa"),
                               ("pull", "releases/aaaaaaaaaaaa"), ("pull", "releases/aaaaaaaaaaaa"),
                               ("setup", "releases/bbbbbbbbbbbb")])
        self.assertEqual(self.machine.images, {"lets-fly-core:a", "lets-fly-core:b", "lets-fly-proxy:1"})
        self.assertEqual(self.machine.pulled, set())
        self.assertEqual(os.readlink(os.path.join(self.home, ".local", "bin", "flights")),
                         os.path.join(self.root, "current", "bin", "flights"))
        self.assertTrue(os.path.exists(os.path.join(self.root, "releases", "bbbbbbbbbbbb", "tags")))

    def test_retire_ends_the_old_version_s_shared_container_on_update_and_rollback(self):
        self.update(A)
        self.assertEqual(self.steps("kill"), [])
        for move, to in ((lambda: self.update(B), "bbbbbbbbbbbb"), (self.release.rollback, "aaaaaaaaaaaa")):
            with self.subTest(to):
                self.machine.log.clear()
                self.machine.shared = ["core", "proxy"]
                move()
                # After the switch: until then a command opens the old version's again
                self.assertEqual(self.steps("kill"), [("kill", ["-s", "TERM", "core"], f"releases/{to}")])

    def test_retire_frees_the_image_before_the_cleanup(self):
        for commit in (A, B):
            self.update(commit)
        self.machine.shared = ["core", "proxy"]
        self.update(C)
        kinds = [step[0] for step in self.machine.log]
        self.assertLess(kinds.index("kill"), len(kinds) - 1 - kinds[::-1].index("rm"))

    def test_retire_goes_on_without_a_container_whose_search_is_running(self):
        self.update(A)
        self.machine.shared, self.machine.idle = ["core", "proxy"], False
        with mock.patch.object(self.release.time, "sleep"), \
                mock.patch.object(self.release.time, "monotonic", side_effect=range(100)):
            self.update(B)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))
        self.assertEqual(self.steps("setup")[-1], ("setup", "releases/bbbbbbbbbbbb"))

    def test_it_installs_the_release_commit_and_not_main(self):
        self.update(B)
        self.assertEqual(self.steps("download"), [("download", f"{B}.tar.gz")])
        self.assertNotIn("main", self.release.RELEASE)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", None))

    def test_with_no_release_it_installs_nothing_and_says_so(self):
        self.update(A)
        self.machine.log.clear()
        self.machine.release = None
        self.refused("there is no release yet, or the latest one has no images.json")
        self.assertEqual(self.machine.log, [])

    def test_a_release_it_cannot_read_changes_nothing(self):
        self.update(A)
        good = {"commit": B, "images": {"lets-fly-core:b": ref("lets-fly-core:b")}}
        broken = ["not json", [], {"commit": B}, {**good, "commit": "main"}, {**good, "images": {}},
                  {**good, "images": {"lets-fly-core:b": "docker.io/evil/lets-fly-core:latest"}},
                  {**good, "images": {"lets-fly-proxy:b": ref("lets-fly-core:b")}}]
        for release in broken:
            with self.subTest(release=release):
                self.machine.release = release
                self.refused("is not a release this version can read")

    def test_a_tar_of_another_commit_changes_nothing(self):
        self.update(A)
        for tar_commit in (None, C):
            with self.subTest(tar_commit=tar_commit):
                self.version(B)
                self.machine.commit = tar_commit
                self.refused("is not a tar of the release's commit")
        self.assertEqual(self.steps("pull"), [("pull", None), ("pull", None)])

    def test_images_that_its_code_does_not_run_change_nothing(self):
        self.update(A)
        self.version(B)
        self.machine.release["images"] = {"lets-fly-core:x": ref("lets-fly-core:x"),
                                          "lets-fly-proxy:1": ref("lets-fly-proxy:1")}
        self.refused("but its code runs lets-fly-core:b, lets-fly-proxy:1")

    def test_a_failed_pull_changes_nothing(self):
        self.update(A)
        self.version(B)
        self.machine.pull_fails = {ref("lets-fly-proxy:1")}
        self.refused("manifest unknown")
        self.assertEqual(self.steps("setup"), [("setup", "releases/aaaaaaaaaaaa")])
        self.assertEqual(self.machine.pulled, set())

    def test_update_never_builds_and_from_a_checkout_always_does(self):
        self.update(A)
        self.try_out(B, "1" * 40)
        self.assertEqual(self.steps("build"), [("build", "releases/aaaaaaaaaaaa")])

    def test_a_failed_build_of_a_checkout_changes_nothing(self):
        self.update(A)
        self.machine.log.clear()
        self.machine.build_fails = True
        with self.assertRaises(SystemExit) as stop:
            self.try_out(B, "1" * 40)
        self.assertIn("nothing changed", str(stop.exception))
        self.assertEqual(self.links(), ("releases/aaaaaaaaaaaa", None))
        self.assertEqual(self.folders(), ["aaaaaaaaaaaa"])
        self.assertEqual(self.steps("build"), [("build", "releases/aaaaaaaaaaaa")])

    def test_a_download_that_is_not_a_tar_changes_nothing(self):
        self.update(A)
        whole = gzip.compress(b"x" * 1000)
        for body in (b"<html>captive portal</html>", whole[:30], whole[:12] + b"\xff" * 40):
            with self.subTest(body=body[:12]):
                self.machine.download = body
                with self.assertRaises(SystemExit) as stop:
                    self.update(B)
                self.assertIn("nothing changed", str(stop.exception))
                self.assertEqual(self.links(), ("releases/aaaaaaaaaaaa", None))

    def test_a_version_that_could_not_update_or_roll_back_is_refused(self):
        self.update(A)
        self.machine.log.clear()
        reasons = {"updater": "no bin/release.py", "update_runs": "SyntaxError: invalid syntax",
                   "no_launcher": "bin/flights"}
        for broken, reason in reasons.items():
            with self.subTest(broken=broken):
                working = getattr(self.machine, broken)
                setattr(self.machine, broken, not working)
                with self.assertRaises(SystemExit) as stop:
                    self.try_out(B, "1" * 40)
                setattr(self.machine, broken, working)
                self.assertIn("/checkout cannot run its own update: ", str(stop.exception))
                self.assertIn(reason, str(stop.exception))
                self.assertIn("nothing changed", str(stop.exception))
                self.assertEqual(self.links(), ("releases/aaaaaaaaaaaa", None))
                self.assertEqual(self.folders(), ["aaaaaaaaaaaa"])
                self.assertEqual(self.steps("build"), [])

    def test_a_failed_setup_leaves_the_new_version_and_cleans_nothing(self):
        self.update(A)
        self.update(B)
        self.machine.setup_fails = True
        with self.assertRaises(SystemExit):
            self.update(C)
        self.assertEqual(self.links(), ("releases/cccccccccccc", "releases/bbbbbbbbbbbb"))
        self.assertEqual(self.folders(), ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc"])

    def test_only_the_current_and_the_previous_stay_with_their_images(self):
        self.update(A)
        self.update(B)
        self.update(C)
        self.assertEqual(self.links(), ("releases/cccccccccccc", "releases/bbbbbbbbbbbb"))
        self.assertEqual(self.folders(), ["bbbbbbbbbbbb", "cccccccccccc"])
        self.assertEqual(self.machine.images, {"lets-fly-core:b", "lets-fly-core:c", "lets-fly-proxy:1"})
        self.assertEqual(self.steps("rm"), [("rm", ["lets-fly-core:a"])])

    def test_a_damaged_folder_with_the_name_of_the_version_is_replaced(self):
        self.update(A)
        tags = os.path.join(self.root, "releases", "aaaaaaaaaaaa", "tags")
        os.remove(tags)
        self.update(A)
        self.assertTrue(os.path.exists(tags))
        self.assertEqual(self.folders(), ["aaaaaaaaaaaa"])

    def test_an_image_in_use_stays_for_a_later_cleanup_and_the_rest_goes(self):
        self.update(A, proxy="lets-fly-proxy:a")
        self.update(B)
        self.machine.in_use = {"lets-fly-core:a"}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.update(C)
        self.assertIn("kept lets-fly-core:a: conflict", out.getvalue())
        self.assertEqual(self.machine.images, {"lets-fly-core:a", "lets-fly-core:b", "lets-fly-core:c",
                                               "lets-fly-proxy:1"})
        self.machine.in_use = set()
        self.update(D)
        self.assertEqual(self.machine.images, {"lets-fly-core:c", "lets-fly-core:d", "lets-fly-proxy:1"})

    def test_the_same_version_again_keeps_the_previous_one(self):
        self.update(A)
        self.update(B)
        self.update(B)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))

    def test_rollback_swaps_without_building_and_a_second_one_undoes_it(self):
        self.update(A)
        self.update(B)
        self.machine.log.clear()
        self.release.rollback()
        self.assertEqual(self.links(), ("releases/aaaaaaaaaaaa", "releases/bbbbbbbbbbbb"))
        self.release.rollback()
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))
        self.assertEqual(self.machine.log, [("setup", "releases/aaaaaaaaaaaa"), ("setup", "releases/bbbbbbbbbbbb")])

    def test_a_rollback_whose_setup_fails_points_at_the_setup_and_not_at_rollback(self):
        self.update(A)
        self.update(B)
        self.machine.setup_fails = True
        with self.assertRaises(SystemExit) as stop:
            self.release.rollback()
        self.assertEqual(self.links(), ("releases/aaaaaaaaaaaa", "releases/bbbbbbbbbbbb"))
        printed = shlex.split(str(stop.exception).split("run: ")[1])
        self.assertEqual(printed[-2:], [os.path.join(self.root, "current", "bin", "install_clients.py"),
                                        os.path.join(self.root, "current")])

    def test_rollback_with_no_previous_version_says_so(self):
        self.update(A)
        with self.assertRaises(SystemExit) as stop:
            self.release.rollback()
        self.assertIn("no previous version", str(stop.exception))

    def test_rollback_stops_before_switching_when_the_images_are_gone(self):
        self.update(A)
        self.update(B)
        self.machine.images.discard("lets-fly-core:a")
        self.machine.log.clear()
        with self.assertRaises(SystemExit) as stop:
            self.release.rollback()
        self.assertIn("No such image", str(stop.exception))
        self.assertEqual(shlex.split(str(stop.exception).split("run: ")[1]),
                         [os.path.join(self.root, "previous", "bin", "flights"), "build"])
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))
        self.assertEqual(self.machine.log, [])

    def test_a_trial_never_becomes_the_previous_version(self):
        self.update(A)
        self.try_out(B, "1" * 40)
        self.try_out(B, "2" * 40)
        trial = f"releases/bbbbbbbbbbbb-{'2' * 12}"
        self.assertEqual(self.links(), (trial, "releases/aaaaaaaaaaaa"))
        self.assertEqual(self.folders(), ["aaaaaaaaaaaa", f"bbbbbbbbbbbb-{'2' * 12}"])
        self.update(C)
        self.assertEqual(self.links(), ("releases/cccccccccccc", "releases/aaaaaaaaaaaa"))

    def test_a_clean_checkout_is_named_by_its_commit_alone(self):
        self.try_out(B, "t" * 40)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", None))

    def test_a_trial_of_the_installed_version_leaves_it_stable(self):
        self.update(A)
        self.try_out(A, "t" * 40)
        self.update(B)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))

    def test_updating_to_a_trial_makes_it_stable(self):
        self.update(A)
        self.try_out(B, "t" * 40)
        self.update(B)
        self.update(C)
        self.assertEqual(self.links(), ("releases/cccccccccccc", "releases/bbbbbbbbbbbb"))

    def test_it_warns_when_the_command_is_not_on_path(self):
        folder = os.path.dirname(self.release.COMMAND)
        for path, warns in (("/usr/bin", True), (f"/usr/bin:{folder}", False)):
            with self.subTest(path=path), mock.patch.dict(os.environ, {"PATH": path}), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.release.warn_path()
            self.assertEqual(f"{folder} is not on PATH" in err.getvalue(), warns)

    def test_update_and_install_warn_about_path_and_rollback_does_not(self):
        warned = {}
        for commit, argv in ((A, ["update"]), (B, ["install", "/checkout"]), (None, ["rollback"])):
            if commit:
                self.version(commit)
            with mock.patch.object(sys, "argv", ["release.py", *argv]), \
                    mock.patch.dict(os.environ, {"PATH": "/usr/bin"}), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.release.main()
            warned[argv[0]] = "is not on PATH" in err.getvalue()
        self.assertEqual(warned, {"update": True, "install": True, "rollback": False})

    def test_an_install_counts_as_stable(self):
        self.version(A)
        self.release.update("/checkout")
        self.update(B)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))

    def installed(self):
        """Two versions, and what the searches left in both state folders."""
        for commit in (A, B):
            self.update(commit)
        self.state = [os.path.join(self.home, *folder, "flights") for folder in ((".local", "state"), ("xdg",))]
        for folder in self.state:
            os.makedirs(os.path.join(folder, "links"))
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": os.path.join(self.home, "xdg")})
        env.start()
        self.addCleanup(env.stop)
        self.machine.log.clear()

    def uninstall(self):
        with mock.patch.object(sys, "argv", ["release.py", "uninstall"]):
            self.release.main()
        return sys.stdout.getvalue()

    def gone(self):
        return [not os.path.lexists(path) for path in (self.release.COMMAND, self.root, *self.state)]

    def kept(self, says):
        """uninstall stops, says why, and takes nothing out."""
        with self.assertRaises(SystemExit) as stop:
            self.uninstall()
        self.assertIn(says, str(stop.exception))
        self.assertEqual(self.gone(), [False] * 4)
        self.assertEqual(self.links(), ("releases/bbbbbbbbbbbb", "releases/aaaaaaaaaaaa"))
        self.assertEqual(self.steps("rm"), [])

    def test_uninstall_release_takes_out_everything_and_lists_it(self):
        self.installed()
        self.machine.names = {"lets-fly-core:a": ["ghcr.io/francogalera/lets-fly-core:<none>"]}
        said = self.uninstall()
        self.assertEqual((self.gone(), self.machine.images), ([True] * 4, set()))
        # The clients first: while one of them stays, so does the program it starts
        self.assertEqual([step[0] for step in self.machine.log], ["docker network", "remove clients", "rm", "rm", "rm"])
        for path in (self.release.COMMAND, self.root, *self.state, "lets-fly-core:a, ghcr.io/francogalera/lets-fly-core",
                     "lets-fly-core:b", "lets-fly-proxy:1"):
            self.assertIn(path, said)

    def test_uninstall_release_with_an_agents_session_open_takes_nothing_out(self):
        self.installed()
        self.machine.agents, self.machine.shared = [os.getpid(), os.getpid()], ["core", "proxy"]
        self.kept("1 agent session is open")
        self.assertEqual(self.machine.log, [])

    def test_uninstall_release_with_a_search_running_takes_nothing_out(self):
        self.installed()
        self.machine.shared, self.machine.idle = ["core", "proxy"], False
        with mock.patch.object(self.release.time, "sleep"), \
                mock.patch.object(self.release.time, "monotonic", side_effect=range(100)):
            self.kept("a search is running in a terminal")
        self.assertEqual(self.steps("remove clients"), [])

    def test_uninstall_release_waits_for_a_terminal_session_used_seconds_ago(self):
        self.installed()
        self.machine.shared, self.machine.idle, self.machine.lasts = ["core", "proxy"], False, 4
        self.machine.elsewhere = True
        with mock.patch.object(self.release.time, "sleep"):
            self.uninstall()
        self.assertEqual(self.gone(), [True] * 4)

    def test_uninstall_release_takes_out_what_a_dead_session_left(self):
        self.installed()
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        self.machine.agents = [dead.pid]
        self.uninstall()
        self.assertEqual(self.gone(), [True] * 4)
        self.assertEqual(self.steps("docker rm"), [("docker rm", ["-f", f"container-{dead.pid}"])])

    def test_uninstall_release_stops_at_a_client_it_cannot_take_out(self):
        self.installed()
        self.machine.client_fails = True
        self.kept("run flights uninstall again")

    def test_uninstall_release_says_which_image_it_could_not_take_out(self):
        self.installed()
        self.machine.in_use = {"lets-fly-core:b"}
        with self.assertRaises(SystemExit) as stop:
            self.uninstall()
        self.assertIn("except what it says it kept", str(stop.exception))
        self.assertIn("lets-fly-core:b kept: conflict: cannot be forced", sys.stdout.getvalue())
        self.assertEqual((self.gone(), self.machine.images), ([True] * 4, {"lets-fly-core:b"}))

    def test_uninstall_release_of_a_version_it_cannot_remove_leaves_a_command_that_can_try_again(self):
        self.installed()
        real = self.release.shutil.rmtree

        def rmtree(path, *args, **kwargs):
            if os.path.realpath(path).endswith("aaaaaaaaaaaa"):
                raise PermissionError(13, "Permission denied", path)
            real(path, *args, **kwargs)
        with mock.patch.object(self.release.shutil, "rmtree", rmtree), self.assertRaises(SystemExit) as stop:
            self.uninstall()
        self.assertIn("except what it says it kept", str(stop.exception))
        self.assertIn("aaaaaaaaaaaa kept: ", sys.stdout.getvalue())
        self.assertEqual(os.path.realpath(self.release.COMMAND),
                         os.path.realpath(os.path.join(self.root, "releases", "bbbbbbbbbbbb", "bin", "flights")))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "releases", "bbbbbbbbbbbb")))
        self.uninstall()
        self.assertEqual(self.gone(), [True] * 4)

    def test_uninstall_release_half_gone_can_run_again(self):
        self.installed()
        os.remove(self.release.CURRENT)
        self.uninstall()
        self.assertEqual(self.gone()[1:], [True] * 3)

    def test_uninstall_release_leaves_a_command_that_is_not_its_own(self):
        self.installed()
        os.remove(self.release.COMMAND)
        os.symlink("/usr/bin/true", self.release.COMMAND)
        self.uninstall()
        self.assertEqual(self.gone(), [False, True, True, True])

    def test_uninstall_release_with_nothing_installed_says_so(self):
        with self.assertRaises(SystemExit) as stop:
            self.uninstall()
        self.assertIn("flights is not installed", str(stop.exception))
        self.assertEqual(self.machine.log, [])

    def test_uninstall_release_piped_to_python_has_no_clients_script_beside_it(self):
        self.installed()
        with mock.patch.object(sys, "argv", ["-", "uninstall"]), self.assertRaises(SystemExit) as stop:
            self.release.main()
        self.assertIn("run flights uninstall", str(stop.exception))
        self.assertEqual((self.gone(), self.machine.log), ([False] * 4, []))
