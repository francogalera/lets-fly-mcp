"""The metasearch on answers written by hand: the search flow and its stop rule, the decoder, blocks, the cache and
the budget and the proxy's shared count, the dates over GraphQL, and the two tools."""
import contextlib
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_metasearch as fake
from fake_pages import leg, page, row
from letsfly import links, models
from letsfly.cli import run
from letsfly.mcp import server
from letsfly.sources import metasearch
from letsfly.sources.google import client

NOW = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
TRIP = [("EZE", "MAD", "2027-04-14"), ("MAD", "EZE", "2027-04-28")]
DIRTY = ["https://seller.test/a b\x1b[2J", "https://seller.test/\x1b[31mx", "https://evil\x1bc.com/pay"]


def strings(x):
    """Every string inside x, keys included."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict | list):
        for item in (x if isinstance(x, list) else [*x, *x.values()]):
            yield from strings(item)


class Base(unittest.TestCase):
    def setUp(self):
        self.real = metasearch._session, metasearch.sleep, models.now, metasearch._proxy
        self.clock = [NOW]
        self.proxied, self.proxy_says = [], {}
        metasearch._proxy = self.proxy
        vars(metasearch._local).pop("spend", None)
        self.slept = []
        metasearch.sleep = self.slept.append
        models.now = lambda: self.clock[0]
        metasearch._cache.clear()
        metasearch._spent.clear()
        metasearch._graphed.clear()
        metasearch._blocked[0] = None
        self.serve(fake.Session())

    def tearDown(self):
        metasearch._session, metasearch.sleep, models.now, metasearch._proxy = self.real
        vars(metasearch._local).pop("spend", None)
        metasearch._cache.clear()
        metasearch._spent.clear()
        metasearch._graphed.clear()
        metasearch._blocked[0] = None

    def serve(self, session):
        self.session = session
        metasearch._session = lambda: session

    def paths(self):
        return [path for path, _ in self.session.calls]

    def searched(self):
        return next(params for path, params in self.session.calls if path == "/flights/search")

    def proxy(self, method, path):
        self.proxied.append((method, path))
        return self.proxy_says.get(path)


class Search(Base):
    def test_key_has_one_leg_per_direction_without_leading_zeros(self):
        self.assertEqual(metasearch.key(TRIP), "EZE-MAD.14-4-2027.MAD-EZE.28-4-2027")

    def test_it_polls_meta_every_half_second_until_final_then_pulls_once(self):
        result, cost = metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual((cost, result["complete"]), (1, True))
        self.assertEqual(self.paths(), ["/graphql-cdn", "/flights/search"] + ["/flights/pull/s1/meta"] * 3
                         + ["/flights/rpull/s1"])
        self.assertEqual(self.slept, [0.5, 0.5, 0.5])
        self.assertEqual(self.session.calls[-1][1], {"v": "final"})
        self.assertEqual(self.searched(), {"s": "EZE-MAD.14-4-2027.MAD-EZE.28-4-2027", "countryCode": "AR",
                                           "numAdults": 1, "currency": "USD"})

    def test_a_slow_spend_note_does_not_hold_back_the_first_poll(self):
        polled, seen = threading.Event(), []

        class Polls(fake.Session):
            def get(self, url, params=None, headers=None, timeout=None):
                if url.endswith("/meta"):
                    polled.set()
                return super().get(url, params, headers, timeout)

        def proxy(method, path):
            if path == "/budget/spend":
                seen.append(polled.wait(2))
            return None
        self.serve(Polls())
        metasearch._proxy = proxy
        metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual((seen, metasearch.spent()), ([True], True))

    def test_without_final_in_30_s_it_pulls_what_there_is_and_says_so(self):
        self.serve(fake.Session(versions=(4,)))
        result, _ = metasearch.search(TRIP, 1, "ECONOMY")
        self.assertFalse(result["complete"])
        self.assertEqual(self.paths().count("/flights/pull/s1/meta"), 60)
        self.assertEqual(sum(self.slept), 30)
        self.assertEqual(len(result["offers"]), 3)

    def test_a_cabin_other_than_economy_goes_in_the_search(self):
        metasearch.search(TRIP, 2, "BUSINESS")
        self.assertEqual((self.searched()["cabinClass"], self.searched()["numAdults"]), ("Business", 2))

    def test_the_decoder_reads_templates_lists_of_them_and_leading_zeros(self):
        packed = [{"a": 1, "b": {"n": [0, 4, 5]}}, [1, 2, [2, [0, 6]], 3, [2, []]], [0, 7, 8], [], {}]
        self.assertEqual(metasearch.unpack(packed), [
            {"a": 1, "b": {"n": [4, 5]}}, {"a": 2, "b": {"n": [6]}}, {"a": 3, "b": {"n": []}}, [7, 8], [], {}])
        self.assertEqual(metasearch.unpack(fake.pack(fake.ROUND_TRIP)), fake.ROUND_TRIP)

    def test_each_offer_keeps_its_total_price_sellers_bags_fees_and_link(self):
        nonstop, glued, operated = metasearch.search(TRIP, 1, "ECONOMY")[0]["offers"]
        self.assertEqual((nonstop.price, nonstop.sellers), (1100.0, [("Iberia", 1100.0), ("Agency A", 1150.5)]))
        self.assertEqual((nonstop.carry_on, nonstop.checked), (1, 1))
        self.assertEqual((nonstop.bag_fee, nonstop.changes, nonstop.refunds), ("included", 150.0, "included"))
        self.assertEqual(nonstop.link, "https://seller.test/book")
        self.assertEqual((glued.carry_on, glued.checked, glued.bag_fee, glued.refunds), (0, 0, 120.0, None))
        self.assertEqual(glued.link, metasearch.WEB + "/flights/getredir?u=x")
        self.assertIsNone(operated.link)

    def test_each_link_names_the_site_it_opens_and_a_dirty_link_or_host_is_no_link(self):
        longest = ".".join(["a" * 63] * 3 + ["b" * 61])
        cases = {"https://seller.test/book": "seller.test",
                 "https://www.despegar.com.ar@evil.test/pay": "evil.test",
                 "https://\u0430pple.com/pay": "xn--pple-43d.com",
                 "/flights/getredir?u=x": "www.turismocity.com.ar",
                 "https://" + "a" * 64 + ".test/pay": None,
                 "http://seller.test/book": None,
                 **dict.fromkeys(DIRTY),
                 "https://seller.test/book\n": None,
                 "https://evil.test\\@good.test/pay": None,  # a browser reads the \ as / and opens evil.test
                 "https://a_b.test/pay": None,
                 "https://swi\u00df.com/pay": None,  # it would show as swiss.com, and a browser opens xn--swi-7ka.com
                 f"https://{longest}/pay": longest,
                 f"https://{longest}b/pay": None}
        for url, site in cases.items():
            with self.subTest(ascii(url)):
                metasearch._cache.clear()
                self.serve(fake.Session(result=fake.body([fake.itinerary(
                    [fake.segment([fake.flight("JA3078", "AEP", "MDZ", "2027-03-05 20:00", "2027-03-05 21:50")], 110)],
                    [("JetSMART", 82.13)], url=url)])))
                row, = run.meta_flights("AEP", "MDZ", "2027-03-05")["flights"]
                link = None if site is None else metasearch.WEB + url if url.startswith("/") else url
                self.assertEqual((row.get("site"), row.get("link")), (site, link))

    def test_a_link_that_cannot_be_decoded_costs_only_itself(self):
        for encoded in "%C3%A9", "a", "%2F%2F8%3D":  # not ASCII, not base64, not UTF-8
            with self.subTest(encoded):
                metasearch._cache.clear()
                flights = [[fake.segment([fake.flight(code, "AEP", "MDZ", "2027-03-05 20:00", "2027-03-05 21:50")], 110)]
                           for code in ("JA3078", "JA3080")]
                odd, good = fake.itinerary(flights[0], [("Odd", 80.0)]), fake.itinerary(flights[1], [("Good", 90.0)])
                odd["bestPrice"]["base64"] = encoded
                self.serve(fake.Session(result=fake.body([odd, good])))
                offers = metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")[0]["offers"]
                self.assertEqual([(o.sellers, o.link, o.site) for o in offers],
                                 [([("Odd", 80.0)], None, None),
                                  ([("Good", 90.0)], "https://seller.test/book", "seller.test")])

    def test_each_direction_keeps_legs_layovers_and_separate_tickets(self):
        _, glued, operated = metasearch.search(TRIP, 1, "ECONOMY")[0]["offers"]
        out, back = glued.directions
        self.assertEqual([(leg.airline_name, leg.flight_number) for leg in out.legs], [("JetSMART", "3070"), ("Air Europa", "26")])
        self.assertEqual((out.minutes, out.self_transfer), (1180, True))
        stop = out.layovers[0]
        self.assertEqual((stop.airport, stop.minutes, stop.overnight, stop.change_of_airport), ("GRU", 220, True, False))
        self.assertEqual(back.layovers[0].minutes, 200)
        self.assertEqual(operated.directions[0].legs[0].operator, "LATAM")
        self.assertEqual(operated.directions[0].legs[0].departs, datetime(2027, 4, 14, 6, 0))

    def test_an_empty_result_has_no_offers_and_is_not_kept(self):
        self.serve(fake.Session(result=fake.EMPTY, versions=("final",)))
        result, _ = metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual((result["offers"], result["matrix"], result["complete"]), ([], [], True))
        self.session.result = fake.ROUND_TRIP
        result, cost = metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual((cost, len(result["offers"])), (1, 3))
        self.assertEqual(self.paths().count("/flights/search"), 2)

    def test_a_seller_cheaper_than_the_best_price_carries_the_row(self):
        cheaper = {"providerName": "Agency Y", "price": {"value": 990.0, "currency": "USD", "changes": 50.0},
                   "base64": fake.link("https://y.test/book"), "cabinBaggageIncluded": [[False]],
                   "baggageIncluded": [[True]], "hasBaggageIncluded": True}
        trip = fake.itinerary([fake.segment([fake.flight("JA3078", "AEP", "MDZ", "2027-03-05 20:00", "2027-03-05 21:50")],
                                            110)], [("Agency X", 1000.0)], carry_on=True, checked=False,
                              fees={"changes": 80.0})
        trip["providers"].append(cheaper)
        self.serve(fake.Session(result=fake.body([trip])))
        offer, = metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")[0]["offers"]
        self.assertEqual((offer.price, offer.sellers), (990.0, [("Agency Y", 990.0), ("Agency X", 1000.0)]))
        self.assertEqual((offer.link, offer.carry_on, offer.checked, offer.bag_fee, offer.changes),
                         ("https://y.test/book", 0, 1, "included", 50.0))

    def test_the_same_search_within_15_minutes_costs_nothing_and_asks_nothing(self):
        metasearch.search(TRIP, 1, "ECONOMY")
        asked = len(self.session.calls)
        self.clock[0] = NOW + timedelta(minutes=14)
        self.assertEqual(metasearch.search(TRIP, 1, "ECONOMY")[1], 0)
        self.assertEqual(len(self.session.calls), asked)
        self.assertEqual(metasearch.search(TRIP, 2, "ECONOMY")[1], 1)
        self.clock[0] = NOW + timedelta(minutes=16)
        self.assertEqual(metasearch.search(TRIP, 1, "ECONOMY")[1], 1)

    def test_the_budget_counts_real_searches_of_the_last_hour(self):
        metasearch.search(TRIP, 1, "ECONOMY")
        metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual(metasearch.budget(), {"used_last_hour": 1, "streak_started_at": "2026-11-10T12:00:00Z",
                                               "streak_seconds": 0, "safe_streak_seconds": 240, "shared": False})
        self.clock[0] = NOW + timedelta(minutes=30)
        metasearch.search(TRIP, 2, "ECONOMY")
        self.assertEqual(metasearch.budget()["used_last_hour"], 2)
        self.clock[0] = NOW + timedelta(minutes=61)
        self.assertEqual(metasearch.budget()["used_last_hour"], 1)

    def test_a_403_blocks_this_session_and_nothing_is_asked_again(self):
        self.serve(fake.Session(override={"/flights/search": fake.Response(status=403, text="")}))
        with self.assertRaises(metasearch.MetasearchBlocked) as caught:
            metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual(caught.exception.hint, metasearch.BLOCKED_HINT)
        self.assertEqual(self.paths(), ["/graphql-cdn", "/flights/search"])
        with self.assertRaises(metasearch.MetasearchBlocked):
            metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")
        self.assertEqual(self.paths(), ["/graphql-cdn", "/flights/search"])

    def test_a_block_in_the_middle_of_the_polls_also_stops_the_session(self):
        self.serve(fake.Session(override={"/flights/pull/": fake.Response(status=403, text="")}))
        with self.assertRaises(metasearch.MetasearchBlocked):
            metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual(metasearch.budget()["used_last_hour"], 1)

    def test_a_challenge_is_its_own_error_and_does_not_block_the_session(self):
        challenge = fake.Response(status=403, headers={"cf-mitigated": "challenge"}, text="<html>Just a moment...")
        self.serve(fake.Session(override={"/flights/search": challenge}))
        with self.assertRaises(metasearch.MetasearchChallenge):
            metasearch.search(TRIP, 1, "ECONOMY")
        self.assertIsNone(metasearch._blocked[0])

    def test_other_answers_are_typed(self):
        for response, error in ((fake.Response(status=502, text=""), metasearch.MetasearchRefused),
                                (fake.Response(text="<html>"), metasearch.MetasearchUnreadable),
                                (fake.Response({"version": 0}), metasearch.MetasearchUnreadable)):
            with self.subTest(error.kind):
                self.serve(fake.Session(override={"/flights/search": response}))
                with self.assertRaises(error):
                    metasearch.search(TRIP, 1, "ECONOMY")

    def test_a_code_is_one_airport_or_a_city_code(self):
        self.assertEqual([metasearch.code(c, "origin") for c in ("eze", "BUE", "NYC", "SAEZ")], ["EZE", "BUE", "NYC", "EZE"])
        with self.assertRaises(models.ParseError) as caught:
            metasearch.code("EZE,AEP", "origin")
        self.assertEqual(caught.exception.param, "origin")


# The results page's query as the web sent it on 2026-11-12 (one way), and with the round trip's part as its code adds it
ONE_WAY_QUERY = (
    "query ($iso: String!, $iata: String!, $iata2: String!, $iata3: String!, $dep2: String!, $dep3: String!, $route: String) "
    "{ alliances { id name airlines { iata } }, arrival2:airport (iata: $iata2, iso: $iso) { iata hardcoded_city "
    "hardcoded_country country_code latitud longitud region { id } city { id name slug slug_name country { id name } } }, "
    "arrival3:airport (iata: $iata3, iso: $iso) { city { id name } }, departure2:airport (iata: $dep2, iso: $iso) { city "
    "{ id } }, departure3:airport (iata: $dep3, iso: $iso) { city { id } }, providerIata{ provider iata provider_iata_id }, "
    "compareUnit (iata: $iata, country: $iso, route: $route) { provider_name provider_img search_url disallowed_trip_type } }")
ROUND_TRIP_QUERY = ONE_WAY_QUERY.replace(
    "$route: String) { alliances",
    "$route: String, $currency: String!, $arr: String!, $outbound: String!, $inbound: String) { statsLast90(currency: "
    "$currency, iso: $iso, departure: $iata, arrival: $arr, outbound: $outbound, inbound: $inbound) { avg_price created } "
    "alliances")
HISTORY = [{"avg_price": 1056.4583, "created": "2026-11-07"}, {"avg_price": 937.71, "created": "2026-08-25"},
           {"avg_price": None, "created": "2026-09-01"}]


class PageQuery(Base):
    """Before each search, the results page's GraphQL query, as the web sends it."""

    def test_a_one_way_sends_the_webs_query_before_the_search(self):
        self.serve(fake.Session(result=fake.ONE_WAY))
        result, _ = metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")
        self.assertEqual(self.paths()[:2], ["/graphql-cdn", "/flights/search"])
        self.assertEqual(self.session.calls[0][1], {
            "query": ONE_WAY_QUERY,
            "variables": '{"iso":"AR","iata":"AEP","iata2":"","iata3":"","dep2":"","dep3":"","route":"AEP-MDZ",'
                         '"arr":"MDZ","outbound":"2027-03-05","currency":"USD"}'})
        self.assertEqual(self.session.sent[0], ({"device": "desktop"}, 5))
        self.assertEqual(self.session.sent[1], (None, 60))
        self.assertIsNone(result["history"])

    def test_a_round_trip_asks_for_the_90_day_history_with_the_return(self):
        self.serve(fake.Session(graph={"statsLast90": HISTORY}))
        result, _ = metasearch.search(TRIP, 1, "ECONOMY", round_trip=True)
        self.assertEqual(self.session.calls[0][1], {
            "query": ROUND_TRIP_QUERY,
            "variables": '{"iso":"AR","iata":"EZE","iata2":"","iata3":"","dep2":"","dep3":"","route":"EZE-MAD",'
                         '"arr":"MAD","outbound":"2027-04-14","inbound":"2027-04-28","currency":"USD"}'})
        self.assertEqual(result["history"], [("2026-08-25", 937.71), ("2026-11-07", 1056.46)])

    def test_a_multi_city_trip_names_its_second_and_third_legs(self):
        legs = [("EZE", "MAD", "2027-05-03"), ("MAD", "BCN", "2027-05-10"), ("BCN", "FCO", "2027-05-14"),
                ("FCO", "EZE", "2027-05-20")]
        self.serve(fake.Session(graph={"statsLast90": HISTORY}))
        result, _ = metasearch.search(legs, 1, "ECONOMY")
        self.assertEqual(self.session.calls[0][1], {
            "query": ONE_WAY_QUERY,
            "variables": '{"iso":"AR","iata":"EZE","iata2":"BCN","iata3":"FCO","dep2":"MAD","dep3":"BCN",'
                         '"route":"EZE-MAD","arr":"MAD","outbound":"2027-05-03","inbound":"2027-05-10","currency":"USD"}'})
        self.assertIsNone(result["history"])

    def test_two_legs_back_and_forth_not_asked_as_a_round_trip_go_as_multi_city(self):
        metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual(self.session.calls[0][1]["query"], ONE_WAY_QUERY)
        self.assertIn('"iata2":"EZE","iata3":"","dep2":"MAD"', self.session.calls[0][1]["variables"])

    def test_a_cached_search_sends_no_query(self):
        metasearch.search(TRIP, 1, "ECONOMY", round_trip=True)
        self.assertEqual(metasearch.search(TRIP, 1, "ECONOMY", round_trip=True)[1], 0)
        self.assertEqual(self.paths().count("/graphql-cdn"), 1)

    def test_a_failing_query_leaves_the_search_whole(self):
        for answer in (fake.Response(status=502, text=""), fake.Response(status=400, text="{}"),
                       fake.Response(text="<html>"), fake.Response({"data": None, "errors": [{"message": "x"}]})):
            with self.subTest(answer.text):
                metasearch._cache.clear()
                self.serve(fake.Session(override={"/graphql-cdn": answer}))
                result, cost = metasearch.search(TRIP, 1, "ECONOMY", round_trip=True)
                self.assertEqual((cost, len(result["offers"]), result["history"]), (1, 3, None))
                self.assertEqual(self.paths()[:2], ["/graphql-cdn", "/flights/search"])

    def test_a_block_or_a_challenge_on_the_query_sends_no_search(self):
        challenge = fake.Response(status=403, headers={"cf-mitigated": "challenge"}, text="<html>Just a moment...")
        for answer, error in ((challenge, metasearch.MetasearchChallenge),
                              (fake.Response(status=403, text=""), metasearch.MetasearchBlocked)):
            with self.subTest(error.kind):
                self.serve(fake.Session(override={"/graphql-cdn": answer}))
                with self.assertRaises(error):
                    metasearch.search(TRIP, 1, "ECONOMY")
                self.assertEqual(self.paths(), ["/graphql-cdn"])


