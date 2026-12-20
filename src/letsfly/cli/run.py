"""The flights terminal: each command asks the search layer as the MCP does and prints the reply as text or JSON."""
import functools
import json
import sys
from datetime import date, timedelta
from typing import Annotated, Literal

from letsfly import errors, models, search, tools
from letsfly.cli import args as cli_args, audit, progress, shared, text
from letsfly.mcp.protocol import Range, replies
from letsfly.tools import Code, Day, MetaFailure, MetaFlightsResult, NextLeg, Stops



def main():
    if shared.ON:
        shared.enter()
    args = vars(cli_args.parse(sys.argv[1:]))
    if args["command"] == "audit":
        return audit.main(args["only"])
    command, as_json = args.pop("command"), args.pop("json")
    return _run(command, args, as_json)


@replies
def search_flights(origin, destination, date, return_date=None, *, rows=False, **kwargs):
    """search_flights as the terminal runs it, its progress line drawn; rows: what it prints lined up in columns."""
    request = search.FlightRequest(origin=origin, destination=destination, date=date, return_date=return_date, **kwargs)
    return tools.flights(search.flights(request, progress.step), request.limit, rows=rows)


@replies
def cheapest_dates(**kwargs):
    request = search.DateRequest(**kwargs)
    return tools.dates(search.dates(request, progress.step), request.limit)


@replies
def find_airports(query, limit):
    return tools.airports(*search.airports(query, limit))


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
    request = search.FlightRequest(origin=origin, destination=destination, date=date, return_date=return_date,
                                   next_legs=next_legs, max_stops=max_stops, airlines=airlines,
                                   departure_window=departure_window, return_window=return_window,
                                   adults=adults, cabin=cabin, currency=currency, limit=limit)
    return tools.metasearch_flights(search.metasearch_only(request), currency, limit)


def _run(command, args, as_json):
    show = 0
    if command == "search":
        show = args["limit"] or 0
        if not as_json:
            args["limit"] = _lines(show)
        elif args["limit"] is None:
            del args["limit"]
        else:
            args["limit"] = max(args["limit"], 1)
    if command == "dates":
        args["trip_days"], args["max_trip_days"] = args.pop("stay") or (None, None)
        args["start_date"], args["end_date"] = _months(args["start_date"]) or (args["start_date"], args["end_date"])
        details = args.pop("details")
        if details:
            return _detailed(args, details, as_json)
    out = {"search": functools.partial(search_flights, rows=not as_json), "dates": cheapest_dates,
           "airports": find_airports, "meta": meta_flights}[command](**args)
    progress.done()
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        text.show(command, out, args, show)
    return errors.exit_code(out)


def _lines(show):
    """The limit that gives the options and show lines of others: one line more than shown gives the price the line
    about the rest quotes."""
    return search.OPTIONS + max(show, 1)


def _detailed(args, count, as_json):
    """The sweep, then a search of each of its count cheapest dates, one after another."""
    route = args["origin"], args["destination"]
    sweep = cheapest_dates(**args)
    dates = sweep.get("dates", [])
    rows = dates[:count]
    replies = [search_flights(*route, row["date"], row.get("return"), rows=not as_json,
                              **({} if as_json else {"limit": _lines(0)})) for row in rows]
    progress.done()
    codes = [errors.exit_code(reply) for reply in replies]
    # One date that answered is an answer, as a search is with one source down
    code = errors.exit_code(sweep) or (codes[0] if codes and all(codes) else 0)
    if as_json:
        if rows:
            sweep = sweep | {"dates": [row | {"search": reply} for row, reply in zip(rows, replies)] + dates[count:]}
        print(json.dumps(sweep, ensure_ascii=False, indent=1))
        return code
    text.show("dates", sweep, args)
    for row, reply, failed in zip(rows, replies, codes):
        days = [row[end] for end in ("date", "return") if end in row]
        when = " → ".join(map(text.day_label, days))
        if failed:
            text.complain(reply["error"], f"{when}: ")
        elif "error" in reply:
            print("", f"{when}: {text.reply_lines('search', reply, args)[0]}", sep="\n")
        else:
            print("", *text.reply_lines("search", reply, args, more=f"flights search {' '.join([*route, *days])} --limit 5"), sep="\n")
    return code


def _months(text):
    """mar or mar-apr as its first and last day, YYYY-MM-DD, each month the next one to come: the current one starts
    today, and a range past December ends in the next year. None when text is not months."""
    named = cli_args.months(text)
    if not named:
        return None
    first, last = named
    today = models.today()
    start = date(today.year + (first < today.month), first, 1)
    end_year = start.year + (last < first)
    end = date(end_year + (last == 12), last % 12 + 1, 1) - timedelta(days=1)
    return max(start, today).isoformat(), end.isoformat()


if __name__ == "__main__":
    sys.exit(main())
