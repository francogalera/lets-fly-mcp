"""Fares for one trip: Google Flights and the metasearch searched together and joined into one fare per itinerary, a
multi-city trip on the metasearch, or one trip on the metasearch alone. tools.py shapes what comes out for the agent."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from letsfly import airports, errors, models
from letsfly.search import choose, request as checks
from letsfly.sources import google, metasearch

# A search that found nothing still heard every seller; one that failed did not
NONE_FOUND = (google.NoFlights, google.NoReturnFlights, google.NoRoundTripFare, google.FilteredOut)
# The metasearch runs one search at a time; its own threads keep Google's pages from waiting on it
LIVE = ThreadPoolExecutor(max_workers=2, thread_name_prefix="letsfly-live")


@dataclass
class Found:
    """What one search gives the reply: the joined fares, Google's codeshares, and what to say about the sellers."""
    fares: list[choose.Fare] = field(default_factory=list)
    shared: list = field(default_factory=list)
    reference: dict | None = None
    matrix: list = field(default_factory=list)
    cost: int = 0
    every: bool = False
    pause: int | None = None
    notes: list[str] = field(default_factory=list)
    error: Exception | None = None
    # The Search Google got, None on a multi-city trip; the airlines avoided stay out of by_airline
    query: models.Search | None = None
    currency: str = "USD"
    avoid: set = field(default_factory=set)


@dataclass
class Meta:
    """One trip on the metasearch alone: the offers the filters keep, its own table and history, or the error that
    came after a search was spent."""
    offers: list = field(default_factory=list)
    matrix: list = field(default_factory=list)
    complete: bool = True
    history: list | None = None
    cabin: str = "ECONOMY"
    cost: int = 0
    budget: dict | None = None
    error: Exception | None = None


def flights(request, step=None):
    """One trip on both sources, or a multi-city trip, which only the metasearch prices as one. A failure that left no
    fare comes back in error. step, when given, hears what the search waits on."""
    if request.next_legs:
        legs, codes, hours, limits = checks.multi_city(request)
        found = _multi_city(legs, request.adults, request.cabin, request.max_stops, codes, hours, limits)
        found.avoid = limits.avoid
        return found
    query = checks.flight_search(request)
    found = _both(query, request.max_stops, request.cabin, request.live, step)
    found.query, found.currency, found.avoid = query, query.currency, query.avoid
    return found


def metasearch_only(request):
    """One trip on the metasearch alone, filtered as Google's URL would be. Raises NoFlights or FilteredOut, or any
    error, unless a search was spent: then it comes back in error, so the reply still carries the budget."""
    legs = checks.meta_legs(request)
    codes = checks.airline_codes(request.airlines)
    hours = checks.departure_window(request.departure_window)
    back_hours = checks.departure_window(request.return_window, "return_window")
    if back_hours and not request.return_date:
        raise models.ValidationError("The return window needs a return date", "return_window")
    try:
        result, cost = metasearch.search(legs, request.adults, request.cabin, round_trip=bool(request.return_date))
        kept = _kept(result, cost, legs, request.max_stops, codes, hours, back_hours)
    except Exception as e:  # noqa: BLE001 - a spent search must reach the budget whatever failed after it
        if not metasearch.spent():
            raise
        return Meta(cost=1, budget=metasearch.budget(), error=e)
    return Meta(kept, result["matrix"], result["complete"], result["history"], request.cabin, cost, metasearch.budget())


def _kept(result, cost, legs, max_stops, codes, hours, back_hours):
    """The offers the filters keep, or NoFlights or FilteredOut."""
    if not result["offers"]:
        raise google.NoFlights(f"The metasearch has no flights for {metasearch.key(legs)} ({cost} search spent)", "date",
                               "It sometimes answers empty for a few minutes: if search_flights finds flights, say "
                               "the metasearch had none now; retrying spends 1 more search")
    filters = {"max_stops": max_stops != "ANY", "airlines": bool(codes), "departure_window": bool(hours),
               "return_window": bool(back_hours)}
    kept = [o for o in result["offers"] if choose.keeps(o, max_stops, codes, hours, back_hours)]
    if not kept:
        named = [name for name, on in filters.items() if on]
        raise google.FilteredOut(f"The metasearch has {len(result['offers'])} itineraries, but {', '.join(named)} leave "
                                 "none", named[0] if len(named) == 1 else None,
                                 "Relax them: the same search again within 15 minutes costs nothing")
    return kept


def _google(trips):
    for trip in trips:
        outbound, back = trip if isinstance(trip, tuple) else (trip, None)
        fare = choose.priced(trip)
        yield choose.Fare([outbound, back] if back else [outbound], fare.price, fare.carry_on, fare.checked,
                   bool(back and back.price is None and outbound.price is not None), trip=trip)


def _offers(offers, max_stops, codes, hours, back_hours, limits=None, dictionary=None):
    names = google.airline_names(d for o in offers for d in o.directions)
    # An airline that only flies a leg reaches the offer as its name: the result's own dictionary maps it to its code
    for code, name in (dictionary if isinstance(dictionary, dict) else {}).items():
        names.setdefault(code, set()).add(metasearch.text(name))
    return [choose.Fare(o.directions, o.price, o.carry_on, o.checked, offer=o) for o in offers
            if choose.keeps(o, max_stops, codes, hours, back_hours, limits, names)]


def _place(codes):
    """The one code the metasearch takes for these airports: the airport, or the city code of all its airports."""
    if len(codes) == 1:
        return codes[0]
    return next((city for city, (_, members) in airports.METROS.items()
                 if city in airports.CITY_CODES and set(codes) == set(members)), None)


