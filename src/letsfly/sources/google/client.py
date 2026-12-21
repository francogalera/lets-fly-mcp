"""The only door to Google: one curl_cffi session per thread posing as Chrome, 10 requests per second, 3 tries. A
session Google asks to verify is swapped for a new one, up to 4 per request."""
import threading
import time
from urllib.parse import urlencode, urljoin, urlparse, urlsplit

from letsfly.sources import egress
from letsfly.errors import FlightsError

RATE = 10
ATTEMPTS = 3
TIMEOUT = 60
SESSIONS = 4
# A redirect here repeats the request on a new session
VERIFY = "/sgsync"
VERIFYING_HINT = "Search again now: the next try usually works"
NO_PAYLOAD = "the results page had no ds:1 data: Google changed the page, or sent a consent or blocking page"
# A pre-accepted consent cookie: EU/EEA IPs otherwise get Google's consent page, which has no results
SOCS = "CAISNQgQEitib3FfaWRlbnRpdHlmcm9udGVuZHVpc2VydmVyXzIwMjQwMzE3LjA5X3AwGgJlbiADGgYIgLC_rwY"

sleep = time.sleep
_local = threading.local()
_next_start = [0.0]
_spacing = threading.Lock()


class SearchError(FlightsError):
    kind = "google"


class SearchTimeout(SearchError):
    kind = "google_timeout"


class SearchUnreachable(SearchError):
    kind = "google_connection"


class SearchCertificate(SearchUnreachable):
    kind = "google_certificate"


class SearchRefused(SearchError):
    kind = "google_http"


class SearchUnreadable(SearchError):
    """A page arrived but could not be read."""
    kind = "google_page"


class SearchVerifying(SearchUnreadable):
    """Every new session was sent to Google's verification page instead of the results."""
    kind = "google_verifying"


class Redirected(Exception):
    """A redirect this client did not follow: where it pointed, as the cause of the error it raised."""


class SearchRejected(SearchError):
    """Google answered and refused the request as invalid, so the same request gets the same answer."""
    kind = "google_rejected"


def fetch(url: str) -> str:
    """GET a Google Flights page and return its HTML; retries twice, waiting 1 s and then 2 s."""
    for attempt in range(ATTEMPTS):
        try:
            response = _get(url)
            break
        except (SearchCertificate, SearchVerifying):
            raise
        except SearchError:
            if attempt + 1 == ATTEMPTS:
                raise
            sleep(2 ** attempt)
    return response.text


def _get(url):
    """The response to url, redirects not followed: one to VERIFY repeats the request on a new session."""
    for _ in range(SESSIONS):
        _wait_turn()
        try:
            response = _session().get(url, impersonate="chrome", allow_redirects=False, timeout=TIMEOUT)
            response.raise_for_status()
        except Exception as e:
            raise _wrap(url, e) from e
        location = response.headers.get("location") if 300 <= response.status_code < 400 else None
        if not location:
            return response
        if urlsplit(location).path != VERIFY:
            raise _redirected(url, response.status_code, location)
        _renew()
    raise SearchVerifying("Google did not send the results on 4 tries in a row", hint=VERIFYING_HINT)


def _redirected(url, status, location):
    """The error for any other redirect, which is not followed, reported to the proxy for its log: the place it
    pointed to, never the query, which carries the search."""
    target = urlsplit(urljoin(url, location))
    where = f"{target.hostname}{target.path}"
    egress.send("POST", "/google/redirect?" + urlencode({"status": status, "to": where}))
    if target.path.startswith("/sorry/"):
        error = _refused(urlparse(url).hostname)
    else:
        error = SearchUnreadable(NO_PAYLOAD[0].upper() + NO_PAYLOAD[1:])
    error.__cause__ = Redirected(f"HTTP {status} to {where}")
    return error


def _refused(host, status=None):
    suffix = f" (HTTP {status})" if status else ""
    return SearchRefused(f"{host} answered with an error{suffix}: it may be limiting or blocking our requests")


def _session():
    if not hasattr(_local, "session"):
        _local.session = _new_session()
    return _local.session


def _new_session():
    from curl_cffi import requests  # ~100 ms to import, only paid on the first request

    session = requests.Session()
    # A header set to None is not sent: the profile adds cache-control, which Chrome does not send for a page
    session.headers.update({"cache-control": None})
    session.cookies.set("SOCS", SOCS, domain=".google.com")
    return session


def _renew():
    """Closes this thread's session, so the next request opens a new one."""
    _local.session.close()
    del _local.session


def _wait_turn():
    """Spaces requests 1/RATE apart across every thread, so no second sees more than RATE of them."""
    with _spacing:
        now = time.monotonic()
        start = max(now, _next_start[0])
        _next_start[0] = start + 1 / RATE
    time.sleep(start - now)


def _wrap(url, e):
    from curl_cffi.requests import exceptions as curl

    host = urlparse(url).hostname or url
    if isinstance(e, curl.CertificateVerifyError) or (isinstance(e, curl.ConnectionError) and getattr(e, "code", None) == 60):
        return SearchCertificate(f"The TLS certificate of {host} did not verify")
    if isinstance(e, curl.Timeout):
        return SearchTimeout(f"{host} did not answer within {TIMEOUT} s; try again in a moment")
    if isinstance(e, curl.ConnectionError):
        return SearchUnreachable(f"No connection to {host}: the network, DNS or the proxy is down")
    if isinstance(e, curl.HTTPError):
        return _refused(host, getattr(getattr(e, "response", None), "status_code", None))
    return SearchError(f"The request to {host} failed: {e.__class__.__name__}")
