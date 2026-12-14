"""Read the payments a wallet received from Solana itself.

Only finalized transactions count, and every transaction listed for the period must be read. If one cannot be read, the
whole scan stops with an error: a statement that silently leaves out a payment would be wrong.

Amounts come from balance changes, so it does not matter which app or program sent the money. Only the exact tokens in
assets.py count, which keeps fake "USDC" and airdropped spam out.
"""
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import Any

from chainkit import parse
from chainkit.addresses import AddressError, derive_ata, parse_pubkey
from chainkit.constants import ATA_PROGRAM, TOKEN_PROGRAM, genesis_hash
from chainkit.rpc import RpcError, SolanaRpc
from solders.pubkey import Pubkey

from .assets import ASSETS, BY_MINT, SOL, Asset
from .network import DEVNET, NAME, NETWORK
from .store import Store

MAX_TRANSACTIONS = 600
PAGE = 1000
MAX_PAGES = 5
WORKERS = 4
TRIES = 8
PUBLIC_SPEED = 3.0  # calls a second. The public server allows about 4 of each kind, so this leaves some room
FOREVER = 365 * 86_400
# Error replies that mean "try again", not "no": the node is behind, its storage is busy, or it had an internal error.
RETRY_CODES = {-32004, -32005, -32014, -32016, -32019, -32603}

PAYMENT, EXCHANGE, OWN_ACTION, OWN_TRANSFER, TWO_WAY = 'payment', 'exchange', 'own_action', 'own_transfer', 'two_way'
REASONS = {
    PAYMENT: '',
    EXCHANGE: 'Something else left your wallet in the same transaction, so this looks like a swap or a purchase.',
    OWN_ACTION: 'You signed this transaction yourself, so it may be a claim, a refund or a withdrawal.',
    OWN_TRANSFER: 'This came from another wallet you said is yours.',
    TWO_WAY: 'You have also sent money to this sender, so it may be your own wallet or a refund.',
}


class SolanaError(Exception):
    """The message is safe to show to people."""


class TooMany(SolanaError):
    pass


@dataclass(frozen=True)
class Payment:
    signature: str
    symbol: str
    atomic: int
    received_at: int
    slot: int
    senders: tuple[str, ...]
    kind: str

    @property
    def id(self) -> str:
        return f'{self.signature}:{self.symbol}'

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), 'id': self.id, 'senders': list(self.senders), 'reason': REASONS[self.kind]}


def clean_address(value: object) -> str:
    try:
        return str(parse_pubkey(value))
    except AddressError as exc:
        raise SolanaError('That is not a valid Solana wallet address.') from exc


def _account(owner: str, asset: Asset) -> str:
    """The wallet's usual account for a token. It may have been closed, so it is always included."""
    if asset.program == TOKEN_PROGRAM:
        return str(derive_ata(owner, asset.mint))
    seeds = [bytes(Pubkey.from_string(x)) for x in (owner, asset.program, asset.mint)]
    return str(Pubkey.find_program_address(seeds, Pubkey.from_string(ATA_PROGRAM))[0])


# ------------------------------------------------------------------------------------- one transaction
def slim(tx: dict[str, Any]) -> dict[str, Any]:
    """The parts we use, in the same shape the node sends them."""
    meta, message = tx.get('meta') or {}, tx['transaction']['message']
    rows = ('preTokenBalances', 'postTokenBalances')
    return {
        'slot': tx.get('slot'), 'blockTime': tx.get('blockTime'), 'version': tx.get('version'),
        'transaction': {'signatures': tx['transaction']['signatures'], 'message': {'accountKeys': [
            {'pubkey': k['pubkey'], 'signer': bool(k.get('signer'))} for k in message['accountKeys']]}},
        'meta': {'err': meta.get('err'), 'fee': meta.get('fee'), 'preBalances': meta.get('preBalances'),
                 'postBalances': meta.get('postBalances'), **{name: [
                     {'accountIndex': r['accountIndex'], 'mint': r['mint'], 'owner': r.get('owner'),
                      'programId': r.get('programId'), 'uiTokenAmount': {
                          'amount': r['uiTokenAmount']['amount'], 'decimals': r['uiTokenAmount'].get('decimals')}}
                     for r in meta.get(name) or []] for name in rows}},
    }


def token_changes(tx: dict[str, Any]) -> dict[tuple[str, str, str], int]:
    """{(owner, mint, program): change in atomic units} for every token in the transaction."""
    changes: dict[tuple[str, str, str], int] = defaultdict(int)
    for name, sign in (('preTokenBalances', -1), ('postTokenBalances', 1)):
        for row in tx['meta'].get(name) or []:
            if row.get('owner'):
                key = (row['owner'], row['mint'], row.get('programId') or TOKEN_PROGRAM)
                changes[key] += sign * int(row['uiTokenAmount']['amount'])
    return {key: change for key, change in changes.items() if change}


