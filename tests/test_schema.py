"""The outputSchema of each tool: a description on every field, and the output of the 4 tools and every error fit it.
A client that checks results, as MCP asks, rejects a result that breaks the schema."""
import json
import typing
import unittest
from unittest import mock

from fake_pages import days, leg, page, reference, row
import fake_metasearch
from letsfly import errors, models
from letsfly.mcp import protocol as mcp, server
from letsfly.sources import metasearch
from letsfly.sources.google import client
from test_decode import BACK, GLUED, NIGHT, NOW, REGIONAL
from test_mcp import converse

GLUED_LATER = row([leg("JA711", "EZE", "SCL", "2026-12-10 09:50", "2026-12-10 11:05", "JetSMART"),
                   leg("LA2504", "SCL", "BOS", "2026-12-10 14:00", "2026-12-11 00:30", "LATAM")],
                  720, 1000, carry_on=0, self_transfer=True)

TOOLS = ("search_flights", "cheapest_dates", "find_airports")


def fields(schema, path=""):
    """Every property of schema, nested ones included, as (path, its schema)."""
    for name, sub in schema.get("properties", {}).items():
        yield f"{path}.{name}".lstrip("."), sub
        yield from fields(sub, f"{path}.{name}")
    for branch in schema.get("anyOf", []):
        yield from fields(branch, path)
    if "items" in schema:
        yield from fields(schema["items"], f"{path}[]")
    if isinstance(schema.get("additionalProperties"), dict):
        yield from fields(schema["additionalProperties"], f"{path}{{}}")


def kinds(cls):
    return [cls] + [sub for child in cls.__subclasses__() for sub in kinds(child)]


