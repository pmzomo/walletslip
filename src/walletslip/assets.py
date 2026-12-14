"""The only assets that count as income, matched by exact token address.

Anyone can create a token called "USDC", so names and symbols are never trusted. On 1 December 2026, the four stablecoin
addresses other than EURC were checked on Solana (token program and decimals), and all five were checked against
CoinGecko. tests/test_live.py checks every token again on both.
"""
from dataclasses import dataclass
from decimal import Decimal

from chainkit.constants import CLUSTERS, TOKEN_2022_PROGRAM, TOKEN_PROGRAM

from .network import DEVNET, NETWORK


@dataclass(frozen=True)
class Asset:
    symbol: str
    name: str
    coin_id: str   # CoinGecko's id
    decimals: int
    mint: str      # empty for SOL
    program: str   # empty for SOL
    peg: str = ''  # the currency a stablecoin aims to match. Never used to price a payment, only to point out a gap

    def amount(self, atomic: int) -> Decimal:
        return Decimal(atomic).scaleb(-self.decimals)


SOL = Asset('SOL', 'Solana', 'solana', 9, '', '')
ASSETS = (
    Asset('USDC', 'USD Coin', 'usd-coin', 6, CLUSTERS[NETWORK]['usdc_mint'], TOKEN_PROGRAM, 'usd'),
    Asset('USDT', 'Tether', 'tether', 6, 'Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB', TOKEN_PROGRAM, 'usd'),
    Asset('PYUSD', 'PayPal USD', 'paypal-usd', 6, '2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo',
          TOKEN_2022_PROGRAM, 'usd'),
    Asset('USDG', 'Global Dollar', 'global-dollar', 6, '2u1tszSeqZ3qBWF3uNGPFc8TzMk2tdiwknnRMWGWjGWH',
          TOKEN_2022_PROGRAM, 'usd'),
    Asset('EURC', 'Euro Coin', 'euro-coin', 6, 'HzwqbKZw8HxMN6bF2yFZNrht3c2iXXzpKcFu7uBEDKtr', TOKEN_PROGRAM, 'eur'),
    SOL,
)
if DEVNET:  # the other addresses are mainnet's. Circle's test USDC and test SOL are all a trial run needs
    ASSETS = tuple(asset for asset in ASSETS if asset.symbol in {'USDC', 'SOL'})
BY_SYMBOL = {asset.symbol: asset for asset in ASSETS}
BY_MINT = {asset.mint: asset for asset in ASSETS if asset.mint}

# Payments can be valued in these. CoinGecko has price history for all except KES, which also uses daily rates from
# the Central Bank of Kenya (see fx.py).
CURRENCIES = {
    'usd': 'US dollar', 'eur': 'Euro', 'gbp': 'British pound', 'ngn': 'Nigerian naira', 'zar': 'South African rand',
    'inr': 'Indian rupee', 'php': 'Philippine peso', 'brl': 'Brazilian real', 'cad': 'Canadian dollar',
    'aud': 'Australian dollar', 'kes': 'Kenyan shilling',
}
# Payments worth less than this are often spam, so they are never selected automatically. Each is roughly 0.10 US
# dollars. It does not need to be exact, because people can still choose these payments.
DUST = {'usd': Decimal('0.10'), 'eur': Decimal('0.10'), 'gbp': Decimal('0.10'), 'ngn': Decimal(150),
        'zar': Decimal(2), 'inr': Decimal(9), 'php': Decimal(6), 'brl': Decimal('0.50'), 'cad': Decimal('0.15'),
        'aud': Decimal('0.15'), 'kes': Decimal(13)}
# We only have today's rate for these. They are shown for reference and never used to value a payment.
TODAY_ONLY = {'ugx': 'Ugandan shilling', 'ghs': 'Ghanaian cedi', 'etb': 'Ethiopian birr',
              'xof': 'West African CFA franc'}
