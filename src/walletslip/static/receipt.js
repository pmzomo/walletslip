// A receipt for one Solana transaction. Everything from Solana or CoinGecko is added as text, never as HTML.
//
// A receipt can also carry what the payment was for (an invoice number and a few words), signed by the receiver, the
// payer or both. Those details and signatures live only in the link, after the "#". The page sends them to be checked,
// and nothing is saved.
import { $, QUICK_WAIT, RECEIPT_LOAD_WAIT, bankSource, base, cluster, explorer, getJson, group, h, home, jumpsWithin, postJson,
  short, showAlert, signedFrom, signedLink, skipKeepsAddress, workingPrice } from './common.js';
import { qrSvg } from './qr.js';
import { RECEIPT_WAIT } from './receipts.js';
import { hasWallet, signAs, walletAppLinks } from './wallet.js';

const SIGNATURE = /[1-9A-HJ-NP-Za-km-z]{80,90}/;
const PRICE_SOURCE = () => h('a', { href: 'https://www.coingecko.com?utm_source=walletslip&utm_medium=referral',
  rel: 'noopener' }, 'CoinGecko');
let receipt = null;
let signed = null;   // { claim, signatures } from the link, when it carries signed details
let checked = null;  // the check of those details, from the server
let loading = 0;     // which load of the receipt is the latest: an older one's answer is dropped

// ------------------------------------------------------------------------------------- small helpers
const strip = (text) => String(text).replace(/^-/, '');
const amount = (text) => group(strip(text));
const money = (text, currency) => `${group(strip(text))} ${currency.toUpperCase()}`;

// A price with sensible digits: 2 places from 100, 4 from 1, and 6 significant digits below that.
function priceText(text) {
  const value = Number(text);
  if (!Number.isFinite(value) || value <= 0) return String(text);
  if (value >= 100) return group(value.toFixed(2));
  if (value >= 1) return group(value.toFixed(4));
  return String(Number(value.toPrecision(6)));
}

function symbol(key) {
  const asset = receipt.assets[key];
  return asset?.symbol || `unlisted token ${short(key)}`;
}

function whenText(iso) {
  const date = new Date(iso);
  const local = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
  return `${local} (your time) · ${iso.slice(0, 10)} ${iso.slice(11, 19)} UTC`;
}

function address(who, label) {
  return explorer('address', who, label || short(who));
}

function people(list) {
  if (!list?.length) return ['unknown'];
  return list.slice(0, 3).flatMap((who, i) => [i ? ', ' : '', address(who)])
    .concat(list.length > 3 ? ` and ${list.length - 3} more` : '');
}

function change(line) {
  const value = line.now?.change;
  if (value === undefined || value === null) return '';
  const number = Number(value);
  if (number === 0) return 'unchanged since';
  return `${number > 0 ? 'up' : 'down'} ${group(strip(value))}% since`;
}

// ------------------------------------------------------------------------------------- the receipt
function headline() {
  const { kind, lines, story } = receipt;
  const first = lines[0];
  switch (kind) {
    case 'received': return `Received ${amount(lines[0].amount)} ${symbol(story.asset)}`;
    case 'sent': return `Sent ${amount(first.amount)} ${symbol(story.asset)}`;
    case 'swap': return `Swapped ${amount(lines[0].amount)} ${symbol(lines[0].asset)} for ${amount(lines[1].amount)} `
      + `${symbol(lines[1].asset)}`;
    case 'failed': return 'This transaction failed';
    case 'none': return 'Nothing moved for this wallet';
    default: return 'Transaction';
  }
}

function worth() {
  const { kind, lines, currency, story } = receipt;
  if (!['sent', 'received'].includes(kind)) return [];
  const line = lines.find((l) => l.asset === story.asset);
  if (!line?.then) return [h('p', { class: 'warn' }, line?.problem || 'No price for this asset.')];
  const parts = [h('p', { class: 'worth' }, h('strong', {}, money(line.then.value, currency)), ' when it happened')];
  if (line.now) {
    const moved = change(line);
    parts.push(h('p', { class: 'hint' }, `Worth ${money(line.now.value, currency)} today`
      + `${moved ? `: ${symbol(line.asset)} is ${moved}` : ''}.`));
  }
  return parts;
}

