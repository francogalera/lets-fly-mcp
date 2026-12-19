"""The flights terminal: the same searches as the MCP, as text or JSON."""
import json
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta

from letsfly import audit, cli, errors, fares, models, progress, shared, tools

# bin/flights passes both, since the core sees no terminal: whether it is one for bold and grey, and its columns, 0 for none
STYLED = os.environ.get("FLIGHTS_STYLE") == "1"
WIDTH = shutil.get_terminal_size((0, 0)).columns
PLAIN, BOLD, GREY = "", "\033[1m", "\033[2m"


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
    out = {"search": tools.search_flights, "dates": tools.cheapest_dates, "airports": tools.find_airports,
           "meta": tools.meta_flights}[command](**args)
    progress.done()
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        _show(command, out, args, show)
    return errors.exit_code(out)


def _lines(show):
    """The limit that gives the options and show lines of others: one line more than shown gives the price the line
    about the rest quotes."""
    return fares.OPTIONS + max(show, 1)


def _detailed(args, count, as_json):
    """The sweep, then a search of each of its count cheapest dates, one after another."""
    route = args["origin"], args["destination"]
    sweep = tools.cheapest_dates(**args)
    dates = sweep.get("dates", [])
    rows = dates[:count]
    replies = [tools.search_flights(*route, row["date"], row.get("return"), **({} if as_json else {"limit": _lines(0)}))
               for row in rows]
    progress.done()
    codes = [errors.exit_code(reply) for reply in replies]
    # One date that answered is an answer, as a search is with one source down
    code = errors.exit_code(sweep) or (codes[0] if codes and all(codes) else 0)
    if as_json:
        if rows:
            sweep = sweep | {"dates": [row | {"search": reply} for row, reply in zip(rows, replies)] + dates[count:]}
        print(json.dumps(sweep, ensure_ascii=False, indent=1))
        return code
    _show("dates", sweep, args)
    for row, reply, failed in zip(rows, replies, codes):
        days = [row[end] for end in ("date", "return") if end in row]
        when = " → ".join(map(_day, days))
        if failed:
            _complain(reply["error"], f"{when}: ")
        elif "error" in reply:
            print("", f"{when}: {_text('search', reply, args)[0]}", sep="\n")
        else:
            print("", *_text("search", reply, args, more=f"flights search {' '.join([*route, *days])} --limit 5"), sep="\n")
    return code


def _show(command, out, args, show=0):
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


def _text(command, out, args, show=0, more="--limit 5"):
    """The lines a reply prints: one line when it found nothing, else its rows and footer."""
    if "error" in out:
        return [". ".join(filter(None, map(_words, (out["error"]["message"], out["error"].get("hint", "")))))]
    if command == "airports" and not out["airports"]:
        return [f"No airport matches '{args['query']}'"]
    if command == "dates" and not out["dates"]:
        # Its note tells the agent which tool to try next, which a terminal user has no use for
        return ["No fares found for these dates", *_unchecked(out)]
    text = {"dates": _dates, "airports": _airports}.get(command)
    lines = list(text(out) if text else _flights(out, show, more))
    if command == "dates":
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
        again = f" Search again in {out['all_sellers_in']} s to see them all." if out.get("all_sellers_in") else ""
        yield f"Some prices are missing.{again}"


WORDS = {"find_airports": "'flights airports'", "search_flights": "'flights search'", "cheapest_dates": "'flights dates'",
         "max_trip_days": "the longest --stay", "trip_days": "--stay", "return_date": "return date"}
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
GOOGLE = "Google Flights (the link lists where to buy)"
BAGS = {0: "no", 1: "yes", None: "not reported"}


