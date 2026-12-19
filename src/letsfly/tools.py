"""The flights MCP tools and the shape of each answer. Nothing here may print: stdout belongs to the protocol."""
from typing import Annotated, Literal, NotRequired, TypedDict

from letsfly import airports, errors, fares, links, metasearch, models, params, search
from letsfly.models import ParseError, ValidationError
from letsfly.mcp import Range, replies, serve, tool
from letsfly.tfs import booking_link

# ChatGPT reads the first 512 characters and Codex 1,000 bytes, so the core goes first
INSTRUCTIONS = (
    "Never state a price, time, airline or link that is not in a tool result of this session. Copy each link "
    "exactly as returned: never build, edit, shorten or join links. Fixed dates: search_flights on them. Flexible "
    "dates: cheapest_dates first, then search_flights on the best dates. No flights is an error that says why. A "
    "tool error carries a hint: follow it and retry.\n"
    "Use only airport codes find_airports returned or a flight tool accepted. Answer in the language of the request, "
    "cheapest option first (a nonstop or single ticket up to 10% dearer may lead, saying why), with its price, bags, "
    "route, times, where to buy and link.\n"
    "Each search asks every seller live: search_flights can take 30 s, cheapest_dates a minute. sellers some: say in "
    "one line that some sellers are missing."
)

Airports = Annotated[str, "IATA code, or several separated by commas (EZE,AEP)"]
Day = Annotated[str, "Date YYYY-MM-DD, up to 329 days ahead"]
Stops = Literal["ANY", "NON_STOP", "ONE_STOP", "TWO_PLUS_STOPS"]
Currency = Annotated[str, "Currency of every price"]
CurrencyCode = Annotated[str, f"ISO 4217 code of every price; Google Flights prices in these {len(params.CURRENCIES)}: "
                              f"{' '.join(sorted(params.CURRENCIES))}"]
Link = Annotated[str, f"Short local link ({links.BASE}/<id>) that opens the real page"]
CODESHARE_ROWS = 3
GOOGLE = "google.com"


class Layover(TypedDict):
    airport: Annotated[str, "Where the connection is, IATA code"]
    minutes: Annotated[int, "From landing to the next departure"]
    overnight: NotRequired[Annotated[bool, "Present when the layover touches 00:00 to 05:00"]]
    change_of_airport: NotRequired[Annotated[bool, "Present when the next leg leaves from another airport"]]


class Direction(TypedDict):
    route: Annotated[str, "Airports in order, EZE-GRU-NRT; AEP/EZE lands at one and leaves from the other"]
    flights: Annotated[str, "Flight numbers in order, separated by spaces"]
    depart: Annotated[str, "Local departure time, YYYY-MM-DD HH:MM"]
    arrive: Annotated[str, "Local arrival time, YYYY-MM-DD HH:MM"]
    hours: Annotated[float, "Total duration"]
    layovers: Annotated[list[Layover], "One per connection, in order"]
    operated_by: Annotated[dict[str, str] | None, "Flight to the company that flies it, when not the seller"]
    sold_as: NotRequired[Annotated[dict[str, str], "In codeshares: flight to the number the airlines asked for sell it under"]]


class Bags(TypedDict):
    carry_on: Annotated[int | None, "Carry-on bags included; null when not reported"]
    checked: Annotated[int | None, "Checked bags included; null when not reported"]


Fee = Annotated[float | Literal["included"], "included in the fare, or the fee the seller quotes in USD; missing when it does not say"]
Adds = Literal["nonstop", "single_ticket", "carry_on", "checked_bag", "other_airport"]

TIMES = 2
# The terminal lines other times and itineraries up in columns, so it takes them as rows; the agent's reply keeps
# one line each
ROWS = False


class Flight(TypedDict):
    price: Annotated[float | None, "Fare for all adults; on a round trip, for this outbound and return pair"]
    airlines: Annotated[str, "Airlines selling the legs"]
    bags: Annotated[Bags, "Bags the fare includes"]
    out: Annotated[Direction, "Outbound, or the first leg of a multi-city trip"]
    back: NotRequired[Annotated[Direction, "Return, or the second leg of a multi-city trip"]]
    more: NotRequired[Annotated[list[Direction], "Legs after the second, on a multi-city trip"]]
    seller: Annotated[str | None, Range(le=metasearch.NAME_MAX),
                      "Agency or airline whose site the link books at this price; null: the link opens a page that lists where to buy"]
    site: Annotated[str | None, "Domain where it is bought, in punycode when not ASCII; show it with the link; null when unknown"]
    bag_fee: NotRequired[Annotated[Fee, "Checked bags"]]
    changes: NotRequired[Annotated[Fee, "Changing the dates"]]
    refunds: NotRequired[Annotated[Fee, "A refund"]]
    price_estimated: NotRequired[Annotated[bool, "The pair had no quote, so price is the outbound's"]]
    price_other_seller: NotRequired[Annotated[bool, "The price comes from the search without airlines, maybe another seller's"]]
    self_transfer: NotRequired[Annotated[bool, "Separate tickets: a missed connection is the traveller's problem"]]
    link: NotRequired[Annotated[str, "Short local link to this row's booking page"]]
    adds: NotRequired[Annotated[list[Adds], "What this option has that the cheaper ones lack; missing on the first"]]
    times: NotRequired[Annotated[list[str], f"Other times at this fare, seller, bags and airports, each its own option: up to {TIMES}, outside limit, one line each, every direction's depart > arrive, flights, hours and layovers, then the link"]]
    times_total: NotRequired[Annotated[int, "How many other times there are, listed or not"]]


