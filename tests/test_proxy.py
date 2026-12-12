"""The proxy's budget routes over a socket pair, with the trace, the clock and the shared file faked: the routes and
their limits, then what it counts per egress IP."""
import contextlib
import importlib.util
import io
import json
import os
import re
import socket
import tempfile
import unittest
from datetime import datetime, timezone

PROXY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docker", "proxy.py")
BUDGET = importlib.util.spec_from_file_location("budget", os.path.join(os.path.dirname(PROXY), "..", "bin", "budget.py"))
budget = importlib.util.module_from_spec(BUDGET)
BUDGET.loader.exec_module(budget)
NOW = datetime(2026, 11, 10, 12, tzinfo=timezone.utc).timestamp()
IP, OTHER_IP = "203.0.113.7", "198.51.100.9"


class Base(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("proxy", PROXY)
        self.proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.proxy)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = os.path.join(tmp.name, "budget.log")
        self.now, self.ip, self.traces = NOW, IP, 0
        self.proxy.SESSION, self.proxy.TRACE_HOST = "flights-1-1", "meta.example"
        self.proxy.BUDGET_FILE = self.file
        self.proxy.clock = lambda: self.now
        self.proxy.fetch_trace = self.fake_trace

    def fake_trace(self):
        self.traces += 1
        if self.ip is None:
            raise OSError("no route")
        return f"fl=1\nh=meta.example\nip={self.ip}\nts=1\n"

    def write(self, *lines, tail=""):
        with open(self.file, "w") as f:
            f.write("".join(f"{line}\n" for line in lines) + tail)

    def raw(self, data):
        """Sends one request to handle() and returns (status line, headers, body, stdout lines)."""
        a, b = socket.socketpair()
        a.sendall(data)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.proxy.handle(b)
        got = b""
        while chunk := a.recv(65536):
            got += chunk
        a.close()
        head, body = got.split(b"\r\n\r\n", 1)
        first, *rest = head.decode().split("\r\n")
        headers = dict(line.split(": ", 1) for line in rest)
        return first, headers, body, [" ".join(line.split()[1:]) for line in out.getvalue().splitlines()]

    def call(self, method, path):
        """Status line, JSON body and stdout lines of one budget request."""
        first, _, body, out = self.raw(f"{method} {path} HTTP/1.1\r\nHost: proxy:3128\r\n\r\n".encode())
        return first, json.loads(body), out

    def counted(self, method, path):
        """The body without its streak, for the tests of the count, the block and the limits."""
        return {k: v for k, v in self.call(method, path)[1].items() if not k.startswith("streak_")}


