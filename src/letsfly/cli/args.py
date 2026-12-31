"""The commands of the flights terminal: their arguments, their help and the answer to a mistyped one. bin/flights runs
it before Docker, and letsfly.cli.run parses with it inside. Python 3.9 and the standard library: the host runs it too."""
import argparse
import difflib
import re
import sys
from datetime import date, datetime, timedelta

REPO = "https://github.com/francogalera/lets-fly-mcp"
ISSUES = f"{REPO}/issues"
# The exit code that tells bin/flights to run the command; any other ends it there, a crash of this file included
GO_ON = 10
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

GROUPS = (
    ("commands", (
        ("search ORIGIN DESTINATION DATE [RETURN]", "flights from airlines and agencies, one way or round trip"),
        ("dates ORIGIN DESTINATION MONTHS [--stay DAYS]", "the cheapest dates of whole months (mar, mar-apr); --details 2 adds the flights of 2"),
        ("dates ORIGIN DESTINATION START END [--stay DAYS]", "the same from one day to another"),
        ("airports QUERY", "airports by code, city or name"),
        ("stop", "stop the container the searches share, which stops by itself after 15 minutes without one"),
        ("update [--from PATH]", "install the latest release, or a checkout to try it"),
        ("rollback", "back to the previous version, without building"),
        ("uninstall", "take flights off this machine, with all it installed and saved"))),
    ("started for you", (
        ("mcp", "the MCP server over stdio, which your agent starts"),
        ("links", "the link server, which runs as a service of the user"))),
    ("development", (
        ("build", "rebuild both images after changing src/ or docker/"),
        ("test [ARGS]", "offline tests in the image, the launcher on bash 3.2, what the host runs on Python 3.9, --from with git"),
        ("selftest [--no-filters]", "live check: searches, filters, MCP, network blocking, cleanup"),
        ("audit [filters]", "live data checks: pair prices, dates, a burst, the filters, the complete list"),
        ("meta ORIGIN DESTINATION DATE [RETURN]", "the metasearch alone for one trip (spends 1 search)"),
        ("image", "tag of the core image"),
        ("images", "tags of both images"))))


def main(argv):
    """What bin/flights asks before running anything: 0 when the help was all, 2 for a mistake, GO_ON to run it."""
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(overview())
        return 0
    _announce(parse(argv))
    return GO_ON


def _announce(args):
    """The search about to run, since Docker takes a moment to start; only a terminal sees it. A range given backwards is
    searched in order (search.request.date_search), which a script hears about too."""
    if args.command not in ("search", "dates", "airports", "meta"):
        return
    named = months(args.start_date) if args.command == "dates" else None
    days = _days(args.start_date, args.end_date) if args.command == "dates" and not named else None
    if days and days[0] > days[1]:
        # It starts today at the earliest
        days = max(days[1], min(date.today(), days[0])), days[0]
        print(f"flights: START comes after END, so the range searched is {days[0]} to {days[1]}", file=sys.stderr)
    if not sys.stderr.isatty():
        return
    if args.command == "airports":
        line = f"Searching airports for {args.query}"
    elif args.command == "dates":
        if named:
            start, end = (MONTHS[month - 1] for month in named)
        else:
            start, end = [f"{day:%d} {MONTHS[day.month - 1]}" for day in days] if days else (args.start_date, args.end_date)
        some = args.limit > 0 and not (days and (days[1] - days[0]).days < args.limit)
        line = _sweep(args, f"in {start}" if named and start == end else f"from {start} to {end}", args.limit if some else None)
    else:
        line = f"Searching {_route(args)} on {args.date}" + (f", back on {args.return_date}" if args.return_date else "")
    print(f"{line}…", file=sys.stderr)


def _sweep(args, when, count):
    """What a search of a range of dates looks for: its count cheapest, or every one of them with None."""
    shortest, longest = args.stay or (None, None)
    trip = "one way" if not shortest else "and stay " + (f"{shortest} to {longest} days" if (longest or 0) > shortest else
                                                         f"{shortest} day{'s' * (shortest > 1)}")
    wanted = "" if count is None else " for the cheapest date" if count == 1 else f" for the {count} cheapest dates"
    return f"Checking every day {when}{wanted} to fly {_route(args)} {trip}"