PriceHistory = TypedDict("PriceHistory", {
    "from": Annotated[str, "Date of the first price in weekly, YYYY-MM-DD"],
    "weekly": Annotated[list[float], "Lowest fare every 7 days, oldest first; the last one is the latest day"],
    "min": Annotated[float, "Lowest fare of the whole daily series, at most about 2 months"],
    "max": Annotated[float, "Highest fare of the whole daily series"],
})


class PriceReference(TypedDict):
    lowest: Annotated[float | None, "Lowest fare, whatever airlines and windows say; a round trip row can come below it"]
    typical: Annotated[float | None, "A typical fare for this search"]
    low: Annotated[float | None, "Bottom of the typical range"]
    high: Annotated[float | None, "Top of the typical range"]
    history: Annotated[PriceHistory | None, "How lowest moved; null when there is none, as with over 1 adult or in first class"]


SELLERS = ("all: fares from every seller. some: fares from some sellers only; a search before "
           "all_sellers_in returns the same sellers. Say in one line that some sellers are missing, with the reason note "
           "gives, and offer to search again later")


DateRow = TypedDict("DateRow", {
    "date": Annotated[str, "Departure date, YYYY-MM-DD"],
    "return": NotRequired[Annotated[str, "Return date, with trip_days"]],
    "price": Annotated[float, "Lowest fare for all adults that day; with trip_days, for the round trip"],
    "same_price_stays": NotRequired[Annotated[list[int], "Other stays in days with this price, longer than this row's"]],
    "seller": NotRequired[Annotated[str, Range(le=metasearch.NAME_MAX), "Who sells the fare at price, on a date searched live"]],
    "site": NotRequired[Annotated[str | None, "Domain where it is bought; null when unknown"]],
    "link": NotRequired[Annotated[str, "Short local link to the fare at price"]],
})


class DatesResult(TypedDict):
    currency: Currency
    count: Annotated[int, "Rows in dates"]
    dates: Annotated[list[DateRow], "Cheapest first"]
    missing_dates: NotRequired[Annotated[list[str], "Dates whose pages failed: unknown, not without flights"]]
    note: NotRequired[Annotated[str, "Why fares are missing: no page had fares, some stays failed to load, or some sellers did not answer"]]
    sellers: Annotated[Literal["all", "some"], SELLERS]
    all_sellers_in: Annotated[int | None, "Seconds until a search sees every seller again: 0 with sellers all; null when unknown, and note says why"]
    cost: Annotated[int, "Live seller searches this call spent, shared by every session on this machine"]


class Airport(TypedDict):
    code: Annotated[str, "IATA code, what the flight tools take"]
    name: Annotated[str, "Airport name"]
    city: Annotated[str, "City it serves"]
    country: Annotated[str, "Country"]


class AirportsResult(TypedDict):
    airports: Annotated[list[Airport], "Best match first"]
    total: Annotated[int, "How many airports matched, listed or not"]


Code = Annotated[str, "One IATA airport code, or a city code the metasearch opens into its airports (BUE: EZE and AEP)"]
MAX_LEGS = 6  # as the web builds
SUMMARY_AIRLINES = 5


class NextLeg(TypedDict):
    origin: Code
    destination: Code
    date: Day


class MetaBags(TypedDict):
    carry_on: Annotated[int | None, "1 when the fare includes a carry-on on every flight, 0 when not, null when unknown"]
    checked: Annotated[int | None, "1 when the fare includes a checked bag on every flight, 0 when not, null when unknown"]


class MetaFlight(TypedDict):
    price: Annotated[float, "Total for all adults from the cheapest seller; its site may show the price per person"]
    airlines: Annotated[str, f"Airlines selling the legs, each name at most {metasearch.NAME_MAX} characters"]
    bags: Annotated[MetaBags, "Bags the cheapest seller's fare includes"]
    out: Annotated[Direction, "First leg"]
    back: NotRequired[Annotated[Direction, "Return, or the second leg of a multi-city trip"]]
    more: NotRequired[Annotated[list[Direction], "Legs after the second, on a multi-city trip"]]
    seller: Annotated[str, Range(le=metasearch.NAME_MAX),
                      "Agency or airline whose site the link books at this price, the cheapest that sells it"]
    bag_fee: NotRequired[Annotated[Fee, "Checked bags"]]
    changes: NotRequired[Annotated[Fee, "Changing the dates"]]
    refunds: NotRequired[Annotated[Fee, "A refund"]]
    self_transfer: NotRequired[Annotated[bool, "Separate tickets: a missed connection is the traveller's problem"]]
    link: NotRequired[Annotated[str, "Short local link to the cheapest seller's booking page"]]
    site: NotRequired[Annotated[str, "Domain the link opens, in punycode when not ASCII; show it with the link"]]


