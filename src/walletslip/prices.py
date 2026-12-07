"""What an asset was worth at a moment in the past, from CoinGecko.

CoinGecko returns hourly prices for ranges of 2 to 90 days. We ask for fixed 30 day windows, so one cached answer
prices many payments, and use the recorded price nearest to the payment. We never average, interpolate or assume that
a stablecoin is worth exactly 1. If there is no price close enough, the payment is reported as not priced.
"""
import json
import re
import threading
import time
import unicodedata
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import requests

from .store import Store

DAY = 86_400
WINDOW = 30 * DAY
MARGIN = 2 * 3600              # overlap, so a payment at the edge of a window still has prices on both sides
MAX_GAP = 90 * 60              # a price further than this from the payment is not used
CLOCK_SLACK = 120              # our clock can be a little behind Solana's
SETTLED_AFTER = 2 * DAY        # a window this old is complete, so it can be cached for longer
ROOTS = {'none': 'https://api.coingecko.com/api/v3', 'demo': 'https://api.coingecko.com/api/v3',
         'pro': 'https://pro-api.coingecko.com/api/v3'}
HEADERS = {'demo': 'x-cg-demo-api-key', 'pro': 'x-cg-pro-api-key'}
FREE_HISTORY = 365 * DAY - 3600  # the free plans refuse a whole range if it starts earlier than 365 days ago
TOO_OLD = 'Our CoinGecko plan does not include a price for this date.'
SMALLEST, LARGEST = Decimal('1e-18'), Decimal('1e15')  # also covers times in milliseconds
PAUSE = {'none': 6.0, 'demo': 0.8, 'pro': 0.15}  # seconds between calls, to stay under each plan's limit


class PriceUnavailable(Exception):
    """No trustworthy price. The message is safe to show to people."""


class PriceServiceBusy(PriceUnavailable):
    """CoinGecko could not answer now. Trying again later may work."""


def _rows(body: Any) -> list[tuple[str, dict[str, Any]]]:
    """The entries of a JSON object that are objects themselves. Anything unexpected is left out."""
    return [(key, row) for key, row in body.items() if isinstance(row, dict)] if isinstance(body, dict) else []


def _clean(value: Any, limit: int) -> str:
    """Text that anyone can influence by naming a token: one line of ordinary visible characters."""
    if not isinstance(value, str):
        return ''
    text = ' '.join(unicodedata.normalize('NFC', value).split())
    return ''.join(c for c in text if c.isprintable() and c not in '<>"\'`')[:limit]


def usable(number: Any) -> bool:
    """A sensible positive number, short enough for a statement (which allows 60 characters)."""
    return (isinstance(number, Decimal) and number.is_finite() and SMALLEST <= number <= LARGEST
            and len(format(number, 'f')) <= 60)


@dataclass(frozen=True)
class PricePoint:
    price: Decimal
    at: int   # Unix time, in seconds, of the recorded price
    gap: int  # seconds between the payment and that price
    usd_price: Decimal | None = None  # these three are only used for KES (see fx.py)
    rate: Decimal | None = None
    rate_day: str | None = None