class ProxyRoutes(Base):
    def test_get_traces_and_answers_the_count(self):
        first, headers, body, out = self.raw(b"GET /budget HTTP/1.1\r\nHost: proxy:3128\r\n\r\n")
        self.assertEqual(first, "HTTP/1.1 200 OK")
        self.assertEqual(json.loads(body), {"used_last_hour": 0})
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Content-Length"], str(len(body)))
        self.assertEqual(headers["Connection"], "close")
        self.assertEqual(out, ["TRACE meta.example:443 flights-1-1"])

    def test_spend_annotates_and_counts_it(self):
        self.assertEqual(
            self.call("POST", "/budget/spend"),
            ("HTTP/1.1 200 OK", {"used_last_hour": 1, "streak_started_at": "2026-11-10T12:00:00Z", "streak_seconds": 0,
                                 "streak_resets_in": 390},
             ["TRACE meta.example:443 flights-1-1", "spend 203.0.113.7"]),
        )

    def test_block_annotates_and_answers_it(self):
        first, body, out = self.call("POST", "/budget/block")
        self.assertEqual(body, {"used_last_hour": 0, "blocked_at": "2026-11-10T12:00:00Z"})
        self.assertEqual(out[-1], "block 203.0.113.7")

    def test_budget_line_has_three_fields(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.proxy.budget("spend")
        self.assertIn("BUDGET spend 203.0.113.7\n", out.getvalue())

    def test_anything_else_is_403_and_never_traced(self):
        for request, logged in [
            (b"GET /budget/x HTTP/1.1\r\n\r\n", "BLOCK ? flights-1-1"),
            (b"GET /budget/spend HTTP/1.1\r\n\r\n", "BLOCK ? flights-1-1"),
            (b"POST /budget HTTP/1.1\r\n\r\n", "BLOCK ? flights-1-1"),
            (b"GET http://proxy:3128/budget HTTP/1.1\r\n\r\n", "BLOCK proxy:3128 flights-1-1"),
            (b"GET / HTTP/1.1\r\n\r\n", "BLOCK ? flights-1-1"),
        ]:
            with self.subTest(request):
                first, headers, body, out = self.raw(request)
                self.assertEqual((first, body, out), ("HTTP/1.1 403 Forbidden", b"", [logged]))
        self.assertEqual(self.traces, 0)

    def test_a_hostile_target_is_refused_on_one_plain_line(self):
        forged = b"CONNECT x\nBUDGET\tblock\t9.9.9.9\n2026-11-10T00:00:00Z\tALLOW\tevil.com:443\n HTTP/1.1\r\n\r\n"
        others = [f"CONNECT {t} HTTP/1.1\r\n\r\n".encode("latin-1") for t in
                  ("www.google.com\r:443", "x\tBUDGET\tblock:443", "x\x00y:443", "\x1b[2Jx:443", "a" * 1500 + ":443",
                   "www.google.com:443\n")]
        attempt = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ BLOCK [!-~]{1,255} flights-1-1\n")
        self.proxy.ALLOW = {"www.google.com"}
        for request in [forged, *others]:
            with self.subTest(request[:40]):
                a, b = socket.socketpair()
                a.sendall(request)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.proxy.handle(b)
                self.assertTrue(a.recv(64).startswith(b"HTTP/1.1 403 Forbidden\r\n"))
                a.close()
                self.assertRegex(out.getvalue(), rf"\A{attempt.pattern}\Z")
                if request is forged:
                    printed = out.getvalue()
        egress = io.StringIO()
        budget.split(io.StringIO(printed), "flights-1-1", self.file, egress)
        self.assertFalse(os.path.exists(self.file))
        self.assertEqual(len(egress.getvalue().splitlines()), 1)

    def test_a_backslash_in_a_target_logs_apart_from_the_byte_it_spells(self):
        logged = []
        for target in ("evil\nx:443", "evil\\x0ax:443"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.proxy.log("BLOCK", target)
            logged.append(out.getvalue().split(" ")[2])
        self.assertEqual(logged, ["evil\\x0ax:443", "evil\\x5cx0ax:443"])

    def test_a_failed_trace_still_annotates_with_the_last_ip_measured_and_logs_why(self):
        self.call("GET", "/budget")
        self.now, self.ip = NOW + 30, None
        first, body, out = self.call("POST", "/budget/spend")
        self.assertEqual((first, body.get("used_last_hour")), ("HTTP/1.1 200 OK", 1))
        self.assertEqual(out, ["TRACE meta.example:443 flights-1-1", "ERROR trace:OSError flights-1-1", "spend 203.0.113.7"])

    def test_a_failed_trace_with_no_ip_yet_annotates_unknown_counted_against_the_ip(self):
        self.ip = None
        first, _, out = self.call("POST", "/budget/spend")
        self.assertEqual((first, out[-1]), ("HTTP/1.1 200 OK", "spend unknown"))
        self.assertEqual(self.call("GET", "/budget")[0], "HTTP/1.1 502 Bad Gateway")
        self.write("2026-11-10T12:00:00Z spend unknown flights-2-2")
        self.ip, self.now = IP, NOW + 60
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 2})

    def test_redirect_route_logs_one_line_without_query_and_never_traces(self):
        reported = "/google/redirect?status=302&to=www.google.com%2Fsorry%2Findex%3Fcontinue%3Dx"
        first, body, out = self.call("POST", reported)
        self.assertEqual((first, body, out),
                         ("HTTP/1.1 200 OK", {}, ["REDIRECT 302:www.google.com/sorry/index flights-1-1"]))
        self.assertEqual(self.traces, 0)

    def test_redirect_route_refuses_a_status_that_is_no_redirect(self):
        for query in ("status=200&to=x", "status=3xx&to=x", "status=%C2%B3%C2%B3%C2%B3&to=x", "to=x", "status=302"):
            with self.subTest(query):
                first, _, out = self.call("POST", f"/google/redirect?{query}")
                self.assertEqual((first, out), ("HTTP/1.1 400 Bad Request", []))

    def test_redirect_route_keeps_a_hostile_target_on_one_escaped_line(self):
        _, _, out = self.call("POST", "/google/redirect?status=301&to=evil%0ABUDGET%20block%209.9.9.9%0A%20x")
        self.assertEqual(out, ["REDIRECT 301:evil\\x0aBUDGET\\x20block\\x209.9.9.9\\x0a\\x20x flights-1-1"])

    def test_redirect_route_logs_60_per_rolling_hour(self):
        for i in range(60):
            self.now = NOW + 50 * i
            self.assertEqual(self.call("POST", "/google/redirect?status=302&to=a")[0], "HTTP/1.1 200 OK")
        self.now = NOW + 3590
        self.assertEqual(self.call("POST", "/google/redirect?status=302&to=a")[:3:2],
                         ("HTTP/1.1 429 Too Many Requests", []))
        self.now = NOW + 3600
        self.assertEqual(self.call("POST", "/google/redirect?status=302&to=a")[0], "HTTP/1.1 200 OK")

    def test_one_annotation_per_second_per_kind(self):
        self.call("POST", "/budget/spend")
        self.now = NOW + 0.5
        self.assertEqual(self.counted("POST", "/budget/block"), {"used_last_hour": 1, "blocked_at": "2026-11-10T12:00:00Z"})
        self.now = NOW + 0.7
        self.assertEqual(
            self.call("POST", "/budget/spend"),
            ("HTTP/1.1 429 Too Many Requests", {"error": "too many annotations"}, []),
        )
        self.now = NOW + 1.2
        first, _, out = self.call("POST", "/budget/block")
        self.assertEqual((first, out), ("HTTP/1.1 429 Too Many Requests", []))
        self.assertEqual(self.counted("POST", "/budget/spend"), {"used_last_hour": 2})

    def test_block_accepted_after_the_spends_hit_their_limit(self):
        for i in range(240):
            self.now = NOW + 14 * i
            self.call("POST", "/budget/spend")
        self.now = NOW + 3360
        self.assertEqual(self.call("POST", "/budget/spend")[0], "HTTP/1.1 429 Too Many Requests")
        self.now = NOW + 3365
        first, _, out = self.call("POST", "/budget/block")
        self.assertEqual((first, out), ("HTTP/1.1 200 OK", ["TRACE meta.example:443 flights-1-1", "block 203.0.113.7"]))
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 240, "blocked_at": "2026-11-10T12:56:05Z"})

    def test_240_annotations_per_rolling_hour(self):
        for i in range(240):
            self.now = NOW + 15 * i
            self.assertEqual(self.call("POST", "/budget/spend")[0], "HTTP/1.1 200 OK")
        self.now = NOW + 3590
        self.assertEqual(self.call("POST", "/budget/spend")[0], "HTTP/1.1 429 Too Many Requests")
        self.now = NOW + 3600
        self.assertEqual(self.counted("POST", "/budget/spend"), {"used_last_hour": 240})