class AirlineLowest(TypedDict):
    airline: Annotated[str, Range(le=metasearch.NAME_MAX), "Airline name"]
    lowest: Annotated[float, "Its lowest fare"]
    nonstop: NotRequired[Annotated[float, "Its lowest nonstop fare"]]
    one_stop: NotRequired[Annotated[float, "Its lowest fare with 1 stop"]]
    two_plus_stops: NotRequired[Annotated[float, "Its lowest fare with 2 stops or more"]]


LINE = ("price | airlines | seller and site | bags carry-on/checked (? unknown) | each direction: route, flights, depart > "
        "arrive, hours, layovers with minutes, overnight and airport change, operated by | fees, price notes, separate "
        "tickets | link")


class Summary(TypedDict):
    by_airline: NotRequired[Annotated[list[AirlineLowest], "Lowest fares per airline and stops over the whole result, before the filters, cheapest airline first, up to 5"]]
    cheapest_nonstop: NotRequired[Annotated[int, "Index in flights of the cheapest with no layovers"]]
    cheapest_single_ticket: NotRequired[Annotated[int, "Index in flights of the cheapest without separate tickets"]]
    cheapest_with_carry_on: NotRequired[Annotated[int, "Index in flights of the cheapest with a carry-on included"]]
    cheapest_with_checked_bag: NotRequired[Annotated[int, "Index in flights of the cheapest with a checked bag included"]]
    fastest: NotRequired[Annotated[int, "Index in flights of the shortest in total hours"]]


class FlightsResult(TypedDict):
    currency: Currency
    count: Annotated[int, "Options in flights"]
    flights: Annotated[list[Flight], "Up to 3 options, fewer when limit is lower, one itinerary each at its lowest fare: the cheapest, then each that adds something (adds)"]
    others: Annotated[list[str], f"The cheapest other itineraries, as many as limit leaves after the options, one line each: {LINE}"]
    others_total: Annotated[int, "Itineraries outside flights, lines or not"]
    by_airline: NotRequired[Annotated[list[AirlineLowest], "Lowest fares per airline and stops over the whole result, before the filters but without avoid_airlines, cheapest airline first, up to 5"]]
    codeshares: NotRequired[Annotated[list[dict], "Up to 3 rows like flights', with a partner's flight the airlines asked for also sell, as many as limit leaves after the lines"]]
    codeshares_total: NotRequired[Annotated[int, "How many such rows the search found"]]
    note: NotRequired[Annotated[str, "Why some fares are missing"]]
    price_reference: NotRequired[Annotated[PriceReference, "The price reference of this search; missing when there is none"]]
    sellers: Annotated[Literal["all", "some"], SELLERS]
    all_sellers_in: Annotated[int | None, "Seconds until a search sees every seller again: 0 with sellers all; null when unknown, and note says why"]
    cost: Annotated[int, "Live seller searches this call spent, shared by every session on this machine"]


MetaReference = TypedDict("MetaReference", {
    "from": Annotated[str, "First day of the series, YYYY-MM-DD"],
    "to": Annotated[str, "Last day of the series"],
    "days": Annotated[int, "Days with an average"],
    "latest": Annotated[float, "Average fare of the last day"],
    "low": Annotated[float, "Lowest daily average"],
    "high": Annotated[float, "Highest daily average"],
})


class Budget(TypedDict):
    used_last_hour: Annotated[int, "Searches from this IP in the last hour"]
    streak_started_at: NotRequired[Annotated[str, "First search of this IP's running streak, YYYY-MM-DDTHH:MM:SSZ; missing with no streak"]]
    streak_seconds: Annotated[int, "Seconds since streak_started_at, 0 with no streak; past safe_streak_seconds the metasearch may block the IP for hours"]
    safe_streak_seconds: Annotated[int, "The streak after which another search needs the user's go-ahead"]
    shared: Annotated[bool, "False when the counts are this session's alone"]
    blocked_at: NotRequired[Annotated[str, "When the metasearch blocked this IP, YYYY-MM-DDTHH:MM:SSZ, while the block may still hold"]]
    warning: NotRequired[Annotated[str, "At safe_streak_seconds or with blocked_at: ask the user before another search"]]


