"""A receipt for one Solana transaction: what moved, what it was worth then and now, the fee, and a link to check it.

A receipt is never stored. Its link names the transaction, and every time it is opened we read that transaction from
Solana again (finalized, mainnet only) and look up CoinGecko's prices again. Nobody can edit a receipt, because there is
nothing to edit: a changed number would no longer match Solana.

What moved comes from balance changes, for each owner:
- tokens: the owner's change, added up over all of their token accounts
- SOL: the owner's own account, plus wrapped SOL in their token accounts. The network fee is shown on its own
- account deposits: the SOL that keeps a token account open. When one wallet pays the deposit to open an account for
  another, that is shown as a note, never as a payment

CoinGecko gives every value: the recorded price closest to when the transaction became final (within 90 minutes, or "no
price"), today's price, and the change in between. Tokens are named by CoinGecko only, matched by their exact address. A
token CoinGecko does not list is shown as an unlisted token, never by the name it gives itself.
"""
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from solders.signature import Signature

from . import signed
from .assets import BY_MINT, CURRENCIES, SOL
from .fx import Valuer
from .prices import PriceUnavailable
from .solana import Reader, SolanaError, clean_address
from .statement import iso, note_for, plain

WSOL = 'So11111111111111111111111111111111111111112'
SOL_KEY = 'SOL'
MOST_ASSETS = 8      # assets looked up on CoinGecko for one receipt
MOST_PARTIES = 12    # owners listed under "everyone's changes"
NOT_FOUND = ('We could not find this transaction on Solana mainnet. If it is very new, wait a minute and try again. '
             'Transactions on devnet or testnet have no receipts.')


class ReceiptError(Exception):
    """The message is safe to show to people."""


def signature_from(text: object) -> str:
    """A transaction ID, or the link to one on an explorer such as Solana Explorer or Solscan."""
    if isinstance(text, str) and len(text) <= 400:
        for candidate in re.findall(r'[1-9A-HJ-NP-Za-km-z]{80,90}', text):
            try:
                if str(Signature.from_string(candidate)) == candidate:
                    return candidate
            except ValueError:
                continue
    raise ReceiptError('That is not a Solana transaction ID or link. Copy it from your wallet app or an explorer.')


# ------------------------------------------------------------------------------------- what moved
@dataclass(frozen=True)
class Moved:
    changes: dict[str, dict[str, int]]   # {owner: {asset: change in smallest units}}. SOL is 'SOL'
    decimals: dict[str, int]
    fee: int                             # lamports
    payer: str
    deposits: list[dict[str, Any]]       # deposits paid to open accounts for someone else
    signers: tuple[str, ...]


def movements(tx: dict[str, Any]) -> Moved:
    meta, message = tx.get('meta') or {}, tx['transaction']['message']
    keys = [key['pubkey'] for key in message['accountKeys']]
    before, after = meta.get('preBalances') or [], meta.get('postBalances') or []
    if not keys or not len(keys) == len(before) == len(after) or meta.get('fee') is None:
        raise ReceiptError('Solana sent an incomplete transaction. Please try again.')
    lamports = {key: int(after[i]) - int(before[i]) for i, key in enumerate(keys)}
    fee, payer = int(meta['fee']), keys[0]
    accounts: dict[int, dict[str, Any]] = {}
    decimals: dict[str, int] = {SOL_KEY: 9}
    for name, side in (('preTokenBalances', 'before'), ('postTokenBalances', 'after')):
        for row in meta.get(name) or []:
            account = accounts.setdefault(row['accountIndex'], {'before': 0, 'after': 0})
            account['mint'], account['owner'] = row['mint'], row.get('owner') or account.get('owner')
            account[side] = int(row['uiTokenAmount']['amount'])
            places = row['uiTokenAmount'].get('decimals')
            if isinstance(places, int) and 0 <= places <= 18:
                decimals[row['mint']] = places
    sol: dict[str, int] = defaultdict(int)
    deposit: dict[str, int] = defaultdict(int)
    tokens: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    token_keys = {keys[index] for index in accounts if index < len(keys)}
    for key, change in lamports.items():
        if key not in token_keys:
            sol[key] += change
    sol[payer] += fee  # the fee is shown on its own
    for index, account in accounts.items():
        if index >= len(keys) or not account.get('owner'):
            raise ReceiptError('Solana sent an incomplete transaction. Please try again.')
        owner, change, held = account['owner'], account['after'] - account['before'], lamports[keys[index]]
        if account['mint'] == WSOL:  # wrapped SOL is SOL. The rest of the account's SOL is its deposit
            sol[owner] += change
            deposit[owner] += held - change
        else:
            tokens[owner][account['mint']] += change
            deposit[owner] += held
    # A deposit that an owner did not pay for came from someone else: a note, not a payment.
    net = {owner: sol[owner] + deposit[owner] for owner in set(sol) | set(deposit)}
    received = {owner: min(max(deposit[owner], 0), max(net[owner], 0)) for owner in net}
    left, paid = sum(received.values()), {}
    for owner in [payer, *sorted(o for o in net if o != payer)]:
        if left <= 0:
            break
        if net[owner] < 0:
            paid[owner] = min(-net[owner], left)
            left -= paid[owner]
    changes: dict[str, dict[str, int]] = defaultdict(dict)
    for owner, amount in net.items():
        moved = amount - received[owner] + paid.get(owner, 0)
        if moved:
            changes[owner][SOL_KEY] = moved
    for owner, by_mint in tokens.items():
        for mint, change in by_mint.items():
            if change:
                changes[owner][mint] = change
    deposits = [{'owner': owner, 'lamports': amount, 'paid_by': [o for o, p in paid.items() if p]}
                for owner, amount in received.items() if amount]
    signers = tuple(key['pubkey'] for key in message['accountKeys'] if key.get('signer'))
    return Moved(dict(changes), decimals, fee, payer, deposits, signers)


