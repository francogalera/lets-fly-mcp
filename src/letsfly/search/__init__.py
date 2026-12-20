"""The search layer: what is asked (FlightRequest, DateRequest), one operation per tool (flights, dates, airports and
the metasearch alone) that checks it, asks the sources and joins their fares, and which fares come first."""
from letsfly import airports as _airports
from letsfly.search.choose import OPTIONS, chosen, flight_code, options, priced, varied
from letsfly.search.dates import dates
from letsfly.search.flights import flights, metasearch_only
from letsfly.search.request import CURRENCIES, DateRequest, FlightRequest

__all__ = ["OPTIONS", "chosen", "flight_code", "options", "priced", "varied", "dates", "flights", "metasearch_only",
           "CURRENCIES", "DateRequest", "FlightRequest", "airports"]


def airports(query, limit):
    """(airports best match first, how many match in all) for a code, city, airport name, region or country."""
    return _airports.search(query, limit)
