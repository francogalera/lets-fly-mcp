"""Which fares stand for a trip and which come first: one fare per itinerary, the options that each add something,
and the rows a metasearch answer shows."""
from dataclasses import dataclass, replace

from letsfly.sources import google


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
    return all(google.fits(d, replace(limits, arrive=arrivals[i] if i < 2 else None), names)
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
    direction always gets a place after the first: travellers weigh a nonstop above the other things an option can
    add."""
    groups = {}
    for fare in sorted(fares, key=lambda f: (f.price is None, f.price or 0)):
        groups.setdefault(_variant(fare), []).append(fare)
    picked, rest = [], []
    nonstop_ahead = any(_nonstop(first) for first, *_ in groups.values())
    for first, *times in groups.values():
        adds = _adds(first, [option for option, _, _ in picked])
        room = most - len(picked) - (nonstop_ahead and not _nonstop(first) and bool(picked))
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
            tuple(google.shape(d) for d in fare.directions))


def _adds(fare, shown):
    nonstop = any(not d.layovers and not any(i < len(s.directions) and not s.directions[i].layovers for s in shown)
                  for i, d in enumerate(fare.directions))
    adds = ["nonstop"] * nonstop + [name for name, has in ADDS.items() if has(fare) and not any(has(s) for s in shown)]
    return adds + ["other_airport"] * all(_ends(fare)[0] != _ends(s)[0] for s in shown)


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
