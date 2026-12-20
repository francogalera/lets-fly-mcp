"""The container the terminal's commands share: when its main process ends, and what a command does on entering and
when its stdin ends. Real processes and locks."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

KEEP = "from letsfly.cli import shared; shared.keep({idle}, {path!r}, 0.02, {lease})"
DONE = ("import time; from letsfly.cli import progress, shared; progress.ON = True; shared.enter({path!r}); progress.step('1 of 2'); "
        "start = time.monotonic(); progress.done(); print(time.monotonic() - start)")
TURNS = ("import time; from letsfly.cli import progress; progress.ON, progress.PATIENCE = True, 0; progress.step('1 of 2'); "
         "time.sleep(0.7); progress.step('2 of 2'); time.sleep(0.2); progress.done(); time.sleep(0.3)")
COMMAND = "import time; from letsfly.cli import shared; shared.enter({path!r}); print('in', flush=True); time.sleep({for_s})"


class Shared(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "commands")

    def run_code(self, code, stderr=None, **values):
        process = subprocess.Popen([sys.executable, "-I", "-c", code.format(path=self.path, **values)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, text=True)
        self.addCleanup(lambda: (process.kill(), process.communicate()))
        return process

    def keep(self, idle, lease=0):
        process = self.run_code(KEEP, idle=idle, lease=lease)
        deadline = time.monotonic() + 5
        while not os.path.exists(self.path) and time.monotonic() < deadline:
            time.sleep(0.01)
        return process

    def command(self, for_s=30):
        """A command that is already in."""
        process = self.run_code(COMMAND, for_s=for_s)
        self.assertEqual(process.stdout.readline(), "in\n")
        return process

    def test_shared_container_ends_after_its_idle_time(self):
        start = time.monotonic()
        self.assertEqual(self.keep(0.5).wait(5), 0)
        self.assertGreaterEqual(time.monotonic() - start, 0.5)

    def test_shared_container_counts_its_idle_time_from_the_last_command(self):
        keeper = self.keep(0.6)
        command = self.command(for_s=0.9)
        command.wait(5)
        with self.assertRaises(subprocess.TimeoutExpired):
            keeper.wait(0.4)
        self.assertEqual(keeper.wait(5), 0)

    def test_shared_container_retired_ends_at_once_when_no_command_runs(self):
        keeper = self.keep(60)
        time.sleep(0.3)
        keeper.send_signal(signal.SIGTERM)
        self.assertEqual(keeper.wait(2), 0)

    def test_shared_container_retired_lets_its_command_end(self):
        keeper, command = self.keep(60), self.command(for_s=1)
        keeper.send_signal(signal.SIGTERM)
        with self.assertRaises(subprocess.TimeoutExpired):
            keeper.wait(0.4)
        self.assertEqual((command.wait(5), keeper.wait(5)), (0, 0))

    def test_shared_container_retired_waits_for_a_command_on_its_way(self):
        keeper = self.keep(60, lease=1)
        time.sleep(1.2)
        os.utime(self.path)  # as bin/flights does before its docker exec
        keeper.send_signal(signal.SIGTERM)
        with self.assertRaises(subprocess.TimeoutExpired):
            keeper.wait(0.6)
        self.assertEqual(keeper.wait(5), 0)

    def test_shared_container_that_is_ending_lets_no_command_in(self):
        self.keep(0.1).wait(5)
        command = self.run_code(COMMAND, for_s=30)
        self.assertEqual((command.wait(5), command.stdout.read()), (75, ""))

    def test_shared_container_runs_several_commands_at_once(self):
        self.command(), self.command()

    def test_shared_command_ends_with_its_stdin(self):
        command = self.command()
        command.stdin.close()
        self.assertEqual(command.wait(5), 130)
        command.stdin = None

    def done(self, answer):
        """Seconds a command takes to go on after it asks for its step to be erased, and what it said."""
        process = self.run_code(DONE, subprocess.PIPE)
        said = process.stderr.readline(), process.stderr.readline()
        if answer:
            process.stdin.write("\n")
            process.stdin.flush()
        return float(process.stdout.readline()), said

    def test_progress_waits_for_the_line_to_be_gone(self):
        seconds, said = self.done(answer=True)
        self.assertRegex("".join(said), r"^STEP . 1 of 2 · 0 s\nSTEP \n$")
        self.assertLess(seconds, 0.9)

    def test_progress_turns_until_it_is_done(self):
        process = self.run_code(TURNS, subprocess.PIPE)
        _, said = process.communicate()
        lines = said.splitlines()
        self.assertGreater(len(set(lines)), 2)
        self.assertEqual((lines[-1], lines.count("STEP ")), ("STEP ", 1))
        # The seconds are the search's, whatever step it is on
        self.assertEqual({line[7:] for line in lines if "2 of 2" in line}, {"2 of 2 · 1 s"})

    def test_progress_gives_up_on_a_terminal_that_does_not_answer(self):
        self.assertGreaterEqual(self.done(answer=False)[0], 1)

    def test_shared_command_killed_does_not_hold_the_container(self):
        keeper, command = self.keep(60), self.command()
        command.kill()
        command.wait(5)
        keeper.send_signal(signal.SIGTERM)
        self.assertEqual(keeper.wait(2), 0)


if __name__ == "__main__":
    unittest.main()