function facts() {
  const { kind, story, fee, currency, time, signature } = receipt;
  const rows = [];
  if (kind === 'sent' || kind === 'received') {
    rows.push(['From', people(story.from)], ['To', people(story.to)]);
  } else {
    rows.push(['Wallet', address(receipt.wallet, receipt.wallet)]);
  }
  rows.push(['When', whenText(time)]);
  const feeValue = fee.then ? ` (${money(fee.then.value, currency)})` : '';
  rows.push(['Network fee', [`${amount(fee.amount)} SOL${feeValue}, paid by `, address(fee.payer)]]);
  rows.push(['Status', receipt.ok ? 'Final on Solana. It cannot be reversed.' : 'Failed. Nothing moved except the '
    + 'network fee.']);
  rows.push(['Transaction', [h('span', { class: 'mono' }, short(signature)), ' · ',
    explorer('tx', signature, 'Solana Explorer'), ' · ',
    h('a', { href: `https://solscan.io/tx/${encodeURIComponent(signature)}${cluster()}`, target: '_blank',
      rel: 'noopener noreferrer' }, 'Solscan')]]);
  return h('dl', { class: 'facts' }, rows.flatMap(([title, value]) => [h('dt', {}, title), h('dd', {}, value)]));
}

function table() {
  const { lines, currency } = receipt;
  if (!lines.length) return null;
  return h('div', { class: 'scroll' }, h('table', { class: 'moved' },
    h('thead', {}, h('tr', {}, ['What moved', 'Amount', 'Then', 'Today'].map((text, i) =>
      h('th', { scope: 'col', class: i ? 'num' : '' }, text)))),
    h('tbody', {}, lines.map((line) => h('tr', {},
      h('td', {}, Number(line.amount) < 0 ? 'Out' : 'In', h('small', {}, receipt.assets[line.asset]?.name || '')),
      h('td', { class: 'num' }, `${amount(line.amount)} ${symbol(line.asset)}`),
      h('td', { class: 'num' }, line.then ? money(line.then.value, currency) : 'no price'),
      h('td', { class: 'num' }, line.now ? money(line.now.value, currency) : '-',
        change(line) && h('small', {}, change(line))))))));
}

function swapNote() {
  const { kind, story, currency } = receipt;
  if (kind !== 'swap' || story.difference === undefined) return null;
  const less = Number(story.difference) < 0;
  return h('p', { class: 'callout-line' }, `At CoinGecko's prices then, you got ${money(story.difference, currency)} `
    + `${less ? 'less' : 'more'} than you gave${story.share ? ` (${group(strip(story.share))}%)` : ''}. Hourly prices `
    + 'are rough for a swap: for its exact cost, use Swaplytics.');
}

function valuation() {
  const { lines, fee, currency } = receipt;
  const seen = new Set();
  const items = [...lines, fee].filter((line) => {
    if (seen.has(line.asset)) return false;
    seen.add(line.asset);
    return true;
  }).map((line) => {
    if (!line.then) return h('li', {}, `${symbol(line.asset)}: ${line.problem}`);
    const gap = line.then.gap_minutes;
    const text = `1 ${symbol(line.asset)} = ${priceText(line.then.price)} ${currency.toUpperCase()} at `
      + `${line.then.at.slice(11, 16)} UTC, ${gap ? `${gap} ${gap === 1 ? 'minute' : 'minutes'} from the transaction`
        : 'when it happened'}`;
    return h('li', {}, text,
      line.then.rate && h('small', { class: 'block hint' }, `${workingPrice(line.then.usd_price)} USD x `
        + `${group(line.then.rate)} (Central Bank of Kenya rate for ${line.then.rate_day})`),
      line.now && h('small', { class: 'block hint' }, `Today: 1 ${symbol(line.asset)} = ${priceText(line.now.price)} `
        + `${currency.toUpperCase()}`),
      line.note && h('small', { class: 'block warn' }, line.note));
  });
  return [h('h3', {}, 'How we valued it'), h('ul', { class: 'plain-list' }, items)];
}

