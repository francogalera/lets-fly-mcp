"""The flight metasearch: one search asks every seller at once. Searches are expensive, since the API limits them per
IP; polls, pulls and GraphQL are free. The host is named here and in bin/flights only.
Flow, as the web runs it: the results page's query, search, meta every EVERY s until "final", one pull."""
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import random
import re
import threading
import time
import unicodedata
import urllib.parse
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from letsfly import airports, models
from letsfly.sources import egress
from letsfly.errors import FlightsError
from letsfly.models import Itinerary, Layover, Leg, ParseError

API = "https://api.turismocity.com"
WEB = "https://www.turismocity.com.ar"
PROFILE = "safari2601"
TIMEOUT = 60
PAGE_TIMEOUT = 5
EVERY = 0.5
POLLS = 60
CACHE_FOR = timedelta(minutes=15)
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# IDNA lets a name of any length and most ASCII characters through, and the agent reads the host as text
HOST = re.compile(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")
SAFE_STREAK = 240
RESET = 390
ORIGIN = {"MISS", "EXPIRED", "REVALIDATED", "BYPASS", "DYNAMIC"}
CABINS = {"ECONOMY": "Economy", "PREMIUM_ECONOMY": "PremiumEconomy", "BUSINESS": "Business", "FIRST": "First"}
BLOCKED_HINT = "Usually lasts hours: go on with search_flights and do not retry"
PAGE_HEAD = ("query ($iso: String!, $iata: String!, $iata2: String!, $iata3: String!, $dep2: String!, $dep3: String!, "
             "$route: String")
PAGE_ROUND_TRIP = ", $currency: String!, $arr: String!, $outbound: String!, $inbound: String"
PAGE_HISTORY = ("statsLast90(currency: $currency, iso: $iso, departure: $iata, arrival: $arr, outbound: $outbound, "
                "inbound: $inbound) { avg_price created } ")
PAGE_BODY = ("alliances { id name airlines { iata } }, arrival2:airport (iata: $iata2, iso: $iso) { iata "
             "hardcoded_city hardcoded_country country_code latitud longitud region { id } city { id name slug "
             "slug_name country { id name } } }, arrival3:airport (iata: $iata3, iso: $iso) { city { id name } }, "
             "departure2:airport (iata: $dep2, iso: $iso) { city { id } }, departure3:airport (iata: $dep3, iso: "
             "$iso) { city { id } }, providerIata{ provider iata provider_iata_id }, compareUnit (iata: $iata, "
             "country: $iso, route: $route) { provider_name provider_img search_url disallowed_trip_type } }")

sleep = time.sleep
_local = threading.local()
_searching = threading.Lock()
_cache: dict = {}
# bin/flights sets it for the container the terminal's commands share; without it a process keeps to itself
SHARED = os.environ.get("FLIGHTS_SHARED") == "1"
# The same cache for the commands that share a container, a file per search
RESULTS = "/tmp/flights-results"
# Each command of that container holds it while it searches
SEARCH = "/tmp/flights-search"
# Sellers and airlines write their own names, and the agent reads them as text and terminals print them
NAME_MAX = 60
_spent: list[datetime] = []
_graphed: list[datetime] = []
_blocked: list[datetime | None] = [None]


class MetasearchError(FlightsError):
    kind = "metasearch"


class MetasearchTimeout(MetasearchError):
    kind = "metasearch_timeout"


class MetasearchUnreachable(MetasearchError):
    kind = "metasearch_connection"


class MetasearchCertificate(MetasearchUnreachable):
    kind = "metasearch_certificate"


class MetasearchRefused(MetasearchError):
    kind = "metasearch_http"


class MetasearchUnreadable(MetasearchError):
    """An answer arrived but could not be read, or GraphQL refused the query: the API changed."""
    kind = "metasearch_page"


class MetasearchBlocked(MetasearchError):
    """The API's own limit: it refuses this IP for hours."""
    kind = "metasearch_blocked"


class Paused(Exception):
    """A new search would need the user's go-ahead: seconds until it does not, None while the IP may be blocked."""

    def __init__(self, seconds):
        super().__init__(seconds)
        self.seconds = seconds


class MetasearchChallenge(MetasearchError):
    """Cloudflare asked for a browser check."""
    kind = "metasearch_challenge"


@dataclass
class Offer:
    """One itinerary of the result: one Itinerary per leg of the trip, priced for all adults by its cheapest seller."""
    directions: list[Itinerary]
    price: float
    sellers: list[tuple[str, float]]  # every seller that prices it, cheapest first
    carry_on: int | None
    checked: int | None
    bag_fee: float | str | None  # "included", the fee in the result's currency, or None when the seller gives none
    changes: float | str | None
    refunds: float | str | None
    link: str | None  # the seller's page, as the API gives it
    site: str | None  # the host the link opens, in punycode when not ASCII


def code(text, param):
    """One airport, or an IATA city code, which the metasearch opens into its airports (BUE: EZE and AEP)."""
    if "," in text:
        raise ParseError(f"'{text}' has several codes: give one airport or city code (BUE takes EZE and AEP)", param)
    upper = text.strip().upper()
    return upper if upper in airports.CITY_CODES else airports.resolve(text, param)[0]


def same_place(a, b):
    """Two codes of one city: the same code, a city code and one of its airports, or two airports of one city."""
    return a == b or _city(a) == _city(b)


def _city(code):
    return next((city for city, (_, members) in airports.METROS.items() if code == city or code in members), code)


def key(legs):
    """The search key: EZE-MAD.14-4-2027.MAD-EZE.28-4-2027, one origin-destination.D-M-YYYY per leg."""
    return ".".join(f"{o}-{d}.{int(day[8:])}-{int(day[5:7])}-{day[:4]}" for o, d, day in legs)


def search(legs, adults, cabin, round_trip=False, until_paused=False):
    """The result and its cost: 0 when the same search ran in the last CACHE_FOR, else 1. complete: meta reached final
    within POLLS. history: a round trip's 90-day average fare by day, or None. An empty result is not kept: the
    metasearch sometimes answers empty for minutes. until_paused: a new search raises Paused while the budget asks
    for a go-ahead; the cache still answers."""
    k = (key(legs), adults, cabin)
    vars(_local).pop("spend", None)
    with _searching, _one_at_a_time():
        kept = _recall(k)
        if kept:
            return kept, 0
        if until_paused and (pause := paused()) != 0:  # under the lock, so a parallel call sees this one's spend
            raise Paused(pause)
        history = _page(legs, round_trip)
        params = {"s": k[0], "countryCode": "AR", "numAdults": adults, "currency": "USD"}
        if cabin != "ECONOMY":
            params["cabinClass"] = CABINS[cabin]
        started = _get("/flights/search", params)
        _spent.append(models.now())
        # The spend goes to the proxy while the polls run: a slow proxy must not hold back the search
        noted, at = [], models.now()
        note = threading.Thread(target=lambda: noted.append(_proxy("POST", "/budget/spend")), daemon=True)
        note.start()
        try:
            sid = started.get("searchId") if isinstance(started, dict) else None
            if not sid:
                raise MetasearchUnreadable("The search started without an id")
            final = False
            for _ in range(POLLS):
                sleep(EVERY)
                if (_get(f"/flights/pull/{sid}/meta", {"rand": random.random()}) or {}).get("version") == "final":
                    final = True
                    break
            packed = _get(f"/flights/rpull/{sid}", {"v": "final"})
            result = _result(packed, final, history)
        finally:
            note.join()
            _local.spend = (noted[0] if noted else None, at)
        if result["offers"]:
            _remember(k, result, packed)
        return result, 1


def _result(packed, final, history):
    body = unpack(packed)
    return {"offers": offers(body), "matrix": body.get("matrix") or [], "complete": final, "history": history,
            "names": (body.get("dictionary") or {}).get("airline") or {}}


def _recall(k):
    """The result of the same search in the last CACHE_FOR, or None."""
    if k not in _cache and SHARED:
        with contextlib.suppress(OSError), open(_file(k), "rb") as f:
            at, packed, final, history = json.loads(zlib.decompress(f.read()))
            _cache[k] = datetime.fromisoformat(at), _result(packed, final, history)
    at, result = _cache.get(k, (None, None))
    return result if result and models.now() - at < CACHE_FOR else None


def _remember(k, result, packed):
    _cache[k] = (models.now(), result)
    if not SHARED:
        return
    data = json.dumps([models.now().isoformat(), packed, result["complete"], result["history"]]).encode()
    # A full /tmp only costs the next command a search
    with contextlib.suppress(OSError):
        os.makedirs(RESULTS, exist_ok=True)
        for old in os.scandir(RESULTS):
            if time.time() - old.stat().st_mtime > CACHE_FOR.total_seconds():
                os.remove(old)
        with open(f"{_file(k)}.tmp", "wb") as f:
            f.write(zlib.compress(data, 1))
        os.replace(f"{_file(k)}.tmp", _file(k))


@contextlib.contextmanager
def _one_at_a_time():
    """Waits for the other commands of the container that are searching; alone in its process, for none."""
    if not SHARED:
        yield
        return
    with open(SEARCH, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _file(k):
    return os.path.join(RESULTS, hashlib.sha256(repr(k).encode()).hexdigest())


def _page(legs, round_trip):
    """The results page's GraphQL query, sent before each search as the web sends it. A round trip's 90-day history
    by day, or None."""
    (origin, destination, day), *rest = legs
    variables = {"iso": "AR", "iata": origin, "iata2": "", "iata3": "", "dep2": "", "dep3": "",
                 "route": f"{origin}-{destination}"}
    if not round_trip:
        for n, (leg_origin, leg_destination, _) in zip((2, 3), rest):
            variables[f"iata{n}"], variables[f"dep{n}"] = leg_destination, leg_origin
    variables |= {"arr": destination, "outbound": day}
    if rest:
        variables["inbound"] = rest[0][2]
    variables["currency"] = "USD"
    query = (PAGE_HEAD + (PAGE_ROUND_TRIP if round_trip else "") + ") { " + (PAGE_HISTORY if round_trip else "")
             + PAGE_BODY)
    try:
        data = _get("/graphql-cdn", {"query": query, "variables": json.dumps(variables, separators=(",", ":"))},
                    {"device": "desktop"}, PAGE_TIMEOUT)
    except (MetasearchBlocked, MetasearchChallenge):
        raise
    except MetasearchError:
        return None
    rows = (data.get("data") or {}).get("statsLast90") if isinstance(data, dict) else None
    return _days(rows) if round_trip and isinstance(rows, list) else None


def _days(rows):
    return sorted((r["created"], round(r["avg_price"], 2)) for r in rows
                  if isinstance(r, dict) and _amount(r.get("avg_price")) and DAY.fullmatch(str(r.get("created"))))


def spent():
    """Whether this thread's last search() started a new search, until budget() reads it."""
    return "spend" in vars(_local)


def budget():
    """The IP's streak and block across sessions, from the proxy, with a warning when either calls for asking the user
    first; without the proxy, this session's own. Takes the reply search() kept, else asks the proxy once."""
    return _budget()[0]


def paused():
    """Seconds until a search needs no go-ahead: 0 now, None while the IP may be blocked. Asks the proxy now: a reply
    an earlier search kept on this thread is older."""
    vars(_local).pop("spend", None)
    out, streak = _budget()
    if "blocked_at" in out:
        return None
    return streak.get("streak_resets_in", RESET) if out["streak_seconds"] >= SAFE_STREAK else 0


def _budget():
    kept = vars(_local).pop("spend", None)
    reply = kept[0] if kept else _proxy("GET", "/budget")
    if reply:
        used, streak, blocked = reply["used_last_hour"], reply, reply.get("blocked_at")
        if kept and "streak_seconds" in reply:  # kept before the polls, so it is that much older
            aged = int((models.now() - kept[1]).total_seconds())
            streak = {} if aged >= reply["streak_resets_in"] else reply | {
                "streak_seconds": reply["streak_seconds"] + aged, "streak_resets_in": reply["streak_resets_in"] - aged}
    else:
        now = models.now()
        used, streak, blocked = sum(1 for t in _spent if t > now - timedelta(hours=1)), _streak(now), None
    if not blocked and _blocked[0]:  # this session's own block: a kept proxy reply predates it, and no proxy has none
        blocked = f"{_blocked[0]:%Y-%m-%dT%H:%M:%SZ}"
    out = {"used_last_hour": used}
    if "streak_started_at" in streak:
        out["streak_started_at"] = streak["streak_started_at"]
    out |= {"streak_seconds": streak.get("streak_seconds", 0), "safe_streak_seconds": SAFE_STREAK,
            "shared": bool(reply)}
    if blocked:
        out["blocked_at"] = blocked
        out["warning"] = (f"The metasearch blocked this IP at {blocked}: another search may extend the block for "
                          "hours. Ask the user before another one")
    elif out["streak_seconds"] >= SAFE_STREAK:
        whose = "This IP" if reply else "This session"
        out["warning"] = (f"{whose} has searched the metasearch for {out['streak_seconds']} s in a row, and another "
                          "search may get the IP blocked for hours; the streak ends after "
                          f"{streak['streak_resets_in']} s with no search. Ask the user before another one")
    return out, streak


def _streak(now):
    """The proxy's streak fields from this session's own searches."""
    first = last = None
    for t, kind in sorted([(t, 1) for t in _spent] + [(t, 0) for t in _graphed]):
        if kind == 0:
            first = last = None
        else:
            if last is None or (t - last).total_seconds() >= RESET:
                first = t
            last = t
    if last is None or (now - last).total_seconds() >= RESET:
        return {}
    return {"streak_started_at": first.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "streak_seconds": int((now - first).total_seconds()),
            "streak_resets_in": int(RESET - (now - last).total_seconds())}


def cheapflights(origin, destination, round_trip, start, end, limit):
    """The trips other users found cheapest leaving from start to end (YYYY-MM-DD), up to limit, cheapest first, as
    (outbound, inbound or None, price): stored prices with no date of when, only candidates for a live search. Free:
    GraphQL."""
    one_way = "" if round_trip else ", oneWay: true"
    rows = _graph(f'cheapflights(iso: "AR", currency: "USD", departureIata: "{origin}", arrivalIata: "{destination}", '
                  f'dateStart: "{start}", dateEnd: "{end}", limit: {int(limit)}{one_way}) {{ outbound inbound price }}')
    return [(r["outbound"], r.get("inbound") or None, round(r["price"], 2)) for r in rows
            if _amount(r.get("price")) and DAY.fullmatch(str(r.get("outbound")))
            and (not r.get("inbound") or DAY.fullmatch(str(r["inbound"])))]


def _graph(field):
    """The rows of one GraphQL field, aliased r, with the query in the URL as the web sends it; its values were
    validated before."""
    data = _get("/graphql-cdn", {"query": f"query {{ r: {field} }}"}, {"device": "desktop"})
    rows = (data.get("data") or {}).get("r") if isinstance(data, dict) else None
    if not isinstance(rows, list) or data.get("errors"):
        raise MetasearchUnreadable("The metasearch's dates answer could not be read")
    return rows


def unpack(data):
    """The web client's decoder. An object whose sorted keys were not seen yet comes literal and registers the next
    template id (1, 2...); a later one with the same keys comes as [id, values...], several in a row in one list. A
    list that starts with a number carries a leading 0 so it is not read as a template."""
    templates = {}

    def number(x):
        return isinstance(x, int | float) and not isinstance(x, bool)

    def packed(x):
        return isinstance(x, list) and len(x) > 0 and number(x[0]) and x[0] != 0

    def read(y):
        if isinstance(y, dict):
            names = sorted(y)
            if names:
                templates[len(templates) + 1] = names
            return {name: read(y[name]) for name in names}
        if not isinstance(y, list) or not y:
            return [] if isinstance(y, list) else y
        if packed(y):
            names = templates[y[0]]
            rows = [{name: read(y[i * len(names) + j + 1]) for j, name in enumerate(names)}
                    for i in range((len(y) - 1) // len(names))]
            return rows if len(rows) > 1 else rows[0]
        out = []
        for item in y[1:] if y[0] == 0 and number(y[0]) else y:
            value = read(item)
            if packed(item) and isinstance(value, list):
                out.extend(value)
            else:
                out.append(value)
        return out

    return read(data)


def offers(body):
    """Every itinerary that has a price, as an Offer."""
    names = (body.get("dictionary") or {}).get("airline") or {}
    found = []
    for it in body.get("itineraries") or []:
        # bestPrice is the web's pick and now and then a provider sells the same itinerary for a little less: the
        # cheapest offer gives the row its price, link, bags and fees, bestPrice winning a tie
        quoted = [p for p in [it.get("bestPrice")] + list(it.get("providers") or [])
                  if isinstance(p, dict) and _amount((p.get("price") or {}).get("value"))]
        if not quoted:
            continue
        best = min(quoted, key=lambda p: p["price"]["value"])
        price, fares = best["price"]["value"], best["price"]
        link, site = _link(best.get("base64"))
        sellers = {}
        for p in quoted:
            name, value = text(p.get("providerName")), round(p["price"]["value"], 2)
            if value < sellers.get(name, float("inf")):
                sellers[name] = value
        found.append(Offer(
            directions=[_direction(seg, i, best, names) for i, seg in enumerate(it["segments"])],
            price=round(price, 2), sellers=sorted(sellers.items(), key=lambda s: s[1]),
            carry_on=_all(best.get("cabinBaggageIncluded")), checked=_all(best.get("baggageIncluded")),
            bag_fee=_fee(best.get("hasBaggageIncluded"), fares.get("baggageIncluded")),
            changes=_fee(best.get("hasChangesIncluded"), fares.get("changes")),
            refunds=_fee(best.get("hasRefundsIncluded"), fares.get("refunds")),
            link=link, site=site))
    return found


def _direction(segment, index, best, names):
    flights = segment["flights"]
    legs = [Leg(text(f["airline"]), text(names.get(f["airline"], f["airline"])), text(f["flightNumber"]),
                text(f["departure"]), text(f["arrival"]), _time(f["departureTime"]), _time(f["arrivalTime"]),
                text(names.get(f["operatingAirline"], f["operatingAirline"])) if f.get("operatingAirline") else None)
            for f in flights]
    layovers = [Layover(a.destination, int((b.departs - a.arrives).total_seconds() // 60),
                        models.overnight(a.arrives, b.departs), a.destination != b.origin)
                for a, b in zip(legs, legs[1:])]
    return Itinerary(legs, None, int(segment["duration"]), layovers, any(f.get("selfTransfer") for f in flights),
                     _all(_at(best.get("cabinBaggageIncluded"), index)), _all(_at(best.get("baggageIncluded"), index)))


def text(value):
    """value as one plain line of at most NAME_MAX characters: control and format characters (ESC, CSI, bidi
    overrides) become spaces, runs of spaces one, a longer one ends in … and an empty one is ?."""
    raw = "" if value is None else str(value)
    plain = " ".join("".join(" " if unicodedata.category(c) in ("Cc", "Cf") else c for c in raw).split())
    return plain[:NAME_MAX - 1] + "…" if len(plain) > NAME_MAX else plain or "?"


def _time(value):
    try:
        return datetime.strptime(value[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        # No cause: strptime's message repeats the text it was sent, and --json prints an error's cause
        raise MetasearchUnreadable("The metasearch sent a flight time that could not be read") from None


def _all(flags):
    """1 when every flag (nested per leg and flight) is true, 0 when any is false, None when there are none."""
    values = [v for v in _flat(flags) if isinstance(v, bool)]
    return None if not values else int(all(values))


def _flat(x):
    if isinstance(x, list):
        for item in x:
            yield from _flat(item)
    elif x is not None:
        yield x


def _at(seq, index):
    return seq[index] if isinstance(seq, list) and len(seq) > index else None


def _fee(included, amount):
    return "included" if included else (round(amount, 2) if _amount(amount) else None)


def _amount(value):
    return isinstance(value, int | float) and not isinstance(value, bool) and value > 0


def _link(encoded):
    """The seller's page and its host, (None, None) when there is none: base64 with its % escaped; relative ones hang
    from the web. A POST redirect is no link, nor is a url whose host is not a DNS name in ASCII or punycode, since it
    could not be shown, or would be shown as another name. Whether it is a plain https link the reply checks."""
    if not encoded:
        return None, None
    raw = urllib.parse.unquote(encoded)
    try:
        url = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode()
    except ValueError:
        return None, None
    if url.startswith("/flights/postredir"):
        return None, None
    url = WEB + url if url.startswith("/") else url
    try:
        host = urllib.parse.urlsplit(url).hostname
        site = host.encode("idna").decode()
        # Python has the IDNA of 2003, which turns ß into ss, and a browser opens the name with its ß
        same = host.isascii() or site.encode().decode("idna") == host
    except (AttributeError, UnicodeError, ValueError):
        return None, None
    if not same or not HOST.fullmatch(site):
        return None, None
    return url, site


def _get(path, params, headers=None, timeout=TIMEOUT):
    """GET one API path and return its JSON; a block, a challenge or a refusal raises its own error. After a block
    this session asks nothing more: another try only prolongs it."""
    if _blocked[0]:
        raise MetasearchBlocked(f"The metasearch blocked this IP at {_blocked[0]:%H:%M} UTC", hint=BLOCKED_HINT)
    try:
        response = _session().get(f"{API}{path}", params=params, headers=headers, timeout=timeout)
    except Exception as e:
        raise _wrap(e) from e
    if response.headers.get("cf-mitigated"):
        raise MetasearchChallenge("Cloudflare asked for a browser check, which this client cannot pass",
                                  hint="Go on with search_flights")
    if response.status_code in (403, 429):
        first = _blocked[0] is None
        _blocked[0] = models.now()
        if first:
            _proxy("POST", "/budget/block")
        raise MetasearchBlocked(f"The metasearch refused this IP (HTTP {response.status_code}): its search limit",
                                hint=BLOCKED_HINT)
    if response.status_code == 400 and path == "/graphql-cdn":
        raise MetasearchUnreadable("The metasearch refused the dates query: its API changed")
    if response.status_code != 200:
        raise MetasearchRefused(f"The metasearch answered HTTP {response.status_code}")
    if path == "/graphql-cdn" and response.headers.get("cf-cache-status") in ORIGIN:
        _graphed.append(models.now())
        _proxy("POST", "/budget/graphql")
    try:
        return response.json()
    except ValueError as e:
        raise MetasearchUnreadable("The metasearch answered something that is not JSON") from e


def _proxy(method, path):
    """The proxy's budget reply for this IP, or None when it cannot give one."""
    answer = egress.send(method, path)
    try:
        reply = json.loads(answer[1]) if answer and answer[0] == 200 else None
    except ValueError:
        return None
    if not isinstance(reply, dict) or type(reply.get("used_last_hour")) is not int:
        return None
    if any(name in reply and not isinstance(reply[name], str) for name in ("blocked_at", "streak_started_at")):
        return None
    if any(name in reply and type(reply[name]) is not int for name in ("streak_seconds", "streak_resets_in")):
        return None
    if "streak_started_at" in reply and not {"streak_seconds", "streak_resets_in"} <= reply.keys():
        return None
    return reply


def _session():
    if not hasattr(_local, "session"):
        from curl_cffi import requests  # ~100 ms to import, only paid on the first request

        _local.session = requests.Session(impersonate=PROFILE)
    return _local.session


def _wrap(e):
    from curl_cffi.requests import exceptions as curl

    if isinstance(e, curl.CertificateVerifyError) or (isinstance(e, curl.ConnectionError) and getattr(e, "code", None) == 60):
        return MetasearchCertificate("The TLS certificate of the metasearch did not verify")
    if isinstance(e, curl.Timeout):
        return MetasearchTimeout(f"The metasearch did not answer within {TIMEOUT} s; try again in a moment")
    if isinstance(e, curl.ConnectionError):
        return MetasearchUnreachable("No connection to the metasearch: the network, DNS or the proxy is down")
    return MetasearchError(f"The request to the metasearch failed: {e.__class__.__name__}")
