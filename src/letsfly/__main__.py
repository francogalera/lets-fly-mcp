"""The flights terminal: the same searches as the MCP, as text or JSON."""
import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta

from letsfly import audit, models, tools


def main():
    cli = argparse.ArgumentParser(prog="flights", description="Searches flights on Google Flights and a metasearch.")
    sub = cli.add_subparsers(dest="command", required=True)
    f = sub.add_parser("search", help="flights on one date, with an optional return, or on the cheapest dates of months")
    f.add_argument("origin"), f.add_argument("destination")
    f.add_argument("date", help="YYYY-MM-DD, or months: mar, or mar-apr, each the next one to come")
    f.add_argument("return_date", nargs="?")
    f.add_argument("--limit", type=int, metavar="N", help="also show the next N cheapest flights; with --json, the "
                                                         "lines in others, 3 by default")
    f.add_argument("--stay", type=_stay, metavar="DAYS", help="with months: round trips of DAYS, 14 or 14-21")
    f.add_argument("--dates", type=_count, metavar="N", help="with months: how many of the cheapest dates to search, 3 "
                                                              "by default")
    d = sub.add_parser("dates", help="lowest price per departure date in a range")
    d.add_argument("origin"), d.add_argument("destination"), d.add_argument("start_date"), d.add_argument("end_date")
    d.add_argument("--stay", type=_stay, metavar="DAYS",
                   help="round trips of DAYS, 14 or 14-21; without it, one way")
    d.add_argument("--limit", type=int, default=10)
    a = sub.add_parser("airports", help="finds airports by code or name")
    a.add_argument("query")
    m = sub.add_parser("meta", help="development: the metasearch alone for one trip (spends 1 search)")
    m.add_argument("origin"), m.add_argument("destination"), m.add_argument("date")
    m.add_argument("return_date", nargs="?")
    m.add_argument("--limit", type=int, default=5)
    u = sub.add_parser("audit", help="live checks of the data against Google: pair prices, dates, a burst, the filters")
    u.add_argument("only", nargs="?", choices=["filters"], help="only whether Google honors the filters")
    for p in (f, d, a, m):
        p.add_argument("--json", action="store_true", help="the reply exactly as the agent gets it")
    args = vars(cli.parse_args())
    if args["command"] == "audit":
        return audit.main(args["only"])
    command, as_json = args.pop("command"), args.pop("json")
    before, tools.ROWS = tools.ROWS, not as_json
    try:
        return _run(f, command, args, as_json)
    finally:
        tools.ROWS = before


def _run(f, command, args, as_json):
    show = 0
    if command == "search":
        # One more row than shown gives the price the line about the rest quotes
        show = args["limit"] or 0
        args["limit"] = 3 if as_json and args["limit"] is None else max(show, 1)
    if command == "search":
        months, stay, count = _months(args["date"]), args.pop("stay"), args.pop("dates")
        if months and args["return_date"]:
            f.error("months take no RETURN: --stay sets the length of the trip")
        if months:
            return _by_months(args, months, stay or (None, None), count or 3, as_json, show)
        if stay or count:
            f.error("--stay and --dates go with months, for example: mar-apr --stay 14")
    if command == "dates":
        args["trip_days"], args["max_trip_days"] = args.pop("stay") or (None, None)
    out = {"search": tools.search_flights, "dates": tools.cheapest_dates, "airports": tools.find_airports,
           "meta": tools.meta_flights}[command](**args)
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    print("\n".join(_text(command, out, args, show=show)))


def _by_months(args, months, stay, count, as_json, show):
    """The sweep of the months, then a search of each of its count cheapest dates, one after another."""
    origin, destination = args["origin"], args["destination"]
    sweep = tools.cheapest_dates(origin, destination, *months, trip_days=stay[0], max_trip_days=stay[1], limit=count)
    rows = sweep.get("dates", [])
    replies = [tools.search_flights(origin, destination, row["date"], row.get("return"), limit=args["limit"])
               for row in rows]
    if as_json:
        print(json.dumps({"dates": sweep, "searches": replies}, ensure_ascii=False, indent=1))
        return
    if not rows:
        print("\n".join(_text("dates", sweep, args)))
        return
    widths = _widths([line for reply in replies if "flights" in reply for _, items in _blocks(reply, show)
                      for line in items if isinstance(line, list)])
    lines = []
    for row, reply in zip(rows, replies):
        lines += [_day(row["date"]) + (f" → {_day(row['return'])}" if row.get("return") else ""), "",
                  *_text("search", reply, args, widths, show), ""]
    print("\n".join(lines + list(_notes(sweep))).rstrip())


