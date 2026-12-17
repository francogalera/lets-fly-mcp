"""Short links: the core hands out http://127.0.0.1:18375/<id>, the host appends each link to its session's file, and
the link server redirects each id to its url."""
import contextlib
import fcntl
import http.client
import io
import os
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest import mock

from letsfly import links

URL = "https://www.google.com/travel/flights/booking?tfs=CBwQAhoeEgoyMDI2LTEyLTEw&curr=USD&hl=en"
SELLER = "https://www.seller.example/cancún-desde-buenos-aires.html"
OLD = "https://www.google.com/travel/flights/booking?tfs=old"


def line(url):
    return f"LINK {links.key(url)} {url}\n"


class Short(unittest.TestCase):
    def test_links_stay_long_unless_bin_flights_turns_them_on(self):
        with mock.patch.object(links, "ON", False):
            self.assertEqual(links.short(URL), URL)

    def test_a_short_link_is_the_server_and_the_hash_of_the_url(self):
        stderr = io.StringIO()
        with mock.patch.object(links, "ON", True), contextlib.redirect_stderr(stderr):
            first, again = links.short(URL), links.short(URL)
        self.assertEqual(first, again)
        self.assertEqual(first, f"http://127.0.0.1:18375/{links.key(URL)}")
        self.assertEqual(stderr.getvalue(), line(URL) * 2)

    def test_links_that_are_not_plain_https_stay_long(self):
        with mock.patch.object(links, "ON", True):
            for url in ("http://example.test/x", "https://example.test/a b", "https://example.test/\"x"):
                self.assertEqual(links.short(url), url)


