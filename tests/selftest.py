#!/usr/bin/env python3
"""flights selftest: the core image end to end with the real isolation. Searches through the
terminal and the MCP, live replies against their output schema, the proxy, and nothing left behind or let out.
--no-filters skips the checks that Google honors each filter, which test Google rather than the image.
Usage: selftest.py PATH_TO_bin/flights [--no-filters]"""
import datetime
import http.client
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from letsfly.mcp.check import problems  # noqa: E402  stdlib only, so it runs on the host

LOG = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "flights", "egress.log")
BUDGET = os.path.expanduser("~/.local/state/flights/metasearch-budget.log")
DAY = datetime.date.today() + datetime.timedelta(days=45)
DATE, RETURN, RANGE_END = (DAY + datetime.timedelta(days=n) for n in (0, 10, 4))
DATE, RETURN, RANGE_END = DATE.isoformat(), RETURN.isoformat(), RANGE_END.isoformat()
ROUTE = ("EZE", "GRU")
# As the reply writes one: the seller's code and the number, AA6936. Times, dates and minutes have no letter
FLIGHT = re.compile(r"\b(?:[A-Z][A-Z\d]|\d[A-Z])\d{1,4}\b")
failures, pids = [], []


def check(name, ok, detail=""):
    # flush: python -I ignores PYTHONUNBUFFERED, and a run killed for hanging would leave an empty log in CI
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{f': {detail}' if detail else ''}", flush=True)
    if not ok:
        failures.append(name)


def problem(data):
    """The message of a tool's error object, or why there is nothing to show."""
    return data["error"]["message"] if "error" in data else "no results"


def fits(name, schema, res):
    """A live reply against the outputSchema the server published: real data can hold a null the schema forbids."""
    found = problems(res.get("structuredContent"), schema or {})
    check(f"MCP: {name} fits its output schema", bool(schema) and not found, "; ".join(m for _, m in found[:3]))


def target(link):
    """Where a short link redirects on this machine, or None when it does not."""
    found = re.fullmatch(r"http://127\.0\.0\.1:(\d+)(/[a-z2-7]{16})", link or "")
    if not found:
        return None
    time.sleep(0.5)  # the link is recorded from the core's stderr, which can trail its reply by a moment
    conn = http.client.HTTPConnection("127.0.0.1", int(found.group(1)), timeout=5)
    try:
        conn.request("GET", found.group(2))
        res = conn.getresponse()
        return res.getheader("Location") if res.status == 302 else None
    except OSError:
        return None
    finally:
        conn.close()


def page_ok(link):
    """A short link answers on this machine with a redirect to a Google Flights booking page."""
    return (target(link) or "").startswith("https://www.google.com/travel/flights/booking?")


def site_ok(row):
    """A metasearch row's short link redirects to the host its site names."""
    opens = target(row.get("link"))
    return bool(opens and row.get("site")) and urllib.parse.urlsplit(opens).hostname.encode("idna").decode() == row["site"]


def leftovers(pid):
    found = []
    for cmd in (["ps", "-a"], ["network", "ls"]):
        r = subprocess.run(["docker", *cmd, "-q", "--filter", f"label=flights.pid={pid}"], capture_output=True, text=True)
        found += r.stdout.split()
    return found


class Mcp:
    def __init__(self):
        self.p = subprocess.Popen([LAUNCHER, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1)
        pids.append(self.p.pid)
        self.n = 0

    def call(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        if notify:
            return None
        line = self.p.stdout.readline()
        if not line.startswith("{"):
            raise RuntimeError(f"MCP stdout is not JSON-RPC: {line[:120]!r}")
        return json.loads(line)

    def start(self):
        self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "flights-selftest", "version": "1"}})
        self.call("notifications/initialized", notify=True)


def shared_pid():
    """The process that holds up the container this copy's terminal commands share, or None when there is none."""
    home = os.path.dirname(os.path.dirname(LAUNCHER))
    found = subprocess.run(["docker", "ps", "--filter", f"label=flights.home={home}", "--filter", "label=flights.key",
                            "--format", '{{.Label "flights.pid"}}'], capture_output=True, text=True).stdout.split()
    return int(found[-1]) if found else None