class ProxyCount(Base):
    def test_own_line_counts_once_before_and_after_the_file_has_it(self):
        self.call("POST", "/budget/spend")
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 1})
        self.write("2026-11-10T12:00:00Z spend 203.0.113.7 flights-1-1")
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 1})

    def test_other_sessions_count_per_ip_and_an_ip_change_resets(self):
        self.write(
            "2026-11-10T11:10:00Z spend 203.0.113.7 flights-2-2",
            "2026-11-10T11:20:00Z spend 203.0.113.7 flights-3-3",
            "2026-11-10T11:30:00Z spend 198.51.100.9 flights-2-2",
        )
        self.call("POST", "/budget/spend")
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 3})
        self.ip, self.now = OTHER_IP, NOW + 61
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 1})

    def test_old_and_broken_lines_are_ignored(self):
        self.write(
            "2026-11-10T10:59:59Z spend 203.0.113.7 flights-2-2",
            "2026-11-10T11:00:01Z spend 203.0.113.7 flights-2-2",
            "2026-11-10T11:30:00Z spend 203.0.113.7",
            "2026-11-10T11:30:00Z spend 203.0.113.999 flights-2-2",
            "2026-13-10T11:30:00Z spend 203.0.113.7 flights-2-2",
            "2026-11-10T11:30:00Z spent 203.0.113.7 flights-2-2",
            "2026-11-10T11:30:00Z spend 203.0.113.7 session-2-2",
            "garbage",
            tail="2026-11-10T11:30:00Z spend 203.0.113.7 flights-2-2",
        )
        self.assertEqual(self.call("GET", "/budget")[1], {"used_last_hour": 1})

    def test_missing_file_counts_nothing(self):
        self.assertEqual(self.call("GET", "/budget")[1], {"used_last_hour": 0})

    def test_latest_block_within_13_hours(self):
        self.write("2026-11-09T22:59:59Z block 203.0.113.7 flights-2-2")
        self.assertEqual(self.call("GET", "/budget")[1], {"used_last_hour": 0})
        self.write(
            "2026-11-09T22:59:59Z block 203.0.113.7 flights-2-2",
            "2026-11-09T23:00:01Z block 203.0.113.7 flights-2-2",
            "2026-11-09T23:30:00Z block 203.0.113.7 flights-3-3",
            "2026-11-10T02:00:00Z block 198.51.100.9 flights-3-3",
        )
        self.assertEqual(self.call("GET", "/budget")[1], {"used_last_hour": 0, "blocked_at": "2026-11-09T23:30:00Z"})

    def test_block_cleared_by_a_later_spend_from_the_same_ip(self):
        self.write(
            "2026-11-10T09:00:00Z block 203.0.113.7 flights-2-2",
            "2026-11-10T09:30:00Z spend 198.51.100.9 flights-3-3",
        )
        self.assertEqual(self.call("GET", "/budget")[1], {"used_last_hour": 0, "blocked_at": "2026-11-10T09:00:00Z"})
        self.write(
            "2026-11-10T09:00:00Z block 203.0.113.7 flights-2-2",
            "2026-11-10T09:30:00Z spend 203.0.113.7 flights-3-3",
        )
        self.assertEqual(self.call("GET", "/budget")[1], {"used_last_hour": 0})

    def test_own_spend_clears_a_block_from_the_file(self):
        self.write("2026-11-10T11:00:00Z block 203.0.113.7 flights-2-2")
        self.assertEqual(self.counted("POST", "/budget/spend"), {"used_last_hour": 1})

    def test_trace_reused_under_60_seconds_and_measured_again_after(self):
        self.write("2026-11-10T11:30:00Z spend 198.51.100.9 flights-2-2")
        self.call("GET", "/budget")
        self.ip, self.now = OTHER_IP, NOW + 59
        self.assertEqual((self.call("GET", "/budget")[1], self.traces), ({"used_last_hour": 0}, 1))
        self.now = NOW + 60
        self.assertEqual((self.call("GET", "/budget")[1], self.traces), ({"used_last_hour": 1}, 2))

    def test_a_failed_trace_is_not_tried_again_for_60_seconds(self):
        self.call("GET", "/budget")
        self.now, self.ip = NOW + 30, None
        self.call("POST", "/budget/spend")
        self.now = NOW + 59
        first, _, out = self.call("POST", "/budget/spend")
        self.assertEqual((first, out, self.traces), ("HTTP/1.1 200 OK", ["spend 203.0.113.7"], 2))
        self.now = NOW + 90
        self.call("POST", "/budget/spend")
        self.assertEqual(self.traces, 3)

    def test_a_failed_trace_annotates_unknown_once_the_ip_measured_is_old(self):
        self.call("GET", "/budget")
        self.now, self.ip = NOW + 3000, None
        self.assertEqual(self.call("POST", "/budget/spend")[2][-1], "spend unknown")

    def test_an_unknown_block_counts_for_any_ip_one_hour(self):
        self.write("2026-11-10T11:30:00Z block unknown flights-2-2", "2026-11-10T09:00:00Z block unknown flights-3-3")
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 0, "blocked_at": "2026-11-10T11:30:00Z"})
        self.now = NOW + 1800
        self.assertEqual(self.counted("GET", "/budget"), {"used_last_hour": 0})

    def test_post_always_traces(self):
        self.call("GET", "/budget")
        self.now = NOW + 5
        self.call("POST", "/budget/spend")
        self.assertEqual(self.traces, 2)


