"""Build an income statement, and check one that someone else made.

The server reads each chosen payment from Solana again and prices it, so a browser cannot change an amount. The wallet
can then sign the statement's SHA-256 fingerprint. Checking repeats all of that independently. The result is "verified"
only if every check was completed and passed.

A payment can carry a signed receipt (see signed.py): what it was for, signed by the receiver, the payer or both. Its
signatures are checked when the statement is made and again whenever it is checked. Statements made before receipts
existed are version 1, and are checked exactly as before.
"""
import base64
import binascii
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from solders.pubkey import Pubkey
from solders.signature import Signature

from . import signed
from .assets import BY_SYMBOL, CURRENCIES, Asset
from .fx import Valuer
from .network import DEVNET, NETWORK_ID, TEST_LINE
from .prices import MAX_GAP, PricePoint, PriceUnavailable
from .solana import PAYMENT, REASONS, Payment, Reader, SolanaError, clean_address

FORMAT = 'walletslip-statement'
VERSION = 2
VERSIONS = (1, 2)  # version 2 added signed receipts to payments
MAX_PAYMENTS = 200
MAX_DAYS = 366
CENT = Decimal('0.01')
PRICE_TOLERANCE = Decimal('0.01')  # CoinGecko can correct old prices slightly, so up to 1% difference is accepted
SOURCE = 'CoinGecko'
KES_SOURCE = 'CoinGecko and the Central Bank of Kenya'
PAYMENT_KEYS = {'signature', 'asset', 'mint', 'amount', 'received_at', 'senders', 'label', 'price', 'price_at',
                'value'}
KES_KEYS = {'usd_price', 'rate', 'rate_day'}  # how a KES price was worked out
PAYLOAD_KEYS = {'format', 'version', 'network', 'wallet', 'name', 'currency', 'period', 'price_source', 'payments',
                'totals', 'created_at'}


class StatementError(Exception):
    """The message is safe to show to people."""


# ------------------------------------------------------------------------------------- small helpers
def iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def from_iso(text: str) -> int:
    parsed = datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC)
    if iso(int(parsed.timestamp())) != text:
        raise ValueError('not in the standard form')
    return int(parsed.timestamp())


def plain(number: Decimal) -> str:
    """A decimal without an exponent or extra zeros, so the same number always gives the same fingerprint."""
    text = format(number, 'f')
    return (text.rstrip('0').rstrip('.') if '.' in text else text) or '0'


def money(number: Decimal) -> Decimal:
    return number.quantize(CENT, rounding=ROUND_HALF_UP)


def number(text: object) -> Decimal:
    if not isinstance(text, str) or len(text) > 60 or not re.fullmatch(r'[0-9]+(\.[0-9]+)?', text):
        raise ValueError('not a plain number')
    try:
        return Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - the pattern above already guarantees a number
        raise ValueError('not a plain number') from exc


def clean_text(value: object, limit: int) -> str:
    """A person's own words, on one line, with no control or invisible characters that could hide or reorder text."""
    if not isinstance(value, str):
        raise StatementError('Names and labels must be text.')
    text = ' '.join(value.split())
    if len(text) > limit or not text.isprintable():
        raise StatementError(f'Names and labels can have up to {limit} ordinary characters.')
    return text


def period(first: str, last: str, today: date | None = None) -> tuple[int, int]:
    """Whole UTC days, both included, as [start, end) Unix times."""
    today = today or datetime.now(UTC).date()
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last)
    except (TypeError, ValueError) as exc:
        raise StatementError('Choose a start date and an end date.') from exc
    if start.isoformat() != first or end.isoformat() != last or start.year < 2020:
        raise StatementError('Choose a start date and an end date.')
    if end < start:
        raise StatementError('The end date is before the start date.')
    if end > today:
        raise StatementError('The end date is in the future.')
    if (end - start).days >= MAX_DAYS:
        raise StatementError(f'A statement can cover up to {MAX_DAYS} days.')
    midnight = datetime.min.time()
    return (int(datetime.combine(start, midnight, UTC).timestamp()),
            int(datetime.combine(end + timedelta(days=1), midnight, UTC).timestamp()))


