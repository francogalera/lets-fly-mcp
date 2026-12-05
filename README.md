# Lets fly

An MCP server that lets your AI agent search flights, and a `flights` command that runs the same searches in your terminal. Fares and the cheapest dates in a range come from Google Flights, and a metasearch adds what each agency and airline charges for the same trip. Every result has a short link to its booking page. It works on Linux and macOS and runs inside Docker, reaching only the sites it reads. You need no API keys or accounts.

![An MCP server for your agent in Claude Desktop, then flight search in the terminal](https://github.com/user-attachments/assets/19d72cf7-3349-45ba-b9f8-ff53cff19ce3)

## Install

    curl -fsSL https://github.com/francogalera/lets-fly-mcp/releases/latest/download/release.py | python3 -I - update

It needs Docker, curl and python3. It installs the latest release with its ready-made images, the `flights` command in `~/.local/bin`, the link server, Claude Code (the subagent and the `broad-search` skill), Claude Desktop and Codex when they are installed, and a plugin in the personal marketplace, from which ChatGPT Desktop installs it. A client that fails is skipped with a warning, and the next update tries again.

## Use

Ask a new agent session for flights in plain words: the `flights` MCP searches the dates and airports you allow and answers with the best options, their bags, layovers and links.

Or search from any terminal:

    flights search ORIGIN DESTINATION DATE [RETURN]    flights on a date, or a round trip
    flights dates ORIGIN DESTINATION START END [DAYS]  lowest price per departure date, for a stay of DAYS
    flights airports QUERY                             airports by code, city or name
    flights update                                     install the latest release (see Update)
    flights rollback                                   back to the previous version
    flights --help                                     every command

Each search command takes `--json`, which prints what the agent gets.

## Tools

- `search_flights`: flights on a date, a round trip or a multi-city trip, from Google Flights and the metasearch in one list. Each itinerary shows once, at its lowest fare, with where to buy it, bags and fees, layovers, separate tickets and a summary per airline and stops.
- `cheapest_dates`: the lowest fare for each departure date in a range of up to 93 days, with live fares from every seller on the 5 most promising dates.
- `find_airports`: airports by code, city (Spanish names too) or name; a city code lists all its airports.

The metasearch prices in USD, from one airport or city to another. Outside that, or when it does not answer, results come from Google Flights alone and say so.

## Links

Results carry short links, `http://127.0.0.1:18375/<id>`, because the agent sometimes changed the 300-character booking URLs when it copied them. Each id is a hash of its URL, so it opens only that page. Each result names its `seller` and `site`, the domain you will pay on; a Google Flights fare has no seller, and its link opens the page that lists where to buy.

`flights links` serves the redirects on 127.0.0.1 only, as a user service the installer keeps running. Links never expire, though the fare behind one can sell out.

## Security

Each session gets its own internal network, a second one through which only its proxy goes out, and two read-only, unprivileged containers:

- **Core**: letsfly, the MCP server and the terminal commands, with no network of its own and nothing mounted.
- **Proxy**: the only way out. It lets HTTPS through only to the allowed hosts and logs every attempt. Its one mount is a read-only file where the host logs each metasearch search, block and query (time, egress IP, session), so every session on this machine shares one budget per IP. It learns that IP from the metasearch's edge, with a request that spends no search and is logged like the rest.

The proxy exits once the core is gone, so a client that kills `flights mcp` (Claude Code allows half a second) leaves no containers or networks behind.

## Update

`flights update` installs the latest release in its own folder. It downloads the release's commit and pulls its two images from GitHub's container registry by the digests the release declares in `images.json`, so it runs the images that passed the release's checks and builds nothing. If anything does not match, nothing changes. Only the current and the previous version stay.

`flights rollback` goes back to the previous version without building.

## Development

Conventions:

- **Secure by default**: each run is a read-only, unprivileged container with nothing mounted that reaches only the sites it reads; every other attempt is blocked and logged. No API keys, no accounts.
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
    flights build                                  rebuild both images after changing the code
    flights test                                   offline tests inside the image, the launcher on bash 3.2, --from with git
    flights selftest [--no-filters]                live check: searches, filters, MCP and its schemas, network blocking, cleanup; spends about 10 metasearch searches, 7 without the filters
    flights audit [filters]                        live data checks against Google: pair prices, dates, a burst, the filters
    flights image                                  tag of the core image, which follows its code
    flights images                                 tags of both images

To work on a clone, which needs git too, run its `./install.sh`: it builds both images and installs the checkout as a stable version. `flights update --from .` installs a checkout to try a branch: each try replaces the last one, and rollback returns to the version you were on before trying.

### Tests

`flights test` runs offline. A few `ds:1` rows written by hand pin the decode: the pair price, the operator, the bags, the airport change, `overnight`, `self_transfer` and `price_reference`; metasearch answers written by hand pin its flow, its decoder, blocks, the cache and the budget. The output of the 3 tools and every error kind are checked against the published schemas, which `flights selftest` also does with live replies.

Every PR runs `flights test` on GitHub Actions, and main only takes changes through a PR that passed it. The repository admin can bypass this.

### Releases

`gh workflow run release.yml -f version=vX.Y.Z` builds both images on amd64 and arm64 and runs `flights test` and `flights selftest --no-filters` on each. Only then does it push those same images and publish the release with their digests. The release skips the filter checks, which test Google rather than the image, and retries the selftest once after two minutes, since Google throttles shared runner IPs. For the filter checks, run `flights selftest` or `flights audit filters` locally.

## Credits

Airport data comes from [OurAirports](https://ourairports.com/data/) (public domain).
