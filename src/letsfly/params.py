"""Checks what the tools receive and builds the Search; each error names the tool parameter at fault."""
import re
from datetime import datetime, timedelta

from letsfly import airports, models
from letsfly.models import ParseError, Search, ValidationError

STOPS = {"ANY": 0, "NON_STOP": 1, "ONE_STOP": 2, "TWO_PLUS_STOPS": 3}
SEATS = {"ECONOMY": 1, "PREMIUM_ECONOMY": 2, "BUSINESS": 3, "FIRST": 4}
# A range start further back than this moves to today; only a reversed range can start that far back
MAX_PAST_FROM_DAYS = 6
# Google refuses a date further ahead than this, counted from today in UTC
MAX_AHEAD_DAYS = 329
# Each stay costs a Google page per date: a month at 8 stays is 240 pages
MAX_STAYS = 8
# The ISO 4217 codes Google Flights prices in, checked live one by one. It answers any other code in US dollars, and
# ERN, FKP, KPW, SSP, SYP and ZWG with no flights at all
CURRENCIES = frozenset((
    "AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF "
    "CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ETB EUR FJD GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG "
    "HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL "
    "MGA MKD MMK MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR "
    "RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SOS SRD SVC SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD "
    "UYU UZS VES VND XAF XCD XCG XOF XPF YER ZAR ZMW").split())


def flight_search(origin, destination, date, return_date, max_stops, airlines, window, return_window, adults, cabin,
                  currency, avoid=None, arrive=None, return_arrive=None, max_hours=None, max_layover_hours=None,
                  single_ticket=False) -> Search:
    """The Search for search_flights; raises the first problem found, in the order of the parameters."""
    origins, destinations = airports.resolve(origin, "origin"), airports.resolve(destination, "destination")
    codes = airline_codes(airlines)
    hours, return_hours = departure_window(window), departure_window(return_window, "return_window")
    limits = constraints(avoid, arrive, return_arrive, max_hours, max_layover_hours, single_ticket)
    dates = [_segment_date(date, origins, destinations, "date")]
    if return_date:
        dates.append(_segment_date(return_date, destinations, origins, "return_date"))
        if dates[1] < dates[0]:
            raise ValidationError(f"The return date {dates[1]} comes before the departure date {dates[0]}",
                                  "return_date")
    elif return_hours:
        raise ValidationError("The return window needs a return date", "return_window")
    elif limits["return_arrive"]:
        raise ValidationError("The return arrival window needs a return date", "return_arrival_window")
    return Search(origins, destinations, dates, STOPS[max_stops], SEATS[cabin], adults, codes, hours,
                  parse_currency(currency), return_hours, **limits)


def constraints(avoid, arrive, return_arrive, max_hours, max_layover_hours, single_ticket):
    """The Search fields of the constraints no URL carries, checked in the order of the parameters."""
    return {"avoid": airline_codes(avoid, "avoid_airlines"), "arrive": departure_window(arrive, "arrival_window"),
            "return_arrive": departure_window(return_arrive, "return_arrival_window"),
            "max_minutes": _minutes(max_hours, "max_hours"), "max_layover": _minutes(max_layover_hours, "max_layover_hours"),
            "single_ticket": bool(single_ticket)}


def date_search(origin, destination, start_date, end_date, trip_days, adults, max_stops, currency, max_trip_days=None):
    """The Search, the days and the stays to sweep for cheapest_dates (stays [None]: one way): a reversed range is
    swapped, an old start moves to today."""
    stays = _stays(trip_days, max_trip_days)
    origins, destinations = airports.resolve(origin, "origin"), airports.resolve(destination, "destination")
    first = _segment_date(start_date, origins, destinations, "start_date")
    start, end = _day(start_date), _day(end_date, "to_date", "end_date")
    if start > end:
        start, end = end, start
    if end < models.earliest_day():
        raise ValidationError("The whole range is in the past", "end_date")
    if (models.today() - start).days > MAX_PAST_FROM_DAYS:
        start = min(models.today(), end)
    longest, field = (max_trip_days, "max_trip_days") if max_trip_days else (trip_days, "trip_days")
    stay, last = timedelta(days=longest or 0), _last_day()
    if end + stay > last:
        latest = last - stay
        message = f"The range ends past Google's horizon: it searches up to {last}" + (
            f", so a {longest}-day stay starts by {latest}" if longest else "")
        if start > latest:
            raise ValidationError(message, field, f"Start the range by {latest}, or shorten {field}")
        raise ValidationError(message, "end_date", f"End the range on {latest} or earlier")
    dates = [first] + ([_segment_date(_shift(first, trip_days), destinations, origins, "trip_days")] if trip_days else [])
    search = Search(origins, destinations, dates, STOPS[max_stops], 1, adults, currency=parse_currency(currency))
    return search, [start + timedelta(days=n) for n in range((end - start).days + 1)], stays