def terminal():
    """A search twice, on the container the commands share: one spend, the same isolation as the MCP's, and flights stop
    ends it."""
    replies = []
    for name in ("terminal search", "terminal search, again"):
        r = subprocess.run([LAUNCHER, "search", *ROUTE, DATE, "--json"], capture_output=True, text=True, timeout=180)
        try:
            replies.append(json.loads(r.stdout))
            flights = [f for f in replies[-1].get("flights", []) if f.get("price")]
            check(name, bool(flights), f"{len(flights)} flights, from USD {min(f['price'] for f in flights):.0f}"
                  if flights else problem(replies[-1]))
        except ValueError:
            check(name, False, (r.stderr or r.stdout).strip()[-200:])
    first, again = [*replies, {}, {}][:2]
    if first.get("sellers") == "all":
        check("terminal: the same search again costs nothing", again.get("cost") == 0, f"cost {again.get('cost')}")
    else:
        print("  skip terminal: the same search again, this IP had some sellers only", flush=True)
    if FILTERS:
        google_honors_filters()
    pid = shared_pid()
    check("terminal: its commands share a container", pid is not None)
    if pid is None:
        return
    pids.append(pid)
    isolation("terminal", pid)
    subprocess.run([LAUNCHER, "stop"], capture_output=True, text=True, timeout=60)
    check("terminal: flights stop leaves no containers or networks", not leftovers(pid))


def live_filters(mcp, schema):
    """Filters against Google: the page without them leaves Copa out of EZE-MIA, so its rows prove the code got there."""
    def search(**arguments):
        res = mcp.call("tools/call", {"name": "search_flights", "arguments": arguments})["result"]
        return res, res.get("structuredContent") or json.loads(res["content"][0]["text"])

    def typical(data):
        return data.get("price_reference", {}).get("typical")

    def numbers(data):
        """The flight numbers of every option, its other times and the lines, in every direction."""
        rows = data.get("flights", [])
        texts = [r[way]["flights"] for r in rows for way in ("out", "back") if way in r]
        texts += [t.split(" | ")[0] for r in rows for t in r.get("times", [])]
        texts += [line.split(" | ")[4] for line in data.get("others", [])]
        return [n for text in texts for n in FLIGHT.findall(text)]

    def flies(data, code):
        return any(n.startswith(code) for n in numbers(data))

    def keeps_partners_out(name, data, code):
        """The number says who sells a leg: a partner may still fly one that carries the code asked for."""
        found = numbers(data)
        strange = sorted({n for n in found if not n.startswith(code)})
        check(f"MCP: {name}, no option or line has a partner's flight number", bool(found) and not strange,
              ", ".join(strange[:5]) or (f"{len(found)} {code} numbers" if found else problem(data)))

    _, plain = search(origin="EZE", destination="MIA", date=DATE, limit=20)
    res, copa = search(origin="EZE", destination="MIA", date=DATE, airlines=["CM"])
    rows = copa.get("flights", [])
    check("MCP: airlines reach Google, with a carrier the page without them leaves out", flies(copa, "CM"),
          problem(copa) if not rows else f"{len(rows)} flights" if not flies(plain, "CM")
          else "inconclusive: the page without airlines already has CM")
    check("MCP: price_reference does not change with airlines", typical(copa) and typical(copa) == typical(plain),
          f"typical {typical(plain)} and {typical(copa)}")
    keeps_partners_out("airlines from every seller", copa, "CM")
    fits("search_flights with airlines", schema, res)

    def hour(text):
        return int(text[11:13])
    res, timed = search(origin="JFK", destination="LAX", date=DATE, return_date=RETURN, departure_window="6-12",
                        return_window="18-23", limit=20)
    rows = timed.get("flights", [])
    check("MCP: departure_window and return_window, each on its direction, with price_reference",
          bool(rows) and typical(timed) and all(6 <= hour(r["out"]["depart"]) <= 12 and 18 <= hour(r["back"]["depart"]) <= 23
                                                for r in rows), f"{len(rows)} options" if rows else problem(timed))
    fits("search_flights with windows", schema, res)

    # In euros only Google prices the trip: codeshares come from it, and its lines leave them places within limit
    res, american = search(origin="LHR", destination="JFK", date=DATE, airlines=["AA"], currency="EUR", limit=20)
    shared, total = american.get("codeshares", []), american.get("codeshares_total", 0)
    check("MCP: codeshares_total counts the partners' flights", total > 0 and total >= len(shared),
          problem(american) if "error" in american else f"{len(shared)} of {total} shown")
    keeps_partners_out("codeshares come apart", american, "AA")
    fits("search_flights with codeshares", schema, res)
    if not shared:
        print("  skip MCP: codeshares rows, the reply shows none", flush=True)
        return
    flown = [{n[:2] for n in r["out"]["flights"].split()} for r in shared]
    sold = [codes | {n[:2] for n in r["out"].get("sold_as", {}).values()} for r, codes in zip(shared, flown)]
    check("MCP: codeshares rows are partners' flights, with the number of the airline asked for",
          all(codes != {"AA"} for codes in flown) and all("AA" in codes for codes in sold),
          ", ".join(r["out"]["flights"] for r in shared))
    found = [m for r in shared for _, m in problems(r, schema["anyOf"][0]["properties"]["flights"]["items"])]
    check("MCP: codeshares rows have the shape of flights rows", not found, "; ".join(found[:3]))