class MetaFlightsResult(TypedDict):
    currency: Currency
    count: Annotated[int, "Rows in flights"]
    flights: Annotated[list[MetaFlight], "The cheapest of each distinct outbound first, then the rest by price; rows the summary points to come after the limit"]
    summary: Annotated[Summary, "What to compare without searching again"]
    price_reference: NotRequired[Annotated[MetaReference, "Daily average fare per adult of the last 90 days, from other users' searches: compare it with price / adults. Some economy round trips only"]]
    note: NotRequired[Annotated[str, "Some sellers had not answered"]]
    cost: Annotated[int, "Searches this call spent: 1, or 0 when the same search ran in the last 15 minutes"]
    budget: Annotated[Budget, "This IP's metasearch searches and their running streak"]


class MetaFailure(TypedDict):
    error: Annotated[errors.Error, "What failed after the search started"]
    cost: Annotated[int, "1: the search was spent before it failed"]
    budget: Annotated[Budget, "This IP's metasearch searches and their running streak"]


def _route(legs):
    """EZE-GRU-NRT, with an airport change shown as AEP/EZE where a leg leaves from another airport."""
    stops = [legs[0].origin]
    for leg, after in zip(legs, legs[1:] + [None]):
        stops.append(leg.destination + (f"/{after.origin}" if after and after.origin != leg.destination else ""))
    return "-".join(stops)


def _direction(itinerary, shared_with=frozenset()):
    legs = itinerary.legs
    operated = {fares.flight_code(leg): leg.operator for leg in legs
                if leg.operator and not leg.operator.lower().startswith(leg.airline_name.lower())}
    sold_as = {fares.flight_code(leg): " ".join(leg.sold_as[code] for code in sorted(shared_with & leg.sold_as.keys()))
               for leg in legs if leg.airline not in shared_with and shared_with & leg.sold_as.keys()}
    return {
        "route": _route(legs),
        "flights": " ".join(fares.flight_code(leg) for leg in legs),
        "depart": legs[0].departs.strftime("%Y-%m-%d %H:%M"),
        "arrive": legs[-1].arrives.strftime("%Y-%m-%d %H:%M"),
        "hours": round(itinerary.minutes / 60, 1),
        "layovers": [{"airport": x.airport, "minutes": x.minutes} | ({"overnight": True} if x.overnight else {})
                     | ({"change_of_airport": True} if x.change_of_airport else {}) for x in itinerary.layovers],
        "operated_by": operated or None,
    } | ({"sold_as": sold_as} if sold_as else {})


def _google_row(trip, query, currency, link, shared_with=frozenset()):
    outbound, back = trip if isinstance(trip, tuple) else (trip, None)
    fare = fares.priced(trip)
    names = [leg.airline_name for direction in (outbound, back) if direction for leg in direction.legs]
    row = {"price": fare.price, "airlines": ", ".join(dict.fromkeys(names)),
           "bags": {"carry_on": fare.carry_on, "checked": fare.checked}, "out": _direction(outbound, shared_with),
           "seller": None, "site": GOOGLE}
    if back and back.price is None and outbound.price is not None:
        row["price_estimated"] = True
    if fare.price_other_seller:
        row["price_other_seller"] = True
    if back:
        row["back"] = _direction(back, shared_with)
    if outbound.self_transfer or (back and back.self_transfer):
        row["self_transfer"] = True
    if link:
        row["link"] = links.short(booking_link([outbound, back] if back else [outbound], query.seat, query.adults,
                                               currency))
    return row


def _flight_rows(trips, query, currency, limit, shared_with=frozenset()):
    trips = fares.varied(sorted(trips, key=lambda f: fares.priced(f).price or float("inf")))[:limit]
    return [_google_row(trip, query, currency, True, shared_with) for trip in trips]