def _text(command, out, args, widths=None, show=0):
    """The lines a reply prints: one line when it found nothing, an error as JSON, else its rows and footer."""
    if out.get("error", {}).get("type") in NOTHING:
        return [". ".join(filter(None, (out["error"]["message"], out["error"].get("hint"))))]
    if "error" in out:
        return [json.dumps(out, ensure_ascii=False, indent=1)]
    if command == "airports" and not out["airports"]:
        return [f"No airport matches '{args['query']}'"]
    if command == "dates" and not out["dates"]:
        # Its note tells the agent which tool to try next, which a terminal user has no use for
        return ["No fares found for these dates"] + [line for line in _notes(out) if line.startswith("Unknown")]
    lines = list(_flights(out, widths, show) if command in ("search", "meta") else TEXT[command](out))
    if command in ("search", "meta"):
        lines.append(f"{out['count']} option{'s' * (out['count'] != 1)} · {out['currency']} for 1 adult")
    elif command == "dates" and out["dates"]:
        lines.append(f"{out['count']} date{'s' * (out['count'] != 1)} · {out['currency']} for 1 adult")
    lines += _notes(out)
    if "budget" in out:
        budget = out["budget"]
        whose = "" if budget["shared"] else " (this session only: the proxy could not count the others)"
        lines.append(f"Cost: {out['cost']} search; streak of {budget['streak_seconds']} s, of a safe "
                     f"{budget['safe_streak_seconds']} s{whose}")
        if budget.get("warning"):
            print(f"Warning: {budget['warning']}", file=sys.stderr)
    return lines


def _notes(out):
    if out.get("missing_dates"):
        yield f"Unknown, their page failed to load: {', '.join(out['missing_dates'])}"
    if out.get("note"):
        yield out["note"]
    elif out.get("sellers") == "some":
        back = f": every seller is back in {out['all_sellers_in']} s" if out.get("all_sellers_in") else ""
        yield f"Some sellers only, so a cheaper fare may be missing{back}"


NOTHING = ("no_flights", "no_return_flights", "no_round_trip_fare", "filtered_out")
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
GOOGLE = "Google Flights (the link lists where to buy)"
BAGS = {0: "no", 1: "yes", None: "not reported"}


def _flights(out, widths=None, show=0):
    """Each option as a numbered block whose legs, and those of its other times, line up in columns; then the next
    show cheapest itineraries the same way under a title, and one line about the rest."""
    blocks = _blocks(out, show)
    widths = widths or _widths([line for _, items in blocks for line in items if isinstance(line, list)])
    for n, (row, items) in enumerate(blocks, 1):
        if n == out["count"] + 1:
            yield "More flights, cheapest first:"
        yield f"{n}  " + "  ·  ".join(_heading(row, out["currency"]))
        yield from (f"   {_pad(line, widths) if isinstance(line, list) else line}" for line in items)
        yield ""
    rest = out.get("others_total", 0) - (len(blocks) - out["count"])
    if rest > 0:
        more = f"{rest} more flight{'s' * (rest > 1)}"
        cheapest = out["others"][0].get("price") if not show and out.get("others") else None
        if show:
            yield f"{more}: a higher --limit shows them"
        else:
            price = f" from {out['currency']} {cheapest:.0f}" if cheapest is not None else ""
            yield f"{more}{price}: --limit 5 shows {'them' if rest > 1 else 'it'}"


def _blocks(out, show):
    rows = out["flights"] + [row for row in out.get("others", [])[:show] if isinstance(row, dict)]
    return [(row, _items(row)) for row in rows]


def _items(row):
    """An option's lines below its heading: a leg is a list of columns ending in its link, the rest plain text. Another
    time shows only the directions it does not share with the option."""
    items = [_leg(label, leg) + [""] for label, leg in _directions(row)]
    if row.get("link"):
        items.append(row["link"])
    times = row.get("times", [])
    if times:
        items.append("also at this fare:")
    for time in times:
        if isinstance(time, str):
            items.append(time)
            continue
        legs = [(label, leg) for (label, leg), (_, mine) in zip(_directions(time), _directions(row))
                if (leg["flights"], leg["depart"]) != (mine["flights"], mine["depart"])] or _directions(time)
        items += [_leg(label, leg) + [time.get("link", "") if leg is legs[-1][1] else ""] for label, leg in legs]
    if row.get("times_total", 0) > len(times):
        items.append(f"and {row['times_total'] - len(times)} more times at this fare")
    return items


def _heading(row, currency):
    price = f"{currency} {row['price']:.0f}" if row["price"] is not None else "price unknown"
    if row.get("seller"):
        seller = f"{row['seller']} ({row['site']})" if row.get("site") else row["seller"]
    else:
        seller = GOOGLE
    bags = row["bags"]
    if bags["carry_on"] is None and bags["checked"] is None:
        held = "bags not reported"
    else:
        held = f"carry-on {BAGS.get(bags['carry_on'], bags['carry_on'])}, checked {BAGS.get(bags['checked'], bags['checked'])}"
    notes = ["separate tickets"] * bool(row.get("self_transfer")) + ["outbound price only"] * bool(
        row.get("price_estimated")) + ["price maybe another seller's"] * bool(row.get("price_other_seller"))
    if row.get("adds"):
        notes.append("adds " + ", ".join(name.replace("carry_on", "carry-on").replace("_", " ") for name in row["adds"]))
    return [f"{price}  {row['airlines']}", seller, held, *notes]


