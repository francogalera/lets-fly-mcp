"""The door to Google on fake sessions: a 302 to /sgsync swaps the thread's session for a new one, up to 4. The headers
are read off a real session by a server in the test."""
import http.server
import threading
import unittest

from letsfly import errors
from letsfly.sources import egress
from letsfly.sources.google import client

PAGE = "https://www.google.com/travel/flights?tfs=x&hl=en"
MARKED = "https://www.google.com/sgsync?continue=https://www.google.com/travel/flights%3Ftfs%3Dx"


class Response:
    def __init__(self, status=200, location=None, text="<html>results</html>"):
        self.status_code, self.text = status, text
        self.headers = {"location": location} if location else {}

    def raise_for_status(self):
        pass


def marked(location=MARKED):
    return Response(302, location, text="")


class Session:
    def __init__(self, *answers):
        self.answers, self.asked, self.closed = list(answers), [], False

    def get(self, url, **kwargs):
        if self.closed:
            raise AssertionError("a closed session was used")
        self.asked.append((url, kwargs))
        if not self.answers:
            raise AssertionError("the session was asked again after its last answer")
        return self.answers.pop(0)

    def close(self):
        self.closed = True


class Base(unittest.TestCase):
    def setUp(self):
        self.real = client._new_session, client._wait_turn, client.sleep, egress.send
        self.turns, self.slept, self.made, self.reported = [], [], [], []
        egress.send = lambda method, path: self.reported.append((method, path))
        client._wait_turn = lambda: self.turns.append(len(self.asked()))
        client.sleep = self.slept.append
        vars(client._local).pop("session", None)

    def tearDown(self):
        client._new_session, client._wait_turn, client.sleep, egress.send = self.real
        vars(client._local).pop("session", None)

    def serve(self, *sessions):
        queue = list(sessions)
        client._new_session = lambda: self.made.append(queue[0]) or queue.pop(0)

    def asked(self):
        return [url for session in self.made for url, _ in session.asked]


class Marked(Base):
    def test_marked_session_is_closed_and_the_request_repeats_on_a_new_one(self):
        first, second = Session(marked()), Session(Response(200))
        self.serve(first, second)
        self.assertEqual(client.fetch(PAGE), "<html>results</html>")
        self.assertTrue(first.closed)
        self.assertEqual(self.asked(), [PAGE, PAGE])
        self.assertFalse(any(kwargs["allow_redirects"] for s in self.made for _, kwargs in s.asked))

    def test_marked_four_times_raises_google_verifying_after_four_requests_and_no_wait(self):
        self.serve(*(Session(marked()) for _ in range(13)))
        with self.assertRaises(client.SearchVerifying) as raised:
            client.fetch(PAGE)
        self.assertEqual((str(raised.exception), raised.exception.hint, raised.exception.kind),
                         ("Google did not send the results on 4 tries in a row",
                          "Search again now: the next try usually works", "google_verifying"))
        self.assertEqual((len(self.asked()), self.slept), (4, []))
        # Each new session's request waits its turn, as every other request does
        self.assertEqual(self.turns, [0, 1, 2, 3])

    def test_marked_session_stays_replaced_for_the_next_page_of_the_thread(self):
        self.serve(Session(marked()), Session(Response(200), Response(200)))
        client.fetch(PAGE)
        client.fetch(PAGE)
        self.assertEqual(len(self.made), 2)

    def test_marked_relative_location_counts_too(self):
        self.serve(Session(marked("/sgsync?continue=x")), Session(Response(200)))
        self.assertEqual(client.fetch(PAGE), "<html>results</html>")
        self.assertEqual(len(self.made), 2)



class OtherRedirect(Base):
    def test_other_redirect_to_sorry_is_todays_http_error_reported_without_its_query(self):
        sorry = "https://www.google.com/sorry/index?continue=https://www.google.com/travel/flights%3Ftfs%3Dx&q=EZE"
        self.serve(Session(*(Response(302, sorry, text="") for _ in range(3))))
        with self.assertRaises(client.SearchError) as raised:
            client.fetch(PAGE)
        error = errors.payload(raised.exception)
        self.assertEqual((error["type"], error["message"]),
                         ("google_http",
                          "www.google.com answered with an error: it may be limiting or blocking our requests"))
        # Not followed, and each one reported once, with the place and never the query
        self.assertEqual(self.asked(), [PAGE] * 3)
        self.assertEqual(self.reported, [("POST", "/google/redirect?status=302&to=www.google.com%2Fsorry%2Findex")] * 3)

    def test_other_redirect_elsewhere_is_todays_page_error_naming_it_in_cause(self):
        self.serve(Session(*(Response(301, "https://consent.google.com/ml?continue=x", text="") for _ in range(3))))
        with self.assertRaises(client.SearchError) as raised:
            client.fetch(PAGE)
        error = errors.payload(raised.exception)
        self.assertEqual((error["type"], error["message"], error["cause"]),
                         ("google_page", "The results page had no ds:1 data: Google changed the page, or sent a "
                          "consent or blocking page", "Redirected: HTTP 301 to consent.google.com/ml"))
        self.assertEqual(self.reported[0], ("POST", "/google/redirect?status=301&to=consent.google.com%2Fml"))


class SessionHeaders(unittest.TestCase):
    def test_session_headers_leave_out_content_type_and_cache_control(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append({name.lower() for name in self.headers})
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        session = client._new_session()
        self.addCleanup(session.close)
        session.get(f"http://127.0.0.1:{server.server_port}/travel/flights", impersonate="chrome", timeout=5)
        self.assertEqual((seen[0] & {"content-type", "cache-control"}, "user-agent" in seen[0]), (set(), True))

if __name__ == "__main__":
    unittest.main()