class Record(unittest.TestCase):
    def test_a_session_has_one_file_in_a_folder_per_day(self):
        now = time.strptime("2027-03-24 16:47:37", "%Y-%m-%d %H:%M:%S")
        self.assertEqual(links.session_file("/r", "mcp-123", now), "/r/2027/03/24/164737-mcp-123.tsv")
        self.assertEqual(links.session_file("/r", "../x y", now), "/r/2027/03/24/164737-___x_y.tsv")

    def test_each_link_is_appended_once_and_other_lines_pass_through(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "2027", "03", "24", "164737-mcp-1.tsv")
            passthrough = io.StringIO()
            links.record(io.StringIO(line(URL) + "Traceback (most recent call last):\n" + line(URL) + line(SELLER)),
                         path, passthrough)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), f"{links.key(URL)}\t{URL}\n{links.key(SELLER)}\t{SELLER}\n")
            self.assertEqual(passthrough.getvalue(), "Traceback (most recent call last):\n")

    def test_diagnostics_a_failed_source_goes_to_the_log_and_the_rest_to_the_terminal(self):
        failed = '{"type": "metasearch_timeout", "message": "The metasearch did not answer"}\n'
        with tempfile.TemporaryDirectory() as root:
            log, passthrough = os.path.join(root, "state", "errors.log"), io.StringIO()
            links.record(io.StringIO(line(URL) + failed + "Warning: ask first\nTraceback (most recent call last):\n"),
                         os.path.join(root, "x.tsv"), passthrough, diagnostics=log)
            self.assertEqual(passthrough.getvalue(), "Warning: ask first\nTraceback (most recent call last):\n")
            with open(log, encoding="utf-8") as f:
                self.assertEqual(f.read(), failed)

    def test_diagnostics_without_a_log_a_failed_source_passes_through_as_the_mcp_needs(self):
        failed = '{"type": "metasearch_timeout"}\n'
        with tempfile.TemporaryDirectory() as root:
            passthrough = io.StringIO()
            links.record(io.StringIO(failed), os.path.join(root, "x.tsv"), passthrough)
            self.assertEqual(passthrough.getvalue(), failed)

    def test_diagnostics_a_log_it_cannot_write_shows_the_line_instead(self):
        failed = '{"type": "metasearch_timeout"}\n'
        with tempfile.TemporaryDirectory() as root:
            blocker = os.path.join(root, "state")
            open(blocker, "w").close()
            passthrough = io.StringIO()
            links.record(io.StringIO(failed + failed), os.path.join(root, "x.tsv"), passthrough,
                         diagnostics=os.path.join(blocker, "errors.log"))
            self.assertEqual(passthrough.getvalue(), failed + failed)

    def steps(self, lines):
        """What the terminal gets and what the core hears back."""
        terminal, ack = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as root:
            links.record(io.StringIO(lines), os.path.join(root, "x.tsv"), terminal, ack=ack)
        return terminal.getvalue(), ack.getvalue()

    def test_progress_is_one_line_drawn_again_and_the_core_hears_when_it_is_gone(self):
        self.assertEqual(self.steps("STEP 1 of 2\nSTEP 2 of 2\n"), ("\r\x1b[K1 of 2\r\x1b[K2 of 2", ""))
        self.assertEqual(self.steps("STEP 1 of 2\nSTEP \n"), ("\r\x1b[K1 of 2\r\x1b[K", "\n"))

    def test_progress_makes_room_for_any_other_line(self):
        self.assertEqual(self.steps("STEP 1 of 2\nWarning: ask first\nagain\n"),
                         ("\r\x1b[K1 of 2\r\x1b[KWarning: ask first\nagain\n", ""))

    def test_progress_fits_one_row_of_the_terminal(self):
        ours, its = os.openpty()
        self.addCleanup(os.close, ours)
        fcntl.ioctl(its, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 20, 0, 0))
        with open(its, "w") as terminal, tempfile.TemporaryDirectory() as root:
            links.record(io.StringIO(f"STEP {'x' * 50}\n"), os.path.join(root, "x.tsv"), terminal, ack=io.StringIO())
            self.assertEqual(os.read(ours, 100), b"\r\x1b[K" + b"x" * 19)

    def test_progress_goes_through_as_any_line_when_nobody_draws_it(self):
        terminal = io.StringIO()
        with tempfile.TemporaryDirectory() as root:
            links.record(io.StringIO("STEP 1 of 2\n"), os.path.join(root, "x.tsv"), terminal)
        self.assertEqual(terminal.getvalue(), "STEP 1 of 2\n")

    def test_progress_ends_at_ctrl_c_with_its_command_and_the_mcp_keeps_its_recorder(self):
        for more, ends in ((["errors.log"], -signal.SIGINT), ([], 0)):
            with self.subTest(ends=ends), tempfile.TemporaryDirectory() as root:
                # bash leaves SIGINT ignored in what it runs in the background
                recorder = subprocess.Popen([sys.executable, "-I", links.__file__, "record", root, "x", *more],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
                self.addCleanup(lambda process=recorder: (process.kill(), process.communicate()))
                recorder.stdin.write("started\n")
                recorder.stdin.flush()
                self.assertEqual(recorder.stderr.readline(), "started\n")
                recorder.send_signal(signal.SIGINT)
                if not ends:
                    recorder.communicate()
                self.assertEqual(recorder.wait(5), ends)

    def test_a_session_without_links_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as root:
            links.record(io.StringIO("nothing\n"), os.path.join(root, "2027", "x.tsv"), io.StringIO())
            self.assertEqual(os.listdir(root), [])

    def test_only_links_named_after_their_hash_are_recorded(self):
        evil = "https://evil.test/x"
        with tempfile.TemporaryDirectory() as root:
            passthrough = io.StringIO()
            lines = [f"LINK aaaaaaaa {evil}\n",  # an id that is not the hash of its url
                     f"LINK {links.key('javascript:alert(1)')} javascript:alert(1)\n",
                     f"LINK {links.key(evil + chr(34))} {evil}\"><script>\n"]
            links.record(io.StringIO("".join(lines)), os.path.join(root, "x.tsv"), passthrough)
            self.assertEqual(os.listdir(root), [])
            self.assertEqual(passthrough.getvalue(), "".join(lines))

    def test_a_folder_it_cannot_write_drops_the_links_but_not_the_rest(self):
        with tempfile.TemporaryDirectory() as root:
            blocker = os.path.join(root, "2027")
            open(blocker, "w").close()  # a file where the year's folder goes
            passthrough = io.StringIO()
            links.record(io.StringIO(line(URL) + "Traceback\n" + line(SELLER) + "after\n"),
                         os.path.join(blocker, "03", "24", "x.tsv"), passthrough)
            out = passthrough.getvalue().splitlines()
            self.assertEqual([x for x in out if not x.startswith("flights: ")], ["Traceback", "after"])
            self.assertEqual(sum(x.startswith("flights: links of this session cannot be kept in ") for x in out), 1)

    def test_an_index_it_cannot_append_to_keeps_the_session_file_whole_and_says_so(self):
        with tempfile.TemporaryDirectory() as root:
            index = os.path.join(root, links.INDEX)
            os.mkdir(index)  # a folder where the index goes
            session, passthrough = os.path.join(root, "2027", "03", "24", "x.tsv"), io.StringIO()
            links.record(io.StringIO(line(URL) + line(SELLER)), session, passthrough, index)
            with open(session, encoding="utf-8") as f:
                self.assertEqual(f.read(), f"{links.key(URL)}\t{URL}\n{links.key(SELLER)}\t{SELLER}\n")
            out = passthrough.getvalue().splitlines()
            self.assertEqual(len(out), 1)
            self.assertTrue(out[0].startswith(f"flights: new links of this session open once the link server restarts: "
                                              f"{index} "), out[0])

    def test_the_recorder_reads_utf8_whatever_the_locale(self):
        not_utf8 = b"LINK abcdefgh https://example.test/\xff\n"  # passes through as it came
        with tempfile.TemporaryDirectory() as root:
            r = subprocess.run([sys.executable, "-I", "-X", "utf8=0", links.__file__, "record", root, "mcp-1"],
                               input=(line(SELLER) + "año\n").encode() + not_utf8, capture_output=True, timeout=30,
                               env={"LC_ALL": "C", "PATH": os.environ.get("PATH", "")})
            self.assertEqual(r.stderr, "año\n".encode() + not_utf8)
            paths = sorted(os.path.join(d, f) for d, _, files in os.walk(root) for f in files)
            self.assertEqual(len(paths), 2)
            for path in paths:
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(f.read(), f"{links.key(SELLER)}\t{SELLER}\n")
            self.assertIn(os.path.join(root, links.INDEX), paths)


class Server(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.session = os.path.join(self.root, "2027", "03", "24", "164737-mcp-1.tsv")
        self.index = os.path.join(self.root, links.INDEX)
        links.record(io.StringIO(line(URL)), self.session, io.StringIO(), self.index)
        with open(os.path.join(self.root, f"{links.key(OLD)}.html"), "w") as f:
            f.write(f"a page from the file:// links, which the server ignores: {OLD}")
        self.httpd = links.server(self.root, port=0)
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def get(self, path, host=None, method="GET"):
        port = self.httpd.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
            res = conn.getresponse()
            return res.status, res.getheader("Location"), res.read()
        finally:
            conn.close()

    def test_an_id_redirects_to_its_url(self):
        self.assertEqual(self.get(f"/{links.key(URL)}"), (302, URL, b""))
        self.assertEqual(self.get(f"/{links.key(URL)}", host=f"localhost:{self.httpd.server_address[1]}")[:2],
                         (302, URL))
        self.assertEqual(self.get(f"/{links.key(URL)}", method="HEAD"), (302, URL, b""))

    def test_a_session_that_starts_after_the_server_opens_too(self):
        links.record(io.StringIO(line(SELLER)), os.path.join(self.root, "2027", "03", "25", "090000-mcp-2.tsv"),
                     io.StringIO(), self.index)
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 302)

    def test_a_link_appended_after_a_refresh_opens_too(self):
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 404)
        links.record(io.StringIO(line(URL + "&x=1")), self.session, io.StringIO(), self.index)
        self.assertEqual(self.get(f"/{links.key(URL + '&x=1')}")[:2], (302, URL + "&x=1"))

    def test_an_unknown_id_reads_no_file_that_did_not_grow(self):
        with mock.patch("builtins.open", wraps=open) as opened:
            self.assertEqual(self.get("/aaaaaaaa")[0], 404)
        self.assertEqual(opened.call_count, 0)

    def test_a_url_beyond_ascii_goes_out_percent_encoded(self):
        links.record(io.StringIO(line(SELLER)), self.session, io.StringIO(), self.index)
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[:2],
                         (302, "https://www.seller.example/canc%C3%BAn-desde-buenos-aires.html"))

    def test_anything_else_is_not_found(self):
        port = self.httpd.server_address[1]
        for path, host in ((f"/{links.key('https://nowhere.test/')}", None), ("/", None), ("/favicon.ico", None),
                           (f"/{links.key(URL)}/", None), (f"/{links.key(URL)}?x", None), (f"/{links.key(OLD)}", None),
                           (f"/{links.key(URL)}", f"evil.test:{port}")):
            self.assertEqual(self.get(path, host)[:2], (404, None), (path, host))

    def test_a_link_with_a_control_character_is_neither_kept_nor_opened(self):
        for char in "\x1b", "\x07", "\x7f", "\x9b":
            url = f"https://seller.test/{char}[31mx"
            with self.subTest(ascii(char)), tempfile.TemporaryDirectory() as root:
                links.record(io.StringIO(line(url)), os.path.join(root, "x.tsv"), io.StringIO())
                self.assertEqual(os.listdir(root), [])
                with open(self.index, "a", encoding="utf-8") as f:  # as an older version kept it
                    f.write(f"{links.key(url)}\t{url}\n")
                self.assertEqual(self.get(f"/{links.key(url)}")[:2], (404, None))

    def test_a_line_still_being_written_waits(self):
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(f"{links.key(SELLER)}\t{SELLER[:30]}")
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 404)
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(f"{SELLER[30:]}\n")
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 302)


    def test_unknown_ids_cost_the_same_over_10000_files_and_a_later_link_opens_next(self):
        with tempfile.TemporaryDirectory() as root:
            for i in range(10_000):
                path = os.path.join(root, "2026", f"{i % 12 + 1:02d}", f"{i % 28 + 1:02d}", f"{i:06d}-mcp-1.tsv")
                links.record(io.StringIO(line(f"{URL}&n={i}")), path, io.StringIO())
            httpd = links.server(root, port=0)
            threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()
            self.httpd, old = httpd, self.httpd
            try:
                self.assertEqual(self.get(f"/{links.key(URL + '&n=9999')}")[0], 302)
                started = time.monotonic()
                missed = [self.get(f"/{links.key(f'https://nowhere.test/{i}')}")[0] for i in range(100)]
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual(set(missed), {404})
                links.record(io.StringIO(line(SELLER)), os.path.join(root, "2026", "12", "01", "x.tsv"), io.StringIO(),
                             os.path.join(root, links.INDEX))
                self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 302)
            finally:
                self.httpd = old
                httpd.shutdown()
                httpd.server_close()


