"""The flights terminal: the same searches as the MCP, as text or JSON."""
import json
import re
import sys
from datetime import date, datetime, timedelta

from letsfly import audit, cli, errors, models, progress, shared, tools


def main():
    if shared.ON:
        shared.enter()
    args = vars(cli.parse(sys.argv[1:]))
    if args["command"] == "audit":
        return audit.main(args["only"])
    command, as_json = args.pop("command"), args.pop("json")
    before, tools.ROWS = tools.ROWS, not as_json
    try:
        return _run(command, args, as_json)
    finally:
        tools.ROWS = before


def _run(command, args, as_json):
    show = 0
    if command == "search":
        # One more row than shown gives the price the line about the rest quotes
        show = args["limit"] or 0
        args["limit"] = 3 if as_json and args["limit"] is None else max(show, 1)
    if command == "search":
        months, stay, count = _months(args["date"]), args.pop("stay"), args.pop("dates")
        if months:
            return _by_months(args, months, stay or (None, None), count or 3, as_json, show)
    if command == "dates":
        args["trip_days"], args["max_trip_days"] = args.pop("stay") or (None, None)
    out = {"search": tools.search_flights, "dates": tools.cheapest_dates, "airports": tools.find_airports,
           "meta": tools.meta_flights}[command](**args)
    progress.done()
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        _show(command, out, args, show)
    return errors.exit_code(out)


def _by_months(args, months, stay, count, as_json, show):
    """The sweep of the months, then a search of each of its count cheapest dates, one after another."""
    origin, destination = args["origin"], args["destination"]
    sweep = tools.cheapest_dates(origin, destination, *months, trip_days=stay[0], max_trip_days=stay[1], limit=count)
    rows = sweep.get("dates", [])
    replies = [tools.search_flights(origin, destination, row["date"], row.get("return"), limit=args["limit"])
               for row in rows]
    progress.done()
    codes = [errors.exit_code(reply) for reply in replies]
    # One date that answered is an answer, as a search is with one source down
    code = errors.exit_code(sweep) or (codes[0] if codes and all(codes) else 0)
    if as_json:
        print(json.dumps({"dates": sweep, "searches": replies}, ensure_ascii=False, indent=1))
        return code
    if not rows:
        _show("dates", sweep, args, show)
        return code
    widths = _widths([line for reply in replies if "flights" in reply for _, items in _blocks(reply, show)
                      for line in items if isinstance(line, list)])
    lines = []
    for row, reply, failed in zip(rows, replies, codes):
        when = _day(row["date"]) + (f" → {_day(row['return'])}" if row.get("return") else "")
        if failed:
            _complain(reply["error"], f"{when}: ")
        else:
            lines += [when, "", *_text("search", reply, args, widths, show), ""]
    if lines:
        print("\n".join(lines + list(_notes(sweep))).rstrip())
    return code


def _show(command, out, args, show):
    if errors.exit_code(out):
        _complain(out["error"])
    else:
        print("\n".join(_text(command, out, args, show=show)))


def _complain(error, where=""):
    """What failed and how to go on, a line each on stderr."""
    message, hint = _words(error["message"]), _words(error.get("hint", ""))
    if error["type"] == "internal":
        message, hint = f"this is a bug: {message}", f"Report it at {cli.ISSUES}"
    elif error["type"] == "city_code":
        hint = f"Its airports: {hint}"
    print("\n".join([f"flights: {where}{message}"] + [hint] * bool(hint)), file=sys.stderr)


def _words(text):
    """An error's text on one line, with the terminal's words for the tools and parameters it names."""
    return re.sub(r"\w+", lambda word: WORDS.get(word[0], word[0]), " ".join(text.split()))


def _text(command, out, args, widths=None, show=0):
    """The lines a reply prints: one line when it found nothing, else its rows and footer."""
    if "error" in out:
        return [". ".join(filter(None, map(_words, (out["error"]["message"], out["error"].get("hint", "")))))]
    if command == "airports" and not out["airports"]:
        return [f"No airport matches '{args['query']}'"]
    if command == "dates" and not out["dates"]:
        # Its note tells the agent which tool to try next, which a terminal user has no use for
        return ["No fares found for these dates", *_unchecked(out)]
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