# ------------------------------------------------------------------------------------- the receipt
def _amount(atomic: int, places: int) -> Decimal:
    return Decimal(atomic).scaleb(-places)


def money_text(value: Decimal) -> str:
    """Two decimal places, or four significant digits for amounts under one."""
    if value == 0 or abs(value) >= 1:
        return str(value.quantize(Decimal('0.01'), ROUND_HALF_UP))
    places = max(2, -value.adjusted() + 3)
    whole, _, part = format(value.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP), 'f').partition('.')
    part = part.rstrip('0').ljust(2, '0')
    return f'{whole}.{part}'


class _Assets:
    """What each asset is, from our own list or CoinGecko by its exact address, and its prices."""

    def __init__(self, prices: Valuer, currency: str, when: int):
        self.prices, self.currency, self.when = prices, currency, when
        self.info: dict[str, dict[str, Any]] = {}
        self.now: dict[str, Decimal] = {}

    def look_up(self, key: str, places: int) -> dict[str, Any]:
        if key in self.info:
            return self.info[key]
        if key == SOL_KEY:
            found = {'symbol': 'SOL', 'name': 'Solana', 'coin': SOL.coin_id, 'mint': ''}
        elif key in BY_MINT:
            asset = BY_MINT[key]
            found = {'symbol': asset.symbol, 'name': asset.name, 'coin': asset.coin_id, 'mint': key}
        else:
            coin = None
            if len(self.info) < MOST_ASSETS:
                try:
                    coin = self.prices.coin_for(key)
                except PriceUnavailable:
                    coin = None
            found = {'symbol': coin['symbol'] if coin else '', 'name': coin['name'] if coin else '',
                     'coin': coin['id'] if coin else None, 'mint': key}
        found.update(listed=found['coin'] is not None, decimals=places)
        self.info[key] = found
        return found

    def today(self) -> None:
        coins = sorted({info['coin'] for info in self.info.values() if info['coin']})
        try:
            self.now = self.prices.current(coins, self.currency)
        except PriceUnavailable:
            self.now = {}

    def value(self, key: str, atomic: int) -> dict[str, Any]:
        info = self.info[key]
        amount = _amount(atomic, info['decimals'])
        line: dict[str, Any] = {'asset': key, 'amount': plain(amount), 'then': None, 'now': None, 'problem': ''}
        if not info['coin']:
            line['problem'] = 'CoinGecko does not list this token, so it has no price.'
            return line
        try:
            point = self.prices.price_at(info['coin'], self.currency, self.when)
        except PriceUnavailable as exc:
            line['problem'] = str(exc)
        else:
            then = amount * point.price
            line['then'] = {'price': plain(point.price), 'value': money_text(then), 'at': iso(point.at),
                            'gap_minutes': round(point.gap / 60)}
            if point.usd_price is not None and point.rate is not None:
                line['then'].update(usd_price=plain(point.usd_price), rate=plain(point.rate), rate_day=point.rate_day)
            if key in BY_MINT:
                line['note'] = note_for(BY_MINT[key], self.currency, point)
        price_now = self.now.get(info['coin'])
        if price_now is not None:
            line['now'] = {'price': plain(price_now), 'value': money_text(amount * price_now)}
            if line['then']:  # how the asset's price changed, whichever way it moved here
                was = Decimal(line['then']['price'])
                line['now']['change'] = str(((price_now - was) / was * 100).quantize(Decimal('0.01'), ROUND_HALF_UP))
        return line


