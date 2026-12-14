"""Which Solana network this copy of WalletSlip reads. It reads mainnet unless SOLANA_NETWORK=devnet is set before it
starts.

Devnet is Solana's public test network. Its money is free and worth nothing, so anyone can try every step, including
paying and signing, without spending anything. One running copy reads one network only, and a Devnet copy says so on
every page, in every statement and in every message it asks a wallet to sign. A mainnet copy refuses Devnet documents.
"""
import os

from chainkit.constants import CLUSTERS

NETWORK = os.environ.get('SOLANA_NETWORK', '').strip().lower() or 'mainnet-beta'
if NETWORK not in CLUSTERS:
    raise SystemExit('SOLANA_NETWORK must be "devnet", or left out for Solana mainnet.')
DEVNET = NETWORK == 'devnet'
NETWORK_ID = 'solana-devnet' if DEVNET else 'solana-mainnet'   # written in every statement
NAME = 'Solana Devnet' if DEVNET else 'Solana mainnet'
SERVER = f'https://api.{NETWORK}.solana.com'
NOT_FOUND = (f'We could not find this transaction on {NAME}. If it is very new, wait a minute and try again. '
             + ('This copy of WalletSlip only reads Devnet, Solana\'s test network.' if DEVNET
                else 'Transactions on devnet or testnet have no receipts.'))
# The line added to everything a wallet signs on Devnet, so it can never pass for real income.
TEST_LINE = ['Network: Solana Devnet. This is test money with no value.'] if DEVNET else []
BANNER = ('<p class="test-money" role="note"><strong>Solana Devnet: test money.</strong> Payments here are free test '
          'coins with no value. Prices are real CoinGecko prices, to show how WalletSlip works.</p>')


def page(html: str) -> str:
    """A page as this network shows it: unchanged on mainnet, and marked as test money on Devnet."""
    if not DEVNET:
        return html
    marked = html.replace('<html lang="en">', '<html lang="en" data-network="devnet">', 1)
    marked = marked.replace('</header>', f'</header>\n{BANNER}', 1)
    if marked.count('data-network="devnet"') != 1 or BANNER not in marked:
        raise RuntimeError('This page could not be marked as test money.')
    return marked
