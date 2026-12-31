# Lets fly

An MCP server that lets your AI agent search flights, and a `flights` command that runs the same searches in your terminal. Fares and the cheapest dates in a range come from Google Flights, and a metasearch adds what each agency and airline charges for the same trip. Every result has a short link to its booking page. It works on Linux and macOS and runs inside Docker, reaching only the sites it reads. You need no API keys or accounts.

![An MCP server for your agent in Claude Desktop, then flight search in the terminal](https://github.com/user-attachments/assets/f850a392-1d32-45c0-abf5-f04e94fed046)

## Setup

- **Install**: you need Docker (Engine 28 or later), curl and python3. Run:

      curl -fsSL https://github.com/francogalera/lets-fly-mcp/releases/latest/download/release.py | python3 -I - update

  It installs the latest release with its ready-made images, the `flights` command in `~/.local/bin`, the link server, Claude Code (the subagent and the `broad-search` skill), Claude Desktop and Codex when they are installed, and a plugin in the personal marketplace, from which ChatGPT Desktop installs it. A client that fails is skipped with a warning, and the next update tries again.

- **Update**: `flights update` installs the latest release in its own folder. It downloads the release's commit and pulls its two images from GitHub's container registry by the digests the release declares in `images.json`, so it runs the images that passed the release's checks and builds nothing. If anything does not match, nothing changes. Only the current and the previous version stay. `flights rollback` goes back to the previous version without building.

- **Uninstall**: `flights uninstall` removes flights from your machine and from the apps that use it, then lists what it removed. It deletes everything without asking, and links in old answers stop working. Close any agent or search that is using flights first.

## Use

Ask a new agent session for flights in plain words: the `flights` MCP searches the dates and airports you allow and answers with the best options, their bags, layovers and links.

Or search from any terminal:

    flights search ORIGIN DESTINATION DATE [RETURN]               flights on a date, or a round trip
    flights dates ORIGIN DESTINATION MONTHS [--stay DAYS]         the cheapest dates of whole months (mar, mar-apr); --stay 14 or 14-21 for round trips
    flights dates ORIGIN DESTINATION START END [--stay DAYS]      the same from one day to another
    flights airports QUERY                                        airports by code, city or name
    flights stop                                                  stop the container the searches share (see Security)
    flights update                                                install the latest release (see Setup)
    flights rollback                                              back to the previous version
    flights uninstall                                             remove flights from this machine (see Setup)
    flights --version                                             the version installed
    flights --help                                                every command; flights help COMMAND for one

To find the cheapest time to travel, give `flights dates` the months you can travel: `flights dates LHR JFK mar-apr --stay 14-21` checks every day from March 1 to April 30 for trips of 14 to 21 days and lists the 10 cheapest dates. Add `--details 2` to see the flights on the 2 cheapest, use `--stay 14` for exactly 14 days, or leave out `--stay` for one-way flights. You always get the next months to come: a month that has passed means next year's, and the current month starts today.

Add `--json` to any search to get what the agent gets. In scripts, the exit code is 0 for an answer, even if there are no flights, 1 if a source failed, and 2 if the request needs fixing. Errors go to stderr; with `--json`, a failed search puts its error in the JSON instead.

## Tools

- `search_flights`: flights on a date, a round trip or a multi-city trip, from Google Flights, every flight it has and not only the first batch it shows, and the metasearch in one list. Each itinerary shows once, at its lowest fare. The reply holds 5 flights, or up to 20 with `limit`: up to 3 options in full, with where to buy each, bags and fees, layovers and separate tickets, the cheapest, then each that adds a nonstop, a single ticket, a bag or another airport, with up to 2 other times at the same fare; then the cheapest other itineraries, one line each. It also gives the lowest fare per airline and stops. An airline to avoid, arrival hours, the longest trip or layover and a single ticket filter the whole list before the options are picked.
- `cheapest_dates`: the lowest fare for each departure date in a range of up to 93 days, with live fares from airlines and agencies on the 5 most promising dates.
- `find_airports`: airports by code, city (Spanish names too), airport name, region or country, the busiest first; a city code lists all its airports.

The metasearch prices in USD, from one airport or city to another. Outside that, or when it does not answer, results come from Google Flights alone and say so.

## Links

Results carry short links, `http://127.0.0.1:18375/<id>`, because the agent sometimes changed the 300-character booking URLs when it copied them. Each id is 80 bits of its URL's hash, too many for two URLs to share one, so it opens only that page. Each result names its `seller` and `site`, the domain you will pay on; a Google Flights fare has no seller, and its link opens the page that lists where to buy.

`flights links` serves the redirects on 127.0.0.1 only, as a user service the installer keeps running. A link opens for 15 days, though the fare behind it can sell out sooner; after that it answers 404, and flights deletes its URL within a week.

## Security

Each agent session gets its own internal network, a second one through which only its proxy goes out, and two read-only, unprivileged containers. The internal network has no address on the host, so the core cannot reach services running there. Docker Engine before 28 gives it one: flights still runs, and warns when it installs and when a session starts. The terminal's commands share one such set:

- **Core**: letsfly, the MCP server and the terminal commands, with no network of its own and nothing mounted.
- **Proxy**: the only way out. It lets HTTPS through only to the allowed hosts and logs every attempt. Its one mount is a read-only file where the host logs each metasearch search, block and query (time, egress IP, session), so every session on this machine shares one budget per IP. It learns that IP from the metasearch's edge, with a request that spends no search and is logged like the rest.

The proxy exits once the core is gone, so a client that kills `flights mcp` (Claude Code allows half a second) leaves no containers or networks behind.

Terminal containers stay up for 15 minutes after your last command, so the next one starts faster; to stop them sooner, run `flights stop`.

## Development

Conventions:

- **Secure by default**: everything runs in a read-only, unprivileged container with nothing mounted that reaches only the sites it reads; every other attempt is blocked and logged. No API keys, no accounts.
- **Developer happiness**: tools read like the question, answers need no docs.
- **Convention over configuration**: no config files or env vars; defaults decide.
- **One way to do it**: no abstractions just in case.
- **Least surprise**: the price is what you pay, empty is not failed, unknown is `null`.
- **Small, readable code**: plain functions and dataclasses, comments only for a non-obvious why.
- **Sharp inside, strict at the edge**: inputs checked where they enter, outputs kept inside their schemas, polite to the sources (10 req/s to Google, one metasearch search at a time).
- **Dependencies earn their place**: curl_cffi and what it needs, nothing else.

Commands:

    flights mcp                                    the MCP server over stdio
    flights links                                  the link server, which runs as a service of the user (see Links)
    flights meta ORIGIN DESTINATION DATE [RETURN]  the metasearch alone for one trip (spends 1 search)
    flights update --from PATH                     build and install a checkout to try it
    flights build                                  rebuild both images after changing the code, or after an uninstall
    flights test                                   offline tests inside the image, the launcher on bash 3.2, what the host runs on Python 3.9, the shared container, --from with git
    flights selftest [--no-filters]                live check: searches, filters, MCP and its schemas, network blocking, cleanup; spends about 9 metasearch searches, 7 without the filters
    flights audit [filters]                        live data checks against Google: pair prices, dates, a burst, the filters, the complete list
    flights image                                  tag of the core image, which follows its code
    flights images                                 tags of both images

### Tests

`flights test` runs offline, against Google pages and metasearch answers written by hand. It checks the decoding, the metasearch flow, the cache and the budget, and that the 3 tools' replies and every error match their published schemas. `flights selftest` checks the same schemas on live replies.

Every PR runs `flights test` on GitHub Actions, and main only takes changes from a PR that passed it.

### Releases

Every release is built for amd64 and arm64, and is published only after `flights test` passes on both, with the digests of the images that passed. `flights selftest --no-filters` runs there too, but a failure only leaves a warning, since Google may send no results to GitHub's machines.

## Credits

Airport data comes from [OurAirports](https://ourairports.com/data/) (public domain), and the yearly passengers that order airports of the same size from [Wikidata](https://www.wikidata.org/) (CC0).
