// Connect to a Solana wallet app to read its address or sign a text message. WalletSlip never asks a wallet to sign or
// send a transaction.
import { h } from './common.js';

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

const onPhone = () => /Android|iPhone|iPad|iPod/i.test(globalThis.navigator?.userAgent || '');
const onDevnet = () => globalThis.document?.documentElement?.dataset?.network === 'devnet';
const SITES = [['Phantom', 'https://phantom.com'], ['Solflare', 'https://solflare.com'], ['Backpack', 'https://backpack.app']];
const list = (links) => links.flatMap(([name, href], i) => [i ? (i === links.length - 1 ? ' or ' : ', ') : '',
  h('a', { href, target: '_blank', rel: 'noopener' }, name)]);

// A popup for a wallet action in a browser with no wallet app: which apps work, and how to carry on without one.
export function explainNoWallet() {
  if (!globalThis.document?.body || document.querySelector('dialog.no-wallet')) return;
  const dialog = h('dialog', { class: 'choose no-wallet', 'aria-labelledby': 'no-wallet-title' },
    h('h2', { id: 'no-wallet-title' }, 'No wallet app found'),
    h('p', {}, 'Signing needs a Solana wallet app in this browser. Signing is free and cannot move your money.'),
    onPhone()
      ? h('p', {}, 'On a phone, open this page inside your wallet app: ',
        ...list(walletAppLinks(location.href, location.origin)), '.')
      : h('p', {}, 'Install ', ...list(SITES), ' in this browser, then reload this page.'),
    onDevnet() ? h('p', { class: 'hint' }, 'For test money, turn on your wallet app\'s test network. In Phantom: Settings, '
      + 'Developer Settings, Testnet Mode, then Solana Devnet.') : null,
    h('p', { class: 'hint' }, 'Without a wallet app you can still paste your address, look up payments and make '
      + 'receipts. Only signing needs one.'),
    h('div', { class: 'buttons' }, h('button', { type: 'button', class: 'button', onclick: () => dialog.close() }, 'OK')));
  dialog.addEventListener('close', () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

// While a wallet app is asked to connect or sign, a note at the bottom of the screen says where to look.
async function waitingFor(what, ask) {
  const note = globalThis.document?.body ? h('div', { class: 'wallet-wait', role: 'status' },
    h('strong', {}, `Waiting for your wallet app to ${what}.`), ' Approve the request there. No window? Click the '
      + 'wallet\'s icon in your browser\'s toolbar, and unlock it if it asks.') : null;
  if (note) document.body.append(note);
  try {
    return await ask();
  } finally {
    note?.remove();
  }
}

const cancelled = (error) => error?.code === 4001 || /reject|cancel|denied|closed/i.test(error?.message || '');

export async function connectWallet(wanted) {
  const wallets = installed();
  if (!wallets.length) {
    explainNoWallet();
    throw new Error('No wallet app was found in this browser. Paste your address instead, or open this page in the '
      + 'browser inside Phantom, Solflare or Backpack.');
  }
  // If the statement's wallet is already connected in one of the apps, use that app.
  const wallet = wallets.find((w) => wanted && w.publicKey?.toString() === wanted) ?? wallets[0];
  try {
    const answer = await waitingFor('connect', () => wallet.connect());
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
    const answer = await waitingFor('sign', () => wallet.signMessage(new TextEncoder().encode(text), 'utf8'));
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
