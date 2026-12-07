// Connect to a Solana wallet app to read its address or sign a text message. WalletSlip never asks a wallet to sign or
// send a transaction.

function installed() {
  const found = [window.phantom?.solana, window.solflare, window.backpack?.solana ?? window.backpack, window.solana];
  return [...new Set(found)].filter((wallet) => typeof wallet?.connect === 'function');
}

export const hasWallet = () => installed().length > 0;

// Official "browse" links that open this page inside a wallet app's own browser, where WalletSlip can ask it to sign.
// See docs.phantom.com/phantom-deeplinks/other-methods/browse and docs.solflare.com (deeplinks, browse).
export function walletAppLinks(href, origin) {
  const page = encodeURIComponent(href);
  const ref = encodeURIComponent(origin);
  return [['Phantom', `https://phantom.app/ul/browse/${page}?ref=${ref}`],
    ['Solflare', `https://solflare.com/ul/v1/browse/${page}?ref=${ref}`]];
}

const cancelled = (error) => error?.code === 4001 || /reject|cancel|denied|closed/i.test(error?.message || '');

export async function connectWallet(wanted) {
  const wallets = installed();
  if (!wallets.length) {
    throw new Error('No wallet app was found in this browser. Paste your address instead, or open this page in the '
      + 'browser inside Phantom, Solflare or Backpack.');
  }
  // If the statement's wallet is already connected in one of the apps, use that app.
  const wallet = wallets.find((w) => wanted && w.publicKey?.toString() === wanted) ?? wallets[0];
  try {
    const answer = await wallet.connect();
    const key = answer?.publicKey ?? wallet.publicKey;
    if (!key) throw new Error('no address');
    return { wallet, address: key.toString() };
  } catch (error) {
    throw new Error(cancelled(error) ? 'You cancelled the wallet request. Nothing was shared.'
      : 'Your wallet app could not connect. Unlock it and try again.');
  }
}

export async function signMessage(address, text) {
  const { wallet, address: current } = await connectWallet(address);
  if (current !== address) {
    throw new Error(`This statement is for ${address.slice(0, 4)}…${address.slice(-4)}, but your wallet app is using `
      + `${current.slice(0, 4)}…${current.slice(-4)}. Switch to the right account and try again.`);
  }
  return btoa(String.fromCharCode(...await signBytes(wallet, text,
    'You did not sign. Your statement is still here, but it is not signed.')));
}

async function signBytes(wallet, text, refused) {
  if (typeof wallet.signMessage !== 'function') throw new Error('This wallet app cannot sign messages.');
  let bytes;
  try {
    const answer = await wallet.signMessage(new TextEncoder().encode(text), 'utf8');
    bytes = new Uint8Array(answer?.signature ?? answer);
  } catch (error) {
    throw new Error(cancelled(error) ? refused
      : 'Your wallet app could not sign the message. Some hardware wallets do not support this.');
  }
  if (bytes.length !== 64) throw new Error('Your wallet app could not sign the message. Please try again.');
  return bytes;
}

// Solana writes signatures and addresses in base58.
const ALPHABET = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz';
export function base58(bytes) {
  let number = 0n;
  for (const byte of bytes) number = number * 256n + BigInt(byte);
  let text = '';
  while (number > 0n) {
    text = ALPHABET[Number(number % 58n)] + text;
    number /= 58n;
  }
  for (const byte of bytes) {
    if (byte !== 0) break;
    text = `1${text}`;
  }
  return text;
}

// Sign a receipt as one side of a payment. `sides` maps each wallet that may sign to its role, such as the receiver.
// Returns { address, signature } with the signature in base58.
export async function signAs(sides, text) {
  const wanted = Object.keys(sides);
  const { wallet, address } = await connectWallet(wanted.find((w) => w));
  if (!(address in sides)) {
    throw new Error(`Your wallet app is using ${address.slice(0, 4)}…${address.slice(-4)}, which is not part of this `
      + `payment. Switch to ${wanted.map((w) => `the ${sides[w]}'s account (${w.slice(0, 4)}…${w.slice(-4)})`)
        .join(' or ')} and try again.`);
  }
  const bytes = await signBytes(wallet, text, 'You did not sign. Nothing was changed.');
  return { address, signature: base58(bytes) };
}
