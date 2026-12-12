"""Fares from both sources for one trip: Google Flights and the metasearch searched together, joined into one fare
per itinerary, and the dates of a range confirmed live. tools.py shapes what comes out of here for the agent."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date

from letsfly import airports, client, errors, metasearch, progress, search

# Google's cheapest dates miss those where an agency undercuts it, so the dates other users found cheapest join them
GOOGLE_TOP, STORED_TOP = 3, 2
# Stored trips come in any stay: with a range, more of them leave some whose stay is in it
STORED_RANGE_ROWS = 50
# A search that found nothing still heard every seller; one that failed did not
NONE_FOUND = (search.NoFlights, search.NoReturnFlights, search.NoRoundTripFare, search.FilteredOut)
# The metasearch runs one search at a time; its own threads keep Google's pages from waiting on it
LIVE = ThreadPoolExecutor(max_workers=2, thread_name_prefix="letsfly-live")
HIGHLIGHTS = {
    "cheapest_nonstop": lambda o: all(not d.layovers for d in o.directions),
    "cheapest_single_ticket": lambda o: not any(d.self_transfer for d in o.directions),
    "cheapest_with_carry_on": lambda o: o.carry_on == 1,
    "cheapest_with_checked_bag": lambda o: o.checked == 1,
}


@dataclass
class Fare:
    """One itinerary at one fare from either source: a Google trip or a metasearch offer."""
    directions: list
    price: float | None
    carry_on: int | None
    checked: int | None
    estimated: bool = False
    trip: object = None
    offer: object = None


@dataclass
class Found:
    """What one search gives the reply: the joined fares, Google's codeshares, and what to say about the sellers."""
    fares: list[Fare] = field(default_factory=list)
    shared: list = field(default_factory=list)
    reference: dict | None = None
    matrix: list = field(default_factory=list)
    cost: int = 0
    every: bool = False
    pause: int | None = None
    notes: list[str] = field(default_factory=list)
    error: Exception | None = None


@dataclass
class Dates:
    """What one sweep gives the reply: Google's price per date, the live fares that beat it, and the sellers."""
    sweep: list
    missing: list
    # Dates with a price but a stay whose page failed
    partial: int = 0
    # Missing dates whose pages failed only on Google's verification
    verifying: list = field(default_factory=list)
    lowest: dict = field(default_factory=dict)
    ties: dict = field(default_factory=dict)
    cost: int = 0
    every: bool = False
    pause: int | None = None
    note: str | None = None


def flight_code(leg):
    return leg.flight_number if leg.flight_number.startswith(leg.airline) else f"{leg.airline}{leg.flight_number}"


def priced(trip):
    """The itinerary that carries the fare: on a round trip, the return quoted for that outbound."""
    if not isinstance(trip, tuple):
        return trip
    outbound, back = trip
    return back if back.price is not None else outbound


def varied(trips):
    """The cheapest trip of each distinct outbound first, then the rest, keeping price order within each."""
    seen, first, rest = set(), [], []
    for trip in trips:
        outbound = trip[0] if isinstance(trip, tuple) else trip
        key = tuple((leg.airline, leg.flight_number, leg.departs) for leg in outbound.legs)
        (rest if key in seen else first).append(trip)
        seen.add(key)
    return first + rest


def keeps(offer, max_stops, codes, hours, back_hours, limits=None, names=None):
    """Whether a metasearch offer meets the filters Google got in its URL, and the constraints in limits (a Search)
    that Google's rows meet through the same rule; arrival windows hold for the first two directions."""
    most = {"ANY": None, "NON_STOP": 0, "ONE_STOP": 1, "TWO_PLUS_STOPS": 2}[max_stops]
    directions = offer.directions
    if most is not None and any(len(d.layovers) > most for d in directions):
        return False
    if codes and any(leg.airline not in codes for d in directions for leg in d.legs):
        return False
    if hours and not hours[0] <= directions[0].legs[0].departs.hour <= hours[1]:
        return False
    if back_hours and not back_hours[0] <= directions[1].legs[0].departs.hour <= back_hours[1]:
        return False
    if limits is None:
        return True
    arrivals = [limits.arrive, limits.return_arrive]
    return all(search.fits(d, replace(limits, arrive=arrivals[i] if i < 2 else None), names)
               for i, d in enumerate(directions))