def _stays(trip_days, max_trip_days):
    if max_trip_days is None:
        return [trip_days]
    if not trip_days:
        raise ValidationError("max_trip_days needs trip_days, the shortest stay", "max_trip_days",
                              "Set trip_days to the shortest stay")
    if max_trip_days < trip_days:
        raise ValidationError(f"max_trip_days {max_trip_days} is shorter than trip_days {trip_days}", "max_trip_days",
                              f"Set max_trip_days to {trip_days} or more")
    if max_trip_days - trip_days >= MAX_STAYS:
        raise ValidationError(f"The stays from {trip_days} to {max_trip_days} days are {max_trip_days - trip_days + 1}"
                              f" and the limit is {MAX_STAYS}: each stay costs a page per date", "max_trip_days",
                              f"Set max_trip_days to {trip_days + MAX_STAYS - 1} or less")
    return list(range(trip_days, max_trip_days + 1))


def airline_codes(codes, param="airlines"):
    if not codes:
        return set()
    tokens = [token.strip().upper() for item in codes for token in re.split(r"[,\s]+", item) if token.strip()]
    if not tokens:
        raise ParseError(f"No airline code in {codes!r}", param)
    for code in tokens:
        if not re.fullmatch(r"[A-Z0-9]{2}", code):
            raise ParseError(f"'{code}' is not an airline code: two letters or digits, as AR or LA", param)
    return set(tokens)


def _minutes(hours, param):
    """A cap given in hours, as minutes; None when not given."""
    if hours is None:
        return None
    if hours <= 0:
        raise ValidationError(f"{param} has to be more than 0 hours", param)
    return round(hours * 60)


def departure_window(window, param="departure_window"):
    """(earliest, latest) hour from "6-20", departure or arrival; reversed hours are swapped."""
    if not window:
        return None
    try:
        parts = window.split("-")
        if len(parts) != 2:
            raise ValueError
        earliest, latest = int(parts[0].strip()), int(parts[1].strip())
        if not (0 <= earliest <= 23 and 0 <= latest <= 23):
            raise ValueError
    except ValueError:
        raise ParseError(f"'{window}' is not a window of hours: two hours from 0 to 23, as 6-20", param) from None
    if latest == 0:
        raise ValidationError("The window has to end after hour 0", param)
    return min(earliest, latest), max(earliest, latest)


def parse_currency(currency):
    code = currency.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise ParseError(f"'{currency}' is not a currency code: three letters, as USD or ARS", "currency")
    if code not in CURRENCIES:
        # An ISO code starts with its country's code, so a typo in the last letter keeps the country. X codes
        # (metals, units of account, regional francs) have no country
        near = [] if code[0] == "X" else sorted(c for c in CURRENCIES if c[:2] == code[:2])
        raise ParseError(f"Google Flights does not price in '{code}'", "currency",
                         f"Use {' or '.join(near)}" if near else "Use one of the codes currency lists")
    return code


def _segment_date(text, origins, destinations, param):
    """The date of one direction, zero-padded; a typo raises ParseError, from the ValueError of strptime."""
    try:
        normalized = datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as e:
        raise ParseError(f"'{text}' is not a date: YYYY-MM-DD", param) from e
    if _day(normalized) < models.earliest_day():
        raise ValidationError(f"{normalized} is in the past: that day is over in every time zone", param)
    if _day(normalized) > (last := _last_day()):
        raise ValidationError(f"{normalized} is past Google's horizon: it searches up to {last}", param,
                              f"Search on {last} or earlier")
    if origins[0] == destinations[0]:
        raise ValidationError("The origin and the destination are the same airport", "destination")
    return normalized


def _last_day():
    return models.today() + timedelta(days=MAX_AHEAD_DAYS)


def _shift(day, days):
    return (_day(day) + timedelta(days=days)).strftime("%Y-%m-%d")


def _day(text, field=None, param=None):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as e:
        if field is None:
            raise
        raise ValidationError(f"'{text}' is not a date: YYYY-MM-DD", param) from e