def _flights(out, show, more):
    """The options under a title with their dates, a block each; the show cheapest of the other itineraries, two lines
    each; and how many are left, which more shows."""
    count, currency, total = out["count"], out["currency"], out.get("others_total", 0)
    others = [row for row in out.get("others", [])[:show] if isinstance(row, dict)]
    if out["flights"]:
        when = ", ".join(f"{label.lower()} {_day(leg['depart'][:10])}" for label, leg in _directions(out["flights"][0]))
        # meta's rows are not picks
        picks = [("Top pick" + "s" * (count > 1), BOLD), (f"  {when}", GREY)] if "others_total" in out else [(when, BOLD)]
        yield from _line(*picks)
    for n, row in enumerate(out["flights"], 1):
        # An outbound's price is not the trip's
        cheapest = n == 1 and "others_total" in out and count + total > 1 and not row.get("price_estimated")
        yield from _option(n, row, currency, cheapest)
        yield ""
    if others:
        yield from _line(("Other flights", BOLD))
        for n, row in enumerate(others, count + 1):
            yield from _other(n, row, currency)
        yield ""
    adults, left = f"{currency} for 1 adult", total - len(others)
    if left <= 0:
        yield from _line((adults, GREY))
        return
    cheapest = out["others"][0].get("price") if not show and out.get("others") else None
    price = f" from {currency} {cheapest:.0f}" if cheapest is not None else ""
    how = "a higher --limit shows them" if show else f"{more} shows {'them' if left > 1 else 'it'}"
    yield from _line((f"{left} other flight{'s' * (left > 1)}{price}: {how}", GREY), (f"  ·  {adults}", GREY))


def _option(n, row, currency, cheapest):
    """A pick, or a row of meta: its price and bags, a line per direction, where to buy it and its other times."""
    bags = row["bags"]
    if bags["carry_on"] is None and bags["checked"] is None:
        held = "bags not reported"
    else:
        held = f"carry-on {BAGS.get(bags['carry_on'], bags['carry_on'])}, checked {BAGS.get(bags['checked'], bags['checked'])}"
    yield from _line(*_heading(n, row, currency, cheapest), (f"  ·  {held}", GREY))
    legs = _directions(row)
    wide = max(len(_clock(leg)) for _, leg in legs)
    for label, leg in legs:
        yield from _line((f"   {label:4}  {_clock(leg):{wide}}  {_hours(leg)}  {_stops(leg)}", PLAIN), (f"  {leg['flights']}", GREY))
    link = [(f"   {row['link']}", PLAIN)] if row.get("link") else []
    yield from _line(*link, (f"{'  ' if link else '   '}{_seller(row, GOOGLE)}", GREY))
    also = _also(row)
    if also:
        yield from _line((f"   {also}", GREY))


def _other(n, row, currency):
    """Another itinerary in two lines, in a terminal wide enough: its price and where to buy it, and its directions."""
    link = [(f"  {row['link']}", PLAIN)] if row.get("link") else []
    yield from _line(*_heading(n, row, currency), *link, (f"  {_seller(row, 'Google Flights')}", GREY))
    yield from _line(*((f"   {_clock(leg)}  {_hours(leg)}  {_waits(leg)}", PLAIN) for _, leg in _directions(row)))


def _heading(n, row, currency, cheapest=False):
    """What an itinerary costs and why it is a pick, its airlines and what to know before buying it."""
    price = f"{currency} {row['price']:.0f}" if row["price"] is not None else "price unknown"
    why = ""
    if cheapest and row["price"] is not None:
        why = " (cheapest)"
    elif row.get("adds"):
        why = f" (adds {', '.join(name.replace('carry_on', 'carry-on').replace('_', ' ') for name in row['adds'])})"
    notes = ["separate tickets"] * bool(row.get("self_transfer")) + ["outbound price only"] * bool(
        row.get("price_estimated")) + ["price maybe another seller's"] * bool(row.get("price_other_seller"))
    return [(f"{n}  ", PLAIN), (price, BOLD), (f"{why}  {row['airlines']}", PLAIN), *((f"  {note}", BOLD) for note in notes)]


def _seller(row, google):
    if not row.get("seller"):
        return google
    return f"{row['seller']} ({row['site']})" if row.get("site") else row["seller"]