def sol_changes(tx: dict[str, Any]) -> dict[str, int]:
    """{account: change in lamports}. The network fee is added back for whoever paid it."""
    meta = tx['meta']
    keys = [k['pubkey'] for k in tx['transaction']['message']['accountKeys']]
    before, after = meta.get('preBalances') or [], meta.get('postBalances') or []
    if not len(keys) == len(before) == len(after):
        raise SolanaError('Solana sent an incomplete transaction. Please try again.')
    changes = {key: int(after[i]) - int(before[i]) for i, key in enumerate(keys)}
    if keys:
        changes[keys[0]] += int(meta.get('fee') or 0)
    return changes


def recipients(tx: dict[str, Any], wallet: str) -> set[str]:
    """Who the wallet sent something to, if it signed the transaction."""
    signers = {k['pubkey'] for k in tx['transaction']['message']['accountKeys'] if k.get('signer')}
    if wallet not in signers or tx['meta'].get('err') is not None:
        return set()
    tokens, found = token_changes(tx), set()
    for (owner, mint, program), change in tokens.items():
        if owner != wallet and change > 0 and tokens.get((wallet, mint, program), 0) < 0:
            found.add(owner)
    lamports = sol_changes(tx)
    if lamports.get(wallet, 0) < 0:
        found |= {key for key, change in lamports.items() if key != wallet and change > 0}
    return found


def payments_in(tx: dict[str, Any], wallet: str, own_wallets: frozenset[str] = frozenset(),
                sent_to: frozenset[str] = frozenset()) -> list[Payment]:
    """Supported assets that arrived in `wallet` in one finalized transaction, and what kind of movement each was."""
    if tx['meta'].get('err') is not None or not tx.get('blockTime'):
        return []
    tokens, lamports = token_changes(tx), sol_changes(tx)
    signers = {k['pubkey'] for k in tx['transaction']['message']['accountKeys'] if k.get('signer')}
    mine = {(mint, program): change for (owner, mint, program), change in tokens.items() if owner == wallet}
    arrived: list[tuple[Asset, int, tuple[str, ...]]] = []
    for (mint, program), change in mine.items():
        asset = BY_MINT.get(mint)
        if asset is None or asset.program != program or change <= 0:
            continue
        if program == TOKEN_PROGRAM:  # chainkit's checked parser; it ignores the newer token program on purpose
            change = parse.owner_delta(tx, wallet, mint)
            senders = tuple(s for s in parse.senders(tx, mint) if s != wallet)
        else:
            senders = tuple(sorted(owner for (owner, m, p), c in tokens.items()
                                   if m == mint and p == program and c < 0 and owner != wallet))
        if change > 0:
            arrived.append((asset, change, senders))
    sol = lamports.get(wallet, 0)
    if sol > 0:
        givers = tuple(sorted(key for key, change in lamports.items() if key != wallet and -change >= sol))
        arrived.append((SOL, sol, givers))
    gave_something = sol < 0 and wallet in signers or any(change < 0 for change in mine.values())
    result = []
    for asset, atomic, senders in arrived:
        if gave_something:
            kind = EXCHANGE
        elif senders and set(senders) <= own_wallets:
            kind = OWN_TRANSFER
        elif wallet in signers:
            kind = OWN_ACTION
        elif set(senders) & (sent_to | own_wallets):
            kind = TWO_WAY
        else:
            kind = PAYMENT
        result.append(Payment(tx['transaction']['signatures'][0], asset.symbol, atomic, int(tx['blockTime']),
                              int(tx['slot']), senders, kind))
    return result


# ------------------------------------------------------------------------------------- reading the network
class Pace:
    """One speed limit shared by every worker and visitor. When the server says "slow down", they all wait."""

    def __init__(self, per_second: float, sleep: Callable[[float], None], clock: Callable[[], float]):
        self.gap, self.sleep, self.clock = 1 / per_second, sleep, clock
        self._lock, self._next = threading.Lock(), 0.0

    def wait(self) -> None:
        while True:
            with self._lock:
                now = self.clock()
                if now >= self._next:
                    self._next = now + self.gap
                    return
                delay = self._next - now
            self.sleep(delay)

    def slow_down(self, seconds: float) -> None:
        with self._lock:
            self._next = max(self._next, self.clock() + seconds)