function notes() {
  const found = [];
  for (const deposit of receipt.deposits) {
    found.push(h('li', {}, `${amount(deposit.sol)} SOL was paid by `, people(deposit.paid_by), ' to open a token '
      + 'account for ', address(deposit.owner), '. It stays in that account, so it is not a payment.'));
  }
  if (receipt.lines.some((line) => !receipt.assets[line.asset]?.listed)) {
    found.push(h('li', {}, 'An unlisted token is shown by its address, never by the name it gives itself, because '
      + 'anyone can create a token called "USDC".'));
  }
  if (!receipt.chosen) {
    found.push(h('li', {}, 'This shows the transaction from the side of the wallet that paid the fee. Add your own '
      + 'address to see it from your side.'));
  }
  return found.length ? [h('h3', {}, 'Good to know'), h('ul', { class: 'plain-list' }, found)] : [];
}

function everyone() {
  if (receipt.parties.length < 2) return null;
  return h('details', { class: 'more' }, h('summary', {}, 'Everyone\'s changes in this transaction'),
    h('ul', { class: 'plain-list' }, receipt.parties.map((party) => h('li', {}, address(party.owner), ': ',
      party.changes.map((c) => `${Number(c.amount) < 0 ? '-' : '+'}${amount(c.amount)} ${symbol(c.asset)}`)
        .join(', ')))),
    receipt.more_parties ? h('p', { class: 'hint' }, `And ${receipt.more_parties} more.`) : null);
}

// ------------------------------------------------------------------------------------- signed details
const SIDES = { to: 'receiver', from: 'payer' };
const VERDICTS = {
  both: ['Signed by both sides', 'good', 'The receiver and the payer both signed these details, and the payment on '
    + 'Solana matches them.'],
  one: ['Signed by one side so far', 'warn', 'The payment on Solana matches these details. The other side has not '
    + 'signed them yet.'],
  problem: ['Do not rely on these details', 'bad', 'At least one check failed. See below.'],
  incomplete: ['Not checked yet', 'warn', 'Solana could not be read just now. Please try again later.'],
};
const MARKS = { pass: '✓', fail: '✕', missing: '·', unknown: '?' };

function signedPart() {
  if (!signed) return null;
  const { claim } = signed;
  const verdict = VERDICTS[checked?.overall] ?? VERDICTS.incomplete;
  const sides = ['to', 'from'].map((role) => {
    const status = checked?.checks.find((c) => c.name === `Signed by the ${SIDES[role]}`)?.status ?? 'unknown';
    const word = { pass: 'signed', fail: 'signature does not match', missing: 'has not signed yet' }[status]
      ?? 'not checked';
    return h('li', { class: status }, h('span', { class: 'mark', 'aria-hidden': 'true' }, MARKS[status] ?? '?'),
      h('span', {}, `The ${SIDES[role]} `, address(claim[role]), ` ${word}`));
  });
  return h('section', { class: 'signed-part' },
    h('div', { class: 'split tight' }, h('h3', {}, 'What it was for'),
      h('p', { class: `badge ${verdict[1]}` }, verdict[0])),
    h('dl', { class: 'facts' },
      claim.invoice && h('dt', {}, 'Invoice'), claim.invoice && h('dd', {}, claim.invoice),
      h('dt', {}, 'For'), h('dd', {}, claim.purpose)),
    h('ul', { class: 'sides' }, sides),
    h('p', { class: 'hint' }, 'A signature shows that the wallet\'s key approved these details. It does not prove who '
      + 'owns the wallet, or that anything was delivered.'));
}

// The QR code holds the whole link, signatures included, so a printed receipt can be checked with a phone.
function qrPart() {
  try {
    return h('figure', { class: 'qr-box' }, qrSvg(location.href, 'QR code that opens this receipt\'s link'),
      h('figcaption', {}, 'Scan to check this receipt'));
  } catch {
    return null;  // a link too long for a QR code: the printed link below still works
  }
}

// A receipt for a payment must be signed by the receiver or the payer before it is shared, saved or printed: their
// signature is the proof that one side agrees what the payment was for. A receipt nobody can sign (a swap and the
// like) has no other side, so it is shared as before.
const mustSign = () => Boolean(receipt?.signing) && !['one', 'both'].includes(checked?.overall);