def _also(row):
    """An option's other times at its fare: when each leaves, in the directions where the option leaves at another hour."""
    said = {}
    for time in row.get("times", []):
        new = {label.lower(): leg["depart"][11:] for (label, leg), (_, mine) in zip(_directions(time), _directions(row))
               if leg["depart"] != mine["depart"]}
        if len(new) > 1:
            said.setdefault("", []).append(" with ".join(f"{hour} {way}" for way, hour in new.items()))
        for way, hour in new.items() if len(new) == 1 else ():
            said.setdefault(f"{way} at ", []).append(hour)
    if not said:
        return ""
    more = row.get("times_total", 0) - len(row["times"])
    # Two of the same hour differ in their connection
    return "also " + ", ".join(way + ", ".join(dict.fromkeys(hours)) for way, hours in said.items()) + (
        f" and {more} more" * (more > 0)) + ", same fare"


def _directions(row):
    legs = [row["out"]] + ([row["back"]] if row.get("back") else []) + row.get("more", [])
    return [(("Out", "Back")[i] if i < 2 else f"Leg {i + 1}", leg) for i, leg in enumerate(legs)]


def _clock(leg):
    """When and where a direction leaves and arrives."""
    depart, arrive = (datetime.strptime(leg[end], "%Y-%m-%d %H:%M") for end in ("depart", "arrive"))
    ends, later = leg["route"].split("-"), (arrive.date() - depart.date()).days
    return f"{depart:%H:%M} {ends[0]} → {arrive:%H:%M} {ends[-1]}" + (f" {later:+d}" if later else "")


def _hours(leg):
    # hours comes rounded to a tenth, so the minutes here can be up to 3 off
    return _span(round(leg["hours"] * 60))


def _span(minutes):
    return f"{minutes // 60}h{minutes % 60:02d}"


def _stops(leg):
    where = [f"{stop} {_span(x['minutes'])}" + " overnight" * bool(x.get("overnight"))
             + " airport change" * bool(x.get("change_of_airport"))
             for stop, x in zip(leg["route"].split("-")[1:-1], leg["layovers"])]
    return f"{len(where)} stop{'s' * (len(where) > 1)}: {', '.join(where)}" if where else "nonstop"


def _waits(leg):
    """How many stops, and how long in all."""
    stops = leg["layovers"]
    return f"{len(stops)} stop{'s' * (len(stops) > 1)} {_span(sum(x['minutes'] for x in stops))}" if stops else "nonstop"


def _line(*parts):
    """The (text, style) parts of a line, on as many lines as the terminal's width asks for: it only breaks between two, so
    a link stays whole."""
    lines, used = [""], 0
    for text, style in parts:
        if WIDTH and used and used + len(text) > WIDTH:
            lines.append("")
            text, used = f"   {text.lstrip(' ·')}", 0
        used += len(text)
        lines[-1] += f"{style}{text}\033[0m" if STYLED and style else text
    return lines


def _day(text):
    """YYYY-MM-DD as Tue 02 Mar, the same in any locale."""
    day = datetime.strptime(text, "%Y-%m-%d")
    return f"{DAYS[day.weekday()]} {day.day:02d} {cli.MONTHS[day.month - 1]}"


def _columns(lines):
    """Each line's columns padded to the widest of all lines; the last one left as is."""
    widths = [max(map(len, column)) for column in zip(*lines)]
    return ("  ".join([c.ljust(w) for c, w in zip(line[:-1], widths)] + line[-1:]) for line in lines)


def _dates(out):
    """One numbered row per date, in columns; a date the live search confirmed names its seller and link."""
    rows = []
    for n, row in enumerate(out["dates"], 1):
        when = _day(row["date"]) + (f" → {_day(row['return'])}" if row.get("return") else "")
        if row.get("seller"):
            last = _seller(row, "") + (f"  {row['link']}" if row.get("link") else "")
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
    left = out["total"] - len(out["airports"])
    if left > 0:
        yield from _line((f"{left} other airport{'s' * (left > 1)}: a higher --limit shows them", GREY))


if __name__ == "__main__":
    sys.exit(main())
