"""The MCP server: the three tools as the agent sees them, their parameters, descriptions and the shape of each
answer, and the protocol over stdio. Each tool asks the search layer and hands the result to tools.py. Nothing here
may print: stdout belongs to the protocol."""
from typing import Annotated, Literal

from letsfly import search, tools
from letsfly.mcp.protocol import Range, serve, tool
from letsfly.tools import Airports, AirportsResult, CurrencyCode, DatesResult, Day, FlightsResult, NextLeg, Stops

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
    request = search.FlightRequest(
        origin=origin, destination=destination, date=date, return_date=return_date, next_legs=next_legs,
        max_stops=max_stops, airlines=airlines, departure_window=departure_window, return_window=return_window,
        avoid_airlines=avoid_airlines, arrival_window=arrival_window, return_arrival_window=return_arrival_window,
        max_hours=max_hours, max_layover_hours=max_layover_hours, single_ticket=single_ticket, adults=adults,
        cabin=cabin, currency=currency, limit=limit)
    return tools.flights(search.flights(request), request.limit)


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
    request = search.DateRequest(origin=origin, destination=destination, start_date=start_date, end_date=end_date,
                                 trip_days=trip_days, adults=adults, max_stops=max_stops, currency=currency, limit=limit,
                                 max_trip_days=max_trip_days)
    return tools.dates(search.dates(request), limit)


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
    return tools.airports(*search.airports(query, limit))


if __name__ == "__main__":
    serve(INSTRUCTIONS)