function renderSharing() {
  const locked = mustSign();
  for (const id of ['share', 'copy', 'print']) $(`#${id}`).disabled = locked;
  $('#share-hint').hidden = !locked;
  document.body.classList.toggle('unsigned-receipt', locked);
}

// What the receiver or the payer can do next: add the details and sign, countersign, or share.
function renderSigning() {
  const box = $('#signing');
  if (signed) return renderChecked(box);
  if (!receipt.signing) {  // a payment that cannot be signed says why; swaps and the like say nothing
    box.replaceChildren(h('p', { class: 'hint' }, h('strong', {}, 'Why this receipt cannot be signed: '),
      receipt.signing_problem));
    box.hidden = !['sent', 'received'].includes(receipt.kind) || !receipt.signing_problem;
    return;
  }
  const { to, from } = receipt.signing;
  box.replaceChildren(
    h('h2', { id: 'signing-title' }, 'Add what it was for, and sign it'),
    h('p', {}, 'Solana shows that money moved, not what it was for. Add the invoice number and what the payment was for, '
      + 'then sign them with your wallet. The other side can sign too, so the receipt shows that you both agree.'),
    h('form', { id: 'sign-form', novalidate: true, onsubmit: signDetails },
      h('div', { class: 'grid' },
        h('div', { class: 'field' }, h('label', { for: 'invoice' }, 'Invoice number (optional)'),
          h('input', { id: 'invoice', maxlength: 40, autocomplete: 'off' })),
        h('div', { class: 'field' }, h('label', { for: 'purpose' }, 'What it was for'),
          h('input', { id: 'purpose', maxlength: 120, autocomplete: 'off', required: true,
            placeholder: 'Such as: logo design, November' }))),
      h('p', { class: 'hint' }, 'Either side can sign first: the receiver (', address(to), ') or the payer (',
        address(from), '). Your wallet app shows you the exact text before you sign. Signing is free and cannot move '
        + 'money.'),
      openInWallet(),
      h('button', { class: 'button', type: 'submit' }, 'Sign with my wallet')),
    h('p', { class: 'hint' }, 'We do not save these details. They live in the receipt\'s link, after the "#", which '
      + 'browsers do not send when they open a page. To check them, this page sends them to WalletSlip, which checks '
      + 'them and forgets them.'));
  box.hidden = false;
}

function renderChecked(box) {
  const { claim, signatures } = signed;
  const verdict = VERDICTS[checked?.overall] ?? VERDICTS.incomplete;
  const missing = ['to', 'from'].find((role) => !signatures[role]);
  const parts = [
    h('h2', { id: 'signing-title' }, 'Signed details'),
    h('div', { class: `verdict ${verdict[1]}`, tabindex: '-1' }, h('strong', {}, verdict[0]), h('p', {}, verdict[2])),
    h('ul', { class: 'checks' }, (checked?.checks ?? []).map((check) => h('li', { class: check.status },
      h('span', { class: 'mark', 'aria-hidden': 'true' }, MARKS[check.status] ?? '?'),
      h('div', {}, h('strong', {}, check.name), h('p', {}, check.detail))))),
  ];
  if (missing && checked?.overall === 'one') {
    parts.push(h('div', { class: 'callout' }, h('div', {},
      h('strong', {}, `Now send this link to the ${SIDES[missing]}`),
      h('p', {}, `When the ${SIDES[missing]} signs it, they get a new link with both signatures to send back to you.`)),
    h('div', { class: 'buttons' }, h('button', { type: 'button', class: 'button quiet', onclick: copy }, 'Copy the link'),
      h('button', { type: 'button', class: 'button', onclick: countersign },
        `I am the ${SIDES[missing]}: sign with my wallet`))));
    parts.push(openInWallet());
  }
  if (checked?.message) {
    parts.push(h('details', { class: 'more' }, h('summary', {}, 'The exact text that was signed'),
      h('pre', { class: 'signed-text' }, checked.message),
      h('p', { class: 'hint' }, 'Anyone can check a signature without WalletSlip: it is an Ed25519 signature of this '
        + 'text, by the wallet\'s address, written in base58 in the link. ', h('a', { href: `${base()}/how#signed` },
        'How to check it yourself'))));
  }
  if (checked?.overall === 'both' || checked?.overall === 'one') {
    parts.push(h('h3', {}, 'Add it to your income statement'),
      h('p', {}, `When you make a statement for ${short(claim.to)}, paste this link in step 2, under "Do you have `
        + 'signed receipts for these payments?". You can also make a signed receipt right there, from the payment. The '
        + 'statement then shows the invoice and what the payment was for, and anyone who checks the statement checks '
        + 'these signatures too. ', h('a', { href: '/' }, 'Make a statement')));
  }
  box.replaceChildren(...parts.filter(Boolean));
  box.hidden = false;
}