def chosen(fares, limit):
    """The fares to show, cheapest of each distinct outbound first, and the summary's indexes; a fare the summary
    points to that falls past the limit is appended, so every index opens a row."""
    by_price = sorted(fares, key=lambda f: (f.price is None, f.price or 0))
    picked = [f for _, f in varied([(f.directions[0], f) for f in by_price])][:limit]
    picks = {name: next((f for f in by_price if test(f)), None) for name, test in HIGHLIGHTS.items()}
    picks["fastest"] = min(by_price, key=lambda f: sum(d.minutes for d in f.directions), default=None)
    missing = {id(f): f for f in picks.values() if f is not None and not any(f is c for c in picked)}
    picked += sorted(missing.values(), key=lambda f: (f.price is None, f.price or 0))
    summary = {name: next(i for i, f in enumerate(picked) if f is fare)
               for name, fare in picks.items() if fare is not None}
    return picked, summary


# What an option after the first can add, besides a nonstop direction: each that no option before it has
ADDS = {"single_ticket": HIGHLIGHTS["cheapest_single_ticket"], "carry_on": HIGHLIGHTS["cheapest_with_carry_on"],
        "checked_bag": HIGHLIGHTS["cheapest_with_checked_bag"]}
OPTIONS = 3


def options(fares, most=OPTIONS):
    """Up to most options as (fare, what it adds, its other times), cheapest first, each after the first adding a
    nonstop direction, a single ticket, a bag or another outbound airport the ones before lack; and every other fare,
    by price. Fares that differ only in their times travel with the first of them. The cheapest fare with a nonstop
    direction always gets a place: travellers weigh a nonstop above the other things an option can add."""
    groups = {}
    for fare in sorted(fares, key=lambda f: (f.price is None, f.price or 0)):
        groups.setdefault(_variant(fare), []).append(fare)
    picked, rest = [], []
    nonstop_ahead = any(_nonstop(first) for first, *_ in groups.values())
    for first, *times in groups.values():
        adds = _adds(first, [option for option, _, _ in picked])
        room = most - len(picked) - (nonstop_ahead and not _nonstop(first))
        if room > 0 and (not picked or adds):
            picked.append((first, adds if picked else [], times))
            nonstop_ahead = nonstop_ahead and not _nonstop(first)
        else:
            rest += [first, *times]
    return picked, sorted(rest, key=lambda f: (f.price is None, f.price or 0))


def _nonstop(fare):
    return any(not d.layovers for d in fare.directions)


def _ends(fare):
    return tuple((d.legs[0].origin, d.legs[-1].destination) for d in fare.directions)


def _variant(fare):
    """All a fare is but its flights and times: fares alike in this are the same option at other times."""
    offer = fare.offer
    seller = (offer.sellers[0][0], offer.bag_fee, offer.changes, offer.refunds) if offer else None
    other = bool(fare.trip is not None and priced(fare.trip).price_other_seller)
    return (fare.price, fare.estimated, fare.carry_on, fare.checked, seller, other,
            any(d.self_transfer for d in fare.directions), _ends(fare),
            tuple(tuple(x.airport for x in d.layovers) for d in fare.directions),
            tuple(tuple(leg.airline for leg in d.legs) for d in fare.directions))


def _adds(fare, shown):
    nonstop = any(not d.layovers and not any(i < len(s.directions) and not s.directions[i].layovers for s in shown)
                  for i, d in enumerate(fare.directions))
    adds = ["nonstop"] * nonstop + [name for name, has in ADDS.items() if has(fare) and not any(has(s) for s in shown)]
    return adds + ["other_airport"] * all(_ends(fare)[0] != _ends(s)[0] for s in shown)


def _google(trips):
    for trip in trips:
        outbound, back = trip if isinstance(trip, tuple) else (trip, None)
        fare = priced(trip)
        yield Fare([outbound, back] if back else [outbound], fare.price, fare.carry_on, fare.checked,
                   bool(back and back.price is None and outbound.price is not None), trip=trip)


def _offers(offers, max_stops, codes, hours, back_hours, limits=None, dictionary=None):
    names = search.airline_names(d for o in offers for d in o.directions)
    # An airline that only flies a leg reaches the offer as its name: the result's own dictionary maps it to its code
    for code, name in (dictionary if isinstance(dictionary, dict) else {}).items():
        names.setdefault(code, set()).add(metasearch.text(name))
    return [Fare(o.directions, o.price, o.carry_on, o.checked, offer=o) for o in offers
            if keeps(o, max_stops, codes, hours, back_hours, limits, names)]


def _itinerary(fare):
    """The flights a fare flies and whether on separate tickets: two fares with the same are one itinerary."""
    return (tuple(tuple((flight_code(leg), leg.departs) for leg in d.legs) for d in fare.directions),
            any(d.self_transfer for d in fare.directions))


def _adds_a_bag(fare, cheaper):
    return any((mine or 0) > (theirs or 0) for mine, theirs in ((fare.carry_on, cheaper.carry_on),
                                                                 (fare.checked, cheaper.checked)))


