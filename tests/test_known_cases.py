"""Airports, city codes, typed errors and the overnight rule, through the tools and without recorded pages."""
import contextlib
import io
import unittest
from datetime import datetime

from letsfly import airports, models
from letsfly.mcp import server
from letsfly.sources.google import client
# Searches use fixed dates, so the clock stays where they are still in the future
from test_decode import NOW


def codes_of(query, limit=5):
    return [a["code"] for a in server.find_airports(query, limit=limit)["airports"]]


class KnownCases(unittest.TestCase):
    def setUp(self):
        self.real = client.fetch, client.sleep, models.now
        client.sleep, models.now = lambda seconds: None, lambda: NOW

    def tearDown(self):
        client.fetch, client.sleep, models.now = self.real

    def test_airports_by_city(self):
        self.assertEqual(server.find_airports("Cartagena")["airports"][0]["code"], "CTG")
        self.assertEqual([a["code"] for a in server.find_airports("buenos aires")["airports"][:2]], ["EZE", "AEP"])
        self.assertEqual(server.find_airports("SAEZ")["airports"][0]["code"], "EZE")

    def test_every_airport_of_a_city_comes_first(self):
        for query in ("London", "Londres", "LON"):
            self.assertEqual([a["code"] for a in server.find_airports(query)["airports"]],
                             ["LHR", "LGW", "STN", "LTN", "LCY"], query)
        cities = {"Nueva York": ["JFK", "LGA", "EWR"], "San Pablo": ["GRU", "CGH"], "Tokio": ["NRT", "HND"],
                  "Roma": ["FCO", "CIA"], "Pekín": ["PEK", "PKX"], "Moscú": ["SVO", "DME", "VKO"],
                  "Ciudad de México": ["MEX", "NLU"], "BUE": ["EZE", "AEP"]}
        for query, codes in cities.items():
            self.assertEqual([a["code"] for a in server.find_airports(query, limit=len(codes))["airports"]], codes, query)

    def test_former_codes_lead_to_the_current_airport(self):
        self.assertEqual(airports.resolve("PBI,KPBI"), ["DJT", "DJT"])
        for query in ("PBI", "KPBI", "Palm Beach"):
            self.assertEqual(server.find_airports(query)["airports"][0]["code"], "DJT", query)

    def test_airports_by_region(self):
        regions = {"Florida": ["MCO", "MIA", "FLL", "TPA", "RSW"], "California": ["LAX", "SFO", "SAN", "SMF", "SNA"],
                   "Tierra del Fuego": ["USH", "RGA"]}
        for query, codes in regions.items():
            self.assertEqual(codes_of(query), codes, query)
        firsts = {"Bali": "DPS", "Canarias": "LPA", "Canary Islands": "LPA", "Baleares": "PMI", "Hawaii": "HNL",
                  "Sicily": "CTA"}
        for query, code in firsts.items():
            found = codes_of(query)
            self.assertEqual(found[0], code, query)
            if query != "Bali":
                self.assertTrue(all(query in airports.AIRPORTS[c]["regions"] for c in found), (query, found))
        self.assertEqual(codes_of("Neuquén"), codes_of("neuquen"))
        self.assertEqual(codes_of("TIERRA DEL FUEGO"), regions["Tierra del Fuego"])
        for query in ("Sumatera Utara", "North Sumatra"):
            self.assertEqual(codes_of(query)[:1], ["KNO"], query)
        self.assertEqual(codes_of("Kalimantan Timur")[:1], ["BPN"])

    def test_airports_by_country_busiest_first(self):
        countries = {"China": ["PVG", "CAN", "SZX", "TFU", "PKX"], "Brazil": ["GRU", "CGH", "GIG", "BSB", "VCP"],
                     "India": ["DEL", "BLR", "BOM", "HYD", "MAA"]}
        for query, codes in countries.items():
            self.assertEqual(codes_of(query), codes, query)
        for query, code in {"Spain": "MAD", "France": "CDG", "Germany": "FRA", "Georgia": "TBS"}.items():
            self.assertEqual(codes_of(query)[0], code, query)
        georgia = codes_of("Georgia")
        self.assertIn("ATL", georgia)
        self.assertEqual({airports.AIRPORTS[c]["country"] for c in georgia[:georgia.index("ATL")]}, {"Georgia"})
        for query in ("Chile", "Peru"):
            self.assertEqual(airports.AIRPORTS[codes_of(query)[0]]["country"], query)
        kept = {"Florence": ["FLR"], "Cincinnati": ["CVG"], "Santa Cruz": ["VVI"], "Córdoba": ["COR"], "Cordoba": ["COR"],
                "Buenos Aires": ["EZE", "AEP"], "GOA": ["GOA"]}
        for query, codes in kept.items():
            self.assertEqual(codes_of(query)[:len(codes)], codes, query)

    def test_airports_total(self):
        london = server.find_airports("London")
        self.assertEqual(len(london["airports"]), 5)
        self.assertGreater(london["total"], 5)
        self.assertEqual(len(server.find_airports("London", limit=20)["airports"]), london["total"])
        self.assertEqual(server.find_airports("Qqzzx"), {"airports": [], "total": 0})

    def test_same_size_ties_go_to_more_passengers(self):
        spain = codes_of("Spain", 20)
        self.assertLess(spain.index("MAD"), spain.index("ACE"))
        for query in ("China", "Brazil", "India", "Spain", "France", "Germany"):
            rows = [airports.AIRPORTS[c] for c in codes_of(query)]
            for one, next_one in zip(rows, rows[1:]):
                if one["size"] == next_one["size"]:
                    self.assertGreaterEqual(int(one["passengers"] or 0), int(next_one["passengers"] or 0),
                                            (query, one["iata"], next_one["iata"]))

    def test_city_codes_name_their_airports(self):
        error = server.search_flights("BUE", "MIA", "2026-12-10")["error"]
        self.assertEqual((error["type"], error["param"], error["hint"]), ("city_code", "origin", "EZE,AEP"))
        error = server.cheapest_dates("MIA", "LON", "2026-12-01", "2026-12-03")["error"]
        self.assertEqual((error["type"], error["param"], error["hint"]),
                         ("city_code", "destination", "LHR,LGW,STN,LTN,LCY,SEN"))
        self.assertEqual(server.search_flights("RIO", "MIA", "2026-12-10")["error"]["hint"], "GIG,SDU")
        self.assertEqual(server.search_flights("STO", "MIA", "2026-12-10")["error"]["hint"], "ARN,BMA,NYO,VST")
        self.assertFalse(set(airports.CITY_CODES) & set(airports.AIRPORTS))

    def test_errors_are_typed_objects(self):
        error = server.search_flights("XXX", "MIA", "2026-12-10")["error"]
        self.assertEqual((error["type"], error["param"]), ("unknown_airport", "origin"))
        self.assertIn("find_airports", error["hint"])
        typo = server.search_flights("EZE", "MIA", "2026-12-32")["error"]
        self.assertEqual((typo["type"], typo["param"]), ("invalid_input", "date"))
        self.assertTrue(typo["cause"].startswith("ValueError: "))
        long = server.cheapest_dates("EZE", "MIA", "2026-12-01", "2027-03-31")["error"]
        self.assertEqual((long["type"], long["param"]), ("invalid_request", "end_date"))
        self.assertIn("93 dates or fewer", long["hint"])
        client.fetch = lambda url: "<html></html>"
        self.assertEqual(server.search_flights("EZE", "MIA", "2026-12-10")["error"]["type"], "google_page")

    def test_a_bug_comes_back_as_internal_with_its_traceback(self):
        client.fetch = lambda url: {}[url]
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            error = server.search_flights("EZE", "MIA", "2026-12-10")["error"]
        self.assertEqual(error["type"], "internal")
        self.assertTrue(error["message"].startswith("KeyError: "))
        self.assertIn("Traceback", stderr.getvalue())

    def test_a_layover_that_starts_after_midnight_is_overnight(self):
        self.assertTrue(models.overnight(datetime(2026, 12, 11, 0, 25), datetime(2026, 12, 11, 18, 40)))
        self.assertTrue(models.overnight(datetime(2026, 12, 10, 23, 5), datetime(2026, 12, 11, 0, 20)))
        self.assertFalse(models.overnight(datetime(2026, 12, 11, 5, 0), datetime(2026, 12, 11, 18, 40)))


if __name__ == "__main__":
    unittest.main()