def value_of(asset: Asset, atomic: int, point: PricePoint) -> Decimal:
    return money(asset.amount(atomic) * point.price)


def peg_note(asset: Asset, currency: str, price: Decimal) -> str:
    """Point out when a stablecoin was worth at least 1% more or less than it should be."""
    if asset.peg != currency or abs(price - 1) < PRICE_TOLERANCE:
        return ''
    return f'{asset.symbol} was worth {price.quantize(Decimal("0.0001"))} {currency.upper()} then, not 1.'


def source_for(currency: str) -> str:
    return KES_SOURCE if currency == 'kes' else SOURCE


def note_for(asset: Asset, currency: str, point: PricePoint) -> str:
    """In KES, a US dollar stablecoin is compared with the US dollar."""
    if point.usd_price is not None:
        return peg_note(asset, 'usd', point.usd_price)
    return peg_note(asset, currency, point.price)


def totals(payments: Iterable[dict[str, Any]]) -> dict[str, Any]:
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    values: dict[str, Decimal] = defaultdict(Decimal)
    months: dict[str, Decimal] = defaultdict(Decimal)
    count, total = 0, Decimal(0)
    for row in payments:
        value = number(row['value'])
        count, total = count + 1, total + value
        amounts[row['asset']] += number(row['amount'])
        values[row['asset']] += value
        months[row['received_at'][:7]] += value
    return {'count': count, 'value': str(money(total)),
            'by_asset': [{'asset': a, 'amount': plain(amounts[a]), 'value': str(money(values[a]))}
                         for a in sorted(amounts)],
            'by_month': [{'month': m, 'value': str(money(months[m]))} for m in sorted(months)]}


# ------------------------------------------------------------------------------------- fingerprint and signature
def canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(payload)).hexdigest()


def message(payload: dict[str, Any]) -> str:
    """What the wallet shows the person before they sign. It cannot be mistaken for a transaction."""
    return '\n'.join([
        'WalletSlip income statement', *TEST_LINE, '',
        f'Wallet: {payload["wallet"]}',
        f'Period: {payload["period"]["from"]} to {payload["period"]["to"]} (UTC)',
        f'Total: {payload["totals"]["value"]} {payload["currency"].upper()} '
        f'from {payload["totals"]["count"]} payments', '',
        'Signing is free and cannot move money. It shows that this wallet approved this statement.', '',
        f'Fingerprint (SHA-256): {fingerprint(payload)}'])


def signature_ok(payload: dict[str, Any], signature: str) -> bool:
    try:
        raw = base64.b64decode(signature, validate=True)
        return len(raw) == 64 and Signature.from_bytes(raw).verify(
            Pubkey.from_string(payload['wallet']), message(payload).encode())
    except (binascii.Error, ValueError, TypeError):
        return False