class SharedCache(Base):
    """The commands that share a container: each one is a process, so it starts with nothing in memory."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.results = os.path.join(folder.name, "results")
        for patch in (mock.patch.object(metasearch, "SHARED", True), mock.patch.object(metasearch, "RESULTS", self.results),
                      mock.patch.object(metasearch, "SEARCH", os.path.join(folder.name, "search"))):
            patch.start()
            self.addCleanup(patch.stop)

    def command(self, *args, **kwargs):
        metasearch._cache.clear()
        return metasearch.search(*(args or (TRIP, 1, "ECONOMY")), **kwargs)

    def searches(self):
        return self.paths().count("/flights/search")

    def test_shared_cache_answers_the_next_command_whole_and_for_free(self):
        self.serve(fake.Session(graph={"statsLast90": [{"created": "2026-11-01", "avg_price": 900.5}]}))
        first, _ = self.command(TRIP, 1, "ECONOMY", round_trip=True)
        again, cost = self.command(TRIP, 1, "ECONOMY", round_trip=True)
        self.assertEqual((cost, self.searches(), self.paths().count("/graphql-cdn")), (0, 1, 1))
        self.assertEqual(again["offers"], first["offers"])
        self.assertEqual(len(again["offers"]), 3)
        self.assertEqual([list(day) for day in again["history"]], [["2026-11-01", 900.5]])
        self.assertEqual({k: again[k] for k in ("matrix", "complete", "names")},
                         {k: first[k] for k in ("matrix", "complete", "names")})

    def test_shared_cache_keeps_each_trip_cabin_and_number_of_adults_apart(self):
        for args in ((TRIP, 1, "ECONOMY"), (TRIP, 2, "ECONOMY"), (TRIP, 1, "BUSINESS"), (TRIP[:1], 1, "ECONOMY")):
            self.assertEqual(self.command(*args)[1], 1)
        self.assertEqual(self.searches(), 4)

    def test_shared_cache_ends_after_15_minutes(self):
        self.command()
        self.clock[0] = NOW + timedelta(minutes=14, seconds=59)
        self.assertEqual(self.command()[1], 0)
        self.clock[0] = NOW + timedelta(minutes=15)
        self.assertEqual(self.command()[1], 1)

    def test_shared_cache_drops_the_files_of_old_searches(self):
        self.command()
        old = os.path.join(self.results, os.listdir(self.results)[0])
        os.utime(old, (time.time() - 901, time.time() - 901))
        self.command(TRIP, 2, "ECONOMY")
        self.assertEqual(len(os.listdir(self.results)), 1)
        self.assertFalse(os.path.exists(old))

    def test_shared_cache_prints_the_links_again_for_this_command_to_keep(self):
        with mock.patch.object(links, "ON", True), contextlib.redirect_stderr(io.StringIO()):
            run.meta_flights(*TRIP[0])
        metasearch._cache.clear()
        with mock.patch.object(links, "ON", True), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(run.meta_flights(*TRIP[0])["cost"], 0)
        self.assertIn(f"LINK {links.key('https://seller.test/book')} https://seller.test/book\n", err.getvalue())

    def test_shared_cache_keeps_no_empty_result(self):
        self.serve(fake.Session(result=fake.EMPTY))
        self.assertEqual((self.command()[1], self.command()[1]), (1, 1))

    def test_shared_cache_that_cannot_be_written_only_costs_a_search(self):
        with open(self.results, "w"):  # a file where the folder goes
            pass
        result, cost = self.command()
        self.assertEqual((cost, len(result["offers"])), (1, 3))

    def test_shared_cache_is_off_for_a_process_of_its_own(self):
        with mock.patch.object(metasearch, "SHARED", False):
            self.command()
            self.assertEqual(self.command()[1], 1)
        self.assertFalse(os.path.exists(self.results))

    def test_shared_cache_waits_for_the_search_of_another_command(self):
        with open(metasearch.SEARCH, "a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            waiting = threading.Thread(target=self.command)
            waiting.start()
            waiting.join(0.3)
            self.assertEqual((waiting.is_alive(), self.searches()), (True, 0))
        waiting.join(5)
        self.assertEqual(self.searches(), 1)


class GraphQL(Base):
    def query(self):
        path, params = self.session.calls[-1]
        self.assertEqual(path, "/graphql-cdn")
        return params["query"]

    def test_stored_trips_come_with_their_dates_and_one_way_says_so(self):
        self.serve(fake.Session(graph={"cheapflights": [
            {"outbound": "2027-04-11", "inbound": "2027-04-25", "price": 550.004},
            {"outbound": "2027-04-12\x1b[2J", "inbound": None, "price": 500}, {"outbound": "2027-04-13", "price": None}]}))
        self.assertEqual(metasearch.cheapflights("BUE", "MAD", True, "2027-04-01", "2027-04-30", 5), [("2027-04-11", "2027-04-25", 550.0)])
        self.assertNotIn("oneWay", self.query())
        self.assertIn('dateStart: "2027-04-01", dateEnd: "2027-04-30", limit: 5', self.query())
        metasearch.cheapflights("BUE", "MAD", False, "2027-04-01", "2027-04-30", 5)
        self.assertIn("oneWay: true", self.query())

    def test_graphql_goes_by_get_with_the_device_header_and_costs_no_search(self):
        metasearch.cheapflights("BUE", "MAD", True, "2027-04-01", "2027-04-30", 5)
        self.assertEqual(metasearch.budget()["used_last_hour"], 0)
        self.assertTrue(self.query().startswith("query { r: cheapflights("))
        self.assertEqual(self.session.sent[-1][0], {"device": "desktop"})

    def test_a_refused_or_unreadable_query_is_metasearch_page(self):
        refused = fake.Response({"errors": [{"message": "Cannot query field"}]}, status=400)
        for answer in (refused, fake.Response({"data": None, "errors": [{"message": "x"}]}), fake.Response({"data": {}})):
            with self.subTest(answer.text):
                self.serve(fake.Session(graph={"cheapflights": answer}))
                with self.assertRaises(metasearch.MetasearchUnreadable):
                    metasearch.cheapflights("BUE", "MAD", True, "2027-04-01", "2027-04-30", 5)

    def test_after_a_block_the_stored_trips_ask_nothing_either(self):
        metasearch._blocked[0] = NOW
        with self.assertRaises(metasearch.MetasearchBlocked):
            metasearch.cheapflights("BUE", "MAD", True, "2027-04-01", "2027-04-30", 5)
        self.assertEqual(self.session.calls, [])


class FlightsTool(Base):
    def run_tool(self, **arguments):
        return run.meta_flights(**({"origin": "EZE", "destination": "MAD", "date": "2027-04-14",
                                            "return_date": "2027-04-28"} | arguments))

    def test_rows_go_by_price_with_one_seller_bags_fees_and_links(self):
        out = self.run_tool()
        glued, operated, nonstop = out["flights"]
        self.assertEqual([r["price"] for r in out["flights"]], [800.25, 950.0, 1100.0])
        self.assertEqual((nonstop["seller"], nonstop["bags"]), ("Iberia", {"carry_on": 1, "checked": 1}))
        self.assertFalse({"sellers", "sellers_total"} & nonstop.keys())
        self.assertEqual((nonstop["bag_fee"], nonstop["changes"], nonstop["refunds"]), ("included", 150.0, "included"))
        self.assertEqual((glued["bag_fee"], glued["changes"]), (120.0, 95.5))
        self.assertNotIn("refunds", glued)
        self.assertFalse({"bag_fee", "changes", "refunds"} & operated.keys())
        self.assertEqual(nonstop["link"], "https://seller.test/book")
        self.assertNotIn("link", operated)
        self.assertTrue(glued["self_transfer"])
        self.assertNotIn("self_transfer", nonstop)
        self.assertEqual((glued["out"]["route"], glued["out"]["flights"], glued["back"]["route"]),
                         ("EZE-GRU-MAD", "JA3070 UX26", "MAD-GRU-EZE"))
        self.assertEqual(glued["out"]["layovers"], [{"airport": "GRU", "minutes": 220, "overnight": True}])
        self.assertEqual((out["cost"], out["budget"]), (1, {"used_last_hour": 1, "streak_started_at": "2026-11-10T12:00:00Z",
                                                            "streak_seconds": 0, "safe_streak_seconds": 240, "shared": False}))

    def test_hostile_names_arrive_capped_on_one_plain_line(self):
        dirt = "\x1b[31m\x00\x7f\x9b\u202e\u200b"
        trip = fake.itinerary(
            [fake.segment([fake.flight("IB6844", "EZE", "MAD", "2027-04-14 23:55", "2027-04-15 16:15", operator="ZZ")], 740),
             fake.segment([fake.flight("IB6843", "MAD", "EZE", "2027-04-28 23:59", "2027-04-29 08:35")], 756)],
            [("Evil" + dirt + "Agency " + "X" * 10_000, 900.0)])
        names = {"IB": "Bad" + dirt + "Air" + "Y" * 10_000, "ZZ": "Op\tAir\n" + "Z" * 10_000}
        matrix = [{"id": "IB", "name": "Mx\x1b]0;title\x07" + "W" * 10_000, "lowestprice": 900.0, "stops": []}]
        self.serve(fake.Session(result=fake.body([trip], matrix=matrix, names=names)))
        out = self.run_tool()
        row, = out["flights"]
        self.assertEqual(row["seller"], "Evil [31m Agency " + "X" * 42 + "…")
        self.assertEqual(row["airlines"], "Bad [31m Air" + "Y" * 47 + "…")
        self.assertEqual(row["out"]["operated_by"], {"IB6844": "Op Air " + "Z" * 52 + "…"})
        self.assertEqual(out["summary"]["by_airline"][0]["airline"], "Mx ]0;title W" + "W" * 46 + "…")
        self.assertFalse([t for t in strings(out) if any(unicodedata.category(c) in ("Cc", "Cf") for c in t)])

    def test_a_hostile_name_that_is_missing_or_only_dirt_is_a_question_mark(self):
        self.assertEqual([metasearch.text(v) for v in (None, "", "\x1b\x00 \u202e", 0)], ["?", "?", "?", "0"])

    def test_only_the_rows_shown_print_their_link(self):
        urls = [f"https://seller.test/{n}" for n in range(4)]
        self.serve(fake.Session(result=fake.body([fake.itinerary(
            [fake.segment([fake.flight(f"JA30{n}0", "AEP", "MDZ", "2027-03-05 20:00", "2027-03-05 21:50")], 110)],
            [("JetSMART", 80.0 + n)], url=url) for n, url in enumerate(urls)])))
        with mock.patch.object(links, "ON", True), contextlib.redirect_stderr(io.StringIO()) as err:
            rows = run.meta_flights("AEP", "MDZ", "2027-03-05", limit=1)["flights"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(re.findall(r"^LINK ([a-z2-7]{8}) ", err.getvalue(), re.M), [links.key(urls[0])])

    def test_a_row_with_a_link_carries_its_site_and_one_without_carries_neither(self):
        glued, operated, nonstop = self.run_tool()["flights"]
        self.assertEqual((nonstop["link"], nonstop["site"]), ("https://seller.test/book", "seller.test"))
        self.assertEqual(glued["site"], "www.turismocity.com.ar")
        self.assertFalse({"link", "site"} & operated.keys())

    def test_the_summary_points_to_each_cheapest_and_the_fastest(self):
        out = self.run_tool()
        self.assertEqual({k: v for k, v in out["summary"].items() if k != "by_airline"},
                         {"cheapest_nonstop": 2, "cheapest_single_ticket": 1, "cheapest_with_carry_on": 1,
                          "cheapest_with_checked_bag": 2, "fastest": 2})
        self.assertEqual(out["summary"]["by_airline"], [{"airline": "Air Europa", "lowest": 800.25, "one_stop": 800.25},
                                                        {"airline": "Iberia", "lowest": 1100.0, "nonstop": 1100.0}])

    def test_the_summary_keeps_the_5_cheapest_airlines(self):
        matrix = [{"id": code, "name": code, "lowestprice": price, "stops": [{"price": price, "stops": 0}]}
                  for code, price in (("G1", 700), ("G2", 300), ("G3", 500), ("G4", 900), ("G5", 400), ("G6", 600),
                                      ("G7", 800))]
        self.serve(fake.Session(result=fake.body([fake.NONSTOP], matrix=matrix)))
        self.assertEqual([a["airline"] for a in self.run_tool()["summary"]["by_airline"]], ["G2", "G5", "G3", "G6", "G1"])

    def test_what_the_summary_points_to_comes_after_the_limit(self):
        out = self.run_tool(limit=1)
        self.assertEqual([r["price"] for r in out["flights"]], [800.25, 950.0, 1100.0])
        self.assertEqual((out["count"], out["summary"]["cheapest_nonstop"]), (3, 2))

    def test_filters_apply_to_the_whole_result(self):
        self.assertEqual([r["price"] for r in self.run_tool(max_stops="NON_STOP")["flights"]], [1100.0])
        self.assertEqual([r["price"] for r in self.run_tool(airlines=["LA"])["flights"]], [950.0])
        self.assertEqual([r["price"] for r in self.run_tool(departure_window="20-23")["flights"]], [1100.0])
        self.assertEqual([r["price"] for r in self.run_tool(return_window="12-13")["flights"]], [800.25, 950.0])
        self.assertEqual(metasearch.budget()["used_last_hour"], 1)

    def test_filters_that_leave_nothing_say_which(self):
        out = self.run_tool(airlines=["AA"])
        self.assertEqual((out["error"]["type"], out["error"]["param"]), ("filtered_out", "airlines"))
        self.assertIn("costs nothing", out["error"]["hint"])

    def test_an_empty_result_is_no_flights_and_says_it_can_be_spurious(self):
        self.serve(fake.Session(result=fake.EMPTY, versions=("final",)))
        error = self.run_tool()["error"]
        self.assertEqual(error["type"], "no_flights")
        self.assertIn("sometimes answers empty", error["hint"])
        self.assertIn("spends 1 more search", error["hint"])

    def test_an_error_after_a_new_search_carries_its_cost_and_the_budget(self):
        budget = {"used_last_hour": 1, "streak_started_at": "2026-11-10T12:00:00Z", "streak_seconds": 0,
                  "safe_streak_seconds": 240, "shared": False}
        out = self.run_tool(airlines=["AA"])
        self.assertEqual((out["error"]["type"], out["cost"], out["budget"]), ("filtered_out", 1, budget))
        self.serve(fake.Session(override={"/flights/pull/": fake.Response(status=502, text="")}))
        out = self.run_tool(date="2027-04-15")
        self.assertEqual((out["error"]["type"], out["cost"], out["budget"]["used_last_hour"]), ("metasearch_http", 1, 2))
        self.serve(fake.Session(result=fake.EMPTY, versions=("final",)))
        out = self.run_tool(date="2027-04-16")
        self.assertEqual((out["error"]["type"], out["cost"], out["budget"]["used_last_hour"]), ("no_flights", 1, 3))

    def test_a_block_after_the_spend_shows_in_the_budget_with_or_without_the_proxy(self):
        self.serve(fake.Session(override={"/flights/pull/": fake.Response(status=429, text="")}))
        for says in ({}, {"/budget/spend": {"used_last_hour": 3, "streak_seconds": 30, "streak_resets_in": 600}}):
            with self.subTest(proxy=bool(says)):
                metasearch._blocked[0], self.proxy_says = None, says
                out = self.run_tool(adults=len(says) + 1)
                self.assertEqual((out["error"]["type"], out["budget"]["blocked_at"]),
                                 ("metasearch_blocked", "2026-11-10T12:00:00Z"))
                self.assertIn("Ask the user", out["budget"]["warning"])

    def test_an_error_that_spent_no_search_carries_no_budget(self):
        self.run_tool()
        self.assertEqual(set(self.run_tool(airlines=["AA"])), {"error"})
        self.serve(fake.Session(override={"/flights/search": fake.Response(status=502, text="")}))
        self.assertEqual(set(self.run_tool(date="2027-04-15")), {"error"})
        self.assertEqual(set(self.run_tool(return_window="12-13", return_date=None)), {"error"})

    def test_the_90_day_history_is_economy_only(self):
        self.serve(fake.Session(graph={"statsLast90": [{"avg_price": 900, "created": "2026-09-01"}]}))
        self.assertNotIn("price_reference", self.run_tool(cabin="BUSINESS"))
        self.assertIn("statsLast90(", self.session.calls[0][1]["query"])
        self.assertIn("price_reference", self.run_tool(adults=2))

    def test_two_codes_of_one_city_are_refused_before_any_search(self):
        for origin, destination in (("BUE", "AEP"), ("EZE", "AEP"), ("NYC", "JFK"), ("JFK", "EWR")):
            with self.subTest(f"{origin}-{destination}"):
                error = run.meta_flights(origin, destination, "2027-04-14")["error"]
                self.assertEqual((error["type"], error["param"]), ("invalid_request", "destination"))
        error = run.meta_flights("EZE", "MAD", "2027-05-03", next_legs=[
            {"origin": "MAD", "destination": "MAD", "date": "2027-05-10"}])["error"]
        self.assertEqual(error["param"], "next_legs")
        self.assertEqual(self.session.calls, [])

    def test_a_round_trip_carries_the_90_day_history_and_a_one_way_does_not(self):
        self.serve(fake.Session(graph={"statsLast90": [{"avg_price": 900, "created": "2026-09-01"},
                                                       {"avg_price": 1000, "created": "2026-11-09"},
                                                       {"avg_price": 950, "created": "2026-10-01"}]}))
        self.assertEqual(self.run_tool()["price_reference"], {"from": "2026-09-01", "to": "2026-11-09", "days": 3,
                                                              "latest": 1000, "low": 900, "high": 1000})
        self.serve(fake.Session(result=fake.ONE_WAY, graph={"statsLast90": [{"avg_price": 90, "created": "2026-09-01"}]}))
        out = run.meta_flights("AEP", "MDZ", "2027-03-05")
        self.assertNotIn("price_reference", out)
        self.assertNotIn("statsLast90", self.session.calls[0][1]["query"])

    def test_a_history_row_without_a_real_day_is_left_out(self):
        self.serve(fake.Session(graph={"statsLast90": [{"avg_price": 900, "created": "2026-09-01"},
                                                       {"avg_price": 800, "created": "\x1bc" + "x" * 500}]}))
        self.assertEqual(self.run_tool()["price_reference"], {"from": "2026-09-01", "to": "2026-09-01", "days": 1,
                                                              "latest": 900, "low": 900, "high": 900})

    def test_a_failing_history_leaves_the_search_whole(self):
        self.serve(fake.Session(graph={"statsLast90": fake.Response(status=400, text="{}")}))
        out = self.run_tool()
        self.assertNotIn("price_reference", out)
        self.assertEqual(out["count"], 3)

    def test_a_city_code_and_a_multi_city_trip_go_in_the_key(self):
        run.meta_flights("BUE", "MAD", "2027-05-03", next_legs=[{"origin": "BCN", "destination": "BUE",
                                                                          "date": "2027-05-17"}])
        self.assertEqual(self.searched()["s"], "BUE-MAD.3-5-2027.BCN-BUE.17-5-2027")

    def test_a_trip_is_checked_before_any_search(self):
        for arguments, param in (({"next_legs": [{"origin": "BCN", "destination": "EZE", "date": "2027-05-17"}]}, "next_legs"),
                                 ({"return_date": "2027-04-10"}, "return_date"),
                                 ({"origin": "EZE,AEP"}, "origin"),
                                 ({"return_date": None, "return_window": "6-9"}, "return_window")):
            with self.subTest(param):
                self.assertEqual(self.run_tool(**arguments)["error"]["param"], param)
        self.assertEqual(self.session.calls, [])

    def test_the_same_search_again_costs_nothing_even_with_other_filters(self):
        self.run_tool()
        out = self.run_tool(max_stops="NON_STOP")
        self.assertEqual((out["cost"], out["budget"]["used_last_hour"], out["count"]), (0, 1, 1))

    def test_an_incomplete_search_says_so(self):
        self.serve(fake.Session(versions=(4,)))
        self.assertIn("had not answered", self.run_tool()["note"])

    def test_a_block_comes_back_as_its_error_object(self):
        self.serve(fake.Session(override={"/flights/search": fake.Response(status=403, text="")}))
        error = self.run_tool()["error"]
        self.assertEqual((error["type"], error["hint"]), ("metasearch_blocked", metasearch.BLOCKED_HINT))


class SharedBudget(Base):
    SPEND, READ, BLOCK = ("POST", "/budget/spend"), ("GET", "/budget"), ("POST", "/budget/block")

    def run_tool(self, **arguments):
        return run.meta_flights(**({"origin": "EZE", "destination": "MAD", "date": "2027-04-14",
                                            "return_date": "2027-04-28"} | arguments))

    def test_a_new_search_annotates_its_spend_once_and_the_budget_is_the_proxys_count(self):
        self.proxy_says = {"/budget/spend": {"used_last_hour": 4}}
        out = self.run_tool()
        self.assertEqual(out["budget"], {"used_last_hour": 4, "streak_seconds": 0, "safe_streak_seconds": 240, "shared": True})
        self.assertEqual(self.proxied, [self.SPEND])

    def test_a_cached_search_reads_the_count_once(self):
        self.proxy_says = {"/budget/spend": {"used_last_hour": 4}, "/budget": {"used_last_hour": 6}}
        self.run_tool()
        out = self.run_tool(max_stops="NON_STOP")
        self.assertEqual((out["cost"], out["budget"]["used_last_hour"]), (0, 6))
        self.assertEqual(self.proxied, [self.SPEND, self.READ])

    def test_a_poll_failing_after_the_search_started_still_annotates_the_spend(self):
        self.serve(fake.Session(override={"/flights/pull/": fake.Response(status=502, text="")}))
        with self.assertRaises(metasearch.MetasearchRefused):
            metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual(self.proxied, [self.SPEND])

    def test_a_spend_kept_by_a_failed_search_does_not_leak_into_the_next_budget(self):
        self.proxy_says = {"/budget/spend": {"used_last_hour": 4}, "/budget": {"used_last_hour": 7}}
        metasearch.search(TRIP, 1, "ECONOMY")
        self.serve(fake.Session(override={"/flights/pull/": fake.Response(status=502, text="")}))
        with self.assertRaises(metasearch.MetasearchRefused):
            metasearch.search(TRIP, 2, "ECONOMY")
        self.assertEqual(metasearch.search(TRIP, 1, "ECONOMY")[1], 0)
        self.assertEqual(metasearch.budget()["used_last_hour"], 7)

    def test_a_403_or_429_annotates_the_block_once(self):
        for status in (403, 429):
            with self.subTest(status):
                metasearch._blocked[0], self.proxied = None, []
                self.serve(fake.Session(override={"/flights/search": fake.Response(status=status, text="")}))
                for legs in (TRIP, [("AEP", "MDZ", "2027-03-05")]):
                    with self.assertRaises(metasearch.MetasearchBlocked):
                        metasearch.search(legs, 1, "ECONOMY")
                self.assertEqual(self.proxied, [self.BLOCK])

    def test_a_challenge_annotates_nothing(self):
        challenge = fake.Response(status=403, headers={"cf-mitigated": "challenge"}, text="<html>Just a moment...")
        self.serve(fake.Session(override={"/flights/search": challenge}))
        with self.assertRaises(metasearch.MetasearchChallenge):
            metasearch.search(TRIP, 1, "ECONOMY")
        self.assertEqual(self.proxied, [])

    def test_without_the_proxy_the_budget_is_this_sessions_count(self):
        metasearch.search(TRIP, 1, "ECONOMY")
        metasearch.search(TRIP, 2, "ECONOMY")
        self.assertEqual(metasearch.budget(), {"used_last_hour": 2, "streak_started_at": "2026-11-10T12:00:00Z",
                                               "streak_seconds": 0, "safe_streak_seconds": 240, "shared": False})
        self.assertEqual(self.proxied, [self.SPEND, self.SPEND])


    def test_a_live_block_of_the_ip_passes_through_and_warns(self):
        self.proxy_says = {"/budget": {"used_last_hour": 2, "blocked_at": "2026-11-10T09:00:00Z"}}
        out = metasearch.budget()
        self.assertEqual((out["used_last_hour"], out["shared"], out["blocked_at"]), (2, True, "2026-11-10T09:00:00Z"))
        self.assertIn("blocked this IP at 2026-11-10T09:00:00Z", out["warning"])
        self.assertIn("Ask the user", out["warning"])


class StreakBudget(Base):
    """GraphQL that reaches the API ends the streak; the budget warns at 240 s of it."""

    def answer(self, cache):
        return fake.Response({"data": {"r": []}}, headers={"cf-cache-status": cache} if cache else {})

    def test_a_query_that_reached_the_api_is_annotated_before_the_search(self):
        for cache in ("MISS", "EXPIRED", "REVALIDATED", "BYPASS", "DYNAMIC"):
            with self.subTest(cache):
                metasearch._cache.clear()
                self.proxied = []
                self.serve(fake.Session(override={"/graphql-cdn": self.answer(cache)}))
                metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")
                self.assertEqual(self.proxied, [("POST", "/budget/graphql"), ("POST", "/budget/spend")])

    def test_a_query_the_cdn_answered_is_not(self):
        for cache in ("HIT", "STALE", "UPDATING", None):
            with self.subTest(cache):
                metasearch._cache.clear()
                self.proxied = []
                self.serve(fake.Session(override={"/graphql-cdn": self.answer(cache)}))
                metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")
                self.assertEqual(self.proxied, [("POST", "/budget/spend")])

    def test_the_dates_queries_are_annotated_too(self):
        self.serve(fake.Session(override={"/graphql-cdn": self.answer("MISS")}))
        metasearch.cheapflights("BUE", "MAD", True, "2027-04-01", "2027-04-30", 5)
        self.assertEqual(self.proxied, [("POST", "/budget/graphql")])

    def test_without_the_proxy_each_query_that_reached_the_api_ends_the_streak(self):
        for cache, started, seconds in (("MISS", "2026-11-10T12:03:20Z", 0), ("HIT", "2026-11-10T12:00:00Z", 200)):
            with self.subTest(cache):
                metasearch._cache.clear()
                metasearch._spent.clear()
                metasearch._graphed.clear()
                self.serve(fake.Session(override={"/graphql-cdn": self.answer(cache)}))
                self.clock[0] = NOW
                metasearch.search([("AEP", "MDZ", "2027-03-05")], 1, "ECONOMY")
                self.clock[0] = NOW + timedelta(seconds=200)
                metasearch.search([("AEP", "MDZ", "2027-03-06")], 1, "ECONOMY")
                out = metasearch.budget()
                self.assertEqual((out["streak_started_at"], out["streak_seconds"], out["shared"]), (started, seconds, False))

    def test_without_the_proxy_a_pause_of_390_s_ends_it(self):
        metasearch._spent.extend([NOW - timedelta(seconds=500), NOW - timedelta(seconds=110)])
        self.assertEqual(metasearch.budget()["streak_started_at"], "2026-11-10T11:58:10Z")
        metasearch._spent[:] = [NOW - timedelta(seconds=499), NOW - timedelta(seconds=110)]
        self.assertEqual(metasearch.budget()["streak_started_at"], "2026-11-10T11:51:41Z")
        metasearch._spent[:] = [NOW - timedelta(seconds=390)]
        out = metasearch.budget()
        self.assertEqual((out["streak_seconds"], "streak_started_at" in out), (0, False))

    def test_it_warns_at_240_s_with_the_time_left_and_not_at_239(self):
        streak = {"used_last_hour": 9, "streak_started_at": "2026-11-10T11:56:01Z", "streak_seconds": 239,
                  "streak_resets_in": 380}
        self.proxy_says = {"/budget": streak}
        self.assertNotIn("warning", metasearch.budget())
        self.proxy_says = {"/budget": streak | {"streak_started_at": "2026-11-10T11:56:00Z", "streak_seconds": 240}}
        out = metasearch.budget()
        self.assertEqual((out["streak_started_at"], out["streak_seconds"], out["safe_streak_seconds"], out["shared"]),
                         ("2026-11-10T11:56:00Z", 240, 240, True))
        self.assertEqual(out["warning"], "This IP has searched the metasearch for 240 s in a row, and another search may "
                                         "get the IP blocked for hours; the streak ends after 380 s with no search. Ask "
                                         "the user before another one")

    def test_the_streak_kept_from_the_spend_counts_the_polls_after_it(self):
        self.proxy_says = {"/budget/spend": {"used_last_hour": 9, "streak_started_at": "2026-11-10T11:56:20Z",
                                             "streak_seconds": 220, "streak_resets_in": 390}}
        self.serve(fake.Session(versions=(4,)))
        metasearch.sleep = lambda seconds: self.clock.__setitem__(0, self.clock[0] + timedelta(seconds=seconds))
        metasearch.search(TRIP, 1, "ECONOMY")
        out = metasearch.budget()
        self.assertEqual((out["streak_started_at"], out["streak_seconds"]), ("2026-11-10T11:56:20Z", 250))
        self.assertIn("the streak ends after 360 s with no search", out["warning"])

    def test_a_kept_streak_older_than_390_s_has_ended(self):
        self.proxy_says = {"/budget/spend": {"used_last_hour": 9, "streak_started_at": "2026-11-10T11:56:20Z",
                                             "streak_seconds": 220, "streak_resets_in": 390}}
        self.serve(fake.Session(versions=(4,)))
        metasearch.sleep = lambda seconds: self.clock.__setitem__(0, self.clock[0] + timedelta(seconds=39))
        metasearch.search(TRIP, 1, "ECONOMY")
        out = metasearch.budget()
        self.assertEqual((out["streak_seconds"], "streak_started_at" in out, "warning" in out), (0, False, False))

    def test_without_the_proxy_it_warns_for_this_session(self):
        metasearch._spent.extend([NOW - timedelta(seconds=245), NOW - timedelta(seconds=10)])
        out = metasearch.budget()
        self.assertEqual((out["streak_seconds"], out["shared"]), (245, False))
        self.assertTrue(out["warning"].startswith("This session has searched the metasearch for 245 s in a row"))
        self.assertIn("the streak ends after 380 s with no search", out["warning"])


class SharedBudgetClient(unittest.TestCase):
    """The real client against a connection written by hand: anything but a 200 with a count is None."""

    def ask(self, status=200, body=b'{"used_last_hour": 3}', fails=None):
        made = []

        class Connection:
            def __init__(self, host, port, timeout):
                made.append((host, port, timeout))

            def request(self, method, path):
                if fails:
                    raise fails
                made.append((method, path))

            def getresponse(self):
                return mock.Mock(status=status, read=lambda: body)

            def close(self):
                made.append("closed")

        with mock.patch("http.client.HTTPConnection", Connection):
            return metasearch._proxy("POST", "/budget/spend"), made

    def test_it_posts_to_the_proxy_itself_and_reads_the_count(self):
        self.assertEqual(self.ask(), ({"used_last_hour": 3}, [("proxy", 3128, 10), ("POST", "/budget/spend"), "closed"]))
        self.assertEqual(self.ask(body=b'{"used_last_hour": 3, "blocked_at": "2026-11-10T09:00:00Z"}')[0],
                         {"used_last_hour": 3, "blocked_at": "2026-11-10T09:00:00Z"})

    def test_a_refusal_an_unreadable_answer_or_no_connection_is_none(self):
        for status, body, fails in ((429, b'{"used_last_hour": 3}', None), (502, b"", None), (403, b"", None),
                                    (200, b"<html>", None), (200, b'{"used": 3}', None),
                                    (200, b'{"used_last_hour": true}', None), (200, b"", ConnectionRefusedError()),
                                    (200, b'{"used_last_hour": 3, "streak_seconds": "9"}', None),
                                    (200, b'{"used_last_hour": 3, "streak_started_at": "2026-11-10T09:00:00Z"}', None),
                                    (200, b'{"used_last_hour": 3, "streak_started_at": 1, "streak_seconds": 9, '
                                          b'"streak_resets_in": 9}', None)):
            with self.subTest(f"{status} {body!r} {fails!r}"):
                self.assertIsNone(self.ask(status, body, fails)[0])


ONE_ROW = {"currency": "USD", "count": 1, "others": [], "others_total": 0, "sellers": "all", "all_sellers_in": 0,
           "cost": 1, "flights": [{
               "price": 720.0, "airlines": "JetSMART", "bags": {"carry_on": None, "checked": None}, "seller": None,
               "site": "google.com", "out": {"route": "EZE-BOS", "flights": "JA709", "depart": "2026-12-10 05:50",
                                             "arrive": "2026-12-10 20:30", "hours": 16.7, "layovers": [],
                                             "operated_by": None}}]}

OTHER = dict(ONE_ROW["flights"][0], price=980.0, airlines="American", link="https://x.test/9",
             out=dict(ONE_ROW["flights"][0]["out"], flights="AA900", depart="2026-12-10 22:00", arrive="2026-12-11 09:40",
                      hours=13.7))

class Terminal(Base):
    def terminal(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["flights", *argv]), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            self.code = run.main()
        self.err = err.getvalue()
        return out.getvalue()

    def test_the_terminal_says_how_many_airports_are_left(self):
        total = server.find_airports("London")["total"]
        printed = self.terminal("airports", "London", "--limit", "2").splitlines()
        self.assertEqual([line[:3] for line in printed[:2]], ["LHR", "LGW"])
        self.assertEqual(printed[2:], [f"{total - 2} other airports: a higher --limit shows them"])
        self.assertNotIn("other airport", self.terminal("airports", "Tierra del Fuego"))

    def replied(self, tool, reply, *argv):
        """The text main prints for reply, as if tool had answered it."""
        with mock.patch.object(run, tool, return_value=reply):
            return self.terminal(*argv).splitlines()

    def test_the_terminal_says_what_a_metasearch_search_cost(self):
        self.serve(fake.Session())
        self.proxy_says = {"/budget/spend": {"used_last_hour": 1}}
        printed = self.terminal("meta", "EZE", "MAD", "2027-04-14", "2027-04-28", "--limit", "1")
        self.assertTrue(printed.startswith("out Wed 14 Apr, back Wed 28 Apr\n1  USD 800  JetSMART, Air Europa  "), printed)
        self.assertTrue(printed.rstrip().endswith("Cost: 1 search; streak of 0 s, of a safe 240 s"))
        self.assertEqual(json.loads(self.terminal("meta", "EZE", "MAD", "2027-04-14", "--json"))["cost"], 1)

    def test_the_terminal_prints_hostile_names_plain_and_the_site_with_its_seller(self):
        trip = fake.itinerary([fake.segment([fake.flight("JA3078", "AEP", "MDZ", "2027-03-05 20:00", "2027-03-05 21:50")], 110)],
                              [("Evil\x1b[2J\x9b31m\u202eAgency", 82.13)], url="https://\u0430pple.com/pay")
        self.serve(fake.Session(result=fake.body([trip], names={"JA": "Jet\x1b]0;x\x07SMART"})))
        printed = self.terminal("meta", "AEP", "MDZ", "2027-03-05").splitlines()
        self.assertTrue(printed[1].startswith("1  USD 82  Jet ]0;x SMART  ·  "), printed[1])
        self.assertEqual(printed[3], "   https://\u0430pple.com/pay  Evil [2J 31m Agency (xn--pple-43d.com)")
        self.assertFalse([c for c in "".join(printed) if unicodedata.category(c) in ("Cc", "Cf")])

    def test_the_terminal_prints_the_seller_of_a_dirty_link_alone(self):
        trips = [fake.itinerary([fake.segment([fake.flight(f"JA307{n}", "AEP", "MDZ", f"2027-03-05 1{n}:00",
                                                           f"2027-03-05 1{n}:50")], 50)], [(f"Agency {n}", 80.0 + n)],
                                url=url) for n, url in enumerate(DIRTY)]
        self.serve(fake.Session(result=fake.body(trips)))
        with mock.patch.object(links, "ON", True):
            printed = self.terminal("meta", "AEP", "MDZ", "2027-03-05").splitlines()
        self.assertEqual([line for line in printed if "Agency" in line], ["   Agency 0", "   Agency 1", "   Agency 2"])
        self.assertFalse([c for c in "".join(printed) if unicodedata.category(c) in ("Cc", "Cf")])

    def test_the_terminal_never_prints_a_flight_time_it_cannot_read(self):
        trip = fake.itinerary([fake.segment([fake.flight("JA3078", "AEP", "MDZ", "2027-3-5 2:00\x1bc", "2027-03-05 21:50")],
                                            110)], [("JetSMART", 82.13)])
        self.serve(fake.Session(result=fake.body([trip])))
        self.assertEqual(self.terminal("meta", "AEP", "MDZ", "2027-03-05"), "")
        self.assertEqual((self.code, self.err), (1, "flights: The metasearch sent a flight time that could not be read\n"))
        self.assertNotIn("cause", json.loads(self.terminal("meta", "AEP", "MDZ", "2027-03-05", "--json"))["error"])

    def test_block_a_metasearch_round_trip_is_numbered_with_its_seller_bags_and_aligned_legs(self):
        printed = self.terminal("meta", "EZE", "MAD", "2027-04-14", "2027-04-28").splitlines()
        self.assertEqual(printed[:6], [
            "out Wed 14 Apr, back Wed 28 Apr",
            "1  USD 800  JetSMART, Air Europa  separate tickets  ·  carry-on no, checked no",
            "   Out   19:00 EZE → 16:40 MAD +1  19h42  1 stop: GRU 3h40 overnight  JA3070 UX26",
            "   Back  12:10 MAD → 01:35 EZE +1  17h24  1 stop: GRU 3h20  UX25 JA3071",
            "   https://www.turismocity.com.ar/flights/getredir?u=x  Agency B (www.turismocity.com.ar)",
            ""])
        self.assertEqual(printed[6], "2  USD 950  LATAM  ·  carry-on yes, checked no")
        self.assertIn("   Out   23:55 EZE → 16:15 MAD +1  12h18  nonstop  IB6844", printed)

    def test_block_a_google_row_says_the_link_lists_where_to_buy(self):
        from test_decode import GLUED, NIGHT, REGIONAL
        from test_schema import GLUED_LATER
        real = client.fetch
        client.fetch = lambda url: page([GLUED, GLUED_LATER, NIGHT, REGIONAL])
        self.serve(fake.Session(fake.EMPTY))
        try:
            printed = self.terminal("search", "EZE", "BOS", "2026-12-10").splitlines()
        finally:
            client.fetch = real
        self.assertEqual(printed[:3], [
            "Top picks  out Thu 10 Dec",
            "1  USD 720 (cheapest)  JetSMART, LATAM  separate tickets  ·  carry-on no, checked not reported",
            "   Out   05:50 EZE → 20:30 BOS  16h42  1 stop: SCL 2h55  JA709 LA2502"])
        self.assertRegex(printed[3], r"^   https://www\.google\.com/travel/flights/booking\?tfs=\S+  Google Flights \(the link "
                                     r"lists where to buy\)$")
        self.assertEqual(printed[4], "   also out at 09:50, same fare")
        at = printed.index("2  USD 845 (adds single ticket, carry-on)  Aerolíneas Argentinas, Delta  ·  carry-on yes, checked "
                           "not reported")
        self.assertEqual(printed[at + 1], "   Out   19:40 EZE → 08:20 BOS +1  14h42  1 stop: JFK/LGA 2h50 overnight airport "
                                          "change  AR1300 DL2100")
        self.assertEqual(printed[at + 3:], ["", "1 other flight from USD 980: --limit 5 shows it  ·  USD for 1 adult"])

    def test_nothing_found_on_search_is_one_line(self):
        for kind in ("no_flights", "no_return_flights", "no_round_trip_fare", "filtered_out"):
            with self.subTest(kind):
                reply = {"error": {"type": kind, "message": "Google has no flights from EZE to BOS on 2026-12-10",
                                   "param": "date", "hint": "Try nearby dates"}}
                printed = self.replied("search_flights", reply, "search", "EZE", "BOS", "2026-12-10")
                self.assertEqual(printed, ["Google has no flights from EZE to BOS on 2026-12-10. Try nearby dates"])
        reply["error"]["hint"] = "Try another return_date with search_flights, or nearby dates with cheapest_dates"
        self.assertEqual(self.replied("search_flights", reply, "search", "EZE", "BOS", "2026-12-10"),
                         ["Google has no flights from EZE to BOS on 2026-12-10. Try another return date with "
                          "'flights search', or nearby dates with 'flights dates'"])

    BAD_INPUT = (("search", "XXQ", "MAD", "2027-03-01"), ("search", "BUE", "MAD", "2027-03-01"),
                 ("search", "EZE", "MAD", "03/01/2027"), ("search", "EZE", "MAD", "2026-01-01"),
                 ("search", "EZE", "EZE", "2027-03-01"), ("dates", "EZE", "MAD", "mar-jun"),
                 ("dates", "EZE", "MAD", "2027-03-01", "2027-03-20", "--stay", "14-30"), ("meta", "XXQ", "MAD", "2027-03-01"))

    def test_error_text_goes_to_stderr_in_the_words_of_the_terminal(self):
        cases = ((("search", "XXQ", "MAD", "2027-03-01"), ["flights: No airport has the code 'XXQ'",
                  "'flights airports' finds the code by city or airport name"]),
                 (("search", "BUE", "MAD", "2027-03-01"), ["flights: 'BUE' is the city code of Buenos Aires, not an "
                  "airport: search its airports", "Its airports: EZE,AEP"]),
                 (("search", "EZE", "MAD", "03/01/2027"), ["flights: '03/01/2027' is not a date: YYYY-MM-DD"]),
                 (("dates", "EZE", "MAD", "2027-03-01", "2027-03-20", "--stay", "14-30"),
                  ["flights: The stays from 14 to 30 days are 17 and the limit is 8: each stay costs a page per date",
                   "Set the longest --stay to 21 or less"]))
        for argv, lines in cases:
            with self.subTest(argv):
                self.assertEqual((self.terminal(*argv), self.err.splitlines()), ("", lines))

    def test_error_text_of_a_bug_is_two_lines_and_asks_to_report_it(self):
        bug = {"error": {"type": "internal", "message": "ValueError: first\nsecond", "cause": "KeyError: 'x'"}}
        self.assertEqual(self.replied("search_flights", bug, "search", "EZE", "BOS", "2026-12-10"), [])
        self.assertEqual(self.err.splitlines(), ["flights: this is a bug: ValueError: first second",
                                                 "Report it at https://github.com/francogalera/lets-fly-mcp/issues"])

    def test_error_text_leaves_json_as_the_agent_gets_it(self):
        printed = json.loads(self.terminal("search", "XXQ", "MAD", "2027-03-01", "--json"))
        self.assertEqual(printed, {"error": {"type": "unknown_airport", "message": "No airport has the code 'XXQ'",
                                             "param": "origin",
                                             "hint": "find_airports finds the code by city or airport name"}})
        self.assertEqual(self.err, "")

    def test_exit_code_is_2_for_an_input_no_source_can_search(self):
        for argv in self.BAD_INPUT:
            for flags in ((), ("--json",)):
                with self.subTest(argv, flags=flags):
                    self.terminal(*argv, *flags)
                    self.assertEqual(self.code, 2)

    def test_exit_code_is_1_for_a_source_that_failed_and_for_a_bug(self):
        for kind in ("google", "google_timeout", "google_page", "metasearch_blocked", "internal"):
            for flags in ((), ("--json",)):
                with self.subTest(kind, flags=flags):
                    self.replied("search_flights", {"error": {"type": kind, "message": "It failed"}}, "search", "EZE",
                                 "BOS", "2026-12-10", *flags)
                    self.assertEqual(self.code, 1)

    def test_exit_code_is_0_for_an_answer_and_for_nothing_found(self):
        empty = {"error": {"type": "no_flights", "message": "Google has no flights"}}
        for reply in (ONE_ROW, empty):
            for flags in ((), ("--json",)):
                with self.subTest(reply, flags=flags):
                    self.replied("search_flights", reply, "search", "EZE", "BOS", "2026-12-10", *flags)
                    self.assertEqual(self.code, 0)
        self.terminal("airports", "zzzzqq")
        self.assertEqual(self.code, 0)

    def test_exit_code_reaches_the_shell(self):
        ran = subprocess.run([sys.executable, "-I", "-m", "letsfly", "search", "XXQ", "MAD", "2027-03-01"],
                             capture_output=True)
        self.assertEqual(ran.returncode, 2)

    def test_nothing_found_on_dates_is_one_line_plus_the_dates_it_could_not_load(self):
        # The note a live sweep with no fares returns, as measured on 2026-12-09
        note = ("Every page loaded and none had fares for these dates, so no seller was searched live: search_flights "
                "on a date asks every seller")
        reply = {"currency": "USD", "count": 0, "dates": [], "note": note, "sellers": "all", "all_sellers_in": 0,
                 "cost": 0}
        printed = self.replied("cheapest_dates", reply, "dates", "EZE", "BOS", "2026-12-10", "2026-12-20")
        self.assertEqual(printed, ["No fares found for these dates"])
        reply = dict(reply, missing_dates=["2026-12-11"], note="Some sellers did not answer")
        printed = self.replied("cheapest_dates", reply, "dates", "EZE", "BOS", "2026-12-10", "2026-12-20")
        self.assertEqual(printed, ["No fares found for these dates",
                                   "Couldn't check 1 date: 11 Dec"])

    def test_dates_not_checked_take_one_line(self):
        reply = {"currency": "USD", "count": 1, "sellers": "all", "all_sellers_in": 0, "cost": 0,
                 "dates": [{"date": "2027-02-03", "price": 640.0}]}
        for missing, line in (
                (["2027-02-01"], "Couldn't check 1 date: 01 Feb"),
                (["2027-02-01", "2027-02-02", "2027-02-04", "2027-02-27", "2027-02-28", "2027-03-01"],
                 "Couldn't check 6 dates: 01-02, 04, 27-28 Feb, 01 Mar"),
                ([f"2027-02-{day:02d}" for day in range(1, 28, 2)],
                 "Couldn't check 14 dates")):
            with self.subTest(line):
                printed = self.replied("cheapest_dates", dict(reply, missing_dates=missing), "dates", "EZE", "BOS",
                                       "2027-02-01", "2027-03-31")
                self.assertEqual(printed[-2:], ["1 date · USD for 1 adult", line])

    def test_a_note_leaves_room_for_when_every_seller_is_back(self):
        reply = {"currency": "USD", "count": 1, "sellers": "some", "all_sellers_in": 140, "cost": 0, "note": "A note",
                 "dates": [{"date": "2027-02-03", "price": 640.0}]}
        printed = self.replied("cheapest_dates", reply, "dates", "EZE", "BOS", "2027-02-01", "2027-03-31")
        self.assertEqual(printed[-2:], ["A note", "Some prices are missing. Search again in 140 s to see them all."])

    def test_nothing_found_on_airports_is_one_line(self):
        self.assertEqual(self.terminal("airports", "zzzzqq").splitlines(), ["No airport matches 'zzzzqq'"])

    def test_dates_text_one_numbered_row_per_date_with_the_live_seller_and_link(self):
        reply = {"currency": "USD", "count": 2, "sellers": "all", "all_sellers_in": 0, "cost": 1, "dates": [
            {"date": "2027-03-02", "return": "2027-03-16", "price": 640.0, "seller": "Despegar",
             "site": "www.despegar.com.ar", "link": "https://x.test/a"},
            {"date": "2027-03-09", "return": "2027-03-25", "price": 655.0, "same_price_stays": [15, 16]}]}
        printed = self.replied("cheapest_dates", reply, "dates", "EZE", "BOS", "2027-03-01", "2027-03-31", "--stay", "14")
        self.assertEqual(printed, ["1  Tue 02 Mar → Tue 16 Mar  USD 640  Despegar (www.despegar.com.ar)  https://x.test/a",
                                   "2  Tue 09 Mar → Thu 25 Mar  USD 655  same price at 15, 16 days",
                                   "",
                                   "2 dates · USD for 1 adult"])

    def test_dates_text_stay_is_a_flag_with_one_length_or_a_range(self):
        reply = {"currency": "USD", "count": 0, "dates": [], "sellers": "all", "all_sellers_in": 0, "cost": 0}
        for stay, called in ((["--stay", "14-16"], (14, 16)), (["--stay", "14"], (14, None)), ([], (None, None))):
            with self.subTest(stay), mock.patch.object(run, "cheapest_dates", return_value=reply) as dates:
                self.terminal("dates", "EZE", "BOS", "2027-03-01", "2027-03-31", *stay)
                self.assertEqual((dates.call_args.kwargs["trip_days"], dates.call_args.kwargs["max_trip_days"]), called)
        for wrong in (["14"], ["--stay", "16-14"], ["--stay", "two"]):
            with self.subTest(wrong), self.assertRaises(SystemExit):
                self.terminal("dates", "EZE", "BOS", "2027-03-01", "2027-03-31", *wrong)

    def test_months_each_is_the_next_one_to_come_and_this_one_starts_today(self):
        self.clock[0] = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
        for text, days in (("dec", ("2026-12-08", "2026-12-31")), ("MAR", ("2027-03-01", "2027-03-31")),
                           ("Mar-Apr", ("2027-03-01", "2027-04-30")), ("dec-jan", ("2026-12-08", "2027-01-31")),
                           ("nov-feb", ("2027-11-01", "2028-02-29")), ("2027-03-01", None), ("abc", None),
                           ("mar-", None)):
            with self.subTest(text):
                self.assertEqual(run._months(text), days)

    MONTH = {"currency": "USD", "count": 2, "sellers": "all", "all_sellers_in": 0, "cost": 2, "dates": [
        {"date": "2027-03-02", "price": 640.0}, {"date": "2027-03-09", "price": 655.0}]}
    LATE = {"error": {"type": "google_timeout", "message": "Google did not answer", "hint": "Retry in a minute"}}

    def details(self, *replies, flags=(), sweep=MONTH):
        with mock.patch.object(run, "cheapest_dates", return_value=sweep), \
                mock.patch.object(run, "search_flights", side_effect=replies) as self.searches:
            return self.terminal("dates", "EZE", "BOS", "mar", "--details", "2", *flags)

    def test_details_searches_the_cheapest_dates_in_turn_and_shows_them_below_the_list(self):
        sweep = dict(self.MONTH, count=3, dates=[
            {"date": "2027-03-02", "return": "2027-03-16", "price": 640.0},
            {"date": "2027-03-09", "return": "2027-03-25", "price": 655.0},
            {"date": "2027-03-11", "return": "2027-03-27", "price": 671.0}])
        many = dict(ONE_ROW, others=[OTHER], others_total=315)
        for days in (["mar"], ["2027-03-01", "2027-03-31"]):
            with self.subTest(days), mock.patch.object(run, "cheapest_dates", return_value=sweep) as dates, \
                    mock.patch.object(run, "search_flights", side_effect=[many, ONE_ROW]) as flights:
                printed = self.terminal("dates", "EZE", "BOS", *days, "--stay", "14-16", "--details", "2").splitlines()
            self.assertEqual(dates.call_args, mock.call(origin="EZE", destination="BOS", start_date="2027-03-01", limit=10,
                                                        end_date="2027-03-31", trip_days=14, max_trip_days=16))
            self.assertEqual(flights.call_args_list,
                             [mock.call("EZE", "BOS", "2027-03-02", "2027-03-16", rows=True, limit=4),
                              mock.call("EZE", "BOS", "2027-03-09", "2027-03-25", rows=True, limit=4)])
            self.assertEqual([line[:30] for line in printed[:6]], [
                "1  Tue 02 Mar → Tue 16 Mar  US", "2  Tue 09 Mar → Thu 25 Mar  US", "3  Thu 11 Mar → Sat 27 Mar  US", "",
                "3 dates · USD for 1 adult", ""])
            self.assertEqual(sum(line.startswith("1  USD 720") for line in printed), 2)
            # --limit counts dates here
            self.assertIn("315 other flights from USD 980: flights search EZE BOS 2027-03-02 2027-03-16 --limit 5 shows them",
                          "\n".join(printed))

    def test_details_are_only_for_who_asks_and_list_as_many_dates(self):
        for flags, limit in (([], 10), (["--limit", "1", "--details", "2"], 2)):
            with self.subTest(flags), mock.patch.object(run, "cheapest_dates", return_value=self.MONTH) as dates, \
                    mock.patch.object(run, "search_flights", return_value=ONE_ROW) as flights:
                self.terminal("dates", "EZE", "BOS", "mar", *flags)
                self.assertEqual((dates.call_args.kwargs["limit"], flights.call_count), (limit, 2 * bool(flags)))

    def test_details_in_json_go_inside_each_date(self):
        sweep = dict(self.MONTH, dates=[*self.MONTH["dates"], {"date": "2027-03-11", "price": 671.0}])
        replied = json.loads(self.details(ONE_ROW, self.LATE, flags=("--json",), sweep=sweep))
        first, second, third = sweep["dates"]
        self.assertEqual(replied, dict(sweep, dates=[dict(first, search=ONE_ROW), dict(second, search=self.LATE), third]))
        # As many flights as search --json gives
        self.assertEqual([call.kwargs.get("limit") for call in self.searches.call_args_list], [None, None])

    def test_details_failure_of_one_date_is_told_and_the_other_still_answers(self):
        for replies in ((ONE_ROW, self.LATE), (self.LATE, ONE_ROW)):
            with self.subTest(replies):
                printed = self.details(*replies)
                failed = "Tue 09 Mar" if replies[1] is self.LATE else "Tue 02 Mar"
                self.assertEqual(self.code, 0)
                self.assertEqual(printed.count("1  USD 720"), 1)
                self.assertEqual(self.err.splitlines(), [f"flights: {failed}: Google did not answer", "Retry in a minute"])

    def test_details_failure_of_every_date_or_of_the_sweep_is_a_failure(self):
        late_bad = {"error": {"type": "invalid_request", "message": "That day is over"}}
        for flags in ((), ("--json",)):
            for replies, sweep, code in (((self.LATE, self.LATE), self.MONTH, 1), ((late_bad, self.LATE), self.MONTH, 2),
                                         ((), self.LATE, 1)):
                with self.subTest(replies, flags=flags):
                    printed = self.details(*replies, flags=flags, sweep=sweep)
                    self.assertEqual(self.code, code)
                    if not flags:
                        self.assertEqual("2 dates · USD" in printed, sweep is self.MONTH)
                        self.assertIn("Google did not answer", self.err)

    def test_details_failure_is_not_a_date_without_flights(self):
        none = {"error": {"type": "no_flights", "message": "Google has no flights", "hint": "Try nearby dates"}}
        printed = self.details(none, self.LATE)
        self.assertEqual(self.code, 0)
        self.assertIn("\n\nTue 02 Mar: Google has no flights. Try nearby dates\n", printed)

    def test_months_over_93_days_say_how_to_split_them(self):
        self.assertEqual(self.terminal("dates", "EZE", "BOS", "mar-jun"), "")
        self.assertEqual(self.err.splitlines()[-1], "Split the range into searches of 93 dates or fewer")

    def test_block_other_times_and_others_stay_lines_in_json_after_a_text_search(self):
        from test_decode import GLUED, NIGHT, REGIONAL
        from test_schema import GLUED_LATER
        real = client.fetch
        client.fetch = lambda url: page([GLUED, GLUED_LATER, NIGHT, REGIONAL])
        self.serve(fake.Session(fake.EMPTY))
        try:
            self.terminal("search", "EZE", "BOS", "2026-12-10")
            replied = json.loads(self.terminal("search", "EZE", "BOS", "2026-12-10", "--json"))
        finally:
            client.fetch = real
        self.assertTrue(replied["flights"][0]["times"][0].startswith("2026-12-10 09:50 > 2026-12-11 00:30 JA711"))
        self.assertTrue(replied["others"][0].startswith("980.00 | American | google.com"))

    def test_the_terminal_shows_the_same_options_times_and_limit_lines(self):
        def via_scl(n, price, departs="06:00", carry_on=None):
            return row([leg(f"JA{n}", "EZE", "SCL", f"2026-12-10 {departs}", "2026-12-10 09:00", "JetSMART"),
                        leg(f"JA{n + 1}", "SCL", "BOS", "2026-12-10 11:00", "2026-12-10 23:00", "JetSMART")], price, 1020,
                       carry_on=carry_on)
        nonstop = row([leg("AA9", "EZE", "BOS", "2026-12-10 22:00", "2026-12-11 08:00", "American")], 900, 600)
        real = client.fetch
        client.fetch = lambda url: page([via_scl(10, 500), via_scl(20, 500, "07:00"), via_scl(30, 520, carry_on=1),
                                         via_scl(40, 530), via_scl(50, 540), via_scl(60, 550), nonstop])
        self.serve(fake.Session(fake.EMPTY))
        try:
            shown = self.terminal("search", "EZE", "BOS", "2026-12-10", "--limit", "2").splitlines()
            plain = self.terminal("search", "EZE", "BOS", "2026-12-10")
        finally:
            client.fetch = real
        prices = [m[1] for m in map(re.compile(r"\d+  (USD \d+)").match, shown) if m]
        self.assertEqual(prices, ["USD 500", "USD 520", "USD 900", "USD 530", "USD 540"])
        self.assertTrue(any(line.strip().startswith("also out at 07:00") for line in shown), shown)
        self.assertIn("3 other flights from USD 530", plain)

    BACK = dict(ONE_ROW["flights"][0]["out"], route="BOS-EZE", flights="JA710", depart="2026-12-20 10:00",
                arrive="2026-12-21 01:00", hours=13.0)

    def round_trip(self, out=None, back=None, **more):
        """ONE_ROW's option as a round trip, its directions changed."""
        row = ONE_ROW["flights"][0]
        return dict(row, out=dict(row["out"], **(out or {})), back=dict(self.BACK, **(back or {})), **more)

    def searched(self, *rows, **more):
        return self.replied("search_flights", dict(ONE_ROW, count=len(rows), flights=list(rows), **more), "search", "EZE",
                            "BOS", "2026-12-10", "2026-12-20", *(["--limit", "5"] if "others" in more else []))

    def test_block_says_the_dates_once_and_what_to_know_before_buying(self):
        row = self.round_trip(link="https://x.test/1", self_transfer=True, price_estimated=True, price_other_seller=True)
        self.assertEqual(self.searched(row), [
            "Top pick  out Thu 10 Dec, back Sun 20 Dec",
            "1  USD 720  JetSMART  separate tickets  outbound price only  price maybe another seller's  ·  bags not reported",
            "   Out   05:50 EZE → 20:30 BOS     16h42  nonstop  JA709",
            "   Back  10:00 BOS → 01:00 EZE +1  13h00  nonstop  JA710",
            "   https://x.test/1  Google Flights (the link lists where to buy)",
            "",
            "USD for 1 adult"])

    def test_block_other_times_are_one_line_with_what_changes(self):
        def at(hour):
            return {"flights": f"JA{hour}", "depart": f"2026-12-10 {hour:02d}:00"}
        for times, total, line in (
                ([(None, at(12)), (None, at(14)), (None, at(12) | {"flights": "JA1"})], 7,
                 "also back at 12:00, 14:00 and 4 more, same fare"),
                ([(at(9), None)], 1, "also out at 09:00, same fare"),
                ([(at(11), at(13)), (None, at(12))], 2, "also 11:00 out with 13:00 back, back at 12:00, same fare"),
                # Another connection at the hour the option leaves
                ([(at(11), {"flights": "JA1"}), (None, {"flights": "JA1"})], 2, "also out at 11:00, same fare")):
            with self.subTest(line):
                row = self.round_trip(times=[self.round_trip(*time) for time in times], times_total=total)
                self.assertEqual(self.searched(row)[5:7], [f"   {line}", ""])

    def test_block_others_take_two_lines_with_the_time_of_their_stops_in_all(self):
        long = {"route": "EZE-GRU-AEP/EZE-MIA-BOS", "arrive": "2026-12-12 09:40", "hours": 51.8, "layovers": [
            {"airport": "GRU", "minutes": 1300, "overnight": True}, {"airport": "AEP/EZE", "minutes": 960,
                                                                     "change_of_airport": True},
            {"airport": "MIA", "minutes": 105}]}
        one = {"route": "BOS-SCL-EZE", "layovers": [{"airport": "SCL", "minutes": 460}]}
        row = self.round_trip(long, one, price=980.0, airlines="Vueling Airlines, Ryanair, Aerolíneas Argentinas",
                              link="http://127.0.0.1:18375/7caoita4", self_transfer=True)
        self.assertEqual(self.searched(self.round_trip(), others=[row, dict(row, seller="Agency", site="agency.test")],
                                       others_total=9)[6:], [
            "Other flights",
            "2  USD 980  Vueling Airlines, Ryanair, Aerolíneas Argentinas  separate tickets  http://127.0.0.1:18375/7caoita4  "
            "Google Flights",
            "   05:50 EZE → 09:40 BOS +2  51h48  3 stops 39h25   10:00 BOS → 01:00 EZE +1  13h00  1 stop 7h40",
            "3  USD 980  Vueling Airlines, Ryanair, Aerolíneas Argentinas  separate tickets  http://127.0.0.1:18375/7caoita4  "
            "Agency (agency.test)",
            "   05:50 EZE → 09:40 BOS +2  51h48  3 stops 39h25   10:00 BOS → 01:00 EZE +1  13h00  1 stop 7h40",
            "",
            "7 other flights: a higher --limit shows them  ·  USD for 1 adult"])

    def test_block_by_default_more_flights_are_one_line_and_cost_one_row(self):
        reply = dict(ONE_ROW, others=[OTHER], others_total=1)
        with mock.patch.object(run, "search_flights", return_value=reply) as search:
            printed = self.terminal("search", "EZE", "BOS", "2026-12-10").splitlines()
        # The 3 options and one line, whose price the last line quotes
        self.assertEqual(search.call_args.kwargs["limit"], 4)
        self.assertEqual(printed[-1], "1 other flight from USD 980: --limit 5 shows it  ·  USD for 1 adult")
        self.assertTrue(printed[1].startswith("1  USD 720 (cheapest)  "), printed[1])
        self.assertNotIn("AA900", "\n".join(printed))

    def test_block_limit_reaches_the_search(self):
        with mock.patch.object(run, "search_flights", return_value=ONE_ROW) as search:
            self.terminal("search", "EZE", "BOS", "2026-12-10", "--limit", "2")
        self.assertEqual(search.call_args.kwargs["limit"], 5)

    def test_block_limit_reaches_the_search_past_what_the_mcp_takes(self):
        with mock.patch.object(run, "search_flights", return_value=ONE_ROW) as search:
            self.terminal("search", "EZE", "BOS", "2026-12-10", "--limit", "18")
        self.assertEqual(search.call_args.kwargs["limit"], 21)

    def test_json_limit_asks_for_at_least_one_flight(self):
        for given in ("0", "-1"):
            with self.subTest(given), mock.patch.object(run, "search_flights", return_value=ONE_ROW) as search:
                self.terminal("search", "EZE", "BOS", "2026-12-10", "--json", "--limit", given)
            self.assertEqual(search.call_args.kwargs["limit"], 1)

    def test_block_says_why_it_is_a_pick_unless_it_is_alone(self):
        first, second = ONE_ROW["flights"][0], dict(OTHER, adds=["nonstop", "other_airport"])
        self.assertTrue(self.searched(first)[1].startswith("1  USD 720  JetSMART"))
        printed = self.searched(first, second)
        self.assertEqual(printed[0], "Top picks  out Thu 10 Dec")
        self.assertTrue(printed[1].startswith("1  USD 720 (cheapest)  JetSMART"), printed[1])
        self.assertTrue(any(line.startswith("2  USD 980 (adds nonstop, other airport)  American") for line in printed))
        # An outbound's price is not the trip's
        printed = self.searched(dict(first, price_estimated=True), second)
        self.assertTrue(printed[1].startswith("1  USD 720  JetSMART"), printed[1])
        printed = self.searched(*(dict(row, price=None) for row in (first, second)))
        self.assertTrue(printed[1].startswith("1  price unknown  JetSMART"), printed[1])

    def test_style_and_width_are_the_terminals(self):
        link = "http://127.0.0.1:18375/7caoita4"
        row = self.round_trip(price=980.0, airlines="Vueling Airlines, Ryanair, Aerolíneas Argentinas", link=link,
                              times=[self.round_trip(None, {"flights": "JA2", "depart": "2026-12-20 12:00"})], times_total=1)
        plain = self.searched(row, others=[row], others_total=9)
        with mock.patch.multiple("letsfly.cli.text", STYLED=True, WIDTH=150):
            wide = self.searched(row, others=[row], others_total=9)
        bold, grey = re.compile(r"\x1b\[1m(.*?)\x1b\[0m"), re.compile(r"\x1b\[2m(.*?)\x1b\[0m")
        self.assertEqual([grey.sub(r"\1", bold.sub(r"\1", line)) for line in wide], plain)
        text = "\n".join(wide)
        self.assertEqual(bold.findall(text), ["Top pick", "USD 980", "Other flights", "USD 980"])
        self.assertEqual(grey.findall(text), [
            "  out Thu 10 Dec, back Sun 20 Dec", "  ·  bags not reported", "  JA709", "  JA710",
            "  Google Flights (the link lists where to buy)", "   also back at 12:00, same fare", "  Google Flights",
            "8 other flights: a higher --limit shows them", "  ·  USD for 1 adult"])
        with mock.patch.multiple("letsfly.cli.text", STYLED=True, WIDTH=80):
            narrow = [grey.sub(r"\1", bold.sub(r"\1", line)) for line in self.searched(row, others=[row], others_total=9)]
        self.assertLessEqual(max(map(len, narrow)), 80)
        self.assertEqual("\n".join(narrow).count(link), 2)
        self.assertEqual(narrow[-5:], [f"   {link}  Google Flights", "   05:50 EZE → 20:30 BOS  16h42  nonstop",
                                       "   10:00 BOS → 01:00 EZE +1  13h00  nonstop", "", plain[-1]])

    def test_footer_meta_says_when_the_count_is_this_sessions_only_and_warns_on_stderr(self):
        self.serve(fake.Session())
        metasearch._spent.append(NOW - timedelta(seconds=250))
        printed = self.terminal("meta", "EZE", "MAD", "2027-04-14", "2027-04-28", "--limit", "1").rstrip().splitlines()
        self.assertEqual(printed[-1], "Cost: 1 search; streak of 250 s, of a safe 240 s (this session only: the proxy "
                                      "could not count the others)")
        self.assertNotIn("Warning", "\n".join(printed))
        self.assertTrue(self.err.startswith("Warning: This session has searched the metasearch for 250 s in a row"))

    def test_footer_counts_the_options_shown_and_gives_the_reason_sellers_are_missing_once(self):
        note = "Some sellers are unavailable, usually for hours"
        reply = dict(ONE_ROW, others=[OTHER], others_total=4,
                     note=note, sellers="some", all_sellers_in=None, cost=1)
        printed = self.replied("search_flights", reply, "search", "EZE", "BOS", "2026-12-10")
        self.assertEqual(printed[-3:], ["", "4 other flights from USD 980: --limit 5 shows them  ·  USD for 1 adult", note])
        self.assertNotIn("American", "\n".join(printed))
        self.assertNotIn("Some prices are missing", "\n".join(printed))
        self.assertNotIn("Cost", "\n".join(printed))

    def test_footer_some_sellers_without_a_reason_still_say_so(self):
        for seconds, line in ((140, "Some prices are missing. Search again in 140 s to see them all."),
                              (None, "Some prices are missing.")):
            with self.subTest(seconds):
                reply = dict(ONE_ROW, sellers="some", all_sellers_in=seconds, cost=0)
                printed = self.replied("search_flights", reply, "search", "EZE", "BOS", "2026-12-10")
                self.assertEqual(printed[-2:], ["USD for 1 adult", line])