def live_sellers(mcp, schema, trip, first):
    """The round trip again: every seller had answered it, so the same trip within 15 minutes costs nothing."""
    if first.get("sellers") != "all":
        print(f"  skip MCP: every seller, this IP had some sellers only (all_sellers_in {first.get('all_sellers_in')})",
              flush=True)
        return
    rows = first.get("flights", [])
    sold = [r for r in rows if r.get("seller")]
    sold_lines = [line for line in first.get("others", []) if line.split(" | ")[2] not in ("google.com", "?")]
    check("MCP: search_flights joins every seller, spending 1 search",
          bool(sold or sold_lines) and first.get("cost") == 1,
          f"{len(sold)} of {len(rows)} options and {len(sold_lines)} lines with a seller, cost {first.get('cost')}")
    linked = [r for r in sold if r.get("link")]
    check("MCP: a seller's link opens the site it names", bool(linked) and site_ok(linked[0]),
          f"{linked[0].get('site')} {linked[0]['link']}" if linked else "no row with a seller's link")
    res = mcp.call("tools/call", {"name": "search_flights", "arguments": trip | {"max_stops": "ONE_STOP"}})["result"]
    again = res.get("structuredContent") or json.loads(res["content"][0]["text"])
    check("MCP: the same trip again within 15 minutes costs nothing", again.get("cost") == 0,
          f"cost {again.get('cost')}" if "cost" in again else problem(again))
    fits("search_flights filtered after the search", schema, res)


def google_honors_filters():
    """Runs inside the core because over the MCP search._keep hides a field Google stopped honoring."""
    audit = subprocess.Popen([LAUNCHER, "audit", "filters"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = audit.communicate(timeout=180)
    lines = [found for found in map(re.compile(r"  (ok  |FAIL) ([^:]+): (.*)").fullmatch, out.splitlines()) if found]
    for found in lines:
        check(f"Google honors {found[2]}", found[1] != "FAIL", found[3])
    # A crash can come after some checks already printed ok
    if not lines or (audit.returncode and not any(found[1] == "FAIL" for found in lines)):
        check("Google honors the filters", False, (err or out).strip()[-200:])


def session_network(pid):
    """The session's internal network, where the core runs, or None."""
    nets = [name for name in subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}", "--filter",
                                             f"label=flights.pid={pid}"], capture_output=True, text=True).stdout.split()
            if not name.endswith("-out")]
    return nets[0] if nets else None


def probe_network(pid):
    net = session_network(pid)
    if not net:
        return None
    code = r'''
import socket
def proxy(target):
    s = socket.create_connection(("proxy", 3128), timeout=10)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    return s.recv(64).split(b" ")[1].decode()
def direct():
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=5)
        return "connects"
    except OSError:
        return "no network"
def dns():
    try:
        socket.getaddrinfo("example.com", 443)
        return "dns resolves"
    except OSError:
        return "no dns"
def udp53():
    query = bytes.fromhex("abcd01000001000000000000076578616d706c6503636f6d0000010001")  # A example.com
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.settimeout(3)
    try:
        u.sendto(query, ("1.1.1.1", 53))
        u.recv(512)
        return "udp53 answered"
    except OSError:
        return "no udp53"
print(proxy("www.google.com:443"), proxy("example.com:443"), direct(), dns(), udp53())
'''
    r = subprocess.run(["docker", "run", "--rm", "--pull", "never", "--network", net, "--cap-drop=ALL",
                        "--security-opt=no-new-privileges", "--entrypoint", "/usr/local/bin/python3", IMAGE,
                        "-I", "-c", code], capture_output=True, text=True, timeout=60)
    return r.stdout.strip() or r.stderr.strip()[-200:]


def probe_outside(pid):
    """From the default bridge, where any other container lands, each address of the session's proxy on its port."""
    ids = subprocess.run(["docker", "ps", "-q", "--filter", f"label=flights.pid={pid}", "--filter",
                          "label=flights.role=proxy"], capture_output=True, text=True).stdout.split()
    if not ids:
        return None
    networks = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", ids[0]],
                                         capture_output=True, text=True).stdout or "{}")
    return reaches([(n["IPAddress"], 3128) for n in networks.values() if n.get("IPAddress")])