# ------------------------------------------------------------------------------------- building
def build(reader: Reader, prices: Valuer, *, wallet: str, first: str, last: str, currency: str,
          selected: list[dict[str, Any]], name: str = '', today: date | None = None,
          now: datetime | None = None) -> dict[str, Any]:
    """`selected` is [{'id': '<signature>:<symbol>', 'label': '...'}]. Amounts, times and prices are never taken from
    the browser."""
    wallet, name = clean_address(wallet), clean_text(name, 80)
    start, end = period(first, last, today)
    if currency not in CURRENCIES:
        raise StatementError('Choose a currency from the list.')
    if not selected:
        raise StatementError('Choose at least one payment.')
    if len(selected) > MAX_PAYMENTS:
        raise StatementError(f'A statement can have up to {MAX_PAYMENTS} payments. Choose a shorter period.')
    reader.check_network()
    found: dict[str, tuple[Payment, str, dict[str, Any] | None]] = {}
    for item in selected:
        signature, _, symbol = str(item.get('id', '')).partition(':')
        key = f'{signature}:{symbol}'
        if symbol not in BY_SYMBOL or not _is_signature(signature) or key in found:
            raise StatementError('One of the payments is listed twice or is not valid.')
        payment = reader.payment(wallet, signature, symbol, patient=True)
        if payment is None or not start <= payment.received_at < end:
            raise StatementError('One of the payments could not be found for this wallet and period.')
        receipt = item.get('receipt')
        found[key] = (payment, clean_text(item.get('label', ''), 80),
                      None if receipt is None else signed.for_statement(wallet, payment, receipt))
    rows = []
    for payment, label, receipt in sorted(found.values(), key=lambda x: (x[0].received_at, x[0].id)):
        asset = BY_SYMBOL[payment.symbol]
        point = prices.price_at(asset.coin_id, currency, payment.received_at)
        rows.append({'signature': payment.signature, 'asset': asset.symbol, 'mint': asset.mint,
                     'amount': plain(asset.amount(payment.atomic)), 'received_at': iso(payment.received_at),
                     'senders': list(payment.senders), 'label': label, 'price': plain(point.price),
                     'price_at': iso(point.at), 'value': str(value_of(asset, payment.atomic, point))})
        if point.usd_price is not None and point.rate is not None:
            rows[-1].update(usd_price=plain(point.usd_price), rate=plain(point.rate), rate_day=point.rate_day)
        if receipt is not None:
            rows[-1]['receipt'] = receipt
    payload = {'format': FORMAT, 'version': VERSION, 'network': NETWORK_ID, 'wallet': wallet, 'name': name,
               'currency': currency, 'period': {'from': first, 'to': last}, 'price_source': source_for(currency),
               'payments': rows, 'totals': totals(rows),
               'created_at': (now or datetime.now(UTC)).strftime('%Y-%m-%dT%H:%M:%SZ')}
    return {'payload': payload, 'fingerprint': fingerprint(payload), 'message': message(payload)}


def _is_signature(text: str) -> bool:
    try:
        return str(Signature.from_string(text)) == text
    except (ValueError, TypeError):
        return False


# ------------------------------------------------------------------------------------- checking
def _need(condition: bool) -> None:
    """Not `assert`: Python leaves those out when it runs with -O."""
    if not condition:
        raise ValueError('not a valid statement')


def parse_document(document: object) -> tuple[dict[str, Any], str]:
    """Check every field, because the file could come from anyone. Returns (payload, signature)."""
    wrong = StatementError('This is not a WalletSlip statement, or the file is damaged.')
    if not isinstance(document, dict) or set(document) - {'payload', 'signature', 'fingerprint', 'message'}:
        raise wrong
    payload, signature = document.get('payload'), document.get('signature', '')
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_KEYS or not isinstance(signature, str):
        raise wrong
    if payload['format'] != FORMAT or payload['version'] not in VERSIONS or isinstance(payload['version'], bool):
        raise StatementError('This statement was made with a different version of WalletSlip.')
    if payload['network'] == 'solana-devnet' and not DEVNET:
        raise StatementError('This statement is for Solana Devnet, where coins are free test money. It does not show '
                             'real income.')
    try:
        _need(payload['network'] == NETWORK_ID and isinstance(payload['currency'], str))
        _need(payload['price_source'] == source_for(payload['currency']))
        kes = payload['currency'] == 'kes'
        _need(clean_address(payload['wallet']) == payload['wallet'])
        _need(clean_text(payload['name'], 80) == payload['name'] and payload['currency'] in CURRENCIES)
        _need(set(payload['period']) == {'from', 'to'})
        start, end = period(payload['period']['from'], payload['period']['to'])
        from_iso(payload['created_at'])
        rows = payload['payments']
        _need(isinstance(rows, list) and 0 < len(rows) <= MAX_PAYMENTS)
        seen = set()
        for row in rows:
            keys = PAYMENT_KEYS | (KES_KEYS if kes else set())
            _need(isinstance(row, dict) and (set(row) == keys or (payload['version'] >= 2 and set(row) == keys | {
                'receipt'})))
            _need('receipt' not in row or (isinstance(row['receipt'], dict)
                                           and set(row['receipt']) == signed.RECEIPT_KEYS))
            _need(_is_signature(row['signature']))
            asset = BY_SYMBOL[row['asset']]
            _need(row['mint'] == asset.mint and clean_text(row['label'], 80) == row['label'])
            _need(isinstance(row['senders'], list) and len(row['senders']) <= 64)
            _need(all(clean_address(s) == s for s in row['senders']))
            _need(start <= from_iso(row['received_at']) < end)
            from_iso(row['price_at'])
            if kes:
                _need(date.fromisoformat(row['rate_day']).isoformat() == row['rate_day'])
            for field in ('amount', 'price', 'value', *(('usd_price', 'rate') if kes else ())):
                _need(number(row[field]) >= 0)
            key = row['signature'], row['asset']
            _need(key not in seen)
            seen.add(key)
    except (KeyError, ValueError, TypeError, AttributeError, SolanaError, StatementError) as exc:
        raise wrong from exc
    return payload, signature


