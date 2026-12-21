"""search_flights on both sources written by hand: Google's page through client.fetch and the metasearch through its
fake session, joined into one list."""
import contextlib
import io
import json
import unicodedata
import unittest
from unittest import mock

import fake_metasearch as fake
from fake_pages import days, leg, page, row
from test_decode import NIGHT, REGIONAL
from letsfly import links
from letsfly.cli import progress, run
from letsfly.mcp import server
from letsfly.search import DateRequest, choose
from letsfly.search.request import date_search
from letsfly.sources.google import client, decode, search
from test_metasearch import DIRTY, Base, strings

DAY = "2027-03-05"
SKY_JA = leg("JA3078", "AEP", "MDZ", f"{DAY} 20:00", f"{DAY} 21:50", "JetSMART")
SKY_AR = leg("AR1400", "AEP", "MDZ", f"{DAY} 08:00", f"{DAY} 09:50", "Aerolíneas Argentinas")


def meta_one_way(price=82.13, self_transfer=False, checked=False, url="https://seller.test/book"):
    return fake.body([fake.itinerary([fake.segment([fake.flight("JA3078", "AEP", "MDZ", f"{DAY} 20:00", f"{DAY} 21:50",
                                                                 self_transfer=self_transfer)], 110)],
                                     [("JetSMART", price)], checked=checked, url=url)])


class ByDay(fake.Session):
    """The metasearch with one result per searched trip key (EZE-MAD.14-4-2027), empty for the rest."""

    def __init__(self, results, **kwargs):
        super().__init__(**kwargs)
        self.results, self.key = results, None

    def get(self, url, params=None, headers=None, timeout=None):
        if url.endswith("/flights/search"):
            self.key = params["s"]
        if "/flights/rpull/" in url:
            self.calls.append(("/flights/rpull/", params or {}))
            return fake.Response(fake.pack(self.results.get(self.key, fake.EMPTY)))
        return super().get(url, params, headers, timeout)