@tool()
def search_flights(
    origin: Airports,
    destination: Airports,
    date: Day,
    return_date: Annotated[str | None, "Return date YYYY-MM-DD; without it and without next_legs, one way"] = None,
    next_legs: Annotated[list[NextLeg] | None, "Multi-city, priced as one trip: the legs after the first, in order, up to 6 in all; one airport or city code per side, USD"] = None,
    max_stops: Stops = "ANY",
    airlines: Annotated[list[str] | None, "Only these airlines, IATA codes (AR, DM); partners' flights they also sell come apart in codeshares"] = None,
    departure_window: Annotated[str | None, "Hours the outbound may leave, for example 6-20, up to 20:59; the return is not filtered"] = None,
    return_window: Annotated[str | None, "Hours the return may leave, for example 18-23, up to 23:59; needs return_date"] = None,
    avoid_airlines: Annotated[list[str] | None, "Leave out every itinerary with a leg these airlines sell or fly, IATA codes"] = None,
    arrival_window: Annotated[str | None, "Hours the outbound may arrive, local, for example 6-14, up to 14:59"] = None,
    return_arrival_window: Annotated[str | None, "Hours the return may arrive, local; needs return_date"] = None,
    max_hours: Annotated[float | None, "Longest each direction may take, in hours"] = None,
    max_layover_hours: Annotated[float | None, "Longest any layover may take, in hours"] = None,
    single_ticket: Annotated[bool, "Leave out itineraries on separate tickets"] = False,
    adults: Annotated[int, Range(1, 9)] = 1,
    cabin: Literal["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"] = "ECONOMY",
    currency: CurrencyCode = "USD",
    limit: Annotated[int, Range(1, 20), "Flights in the reply: options, then lines in others, then codeshares; times do not count"] = 5,
) -> FlightsResult:
    """Flights on one date, or round trips with return_date, from every seller. limit counts flights: up to 3 options
    in flights, cheapest first, each after the first adding what the cheaper ones lack (adds), other times at that fare
    in times; then others, the cheapest of the rest, one line each (others_total: all; a higher limit lists more); then
    codeshares. price: for all adults, on a round trip for the pair (price_estimated: the outbound's;
    price_other_seller: maybe not the airline's, say so). null bags: not reported. self_transfer: separate tickets.
    AEP/EZE in route and change_of_airport: the next leg leaves from another airport. overnight: touches 00:00 to 05:00.
    operated_by: who flies a leg when not the seller. codeshares: a partner's flight the airlines also sell (number in
    sold_as), apart; codeshares_total counts all. A constraint goes in its parameter, never in a second search.
    price_reference: typical, low to high, in price's terms. No flights: an error that says why."""
    constraints = (avoid_airlines, arrival_window, return_arrival_window, max_hours, max_layover_hours, single_ticket)
    if next_legs:
        return _multi_city(origin, destination, date, return_date, next_legs, max_stops, airlines, departure_window,
                           return_window, adults, cabin, currency, limit, constraints)
    return _search(origin, destination, date, return_date, max_stops, airlines, departure_window, return_window, adults,
                   cabin, currency, limit, live=True, constraints=constraints)


@replies
def google_flights(origin, destination, date, return_date=None, max_stops="ANY", airlines=None, departure_window=None,
                   return_window=None, adults=1, cabin="ECONOMY", currency="USD", limit=5, avoid_airlines=None,
                   arrival_window=None, return_arrival_window=None, max_hours=None, max_layover_hours=None,
                   single_ticket=False):
    """search_flights on Google alone, spending no metasearch search, every row in flights up to limit: the audit
    checks Google's own data."""
    return _search(origin, destination, date, return_date, max_stops, airlines, departure_window, return_window,
                   adults, cabin, currency, limit, live=False,
                   constraints=(avoid_airlines, arrival_window, return_arrival_window, max_hours, max_layover_hours,
                                single_ticket))


def _search(origin, destination, date, return_date, max_stops, airlines, departure_window, return_window, adults, cabin,
            currency, limit, live, constraints=()):
    query = params.flight_search(origin, destination, date, return_date, max_stops, airlines, departure_window,
                                 return_window, adults, cabin, currency, *constraints)
    found = fares.flights(query, max_stops, cabin, live)
    if found.error:
        if found.cost:
            return errors.result(found.error) | {"cost": found.cost}
        raise found.error
    return _reply(found, query, query.currency, limit, every=not live, avoid=query.avoid)


def _multi_city(origin, destination, date, return_date, next_legs, max_stops, airlines, departure_window,
                return_window, adults, cabin, currency, limit, constraints=()):
    """A multi-city trip, which only the metasearch prices as one."""
    legs = _meta_legs(origin, destination, date, return_date, next_legs)
    codes, hours = params.airline_codes(airlines), params.departure_window(departure_window)
    limits = models.Search([], [], [], **params.constraints(*constraints)) if constraints else None
    if return_window:
        raise ValidationError("The return window needs a return date", "return_window")
    if limits and limits.return_arrive:
        raise ValidationError("The return arrival window needs a return date", "return_arrival_window")
    if params.parse_currency(currency) != "USD":
        raise ValidationError("A multi-city trip prices in USD", "currency")
    found = fares.multi_city(legs, adults, cabin, max_stops, codes, hours, limits)
    if found.error:
        if found.cost:
            return errors.result(found.error) | {"cost": found.cost}
        raise found.error
    return _reply(found, None, "USD", limit, avoid=limits.avoid if limits else frozenset())


def _reply(found, query, currency, limit, every=False, avoid=frozenset()):
    """The options, the other lines, the codeshares, notes and sellers of one search's fares. limit counts the flights
    in that order; an option's other times come apart. every: each row in flights up to limit, for the audit."""
    def full(fare):
        return _joined_row(fare, query, currency, True)
    room = CODESHARE_ROWS
    if every:
        rows = [full(f) for f in sorted(found.fares, key=lambda f: (f.price is None, f.price or 0))[:limit]]
        out = {"currency": currency, "count": len(rows), "flights": rows}
    else:
        picked, rest = fares.options(found.fares, min(fares.OPTIONS, limit))
        rows = []
        for fare, adds, times in picked:
            row = full(fare) | ({"adds": adds} if adds else {})
            rows.append(row | ({"times": [full(t) if ROWS else _time(full(t)) for t in times[:TIMES]],
                                "times_total": len(times)}
                               if times else {}))
        lines = rest[:limit - len(rows)]
        room = min(room, limit - len(rows) - len(lines))
        out = {"currency": currency, "count": len(rows), "flights": rows,
               "others": [full(f) if ROWS else _line(full(f)) for f in lines], "others_total": len(rest)}
    if found.matrix:
        out["by_airline"] = _by_airline(found.matrix, avoid)
    if found.shared:
        out["codeshares"] = _flight_rows(found.shared, query, currency, room, query.airlines)
        out["codeshares_total"] = len(found.shared)
    if found.notes:
        out["note"] = ". ".join(found.notes)
    if found.reference:
        out["price_reference"] = found.reference
    every = found.every
    return out | {"sellers": "all" if every else "some", "all_sellers_in": 0 if every else found.pause or None,
                  "cost": found.cost}


