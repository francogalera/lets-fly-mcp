"""The terminal's help and its mistyped commands, asked as bin/flights asks before Docker."""
import contextlib
import io
import re
import unittest

from letsfly import cli

# The 15 commands of the launcher, by hand: one it runs and the help does not know would never run
COMMANDS = ("search", "dates", "airports", "meta", "audit", "mcp", "links", "update", "rollback", "stop", "build",
            "image", "images", "test", "selftest")


def ask(*argv):
    """(exit code, stdout, stderr) of flights argv up to Docker."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as ended:
            code = ended.code
    return code, out.getvalue(), err.getvalue()


class Cli(unittest.TestCase):
    def test_help_is_the_same_however_it_is_asked(self):
        general = ask()
        self.assertEqual((general[0], general[2]), (0, ""))
        for argv in (["help"], ["-h"], ["--help"]):
            self.assertEqual(ask(*argv), general)

    def test_help_lists_use_before_development_and_where_to_go_on(self):
        text = ask("--help")[1]
        use, development = text.split("\ndevelopment:\n")
        listed = lambda part: {line.split()[0] for line in part.splitlines() if re.match(r"  \S", line)}
        self.assertEqual(listed(development), {"build", "test", "selftest", "audit", "meta", "image", "images"})
        self.assertEqual(listed(use) | listed(development), set(COMMANDS))
        self.assertIn("https://github.com/francogalera/lets-fly-mcp#readme", text)
        self.assertIn("https://github.com/francogalera/lets-fly-mcp/issues", text)

    def test_help_of_every_command_is_help_and_nothing_else(self):
        # bin/flights sends update and rollback to bin/release.py, help included
        for name in set(COMMANDS) - {"update", "rollback"}:
            for flag in ("-h", "--help"):
                with self.subTest(name, flag=flag):
                    code, out, err = ask(name, flag)
                    self.assertEqual((code, err), (0, ""))
                    self.assertTrue(out.startswith(f"usage: flights {name}"), out)

    def test_help_of_the_searches_describes_every_argument_with_an_example(self):
        arguments = {"search": ("ORIGIN", "DESTINATION", "DATE", "RETURN", "--limit", "--stay", "--dates", "--json"),
                     "dates": ("ORIGIN", "DESTINATION", "START", "END", "--stay", "--limit", "--json"),
                     "airports": ("QUERY", "--json")}
        for name, named in arguments.items():
            text = ask(name, "--help")[1]
            for argument in named:
                with self.subTest(name, argument=argument):
                    # Described on its own line, or on the next one when the name is long
                    self.assertRegex(text, rf"\n  {argument}(?: [A-Z]+)?(?:  +|\n {{10,}})\w")
            self.assertIn(f"examples:\n  flights {name} ", text)
        for name in ("search", "dates"):
            self.assertIn("YYYY-MM-DD", ask(name, "--help")[1])

    def test_help_examples_are_commands_that_run(self):
        for name in ("search", "dates", "airports"):
            for example in re.findall(rf"\n  flights ({name} .+)", ask(name, "--help")[1].split("examples:")[1]):
                with self.subTest(example):
                    self.assertEqual(ask(*re.findall(r"'[^']*'|\S+", example))[0], 10)

    def test_help_is_suggested_for_an_unknown_command(self):
        code, out, err = ask("serch", "EZE", "MAD")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "flights: unknown command 'serch'. Did you mean search?\n'flights --help' lists the commands\n")
        self.assertIn("Did you mean update?", ask("updat")[2])
        self.assertEqual(ask("xyzzy")[2], "flights: unknown command 'xyzzy'.\n'flights --help' lists the commands\n")

    def test_help_is_one_even_after_a_flag_that_is_no_command(self):
        for argv in (["-x"], ["--json"], ["-x", "--help"], ["--json", "--help"], ["--limit", "3", "-h"]):
            with self.subTest(argv):
                self.assertEqual(ask(*argv), (2, "", f"flights: unknown command '{argv[0]}'.\n"
                                                     "'flights --help' lists the commands\n"))

    def test_help_is_not_needed_by_a_command_that_can_run(self):
        for argv in (["search", "EZE", "MAD", "2027-03-01"], ["search", "EZE", "MAD", "mar", "--stay", "14"],
                     ["search", "XXQ", "MAD", "03/01/2027"], ["mcp"], ["images"], ["audit", "filters"],
                     ["test", "-k", "test_help"], ["selftest", "--no-filters"]):
            with self.subTest(argv):
                self.assertEqual(ask(*argv), (10, "", ""))

    def test_help_for_a_mistyped_argument_comes_before_docker(self):
        for argv, says in ((["search", "EZE", "MAD"], "required: DATE"),
                           (["search", "EZE", "MAD", "mar", "--stay", "abc"], "'abc' is not a stay"),
                           (["search", "EZE", "MAD", "mar", "2027-03-09"], "months take no RETURN"),
                           (["search", "EZE", "MAD", "2027-03-01", "--dates", "2"], "go with months"),
                           (["images", "now"], "unrecognized arguments: now")):
            with self.subTest(argv):
                code, out, err = ask(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(says, err)


if __name__ == "__main__":
    unittest.main()
