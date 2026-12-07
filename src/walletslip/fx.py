"""Value payments in Kenyan shillings, which CoinGecko does not have price history for.

    KES price = CoinGecko's US dollar price when the payment arrived x the Central Bank of Kenya (CBK) rate for that day

CBK's daily US dollar rates come from Frankfurter (https://frankfurter.dev), using only its CBK data. Frankfurter's
usual KES rate mixes several sources, so we never use it. On 2 December 2026, all 998 rates from January 2020 to
January 2024 matched CBK's own file.

The day is the day in Nairobi. CBK publishes no rates at weekends or on holidays, so we use the last one before. We only
do that once a later rate exists. Until then, the rate for that day could still be on its way, and a check done later
would give a different answer.
"""
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import requests

from .prices import CoinGecko, PricePoint, PriceServiceBusy, PriceUnavailable, usable
from .store import Store

URL = 'https://api.frankfurter.dev/v2/rates'
NAIROBI = timezone(timedelta(hours=3))  # Kenya does not change its clocks
MAX_RATE_AGE = 7   # days. The longest real gap from 2020 to 2026 was 6
AROUND = timedelta(days=MAX_RATE_AGE + 1)
LOWEST, HIGHEST = Decimal(10), Decimal(1000)  # anything else means the answer is wrong
BUSY = 'The exchange rate service is busy. Please try again in a few minutes.'
UNREADABLE = 'The exchange rate service sent an answer we could not read.'


@dataclass(frozen=True)
class Rate:
    rate: Decimal  # Kenyan shillings for 1 US dollar
    day: str       # the day CBK published it for


def nairobi_day(when: float) -> date:
    return datetime.fromtimestamp(when, UTC).astimezone(NAIROBI).date()


class CentralBank:
    def __init__(self, store: Store, session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        self.store, self.session = store, session or requests.Session()
        self.sleep, self.clock = sleep, clock
        self._lock = threading.RLock()  # one request at a time, so the same month is never fetched twice
        self._last_call = 0.0

    def _get(self, first: date, last: date) -> dict[str, str]:
        params = {'base': 'USD', 'quotes': 'KES', 'providers': 'CBK', 'from': first.isoformat(), 'to': last.isoformat()}
        for attempt in range(4):
            wait = self._last_call + 1 - self.clock()
            if wait > 0:
                self.sleep(wait)
            self._last_call = self.clock()
            try:
                response = self.session.get(URL, params=params, headers={'accept': 'application/json'}, timeout=20)
            except requests.RequestException:
                self.sleep(2 ** attempt)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                after = response.headers.get('Retry-After', '')
                self.sleep(min(int(after), 30) if after.isdigit() else 3 * (attempt + 1))
                continue
            if response.status_code != 200:
                raise PriceUnavailable('There is no Central Bank of Kenya rate for this date.')
            return self._read(response.text, first, last)
        raise PriceServiceBusy(BUSY)

    @staticmethod
    def _read(text: str, first: date, last: date) -> dict[str, str]:
        """{day: rate}. If any part looks wrong, none is used. Frankfurter may add the last rate before `first`."""
        try:
            rows = json.loads(text, parse_float=Decimal, parse_int=Decimal)
            found: dict[str, str] = {}
            for row in rows:
                day, rate = date.fromisoformat(row['date']), row['rate']
                if (row['base'], row['quote']) != ('USD', 'KES') or not first - AROUND <= day <= last \
                        or day.isoformat() in found or not usable(rate) or not LOWEST <= rate <= HIGHEST:
                    raise ValueError('unexpected rate')
                found[day.isoformat()] = format(rate, 'f')
        except (KeyError, TypeError, ValueError) as exc:
            raise PriceUnavailable(UNREADABLE) from exc
        return found

    def _month(self, day: date) -> dict[str, str]:
        """Every rate in this day's month, with enough days on each side for holidays."""
        key = f'cbk:1:{day:%Y-%m}'
        with self._lock:
            cached = self.store.get(key)
            if cached is not None:
                return cached
            start = day.replace(day=1)
            end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
            today = nairobi_day(self.clock())
            rates = self._get(start - AROUND, min(end + AROUND, today))
            settled = end + AROUND + timedelta(days=2) < today
            self.store.put(key, rates, 30 * 86_400 if settled else 1800)
            return rates

    def rate_on(self, when: int) -> Rate:
        day = nairobi_day(when)
        rates = self._month(day)
        if day.isoformat() in rates:
            return Rate(Decimal(rates[day.isoformat()]), day.isoformat())
        if not any(other > day.isoformat() for other in rates):
            raise PriceUnavailable('The Central Bank of Kenya rate for this day is not ready yet. Please try again in '
                                   'a day or two, or after the weekend or holiday.')
        earlier = max((other for other in rates if other < day.isoformat()), default=None)
        if earlier is None or (day - date.fromisoformat(earlier)).days > MAX_RATE_AGE:
            raise PriceUnavailable(f'There is no Central Bank of Kenya rate within {MAX_RATE_AGE} days before this '
                                   'payment.')
        return Rate(Decimal(rates[earlier]), earlier)

    def latest(self) -> Rate:
        """The newest rate, for comparisons with today. It is never used to value a payment."""
        today = nairobi_day(self.clock())
        rates = self._month(today)
        newest = max(rates, default=None)
        if newest is None or (today - date.fromisoformat(newest)).days > MAX_RATE_AGE:
            raise PriceUnavailable('There is no recent Central Bank of Kenya rate.')
        return Rate(Decimal(rates[newest]), newest)


class Valuer:
    """CoinGecko prices in every currency. For KES, it also uses CBK's rate."""

    def __init__(self, gecko: CoinGecko, bank: CentralBank):
        self.gecko, self.bank = gecko, bank

    def price_at(self, coin_id: str, currency: str, when: int) -> PricePoint:
        if currency != 'kes':
            return self.gecko.price_at(coin_id, currency, when)
        point, rate = self.gecko.price_at(coin_id, 'usd', when), self.bank.rate_on(when)
        return replace(point, price=point.price * rate.rate, usd_price=point.price, rate=rate.rate, rate_day=rate.day)

    def current(self, coin_ids: list[str], currency: str) -> dict[str, Decimal]:
        if currency != 'kes' or not coin_ids:
            return self.gecko.current(coin_ids, currency)
        prices, rate = self.gecko.current(coin_ids, 'usd'), self.bank.latest().rate
        return {coin: price * rate for coin, price in prices.items()}

    def usd_rate_today(self, code: str) -> Decimal:
        return self.gecko.usd_rate_today(code)

    def coin_for(self, mint: str) -> dict[str, str] | None:
        return self.gecko.coin_for(mint)
