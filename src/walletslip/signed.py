"""Signed receipts: what a payment was for, approved by the wallets on both sides.

Solana shows that money moved. It does not show what the money was for. A signed receipt adds an invoice number and
what the payment was for, and the wallets on both sides of the payment sign those details. Anyone with the link can
then check that:
- the payment is final on Solana: the receiver got exactly this amount of this token, from this payer
- each signature was made by that wallet's key, over exactly these details

The receiver usually signs first and sends the link to the payer, who countersigns. Either side can start.

Nothing is saved. The details and the signatures travel in the link, after the "#", which browsers never send to a
server. To check them, the page sends them here; they are checked and forgotten.

What the signatures show, and what they do not: that each wallet's key approved these details. Not who owns a wallet,
and not that anything was delivered.

The text that wallets sign is built here, from the details, so the page and the check can never disagree about it.
Anyone can check a signature without WalletSlip: it is an Ed25519 signature, by the wallet's address, of the text's
UTF-8 bytes, written in base58 like every Solana signature.
"""
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any

from solders.pubkey import Pubkey
from solders.signature import Signature

from .assets import BY_MINT, BY_SYMBOL, Asset
from .solana import PAYMENT, REASONS, Payment, Reader, SolanaError, clean_address, payments_in

VERSION = 1
INVOICE_LIMIT = 40
PURPOSE_LIMIT = 120
ROLES = ('to', 'from')  # the receiver and the payer
CLAIM_KEYS = {'version', 'tx', 'from', 'to', 'asset', 'amount', 'invoice', 'purpose'}
RECEIPT_KEYS = {'from', 'invoice', 'purpose', 'signatures'}  # a signed receipt inside a statement's payment
NOT_FOUND = ('We could not find this transaction on Solana mainnet. If it is very new, wait a minute and try again. '
             'Transactions on devnet or testnet have no receipts.')
_NAMES = ['SOL', *(symbol for symbol in BY_SYMBOL if symbol != 'SOL')]
SUPPORTED = f'Signed receipts are for payments in {", ".join(_NAMES[:-1])} and {_NAMES[-1]}.'


class SignedError(Exception):
    """The message is safe to show to people."""


# ------------------------------------------------------------------------------------- small helpers
def short(address: str) -> str:
    return f'{address[:4]}…{address[-4:]}'


def amount_text(asset: Asset, atomic: int) -> str:
    """An amount without an exponent or extra zeros, so the same amount is always the same text."""
    text = format(Decimal(atomic).scaleb(-asset.decimals), 'f')
    return (text.rstrip('0').rstrip('.') if '.' in text else text) or '0'


def _amount_ok(asset: Asset, text: object) -> bool:
    if not isinstance(text, str) or not re.fullmatch(r'(0|[1-9][0-9]{0,25})(\.[0-9]{0,17}[1-9])?', text):
        return False
    try:
        value = Decimal(text)
    except InvalidOperation:  # pragma: no cover - the pattern above already guarantees a number
        return False
    places = -int(value.as_tuple().exponent)
    return value > 0 and places <= asset.decimals


def clean(value: object, limit: int, what: str, *, required: bool = False) -> str:
    """A person's own words, on one line, in one standard form, with no characters that could hide or reorder text."""
    if not isinstance(value, str):
        raise SignedError(f'{what} must be text.')
    text = unicodedata.normalize('NFC', ' '.join(value.split()))
    if required and not text:
        raise SignedError('Say what the payment was for.')
    if len(text) > limit or not text.isprintable():
        raise SignedError(f'{what} can have up to {limit} ordinary characters, on one line.')
    return text


def _is_signature(text: object) -> bool:
    try:
        return isinstance(text, str) and str(Signature.from_string(text)) == text
    except ValueError:
        return False


def symbol_for(asset: object) -> str:
    """One of WalletSlip's assets, named by its symbol or its exact token address."""
    if isinstance(asset, str):
        if asset in BY_SYMBOL:
            return asset
        if asset in BY_MINT:
            return BY_MINT[asset].symbol
    raise SignedError(SUPPORTED)


def message(claim: dict[str, Any]) -> str:
    """The exact text both wallets sign. Wallet apps show it before signing, so it is plain and complete."""
    asset = BY_SYMBOL[claim['asset']]
    lines = ['WalletSlip signed receipt', '',
             f'Transaction: {claim["tx"]}',
             f'From: {claim["from"]}',
             f'To: {claim["to"]}',
             f'Amount: {claim["amount"]} {asset.symbol}',
             f'Token: {asset.mint}' if asset.mint else 'Token: SOL, Solana\'s own coin']
    if claim['invoice']:
        lines.append(f'Invoice: {claim["invoice"]}')
    lines += [f'For: {claim["purpose"]}', '',
              'Signing is free and cannot move money. It shows that this wallet approved these payment details. It '
              'does not prove who owns the wallet, or that anything was delivered.']
    return '\n'.join(lines)