def join(fares):
    """One fare per itinerary, its lowest; a dearer one stays apart when it includes a bag the cheaper ones do not
    confirm. A pair priced at its outbound never stands for a quoted one."""
    kept = {}
    for fare in sorted(fares, key=lambda f: (f.price is None, f.estimated, f.price or 0)):
        same = kept.setdefault(_itinerary(fare), [])
        if all(_adds_a_bag(fare, other) for other in same):
            same.append(fare)
    return [fare for same in kept.values() for fare in same]


def _place(codes):
    """The one code the metasearch takes for these airports: the airport, or the city code of all its airports."""
    if len(codes) == 1:
        return codes[0]
    return next((city for city, (_, members) in airports.METROS.items()
                 if city in airports.CITY_CODES and set(codes) == set(members)), None)


def _trip(query):
    """The trip as the metasearch takes it, or None when it cannot price it: another currency, or airports of more
    than one city on a side."""
    origin, destination = _place(query.origins), _place(query.destinations)
    if query.currency != "USD" or not origin or not destination:
        return None
    return [(origin, destination, query.dates[0])] + [(destination, origin, day) for day in query.dates[1:]]


def _unpriced(query):
    """Why only Google priced a trip _trip turned down."""
    if query.currency != "USD":
        return "Fares from some sellers only: the other sellers price in USD only"
    return "Fares from some sellers only: every seller takes one airport, or the airports of one city, per side"


def _why_some(failed, reference=False):
    """Why some sellers only answered when no time for the rest is known: one failed, which a retry asks again (a
    failed search is not cached), or the budget may be blocked."""
    if failed:
        lost = ", so the price reference may be missing" if reference else ""
        return f"Some sellers did not answer{lost}; searching the same trip again in a few minutes may bring them"
    return "Some sellers are unavailable, usually for hours"


def _log(e):
    """A source that failed while the reply still answers: its error on stderr, one JSON line, so it can be traced.
    The line starts with {, so links.record never takes it for a link."""
    print(json.dumps(errors.payload(e), ensure_ascii=False), file=sys.stderr, flush=True)


def _live(legs, adults, cabin, round_trip):
    """The metasearch's search for one trip, run on its own thread: (result or None, searches spent, error, seconds
    until every seller is back). While its budget asks for a go-ahead only its cache answers, and else Google alone."""
    try:
        result, cost = metasearch.search(legs, adults, cabin, round_trip=round_trip, until_paused=True)
        return result, cost, None, 0
    except metasearch.Paused as paused:
        return None, 0, None, paused.seconds
    except Exception as e:  # noqa: BLE001 - a failed metasearch leaves Google's fares to answer
        return None, int(metasearch.spent()), e, None


def flights(query, max_stops, cabin, live):
    """Both sources for one trip, the metasearch on its own thread while Google loads, joined. live=False asks Google
    alone. A Google error with no fare at all comes back in error, for the caller to raise."""
    legs = _trip(query) if live else None
    meta = LIVE.submit(_live, legs, query.adults, cabin, len(legs) == 2) if legs else None
    progress.step(f"{query.dates[0]}: asking Google Flights" + ", airlines and agencies" * bool(meta))
    try:
        trips, lost, reference = search.flights(query)
        google_error = None
    except errors.FlightsError as e:  # the metasearch's fares may still answer
        trips, lost, reference, google_error = [], 0, None, e
    if meta:
        progress.step(f"{query.dates[0]}: waiting for airlines and agencies")
    result, cost, meta_error, pause = meta.result() if meta else (None, 0, None, None)
    asked, shared = search.split(trips, query.airlines)
    fares = list(_google(asked))
    if result:
        fares += _offers(result["offers"], max_stops, query.airlines, query.window, query.return_window, query,
                         result.get("names"))
    google_failed = google_error is not None and not isinstance(google_error, NONE_FOUND)
    for failed in (google_error if google_failed and fares else None, meta_error):
        if failed is not None:
            _log(failed)
    every = result is not None and meta_error is None and not google_failed
    notes = []
    if lost:
        notes.append(f"The return page failed to load for {lost} of the outbounds, so their round trips are missing")
    if result and not result["complete"]:
        notes.append("Some sellers had not answered after 30 s")
    if live and not legs:
        notes.append(_unpriced(query))
    elif live and not every and not pause and isinstance(google_error, client.SearchVerifying) and not meta_error:
        notes.append("Google did not answer, so its fares and the price reference are missing; searching the same "
                     "trip again now usually brings them")
    elif live and not every and not pause:
        notes.append(_why_some(meta_error or google_failed, reference=google_failed))
    return Found(join(fares), shared, reference, result["matrix"] if result else [], cost, every, pause, notes,
                 google_error if not fares else None)