def _directions(row):
    legs = [row["out"]] + ([row["back"]] if row.get("back") else []) + row.get("more", [])
    return [(("Out ", "Back")[i] if i < 2 else f"Leg {i + 1}", leg) for i, leg in enumerate(legs)]


def _leg(label, leg):
    """One direction as its columns: label, day, times and ends, duration, stops, flights."""
    depart, arrive = (datetime.strptime(leg[end], "%Y-%m-%d %H:%M") for end in ("depart", "arrive"))
    stops = leg["route"].split("-")
    later = (arrive.date() - depart.date()).days
    # hours comes rounded to a tenth, so the minutes here can be up to 3 off
    minutes = round(leg["hours"] * 60)
    where = [f"{stop} {x['minutes'] // 60}h{x['minutes'] % 60:02d}" + " overnight" * bool(x.get("overnight"))
             + " airport change" * bool(x.get("change_of_airport"))
             for stop, x in zip(stops[1:-1], leg["layovers"])]
    return [label, _day(leg["depart"][:10]),
            f"{depart:%H:%M} {stops[0]} → {arrive:%H:%M} {stops[-1]}" + (f" {later:+d}" if later else ""),
            f"{minutes // 60}h{minutes % 60:02d}",
            (f"{len(where)} stop{'s' * (len(where) > 1)}: " + ", ".join(where)) if where else "nonstop", leg["flights"]]


def _day(text):
    """YYYY-MM-DD as Tue 02 Mar, the same in any locale."""
    day = datetime.strptime(text, "%Y-%m-%d")
    return f"{DAYS[day.weekday()]} {day.day:02d} {MONTHS[day.month - 1]}"


def _widths(lines):
    return [max(map(len, column)) for column in zip(*lines)] if lines else []


def _pad(line, widths):
    return "  ".join([c.ljust(w) for c, w in zip(line[:-1], widths)] + line[-1:]).rstrip()


def _columns(lines, widths=None):
    """Each line's columns padded to widths, by default the widest of all lines; the last one left as is."""
    widths = widths or _widths(lines)
    return iter("  ".join([c.ljust(w) for c, w in zip(line[:-1], widths)] + line[-1:]) for line in lines)


def _dates(out):
    """One numbered row per date, in columns; a date the live search confirmed names its seller and link."""
    rows = []
    for n, row in enumerate(out["dates"], 1):
        when = _day(row["date"]) + (f" → {_day(row['return'])}" if row.get("return") else "")
        if row.get("seller"):
            last = f"{row['seller']} ({row['site']})" if row.get("site") else row["seller"]
            last += f"  {row['link']}" if row.get("link") else ""
        elif row.get("same_price_stays"):
            last = f"same price at {', '.join(map(str, row['same_price_stays']))} days"
        else:
            last = ""
        rows.append([str(n), when, f"{out['currency']} {row['price']:.0f}", last])
    yield from (line.rstrip() for line in _columns(rows))
    yield ""


def _count(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"'{text}' is not a number of dates: 1 or more")
    return int(text)


def _months(text):
    """mar or mar-apr as its first and last day, YYYY-MM-DD, each month the next one to come: the current one starts
    today, and a range past December ends in the next year. None when text is not months."""
    found = re.fullmatch(r"([a-z]{3})(?:-([a-z]{3}))?", text.lower())
    names = [m.lower() for m in MONTHS]
    if not found or any(m and m not in names for m in found.groups()):
        return None
    today = models.today()
    first, last = (names.index(m) + 1 for m in (found[1], found[2] or found[1]))
    start = date(today.year + (first < today.month), first, 1)
    end_year = start.year + (last < first)
    end = date(end_year + (last == 12), last % 12 + 1, 1) - timedelta(days=1)
    return max(start, today).isoformat(), end.isoformat()


def _stay(text):
    """--stay 14 or 14-21 as (trip_days, max_trip_days)."""
    found = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", text)
    if not found or (found[2] and int(found[2]) < int(found[1])):
        raise argparse.ArgumentTypeError(f"'{text}' is not a stay: days, for example 14 or 14-21")
    return int(found[1]), int(found[2]) if found[2] else None


def _airports(out):
    for a in out["airports"]:
        yield f"{a['code']}  {a['name']}"


TEXT = {"search": _flights, "dates": _dates, "airports": _airports, "meta": _flights}

if __name__ == "__main__":
    main()