class Joined(Base):
    def setUp(self):
        super().setUp()
        self.real_fetch = client.fetch
        self.google([row([SKY_JA], 95, 110, carry_on=1, checked=0), row([SKY_AR], 120, 110, carry_on=1, checked=1)])

    def tearDown(self):
        client.fetch = self.real_fetch
        super().tearDown()

    def google(self, rows):
        client.fetch = lambda url: page(rows)

    def search(self, **arguments):
        return server.search_flights(**({"origin": "AEP", "destination": "MDZ", "date": DAY} | arguments))

    def terminal_search(self, **arguments):
        return run.search_flights(**({"origin": "AEP", "destination": "MDZ", "date": DAY} | arguments))

    def test_joined_the_same_flight_from_both_sources_is_one_row_at_its_lowest_fare(self):
        self.serve(fake.Session(meta_one_way()))
        out = self.search()
        self.assertEqual([(r["out"]["flights"], r["price"]) for r in out["flights"]], [("JA3078", 82.13), ("AR1400", 120)])
        sky, ar = out["flights"]
        self.assertEqual((sky["seller"], sky["site"], sky["link"]), ("JetSMART", "seller.test", "https://seller.test/book"))
        self.assertEqual(sky["bags"], {"carry_on": 1, "checked": 0})
        self.assertEqual((ar["seller"], ar["site"]), (None, "google.com"))
        self.assertTrue(ar["link"].startswith("https://www.google.com/travel/flights/booking?tfs="))
        self.assertEqual((out["cost"], out["sellers"], out["all_sellers_in"]), (1, "all", 0))

    def test_joined_a_cheaper_google_fare_keeps_the_row_with_googles_link(self):
        self.serve(fake.Session(meta_one_way(price=101.0)))
        sky = self.search()["flights"][0]
        self.assertEqual((sky["out"]["flights"], sky["price"], sky["seller"], sky["site"]), ("JA3078", 95, None, "google.com"))

    def test_joined_a_different_bag_allowance_stays_apart(self):
        self.google([row([SKY_JA], 95, 110, carry_on=1, checked=1)])
        self.serve(fake.Session(meta_one_way(checked=False)))
        rows = self.search()["flights"]
        self.assertEqual([(r["price"], r["bags"]["checked"]) for r in rows], [(82.13, 0), (95, 1)])

    def test_joined_separate_tickets_stay_apart_from_a_single_ticket(self):
        self.serve(fake.Session(meta_one_way(self_transfer=True)))
        rows = [r for r in self.search()["flights"] if r["out"]["flights"] == "JA3078"]
        self.assertEqual([(r["price"], r.get("self_transfer", False)) for r in rows], [(82.13, True), (95, False)])

    def test_joined_filters_drop_the_metasearch_rows_they_rule_out(self):
        self.serve(fake.Session(meta_one_way()))
        rows = self.search(departure_window="6-12")["flights"]
        self.assertEqual([r["out"]["flights"] for r in rows], ["AR1400"])

    def test_joined_an_airport_list_of_one_city_searches_its_city_code(self):
        self.serve(fake.Session(meta_one_way()))
        self.search(origin="EZE,AEP")
        self.assertTrue(self.searched()["s"].startswith("BUE-MDZ."))

    def test_joined_another_currency_or_two_cities_search_google_alone(self):
        for arguments in ({"currency": "ARS"}, {"origin": "AEP,COR"}):
            self.serve(fake.Session(meta_one_way()))
            out = self.search(**arguments)
            self.assertNotIn("/flights/search", self.paths(), arguments)
            self.assertEqual((out["cost"], out["sellers"], out["all_sellers_in"]), (0, "some", None), arguments)

    def test_seller_and_site_on_every_row_null_when_unknown(self):
        self.serve(fake.Session(meta_one_way(url=None)))
        rows = self.search()["flights"]
        self.assertEqual([(r.get("seller", "missing"), r.get("site", "missing"), "link" in r) for r in rows],
                         [("JetSMART", None, False), (None, "google.com", True)])

    def test_google_only_while_the_streak_is_past_safe(self):
        self.serve(fake.Session(meta_one_way()))
        self.proxy_says["/budget"] = {"used_last_hour": 9, "streak_started_at": "2026-11-10T11:55:00Z",
                                      "streak_seconds": 250, "streak_resets_in": 140}
        out = self.search()
        self.assertNotIn("/flights/search", self.paths())
        self.assertEqual((out["sellers"], out["all_sellers_in"], out["cost"]), ("some", 140, 0))
        self.assertEqual([(r["price"], r["site"]) for r in out["flights"]], [(95, "google.com"), (120, "google.com")])

    def test_google_only_while_the_ip_may_be_blocked(self):
        self.serve(fake.Session(meta_one_way()))
        self.proxy_says["/budget"] = {"used_last_hour": 3, "blocked_at": "2026-11-10T11:00:00Z"}
        out = self.search()
        self.assertNotIn("/flights/search", self.paths())
        self.assertEqual((out["sellers"], out["all_sellers_in"], out["cost"]), ("some", None, 0))
        self.assertIn("for hours", out.get("note", ""))

    def test_google_only_when_the_metasearch_fails_after_spending(self):
        self.serve(fake.Session(meta_one_way(), override={"/flights/pull/": fake.Response(status=500, text="")}))
        out = self.search()
        self.assertEqual((out["sellers"], out["all_sellers_in"], out["cost"]), ("some", None, 1))
        self.assertEqual([r["price"] for r in out["flights"]], [95, 120])


    def test_multi_city_joined_prices_the_whole_trip_in_one_row(self):
        legs = [("AEP", "MDZ", DAY, "JA3078"), ("MDZ", "SCL", "2027-03-09", "JA700"), ("SCL", "AEP", "2027-03-14", "JA701")]
        self.serve(fake.Session(fake.body([fake.itinerary(
            [fake.segment([fake.flight(code, o, d, f"{day} 10:00", f"{day} 12:00")], 120) for o, d, day, code in legs],
            [("Agency M", 310.5)])])))
        client.fetch = lambda url: self.fail("Google prices no multi-city trip as one")
        out = self.search(next_legs=[{"origin": o, "destination": d, "date": day} for o, d, day, _ in legs[1:]])
        trip = out["flights"][0]
        self.assertEqual((trip["price"], trip["seller"], trip["back"]["flights"], [x["flights"] for x in trip["more"]]),
                         (310.5, "Agency M", "JA700", ["JA701"]))
        self.assertEqual(self.searched()["s"], "AEP-MDZ.5-3-2027.MDZ-SCL.9-3-2027.SCL-AEP.14-3-2027")
        self.assertEqual((out["sellers"], out["cost"]), ("all", 1))

    def test_multi_city_joined_while_paused_says_so_without_rows(self):
        self.proxy_says["/budget"] = {"used_last_hour": 3, "blocked_at": "2026-11-10T11:00:00Z"}
        client.fetch = lambda url: self.fail("Google prices no multi-city trip as one")
        out = self.search(next_legs=[{"origin": "MDZ", "destination": "SCL", "date": "2027-03-09"}])
        self.assertEqual((out["count"], out["sellers"], out["all_sellers_in"], out["cost"]), (0, "some", None, 0))


    def test_dates_confirmed_live_on_googles_best_and_the_stored_cheapest(self):
        google = {"01": 100, "02": 101, "03": 102, "04": 103, "05": 130, "06": 131}
        client.fetch = lambda url: page([row([leg("AR1400", "AEP", "MDZ", f"{d} 08:00", f"{d} 09:50", "Aerolíneas")],
                                             google[d[-2:]], 110) for d in days(url)])
        live = {"01": 105, "02": 90, "05": 70}
        stored = [{"outbound": "2027-03-05", "inbound": None, "dias": None, "price": 60},
                  {"outbound": "2027-03-06", "inbound": None, "dias": None, "price": 99},
                  {"outbound": "2027-04-01", "inbound": None, "dias": None, "price": 10}]
        self.serve(ByDay({f"AEP-MDZ.{int(d)}-3-2027": meta_one_way(price=p).copy() for d, p in live.items()},
                         graph={"cheapflights": stored}))
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-06")
        self.assertEqual([(r["date"], r["price"], "link" in r) for r in out["dates"]],
                         [("2027-03-05", 70, True), ("2027-03-02", 90, True), ("2027-03-01", 100, False),
                          ("2027-03-03", 102, False), ("2027-03-04", 103, False), ("2027-03-06", 131, False)])
        searched = sorted(params["s"] for path, params in self.session.calls if path == "/flights/search")
        self.assertEqual(searched, [f"AEP-MDZ.{d}-3-2027" for d in (1, 2, 3, 5, 6)])
        self.assertEqual((out["cost"], out["sellers"]), (5, "all"))


    def test_dates_confirmed_on_a_stored_departure_whatever_its_stay(self):
        google = {"01": 100, "02": 101, "03": 102, "04": 130}
        client.fetch = lambda url: page([row([leg("AR1400", "AEP", "MDZ", f"{d} 08:00", f"{d} 09:50", "Aerolíneas")],
                                             google[d[-2:]], 110) for d in sorted(days(url))[:1]])
        stored = [{"outbound": "2027-03-04", "inbound": "2027-03-09", "price": 50}]
        self.serve(ByDay({"AEP-MDZ.4-3-2027.MDZ-AEP.18-3-2027": meta_one_way(price=90)}, graph={"cheapflights": stored}))
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-04", trip_days=14)
        self.assertEqual([(r["date"], r["return"], r["price"]) for r in out["dates"]][0], ("2027-03-04", "2027-03-18", 90))

    def sweep_by_trip(self, prices):
        def fetch(url):
            out, back = sorted(days(url))
            return page([row([leg("AR1400", "AEP", "MDZ", f"{out} 08:00", f"{out} 09:50", "Aerolíneas")],
                             prices.get((out, back), 500), 110)])
        client.fetch = fetch

    def trips_searched(self):
        return sorted(params["s"] for path, params in self.session.calls if path == "/flights/search")

    def test_dates_confirmed_on_a_stored_stay_in_the_range(self):
        self.sweep_by_trip({("2027-03-01", "2027-03-08"): 100, ("2027-03-02", "2027-03-09"): 101,
                            ("2027-03-03", "2027-03-10"): 102, ("2027-03-04", "2027-03-11"): 140})
        stored = [{"outbound": "2027-03-04", "inbound": "2027-03-24", "price": 40},
                  {"outbound": "2027-03-01", "inbound": "2027-03-10", "price": 50},
                  {"outbound": "2027-03-02", "inbound": "2027-03-09", "price": 60}]
        self.serve(ByDay({"AEP-MDZ.1-3-2027.MDZ-AEP.10-3-2027": meta_one_way(price=80)}, graph={"cheapflights": stored}))
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-04", trip_days=7, max_trip_days=9)
        self.assertEqual(self.trips_searched(), ["AEP-MDZ.1-3-2027.MDZ-AEP.10-3-2027", "AEP-MDZ.1-3-2027.MDZ-AEP.8-3-2027",
                                           "AEP-MDZ.2-3-2027.MDZ-AEP.9-3-2027", "AEP-MDZ.3-3-2027.MDZ-AEP.10-3-2027",
                                           "AEP-MDZ.4-3-2027.MDZ-AEP.11-3-2027"])
        first = out["dates"][0]
        self.assertEqual((first["date"], first["return"], first["price"], first["seller"], "link" in first),
                         ("2027-03-01", "2027-03-10", 80, "JetSMART", True))

    def test_dates_with_two_live_fares_on_one_date_keep_the_cheaper_with_its_return(self):
        self.sweep_by_trip({("2027-03-01", "2027-03-08"): 100, ("2027-03-02", "2027-03-09"): 100})
        stored = [{"outbound": "2027-03-01", "inbound": "2027-03-10", "price": 50},
                  {"outbound": "2027-03-02", "inbound": "2027-03-11", "price": 60}]
        # Google's return is searched first: the cheaper fare comes second on March 1 and first on March 2
        live = {"1-3-2027.MDZ-AEP.8-3-2027": 90, "1-3-2027.MDZ-AEP.10-3-2027": 80,
                "2-3-2027.MDZ-AEP.9-3-2027": 80, "2-3-2027.MDZ-AEP.11-3-2027": 90}
        self.serve(ByDay({f"AEP-MDZ.{trip}": meta_one_way(price=price) for trip, price in live.items()},
                         graph={"cheapflights": stored}))
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-02", trip_days=7, max_trip_days=9)
        self.assertEqual(len(self.trips_searched()), 4)
        self.assertEqual([(r["date"], r["return"], r["price"]) for r in out["dates"]],
                         [("2027-03-01", "2027-03-10", 80), ("2027-03-02", "2027-03-09", 80)])

    def test_dates_confirmed_on_a_stored_stay_in_the_range_before_cheaper_stays_outside_it(self):
        self.sweep_by_trip({("2027-03-01", "2027-03-08"): 100, ("2027-03-02", "2027-03-09"): 101,
                            ("2027-03-03", "2027-03-10"): 102})
        stored = [{"outbound": "2027-03-04", "inbound": "2027-03-24", "price": 40},
                  {"outbound": "2027-03-05", "inbound": "2027-03-25", "price": 41},
                  {"outbound": "2027-03-06", "inbound": "2027-03-14", "price": 45}]
        self.serve(ByDay({}, graph={"cheapflights": stored}))
        server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-06", trip_days=7, max_trip_days=9)
        self.assertIn("AEP-MDZ.6-3-2027.MDZ-AEP.14-3-2027", self.trips_searched())

    def test_dates_confirmed_on_a_stored_stay_in_the_range_once_per_date_on_a_tie(self):
        self.sweep_by_trip({("2027-03-01", "2027-03-08"): 290, ("2027-03-01", "2027-03-09"): 290,
                            ("2027-03-02", "2027-03-09"): 300, ("2027-03-02", "2027-03-10"): 301,
                            ("2027-03-03", "2027-03-10"): 302, ("2027-03-03", "2027-03-11"): 310})
        self.serve(ByDay({}, graph={"cheapflights": []}))
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-04", trip_days=7, max_trip_days=8)
        self.assertEqual(self.trips_searched(), ["AEP-MDZ.1-3-2027.MDZ-AEP.8-3-2027", "AEP-MDZ.2-3-2027.MDZ-AEP.9-3-2027",
                                           "AEP-MDZ.3-3-2027.MDZ-AEP.10-3-2027"])
        self.assertEqual(out["dates"][0], {"date": "2027-03-01", "return": "2027-03-08", "price": 290,
                                           "same_price_stays": [8]})

    def test_dates_range_one_row_per_date_at_its_cheapest_stay(self):
        prices = {("2027-03-01", "2027-03-08"): 100, ("2027-03-01", "2027-03-09"): 90, ("2027-03-01", "2027-03-10"): 90,
                  ("2027-03-02", "2027-03-09"): 80, ("2027-03-02", "2027-03-10"): 85, ("2027-03-02", "2027-03-11"): 95}

        def fetch(url):
            out, back = sorted(days(url))
            return page([row([leg("AR1400", "AEP", "MDZ", f"{out} 08:00", f"{out} 09:50", "Aerolíneas")],
                             prices[(out, back)], 110)])
        client.fetch = fetch
        self.proxy_says["/budget"] = {"used_last_hour": 3, "blocked_at": "2026-11-10T11:00:00Z"}
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-02", trip_days=7, max_trip_days=9)
        self.assertEqual(out["dates"], [{"date": "2027-03-02", "return": "2027-03-09", "price": 80},
                                        {"date": "2027-03-01", "return": "2027-03-09", "price": 90,
                                         "same_price_stays": [9]}])

    def test_dates_with_one_stay_that_loaded_are_not_missing(self):
        def fetch(url):
            out, back = sorted(days(url))
            if out == "2027-03-02" or back == "2027-03-08":
                raise TimeoutError("simulated")
            return page([row([leg("AR1400", "AEP", "MDZ", f"{out} 08:00", f"{out} 09:50", "Aerolíneas")], 100, 110)])
        client.fetch = fetch
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-03", trip_days=7, max_trip_days=8, currency="ARS")
        self.assertEqual(([r["date"] for r in out["dates"]], out["missing_dates"]),
                         (["2027-03-01", "2027-03-03"], ["2027-03-02"]))
        self.assertTrue(out["note"].startswith("Some stays failed to load on 1 date. "), out["note"])

    def test_dates_skipped_after_blocked_pages_are_missing_too(self):
        outcomes = [search._Day("2027-03-01", price=("2027-03-01", None, 100)), search._Day("2027-03-02"),
                    search._Day("2027-03-03", attempted=False, failure="skipped after repeated blocked pages")]
        self.assertEqual(search._collect(outcomes, 3, 1)[1:], (["2027-03-03"], 0, []))

    def steps(self, tool, *args, **arguments):
        """What the terminal's line says while tool runs."""
        with mock.patch.object(progress, "step") as step:
            tool(*args, **arguments)
        return [call.args[0] for call in step.call_args_list]

    def test_steps_of_a_search(self):
        self.serve(fake.Session(meta_one_way()))
        self.assertEqual(self.steps(self.terminal_search), [f"{DAY}: asking Google Flights, airlines and agencies",
                                                            f"{DAY}: waiting for airlines and agencies"])

    def test_the_mcp_draws_no_progress_line(self):
        self.serve(fake.Session(meta_one_way()))
        self.assertEqual(self.steps(self.search), [])

    def test_steps_of_a_search_do_not_say_that_google_answered_when_it_failed(self):
        def down(url):
            raise client.SearchTimeout("simulated")
        client.fetch = down
        self.serve(fake.Session(meta_one_way()))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse([step for step in self.steps(self.terminal_search) if "answered" in step])

    def test_steps_of_a_search_of_google_alone_wait_for_nobody_else(self):
        self.assertEqual(self.steps(self.terminal_search, currency="ARS"), [f"{DAY}: asking Google Flights"])

    def test_steps_of_the_dates_count_googles_then_the_ones_searched_live(self):
        self.sweep_by_trip({})
        self.serve(ByDay({}, graph={"cheapflights": []}))
        self.assertEqual(self.steps(run.cheapest_dates, origin="AEP", destination="MDZ", start_date="2027-03-01",
                                    end_date="2027-03-02", trip_days=7),
                         ["Google Flights: 0 of 2 dates", "Google Flights: 1 of 2 dates", "Google Flights: 2 of 2 dates",
                          "Airlines and agencies: date 1 of 2", "Airlines and agencies: date 2 of 2"])

    def test_steps_of_the_dates_with_several_stays_count_pages(self):
        self.sweep_by_trip({})
        steps = self.steps(run.cheapest_dates, origin="AEP", destination="MDZ", start_date="2027-03-01",
                           end_date="2027-03-01", trip_days=7, max_trip_days=8, currency="ARS")
        self.assertEqual(steps, [f"Google Flights: {n} of 2 pages" for n in (0, 1, 2)])

    def test_dates_sweep_every_stay_of_a_range(self):
        prices = {("2027-03-01", "2027-03-08"): 100, ("2027-03-01", "2027-03-09"): 95,
                  ("2027-03-02", "2027-03-09"): 120, ("2027-03-02", "2027-03-10"): None,
                  ("2027-03-03", "2027-03-10"): None, ("2027-03-03", "2027-03-11"): None}
        asked = []

        def fetch(url):
            pair = tuple(sorted(days(url)))
            asked.append(pair)
            if prices[pair] is None:
                raise TimeoutError("simulated")
            return page([row([leg("AR1400", "AEP", "MDZ", f"{pair[0]} 08:00", f"{pair[0]} 09:50", "Aerolíneas")],
                             prices[pair], 110)])
        client.fetch = fetch
        query, sweep_days, stays = date_search(DateRequest(origin="AEP", destination="MDZ", start_date="2027-03-01",
                                                               end_date="2027-03-03", trip_days=7, max_trip_days=8))
        rows, missing, partial, _ = search.dates(query, sweep_days, stays)
        self.assertEqual(sorted(asked), sorted(prices))
        self.assertEqual(sorted(rows), [("2027-03-01", "2027-03-08", 100), ("2027-03-01", "2027-03-09", 95),
                                        ("2027-03-02", "2027-03-09", 120)])
        self.assertEqual((missing, partial), (["2027-03-03"], 1))


    def two_cheaper_metasearch_fares(self):
        flights = [("JA3078", "20:00", "21:50", 82.13), ("JA3080", "21:00", "22:50", 85.0)]
        return fake.body([fake.itinerary([fake.segment([fake.flight(code, "AEP", "MDZ", f"{DAY} {up}", f"{DAY} {down}")],
                                                       110)], [("JetSMART", price)]) for code, up, down, price in flights])

    def test_joined_every_option_and_line_carries_its_link(self):
        self.google([row([SKY_AR], 120, 110, carry_on=1, checked=1)])
        self.serve(fake.Session(self.two_cheaper_metasearch_fares()))
        out = self.search()
        self.assertEqual([(r["out"]["flights"], "link" in r) for r in out["flights"]], [("JA3078", True), ("AR1400", True)])
        line, = out["others"]
        self.assertEqual((line.split(" | ")[4].split()[1], line.split(" | ")[-1][:4]), ("JA3080", "http"))

    def test_joined_a_dirty_link_or_host_leaves_only_short_links_in_the_reply(self):
        spaced, escaped, hosted = DIRTY
        good = "https://seller.test/book"
        flights = [("JA3078", "20:00", "21:50", 80, spaced), ("JA3080", "10:00", "11:50", 80, hosted),
                   ("JA3082", "08:00", "09:50", 80, good), ("LA100", "07:00", "08:50", 300, spaced),
                   ("LA102", "07:30", "09:20", 310, escaped), ("LA104", "09:30", "11:20", 320, good)]
        self.google([])
        self.serve(fake.Session(fake.body([
            fake.itinerary([fake.segment([fake.flight(code, "AEP", "MDZ", f"{DAY} {up}", f"{DAY} {down}")], 110)],
                           [("Agency", price)], url=url) for code, up, down, price, url in flights])))
        with mock.patch.object(links, "ON", True), contextlib.redirect_stderr(io.StringIO()):
            out = self.search()
        option, = out["flights"]
        self.assertEqual((option["seller"], option["price"]), ("Agency", 80))
        self.assertEqual((len(option["times"]), len(out["others"])), (2, 3))
        self.assertEqual([s.split(" | ")[-1] for s in strings(out) if "://" in s],
                         [f"{links.BASE}/{links.key(good)}"] * 2)
        self.assertFalse([s for s in strings(out) if any(unicodedata.category(c) in ("Cc", "Cf") for c in s)])

    def test_joined_a_trip_in_the_cache_answers_every_seller_while_paused(self):
        self.serve(fake.Session(meta_one_way()))
        self.search()
        self.proxy_says["/budget"] = {"used_last_hour": 9, "streak_started_at": "2026-11-10T11:55:00Z",
                                      "streak_seconds": 250, "streak_resets_in": 140}
        out = self.search(max_stops="NON_STOP")
        self.assertEqual((out["sellers"], out["cost"], out["flights"][0]["price"]), ("all", 0, 82.13))

    def test_joined_a_trip_the_metasearch_cannot_price_says_why(self):
        for arguments, why in (({"currency": "ARS"}, "USD"), ({"origin": "AEP,COR"}, "one city")):
            self.serve(fake.Session(meta_one_way()))
            note = self.search(**arguments).get("note", "")
            self.assertIn(why, note, arguments)

    def test_joined_a_dearer_fare_with_a_bag_the_cheaper_does_not_confirm_stays(self):
        self.google([row([SKY_JA], 80, 110)])
        self.serve(fake.Session(meta_one_way(price=90, checked=True)))
        rows = [r for r in self.search()["flights"] if r["out"]["flights"] == "JA3078"]
        self.assertEqual([(r["price"], r["bags"]["checked"]) for r in rows], [(80, None), (90, 1)])


    def test_google_only_dates_say_why_when_no_seller_time_is_known(self):
        client.fetch = lambda url: page([row([leg("AR1400", "AEP", "MDZ", f"{d} 08:00", f"{d} 09:50", "Aerolíneas")],
                                             100, 110) for d in days(url)])
        self.proxy_says["/budget"] = {"used_last_hour": 3, "blocked_at": "2026-11-10T11:00:00Z"}
        blocked = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-02")
        self.assertEqual((blocked["sellers"], blocked["all_sellers_in"]), ("some", None))
        self.assertIn("for hours", blocked.get("note", ""))
        self.proxy_says.clear()
        self.serve(fake.Session(override={"/flights/pull/": fake.Response(status=500, text="")}))
        failed = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-03")
        self.assertEqual((failed["sellers"], failed["all_sellers_in"], failed["cost"]), ("some", None, 1))
        self.assertIn("did not answer", failed.get("note", ""))


    def test_google_only_dates_with_missing_dates_still_say_why(self):
        def fetch(url):
            if "2027-03-02" in days(url):
                raise TimeoutError("simulated")
            return page([row([leg("AR1400", "AEP", "MDZ", f"{d} 08:00", f"{d} 09:50", "Aerolíneas")], 100, 110)
                         for d in days(url)])
        client.fetch = fetch
        self.proxy_says["/budget"] = {"used_last_hour": 3, "blocked_at": "2026-11-10T11:00:00Z"}
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-03")
        self.assertEqual(out["missing_dates"], ["2027-03-02"])
        self.assertIn("for hours", out.get("note", ""))


    def test_google_only_failed_google_page_says_what_is_missing_and_logs_the_error(self):
        def down(url):
            raise client.SearchUnreachable("connection reset")
        client.fetch = down
        self.serve(fake.Session(meta_one_way()))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = self.search()
        self.assertEqual(([r["price"] for r in out["flights"]], out["sellers"]), ([82.13], "some"))
        self.assertIn("the price reference may be missing; searching the same trip again in a few minutes", out["note"])
        lines = err.getvalue().splitlines()
        self.assertEqual([json.loads(line)["type"] for line in lines], ["google_connection"])
        self.assertFalse([line for line in lines if links.LINE.fullmatch(line)])

    def test_google_verifying_beside_metasearch_fares_has_its_own_note(self):
        def marked(url):
            raise client.SearchVerifying("Google did not send the results on 4 tries in a row", hint="Search again")
        client.fetch = marked
        self.serve(fake.Session(meta_one_way()))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = self.search()
        self.assertEqual([r["price"] for r in out["flights"]], [82.13])
        self.assertEqual(out["note"], "Google did not answer, so its fares and the price reference are missing; "
                                      "searching the same trip again now usually brings them")
        self.assertEqual([json.loads(line)["type"] for line in err.getvalue().splitlines()], ["google_verifying"])

    def test_google_only_an_empty_sweep_says_no_seller_was_searched_live(self):
        client.fetch = lambda url: page([])
        self.serve(fake.Session(meta_one_way()))
        out = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-02")
        self.assertNotIn("/flights/search", self.paths())
        self.assertEqual(out.get("note"), "Every page loaded and none had fares for these dates, so no seller was "
                                          "searched live: search_flights on a date asks every seller")
        def one_fails(url):
            if "2027-03-01" in days(url):
                raise TimeoutError("simulated")
            return page([])
        client.fetch = one_fails
        failed = server.cheapest_dates("AEP", "MDZ", "2027-03-01", "2027-03-03")
        self.assertEqual((failed["missing_dates"], failed.get("note")), (["2027-03-01"], None))