FLOWN_4C = fake.itinerary([fake.segment([fake.flight("IB6800", "EZE", "MAD", "2027-04-14 10:00", "2027-04-15 02:00",
                                                    operator="4C")], 600),
                           fake.segment([fake.flight("IB6801", "MAD", "EZE", "2027-04-28 10:00", "2027-04-28 20:00")], 600)],
                          [("Iberia", 1500.0)])


def every_flight(out):
    """The first flight of every itinerary a reply has: its options, their other times and the lines in others."""
    rows = out.get("flights", [])
    return sorted([r["out"]["flights"].split()[0] for r in rows] + [t.split()[5] for r in rows for t in r.get("times", [])]
                  + [line.split(" | ")[4].split()[1] for line in out.get("others", [])])


class MetaConstraints(Base):
    """The constraints reach the metasearch's offers through the same rule as Google's rows."""

    def setUp(self):
        super().setUp()
        self.real_fetch = client.fetch
        client.fetch = lambda url: page([])
        self.serve(fake.Session(fake.body([fake.NONSTOP, fake.GLUED, fake.OPERATED, FLOWN_4C])))

    def tearDown(self):
        client.fetch = self.real_fetch
        super().tearDown()

    def kept(self, **arguments):
        metasearch._cache.clear()
        return every_flight(server.search_flights("EZE", "MAD", "2027-04-14", "2027-04-28", **arguments))

    def test_meta_offers_meet_the_constraints(self):
        cases = (({"avoid_airlines": ["UX"]}, ["IB6800", "IB6844", "LA8023"]),
                 ({"avoid_airlines": ["4C"]}, ["IB6844", "JA3070", "LA8023"]),
                 ({"single_ticket": True}, ["IB6800", "IB6844", "LA8023"]),
                 ({"max_hours": 13}, ["IB6800", "IB6844"]),
                 ({"max_layover_hours": 3}, ["IB6800", "IB6844", "LA8023"]),
                 ({"arrival_window": "10-17"}, ["IB6844", "JA3070"]),
                 ({"return_arrival_window": "0-2"}, ["JA3070", "LA8023"]))
        for arguments, flights in cases:
            with self.subTest(arguments):
                self.assertEqual(self.kept(**arguments), flights)

    def test_an_airline_that_only_flies_a_leg_is_named_by_the_result(self):
        flown_ar = fake.itinerary([fake.segment([fake.flight("UX100", "EZE", "MAD", "2027-04-14 10:00", "2027-04-15 02:00",
                                                             operator="AR")], 600),
                                   fake.segment([fake.flight("UX101", "MAD", "EZE", "2027-04-28 10:00", "2027-04-28 20:00")],
                                                600)], [("Air Europa", 900.0)])
        self.serve(fake.Session(fake.body([fake.NONSTOP, flown_ar],
                                          names={"IB": "Iberia", "UX": "Air Europa", "AR": "Aerolíneas Argentinas"})))
        self.assertEqual(self.kept(avoid_airlines=["AR"]), ["IB6844"])

    def test_a_multi_city_trip_meets_them_on_every_leg_and_has_no_return_arrival(self):
        later = [{"origin": "MAD", "destination": "EZE", "date": "2027-04-28"}]
        out = server.search_flights("EZE", "MAD", "2027-04-14", next_legs=later, avoid_airlines=["UX"], max_hours=13)
        self.assertEqual(every_flight(out), ["IB6800", "IB6844"])
        error = server.search_flights("EZE", "MAD", "2027-04-14", next_legs=later, return_arrival_window="0-2")["error"]
        self.assertEqual((error["type"], error["param"]), ("invalid_request", "return_arrival_window"))
        error = server.search_flights("EZE", "MAD", "2027-04-14", next_legs=later, max_hours=1)["error"]
        self.assertEqual((error["type"], error["message"]), ("filtered_out", "max_hours leaves no itinerary"))


if __name__ == "__main__":
    unittest.main()