def metasearch_trip(query):
    """The trip as the metasearch takes it, or None when it cannot price it: another currency, or airports of more
    than one city on a side."""
    origin, destination = _place(query.origins), _place(query.destinations)
    if query.currency != "USD" or not origin or not destination:
        return None
    return [(origin, destination, query.dates[0])] + [(destination, origin, day) for day in query.dates[1:]]


def unpriced(query):
    """Why only Google priced a trip _trip turned down."""
    if query.currency != "USD":
        return "Fares from some sellers only: the other sellers price in USD only"
    return "Fares from some sellers only: every seller takes one airport, or the airports of one city, per side"


def why_some(failed, reference=False):
    """Why some sellers only answered when no time for the rest is known: one failed, which a retry asks again (a
    failed search is not cached), or the budget may be blocked."""
    if failed:
        lost = ", so the price reference may be missing" if reference else ""
        return f"Some sellers did not answer{lost}; searching the same trip again in a few minutes may bring them"
    return "Some sellers are unavailable, usually for hours"


def log(e):
    """A source that failed while the reply still answers: its error on stderr, one JSON line, so it can be traced.
    The line starts with {, so links.record never takes it for a link."""
    print(json.dumps(errors.payload(e), ensure_ascii=False), file=sys.stderr, flush=True)


def live_search(legs, adults, cabin, round_trip):
    """The metasearch's search for one trip, run on its own thread: (result or None, searches spent, error, seconds
    until every seller is back). While its budget asks for a go-ahead only its cache answers, and else Google alone."""
    try:
        result, cost = metasearch.search(legs, adults, cabin, round_trip=round_trip, until_paused=True)
        return result, cost, None, 0
    except metasearch.Paused as paused:
        return None, 0, None, paused.seconds
    except Exception as e:  # noqa: BLE001 - a failed metasearch leaves Google's fares to answer
        return None, int(metasearch.spent()), e, None


def _both(query, max_stops, cabin, live, step=None):
    """Both sources for one trip, the metasearch on its own thread while Google loads, joined. live=False asks Google
    alone. A Google error with no fare at all comes back in error, for the caller to raise."""
    step = step or (lambda text: None)
    legs = metasearch_trip(query) if live else None
    meta = LIVE.submit(live_search, legs, query.adults, cabin, len(legs) == 2) if legs else None
    step(f"{query.dates[0]}: asking Google Flights" + ", airlines and agencies" * bool(meta))
    try:
        trips, lost, reference = google.flights(query)
        google_error = None
    except errors.FlightsError as e:  # the metasearch's fares may still answer
        trips, lost, reference, google_error = [], 0, None, e
    if meta:
        step(f"{query.dates[0]}: waiting for airlines and agencies")
    result, cost, meta_error, pause = meta.result() if meta else (None, 0, None, None)
    asked, shared = google.split(trips, query.airlines)
    fares = list(_google(asked))
    if result:
        fares += _offers(result["offers"], max_stops, query.airlines, query.window, query.return_window, query,
                         result.get("names"))
    google_failed = google_error is not None and not isinstance(google_error, NONE_FOUND)
    for failed in (google_error if google_failed and fares else None, meta_error):
        if failed is not None:
            log(failed)
    every = result is not None and meta_error is None and not google_failed
    notes = []
    if lost:
        notes.append(f"The return page failed to load for {lost} of the outbounds, so their round trips are missing")
    if result and not result["complete"]:
        notes.append("Some sellers had not answered after 30 s")
    if live and not legs:
        notes.append(unpriced(query))
    elif live and not every and not pause and isinstance(google_error, google.SearchVerifying) and not meta_error:
        notes.append("Google did not answer, so its fares and the price reference are missing; searching the same "
                     "trip again now usually brings them")
    elif live and not every and not pause:
        notes.append(why_some(meta_error or google_failed, reference=google_failed))
    return Found(choose.join(fares), shared, reference, result["matrix"] if result else [], cost, every, pause, notes,
                 google_error if not fares else None)


def _multi_city(legs, adults, cabin, max_stops, codes, hours, limits=None):
    """A multi-city trip, which only the metasearch prices as one. Its error comes back in error."""
    result, cost, error, pause = LIVE.submit(live_search, legs, adults, cabin, False).result()
    if error:
        return Found(cost=cost, error=error)
    fares = _offers((result or {"offers": []})["offers"], max_stops, codes, hours, None, limits,
                    (result or {}).get("names"))
    if result is not None and not fares:
        empty = google.NoFlights(f"No seller has this multi-city trip ({cost} search spent)", "date") \
            if not result["offers"] else _filtered_out(max_stops, codes, hours, limits)
        return Found(cost=cost, error=empty)
    notes = []
    if result and not result["complete"]:
        notes.append("Some sellers had not answered after 30 s")
    if result is None:
        notes.append("The sellers that price a multi-city trip as one are paused: search again after all_sellers_in, "
                     "or each leg on its own, on separate tickets")
    return Found(fares, matrix=result["matrix"] if result else [], cost=cost, every=result is not None, pause=pause,
                 notes=notes)


def _filtered_out(max_stops, codes, hours, limits):
    """FilteredOut for a multi-city trip, naming the filters set."""
    names = [name for name, on in (("max_stops", max_stops != "ANY"), ("airlines", codes), ("departure_window", hours))
             if on] + [google.FILTERS[f] for f in google.FILTERS if limits is not None and getattr(limits, f, None)]
    said = ", ".join(names) or "the filters"
    return google.FilteredOut(f"{said} {'leaves' if len(names) == 1 else 'leave'} no itinerary",
                              names[0] if len(names) == 1 else None)