def _joined_row(fare, query, currency, link):
    if fare.offer is None:
        return _google_row(fare.trip, query, currency, link)
    return {"site": None} | _meta_row(fare.offer)


def _layovers(d):
    """A direction's layovers as they read in a line, or nothing without one."""
    stops = [f"{x['airport']} {x['minutes']} min" + " overnight" * bool(x.get("overnight"))
             + " airport change" * bool(x.get("change_of_airport")) for x in d["layovers"]]
    return f", layovers {', '.join(stops)}" if stops else ""


def _time(row):
    """Another time of an option as one line: each direction's times, flights, hours and layovers, then the link."""
    directions = [row["out"], *([row["back"]] if "back" in row else []), *row.get("more", [])]
    text = " ; ".join(f"{d['depart']} > {d['arrive']} {d['flights']} {d['hours']} h{_layovers(d)}" for d in directions)
    return text + (f" | {row['link']}" if "link" in row else "")


def _line(row):
    """One row as one line, in the order LINE gives."""
    def bags(n):
        return "?" if n is None else str(n)

    def direction(d):
        text = f"{d['route']} {d['flights']} {d['depart']} > {d['arrive']} {d['hours']} h"
        flown = [f"{flight} by {who}" for flight, who in (d.get("operated_by") or {}).items()]
        return text + _layovers(d) + (f", operated {', '.join(flown)}" if flown else "")
    price = "?" if row["price"] is None else f"{row['price']:.2f}"
    who = " ".join(x for x in (row.get("seller"), row.get("site")) if x) or "?"
    parts = [price, row["airlines"], who, f"bags {bags(row['bags']['carry_on'])}/{bags(row['bags']['checked'])}",
             " ; ".join(direction(d) for d in [row["out"], *([row["back"]] if "back" in row else []), *row.get("more", [])])]
    notes = [f"{name.replace('_', ' ')} {row[name]}" for name in ("bag_fee", "changes", "refunds") if name in row]
    notes += ["price estimated"] * bool(row.get("price_estimated")) + ["price maybe another seller's"] * bool(
        row.get("price_other_seller")) + ["separate tickets"] * bool(row.get("self_transfer"))
    return " | ".join(parts + ([", ".join(notes)] if notes else []) + ([row["link"]] if "link" in row else []))


@tool()
def cheapest_dates(
    origin: Airports,
    destination: Airports,
    start_date: Day,
    end_date: Day,
    trip_days: Annotated[int | None, Range(1), "Length of stay in days; without it the search is one way"] = None,
    adults: Annotated[int, Range(1, 9)] = 1,
    max_stops: Stops = "ANY",
    currency: CurrencyCode = "USD",
    limit: Annotated[int, Range(1, 60)] = 10,
    max_trip_days: Annotated[int | None, Range(1), "Longest stay: every stay from trip_days to it, 8 at most"] = None,
) -> DatesResult:
    """Lowest price per departure date, cheapest first, 93 dates at most: a sweep of every date, with its best dates
    searched live on every seller (seller, site and link: a live fare that beat the sweep). price: for all adults,
    for the round trip with trip_days. With max_trip_days, each date at its cheapest stay, return says which.
    missing_dates: a page failed, so they are unknown, not empty."""
    return _dates(origin, destination, start_date, end_date, trip_days, adults, max_stops, currency, limit, live=True,
                  max_trip_days=max_trip_days)


@replies
def google_dates(origin, destination, start_date, end_date, trip_days=None, adults=1, max_stops="ANY", currency="USD",
                 limit=10):
    """cheapest_dates on Google alone, spending no metasearch search: the audit checks Google's own data."""
    return _dates(origin, destination, start_date, end_date, trip_days, adults, max_stops, currency, limit, live=False)


def _and(items):
    """a, b and c."""
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