def fare(legs, price, carry_on=0, checked=0, self_transfer=False):
    """One joined fare of Google's, one Itinerary per direction: legs is a list of leg lists."""
    trips = [decode.itinerary(row(direction, price, 120, carry_on, checked, self_transfer)) for direction in legs]
    return choose.Fare(trips, price, carry_on, checked, trip=trips[0] if len(trips) == 1 else tuple(trips))


def via(code, origin, destination, departs):
    """A one-stop direction through COR, leaving at departs (HH:MM) on DAY."""
    hour = int(departs[:2])
    return [leg(code, origin, "COR", f"{DAY} {departs}", f"{DAY} {hour + 1:02d}:30", "JetSMART"),
            leg(code[:2] + str(int(code[2:]) + 1), "COR", destination, f"{DAY} {hour + 3:02d}:00",
                f"{DAY} {hour + 4:02d}:00", "JetSMART")]


def direct(code, origin, destination, departs):
    hour = int(departs[:2])
    return [leg(code, origin, destination, f"{DAY} {departs}", f"{DAY} {hour + 2:02d}:00", "JetSMART")]


class Lines(Base):
    def setUp(self):
        super().setUp()
        self.real_fetch = client.fetch

    def tearDown(self):
        client.fetch = self.real_fetch
        super().tearDown()

    def test_a_line_carries_layovers_and_flags(self):
        cheapest = row([leg("AA1", "EZE", "BOS", "2026-12-10 06:00", "2026-12-10 16:00", "American")], 700, 600, carry_on=1)
        client.fetch = lambda url: page([REGIONAL, NIGHT, cheapest])
        self.serve(fake.Session(fake.EMPTY))
        out = server.search_flights("EZE", "BOS", "2026-12-10")
        self.assertEqual([" | ".join(line.split(" | ")[:-1]) for line in out["others"]], [
            "845.00 | Aerolíneas Argentinas, Delta | google.com | bags 1/? | EZE-JFK/LGA-BOS AR1300 DL2100 "
            "2026-12-10 19:40 > 2026-12-11 08:20 14.7 h, layovers JFK 170 min overnight airport change",
            "980.00 | American | google.com | bags 1/0 | EZE-JFK-BOS AA900 AA4357 2026-12-10 22:00 > 2026-12-11 09:40 "
            "13.7 h, layovers JFK 105 min, operated AA4357 by Republic Airways as American Eagle"])
        self.assertTrue(all(line.split(" | ")[-1].startswith("http") for line in out["others"]))

    def test_times_are_lines_up_to_2_with_their_total(self):
        same = [row([leg(f"AA{n}", "EZE", "BOS", f"2026-12-10 0{n}:00", f"2026-12-10 1{n}:00", "American")], 700, 600)
                for n in range(7)]
        client.fetch = lambda url: page(same)
        self.serve(fake.Session(fake.EMPTY))
        option, = server.search_flights("EZE", "BOS", "2026-12-10")["flights"]
        self.assertEqual((len(option["times"]), option["times_total"]), (2, 6))
        self.assertTrue(option["times"][0].startswith("2026-12-10 01:00 > 2026-12-10 11:00 AA1 10.0 h | http"))

    def test_a_time_says_its_own_hours_and_layover_lengths(self):
        def via_mia(n, connect):
            return row([leg(f"AA{n}", "EZE", "MIA", "2026-12-10 06:00", "2026-12-10 14:00", "American"),
                        leg(f"AA{n + 1}", "MIA", "BOS", f"2026-12-10 {connect}", "2026-12-10 20:00", "American")], 700,
                       840 if connect == "17:00" else 900)
        client.fetch = lambda url: page([via_mia(10, "17:00"), via_mia(20, "18:00")])
        self.serve(fake.Session(fake.EMPTY))
        option, = server.search_flights("EZE", "BOS", "2026-12-10")["flights"]
        self.assertEqual(option["times"][0].split(" | ")[0],
                         "2026-12-10 06:00 > 2026-12-10 20:00 AA20 AA21 15.0 h, layovers MIA 240 min")

    def test_by_airline_leaves_out_the_avoided_airlines(self):
        client.fetch = lambda url: page([])
        self.serve(fake.Session(fake.ROUND_TRIP))
        out = server.search_flights("EZE", "MAD", "2027-04-14", "2027-04-28", avoid_airlines=["UX"])
        self.assertEqual([a["airline"] for a in out["by_airline"]], ["Iberia"])


