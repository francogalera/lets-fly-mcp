"""The cheapest dates of a range: Google's sweep over every stay, one fare per date at its cheapest stay, then its best
dates and the trips other users found cheapest confirmed live on every seller."""
from dataclasses import dataclass, field
from datetime import date

from letsfly.search import choose, request as checks
from letsfly.search.flights import LIVE, live_search, log, metasearch_trip, unpriced, why_some
from letsfly.sources import google, metasearch

# Google's cheapest dates miss those where an agency undercuts it, so the dates other users found cheapest join them
GOOGLE_TOP, STORED_TOP = 3, 2
# Stored trips come in any stay: with a range, more of them leave some whose stay is in it
STORED_RANGE_ROWS = 50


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
    currency: str | None = None
    # (day, return, price, same-price stays, the live offer that beat the sweep or None) per date, cheapest first
    winners: list = field(default_factory=list)


def dates(request, step=None):
    """The cheapest fare per departure date of the range, each date at its cheapest stay, and its best dates confirmed
    live unless request.live is False. step, when given, hears how far it is."""
    query, days, stays = checks.date_search(request)
    found = _sweep(query, days, stays, request.adults, request.max_stops, request.live, step)
    found.currency, found.winners = query.currency, _winners(found)
    return found


def _winners(found):
    """Each date's fare: the live offer when it beat the sweep, else the sweep's with its same-price stays."""
    best = {day: (day, back, price, found.ties.get(day), None) for day, back, price in found.sweep}
    for (day, back), offer in found.lowest.items():
        if offer.price < best[day][2]:
            best[day] = (day, back, offer.price, None, offer)
    return sorted(best.values(), key=lambda row: row[2])


def _sweep(query, days, stays, adults, max_stops, live, step=None):
    """Google's sweep of the range over every stay, one row per date at its cheapest stay, then its best dates
    confirmed live on every seller. live=False sweeps alone. step, when given, hears how far it is."""
    pairs, missing, partial, verifying = google.dates(query, days, stays, step)
    sweep, ties = _per_date(pairs)
    trip = metasearch_trip(query) if live and sweep else None
    out = Dates(sweep, missing, partial, ties=ties, verifying=verifying)
    if trip:
        confirmed = LIVE.submit(_confirm, trip, sweep, stays, adults, max_stops, step)
        out.lowest, out.cost, out.every, out.pause, error = confirmed.result()
        if error:
            log(error)
        if not out.every and not out.pause:
            out.note = why_some(error)
    elif live and sweep:
        out.note = unpriced(query)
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


def _confirm(trip, sweep, stays, adults, max_stops, step=None):
    """The live lowest fare on the sweep's cheapest dates and on the trips other users found cheapest, searched one at
    a time on this thread: ({(day, return): offer}, cost, every trip searched, seconds until every seller is back, the
    error that stopped it). A stored trip keeps its return when its stay is one of a range's; else its price only
    picks a date, searched with the sweep's return. A trip whose live search does not beat the sweep keeps the
    sweep's fare."""
    step = step or (lambda text: None)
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
        step(f"Airlines and agencies: date {n} of {len(candidates)}")
        legs = [(origin, destination, day)] + ([(destination, origin, back)] if back else [])
        result, spent, error, pause = live_search(legs, adults, "ECONOMY", bool(back))
        cost += spent
        if error or pause != 0:
            return lowest, cost, False, pause, error
        kept = [o for o in result["offers"] if choose.keeps(o, max_stops, set(), None, None)]
        if kept:
            lowest[(day, back)] = min(kept, key=lambda o: o.price)
    return lowest, cost, True, 0, None


def _pair(day, back, backs, stays):
    """A stored trip as ((day, return) to search, whether that is its own return): its own when its stay is one of a
    range's, else the sweep's."""
    if len(stays) > 1 and back and _stay((day, back, None)) in stays:
        return (day, back), True
    return (day, backs[day]), False