class Reader:
    def __init__(self, urls: list[str], store: Store, rpc: SolanaRpc | None = None,
                 sleep: Callable[[float], None] = time.sleep, per_second: float = PUBLIC_SPEED,
                 clock: Callable[[], float] = time.monotonic):
        self.rpc = rpc or SolanaRpc(urls)
        self.store, self.sleep = store, sleep
        self._checked = False
        self._pace = Pace(per_second, sleep, clock)

    def _call(self, func: Callable[[], Any]) -> Any:
        """Retry when every node is busy. Other errors are final."""
        for attempt in range(TRIES):
            self._pace.wait()
            try:
                return func()
            except RpcError as exc:
                if not (exc.transient or exc.code in RETRY_CODES or 'try again' in str(exc).lower()):
                    raise SolanaError('Solana refused this request. Check the address and try again.') from exc
                self._pace.slow_down(min(2 ** attempt, 10))
        raise SolanaError('Solana\'s public servers are busy. Please try again in a few minutes.')

    def check_network(self) -> None:
        if not self._checked:
            if self._call(self.rpc.genesis_hash) != genesis_hash(NETWORK):
                raise SolanaError(f'This server is not connected to {NAME}.')
            self._checked = True

    def transaction(self, signature: str) -> dict[str, Any] | None:
        """A finalized transaction (legacy, version 0 or version 1), or None if it does not exist."""
        # Version 2 keeps each token's decimal places, for receipts. Test money never shares a key with real money.
        key = f'tx:{"devnet:" if DEVNET else ""}2:{signature}'
        cached = self.store.get(key)
        if cached is not None:
            return cached
        tx = self._call(lambda: self.rpc.transaction(signature, commitment='finalized'))
        if tx is None:
            return None
        small = slim(tx)
        if small['transaction']['signatures'][0] != signature:
            raise SolanaError('Solana sent the wrong transaction. Please try again.')
        self.store.put(key, small, FOREVER)
        return small

    def _listed(self, signature: str) -> dict[str, Any]:
        """A transaction the network listed must exist. A node that is behind may need a moment."""
        for attempt in range(4):
            tx = self.transaction(signature)
            if tx is not None:
                return tx
            self.sleep(2 ** attempt)
        raise SolanaError('Solana listed a payment but could not show it yet. Nothing was left out: please try again '
                          'in a few minutes.')

    def accounts(self, wallet: str) -> list[str]:
        """The wallet and every account where it holds, or could have held, a supported token."""
        found = [wallet]
        for asset in ASSETS:
            if asset is SOL:
                continue
            found.append(_account(wallet, asset))
            answer = self._call(lambda a=asset: self.rpc.call('getTokenAccountsByOwner', [
                wallet, {'mint': a.mint}, {'encoding': 'jsonParsed', 'commitment': 'finalized'}]))
            found.extend(row['pubkey'] for row in answer['value'])
        return list(dict.fromkeys(found))

    def _signatures(self, address: str, start: int, end: int) -> Iterator[str]:
        before = None
        for _ in range(MAX_PAGES):
            page = self._call(lambda b=before: self.rpc.signatures_for_address(address, limit=PAGE, before=b,
                                                                              commitment='finalized'))
            for row in page:
                when = row.get('blockTime')
                if when is not None and when < start:
                    return
                if row.get('err') is None and (when is None or when < end):
                    yield row['signature']
            if len(page) < PAGE:
                return
            before = page[-1]['signature']
        raise TooMany('This wallet has too much activity since the start date. Choose a later start date.')

    def scan(self, wallet: str, start: int, end: int, own_wallets: frozenset[str] = frozenset(),
             progress: Callable[[str, int, int], None] = lambda *_: None) -> list[Payment]:
        """Everything that arrived from `start` up to (not including) `end`, oldest first."""
        self.check_network()
        progress('accounts', 0, 0)
        signatures: dict[str, None] = {}
        for address in self.accounts(wallet):
            for signature in self._signatures(address, start, end):
                signatures[signature] = None
                if len(signatures) > MAX_TRANSACTIONS:
                    raise TooMany(f'There are more than {MAX_TRANSACTIONS} transactions in this period. Choose a '
                                  'shorter one, for example one month.')
        total, done = len(signatures), 0
        progress('transactions', 0, total)
        transactions = []
        pool = ThreadPoolExecutor(WORKERS)
        try:
            for tx in pool.map(self._listed, signatures):
                transactions.append(tx)
                done += 1
                progress('transactions', done, total)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if any(not tx.get('blockTime') for tx in transactions):
            raise SolanaError('Solana did not give the time of one transaction. Please try again later.')
        sent_to = frozenset().union(*(recipients(tx, wallet) for tx in transactions))
        found = [p for tx in transactions if start <= tx['blockTime'] < end
                 for p in payments_in(tx, wallet, own_wallets, sent_to)]
        return sorted(found, key=lambda p: (p.received_at, p.slot, p.id))

    def payment(self, wallet: str, signature: str, symbol: str, patient: bool = False) -> Payment | None:
        """One payment, read again from the network, or None if it was not found. `patient` asks a few times, because
        a node that is slightly behind cannot see a new transaction yet."""
        tx = self.transaction(signature)
        for wait in (1, 2, 4) if patient else ():
            if tx is not None:
                break
            self.sleep(wait)
            tx = self.transaction(signature)
        if tx is None:
            return None
        return next((p for p in payments_in(tx, wallet) if p.symbol == symbol), None)