class LimitIsTheTotal(Joined):
    """limit counts the flights of a reply: the options, then the cheapest of every other itinerary as lines, then the
    codeshares. An option's other times come apart, up to 2."""

    def setUp(self):
        super().setUp()
        self.serve(fake.Session(fake.EMPTY))

    def via_cor(self, n, price, carry_on=None):
        return row([leg(f"JA{n}", "AEP", "COR", f"{DAY} 0{n}:00", f"{DAY} 0{n}:50", "JetSMART"),
                    leg(f"JA{n + 50}", "COR", "MDZ", f"{DAY} 1{n}:00", f"{DAY} 1{n}:50", "JetSMART")], price, 650,
                   carry_on=carry_on)

    def prices(self, out):
        return [r["price"] for r in out["flights"]], [float(line.split(" | ")[0]) for line in out["others"]]

    def test_the_default_reply_holds_5_flights_and_its_lines_are_the_cheapest_of_all(self):
        self.google([self.via_cor(n + 1, price) for n, price in enumerate([760, 700, 790, 720, 750, 710, 780, 730])])
        out = self.search()
        self.assertEqual(self.prices(out), ([700], [710, 720, 730, 750]))
        self.assertEqual(out["others_total"], 7)

    def test_the_options_come_before_the_lines_and_the_cheapest_first(self):
        nonstop = row([leg("JA9", "AEP", "MDZ", f"{DAY} 20:00", f"{DAY} 21:50", "JetSMART")], 600, 110)
        self.google([self.via_cor(1, 500), self.via_cor(2, 520, carry_on=1), self.via_cor(3, 530), self.via_cor(4, 540),
                     nonstop])
        self.assertEqual(self.prices(self.search()), ([500, 520, 600], [530, 540]))
        self.assertEqual(self.prices(self.search(limit=2)), ([500, 600], []))
        out = self.search(limit=1)
        self.assertEqual((self.prices(out), out["others_total"]), (([500], []), 4))

    def test_other_times_come_apart_up_to_2(self):
        self.google([self.via_cor(n, 500) for n in range(1, 5)] + [self.via_cor(5, 510)])
        out = self.search(limit=1)
        option, = out["flights"]
        self.assertEqual((len(option["times"]), option["times_total"], out["others"], out["others_total"]),
                         (2, 3, [], 1))

    def test_a_multi_city_trip_counts_its_flights_the_same(self):
        def trip(n, price):
            legs = [("AEP", "MDZ", DAY), ("MDZ", "SCL", "2027-03-09"), ("SCL", "AEP", "2027-03-14")]
            return fake.itinerary([fake.segment([fake.flight(f"JA{n}{i}", o, d, f"{day} 10:00", f"{day} 12:00")], 120)
                                   for i, (o, d, day) in enumerate(legs)], [("Agency M", price)])
        self.serve(fake.Session(fake.body([trip(n, 300 + 10 * n) for n in range(4)])))
        client.fetch = lambda url: self.fail("Google prices no multi-city trip as one")
        out = self.search(next_legs=[{"origin": "MDZ", "destination": "SCL", "date": "2027-03-09"},
                                     {"origin": "SCL", "destination": "AEP", "date": "2027-03-14"}], limit=2)
        self.assertEqual((self.prices(out), out["others_total"]), (([300], [310]), 3))


