"""Short links: the core hands out http://127.0.0.1:18375/<id>, the host appends each link to its session's file, and
the link server redirects each id to its url."""
import contextlib
import datetime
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
TODAY = datetime.date(2027, 3, 24)  # a Wednesday


def line(url):
    return f"LINK {links.key(url)} {url}\n"


def entry(url, day=TODAY):
    return f"{links.key(url)}\t{url}\t{day}\n"


def ago(days):
    return TODAY - datetime.timedelta(days=days)


def give(root, url, day=TODAY, name="mcp-1"):
    """What a session that starts on day and gives url leaves in root."""
    links.record(io.StringIO(line(url)), links.session_file(root, name, day.timetuple()), io.StringIO(), root,
                 today=lambda: day)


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

    def test_an_id_has_16_characters_of_the_sha256(self):
        self.assertEqual(links.key(URL), "sw4odyvsoqau4d57")  # openssl dgst -sha256 -binary | base32
        with mock.patch.object(links, "ON", True), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(links.short(URL), "http://127.0.0.1:18375/sw4odyvsoqau4d57")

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
                         path, passthrough, today=lambda: TODAY)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), entry(URL) + entry(SELLER))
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
            lines = [f"LINK {'a' * 16} {evil}\n",  # an id that is not the hash of its url
                     f"LINK {links.key('javascript:alert(1)')} javascript:alert(1)\n",
                     f"LINK {links.key(evil + chr(34))} {evil}\"><script>\n"]
            links.record(io.StringIO("".join(lines)), os.path.join(root, "x.tsv"), passthrough)
            self.assertEqual(os.listdir(root), [])
            self.assertEqual(passthrough.getvalue(), "".join(lines))

    def test_an_id_without_its_16_characters_is_not_recorded(self):
        old = f"LINK {links.key(URL)[:8]} {URL}\n"  # as versions before gave it
        with tempfile.TemporaryDirectory() as root:
            passthrough = io.StringIO()
            links.record(io.StringIO(old), os.path.join(root, "x.tsv"), passthrough)
            self.assertEqual((os.listdir(root), passthrough.getvalue()), ([], old))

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
            index = os.path.join(root, "index-2027-03-22.tsv")
            os.mkdir(index)  # a folder where the index goes
            session, passthrough = os.path.join(root, "2027", "03", "24", "x.tsv"), io.StringIO()
            links.record(io.StringIO(line(URL) + line(SELLER)), session, passthrough, root, today=lambda: TODAY)
            with open(session, encoding="utf-8") as f:
                self.assertEqual(f.read(), entry(URL) + entry(SELLER))
            out = passthrough.getvalue().splitlines()
            self.assertEqual(len(out), 1)
            self.assertTrue(out[0].startswith(f"flights: new links of this session open once the link server restarts: "
                                              f"{index} "), out[0])

    def test_each_link_goes_with_its_day_to_the_index_of_its_week(self):
        sunday, monday = datetime.date(2027, 3, 21), datetime.date(2027, 3, 22)
        # A session open past midnight: the same link twice on Sunday, then again and another one on Monday
        days = iter([sunday, sunday, monday, monday])
        with tempfile.TemporaryDirectory() as root:
            links.record(io.StringIO(line(URL) * 3 + line(SELLER)), os.path.join(root, "x.tsv"), io.StringIO(), root,
                         today=lambda: next(days))
            written = {}
            for name in os.listdir(root):
                with open(os.path.join(root, name), encoding="utf-8") as f:
                    written[name] = f.read()
        both = entry(URL, monday) + entry(SELLER, monday)
        self.assertEqual(written, {"x.tsv": entry(URL, sunday) + both, "index-2027-03-15.tsv": entry(URL, sunday),
                                   "index-2027-03-22.tsv": both})

    def test_the_recorder_reads_utf8_whatever_the_locale(self):
        not_utf8 = b"LINK abcdefghabcdefgh https://example.test/\xff\n"  # passes through as it came
        with tempfile.TemporaryDirectory() as root:
            r = subprocess.run([sys.executable, "-I", "-X", "utf8=0", links.__file__, "record", root, "mcp-1"],
                               input=(line(SELLER) + "año\n").encode() + not_utf8, capture_output=True, timeout=30,
                               env={"LC_ALL": "C", "PATH": os.environ.get("PATH", "")})
            self.assertEqual(r.stderr, "año\n".encode() + not_utf8)
            paths = sorted(os.path.join(d, f) for d, _, files in os.walk(root) for f in files)
            self.assertEqual([name[:6] for name in os.listdir(root) if name.endswith(".tsv")], ["index-"])
            self.assertEqual(len(paths), 2)
            for path in paths:
                with open(path, encoding="utf-8") as f:
                    self.assertTrue(f.read().startswith(f"{links.key(SELLER)}\t{SELLER}\t"))