def _route(args):
    return f"{args.origin.upper()} → {args.destination.upper()}"


def _days(*texts):
    try:
        return tuple(datetime.strptime(text, "%Y-%m-%d").date() for text in texts)
    except ValueError:  # its own error says so, inside
        return None


def parse(argv):
    """The arguments of one command; a mistake, or --help, ends the process with its text."""
    commands = _parser()
    if argv[0] not in commands:
        close = difflib.get_close_matches(argv[0], commands, 1)
        print(f"flights: unknown command '{argv[0]}'." + (f" Did you mean {close[0]}?" if close else ""),
              "'flights --help' lists the commands", sep="\n", file=sys.stderr)
        sys.exit(2)
    command = commands[argv[0]]
    # Intermixed, as Python 3.9 takes an END or a RETURN that comes after a flag for one too many
    args, extra = command.parse_known_intermixed_args(argv[1:])
    args.command = argv[0]
    # First, or the flags that months had in search would be all it complains about
    if args.command == "search" and months(args.date):
        command.error(f"months go in dates: flights dates {args.origin} {args.destination} {args.date} --details 3")
    if extra and args.command != "test":
        command.error(f"unrecognized arguments: {' '.join(extra)}")
    if args.command == "dates":
        if months(args.start_date) and args.end_date:
            command.error("months take no END: mar-apr goes from the first day of March to the last of April")
        if not months(args.start_date) and not args.end_date:
            command.error("START needs an END, unless it is months: mar, or mar-apr")
        args.limit = max(args.limit, args.details or 0)
    return args


def overview():
    lines = ["usage: flights COMMAND [ARGS]", "", "Searches flights, with the same searches the MCP server gives an agent."]
    width = max(len(form) for _, rows in GROUPS for form, _ in rows)
    for title, rows in GROUPS:
        lines += ["", f"{title}:", *(f"  {form.ljust(width)}  {what}" for form, what in rows)]
    return "\n".join([*lines, "", "'flights help COMMAND' shows its options and examples; 'flights --version', the version.",
                      f"Guide: {REPO}#readme", f"Problems: {ISSUES}"])


def months(text):
    """mar or mar-apr as the numbers of its first and last month; None when text is not months."""
    found = re.fullmatch(r"([a-z]{3})(?:-([a-z]{3}))?", text.lower())
    names = [m.lower() for m in MONTHS]
    if not found or any(m and m not in names for m in found.groups()):
        return None
    return names.index(found[1]) + 1, names.index(found[2] or found[1]) + 1