class Options(unittest.TestCase):
    """Up to 3 options, cheapest first, each after the first adding something the ones before lack; the other times at
    an option's fare travel with it, and every other itinerary goes to the rest."""

    def picked(self, found):
        options, rest = choose.options(found)
        return [(o.directions[0].legs[0].flight_number, adds, [t.directions[0].legs[0].flight_number for t in times])
                for o, adds, times in options], [f.directions[0].legs[0].flight_number for f in rest]

    def test_up_to_3_options_each_adding_something_with_their_times(self):
        found = [fare([via("JA100", "AEP", "MDZ", "06:00")], 80, self_transfer=True),
                 fare([via("JA200", "AEP", "MDZ", "07:00")], 85),
                 fare([direct("JA300", "AEP", "MDZ", "08:00")], 90),
                 fare([direct("JA400", "AEP", "MDZ", "09:00")], 100, carry_on=1),
                 fare([via("JA500", "AEP", "MDZ", "10:00")], 80, self_transfer=True)]
        self.assertEqual(self.picked(found), ([("100", [], ["500"]), ("200", ["single_ticket"], []),
                                               ("300", ["nonstop"], [])], ["400"]))

    def test_a_dearer_fare_adding_nothing_goes_to_the_rest_even_with_room(self):
        found = [fare([via("JA100", "AEP", "MDZ", "06:00")], 80), fare([via("JA600", "AEP", "MDZ", "11:00")], 120)]
        self.assertEqual(self.picked(found), ([("100", [], [])], ["600"]))

    def test_another_airport_counts_only_at_the_ends_of_the_outbound(self):
        through_mdq = [leg("JA700", "AEP", "MDQ", f"{DAY} 06:00", f"{DAY} 07:00", "JetSMART"),
                       leg("JA701", "MDQ", "MDZ", f"{DAY} 09:00", f"{DAY} 11:00", "JetSMART")]
        found = [fare([via("JA100", "AEP", "MDZ", "06:00")], 80), fare([through_mdq], 85),
                 fare([via("JA800", "EZE", "MDZ", "06:00")], 90)]
        self.assertEqual(self.picked(found), ([("100", [], []), ("800", ["other_airport"], [])], ["700"]))

    def test_a_time_flies_the_same_airlines_through_the_same_airports(self):
        through_mdq = [leg("JA700", "AEP", "MDQ", f"{DAY} 06:00", f"{DAY} 07:00", "JetSMART"),
                       leg("JA701", "MDQ", "MDZ", f"{DAY} 09:00", f"{DAY} 11:00", "JetSMART")]
        other_airline = [leg("FO900", "AEP", "COR", f"{DAY} 12:00", f"{DAY} 13:30", "Flybondi"),
                         leg("FO901", "COR", "MDZ", f"{DAY} 15:00", f"{DAY} 16:00", "Flybondi")]
        found = [fare([via("JA100", "AEP", "MDZ", "06:00")], 80), fare([through_mdq], 80), fare([other_airline], 80),
                 fare([via("JA200", "AEP", "MDZ", "09:00")], 80)]
        self.assertEqual(self.picked(found), ([("100", [], ["200"])], ["700", "900"]))

    def test_the_cheapest_nonstop_keeps_a_place_over_cheaper_options_that_add_other_things(self):
        found = [fare([via("JA100", "AEP", "MDZ", "06:00")], 80, self_transfer=True),
                 fare([via("JA200", "AEP", "MDZ", "07:00")], 85),
                 fare([via("JA300", "EZE", "MDZ", "08:00")], 90),
                 fare([direct("DM400", "AEP", "MDZ", "09:00")], 150)]
        self.assertEqual(self.picked(found), ([("100", [], []), ("200", ["single_ticket"], []), ("400", ["nonstop"], [])],
                                              ["300"]))

    def test_a_nonstop_in_one_direction_adds_when_no_option_has_one_there(self):
        found = [fare([via("JA100", "AEP", "MDZ", "06:00"), via("JA110", "MDZ", "AEP", "06:00")], 150),
                 fare([direct("JA200", "AEP", "MDZ", "08:00"), via("JA210", "MDZ", "AEP", "07:00")], 160),
                 fare([direct("JA300", "AEP", "MDZ", "09:00"), via("JA310", "MDZ", "AEP", "08:00")], 165),
                 fare([via("JA400", "AEP", "MDZ", "10:00"), direct("JA410", "MDZ", "AEP", "09:00")], 170)]
        self.assertEqual(self.picked(found), ([("100", [], []), ("200", ["nonstop"], []), ("400", ["nonstop"], [])],
                                              ["300"]))


if __name__ == "__main__":
    unittest.main()