class Server(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.day = TODAY
        self.index = os.path.join(self.root, "index-2027-03-22.tsv")
        give(self.root, URL)
        with open(os.path.join(self.root, f"{links.key(OLD)}.html"), "w") as f:
            f.write(f"a page from the file:// links, which the server ignores: {OLD}")
        self.httpd = links.server(self.root, port=0, today=lambda: self.day)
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
        give(self.root, SELLER, name="mcp-2")
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 302)

    def test_a_link_given_any_day_of_the_week_opens_with_the_server_running(self):
        for days in range(1, 8):  # 15 days before a Monday is a Sunday, so its weeks are one more
            self.day = TODAY + datetime.timedelta(days=days)
            url = f"{URL}&day={self.day}"
            give(self.root, url, self.day)
            self.assertEqual(self.get(f"/{links.key(url)}")[0], 302, self.day.strftime("%A"))

    def test_a_link_appended_after_a_refresh_opens_too(self):
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 404)
        give(self.root, URL + "&x=1")
        self.assertEqual(self.get(f"/{links.key(URL + '&x=1')}")[:2], (302, URL + "&x=1"))

    def test_an_unknown_id_reads_no_file_that_did_not_grow(self):
        with mock.patch("builtins.open", wraps=open) as opened:
            self.assertEqual(self.get(f"/{'a' * 16}")[0], 404)
        self.assertEqual(opened.call_count, 0)

    def test_an_id_without_its_16_characters_is_not_found_though_an_old_file_has_it(self):
        old = links.key(SELLER)[:8]
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(f"{old}\t{SELLER}\n{old}\t{SELLER}\t{TODAY}\n")
        self.assertEqual(self.get(f"/{old}")[:2], (404, None))

    def test_a_link_opens_for_15_days_and_not_on_the_16th(self):
        for days, status in (14, 302), (15, 302), (16, 404):
            url = f"{URL}&days={days}"
            give(self.root, url, ago(days))
            self.assertEqual(self.get(f"/{links.key(url)}")[0], status, days)

    def test_a_link_opens_for_15_days_with_the_server_running(self):
        for days, status in (15, 302), (16, 404):
            self.day = TODAY + datetime.timedelta(days=days)
            self.assertEqual(self.get(f"/{links.key(URL)}")[0], status, days)

    def test_a_link_given_again_opens_for_15_days_more(self):
        self.day = TODAY + datetime.timedelta(days=16)
        self.assertEqual(self.get(f"/{links.key(URL)}")[0], 404)
        give(self.root, URL, self.day, "mcp-2")
        self.assertEqual(self.get(f"/{links.key(URL)}")[0], 302)
        with open(links.week_file(self.root, self.day), "a", encoding="utf-8") as f:  # an older day, read last
            f.write(entry(URL, TODAY))
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 404)  # an unknown id has the index read
        self.assertEqual(self.get(f"/{links.key(URL)}")[0], 302)

    def test_the_404_page_says_how_long_links_last(self):
        self.day = TODAY + datetime.timedelta(days=16)
        page = self.get(f"/{links.key(URL)}")[2]
        self.assertIn(b"This link expired or does not exist: links open for 15 days.</p>", page)

    def test_a_url_beyond_ascii_goes_out_percent_encoded(self):
        give(self.root, SELLER)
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
                with open(self.index, "a", encoding="utf-8") as f:  # past the recorder
                    f.write(entry(url))
                self.assertEqual(self.get(f"/{links.key(url)}")[:2], (404, None))

    def test_a_line_still_being_written_waits(self):
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(entry(SELLER)[:40])
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 404)
        with open(self.index, "a", encoding="utf-8") as f:
            f.write(entry(SELLER)[40:])
        self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 302)


    def test_unknown_ids_cost_the_same_over_10000_files_and_a_later_link_opens_next(self):
        with tempfile.TemporaryDirectory() as root:
            for i in range(10_000):
                path = links.session_file(root, f"mcp-{i}", ago(i % 15).timetuple())
                links.record(io.StringIO(line(f"{URL}&n={i}")), path, io.StringIO(), today=lambda: TODAY)
            httpd = links.server(root, port=0, today=lambda: TODAY)
            threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()
            self.httpd, old = httpd, self.httpd
            try:
                self.assertEqual(self.get(f"/{links.key(URL + '&n=9999')}")[0], 302)
                started = time.monotonic()
                missed = [self.get(f"/{links.key(f'https://nowhere.test/{i}')}")[0] for i in range(100)]
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual(set(missed), {404})
                give(root, SELLER)
                self.assertEqual(self.get(f"/{links.key(SELLER)}")[0], 302)
            finally:
                self.httpd = old
                httpd.shutdown()
                httpd.server_close()