class OutputSchema(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        listed = converse({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})[0]["result"]["tools"]
        cls.schemas = {t["name"]: t["outputSchema"] for t in listed if t["name"] in TOOLS}
        cls.inputs = {t["name"]: t["inputSchema"]["properties"].keys() for t in listed if t["name"] in TOOLS}

    def setUp(self):
        self.real = client.fetch, client.sleep, models.now
        client.sleep, models.now = lambda seconds: None, lambda: NOW

    def tearDown(self):
        client.fetch, client.sleep, models.now = self.real

    def fits(self, tool, out):
        self.assertEqual(mcp.problems(json.loads(json.dumps(out)), self.schemas[tool]), [])

    def test_three_tools_and_no_other(self):
        listed = converse({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})[0]["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in listed if not t["name"].startswith("test_")), sorted(TOOLS))

    def test_every_field_has_a_description(self):
        self.assertEqual(sorted(self.schemas), sorted(TOOLS))
        paths = {name: dict(fields(schema)) for name, schema in self.schemas.items()}
        self.assertIn("flights[].out.layovers[].overnight", paths["search_flights"])
        self.assertIn("price_reference.history.weekly", paths["search_flights"])
        self.assertIn("error.hint", paths["find_airports"])
        self.assertEqual({"sellers", "all_sellers_in", "cost", "flights[].seller", "flights[].site", "flights[].adds",
                          "flights[].times", "flights[].times_total", "others", "others_total", "by_airline[].airline"}
                         - paths["search_flights"].keys(), set())
        self.assertFalse({"summary", "all_links"} & (paths["search_flights"].keys() | self.inputs["search_flights"]))
        for name, found in paths.items():
            for path, schema in found.items():
                with self.subTest(f"{name} {path}"):
                    self.assertTrue(schema.get("description"))

    def test_flights_fit(self):
        client.fetch = lambda url: page([REGIONAL, NIGHT, GLUED, GLUED_LATER])
        out = server.search_flights("EZE", "BOS", "2026-12-10")
        self.assertEqual(([len(r.get("times", [])) for r in out["flights"]], len(out["others"])), ([1, 0], 1))
        self.fits("search_flights", out)
        outbounds = iter([[REGIONAL, NIGHT, GLUED]])
        client.fetch = lambda url: page(next(outbounds, [BACK]))
        out = server.search_flights("EZE", "BOS", "2026-12-10", "2026-12-20")
        self.assertEqual(sum(1 + len(r.get("times", [])) for r in out["flights"]) + out["others_total"], 3)
        self.fits("search_flights", out)

    def test_reference_fits(self):
        full = reference(2, 48, 62, 40, 145, [[1_788_472_800_000, 44], [1_788_559_200_000, 45]])
        partial = [2, [None, 48], None, None, None, None, 1, None, None, None, None]
        for block in (full, reference(3, 1111, 1036, 980, 1200), partial):
            client.fetch = lambda url, block=block: page([REGIONAL], block)
            out = server.search_flights("EZE", "BOS", "2026-12-10")
            self.assertIn("price_reference", out)
            self.fits("search_flights", out)

    def test_dates_fit(self):
        def fetch(url):
            if "2026-12-11" in days(url):
                raise TimeoutError("simulated")
            return page([REGIONAL, NIGHT])
        client.fetch = fetch
        out = server.cheapest_dates("EZE", "BOS", "2026-12-10", "2026-12-12", trip_days=7)
        self.assertEqual((out["count"], out["missing_dates"]), (2, ["2026-12-11"]))
        self.fits("cheapest_dates", out)
        client.fetch = lambda url: page([])
        out = server.cheapest_dates("EZE", "BOS", "2026-12-10", "2026-12-12")
        self.assertIn("note", out)
        self.fits("cheapest_dates", out)

    def test_dates_range_fits(self):
        client.fetch = lambda url: page([REGIONAL, NIGHT])
        out = server.cheapest_dates("EZE", "BOS", "2026-12-10", "2026-12-12", trip_days=7, max_trip_days=9)
        self.assertEqual(sorted(r["same_price_stays"] for r in out["dates"]), [[8, 9]] * 3)
        self.fits("cheapest_dates", out)
        self.assertIn("dates[].same_price_stays", dict(fields(self.schemas["cheapest_dates"])))

    def test_joined_flights_fit(self):
        session = fake_metasearch.Session(fake_metasearch.ONE_WAY)
        replies = iter([None, None, {"used_last_hour": 12, "blocked_at": "2026-12-01T09:00:00Z"}])
        client.fetch = lambda url: page([REGIONAL])
        with mock.patch.object(metasearch, "_session", lambda: session), mock.patch.object(metasearch, "sleep", lambda s: None), \
                mock.patch.object(metasearch, "_proxy", lambda method, path: next(replies, None)):
            metasearch._cache.clear()
            out = server.search_flights("EZE", "BOS", "2026-12-10")
            self.assertEqual((out["sellers"], [r["seller"] for r in out["flights"]]), ("all", ["JetSMART", None]))
            self.fits("search_flights", out)
            paused = server.search_flights("EZE", "BOS", "2026-12-11")
            self.assertEqual((paused["sellers"], paused["all_sellers_in"]), ("some", None))
            self.fits("search_flights", paused)
            metasearch._cache.clear()

    def test_airports_fit(self):
        self.fits("find_airports", server.find_airports("Londres"))

    def test_every_error_fits_every_tool(self):
        found = kinds(errors.FlightsError)
        self.assertEqual({cls.kind for cls in found}, set(typing.get_args(errors.Kind)))
        for error in [cls("message", "param", "hint") for cls in found] + [KeyError("bug")]:
            for tool in TOOLS:
                with self.subTest(f"{tool} {error!r}"):
                    self.fits(tool, {"error": errors.payload(error)})

    def test_exit_code_of_every_kind(self):
        """A new kind fails here until someone says what the terminal exits with."""
        sources = [f"{source}{what}" for source in ("google", "metasearch")
                   for what in ("", "_timeout", "_connection", "_certificate", "_http", "_page")]
        codes = {0: ["no_flights", "no_return_flights", "no_round_trip_fare", "filtered_out"],
                 1: ["internal", "unknown_tool", "metasearch_blocked", "metasearch_challenge", "google_verifying",
                     *sources],
                 2: ["invalid_arguments", "invalid_input", "invalid_request", "unknown_airport", "city_code",
                     "google_rejected"]}
        self.assertEqual({kind for listed in codes.values() for kind in listed}, set(typing.get_args(errors.Kind)))
        for code, listed in codes.items():
            for kind in listed:
                with self.subTest(kind):
                    self.assertEqual(errors.exit_code({"error": {"type": kind, "message": "m"}}), code)

    def test_codeshares_fit_even_with_flights_empty(self):
        partner = row([leg("BA175", "LHR", "JFK", "2026-12-10 09:35", "2026-12-10 12:35", "British Airways",
                           sold_as=("AA6936",))], 1010, 480)
        client.fetch = lambda url: page([partner])
        out = server.search_flights("LHR", "JFK", "2026-12-10", airlines=["AA"])
        self.assertEqual((out["flights"], out["codeshares"][0]["out"]["sold_as"]), ([], {"BA175": "AA6936"}))
        self.fits("search_flights", out)
        rows = self.schemas["search_flights"]["anyOf"][0]["properties"]["flights"]["items"]
        self.assertEqual(mcp.problems(json.loads(json.dumps(out["codeshares"][0])), rows), [])

    def test_seller_names_publish_their_max_length_and_a_longer_one_is_caught(self):
        paths = dict(fields(self.schemas["search_flights"]))
        self.assertEqual((paths["flights[].seller"]["anyOf"][0]["maxLength"], paths["by_airline[].airline"]["maxLength"]),
                         (60, 60))
        out = {"flights": [{"seller": "S" * 61}]}
        self.assertIn(("flights[0].seller", "flights[0].seller: longer than 60 characters"),
                      mcp.problems(out, self.schemas["search_flights"]["anyOf"][0]))

    def test_a_result_that_breaks_the_schema_is_caught(self):
        client.fetch = lambda url: page([REGIONAL])
        out = server.search_flights("EZE", "BOS", "2026-12-10")
        out["flights"][0]["price"] = "980"
        del out["flights"][0]["out"]["route"]
        self.assertEqual([path for path, _ in mcp.problems(out, self.schemas["search_flights"])],
                         ["flights[0].price", "flights[0].out.route"])


if __name__ == "__main__":
    unittest.main()