def _parser():
    sub = argparse.ArgumentParser().add_subparsers(prog="flights")
    # A date gone by would make an example that fails
    out, back, end = (str(date.today() + timedelta(days=n)) for n in (60, 74, 90))

    def command(name, about, *examples):
        shown = "\n".join(["examples:", *(f"  flights {name} {e}" for e in examples)]) if examples else None
        return sub.add_parser(name, description=about, epilog=shown,
                              formatter_class=argparse.RawDescriptionHelpFormatter)

    def route(p, code="airport code, or several: LHR, or LHR,LGW"):
        p.add_argument("origin", metavar="ORIGIN", help=code)
        p.add_argument("destination", metavar="DESTINATION", help="the same; 'flights airports' finds the codes")

    def limit(p, default, what, kind=int):
        p.add_argument("--limit", type=kind, default=default, metavar="N", help=what)

    search = command("search", "Flights from airlines and agencies on a date you know; 'flights dates' finds the date.\n\n"
                     "Top picks are the cheapest flight and up to 2 that add something: a nonstop, a\n"
                     "single ticket, a bag or another airport. Other flights are the rest, by price.",
                     f"LHR JFK {out}", f"LHR JFK {out} {back}")
    route(search)
    search.add_argument("date", metavar="DATE", help="YYYY-MM-DD")
    search.add_argument("return_date", nargs="?", metavar="RETURN", help="YYYY-MM-DD, for a round trip")
    limit(search, None, "also show the N cheapest of the other flights; with --json, the flights in the reply, 5 by default")
    dates = command("dates", "The cheapest dates to fly, in whole months or a range; 'flights search' shows the flights of one.",
                    "LHR JFK mar", "LHR JFK mar-apr --stay 14-21 --details 2", f"LHR JFK {out} {end}")
    route(dates)
    dates.add_argument("start_date", metavar="START", help="first departure date, YYYY-MM-DD, or months: mar, or mar-apr, "
                                                           "each the next one to come")
    dates.add_argument("end_date", nargs="?", metavar="END", help="last departure date, YYYY-MM-DD; not with months. 93 dates "
                                                                  "at most")
    dates.add_argument("--stay", type=_stay, metavar="DAYS", help="round trips of DAYS, 14 or 14-21; without it, one way")
    limit(dates, 10, "how many dates to show, 10 by default")
    dates.add_argument("--details", type=_count, metavar="N", help="also show the flights of the N cheapest dates, 10 at most; "
                                                                   "with --json, in each one's search")
    airports = command("airports", "Airports by code, city, airport name, region or country, the busiest first.",
                       "london", "'new york'", "florida")
    airports.add_argument("query", metavar="QUERY", help="a code, a city, an airport name, a region or a country; quote "
                                                         "it if it has spaces")
    limit(airports, 5, "how many airports to show, 5 by default", _airports_count)
    meta = command("meta", "Development: the metasearch alone for one trip. It spends 1 search.", f"LHR JFK {out} {back}")
    route(meta, "one airport or city code: LHR, or LON")
    meta.add_argument("date", metavar="DATE", help="YYYY-MM-DD")
    meta.add_argument("return_date", nargs="?", metavar="RETURN", help="YYYY-MM-DD, for a round trip")
    limit(meta, 5, "how many flights to show, 5 by default")
    for p in (search, dates, airports, meta):
        p.add_argument("--json", action="store_true", help="the reply exactly as the agent gets it")
    audit = command("audit", "Live checks of the data against Google: pair prices, dates, a burst, the filters, the complete list.")
    audit.add_argument("only", nargs="?", choices=["filters"], metavar="filters", help="only whether Google honors the filters")
    command("selftest", "Live check of the image: searches, filters, MCP, network blocking, cleanup.").add_argument(
        "--no-filters", action="store_true", help="without the checks that Google honors the filters")
    command("test", "Offline tests in the image, the launcher on bash 3.2, what the host runs on Python 3.9, --from with git. "
            "Any other argument goes to unittest.", "-k test_help")
    for name, about in (("stop", "Stops the container the searches share, and any search in it. It stops by itself after 15 "
                                 "minutes without one; the agent's are left alone."),
                        ("mcp", "The MCP server over stdio, which your agent starts."),
                        ("links", "The link server, which runs as a service of the user."),
                        ("build", "Rebuilds both images after changing src/ or docker/."),
                        ("image", "Prints the tag of the core image."), ("images", "Prints the tags of both images.")):
        command(name, about)
    # bin/flights sends these to bin/release.py: here they are only names to suggest
    for name in ("update", "rollback", "uninstall"):
        command(name, None)
    return sub.choices


def _count(text):
    if not text.isdigit() or not 1 <= int(text) <= 10:
        raise argparse.ArgumentTypeError(f"'{text}' is not a number of dates from 1 to 10")
    return int(text)


def _airports_count(text):
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"'{text}' is not a number of airports, 1 or more")
    return int(text)


def _stay(text):
    """--stay 14 or 14-21 as (trip_days, max_trip_days)."""
    found = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", text)
    if not found or (found[2] and int(found[2]) < int(found[1])):
        raise argparse.ArgumentTypeError(f"'{text}' is not a stay: days, for example 14 or 14-21")
    return int(found[1]), int(found[2]) if found[2] else None


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