class Prune(unittest.TestCase):
    """What the server deletes when it starts and at the first moment of each day."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = os.path.join(folder.name, "links")
        self.day = TODAY

    def serve(self):
        httpd = links.server(self.root, port=0, today=lambda: self.day)
        threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def files(self):
        found = [os.path.join(folder, file) for folder, _, files in os.walk(self.root) for file in files]
        return sorted(os.path.relpath(path, self.root) for path in found)

    def put(self, name):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as f:
            f.write(entry(OLD))

    def until(self, done):
        deadline = time.monotonic() + 5
        while not done() and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_what_no_longer_opens_is_pruned_at_the_start(self):
        for day in datetime.date(2026, 12, 31), ago(40), ago(16), ago(15), ago(14):
            give(self.root, f"{URL}&day={day}", day)
        for name in "index.tsv", "notes.txt", "index-old.tsv":
            self.put(name)
        httpd = self.serve()
        # 15 days before is a Tuesday, whose week began on the 8th and also holds the 16th day's line
        self.assertEqual(self.files(), ["2027/03/09/000000-mcp-1.tsv", "2027/03/10/000000-mcp-1.tsv",
                                        "index-2027-03-08.tsv", "index-old.tsv", "notes.txt"])
        self.assertEqual(sorted(os.listdir(self.root)), ["2027", "index-2027-03-08.tsv", "index-old.tsv", "notes.txt"])
        self.assertEqual(os.listdir(os.path.join(self.root, "2027")), ["03"])
        self.assertEqual(set(httpd.index.urls), {links.key(f"{URL}&day={day}") for day in (ago(15), ago(14))}
                         | {links.key(OLD)})

    def test_an_index_is_pruned_when_its_sunday_no_longer_opens(self):
        sunday = datetime.date(2027, 3, 7)
        give(self.root, URL, sunday)
        for days, there in (15, True), (16, False):
            self.day = sunday + datetime.timedelta(days=days)
            links.server(self.root, port=0, today=lambda: self.day).server_close()
            self.assertEqual("index-2027-03-01.tsv" in self.files(), there, days)

    def test_a_new_day_is_pruned_with_the_server_running(self):
        give(self.root, URL)
        httpd = self.serve()
        self.assertEqual(set(httpd.index.urls), {links.key(URL)})
        self.put("index.tsv")  # an agent still on the version before makes it again
        self.day = TODAY + datetime.timedelta(days=21)
        self.until(lambda: not httpd.index.urls and not self.files())
        self.assertEqual((self.files(), httpd.index.urls, httpd.index.offsets), ([], {}, {}))

    def test_what_cannot_be_pruned_is_said_and_the_server_goes_on(self):
        give(self.root, URL)
        give(self.root, SELLER, ago(16))
        old = os.path.join(self.root, "2027", "03", "08")
        with mock.patch.object(links.shutil, "rmtree", side_effect=PermissionError("not yours")), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            httpd = self.serve()
        self.assertEqual(stderr.getvalue(), f"flights: links of more than 15 days ago stay in {old}: not yours\n")
        with contextlib.closing(http.client.HTTPConnection(*httpd.server_address, timeout=5)) as conn:
            conn.request("GET", f"/{links.key(URL)}", headers={"Host": f"127.0.0.1:{httpd.server_address[1]}"})
            self.assertEqual(conn.getresponse().status, 302)

    def test_a_folder_that_is_not_there_yet_is_pruned_as_empty(self):
        self.assertEqual(self.serve().index.urls, {})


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
