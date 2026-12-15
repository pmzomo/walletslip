"""Which Solana network this copy of WalletSlip reads. It reads mainnet unless SOLANA_NETWORK=devnet is set before it
starts.

Devnet is Solana's public test network. Its money is free and worth nothing, so anyone can try every step, including
paying and signing, without spending anything. One running copy reads one network only, and a Devnet copy says so on
every page, in every statement and in every message it asks a wallet to sign. A mainnet copy refuses Devnet documents.
"""
import html
import os
import re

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
# A copy can be served from a folder of a shared address, such as /devnet: every link and request on its pages then
# starts with that folder. WALLETSLIP_SWITCH names both copies' main pages ("/,/devnet/") to show a switch between them.
BASE = os.environ.get('WALLETSLIP_BASE', '').strip().rstrip('/')
if not re.fullmatch(r'(/[a-z0-9-]+)?', BASE):
    raise SystemExit('WALLETSLIP_BASE must be a folder such as /devnet, or left out.')
SWITCH = [part.strip() for part in os.environ.get('WALLETSLIP_SWITCH', '').split(',') if part.strip()]
if SWITCH and (len(SWITCH) != 2 or not all(re.fullmatch(r'/([a-z0-9-]+/)?', part) for part in SWITCH)):
    raise SystemExit('WALLETSLIP_SWITCH must name the mainnet and Devnet main pages, such as "/,/devnet/".')

BANNER = ('<p class="test-money" role="note"><strong>Solana Devnet: test money.</strong> Payments here are free test '
          'coins with no value. Prices are real CoinGecko prices, to show how WalletSlip works.</p>')


def switch() -> str:
    """The header's switch between the two copies, with this one marked as current."""
    mainnet, devnet = (html.escape(part, quote=True) for part in SWITCH)
    here = ' aria-current="true"'
    return (f'<div class="net" role="group" aria-label="Network"><a href="{mainnet}" data-choose="mainnet"'
            f'{"" if DEVNET else here}>Mainnet</a><a href="{devnet}" data-choose="devnet"{here if DEVNET else ""}>'
            'Devnet <span>test money</span></a></div>')


def page(text: str) -> str:
    """A page as this copy shows it: from its folder, with the network switch when there is one, and marked as test
    money on Devnet. Unchanged on a mainnet copy at the top of its address with no switch."""
    marked = text
    if BASE:
        marked = marked.replace('href="/', f'href="{BASE}/').replace('src="/', f'src="{BASE}/')
    extra = (f' data-base="{BASE}"' if BASE else '') + (' data-network="devnet"' if DEVNET else '')
    if SWITCH:
        extra += f' data-devnet-home="{html.escape(SWITCH[1], quote=True)}"'
        marked = marked.replace('</nav>', f'</nav>{switch()}', 1)
        script = f'  <script type="module" src="{BASE}/static/choose.js"></script>\n'
        marked = marked.replace('</head>', f'{script}</head>', 1)
        if marked.count('class="net"') != 1 or 'static/choose.js' not in marked:
            raise RuntimeError('This page could not show the network switch.')
    if extra:
        marked = marked.replace('<html lang="en">', f'<html lang="en"{extra}>', 1)
        if f'<html lang="en"{extra}>' not in marked:
            raise RuntimeError('This page could not be marked with its network.')
    if DEVNET:
        marked = marked.replace('</header>', f'</header>\n{BANNER}', 1)
        if marked.count('data-network="devnet"') != 1 or BANNER not in marked:
            raise RuntimeError('This page could not be marked as test money.')
    return marked