def multi_city(legs, adults, cabin, max_stops, codes, hours, limits=None):
    """A multi-city trip, which only the metasearch prices as one. Its error comes back in error."""
    result, cost, error, pause = LIVE.submit(_live, legs, adults, cabin, False).result()
    if error:
        return Found(cost=cost, error=error)
    fares = _offers((result or {"offers": []})["offers"], max_stops, codes, hours, None, limits,
                    (result or {}).get("names"))
    if result is not None and not fares:
        empty = search.NoFlights(f"No seller has this multi-city trip ({cost} search spent)", "date") \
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
             if on] + [search.FILTERS[f] for f in search.FILTERS if limits is not None and getattr(limits, f, None)]
    said = ", ".join(names) or "the filters"
    return search.FilteredOut(f"{said} {'leaves' if len(names) == 1 else 'leave'} no itinerary",
                              names[0] if len(names) == 1 else None)


def dates(query, days, stays, adults, max_stops, live):
    """Google's sweep of the range over every stay, one row per date at its cheapest stay, then its best dates
    confirmed live on every seller. live=False sweeps alone."""
    pairs, missing, partial, verifying = search.dates(query, days, stays)
    sweep, ties = _per_date(pairs)
    trip = _trip(query) if live and sweep else None
    out = Dates(sweep, missing, partial, ties=ties, verifying=verifying)
    if trip:
        out.lowest, out.cost, out.every, out.pause, error = LIVE.submit(_confirm, trip, sweep, stays, adults, max_stops).result()
        if error:
            _log(error)
        if not out.every and not out.pause:
            out.note = _why_some(error)
    elif live and sweep:
        out.note = _unpriced(query)
    elif live and not missing:
        out.note = ("Every page loaded and none had fares for these dates, so no seller was searched live: "
                    "search_flights on a date asks every seller")
    return out


def _per_date(pairs):
    """Each date's cheapest (day, return, price), the shorter stay on a tie, in date order; and {day: the other stays
    at that price, in days}."""
    best, ties = {}, {}
    for day, back, price in sorted(pairs, key=lambda p: (p[2], _stay(p))):
        if day not in best:
            best[day] = (day, back, price)
        elif price == best[day][2]:
            ties.setdefault(day, []).append(_stay((day, back, price)))
    return [best[day] for day in sorted(best)], ties


def _stay(pair):
    day, back, _ = pair
    return (date.fromisoformat(back) - date.fromisoformat(day)).days if back else 0


def _confirm(trip, sweep, stays, adults, max_stops):
    """The live lowest fare on the sweep's cheapest dates and on the trips other users found cheapest, searched one at
    a time on this thread: ({(day, return): offer}, cost, every trip searched, seconds until every seller is back, the
    error that stopped it). A stored trip keeps its return when its stay is one of a range's; else its price only
    picks a date, searched with the sweep's return. A trip whose live search does not beat the sweep keeps the
    sweep's fare."""
    origin, destination = trip[0][0], trip[0][1]
    backs = {day: back for day, back, _ in sweep}
    candidates = [(day, back) for day, back, _ in sorted(sweep, key=lambda d: d[2])][:GOOGLE_TOP]
    try:
        stored = metasearch.cheapflights(origin, destination, len(trip) == 2, min(backs), max(backs),
                                         STORED_RANGE_ROWS if len(stays) > 1 else GOOGLE_TOP + STORED_TOP)
    except metasearch.MetasearchError:
        stored = []
    # a range's own stays go first: a cheaper stored trip on another stay is searched with a stay it was not priced on
    picks = sorted((_pair(day, back, backs, stays) + (price,) for day, back, price in stored if day in backs),
                   key=lambda pick: (not pick[1], pick[2]))
    for pair, _, _ in picks:
        if len(candidates) < GOOGLE_TOP + STORED_TOP and pair not in candidates:
            candidates.append(pair)
    lowest, cost = {}, 0
    for n, (day, back) in enumerate(candidates, 1):
        progress.step(f"Airlines and agencies: date {n} of {len(candidates)}")
        legs = [(origin, destination, day)] + ([(destination, origin, back)] if back else [])
        result, spent, error, pause = _live(legs, adults, "ECONOMY", bool(back))
        cost += spent
        if error or pause != 0:
            return lowest, cost, False, pause, error
        kept = [o for o in result["offers"] if keeps(o, max_stops, set(), None, None)]
        if kept:
            lowest[(day, back)] = min(kept, key=lambda o: o.price)
    return lowest, cost, True, 0, None


def _pair(day, back, backs, stays):
    """A stored trip as ((day, return) to search, whether that is its own return): its own when its stay is one of a
    range's, else the sweep's."""
    if len(stays) > 1 and back and _stay((day, back, None)) in stays:
        return (day, back), True
    return (day, backs[day]), False
