"""The shape of every answer the MCP server and the terminal give: schemas, rows, lines and short links. Nothing here
may print: stdout belongs to the protocol."""
from typing import Annotated, Literal, NotRequired, TypedDict

from letsfly import errors, links, search
from letsfly.mcp.protocol import Range
from letsfly.sources import google, metasearch

Airports = Annotated[str, "IATA code, or several separated by commas (EZE,AEP)"]
Day = Annotated[str, "Date YYYY-MM-DD, up to 329 days ahead"]
Stops = Literal["ANY", "NON_STOP", "ONE_STOP", "TWO_PLUS_STOPS"]
Currency = Annotated[str, "Currency of every price"]
CurrencyCode = Annotated[str, f"ISO 4217 code of every price; Google Flights prices in these {len(search.CURRENCIES)}: "
                              f"{' '.join(sorted(search.CURRENCIES))}"]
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
    operated = {search.flight_code(leg): leg.operator for leg in legs
                if leg.operator and not leg.operator.lower().startswith(leg.airline_name.lower())}
    sold_as = {search.flight_code(leg): " ".join(leg.sold_as[code] for code in sorted(shared_with & leg.sold_as.keys()))
               for leg in legs if leg.airline not in shared_with and shared_with & leg.sold_as.keys()}
    return {
        "route": _route(legs),
        "flights": " ".join(search.flight_code(leg) for leg in legs),
        "depart": legs[0].departs.strftime("%Y-%m-%d %H:%M"),
        "arrive": legs[-1].arrives.strftime("%Y-%m-%d %H:%M"),
        "hours": round(itinerary.minutes / 60, 1),
        "layovers": [{"airport": x.airport, "minutes": x.minutes} | ({"overnight": True} if x.overnight else {})
                     | ({"change_of_airport": True} if x.change_of_airport else {}) for x in itinerary.layovers],
        "operated_by": operated or None,
    } | ({"sold_as": sold_as} if sold_as else {})


def _google_row(trip, query, currency, link, shared_with=frozenset()):
    outbound, back = trip if isinstance(trip, tuple) else (trip, None)
    fare = search.priced(trip)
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
        itineraries = [outbound, back] if back else [outbound]
        row["link"] = links.short(google.booking_link(itineraries, query.seat, query.adults, currency))
    return row


def _flight_rows(trips, query, currency, limit, shared_with=frozenset()):
    trips = search.varied(sorted(trips, key=lambda f: search.priced(f).price or float("inf")))[:limit]
    return [_google_row(trip, query, currency, True, shared_with) for trip in trips]


def flights(found, limit, rows=False, every=False):
    """The reply for one search's fares: the options, the other lines, the codeshares, notes and sellers. limit counts
    the flights in that order; an option's other times come apart. rows: other times and lines as rows, which the
    terminal lines up in columns; the agent's reply keeps one line each. every: each row in flights up to limit, for
    the audit. A failure that left no fare raises, or comes back as an error with its cost when a search was spent."""
    if found.error:
        if found.cost:
            return errors.result(found.error) | {"cost": found.cost}
        raise found.error
    query, currency, avoid = found.query, found.currency, found.avoid

    def full(fare):
        return _joined_row(fare, query, currency, True)
    room = CODESHARE_ROWS
    if every:
        picked = [full(f) for f in sorted(found.fares, key=lambda f: (f.price is None, f.price or 0))[:limit]]
        out = {"currency": currency, "count": len(picked), "flights": picked}
    else:
        picked, rest = search.options(found.fares, min(search.OPTIONS, limit))
        options = []
        for fare, adds, times in picked:
            row = full(fare) | ({"adds": adds} if adds else {})
            options.append(row | ({"times": [full(t) if rows else _time(full(t)) for t in times[:TIMES]],
                                   "times_total": len(times)}
                                  if times else {}))
        lines = rest[:limit - len(options)]
        room = min(room, limit - len(options) - len(lines))
        out = {"currency": currency, "count": len(options), "flights": options,
               "others": [full(f) if rows else _line(full(f)) for f in lines], "others_total": len(rest)}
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


def _and(items):
    """a, b and c."""
    return " and ".join([", ".join(items[:-1]), items[-1]] if len(items) > 1 else items)


def dates(found, limit):
    """The reply for one sweep: the cheapest dates up to limit, the dates it could not read, notes and sellers."""
    rows = []
    for day, back, price, ties, offer in found.winners[:limit]:
        row = {"date": day, **({"return": back} if back else {}), "price": price}
        row |= {"same_price_stays": ties} if ties else {}
        if offer:
            link, site = _seller_link(offer)
            row |= {"seller": offer.sellers[0][0], "site": site} | ({"link": link} if link else {})
        rows.append(row)
    out = {"currency": found.currency, "count": len(rows), "dates": rows}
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


def metasearch_flights(found, currency, limit):
    """The reply for one trip on the metasearch alone, with the cost and the budget even when it failed after a search
    was spent."""
    if found.error:
        return errors.result(found.error) | {"cost": 1, "budget": found.budget}
    try:
        rows, summary = _meta_rows(found.offers, limit)
        out = {"currency": currency, "count": len(rows), "flights": rows,
               "summary": {"by_airline": _by_airline(found.matrix), **summary}}
        if not found.complete:
            out["note"] = "Some sellers had not answered after 30 s"
        if found.cabin == "ECONOMY" and (reference := _meta_reference(found.history)):
            out["price_reference"] = reference
    except Exception as e:  # noqa: BLE001 - a spent search must reach the budget whatever failed after it
        if not found.cost:
            raise
        return errors.result(e) | {"cost": 1, "budget": found.budget}
    return out | {"cost": found.cost, "budget": found.budget}


def _meta_rows(offers, limit):
    chosen, summary = search.chosen(offers, limit)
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
    link, site = _seller_link(offer)
    if link:
        row["link"], row["site"] = link, site
    return row


def _seller_link(offer):
    """The short link to the seller's page and its site, or (None, None) when the url is not a plain https link."""
    if not offer.link or not links.valid(links.key(offer.link), offer.link):
        return None, None
    return links.short(offer.link), offer.site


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


def airports(found, total):
    """The reply for an airport search."""
    return {"airports": found, "total": total}