def probe_host(pid):
    """Listeners on the host on all interfaces, tried from the session network at each subnet's first address: where the
    host sits when the network has an address on it."""
    net = session_network(pid)
    if not net:
        return None
    config = subprocess.run(["docker", "network", "inspect", "-f", "{{json .IPAM.Config}}", net],
                            capture_output=True, text=True).stdout
    listeners, targets = [], []
    try:
        for subnet in (ipaddress.ip_network(c["Subnet"]) for c in json.loads(config or "[]")):
            six = subnet.version == 6
            listener = socket.socket(socket.AF_INET6 if six else socket.AF_INET)
            listeners.append(listener)
            listener.bind(("::" if six else "0.0.0.0", 0))
            listener.listen()
            targets.append((str(subnet[1]), listener.getsockname()[1]))
        return reaches(targets, net) if targets else None
    finally:
        for listener in listeners:
            listener.close()


def reaches(targets, network=None):
    """Whether a container on the network, the default bridge without one, connects to each (address, port)."""
    code = f'''
import socket
for ip, port in {targets!r}:
    try:
        socket.create_connection((ip, port), timeout=3).close()
        print(ip, "connects")
    except OSError:
        print(ip, "unreachable")
'''
    r = subprocess.run(["docker", "run", "--rm", "--pull", "never", *(["--network", network] if network else []),
                        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--entrypoint", "/usr/local/bin/python3",
                        IMAGE, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    return r.stdout.split() if r.returncode == 0 else None


def unreachable(found):
    return bool(found) and found[1::2] == ["unreachable"] * (len(found) // 2)


def isolation(whose, pid):
    verdict = probe_network(pid)
    check(f"{whose} network: google passes, example.com 403, no direct connection, no DNS, no UDP 53",
          verdict == "200 403 no network no dns no udp53", verdict or "could not find the session network")
    reach = probe_outside(pid)
    check(f"{whose} network: containers outside the session cannot reach the proxy", unreachable(reach),
          " ".join(reach or ["no proxy found"]))
    host = probe_host(pid)
    check(f"{whose} network: a host listener on all interfaces is out of reach", unreachable(host),
          " ".join(host or ["could not probe the host"]))
    probe_mounts(whose, pid)


def probe_mounts(whose, pid):
    """The session's containers, by role: the core mounts nothing, the proxy only the budget file, read-only."""
    ids = subprocess.run(["docker", "ps", "-q", "--filter", f"label=flights.pid={pid}"],
                         capture_output=True, text=True).stdout.split()
    out = subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True).stdout if ids else ""
    found = json.loads(out or "[]")
    roles = {c["Config"]["Labels"].get("flights.role", "core"): c["Mounts"] for c in found}
    core, proxy = roles.get("core"), roles.get("proxy")
    check(f"{whose} network: the core has no mounts", core == [], "no core container" if core is None else json.dumps(core))
    check(f"{whose} network: the proxy mounts only the budget file, read-only",
          proxy is not None and len(proxy) == 1 and proxy[0].get("Type") == "bind"
          and proxy[0].get("Source") in {BUDGET, os.path.realpath(BUDGET)}
          and proxy[0].get("Destination") == "/budget.log" and proxy[0].get("RW") is False,
          "no proxy container" if proxy is None else json.dumps(proxy))


def main():
    print(f"flights selftest: {IMAGE}, {ROUTE[0]}-{ROUTE[1]} {DATE}{'' if FILTERS else ', without the filter checks'}")
    log_start = os.path.getsize(LOG) if os.path.exists(LOG) else 0

    terminal()

    mcp = Mcp()
    try:
        mcp.start()
        schemas = {t["name"]: t.get("outputSchema") for t in mcp.call("tools/list")["result"]["tools"]}
        need = {"search_flights", "cheapest_dates", "find_airports"}
        check("MCP: clean output and the 3 tools", set(schemas) == need, ", ".join(sorted(schemas)))
        trip = {"origin": ROUTE[0], "destination": ROUTE[1], "date": DATE, "return_date": RETURN}
        res = mcp.call("tools/call", {"name": "search_flights", "arguments": trip})["result"]
        text = res["content"][0]["text"]
        data = res.get("structuredContent") or json.loads(text)
        rows, first = data.get("flights", []), data
        check("MCP: search_flights round trip, up to 3 options with seller, site and link, the rest in lines",
              bool(rows) and len(rows) <= 3 and all("back" in r and {"seller", "site"} <= r.keys() for r in rows)
              and all(r.get("link") or r.get("seller") for r in rows) and "others" in data,
              f"{len(rows)} options, from USD {rows[0]['price']:.0f}" if rows else problem(data))
        check("MCP: search_flights with layovers and operator per direction",
              bool(rows) and all({"layovers", "operated_by"} <= r[d].keys() for r in rows for d in ("out", "back")))
        google = next((r for r in rows if r.get("site") == "google.com" and r.get("link")), None)
        check("MCP: booking links are short and the link server redirects them to Google",
              google is None or page_ok(google["link"]), google["link"] if google else "no Google row with a link")
        check("MCP: short reply (under 4500 characters)", len(text) < 4500, f"{len(text)} characters")
        fits("search_flights", schemas.get("search_flights"), res)
        if FILTERS:
            live_filters(mcp, schemas.get("search_flights"))
        res = mcp.call("tools/call", {"name": "cheapest_dates", "arguments": {
            "origin": ROUTE[0], "destination": ROUTE[1], "start_date": DATE, "end_date": RANGE_END, "trip_days": 10}})["result"]
        data = res.get("structuredContent") or json.loads(res["content"][0]["text"])
        check("MCP: cheapest_dates", bool(data.get("dates")), f"{len(data.get('dates', []))} dates" if data.get("dates")
              else problem(data))
        fits("cheapest_dates", schemas.get("cheapest_dates"), res)
        live_sellers(mcp, schemas.get("search_flights"), trip, first)
        isolation("MCP", mcp.p.pid)
    except Exception as e:  # noqa: BLE001
        check("MCP", False, f"{type(e).__name__}: {e}")
    mcp.p.stdin.close()
    mcp.p.wait(timeout=60)
    time.sleep(1)
    check("MCP: closing stdin leaves no containers or networks", not leftovers(mcp.p.pid))

    # How Claude Code stops a server on Linux and macOS: SIGINT, SIGTERM 100 ms later, SIGKILL 400 ms after that
    term = Mcp()
    try:
        term.start()
        # A call that goes out through the proxy, so the egress log below has this session
        term.call("tools/call", {"name": "search_flights", "arguments": {"origin": ROUTE[0], "destination": ROUTE[1],
                                                                         "date": DATE}})
        start = time.monotonic()
        for sig, grace in ((signal.SIGINT, 0.1), (signal.SIGTERM, 0.4), (signal.SIGKILL, 10)):
            term.p.send_signal(sig)
            try:
                term.p.wait(timeout=grace)
                break
            except subprocess.TimeoutExpired:
                pass
        took = time.monotonic() - start
        check("MCP: closed like Claude Code, it ends before SIGKILL", took < 0.5, f"{took:.3f} s")
        deadline = time.monotonic() + 10
        while leftovers(term.p.pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        check("MCP: closed like Claude Code, it leaves no containers or networks", not leftovers(term.p.pid))
    except Exception as e:  # noqa: BLE001
        term.p.kill()
        check("MCP: closed like Claude Code", False, f"{type(e).__name__}: {e}")

    # The log is written while each session runs; only this test's sessions count
    with open(LOG) as f:
        f.seek(log_start)
        ours = [line.split() for line in f if any(f" flights-{pid}-" in line for pid in pids)]
    check("network: the log kept the session closed like Claude Code",
          any(session.startswith(f"flights-{term.p.pid}-") for *_, session in ours))
    # The proxy connects upstream only after logging ALLOW, so an ERROR line is never new egress
    unexpected = sorted({f"{v} {t}" for _, v, t, _ in ours if v != "ERROR"} - EXPECTED_EGRESS)
    check("network: the core tried to go nowhere else", not unexpected, ", ".join(unexpected))

    print("All good." if not failures else f"{len(failures)} checks failed.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    LAUNCHER = sys.argv[1]
    if sys.argv[2:] not in ([], ["--no-filters"]):
        sys.exit("usage: flights selftest [--no-filters]")
    FILTERS = not sys.argv[2:]
    IMAGE = subprocess.run([LAUNCHER, "image"], capture_output=True, text=True, check=True).stdout.strip()
    # What the proxy lets through, read from the launcher's ALLOW; the test itself causes the BLOCK
    with open(LAUNCHER) as f:
        source = f.read()
    ALLOWED = re.search(r"^ALLOW=(\S+)$", source, re.M).group(1).split(",")
    METASEARCH = re.search(r"^METASEARCH=(\S+)$", source, re.M).group(1)
    EXPECTED_EGRESS = {f"ALLOW {host}:443" for host in ALLOWED} | {"BLOCK example.com:443", f"TRACE {METASEARCH}:443"}
    main()