def signature_ok(wallet: str, signature: str, text: str) -> bool:
    try:
        return Signature.from_string(signature).verify(Pubkey.from_string(wallet), text.encode())
    except ValueError:
        return False


# ------------------------------------------------------------------------------------- the payment on Solana
def payment_in(tx: dict[str, Any], to: str, symbol: str) -> Payment:
    """The one payment this transaction made to `to` in this asset, from exactly one other wallet. Raises SignedError,
    with the reason, when there is no such payment."""
    asset = BY_SYMBOL[symbol]
    if (tx.get('meta') or {}).get('err') is not None:
        raise SignedError('This transaction failed, so nothing was paid.')
    found = next((p for p in payments_in(tx, to) if p.symbol == symbol), None)
    if found is None:
        raise SignedError(f'This transaction did not pay {asset.symbol} to {short(to)}.')
    if found.kind != PAYMENT:
        raise SignedError(f'{REASONS[found.kind]} A signed receipt is only for a payment from someone else.')
    if len(found.senders) != 1:
        raise SignedError('This payment came from more than one wallet, or we could not tell which wallet paid it. A '
                          'signed receipt needs one payer.')
    return found


def signable(tx: dict[str, Any], to: str, asset: str) -> dict[str, str]:
    """The parts of a signed receipt that come from Solana: receiver, payer, asset and amount."""
    symbol = symbol_for(asset)
    payment = payment_in(tx, to, symbol)
    return {'to': to, 'from': payment.senders[0], 'asset': symbol,
            'amount': amount_text(BY_SYMBOL[symbol], payment.atomic)}


def claim_for(reader: Reader, signature: str, *, to: str, asset: str, invoice: object,
              purpose: object) -> dict[str, Any]:
    """The details to sign for one payment, read from Solana, and the text that wallets will show."""
    if not _is_signature(signature):
        raise SignedError('That is not a Solana transaction ID.')
    to, symbol = clean_address(to), symbol_for(asset)
    invoice = clean(invoice, INVOICE_LIMIT, 'The invoice number')
    purpose = clean(purpose, PURPOSE_LIMIT, 'What it was for', required=True)
    reader.check_network()
    tx = reader.transaction(signature)
    if tx is None:
        raise SignedError(NOT_FOUND)
    parts = signable(tx, to, symbol)
    claim = {'version': VERSION, 'tx': signature, 'from': parts['from'], 'to': to, 'asset': symbol,
             'amount': parts['amount'], 'invoice': invoice, 'purpose': purpose}
    return {'claim': claim, 'message': message(claim)}


# ------------------------------------------------------------------------------------- checking
def _need(condition: bool) -> None:
    """Not `assert`: Python leaves those out when it runs with -O."""
    if not condition:
        raise ValueError('not a valid signed receipt')


def _parse_claim(claim: object) -> dict[str, Any]:
    if not isinstance(claim, dict) or set(claim) != CLAIM_KEYS:
        raise ValueError('not a claim')
    _need(isinstance(claim['version'], int) and not isinstance(claim['version'], bool))
    if claim['version'] != VERSION:
        raise SignedError('This receipt was signed with a different version of WalletSlip.')
    _need(_is_signature(claim['tx']))
    _need(isinstance(claim['from'], str) and isinstance(claim['to'], str))
    _need(clean_address(claim['from']) == claim['from'] and clean_address(claim['to']) == claim['to'])
    _need(claim['from'] != claim['to'])
    asset = BY_SYMBOL[claim['asset']]
    _need(_amount_ok(asset, claim['amount']))
    _need(clean(claim['invoice'], INVOICE_LIMIT, 'The invoice number') == claim['invoice'])
    _need(clean(claim['purpose'], PURPOSE_LIMIT, 'What it was for', required=True) == claim['purpose'])
    return claim


def _parse_signatures(signatures: object) -> dict[str, str]:
    _need(isinstance(signatures, dict) and set(signatures) <= set(ROLES))
    found = {role: signatures.get(role, '') for role in ROLES}
    _need(all(isinstance(s, str) and (not s or _is_signature(s)) for s in found.values()))
    _need(any(found.values()))
    return found


def parse(document: object) -> tuple[dict[str, Any], dict[str, str]]:
    """Check every field, because a link could come from anyone. Returns (claim, signatures)."""
    wrong = SignedError('This is not a WalletSlip signed receipt, or its link is damaged.')
    if not isinstance(document, dict) or set(document) != {'claim', 'signatures'}:
        raise wrong
    try:
        return _parse_claim(document['claim']), _parse_signatures(document['signatures'])
    except (KeyError, ValueError, TypeError, AttributeError, SolanaError) as exc:
        raise wrong from exc
    except SignedError as exc:
        if 'different version' in str(exc):
            raise
        raise wrong from exc


def _result(name: str, status: str, detail: str) -> dict[str, str]:
    return {'name': name, 'status': status, 'detail': detail}