class CoinGecko:
    def __init__(self, store: Store, api_key: str = '', plan: str = 'none', session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        if plan not in ROOTS:
            raise ValueError('COINGECKO_API_PLAN must be none, demo or pro')
        if (plan == 'none') == bool(api_key):
            raise ValueError('Set COINGECKO_API_KEY and COINGECKO_API_PLAN (demo or pro) together')
        self.store, self.plan, self.sleep, self.clock = store, plan, sleep, clock
        self.session = session or requests.Session()
        self.headers = {'accept': 'application/json'}
        if plan in HEADERS:
            self.headers[HEADERS[plan]] = api_key
        self._lock = threading.RLock()  # one request at a time, so the same window is never fetched twice
        self._last_call = 0.0

    # ------------------------------------------------------------------------------------- requests
    def _get(self, path: str, params: dict[str, Any]) -> Any:
        for attempt in range(3):
            wait = self._last_call + PAUSE[self.plan] - self.clock()
            if wait > 0:
                self.sleep(wait)
            self._last_call = self.clock()
            try:
                response = self.session.get(ROOTS[self.plan] + path, params=params, headers=self.headers, timeout=20)
            except requests.RequestException:
                self.sleep(2 ** attempt)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                after = response.headers.get('Retry-After', '')
                self.sleep(min(int(after), 30) if after.isdigit() else 5 * (attempt + 1))
                continue
            if response.status_code in (401, 403):
                if '10012' in response.text:  # CoinGecko's code for a date outside the plan
                    raise PriceUnavailable(TOO_OLD)
                raise PriceServiceBusy('CoinGecko refused our API key, so there are no prices now.')
            if response.status_code != 200:
                raise PriceUnavailable('CoinGecko has no price for this request.')
            try:
                return json.loads(response.text, parse_float=Decimal, parse_int=Decimal)
            except ValueError:
                self.sleep(2 ** attempt)
        raise PriceServiceBusy('CoinGecko is busy. Please try again in a few minutes.')

    # ------------------------------------------------------------------------------------- history
    def _window(self, coin_id: str, currency: str, number: int) -> list[list[Any]]:
        """[[unix seconds, price as text], ...] in time order."""
        key = f'prices:1:{coin_id}:{currency}:{number}'
        with self._lock:
            cached = self.store.get(key)
            if cached is not None:
                return cached
            now = int(self.clock())
            start, end = number * WINDOW - MARGIN, min((number + 1) * WINDOW + MARGIN, now)
            cut = self.plan != 'pro' and start < now - FREE_HISTORY
            if cut:
                start = now - FREE_HISTORY
            body = self._get(f'/coins/{coin_id}/market_chart/range',
                             {'vs_currency': currency, 'from': start, 'to': end, 'precision': 'full'})
            rows = body.get('prices') if isinstance(body, dict) else None
            if not isinstance(rows, list):
                raise PriceUnavailable('CoinGecko sent an answer we could not read.')
            points = sorted([int(row[0]) // 1000, str(row[1])] for row in rows
                            if isinstance(row, list) and len(row) == 2 and usable(row[0]) and usable(row[1]))
            settled = (number + 1) * WINDOW + MARGIN < now - SETTLED_AFTER
            if points:
                self.store.put(key, points, 600 if not settled else DAY if cut else 30 * DAY)
            return points

    def price_at(self, coin_id: str, currency: str, when: int) -> PricePoint:
        if when > self.clock() + CLOCK_SLACK:
            raise PriceUnavailable('The payment time is in the future.')
        if self.plan != 'pro' and when < self.clock() - FREE_HISTORY:
            raise PriceUnavailable(TOO_OLD)
        points = self._window(coin_id, currency, when // WINDOW)
        index = bisect_left(points, when, key=lambda point: point[0])
        near = points[max(index - 1, 0):index + 1]
        if not near:
            raise PriceUnavailable('CoinGecko has no price for this date.')
        at, price = min(near, key=lambda point: abs(point[0] - when))
        gap = abs(at - when)
        if gap > MAX_GAP:
            raise PriceUnavailable(f'CoinGecko has no price within {MAX_GAP // 60} minutes of this payment.')
        return PricePoint(Decimal(price), at, gap)

    # ------------------------------------------------------------------------------------- any token
    def coin_for(self, mint: str) -> dict[str, str] | None:
        """CoinGecko's coin for a Solana token address: {'id', 'symbol', 'name'}, or None if it lists none.

        The name only ever comes from CoinGecko, matched by the token's exact address, so a fake token cannot borrow a
        real one's name. The id is checked strictly, because it goes into later requests."""
        key = f'contract:1:{mint}'
        with self._lock:
            cached = self.store.get(key)
            if cached is None:
                try:
                    body = self._get(f'/coins/solana/contract/{mint}', {})
                except PriceServiceBusy:
                    raise
                except PriceUnavailable:  # CoinGecko does not list this token
                    body = None
                found = {}
                if isinstance(body, dict) and isinstance(body.get('id'), str) \
                        and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,99}', body['id']):
                    found = {'id': body['id'], 'symbol': _clean(body.get('symbol'), 16).upper(),
                             'name': _clean(body.get('name'), 60)}
                self.store.put(key, found, 7 * DAY if found else DAY)
                cached = found
        return cached or None

    # ------------------------------------------------------------------------------------- today
    def current(self, coin_ids: list[str], currency: str) -> dict[str, Decimal]:
        """Today's prices, for comparison only."""
        ids = ','.join(sorted(set(coin_ids)))
        if not ids:
            return {}
        key = f'now:1:{ids}:{currency}'
        with self._lock:
            cached = self.store.get(key)
            if cached is None:
                body = self._get('/simple/price', {'ids': ids, 'vs_currencies': currency, 'precision': 'full'})
                cached = {coin: str(row[currency]) for coin, row in _rows(body)
                          if coin in coin_ids and usable(row.get(currency))}
                self.store.put(key, cached, 120)
        return {coin: Decimal(price) for coin, price in cached.items()}

    def usd_rate_today(self, code: str) -> Decimal:
        """Units of `code` per US dollar now. We have no history for these currencies, so this is never used to
        value a payment."""
        with self._lock:
            rates = self.store.get('rates:1')
            if rates is None:
                body = self._get('/exchange_rates', {})
                rates = {name: str(row['value']) for name, row in _rows(dict(_rows(body)).get('rates'))
                         if row.get('type') == 'fiat' and usable(row.get('value'))}
                self.store.put('rates:1', rates, 600)
        if code not in rates or 'usd' not in rates:
            raise PriceUnavailable('CoinGecko has no rate for this currency today.')
        return Decimal(rates[code]) / Decimal(rates['usd'])