def _dates(origin, destination, start_date, end_date, trip_days, adults, max_stops, currency, limit, live,
           max_trip_days=None):
    query, days, stays = params.date_search(origin, destination, start_date, end_date, trip_days, adults, max_stops,
                                            currency, max_trip_days)
    found = fares.dates(query, days, stays, adults, max_stops, live)
    rows = {day: {"date": day, **({"return": back} if back else {}), "price": price} | (
        {"same_price_stays": found.ties[day]} if day in found.ties else {}) for day, back, price in found.sweep}
    for (day, back), offer in found.lowest.items():
        if offer.price < rows[day]["price"]:
            rows[day].pop("same_price_stays", None)
            rows[day] |= ({"return": back} if back else {}) | {
                "price": offer.price, "seller": offer.sellers[0][0], "site": offer.site} | (
                {"link": offer.link} if offer.link else {})
    rows = sorted(rows.values(), key=lambda r: r["price"])[:limit]
    out = {"currency": query.currency, "count": len(rows), "dates": rows}
    notes = []
    if found.missing:
        out["missing_dates"] = found.missing
    elif not rows and not found.note:
        notes.append("Every page loaded and none had fares for these dates")
    if found.verifying:
        notes.append(f"Google did not send results for {_and(found.verifying)}; searching those dates again usually "
                     "loads them")
    if found.partial:
        notes.append(f"Some stays failed to load on {found.partial} date{'s' * (found.partial > 1)}")
    if found.note:
        notes.append(found.note)
    if notes:
        out["note"] = ". ".join(notes)
    every = found.every
    return out | {"sellers": "all" if every else "some", "all_sellers_in": 0 if every else found.pause or None,
                  "cost": found.cost}


@replies
def meta_flights(
    origin: Code,
    destination: Code,
    date: Day,
    return_date: Annotated[str | None, "Return date YYYY-MM-DD; without it and without next_legs, one way"] = None,
    next_legs: Annotated[list[NextLeg] | None, "Multi-city: the legs after the first, in order, up to 6 in all"] = None,
    max_stops: Stops = "ANY",
    airlines: Annotated[list[str] | None, "Only itineraries flown by these airlines, IATA codes"] = None,
    departure_window: Annotated[str | None, "Hours the first leg may leave, for example 6-20"] = None,
    return_window: Annotated[str | None, "Hours the return may leave, for example 18-23; needs return_date"] = None,
    adults: Annotated[int, Range(1, 9)] = 1,
    cabin: Literal["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"] = "ECONOMY",
    currency: Literal["USD"] = "USD",
    limit: Annotated[int, Range(1, 20)] = 5,
) -> MetaFlightsResult | MetaFailure:
    """Live fares of every seller (agencies and airlines) for one trip: one way, round trip, or multi-city with
    next_legs. price: total for all adults at the cheapest seller, whose site the link books (it may show
    the price per person). bags 1 included, 0 not, null unknown; bag_fee, changes, refunds: included or
    the fee, missing when unknown. self_transfer: separate tickets. summary: lowest per airline and stops, and the
    index in flights of the cheapest nonstop, single ticket, with carry-on, with checked bag, and the fastest.
    price_reference, some economy round trips: 90-day daily average per adult. Filters apply to the whole result:
    never search again to filter or sort. metasearch_blocked: go on with search_flights. An error after a new
    search started carries cost and budget too."""
    legs = _meta_legs(origin, destination, date, return_date, next_legs)
    codes = params.airline_codes(airlines)
    hours, back_hours = params.departure_window(departure_window), params.departure_window(return_window, "return_window")
    if back_hours and not return_date:
        raise ValidationError("The return window needs a return date", "return_window")
    try:
        result, cost = metasearch.search(legs, adults, cabin, round_trip=bool(return_date))
        out = _meta_answer(result, cost, legs, (max_stops, codes, hours, back_hours), cabin, currency, limit)
    except Exception as e:  # noqa: BLE001 - a spent search must reach the budget whatever failed after it
        if not metasearch.spent():
            raise
        return errors.result(e) | {"cost": 1, "budget": metasearch.budget()}
    return out | {"cost": cost, "budget": metasearch.budget()}


def _meta_answer(result, cost, legs, filters, cabin, currency, limit):
    """The reply for one search's result, or NoFlights or FilteredOut."""
    max_stops, codes, hours, back_hours = filters
    if not result["offers"]:
        raise search.NoFlights(f"The metasearch has no flights for {metasearch.key(legs)} ({cost} search spent)", "date",
                               "It sometimes answers empty for a few minutes: if search_flights finds flights, say "
                               "the metasearch had none now; retrying spends 1 more search")
    filters = {"max_stops": max_stops != "ANY", "airlines": bool(codes), "departure_window": bool(hours),
               "return_window": bool(back_hours)}
    kept = [o for o in result["offers"] if fares.keeps(o, max_stops, codes, hours, back_hours)]
    if not kept:
        named = [name for name, on in filters.items() if on]
        raise search.FilteredOut(f"The metasearch has {len(result['offers'])} itineraries, but {', '.join(named)} leave "
                                 "none", named[0] if len(named) == 1 else None,
                                 "Relax them: the same search again within 15 minutes costs nothing")
    rows, summary = _meta_rows(kept, limit)
    out = {"currency": currency, "count": len(rows), "flights": rows,
           "summary": {"by_airline": _by_airline(result["matrix"]), **summary}}
    if not result["complete"]:
        out["note"] = "Some sellers had not answered after 30 s"
    if cabin == "ECONOMY" and (reference := _meta_reference(result["history"])):
        out["price_reference"] = reference
    return out