def _on_solana(reader: Reader, claim: dict[str, Any]) -> dict[str, str]:
    name = 'Payment on Solana'
    try:
        reader.check_network()
        tx = reader.transaction(claim['tx'])
    except SolanaError:
        return _result(name, 'unknown', 'Solana could not be read just now, so the payment was not checked. Please '
                                        'try again later.')
    if tx is None:
        return _result(name, 'fail', 'This transaction was not found on Solana mainnet.')
    try:
        payment = payment_in(tx, claim['to'], claim['asset'])
    except SignedError as exc:
        return _result(name, 'fail', str(exc))
    real = amount_text(BY_SYMBOL[claim['asset']], payment.atomic)
    if real != claim['amount']:
        return _result(name, 'fail', f'The receiver got {real} {claim["asset"]} in this transaction, not '
                                     f'{claim["amount"]}.')
    if payment.senders[0] != claim['from']:
        return _result(name, 'fail', f'This payment came from {short(payment.senders[0])}, not from '
                                     f'{short(claim["from"])}.')
    return _result(name, 'pass', f'Final on Solana: {short(claim["to"])} received exactly {claim["amount"]} '
                                 f'{claim["asset"]} from {short(claim["from"])}.')


def check(reader: Reader, document: object) -> dict[str, Any]:
    """Check a signed receipt. `overall` is "both" (both sides signed), "one" (one side has, the other has not yet),
    "problem" (a check failed) or "incomplete" (Solana could not be read)."""
    claim, signatures = parse(document)
    text = message(claim)
    checks = [_on_solana(reader, claim)]
    signed = []
    for role, who in (('to', 'receiver'), ('from', 'payer')):
        name = f'Signed by the {who}'
        if not signatures[role]:
            checks.append(_result(name, 'missing', f'The {who} has not signed these details yet.'))
        elif signature_ok(claim[role], signatures[role], text):
            signed.append(role)
            checks.append(_result(name, 'pass', f'The {who}\'s wallet, {short(claim[role])}, signed exactly these '
                                                'details.'))
        else:
            checks.append(_result(name, 'fail', 'This signature does not match. The details were changed after they '
                                                f'were signed, or a wallet other than the {who}\'s signed them.'))
    statuses = [c['status'] for c in checks]
    overall = ('problem' if 'fail' in statuses else 'incomplete' if 'unknown' in statuses
               else 'both' if len(signed) == 2 else 'one')
    return {'overall': overall, 'checks': checks, 'claim': claim, 'signatures': signatures, 'signed': signed,
            'message': text}


# ------------------------------------------------------------------------------------- in an income statement
def for_statement(wallet: str, payment: Payment, receipt: object) -> dict[str, Any]:
    """A signed receipt that a statement's owner attached to one of its payments, checked and in the form the statement
    keeps. The payment's details come from Solana, never from the browser."""
    wrong = SignedError('One of the signed receipts does not match its payment. Remove it, or check its link on the '
                        'Receipt page.')
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT_KEYS:
        raise wrong
    claim = claim_in_statement(wallet, payment.signature, payment.symbol,
                               amount_text(BY_SYMBOL[payment.symbol], payment.atomic), receipt)
    try:
        claim, signatures = parse({'claim': claim, 'signatures': receipt['signatures']})
    except SignedError as exc:
        raise wrong from exc
    if payment.kind != PAYMENT or payment.senders != (claim['from'],):
        raise wrong
    text = message(claim)
    if not all(signature_ok(claim[role], s, text) for role, s in signatures.items() if s):
        raise wrong
    return {'from': claim['from'], 'invoice': claim['invoice'], 'purpose': claim['purpose'],
            'signatures': signatures}


def claim_in_statement(wallet: str, tx: str, symbol: str, amount: str, receipt: dict[str, Any]) -> dict[str, Any]:
    return {'version': VERSION, 'tx': tx, 'from': receipt.get('from'), 'to': wallet, 'asset': symbol,
            'amount': amount, 'invoice': receipt.get('invoice'), 'purpose': receipt.get('purpose')}


def statement_receipt_ok(wallet: str, row: dict[str, Any]) -> bool:
    """Whether a statement payment's signed receipt is well formed, from one of its senders, and every signature in it
    matches. The payment itself is checked against Solana with the rest of the statement."""
    receipt = row.get('receipt')
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT_KEYS:
        return False
    try:
        claim, signatures = parse({'claim': claim_in_statement(wallet, row['signature'], row['asset'], row['amount'],
                                                               receipt),
                                   'signatures': receipt['signatures']})
    except SignedError:
        return False
    if row.get('senders') != [claim['from']]:
        return False
    text = message(claim)
    return all(signature_ok(claim[role], s, text) for role, s in signatures.items() if s)


__all__ = ['INVOICE_LIMIT', 'PURPOSE_LIMIT', 'SignedError', 'check', 'claim_for', 'for_statement', 'message',
           'parse', 'payment_in', 'signable', 'statement_receipt_ok']