class Ensure(unittest.TestCase):
    def started(self):
        return mock.patch.object(links.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", ""))

    def test_nothing_starts_when_the_server_answers(self):
        with mock.patch.object(links, "answers", return_value=True), self.started() as run:
            links.ensure()
        run.assert_not_called()

    def test_a_start_that_serves_nothing_is_reported(self):
        with mock.patch.object(links, "answers", return_value=False), self.started(), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            links.ensure(wait=0.2)
        self.assertIn("started, but nothing answers", stderr.getvalue())

    def test_a_service_that_is_not_installed_says_what_to_do(self):
        error = "Failed to start flights-links.service: Unit flights-links.service not found.\n"
        missing = subprocess.CompletedProcess([], 5, "", error)  # systemctl's exit code for it
        with mock.patch.object(links, "answers", return_value=False), \
                mock.patch.object(links.sys, "platform", "linux"), \
                mock.patch.object(links.subprocess, "run", return_value=missing), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            links.ensure()
        self.assertTrue(stderr.getvalue().endswith("Unit flights-links.service not found.; run flights update\n"),
                        stderr.getvalue())

    def test_systemctl_reaches_the_user_bus_from_a_short_environment(self):
        with mock.patch.object(links, "answers", side_effect=[False, True]), \
                mock.patch.object(links.sys, "platform", "linux"), mock.patch.dict(os.environ, {}, clear=True), \
                self.started() as run, contextlib.redirect_stderr(io.StringIO()) as stderr:
            links.ensure()
        self.assertEqual(run.call_args.kwargs["env"]["XDG_RUNTIME_DIR"], f"/run/user/{os.getuid()}")
        self.assertEqual(stderr.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