// On a phone without a wallet, signing only works inside a wallet app's own browser.
function openInWallet() {
  if (hasWallet() || !/Android|iPhone|iPad|iPod/i.test(navigator.userAgent)) return null;
  return h('p', { class: 'hint' }, 'To sign on a phone, open this page in your wallet app: ',
    ...walletAppLinks(location.href, location.origin).flatMap(([name, href], i) => [i ? ' or ' : '',
      h('a', { href, rel: 'noopener' }, name)]), '.');
}

async function signDetails(event) {
  event.preventDefault();
  showAlert('');
  const purpose = $('#purpose').value.trim();
  if (!purpose) {
    showAlert('Say what the payment was for.');
    $('#purpose').focus();
    return;
  }
  const button = event.submitter || $('#sign-form button[type=submit]');
  button.disabled = true;
  try {
    const made = await postJson('/api/receipt/claim', { signature: receipt.signature, to: receipt.signing.to,
      asset: receipt.signing.asset, invoice: $('#invoice').value, purpose }, RECEIPT_WAIT);
    const { claim } = made;
    const { address: who, signature } = await signAs({ [claim.to]: 'receiver', [claim.from]: 'payer' }, made.message);
    const role = who === claim.to ? 'to' : 'from';
    // Check it from the new link, exactly as anyone who opens the link will.
    history.replaceState(null, '', signedLink({ claim, signatures: { [role]: signature } }, receipt.currency));
    await load(claim.tx);
  } catch (error) {
    showAlert(error.message);
  } finally {
    button.disabled = false;
  }
}

async function countersign(event) {
  showAlert('');
  const { claim, signatures } = signed;
  const role = signatures.to ? 'from' : 'to';
  event.target.disabled = true;
  try {
    const { signature } = await signAs({ [claim[role]]: SIDES[role] }, checked.message);
    history.replaceState(null, '', signedLink({ claim, signatures: { ...signatures, [role]: signature } },
      receipt.currency));
    await load(claim.tx);
  } catch (error) {
    showAlert(error.message);
  } finally {
    event.target.disabled = false;
  }
}

function render(data) {
  receipt = data;
  const badge = receipt.ok ? h('p', { class: 'badge good' }, '✓ Final on Solana')
    : h('p', { class: 'badge bad' }, '✕ Failed on Solana');
  $('#receipt').replaceChildren(...[
    h('div', { class: 'paper-top' },
      h('div', {}, h('p', { class: 'kicker' }, signed ? 'Signed receipt' : 'Receipt'), h('h2', {}, headline()),
        ...worth()), badge),
    signedPart(), facts(), table(), swapNote(), ...valuation(), ...notes(), everyone(),
    h('p', { class: 'source' }, 'Price data by ', PRICE_SOURCE(), receipt.currency === 'kes' ? bankSource() : '',
      '. This receipt is read again from Solana and CoinGecko every time its link is opened, so it cannot be edited.'),
    mustSign() ? null : h('div', { class: 'check-row' }, qrPart(),
      h('p', { class: 'hint check-link' }, 'Check this receipt: ', h('a', { href: location.href }, location.href))),
  ].filter(Boolean));
  document.title = `${headline()} | WalletSlip receipt`;
  renderSigning();
  renderSharing();
  $('#done').hidden = false;
  $('#receipt').focus();
}

