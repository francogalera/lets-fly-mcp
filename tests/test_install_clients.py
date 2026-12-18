"""The setup of a version: clients keep following current, and one that fails does not stop the others."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from test_release import load

FOREIGN = {"mcpServers": {"other": {"command": "/x"}}, "theme": "dark"}
MARKET = {"name": "mine", "plugins": [{"name": "other"}]}


class InstallClientsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        root = os.path.join(self.home, ".local", "share", "flights")
        version = os.path.join(root, "releases", "v1")
        for path, text in (("agent/flights.md", "---\ndescription: flights\n---\nbody\n"),
                           ("skills/broad-search/SKILL.md", "skill\n"), ("plugin/plugin.json", "{}\n")):
            os.makedirs(os.path.dirname(os.path.join(version, path)), exist_ok=True)
            with open(os.path.join(version, path), "w", encoding="utf-8") as f:
                f.write(text)
        self.current = os.path.join(root, "current")
        os.symlink(os.path.join("releases", "v1"), self.current)
        self.clients = load("install_clients", self.home, ("x", self.current))
        self.calls = []
        env = {"HOME": self.home, "XDG_CONFIG_HOME": "", "CODEX_HOME": ""}
        for patch in (mock.patch.dict(os.environ, env), mock.patch.object(self.clients.sys, "platform", "linux"),
                      mock.patch.object(subprocess, "run", self.fake_run)):
            patch.start()
            self.addCleanup(patch.stop)
        self.codex_fails = False

    def fake_run(self, args, **kwargs):
        self.calls.append(list(args))
        code = int(self.codex_fails and args[0] == "codex")
        return subprocess.CompletedProcess(args, code, "", "codex broke" if code else "")

    def path(self, *parts):
        return os.path.join(self.home, *parts)

    def put(self, text, *parts):
        os.makedirs(os.path.dirname(self.path(*parts)), exist_ok=True)
        with open(self.path(*parts), "w", encoding="utf-8") as f:
            f.write(text)

    def files(self):
        """Every file of the home outside the installed version, with what it holds; JSON as data."""
        out = {}
        for folder, _, names in os.walk(self.home):
            for name in names:
                path = os.path.join(folder, name)
                if "/.local/share/" in path:
                    continue
                with open(path, encoding="utf-8") as f:
                    out[os.path.relpath(path, self.home)] = json.load(f) if name.endswith(".json") else f.read()
        return out

    def remove(self):
        """(exit code, what it printed) of taking the clients out."""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = self.clients.remove()
        return code, out.getvalue()

    def set_up_with_others(self):
        """A machine with other people's entries in the files flights shares; what it held before flights."""
        self.put(json.dumps(FOREIGN), ".config", "Claude", "claude_desktop_config.json")
        self.put(json.dumps(MARKET), ".agents", "plugins", "marketplace.json")
        self.put("mine", ".claude", "skills", "broad-search", "notes.md")
        self.put("[mcp_servers.flights]\n", ".codex", "config.toml")
        before = self.files()
        which = mock.patch.object(self.clients.shutil, "which", return_value="/usr/bin/codex")
        which.start()
        self.addCleanup(which.stop)
        self.main()
        self.calls.clear()
        return before

    def test_uninstall_clients_leaves_what_was_there_before(self):
        before = self.set_up_with_others()
        code, out = self.remove()
        before.pop(".codex/config.toml")
        after = self.files()
        after.pop(".codex/config.toml")  # codex itself takes its entry out, here a fake
        self.assertEqual((code, after), (0, before))
        self.assertIn(["codex", "mcp", "remove", "flights"], self.calls)
        self.assertEqual([call[2:] for call in self.calls if call[0] == "systemctl"],
                         [["disable", "--now", "flights-links.service"], ["daemon-reload"]])
        self.assertEqual([line.split(":")[0] for line in out.splitlines()],
                         ["Claude Code", "Claude Desktop", "Codex", "Plugin", "Links"])

    def test_uninstall_clients_leaves_no_file_of_its_own_and_again_changes_nothing(self):
        with mock.patch.object(self.clients.shutil, "which", return_value=None):
            self.main()
            self.assertEqual(self.remove()[0], 0)
            self.assertEqual(self.files(), {})
            self.assertEqual(os.path.exists(self.path(".claude", "skills", "broad-search")), False)
            self.assertEqual(os.path.exists(self.path(".codex", "plugins", "flights")), False)
            code, out = self.remove()
        self.assertEqual((code, self.files()), (0, {}))
        self.assertIn("Claude Desktop: not installed, skipped", out)
        self.assertIn("Codex: not installed, skipped", out)

    def test_uninstall_clients_rewrites_no_file_without_its_entry(self):
        for parts in ((".config", "Claude", "claude_desktop_config.json"), (".agents", "plugins", "marketplace.json")):
            self.put('{"plugins":   [], "mcpServers": {}}', *parts)
        self.assertEqual(self.remove()[0], 0)
        for parts in ((".config", "Claude", "claude_desktop_config.json"), (".agents", "plugins", "marketplace.json")):
            with open(self.path(*parts), encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"plugins":   [], "mcpServers": {}}')

    def test_uninstall_clients_fails_for_one_it_cannot_undo_after_trying_the_rest(self):
        self.set_up_with_others()
        for broken in ("{not json", "[]", '{"mcpServers": ["x"]}'):
            with self.subTest(broken):
                self.put(broken, ".config", "Claude", "claude_desktop_config.json")
                self.main()
                self.calls.clear()
                code, out = self.remove()
                self.assertEqual(code, 1)
                self.assertRegex(out, "(?m)^Claude Desktop: failed: .*claude_desktop_config.json")
                self.assertIn(["systemctl", "--user", "disable", "--now", "flights-links.service"], self.calls)
        self.codex_fails = True
        self.put(json.dumps(FOREIGN), ".config", "Claude", "claude_desktop_config.json")
        code, out = self.remove()
        self.assertEqual(code, 1)
        self.assertIn("Codex: failed: codex mcp remove: codex broke", out)

    def test_uninstall_clients_says_what_a_codex_no_longer_there_still_holds(self):
        self.put("[mcp_servers.flights]\n", ".codex", "config.toml")
        with mock.patch.object(self.clients.shutil, "which", return_value=None):
            code, out = self.remove()
        self.assertEqual(code, 0)
        self.assertIn(f"Codex: not installed, skipped; {self.path('.codex', 'config.toml')} still names flights", out)

    def test_uninstall_clients_fails_while_the_link_server_it_could_not_stop_still_answers(self):
        for platform, unit in (("linux", (".config", "systemd", "user", "flights-links.service")),
                               ("darwin", ("Library", "LaunchAgents", "lets-fly.links.plist"))):
            for answers in (True, False):
                self.put("unit", *unit)
                stop = mock.patch.object(self.clients, "_run", return_value="Failed to connect to bus")
                with self.subTest(platform, answers=answers), stop, \
                        mock.patch.object(self.clients.sys, "platform", platform), \
                        mock.patch.object(self.clients, "answers", return_value=answers):
                    code, out = self.remove()
                    self.assertEqual((code, os.path.exists(self.path(*unit))), (int(answers), answers))
                    self.assertIn("Links: failed: Failed to connect to bus" if answers else "Links: service removed", out)

    def test_uninstall_clients_on_a_mac_unloads_the_links_agent(self):
        self.put("plist", "Library", "LaunchAgents", "lets-fly.links.plist")
        with mock.patch.object(self.clients.sys, "platform", "darwin"):
            self.assertEqual(self.remove()[0], 0)
        self.assertEqual([call[:2] for call in self.calls], [["launchctl", "bootout"]])
        self.assertEqual(self.files(), {})

    def main(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.clients.main()
        return out.getvalue()

    def test_the_setup_ends_with_the_isolation_check_of_its_own_launcher(self):
        self.main()
        self.assertEqual(self.calls[-1], [os.path.join(self.current, "bin", "flights"), "_isolation"])

    def test_clients_keep_current_and_not_the_version_it_points_at(self):
        self.main()
        with open(self.path(".codex", "plugins", "flights", "mcp.json"), encoding="utf-8") as f:
            server = json.load(f)["mcpServers"]["flights"]
        self.assertEqual(server["command"], os.path.join(self.current, "bin", "flights"))

    def test_a_client_that_fails_is_skipped_and_the_rest_still_run(self):
        os.makedirs(self.path(".config", "Claude"))
        with open(self.path(".config", "Claude", "claude_desktop_config.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.codex_fails = True
        with mock.patch.object(self.clients.shutil, "which", return_value="/usr/bin/codex"):
            out = self.main()
        self.assertIn("claude_desktop: skipped: ", out)
        self.assertIn("claude_desktop_config.json", out)
        self.assertIn("Codex: skipped, codex mcp add failed: codex broke; it keeps what it had", out)
        self.assertTrue(os.path.exists(self.path(".codex", "plugins", "flights", "mcp.json")))
        self.assertIn(["systemctl", "--user", "restart", "flights-links.service"], self.calls)
        self.assertTrue(os.path.exists(self.path(".claude", "agents", "flights.md")))

    def test_a_client_config_of_another_shape_is_skipped_and_the_rest_still_run(self):
        os.makedirs(self.path(".config", "Claude"))
        with open(self.path(".config", "Claude", "claude_desktop_config.json"), "w", encoding="utf-8") as f:
            f.write("[]")
        os.makedirs(self.path(".agents", "plugins"))
        with open(self.path(".agents", "plugins", "marketplace.json"), "w", encoding="utf-8") as f:
            f.write('{"plugins": ["x"]}')
        out = self.main()
        self.assertIn("claude_desktop: skipped: ", out)
        self.assertIn("plugin: skipped: ", out)
        self.assertIn("marketplace.json", out)
        self.assertIn(["systemctl", "--user", "restart", "flights-links.service"], self.calls)

    def test_an_agent_with_no_description_skips_the_clients_that_need_it(self):
        with open(os.path.join(self.current, "agent", "flights.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: flights\n---\nbody\n")
        out = self.main()
        self.assertIn("plugin: skipped: ", out)
        self.assertIn("no description line", out)
        self.assertIn(["systemctl", "--user", "restart", "flights-links.service"], self.calls)

    def test_a_client_that_is_not_installed_is_skipped_without_trying(self):
        with mock.patch.object(self.clients.shutil, "which", return_value=None):
            out = self.main()
        self.assertIn("Claude Desktop: not installed, skipped", out)
        self.assertIn("Codex: not installed, skipped", out)
        self.assertFalse([call for call in self.calls if call[0] == "codex"])

    def test_a_failure_copying_for_claude_code_stops_the_setup(self):
        with open(self.path(".claude"), "w", encoding="utf-8") as f:
            f.write("a file where the folder goes")
        with self.assertRaises(OSError):
            self.main()
        self.assertEqual(self.calls, [])