def build(reader: Reader, prices: Valuer, signature: str, *, wallet: str = '', currency: str = 'usd') -> dict[str, Any]:
    signature = signature_from(signature)
    if currency not in CURRENCIES:
        raise ReceiptError('Choose a currency from the list.')
    chosen = clean_address(wallet) if wallet else ''
    reader.check_network()
    tx = reader.transaction(signature)
    if tx is None:
        raise ReceiptError(NOT_FOUND)
    when = tx.get('blockTime')
    if not when:
        raise ReceiptError('Solana did not give this transaction\'s time. Please try again later.')
    moved = movements(tx)
    failed = (tx.get('meta') or {}).get('err') is not None
    perspective = chosen or moved.payer
    mine = moved.changes.get(perspective, {})
    sent = [asset for asset, change in mine.items() if change < 0]
    got = [asset for asset, change in mine.items() if change > 0]
    if failed:
        kind = 'failed'
    elif not mine:
        kind = 'none'
    elif len(sent) == 1 and not got:
        kind = 'sent'
    elif len(got) == 1 and not sent:
        kind = 'received'
    elif len(sent) == 1 and len(got) == 1:
        kind = 'swap'
    else:
        kind = 'other'
    assets = _Assets(prices, currency, int(when))
    ordered_owners = sorted(moved.changes, key=lambda o: (o != perspective, o != moved.payer, o))
    for owner in ordered_owners[:MOST_PARTIES]:
        for key in moved.changes[owner]:
            assets.look_up(key, moved.decimals.get(key, 0))
    assets.look_up(SOL_KEY, 9)
    assets.today()
    lines = [assets.value(key, change) for key, change in sorted(mine.items(), key=lambda kv: kv[1])]
    story: dict[str, Any] = {}
    if kind in ('sent', 'received'):
        asset = (sent or got)[0]
        others = [o for o, changes in moved.changes.items() if o != perspective
                  and changes.get(asset, 0) * mine[asset] < 0]
        story = {'asset': asset, 'from': [perspective] if kind == 'sent' else others,
                 'to': others if kind == 'sent' else [perspective]}
    elif kind == 'swap':
        gave, took = lines[0], lines[1]
        if gave['then'] and took['then']:
            given, taken = abs(Decimal(gave['then']['value'])), Decimal(took['then']['value'])
            story = {'difference': money_text(taken - given)}
            if given:
                story['share'] = str(((taken - given) / given * 100).quantize(Decimal('0.01'), ROUND_HALF_UP))
    signing, unsigned = _signing(tx, kind, story)
    fee = assets.value(SOL_KEY, moved.fee)
    parties = [{'owner': owner,
                'changes': [{'asset': key, 'amount': plain(_amount(change, assets.info[key]['decimals']))}
                            for key, change in moved.changes[owner].items() if key in assets.info]}
               for owner in ordered_owners[:MOST_PARTIES]]
    return {
        'signature': signature, 'slot': tx.get('slot'), 'time': iso(int(when)), 'ok': not failed, 'final': True,
        'currency': currency, 'wallet': perspective, 'chosen': bool(chosen), 'payer': moved.payer,
        'signers': list(moved.signers[:4]), 'kind': kind, 'story': story, 'lines': lines,
        'fee': {**fee, 'payer': moved.payer},
        'deposits': [{'owner': d['owner'], 'sol': plain(_amount(d['lamports'], 9)), 'paid_by': d['paid_by']}
                     for d in moved.deposits],
        'parties': parties, 'more_parties': max(len(ordered_owners) - MOST_PARTIES, 0),
        'assets': {key: {name: info[name] for name in ('symbol', 'name', 'listed', 'mint')}
                   for key, info in assets.info.items()},
        'source': 'CoinGecko and the Central Bank of Kenya' if currency == 'kes' else 'CoinGecko',
        'signing': signing, 'signing_problem': unsigned,
    }


def _signing(tx: dict[str, Any], kind: str, story: dict[str, Any]) -> tuple[dict[str, str] | None, str]:
    """Who can sign this receipt, and what they sign, or why it cannot be signed."""
    if kind == 'failed':
        return None, 'This transaction failed, so nothing was paid.'
    if kind not in ('sent', 'received'):
        return None, 'Signed receipts are for simple payments: one wallet paying another.'
    if len(story['from']) != 1 or len(story['to']) != 1:
        return None, 'A signed receipt is for one payer and one receiver. This transaction had more.'
    try:
        parts = signed.signable(tx, story['to'][0], story['asset'])
    except signed.SignedError as exc:
        return None, str(exc)
    if parts['from'] != story['from'][0]:  # two ways of reading the same payment disagree, so do not offer it
        return None, 'We could not tell which wallet paid it, so it cannot have a signed receipt.'
    return parts, ''


__all__ = ['NOT_FOUND', 'ReceiptError', 'SolanaError', 'build', 'money_text', 'movements', 'signature_from']
