"""Test doubles: a small Solana network and a CoinGecko that answer in the same shape as the real ones."""
import base64
import itertools
import json
import threading
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from chainkit.constants import CLUSTERS, TOKEN_PROGRAM
from fastapi.testclient import TestClient
from solders.keypair import Keypair

from walletslip import statement
from walletslip.assets import BY_SYMBOL
from walletslip.fx import CentralBank, Valuer
from walletslip.prices import CoinGecko
from walletslip.solana import Reader
from walletslip.store import Store
from walletslip.web import Settings, create_app

NOW = int(datetime(2026, 12, 1, 12, tzinfo=UTC).timestamp())
TODAY = date(2026, 12, 1)
HOUR = 3600
_ids = itertools.count(1)


def address() -> str:
    return str(Keypair().pubkey())


def ts(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp())


class FakeRpc:
    """The parts of chainkit's SolanaRpc that we use."""

    def __init__(self):
        self.txs, self.by_address = {}, {}
        self.genesis = CLUSTERS['mainnet-beta']['genesis_hash']
        self.hidden, self.errors, self.reads, self.extra_accounts = {}, [], 0, {}

    def genesis_hash(self):
        return self.genesis

    def transaction(self, signature, commitment='finalized'):
        assert commitment == 'finalized'
        self.reads += 1
        if self.errors:
            raise self.errors.pop(0)
        if self.hidden.get(signature, 0) > 0:
            self.hidden[signature] -= 1
            return None
        return self.txs.get(signature)

    def signatures_for_address(self, address, until=None, limit=100, commitment='finalized', before=None):
        rows = sorted(self.by_address.get(address, []), key=lambda r: -r['slot'])
        if before:
            rows = rows[[r['signature'] for r in rows].index(before) + 1:]
        return rows[:limit]

    def call(self, method, params):
        assert method == 'getTokenAccountsByOwner'
        return {'value': [{'pubkey': a} for a in self.extra_accounts.get((params[0], params[1]['mint']), [])]}

    def add(self, when: int, *, sol=None, tokens=None, signers=(), err=None, version=0, listed_for=(), payer=None,
            fee=5000, block_time=True):
        """sol: {owner: change in lamports, before any fee}; tokens: [(owner, symbol or (mint, program), change)]."""
        slot = next(_ids)
        signature = str(Keypair().sign_message(str(slot).encode()))
        payer = payer or address()
        owners = [payer, *[o for o in dict.fromkeys([*(sol or {}), *[t[0] for t in tokens or []]]) if o != payer]]
        keys, pre_rows, post_rows = list(owners), [], []
        for owner, token, change in tokens or []:
            mint, program = (BY_SYMBOL[token].mint, BY_SYMBOL[token].program) if isinstance(token, str) else token
            keys.append(address())
            start = 1_000_000_000_000
            for rows, amount in ((pre_rows, start), (post_rows, start + change)):
                rows.append({'accountIndex': len(keys) - 1, 'mint': mint, 'owner': owner, 'programId': program,
                             'uiTokenAmount': {'amount': str(amount), 'decimals': 6}})
        before = [10 ** 12] * len(keys)
        after = [b + (sol or {}).get(k, 0) - (fee if k == payer else 0) for b, k in zip(before, keys, strict=True)]
        self.txs[signature] = {
            'slot': slot, 'blockTime': when if block_time else None, 'version': version,
            'transaction': {'signatures': [signature], 'message': {'accountKeys': [
                {'pubkey': k, 'signer': k == payer or k in signers, 'writable': True} for k in keys]}},
            'meta': {'err': err, 'fee': fee, 'preBalances': before, 'postBalances': after,
                     'preTokenBalances': pre_rows, 'postTokenBalances': post_rows}}
        for who in listed_for or owners:
            self.by_address.setdefault(who, []).append({'signature': signature, 'slot': slot, 'err': err,
                                                        'blockTime': when if block_time else None})
        return signature

    def pay_token(self, wallet, mint, atomic, when, sender=None):
        """A payment in any token, by its address."""
        sender = sender or address()
        token = (mint, TOKEN_PROGRAM)
        return self.add(when, tokens=[(sender, token, -atomic), (wallet, token, atomic)], payer=sender,
                        listed_for=(wallet, sender))

    def pay(self, wallet, symbol, atomic, when, sender=None):
        sender = sender or address()
        if symbol == 'SOL':
            return self.add(when, sol={wallet: atomic, sender: -atomic}, payer=sender)
        return self.add(when, tokens=[(sender, symbol, -atomic), (wallet, symbol, atomic)], payer=sender,
                        listed_for=(wallet, sender))