def _meta_legs(origin, destination, date, return_date, next_legs):
    """(origin, destination, YYYY-MM-DD) per leg, each checked as search_flights checks its dates."""
    if return_date and next_legs:
        raise ValidationError("A trip takes return_date or next_legs, not both", "next_legs")
    if next_legs and len(next_legs) + 1 > MAX_LEGS:
        raise ValidationError(f"A multi-city trip takes up to {MAX_LEGS} legs", "next_legs")
    first = (metasearch.code(origin, "origin"), metasearch.code(destination, "destination"))
    pairs = [(first, date, "date")]
    if return_date:
        pairs.append(((first[1], first[0]), return_date, "return_date"))
    for leg in next_legs or []:
        pairs.append(((metasearch.code(leg["origin"], "next_legs"), metasearch.code(leg["destination"], "next_legs")),
                      leg["date"], "next_legs"))
    for (o, d), _, param in pairs:
        _different_cities(o, d, "destination" if param in ("date", "return_date") else param)
    legs = [(o, d, params._segment_date(day, [o], [d], param)) for (o, d), day, param in pairs]
    for (_, _, before), (_, _, after), (_, _, param) in zip(legs, legs[1:], pairs[1:]):
        if after < before:
            raise ValidationError(f"The leg on {after} comes before the one on {before}", param)
    return legs


def _different_cities(origin, destination, param):
    if metasearch.same_place(origin, destination):
        raise ValidationError(f"{origin} and {destination} are in the same city", param)


def _meta_rows(offers, limit):
    chosen, summary = fares.chosen(offers, limit)
    return [_meta_row(o) for o in chosen], summary


def _meta_row(offer):
    first, *rest = offer.directions
    names = [leg.airline_name for d in offer.directions for leg in d.legs]
    row = {"price": offer.price, "airlines": ", ".join(dict.fromkeys(names)),
           "bags": {"carry_on": offer.carry_on, "checked": offer.checked}, "out": _direction(first),
           "seller": offer.sellers[0][0]}
    row |= {name: fee for name, fee in (("bag_fee", offer.bag_fee), ("changes", offer.changes),
                                        ("refunds", offer.refunds)) if fee is not None}
    if rest:
        row["back"] = _direction(rest[0])
    if rest[1:]:
        row["more"] = [_direction(d) for d in rest[1:]]
    if any(d.self_transfer for d in offer.directions):
        row["self_transfer"] = True
    if offer.link:
        row["link"], row["site"] = offer.link, offer.site
    return row


def _by_airline(matrix, avoid=frozenset()):
    """The metasearch's own table: per airline, the lowest fare and the lowest with 0, 1 and 2 or more stops; an
    avoided airline stays out, so it is never offered."""
    rows = []
    for entry in matrix:
        if not isinstance(entry, dict) or not isinstance(entry.get("lowestprice"), int | float) or entry.get("id") in avoid:
            continue
        stops = [(s or {}).get("price") if isinstance(s, dict) else None for s in (entry.get("stops") or [])]
        two_plus = [p for p in stops[2:] if isinstance(p, int | float)]
        row = {"airline": metasearch.text(entry.get("name") or entry.get("id")), "lowest": round(entry["lowestprice"], 2)}
        for name, price in (("nonstop", stops[0] if stops else None), ("one_stop", stops[1] if len(stops) > 1 else None),
                            ("two_plus_stops", min(two_plus) if two_plus else None)):
            if isinstance(price, int | float):
                row[name] = round(price, 2)
        rows.append(row)
    return sorted(rows, key=lambda r: r["lowest"])[:SUMMARY_AIRLINES]


def _meta_reference(days):
    """The summary of a round trip's 90-day history, or None when the search brought none."""
    if not days:
        return None
    prices = [p for _, p in days]
    return {"from": days[0][0], "to": days[-1][0], "days": len(days), "latest": prices[-1], "low": min(prices),
            "high": max(prices)}


@tool()
def find_airports(
    query: Annotated[str, "IATA or ICAO code, city (also in Spanish: Londres), airport name, region (Florida, Bali) or "
                          "country"],
    limit: Annotated[int, Range(1, 20)] = 5,
) -> AirportsResult:
    """Airports by IATA or ICAO code, city (Spanish names too: Londres), airport name, region or country, best match
    first: a city, country or airport name before a region, and the busiest airports first. A city with several
    airports, by name or by IATA city code (BUE, LON), lists all of them first. total counts every match: a higher
    limit lists more, up to 20, and past that a narrower query (a city rather than its region) finds the rest. The
    flight tools take those airport codes, never a city code."""
    found, total = airports.search(query, limit)
    return {"airports": found, "total": total}


if __name__ == "__main__":
    serve(INSTRUCTIONS)
