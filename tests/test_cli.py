"""The terminal's help and its mistyped commands, asked as bin/flights asks before Docker."""
import contextlib
import io
import re
import unittest
from datetime import date, timedelta

from fake_pages import leg, page, row
from test_decode import NOW

from letsfly import models, search, tools
from letsfly.cli import args as cli
from letsfly.sources.google import client

# The 16 commands of the launcher, by hand: one it runs and the help does not know would never run
COMMANDS = ("search", "dates", "airports", "meta", "audit", "mcp", "links", "update", "rollback", "uninstall", "stop",
            "build", "image", "images", "test", "selftest")


class Tty(io.StringIO):
    def isatty(self):
        return True


def ask(*argv, stderr=io.StringIO):
    """(exit code, stdout, stderr) of flights argv up to Docker."""
    out, err = io.StringIO(), stderr()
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
        # bin/flights sends these to bin/release.py, help included
        for name in set(COMMANDS) - {"update", "rollback", "uninstall"}:
            for flag in ("-h", "--help"):
                with self.subTest(name, flag=flag):
                    code, out, err = ask(name, flag)
                    self.assertEqual((code, err), (0, ""))
                    self.assertTrue(out.startswith(f"usage: flights {name}"), out)

    def test_help_of_the_searches_describes_every_argument_with_an_example(self):
        arguments = {"search": ("ORIGIN", "DESTINATION", "DATE", "RETURN", "--limit", "--json"),
                     "dates": ("ORIGIN", "DESTINATION", "START", "END", "--stay", "--limit", "--details", "--json"),
                     "airports": ("QUERY", "--limit", "--json")}
        for name, named in arguments.items():
            text = ask(name, "--help")[1]
            for argument in named:
                with self.subTest(name, argument=argument):
                    # Described on its own line, or on the next one when the name is long
                    self.assertRegex(text, rf"\n  {argument}(?: [A-Z]+)?(?:  +|\n {{10,}})\w")
            self.assertIn(f"examples:\n  flights {name} ", text)
        for name, other in (("search", "dates"), ("dates", "search")):
            text = ask(name, "--help")[1]
            self.assertIn("YYYY-MM-DD", text)
            self.assertIn(f"'flights {other}'", text.split("\n\n")[1])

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
        for argv in (["search", "EZE", "MAD", "2027-03-01"], ["dates", "EZE", "MAD", "mar", "--stay", "14"],
                     ["dates", "EZE", "MAD", "2027-03-01", "--stay", "14", "2027-03-31", "--details", "2"],
                     ["search", "EZE", "MAD", "2027-03-01", "--limit", "5", "2027-03-15"],
                     ["search", "XXQ", "MAD", "03/01/2027"], ["mcp"], ["images"], ["audit", "filters"],
                     ["test", "-k", "test_help"], ["selftest", "--no-filters"]):
            with self.subTest(argv):
                self.assertEqual(ask(*argv), (10, "", ""))

    def test_help_for_a_mistyped_argument_comes_before_docker(self):
        for argv, says in ((["search", "EZE", "MAD"], "required: DATE"),
                           (["dates", "EZE", "MAD", "mar", "--stay", "abc"], "'abc' is not a stay"),
                           (["dates", "EZE", "MAD", "mar", "--details", "0"], "'0' is not a number of dates"),
                           (["dates", "EZE", "MAD", "mar", "--details", "11"], "'11' is not a number of dates from 1 to 10"),
                           (["airports", "London", "--limit", "0"], "'0' is not a number of airports"),
                           (["airports", "London", "--limit", "-3"], "'-3' is not a number of airports"),
                           (["dates", "EZE", "MAD", "mar", "2027-03-09"], "months take no END"),
                           (["dates", "EZE", "MAD", "2027-03-01"], "START needs an END"),
                           (["search", "EZE", "MAD", "2027-03-01", "--stay", "14"], "unrecognized arguments: --stay"),
                           (["images", "now"], "unrecognized arguments: now")):
            with self.subTest(argv):
                code, out, err = ask(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(says, err)

    def test_months_go_in_dates_and_search_says_so(self):
        for flags in ([], ["--stay", "14", "--dates", "2"], ["2027-04-01"], ["--json"]):
            with self.subTest(flags):
                code, out, err = ask("search", "EZE", "mad", "Mar-apr", *flags)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("error: months go in dates: flights dates EZE mad Mar-apr --details 3\n", err)

    def test_first_line_names_the_search_in_a_terminal_and_nowhere_else(self):
        for argv, line in (("search EZE mad 2027-03-01", "Searching EZE → MAD on 2027-03-01…"),
                           ("search EZE MAD 2027-03-01 2027-03-15 --json",
                            "Searching EZE → MAD on 2027-03-01, back on 2027-03-15…"),
                           ("airports london", "Searching airports for london…"),
                           ("meta EZE MAD 2027-03-01", "Searching EZE → MAD on 2027-03-01…")):
            with self.subTest(argv):
                self.assertEqual(ask(*argv.split(), stderr=Tty), (10, "", f"{line}\n"))
                self.assertEqual(ask(*argv.split()), (10, "", ""))

    def test_first_line_of_a_range_says_how_many_dates_it_is_after_and_the_stay(self):
        for argv, line in (
                ("dates EZE MAD mar", "in Mar for the 10 cheapest dates to fly EZE → MAD one way"),
                ("dates EZE MAD mar-apr --stay 14 --limit 1",
                 "from Mar to Apr for the cheapest date to fly EZE → MAD and stay 14 days"),
                ("dates EZE MAD mar --limit 2 --details 4", "in Mar for the 4 cheapest dates to fly EZE → MAD one way"),
                ("dates EZE MAD mar --details 2 --limit 5", "in Mar for the 5 cheapest dates to fly EZE → MAD one way"),
                ("dates EZE MAD 2027-03-01 2027-03-31",
                 "from 01 Mar to 31 Mar for the 10 cheapest dates to fly EZE → MAD one way"),
                ("dates EZE MAD 2027-03-01 2027-03-31 --stay 14-21 --limit 5",
                 "from 01 Mar to 31 Mar for the 5 cheapest dates to fly EZE → MAD and stay 14 to 21 days"),
                ("dates EZE MAD 2027-03-01 2027-03-31 --limit 0", "from 01 Mar to 31 Mar to fly EZE → MAD one way"),
                # Few enough to show them all
                ("dates EZE MAD 2027-03-01 2027-03-02 --stay 1-1",
                 "from 01 Mar to 02 Mar to fly EZE → MAD and stay 1 day")):
            with self.subTest(argv):
                self.assertEqual(ask(*argv.split(), stderr=Tty), (10, "", f"Checking every day {line}…\n"))
                self.assertEqual(ask(*argv.split()), (10, "", ""))

    def test_first_line_is_only_for_searches(self):
        for argv in (["mcp"], ["build"], ["audit", "filters"], ["selftest"]):
            with self.subTest(argv):
                self.assertEqual(ask(*argv, stderr=Tty), (10, "", ""))

    def test_first_line_of_a_reversed_range_is_in_order_after_a_notice_that_scripts_get_too(self):
        today = date.today()
        first, last, past = (today + timedelta(days=n) for n in (20, 60, -30))
        # A range that starts in the past is searched from today
        for end, start in ((first, first), (past, today), (f"{first.year}-{first.month}-{first.day}", first)):
            argv = ["dates", "EZE", "MAD", str(last), str(end), "--json"]
            notice = f"flights: START comes after END, so the range searched is {start} to {last}\n"
            with self.subTest(end=end):
                self.assertEqual(ask(*argv), (10, "", notice))
                code, out, err = ask(*argv, stderr=Tty)
                self.assertEqual((code, out), (10, ""))
                self.assertRegex(err, f"^{notice}Checking every day from {start:%d} [A-Z][a-z]{{2}} to {last:%d} ")

    def test_first_line_leaves_a_range_it_cannot_read_to_its_error(self):
        for start, end in (("2027-03-01", "03/01/2027"), ("tomorrow", "2027-03-01"), ("2027-03-01", "2027-03-01")):
            with self.subTest(start=start, end=end):
                self.assertEqual(ask("dates", "EZE", "MAD", start, end), (10, "", ""))


if __name__ == "__main__":
    unittest.main()


class Rows(unittest.TestCase):
    """The terminal lines other flights up in columns, so it asks for them as rows; the agent gets one line each."""

    def setUp(self):
        self.real = client.fetch, client.sleep, models.now
        client.sleep, models.now = lambda seconds: None, lambda: NOW
        client.fetch = lambda url: page([row([leg(f"AR{1300 + n}", "AEP", "MDZ", f"2026-12-10 {8 + n:02d}:00",
                                                  f"2026-12-10 {9 + n:02d}:50", "Aerolíneas")], 100 + n, 110)
                                         for n in range(6)])

    def tearDown(self):
        client.fetch, client.sleep, models.now = self.real

    def test_tools_has_no_rows_switch(self):
        found = search.flights(search.FlightRequest(origin="AEP", destination="MDZ", date="2026-12-10", currency="EUR"))
        lines, rows = tools.flights(found, 5), tools.flights(found, 5, rows=True)
        self.assertFalse(hasattr(tools, "ROWS"))
        self.assertEqual([line.split(" | ")[0] for line in lines["others"]], ["101.00", "102.00", "103.00", "104.00"])
        self.assertEqual([type(r).__name__ for r in rows["others"]], ["dict"] * 4)
        self.assertEqual([r["price"] for r in rows["others"]], [101.0, 102.0, 103.0, 104.0])