def _unchecked(out):
    """The dates of a sweep that could not be read, in one line; only their number when they are too scattered for it."""
    days = [date.fromisoformat(day) for day in out.get("missing_dates", [])]
    if not days:
        return
    runs = []
    for day in days:
        if runs and day.day > 1 and day - runs[-1][-1] == timedelta(days=1):
            runs[-1].append(day)
        else:
            runs.append([day])
    which = ""
    for run, after in zip(runs, [*runs[1:], None]):
        which += f"{run[0]:%d}" + (f"-{run[-1]:%d}" if run[1:] else "")
        which += f" {cli.MONTHS[run[0].month - 1]}" * (not after or after[0].month != run[0].month) + ", " * bool(after)
    yield f"Couldn't check {len(days)} date{'s' * (len(days) > 1)}" + f": {which}" * (len(runs) <= 8)


def _notes(out):
    yield from _unchecked(out)
    if out.get("note"):
        yield out["note"]
    # A note says why some sellers are missing, unless it is known when they are back
    if out.get("sellers") == "some" and (out.get("all_sellers_in") or not out.get("note")):
        back = f": every seller is back in {out['all_sellers_in']} s" if out.get("all_sellers_in") else ""
        yield f"Some sellers only{back}"


WORDS = {"find_airports": "'flights airports'", "search_flights": "'flights search'", "cheapest_dates": "'flights dates'",
         "max_trip_days": "the longest --stay", "trip_days": "--stay", "return_date": "return date"}
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
GOOGLE = "Google Flights (the link lists where to buy)"
BAGS = {0: "no", 1: "yes", None: "not reported"}


def _flights(out, widths=None, show=0):
    """Each option as a numbered block whose legs, and those of its other times, line up in columns; then the show
    cheapest of the other itineraries the same way, each group under a title, and one line about the rest."""
    blocks, others = _blocks(out, show), out.get("others_total", 0)
    widths = widths or _widths([line for _, items in blocks for line in items if isinstance(line, list)])
    if others:
        yield "Top pick" + "s" * (out["count"] > 1)
    for n, (row, items) in enumerate(blocks, 1):
        if n == out["count"] + 1:
            yield "Other flights"
        # meta's rows are not picks, and an outbound's price is not the trip's
        cheapest = n == 1 and "others_total" in out and out["count"] + others > 1 and not row.get("price_estimated")
        yield f"{n}  " + "  ·  ".join(_heading(row, out["currency"], cheapest))
        yield from (f"   {_pad(line, widths) if isinstance(line, list) else line}" for line in items)
        yield ""
    rest = others - (len(blocks) - out["count"])
    if rest > 0:
        more = f"{rest} other flight{'s' * (rest > 1)}"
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


def _heading(row, currency, cheapest=False):
    """An option's first line; next to its price, why it is a pick."""
    price = f"{currency} {row['price']:.0f}" if row["price"] is not None else "price unknown"
    if cheapest and row["price"] is not None:
        price += " (cheapest)"
    elif row.get("adds"):
        price += f" (adds {', '.join(name.replace('carry_on', 'carry-on').replace('_', ' ') for name in row['adds'])})"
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
    return f"{DAYS[day.weekday()]} {day.day:02d} {cli.MONTHS[day.month - 1]}"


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


def _months(text):
    """mar or mar-apr as its first and last day, YYYY-MM-DD, each month the next one to come: the current one starts
    today, and a range past December ends in the next year. None when text is not months."""
    named = cli.months(text)
    if not named:
        return None
    first, last = named
    today = models.today()
    start = date(today.year + (first < today.month), first, 1)
    end_year = start.year + (last < first)
    end = date(end_year + (last == 12), last % 12 + 1, 1) - timedelta(days=1)
    return max(start, today).isoformat(), end.isoformat()


def _airports(out):
    for a in out["airports"]:
        yield f"{a['code']}  {a['name']}"


TEXT = {"search": _flights, "dates": _dates, "airports": _airports, "meta": _flights}

if __name__ == "__main__":
    sys.exit(main())
