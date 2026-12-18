"""Rebuilds src/letsfly/data/airports.csv from OurAirports (public domain) and Wikidata (CC0), and prints which codes
came and went. Former codes become aliases when they name one airport alone: the search follows OurAirports when it moves
a code (PBI became DJT in 2026). Each airport also gets the names of its region and its passengers in the latest year,
by which the search orders airports of the same size. Usage: airports.py REPO_ROOT"""
import collections
import csv
import datetime
import io
import re
import sys
import urllib.parse
import urllib.request

SOURCE = "https://davidmegginson.github.io/ourairports-data"
SIZE = {"large_airport": 3, "medium_airport": 2, "small_airport": 1}
# IATA city codes: OurAirports lists some as a keyword of one airport in the group, but BUE is EZE and AEP
METRO = set("BAK BER BHZ BJS BUE BUH CAS CHI DTT EAP JKT LON MIL MOW NYC OSA PAR REK RIO ROM SAO SEL SPK STO TYO "
            "WAS YEA YMQ YTO QDF QHO QLA QMI QSF".split())
# P3872 is passengers and P238 the IATA code; the precision of the date tells a yearly figure from a monthly one
PASSENGERS = """SELECT ?iata ?p ?d ?prec ?rank WHERE {
  ?a wdt:P238 ?iata ; p:P3872 ?s .
  ?s ps:P3872 ?p ; wikibase:rank ?rank .
  OPTIONAL { ?s pqv:P585 ?n . ?n wikibase:timeValue ?d ; wikibase:timePrecision ?prec . }
}"""
# Years the pandemic emptied, which would rank an airport by a figure far below its usual one
SKIPPED_YEARS = {2020, 2021}
REGION_WORD = re.compile(r"^(province|state|region) of | (province|region|state|county|department|governorate|prefecture|"
                         r"district|parish|municipality|oblast|division)$", re.IGNORECASE)


def download(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request, timeout=60) as response:
        return list(csv.DictReader(io.StringIO(response.read().decode("utf-8"))))


def region_names(row):
    """The names a region is searched by: its own and its keywords, each without an aside in parentheses, the aside
    itself when it is a name (Sumatera Utara (North Sumatra)), and each also without a word like Province (Neuquén)."""
    names = []
    keywords = [word for word in re.split(r"[,;]", row["keywords"]) if len(word.strip()) > 3]
    for name in [row["name"], *keywords]:
        name = re.sub(r"^airports (in|of) (the )?", "", name.strip(), flags=re.IGNORECASE)
        aside = re.search(r"\(([^)]*)\)", name)
        variants = [" ".join(re.sub(r"\([^)]*\)", " ", name).split())]
        # A lowercase aside says what the region is, as in Moscow (city), and names nothing
        if aside and aside[1][:1].isupper():
            variants.append(aside[1].strip())
        for variant in variants:
            for each in (variant, REGION_WORD.sub("", variant).strip()):
                if each and each.lower() not in {known.lower() for known in names}:
                    names.append(each)
    return ";".join(names)


def passengers():
    """Passengers of each IATA code in its latest year: the yearly figure, else one dated the last or first day of the
    year, else its 12 months added up."""
    yearly, daily, monthly = (collections.defaultdict(dict) for _ in range(3))
    query = urllib.parse.urlencode({"query": PASSENGERS})
    for row in download(f"https://query.wikidata.org/sparql?{query}", {"Accept": "text/csv", "User-Agent": "letsfly.mcp"}):
        try:
            count = float(row["p"])
        except ValueError:
            continue
        year = int(row["d"][:4]) if row["d"][:4].isdigit() else None
        if row["rank"].endswith("DeprecatedRank") or year in SKIPPED_YEARS or not year or year > datetime.date.today().year:
            continue
        code = row["iata"].upper()
        if row["prec"] == "9":
            yearly[code][year] = max(count, yearly[code].get(year, 0))
        elif row["prec"] == "10":
            monthly[code].setdefault(year, {})[row["d"][5:7]] = count
        elif row["prec"] == "11" and row["d"][5:10] in ("12-31", "01-01"):
            daily[code].setdefault(year, count)
    found = {}
    for code in yearly.keys() | daily.keys() | monthly.keys():
        years = {year: sum(months.values()) for year, months in monthly[code].items() if len(months) == 12}
        years.update(daily[code])
        years.update(yearly[code])
        if years:
            found[code] = round(years[max(years)])
    return found


def main():
    target = f"{sys.argv[1]}/src/letsfly/data/airports.csv"
    countries = {row["code"]: row["name"] for row in download(f"{SOURCE}/countries.csv")}
    regions = {row["code"]: region_names(row) for row in download(f"{SOURCE}/regions.csv")
               if not row["code"].endswith("-U-A")}
    best = {}
    for row in download(f"{SOURCE}/airports.csv"):
        code = row["iata_code"].strip().upper()
        if len(code) != 3 or not code.isalpha() or row["type"] == "closed":
            continue
        entry = (code, row["icao_code"].strip().upper(), row["name"].strip(), row["municipality"].strip(),
                 countries.get(row["iso_country"], row["iso_country"]), SIZE.get(row["type"], 0),
                 int(row["scheduled_service"] == "yes"), row["keywords"], regions.get(row["iso_region"], ""))
        if code not in best or entry[6:4:-1] > best[code][6:4:-1]:
            best[code] = entry
    taken = set(best) | {entry[1] for entry in best.values()}
    claims = collections.defaultdict(set)
    for code, entry in best.items():
        for word in re.split(r"[,;]\s*", entry[7]):
            if re.fullmatch(r"[A-Z]{3,4}", word.strip()) and word.strip() not in taken | METRO:
                claims[word.strip()].add(code)
    aliases = collections.defaultdict(list)
    for alias, codes in claims.items():
        if len(codes) == 1:
            aliases[codes.pop()].append(alias)
    flown = passengers()
    # An airport whose code moved keeps the figures filed under its former one (DJT under PBI)
    count = {code: flown.get(code) or max([flown.get(alias, 0) for alias in aliases[code]], default=0) for code in best}
    best = {code: entry[:7] + (" ".join(sorted(aliases[code])), entry[8], count[code] or "")
            for code, entry in best.items()}
    with open(target, newline="", encoding="utf-8") as f:
        before = {row["iata"] for row in csv.DictReader(f)}
    with open(target, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["iata", "icao", "name", "city", "country", "size", "scheduled", "aliases", "regions",
                         "passengers"])
        writer.writerows(sorted(best.values()))
    print(f"{len(best)} airports, {sum(bool(n) for n in count.values())} with passengers; "
          f"added {sorted(set(best) - before) or 'none'}; removed {sorted(before - set(best)) or 'none'}")


main()