class Streak(Base):
    """The IP's running streak: searches with no GraphQL that reached the origin between them and no pause of 390 s."""

    def streak(self):
        body = self.call("GET", "/budget")[1]
        return body.get("streak_started_at"), body.get("streak_seconds"), body.get("streak_resets_in")

    def test_graphql_annotates_its_own_kind(self):
        self.assertEqual(
            self.call("POST", "/budget/graphql"),
            ("HTTP/1.1 200 OK", {"used_last_hour": 0}, ["TRACE meta.example:443 flights-1-1", "graphql 203.0.113.7"]),
        )

    def test_it_runs_from_the_first_search_and_says_when_it_ends_by_itself(self):
        self.call("POST", "/budget/spend")
        self.now = NOW + 100
        self.call("POST", "/budget/spend")
        self.now = NOW + 200
        self.assertEqual(self.streak(), ("2026-11-10T12:00:00Z", 200, 290))

    def test_a_graphql_ends_it_and_a_search_in_its_same_second_opens_the_next(self):
        for lines in (("2026-11-10T11:58:00Z spend 203.0.113.7 flights-2-2",
                       "2026-11-10T11:59:00Z graphql 203.0.113.7 flights-2-2",
                       "2026-11-10T11:59:00Z spend 203.0.113.7 flights-2-2"),
                      ("2026-11-10T11:58:00Z spend 203.0.113.7 flights-2-2",
                       "2026-11-10T11:59:00Z spend 203.0.113.7 flights-2-2",
                       "2026-11-10T11:59:00Z graphql 203.0.113.7 flights-2-2")):
            with self.subTest(lines[1]):
                self.write(*lines)
                self.assertEqual(self.streak(), ("2026-11-10T11:59:00Z", 60, 330))
        self.write("2026-11-10T11:58:00Z spend 203.0.113.7 flights-2-2",
                   "2026-11-10T11:59:00Z graphql 203.0.113.7 flights-2-2")
        self.assertEqual(self.streak(), (None, None, None))

    def test_a_pause_of_390_s_opens_a_new_one_and_389_s_does_not(self):
        self.write("2026-11-10T11:40:00Z spend 203.0.113.7 flights-2-2",
                   "2026-11-10T11:46:29Z spend 203.0.113.7 flights-2-2",
                   "2026-11-10T11:52:59Z spend 203.0.113.7 flights-2-2")
        self.now = NOW - 390
        self.assertEqual(self.streak(), ("2026-11-10T11:52:59Z", 31, 359))
        self.write("2026-11-10T11:50:00Z spend 203.0.113.7 flights-2-2",
                   "2026-11-10T11:56:29Z spend 203.0.113.7 flights-2-2")
        self.now = NOW
        self.assertEqual(self.streak(), ("2026-11-10T11:50:00Z", 600, 179))

    def test_none_once_the_last_search_is_390_s_old(self):
        self.call("POST", "/budget/spend")
        self.now = NOW + 389
        self.assertEqual(self.streak(), ("2026-11-10T12:00:00Z", 389, 1))
        self.now = NOW + 390
        self.assertEqual(self.streak(), (None, None, None))

    def test_two_sessions_see_one_streak_with_each_line_counted_once(self):
        self.write("2026-11-10T11:58:00Z spend 203.0.113.7 flights-2-2")
        self.call("POST", "/budget/spend")
        self.write("2026-11-10T11:58:00Z spend 203.0.113.7 flights-2-2",
                   "2026-11-10T12:00:00Z spend 203.0.113.7 flights-1-1")
        self.now = NOW + 30
        mine = self.call("GET", "/budget")[1]
        self.proxy.SESSION, self.proxy.own = "flights-2-2", [(NOW - 120, "spend", IP)]
        self.assertEqual(self.call("GET", "/budget")[1], mine)
        self.assertEqual(mine, {"used_last_hour": 2, "streak_started_at": "2026-11-10T11:58:00Z", "streak_seconds": 150,
                                "streak_resets_in": 360})