def fast_reader(rpc, store) -> Reader:
    """A reader whose clock moves forward whenever it waits, so tests never really wait."""
    now, lock = [0.0], threading.Lock()

    def sleep(seconds):
        with lock:
            now[0] += seconds

    return Reader([], store, rpc=rpc, sleep=sleep, clock=lambda: now[0])


class FakeGecko:
    """A requests session that returns an hourly price history."""

    def __init__(self):
        self.calls, self.replies, self.special, self.base = [], [], {}, {
            'usd-coin': '0.9998', 'tether': '1.0001', 'paypal-usd': '0.9999', 'global-dollar': '1', 'euro-coin': '1.08',
            'solana': '150.123456789'}
        self.gaps, self.earliest = set(), 0
        self.contracts = {}  # {mint: {'id', 'symbol', 'name'}} that CoinGecko lists

    def get(self, url, params, headers, timeout):
        self.calls.append((url, dict(params), dict(headers)))
        if self.replies:
            return self.replies.pop(0)
        if '/coins/solana/contract/' in url:
            found = self.contracts.get(url.rsplit('/', 1)[1])
            return reply(found) if found else reply({'error': 'coin not found'}, 404)
        if url.endswith('/simple/price'):
            return reply({c: {params['vs_currencies']: float(self.base[c])} for c in params['ids'].split(',')})
        if url.endswith('/exchange_rates'):
            return reply({'rates': {'usd': {'type': 'fiat', 'value': 80000.0}, 'kes': {'type': 'fiat',
                                                                                     'value': 10336000.0},
                                    'ugx': {'type': 'fiat', 'value': 296000000.0}}})
        coin = url.split('/coins/')[1].split('/')[0]
        if params['from'] < self.earliest:
            return reply({'error': {'status': {'error_code': 10012}}}, 401)
        hours = range(-(-params['from'] // HOUR), params['to'] // HOUR + 1)
        rows = [f'[{h * HOUR * 1000},{self.special.get((coin, h * HOUR), self.base[coin])}]' for h in hours
                if h * HOUR not in self.gaps]
        return SimpleNamespace(status_code=200, headers={}, text='{"prices":[' + ','.join(rows) + ']}')


class FakeBank:
    """A requests session that answers like Frankfurter's Central Bank of Kenya rates. There are none at weekends."""

    def __init__(self):
        self.calls, self.replies, self.missing, self.default, self.rates = [], [], set(), '129.5000', None

    def get(self, url, params, headers, timeout):
        self.calls.append((url, dict(params)))
        if self.replies:
            answer = self.replies.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        day, last, rows = date.fromisoformat(params['from']), date.fromisoformat(params['to']), []
        while day <= last:
            text = day.isoformat()
            rate = self.rates.get(text) if self.rates is not None else self.default if day.weekday() < 5 else None
            if rate and text not in self.missing:
                rows.append(f'{{"date":"{text}","base":"USD","quote":"KES","rate":{rate}}}')
            day += timedelta(days=1)
        return reply('[' + ','.join(rows) + ']')


def fresh_prices(gecko, bank=None, store=None, sleep=lambda s: None) -> Valuer:
    store = store or Store()
    return Valuer(CoinGecko(store, session=gecko, sleep=sleep, clock=lambda: NOW),
                  CentralBank(store, bank or FakeBank(), sleep, lambda: NOW))


def reply(body, status=200, **headers):
    return SimpleNamespace(status_code=status, headers=headers, text=body if isinstance(body, str)
                           else json.dumps(body))


@pytest.fixture
def rpc():
    return FakeRpc()


@pytest.fixture
def gecko():
    return FakeGecko()


@pytest.fixture
def store():
    return Store()


@pytest.fixture
def waits():
    return []


@pytest.fixture
def reader(rpc, store):
    return fast_reader(rpc, store)


@pytest.fixture
def bank():
    return FakeBank()


@pytest.fixture
def prices(gecko, bank, store, waits):
    return fresh_prices(gecko, bank, store, waits.append)


@pytest.fixture
def client(reader, prices, monkeypatch):
    real = statement.period
    monkeypatch.setattr(statement, 'period', lambda first, last, today=None: real(first, last, TODAY))
    return TestClient(create_app(Settings(cache=':memory:', requests_per_minute=1000), reader, prices))


@pytest.fixture
def owner():
    return Keypair()


def sign(keypair: Keypair, text: str) -> str:
    return base64.b64encode(bytes(keypair.sign_message(text.encode()))).decode()


__all__ = ['HOUR', 'NOW', 'TODAY', 'TOKEN_PROGRAM', 'FakeBank', 'FakeGecko', 'FakeRpc', 'address', 'fast_reader',
           'fresh_prices', 'reply', 'sign', 'ts']
