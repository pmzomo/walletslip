// Where there is both a mainnet copy and a Devnet copy, the mainnet main page asks once per visit which one to use.
// The choice is kept for this browser tab only (sessionStorage), and the switch in the header changes it at any time.
// Shared receipt and check links never ask: they already belong to one network.
import { h } from './common.js';

const KEY = 'walletslip-network';
const root = document.documentElement;

function remember(choice) {
  try {
    sessionStorage.setItem(KEY, choice);
  } catch {
    // storage can be turned off; the page still works, it may just ask again
  }
}

function chosen() {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

for (const link of document.querySelectorAll('.net a[data-choose]')) {
  link.addEventListener('click', () => remember(link.dataset.choose));
}

const onMainPage = location.pathname === `${root.dataset.base || ''}/`;
if (root.dataset.network !== 'devnet' && onMainPage && !chosen() && typeof HTMLDialogElement === 'function') {
  const pickButton = (pick, cls, title, network) => h('button', { type: 'button', class: cls, 'data-pick': pick },
    title, h('span', {}, network));
  const dialog = h('dialog', { class: 'choose', 'aria-labelledby': 'choose-title' },
    h('h2', { id: 'choose-title' }, 'Which money do you want to use?'),
    h('p', {}, 'WalletSlip reads payments on Solana. Choose real payments, or try every step with free test money first.'),
    h('div', { class: 'choose-buttons' },
      pickButton('mainnet', 'button big', 'Real payments', 'Solana mainnet'),
      pickButton('devnet', 'button big quiet', 'Free test money', 'Solana Devnet')),
    h('p', { class: 'hint' }, 'Test money has no value, so you can pay, sign and check without spending anything. '
      + 'Prices are real CoinGecko prices either way. You can switch at any time at the top of the page.'));
  document.body.append(dialog);
  dialog.addEventListener('click', (event) => {
    const pick = event.target.closest('[data-pick]')?.dataset.pick;
    if (!pick) return;
    remember(pick);
    if (pick === 'devnet') location.assign(root.dataset.devnetHome);
    else dialog.close();
  });
  dialog.addEventListener('cancel', () => remember('mainnet'));  // Escape keeps this page: real payments
  dialog.showModal();
}