// ------------------------------------------------------------------------------------- loading and sharing
function linkFor(signature, currency, wallet) {
  const extra = new URLSearchParams();
  if (currency && currency !== 'usd') extra.set('in', currency);
  if (wallet) extra.set('for', wallet);
  const hash = extra.toString();
  return `${home()}/receipt/${encodeURIComponent(signature)}${hash ? `#${hash}` : ''}`;
}

async function load(signature) {
  loading += 1;
  const mine = loading;
  const options = new URLSearchParams(location.hash.slice(1));
  const currency = options.get('in') || 'usd';
  const wallet = options.get('for') || '';
  const linked = signedFrom(options, signature);
  $('#tx').value = signature;
  $('#wallet').value = wallet;
  if ([...$('#currency').options].some((o) => o.value === currency)) $('#currency').value = currency;
  $('#intro').hidden = true;
  $('#ask').hidden = true;
  $('#working').hidden = false;
  showAlert('');
  try {
    // In the body, not the address: web servers log addresses, and the wallet should not be in those logs.
    const [answer, check] = await Promise.all([
      postJson('/api/receipt', { signature, wallet, currency }, RECEIPT_LOAD_WAIT),
      linked ? postJson('/api/receipt/check', linked, RECEIPT_WAIT).catch((error) => ({ error })) : null]);
    if (mine !== loading) return;  // the link changed meanwhile: the newer load draws the page
    signed = linked;
    checked = null;
    if (check?.error) {  // the receipt itself is fine; only its signed details could not be checked
      showAlert(check.error.message || 'The signed details in this link could not be checked.');
      signed = null;
    } else {
      checked = check;
    }
    render(answer);
  } catch (error) {
    if (mine !== loading) return;
    $('#ask').hidden = false;
    showAlert(error.message);
  } finally {
    if (mine === loading) $('#working').hidden = true;
  }
}

function ask(event) {
  event.preventDefault();
  const found = $('#tx').value.match(SIGNATURE);
  if (!found) {
    showAlert('That is not a Solana transaction ID or link. Copy it from your wallet app or an explorer.');
    $('#tx').focus();
    return;
  }
  location.assign(linkFor(found[0], $('#currency').value, $('#wallet').value.trim()));
}

async function share() {
  if (mustSign()) return showAlert('Sign the receipt first. Then you can share it.');
  const url = location.href;
  if (navigator.share) {
    try {
      await navigator.share({ title: 'Solana receipt', text: headline(), url });
      return;
    } catch (error) {
      if (error.name === 'AbortError') return;
    }
  }
  await copy();
}

async function copy() {
  if (mustSign()) return showAlert('Sign the receipt first. Then you can copy its link.');
  try {
    await navigator.clipboard.writeText(location.href);
    $('#copied').textContent = 'The link was copied.';
  } catch {
    $('#copied').textContent = `Copy this link: ${location.href}`;
  }
}

async function start() {
  skipKeepsAddress();
  $('#ask').addEventListener('submit', ask);
  $('#ask button[type=submit]').disabled = false;  // a click before this script ran would have reloaded the page
  $('#share').addEventListener('click', share);
  $('#copy').addEventListener('click', copy);
  $('#print').addEventListener('click', () => (mustSign() ? showAlert('Sign the receipt first. Then you can save it '
    + 'as a PDF.') : window.print()));
  try {
    const answer = await getJson('/api/options', QUICK_WAIT);
    $('#currency').replaceChildren(...Object.entries(answer.currencies)
      .map(([code, name]) => h('option', { value: code }, `${name} (${code.toUpperCase()})`)));
  } catch {
    $('#currency').replaceChildren(h('option', { value: 'usd' }, 'US dollar (USD)'));
  }
  const path = location.pathname.slice(base().length).replace(/^\/receipt\/?/, '');
  let found = null;
  try {
    found = decodeURIComponent(path).match(SIGNATURE);
  } catch {
    // broken percent signs: not a transaction ID either
  }
  if (path && !found) showAlert('This receipt link is damaged or incomplete. Paste the transaction ID below instead.');
  // Listen first: a link that changes while the first receipt loads must load too, and the newest load wins. A jump
  // within the page is not a new link.
  window.addEventListener('hashchange', () => {
    if (found && !jumpsWithin(location.hash)) load(found[0]);
  });
  if (found) await load(found[0]);
}

start();