def receipts_text(rows: list[dict[str, Any]]) -> str:
    both = sum(1 for row in rows if all(row['receipt']['signatures'].values()))
    one = len(rows) - both
    count = f'{len(rows)} {"payment has a signed receipt" if len(rows) == 1 else "payments have signed receipts"}'
    sides = ' and '.join(part for part in (both and f'{both} signed by both sides', one and f'{one} by one side so far')
                         if part)
    return f'{count}, {sides}. Every signature matches, and each receipt names the payment\'s sender as its payer.'


def _result(name: str, status: str, detail: str) -> dict[str, str]:
    return {'name': name, 'status': status, 'detail': detail}


def verify(reader: Reader, prices: Valuer, document: object) -> dict[str, Any]:
    """Repeat every step. `overall` is verified, problem or incomplete (something could not be checked)."""
    payload, signature = parse_document(document)
    rows, checks = payload['payments'], []

    if not signature:
        checks.append(_result('Wallet approval', 'unknown', 'This statement is not signed, so anyone could have '
                                                            'made it.'))
    elif signature_ok(payload, signature):
        checks.append(_result('Wallet approval', 'pass', 'The wallet that received these payments signed this exact '
                                                         'statement.'))
    else:
        checks.append(_result('Wallet approval', 'fail', 'The signature does not match. The statement was changed '
                                                         'after it was signed, or signed by another wallet.'))

    missing, changed, unread, unusual = [], [], 0, 0
    try:
        reader.check_network()
        online = True
    except SolanaError:
        online = False
    for row in rows:
        asset = BY_SYMBOL[row['asset']]
        try:
            if not online:
                raise SolanaError('offline')
            # One missing payment already fails the check, so only wait for the first few.
            real = reader.payment(payload['wallet'], row['signature'], row['asset'], patient=len(missing) < 3)
        except SolanaError:
            unread += 1
            continue
        if real is None:
            missing.append(row['signature'])
            continue
        if (plain(asset.amount(real.atomic)), iso(real.received_at), list(real.senders)) != \
                (row['amount'], row['received_at'], row['senders']):
            changed.append(row['signature'])
        if real.kind != PAYMENT:
            unusual += 1
    if missing or changed:
        checks.append(_result('Payments on Solana', 'fail', f'{len(missing)} not found and {len(changed)} with a '
                                                            'different amount, time or sender.'))
    elif unread:
        checks.append(_result('Payments on Solana', 'unknown', f'{unread} of {len(rows)} payments could not be read '
                                                               'from Solana now. Please try again later.'))
    else:
        checks.append(_result('Payments on Solana', 'pass', f'All {len(rows)} payments are final on Solana, with the '
                                                            'same amounts, times and senders.'))
    if unusual:
        checks.append(_result('Kind of payment', 'fail', f'{unusual} look like swaps, or like transactions the '
                                                         'wallet signed itself, rather than payments from others.'))
    elif unread or missing:
        checks.append(_result('Kind of payment', 'unknown', 'Not every payment could be checked.'))
    else:
        checks.append(_result('Kind of payment', 'pass', 'None look like swaps, or like transactions the wallet '
                                                         'signed itself.'))

    off, unpriced = 0, 0
    for row in rows:
        when, at = from_iso(row['received_at']), from_iso(row['price_at'])
        price, kes = number(row['price']), payload['currency'] == 'kes'
        if abs(at - when) > MAX_GAP or money(number(row['amount']) * price) != number(row['value']):
            off += 1
            continue
        if kes and price != number(row['usd_price']) * number(row['rate']):
            off += 1
            continue
        try:
            real = prices.price_at(BY_SYMBOL[row['asset']].coin_id, payload['currency'], when)
        except PriceUnavailable:
            unpriced += 1
            continue
        # In KES, check the dollar price and the rate too. Otherwise, one mistake could hide another.
        pairs = [(price, real.price)]
        if kes:
            pairs += [(number(row['usd_price']), real.usd_price), (number(row['rate']), real.rate)]
        if any(abs(found - claimed) > found * PRICE_TOLERANCE for claimed, found in pairs) \
                or (kes and row['rate_day'] != real.rate_day):
            off += 1
    source = ('CoinGecko\'s price and the Central Bank of Kenya rate' if payload['currency'] == 'kes'
              else 'CoinGecko\'s price at the time')
    if off:
        checks.append(_result('Values', 'fail', f'{off} of {len(rows)} values do not match {source}, or were '
                                                'worked out wrongly.'))
    elif unpriced:
        checks.append(_result('Values', 'unknown', f'{unpriced} of {len(rows)} prices or rates could not be checked '
                                                   'now.'))
    else:
        checks.append(_result('Values', 'pass', f'All {len(rows)} values match {source}, within 1%.'))

    receipts = [row for row in rows if 'receipt' in row]
    if receipts:
        bad = sum(1 for row in receipts if not signed.statement_receipt_ok(payload['wallet'], row))
        if bad:
            checks.append(_result('Signed receipts', 'fail', f'{bad} of {len(receipts)} signed receipts do not match '
                                                             'their payments, or a signature does not match.'))
        else:
            checks.append(_result('Signed receipts', 'pass', receipts_text(receipts)))

    if payload['totals'] == totals(rows):
        checks.append(_result('Totals', 'pass', 'The totals add up.'))
    else:
        checks.append(_result('Totals', 'fail', 'The totals do not match the payments.'))

    statuses = {check['status'] for check in checks}
    overall = 'problem' if 'fail' in statuses else 'incomplete' if 'unknown' in statuses else 'verified'
    senders: dict[tuple[str, ...], list[Decimal]] = defaultdict(list)
    for row in rows:
        senders[tuple(row['senders'])].append(number(row['value']))
    by_sender = sorted(({'senders': list(who), 'count': len(values), 'value': str(money(sum(values, Decimal(0))))}
                        for who, values in senders.items()), key=lambda x: (-Decimal(x['value']), x['senders']))
    return {'overall': overall, 'checks': checks, 'payload': payload, 'fingerprint': fingerprint(payload),
            'by_sender': by_sender}


__all__ = ['PAYMENT', 'REASONS', 'StatementError', 'build', 'fingerprint', 'message', 'note_for', 'parse_document',
           'peg_note', 'period', 'plain', 'signature_ok', 'totals', 'value_of', 'verify']
