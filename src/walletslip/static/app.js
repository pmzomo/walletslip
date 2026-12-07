import { $, bankSource, cents, explorer, fromCents, group, h, money, post, receiptLink, renderStatement, senders, short,
  shortPrice, showAlert, signedBy, signedFrom, signedLink, when, workingPrice } from './common.js';
import { checkLink } from './link.js';
import { connectWallet, hasWallet, signAs, signMessage, walletAppLinks } from './wallet.js';

let options = null;
let scan = null;        // the last scan's results
let made = null;        // { payload, fingerprint, message, signature, link }
let running = null;     // AbortController for the scan in progress
const picked = new Map();  // payment id -> label
const attached = new Map();  // payment id -> a signed receipt for it: { from, invoice, purpose, signatures }
const fromReceipts = new Set();  // payments selected only because a signed receipt was pasted for them
let reading = 0;       // which paste of receipt links is being checked; an older check's answer is dropped
let checking = null;   // the check of the pasted receipts, while it runs
let unfinished = false;  // the last check of the pasted receipts stopped before every receipt was checked
const linkFor = new Map();  // payment id -> the link its attached receipt came from
const drafts = new Map();   // payment id -> { invoice, purpose } typed into its receipt form so far
let signing = null;         // the payment whose receipt form is open

const day = (date) => date.toISOString().slice(0, 10);

// ------------------------------------------------------------------------------------- steps
function go(step) {
  for (const n of [1, 2, 3]) $(`#step-${n}`).hidden = n !== step;
  $('#working').hidden = step !== 0;
  $('#intro').hidden = step !== 1;
  document.querySelectorAll('.steps li').forEach((item) => {
    const number = Number(item.dataset.step);
    item.toggleAttribute('aria-current', number === (step || 1));
    if (number === (step || 1)) item.setAttribute('aria-current', 'step');
    item.classList.toggle('done', number < step);
  });
  if (step > 1) $(`#h${step}`).focus();
  window.scrollTo({ top: 0 });
}

function restart() {
  picked.clear();
  attached.clear();
  fromReceipts.clear();
  linkFor.clear();
  drafts.clear();
  signing = null;
  reading += 1;
  unfinished = false;
  $('#receipts').value = '';
  $('#receipts-found').replaceChildren();
  scan = made = null;
  $('#sure').checked = false;
  showAlert('');
  go(1);
}

// ------------------------------------------------------------------------------------- step 1
function period() {
  const now = new Date();
  const today = day(now);
  const [year, monthNumber] = [now.getUTCFullYear(), now.getUTCMonth()];
  switch ($('#preset').value) {
    case 'last-month': return [day(new Date(Date.UTC(year, monthNumber - 1, 1))),
      day(new Date(Date.UTC(year, monthNumber, 0)))];
    case 'year': return [`${year}-01-01`, today];
    case 'custom': return [$('#first').value, $('#last').value];
    default: return [day(new Date(now - (Number($('#preset').value) - 1) * 864e5)), today];
  }
}

function showProgress({ step, done, total }, started) {
  const titles = { accounts: 'Finding your accounts…', transactions: 'Reading your payments from Solana…',
    prices: 'Finding the price at each payment…' };
  $('#work-title').textContent = titles[step] || 'Working…';
  const bar = $('#bar');
  if (!total) { bar.removeAttribute('value'); $('#work-detail').textContent = ''; return; }
  bar.value = done / total;
  let text = step === 'prices' ? `${done} of ${total} payments` : `${done} of ${total} transactions`;
  if (done >= 5 && done < total && step === 'transactions') {
    const left = Math.ceil(((Date.now() - started) / done) * (total - done) / 1000);
    text += left > 90 ? `, about ${Math.round(left / 60)} minutes left`
      : `, about ${Math.max(5, Math.ceil(left / 5) * 5)} seconds left`;
  }
  if (step === 'prices' && !options.full_history) text += '. Free price data can take a minute.';
  $('#work-detail').textContent = text;
}

async function find(event) {
  event.preventDefault();
  if (running) return;
  showAlert('');
  const [first, last] = period();
  running = new AbortController();
  go(0);
  showProgress({ step: 'accounts' });
  try {
    const response = await post('/api/scan', { wallet: $('#wallet').value.trim(), first, last,
      currency: $('#currency').value, own_wallets: $('#own').value.split(/[\s,]+/).filter(Boolean) },
    running.signal);
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let text = '';
    let started = 0;
    let result = null;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      text += decoder.decode(value, { stream: true });
      const lines = text.split('\n');
      text = lines.pop();
      for (const line of lines) {
        const update = JSON.parse(line);
        if (update.error) throw new Error(update.error);
        if (update.result) { result = update.result; continue; }
        if (update.step === 'transactions' && !started) started = Date.now();
        showProgress(update, started);
      }
    }
    // Never show part of a list as if it were complete.
    if (!result) {
      throw new Error('The connection stopped before we finished, so we show nothing rather than part of the list. '
        + 'Please try again.');
    }
    scan = result;
    picked.clear();
    attached.clear();
    fromReceipts.clear();
    linkFor.clear();
    drafts.clear();
    signing = null;
    reading += 1;
    unfinished = false;
    scan.payments.filter((p) => p.suggested).forEach((p) => picked.set(p.id, ''));
    renderReview();
    go(2);
    if ($('#receipts').value.trim()) readReceipts();  // links pasted before: check them against this list
  } catch (error) {
    go(1);
    if (error.name !== 'AbortError') showAlert(error.message);
  } finally {
    running = null;
  }
}

// ------------------------------------------------------------------------------------- step 2
function updateTotal() {
  const chosen = scan.payments.filter((p) => picked.has(p.id));
  $('#selected-total').textContent = money(fromCents(chosen.reduce((sum, p) => sum + cents(p.value), 0n)),
    scan.currency);
  $('#selected-count').textContent = `${chosen.length} ${chosen.length === 1 ? 'payment' : 'payments'}`;
  const likely = scan.payments.filter((p) => p.suggested);
  $('#toggle').textContent = likely.every((p) => picked.has(p.id)) ? 'Clear all' : 'Select all';
  $('#toggle').hidden = !likely.length;
}

function row(payment) {
  const priced = payment.value !== null;
  const box = h('input', { type: 'checkbox', id: `p-${payment.id}`, checked: picked.has(payment.id),
    disabled: !priced });
  const label = h('input', { class: 'label', id: `label-${payment.id}`, maxlength: 80,
    placeholder: 'Add a label, such as the client',
    'aria-label': `Label for the payment on ${when(payment.received_at)}`, value: picked.get(payment.id) || '',
    oninput: () => picked.has(payment.id) && picked.set(payment.id, label.value) });
  label.hidden = !picked.has(payment.id);
  box.addEventListener('change', () => {
    if (box.checked) picked.set(payment.id, label.value); else picked.delete(payment.id);
    fromReceipts.delete(payment.id);  // the person chose it themselves now
    label.hidden = !box.checked;
    updateTotal();
  });
  const gap = payment.price_gap_minutes;
  return h('li', {}, box,
    h('div', { class: 'pay' },
      h('label', { for: `p-${payment.id}`, class: 'pay-top' },
        h('strong', {}, `${group(payment.amount)} ${payment.asset}`),
        h('strong', { class: priced ? 'num' : 'num muted' }, priced ? money(payment.value, scan.currency)
          : 'Not priced')),
      h('p', { class: 'hint' }, explorer('tx', payment.signature, when(payment.received_at)), ' · from ',
        senders(payment.senders), ' · ', receiptLink(payment.signature, scan.wallet, scan.currency)),
      priced ? h('p', { class: 'hint' }, `1 ${payment.asset} = ${group(shortPrice(payment.price))} `
        + `${scan.currency.toUpperCase()} at ${payment.price_at.slice(11, 16)} UTC, `
        + (gap ? `${gap} ${gap === 1 ? 'minute' : 'minutes'} from the payment` : 'when the payment arrived'))
        : h('p', { class: 'warn' }, payment.price_problem),
      payment.rate && h('p', { class: 'hint' }, `${workingPrice(payment.usd_price)} USD x ${group(payment.rate)} `
        + `(Central Bank of Kenya rate for ${payment.rate_day})`),
      payment.note && h('p', { class: 'warn' }, payment.note),
      payment.reason && h('p', { class: 'warn' }, payment.reason),
      attached.has(payment.id) ? h('p', { class: 'attached' }, `✓ ${receiptWords(attached.get(payment.id))}`) : null,
      receiptPart(payment),
      label));
}

// ------------------------------------------------------------------------------------- signed receipts
function receiptWords(receipt) {
  return `Signed receipt: ${receipt.invoice ? `invoice ${receipt.invoice}, ` : ''}for "${receipt.purpose}", signed `
    + `by ${signedBy(receipt.signatures)}.`;
}

// A signed receipt's link, matched to a payment in this list. Returns { problem } or { payment, found }.
function matchReceipt(line) {
  let url;
  try {
    url = new URL(line.trim());
  } catch {
    return { problem: 'This is not a link.' };
  }
  const tx = decodeURIComponent(url.pathname).match(/^\/receipt\/([1-9A-HJ-NP-Za-km-z]{80,90})$/)?.[1];
  const found = tx && signedFrom(new URLSearchParams(url.hash.slice(1)), tx);
  if (!found) {
    return { problem: 'This link is not a signed receipt. Open the payment\'s receipt, add what it was for and sign it.' };
  }
  const { claim } = found;
  if (claim.to !== scan.wallet) return { problem: 'This receipt is for a payment to another wallet.' };
  const payment = scan.payments.find((p) => p.signature === tx && p.asset === claim.asset);
  if (!payment) return { problem: 'This receipt is not for one of the payments listed here.' };
  if (payment.amount !== claim.amount) return { problem: 'The amount in this receipt does not match the payment.' };
  if (payment.senders.length !== 1 || payment.senders[0] !== claim.from) {
    return { problem: 'The payer in this receipt is not the wallet that sent this payment.' };
  }
  if (payment.value === null) {
    return { problem: 'This payment has no price, so it cannot go in a statement. The receipt itself is still valid '
      + 'on its own.' };
  }
  return { payment, found };
}

// What WalletSlip's check of one receipt means here. Only a receipt whose every signature matches is attached.
function verdict(answer) {
  if (answer.error) return answer.error;
  if (answer.overall === 'both' || answer.overall === 'one') return '';
  if (answer.overall === 'incomplete') return 'We could not read Solana to check this receipt. Paste it again in a minute.';
  const failed = (answer.checks || []).find((c) => c.status === 'fail');
  return failed ? `${failed.name}: ${failed.detail}` : 'This receipt did not pass its check.';
}

// Each paste is checked from scratch: receipts that are no longer pasted stop being attached, and payments that were
// selected only because of them are unselected again.
async function checkReceipts(turn) {
  for (const id of fromReceipts) picked.delete(id);
  fromReceipts.clear();
  attached.clear();
  linkFor.clear();
  const lineOf = new Map();  // payment id -> the line its receipt came from
  const lines = $('#receipts').value.split(/\s+/).filter(Boolean).slice(0, 200);
  const results = lines.map(() => ['wait', 'Checking this receipt…']);
  const show = () => $('#receipts-found').replaceChildren(...results.map(([kind, text]) => h('li', { class: kind },
    text)));
  show();
  renderReview();
  for (const [i, line] of lines.entries()) {
    const { problem, payment, found } = matchReceipt(line);
    if (problem) {
      results[i] = ['fail', problem];
    } else {
      let answer;
      try {
        answer = await (await post('/api/receipt/check', found)).json();
      } catch (error) {
        answer = { error: error.message };
      }
      if (turn !== reading) return;  // the links changed while this one was being checked
      const wrong = verdict(answer);
      if (wrong) {
        results[i] = ['fail', wrong];
      } else {
        const { claim, signatures } = found;
        if (lineOf.has(payment.id)) {
          results[lineOf.get(payment.id)] = ['note', 'Replaced by a later link for the same payment.'];
        }
        lineOf.set(payment.id, i);
        linkFor.set(payment.id, line.trim());
        attached.set(payment.id, { from: claim.from, invoice: claim.invoice, purpose: claim.purpose,
          signatures: { to: signatures.to || '', from: signatures.from || '' } });
        if (!picked.has(payment.id)) {
          picked.set(payment.id, '');
          fromReceipts.add(payment.id);
        }
        results[i] = ['pass', `${when(payment.received_at)}, ${group(payment.amount)} ${payment.asset}: `
          + receiptWords(attached.get(payment.id))];
      }
    }
    show();
  }
  renderReview();
}

function readReceipts() {
  reading += 1;
  const turn = reading;
  unfinished = false;
  checking = checkReceipts(turn).catch(() => {
    if (turn !== reading) return;
    // Never leave a receipt waiting: each one not checked yet says so, and the statement waits until it is.
    unfinished = true;
    document.querySelectorAll('#receipts-found li.wait').forEach((line) => {
      line.className = 'fail';
      line.textContent = 'We could not finish checking this receipt. Paste it again.';
    });
  });
  return checking;
}

// ------------------------------------------------------------------------------------- making a receipt here
// A payment that can have a signed receipt: one sender paid this wallet, and it has a price for the statement.
const canSign = (payment) => ['payment', 'two_way'].includes(payment.kind) && payment.senders.length === 1
  && payment.value !== null;

function receiptPart(payment) {
  if (!canSign(payment)) return null;
  const receipt = attached.get(payment.id);
  if (receipt) return receipt.signatures.from ? null : payerPart(payment);
  if (signing !== payment.id) {
    return h('div', { class: 'buttons tight' }, h('button', { type: 'button', class: 'button quiet small',
      onclick: () => { signing = payment.id; renderReview(); document.getElementById(formId(payment, 'purpose'))?.focus(); } },
    'Create signed receipt'));
  }
  const draft = drafts.get(payment.id) || { invoice: '', purpose: '' };
  const keep = (name) => (event) => drafts.set(payment.id, { ...draft, ...drafts.get(payment.id), [name]: event.target.value });
  return h('form', { class: 'receipt-form', novalidate: true, onsubmit: (event) => signHere(event, payment) },
    h('p', { class: 'hint' }, `A receipt for ${group(payment.amount)} ${payment.asset} from ${short(payment.senders[0])}`
      + `, on ${when(payment.received_at)}. You sign what it was for with your wallet. Signing is free and cannot move `
      + 'money. It shows that your wallet approved these details, not who you are, or that anything was delivered.'),
    h('div', { class: 'field' }, h('label', { for: formId(payment, 'invoice') }, 'Invoice number (optional)'),
      h('input', { id: formId(payment, 'invoice'), name: 'invoice', maxlength: 40, value: draft.invoice,
        autocomplete: 'off', oninput: keep('invoice') })),
    h('div', { class: 'field' }, h('label', { for: formId(payment, 'purpose') }, 'What it was for'),
      h('input', { id: formId(payment, 'purpose'), name: 'purpose', maxlength: 120, value: draft.purpose,
        autocomplete: 'off', placeholder: 'Such as: Website design, November', oninput: keep('purpose') })),
    hasWallet() ? null : h('p', { class: 'warn' }, 'Signing needs a wallet app in this browser, such as Phantom or '
      + 'Solflare. You can also open the payment\'s Receipt, sign it there, and paste its link below.'),
    h('div', { class: 'buttons tight' }, h('button', { type: 'submit', class: 'button small' }, 'Sign with my wallet'),
      h('button', { type: 'button', class: 'button quiet small', onclick: () => { signing = null; renderReview(); } },
        'Cancel')));
}

function formId(payment, name) {
  return `${name}-${payment.signature.slice(0, 16)}-${payment.asset}`;
}

function payerPart(payment) {
  const link = linkFor.get(payment.id);
  return h('div', { class: 'payer-part' },
    h('p', { class: 'hint' }, `The payer, ${short(payment.senders[0])}, has not signed yet. Send them the link to sign `
      + 'it too, then paste the link they send back below: it replaces this one. A receipt that only you signed still '
      + 'goes in your statement.'),
    h('div', { class: 'buttons tight' },
      link ? h('button', { type: 'button', class: 'button quiet small', onclick: (event) => copyLink(event, link) },
        'Copy the link for the payer') : null,
      hasWallet() ? h('button', { type: 'button', class: 'button quiet small',
        onclick: (event) => payerSignsHere(event, payment) }, 'The payer signs here') : null));
}

async function copyLink(event, link) {
  try {
    await navigator.clipboard.writeText(link);
    event.target.textContent = 'Copied';
  } catch {
    showAlert(`Copy this link: ${link}`);
  }
}

// Put a receipt's link in the box, in place of the payment's earlier link, and check it like any pasted link.
function putLink(id, link) {
  const earlier = linkFor.get(id);
  const lines = $('#receipts').value.split(/\s+/).filter((line) => line && line !== earlier);
  $('#receipts').value = [...lines, link].join('\n');
  $('#receipts-box').open = true;
  return readReceipts();
}

async function signHere(event, payment) {
  event.preventDefault();
  showAlert('');
  const form = event.target;
  const invoice = form.elements.invoice.value;
  const purpose = form.elements.purpose.value.trim();
  if (!purpose) {
    showAlert('Say what the payment was for.');
    form.elements.purpose.focus();
    return;
  }
  const button = form.querySelector('button[type=submit]');
  button.disabled = true;
  try {
    const made = await (await post('/api/receipt/claim', { signature: payment.signature, to: scan.wallet,
      asset: payment.asset, invoice, purpose })).json();
    const { signature } = await signAs({ [made.claim.to]: 'receiver' }, made.message);
    signing = null;
    drafts.delete(payment.id);
    await putLink(payment.id, signedLink({ claim: made.claim, signatures: { to: signature } }, scan.currency));
  } catch (error) {
    showAlert(error.message);
  } finally {
    button.disabled = false;
  }
}

// The payer countersigns on this device, with their own account in the wallet app.
async function payerSignsHere(event, payment) {
  showAlert('');
  const receipt = attached.get(payment.id);
  const claim = { version: 1, tx: payment.signature, from: receipt.from, to: scan.wallet, asset: payment.asset,
    amount: payment.amount, invoice: receipt.invoice, purpose: receipt.purpose };
  event.target.disabled = true;
  try {
    const checked = await (await post('/api/receipt/check', { claim, signatures: { to: receipt.signatures.to } })).json();
    if (checked.overall !== 'one') throw new Error('This receipt did not pass its check, so it cannot be signed.');
    const { signature } = await signAs({ [claim.from]: 'payer' }, checked.message);
    await putLink(payment.id, signedLink({ claim, signatures: { to: receipt.signatures.to, from: signature } },
      scan.currency));
  } catch (error) {
    showAlert(error.message);
  } finally {
    event.target.disabled = false;
  }
}

function renderReview() {
  const typing = document.activeElement?.id ? document.activeElement : null;
  // Only fields that hold text have a cursor. A checkbox has selectionStart too, but it is null, and asking a
  // checkbox to select text throws.
  const where = typeof typing?.selectionStart === 'number' ? [typing.selectionStart, typing.selectionEnd] : null;
  drawReview();
  const again = typing && document.getElementById(typing.id);
  if (again && again !== typing) {
    again.focus();
    if (where && typeof again.selectionStart === 'number') {
      try {
        again.setSelectionRange(...where);
      } catch {
        // this field cannot hold a cursor after all: keeping the focus is enough
      }
    }
  }
}

function drawReview() {
  const likely = scan.payments.filter((p) => p.suggested);
  const unsure = scan.payments.filter((p) => !p.suggested);
  $('#found').textContent = scan.payments.length
    ? `We checked every transaction from ${scan.first} to ${scan.last} and found ${scan.payments.length} amounts that `
      + 'arrived in a supported asset.'
    : `We checked every transaction from ${scan.first} to ${scan.last} and found no payments in a supported asset.`;
  const depegged = likely.filter((p) => p.note);
  const unpriced = scan.payments.filter((p) => p.value === null);
  $('#notes').replaceChildren(
    ...(depegged.length ? [h('div', { class: 'callout' }, h('p', {}, h('strong', {}, 'A stablecoin is not always '
      + 'worth exactly 1. '), depegged[0].note, ' We used the real price, not a guess.'))] : []),
    ...(unpriced.length ? [h('div', { class: 'callout' }, h('p', {}, h('strong', {}, `${unpriced.length} not priced. `),
      'We never guess a price, so you cannot add these to your statement.'))] : []));
  $('#rate-source').replaceChildren(...(scan.currency === 'kes' ? bankSource() : []));
  $('#likely').replaceChildren(...(likely.length ? likely.map(row)
    : [h('li', { class: 'empty' }, 'No likely payments in this period. Try other dates.')]));
  $('#unsure-box').hidden = !unsure.length;
  $('#unsure-title').textContent = `Check these (${unsure.length})`;
  $('#unsure').replaceChildren(...unsure.map(row));
  updateTotal();
}

function toggleAll() {
  const likely = scan.payments.filter((p) => p.suggested);
  const all = likely.every((p) => picked.has(p.id));
  likely.forEach((p) => (all ? picked.delete(p.id) : picked.has(p.id) || picked.set(p.id, '')));
  likely.forEach((p) => fromReceipts.delete(p.id));
  $('#likely').replaceChildren(...likely.map(row));
  updateTotal();
}

async function create(event) {
  event.preventDefault();
  showAlert('');
  for (let current = null; current !== checking;) {  // wait for the pasted receipts to be checked
    current = checking;
    await current;
  }
  if (unfinished) {
    return showAlert('Some signed receipts could not be checked. Paste them again, or remove them, then create your '
      + 'statement.');
  }
  if (!picked.size) return showAlert('Choose at least one payment.');
  if (picked.size > options.max_payments) {
    return showAlert(`A statement can have up to ${options.max_payments} payments. Choose fewer, or a shorter period.`);
  }
  if (!$('#sure').checked) return showAlert('Please tick the box to confirm that these payments are your income.');
  const button = event.submitter || $('#confirm button[type=submit]');
  button.disabled = true;
  try {
    const response = await post('/api/statement', { wallet: scan.wallet, first: scan.first, last: scan.last,
      currency: scan.currency, name: $('#name').value,
      selected: [...picked].map(([id, label]) => ({ id, label, ...(attached.has(id) ? { receipt: attached.get(id) }
        : {}) })) });
    made = { ...(await response.json()), signature: '', link: null };
    renderMade();
    go(3);
  } catch (error) {
    showAlert(error.message);
  } finally {
    button.disabled = false;
  }
}

// ------------------------------------------------------------------------------------- step 3
function renderMade() {
  const { payload, fingerprint, signature } = made;
  $('#sign-box').classList.toggle('good', Boolean(signature));
  $('#sign-box').querySelector('strong').textContent = signature ? 'Signed' : 'Sign it so people can trust it';
  $('#sign-box').querySelector('p').textContent = !signature
    ? 'Your wallet app will ask you to approve a message. It is free and cannot move your money.'
    : made.link ? 'Your statement is signed. Its PDF has a link that checks it, and you can also download the file. '
      + 'Any change to it will fail the check.'
      : 'Your statement is signed. Any change to it will fail the check. Download the file now.';
  $('#sign').hidden = Boolean(signature);
  renderStatement($('#statement'), payload, { fingerprint, link: made.link,
    signed: !signature ? 'No' : made.link ? 'Yes' : 'Yes. Use the file to check it.' });
  renderExtras(payload);
}

function renderExtras(payload) {
  const assets = payload.totals.by_asset.filter((row) => scan.today[row.asset]);
  const complete = assets.length === payload.totals.by_asset.length;
  const now = assets.reduce((sum, row) => sum + Number(row.amount) * Number(scan.today[row.asset]), 0);
  const choose = h('select', { id: 'local', onchange: showLocal }, h('option', { value: '' }, 'Choose a currency'),
    Object.entries(options.today_only).map(([code, name]) => h('option', { value: code }, name)));
  const box = h('div', {}, h('h3', {}, 'For reference'),
    h('p', { class: 'hint' }, 'These use today\'s prices. They are not part of your statement, and they are not what '
      + 'you were paid.'));
  if (complete && assets.length) {
    box.append(h('p', {}, 'If you had kept everything, it would be worth about ',
      h('strong', {}, money(now.toFixed(2), payload.currency)), ' now.'));
  }
  if (payload.currency === 'usd') {
    box.append(h('div', { class: 'field' }, h('label', { for: 'local' }, 'Show the total in another currency, at '
      + 'today\'s rate'), choose), h('p', { id: 'local-total', role: 'status' }));
  }
  box.append(h('p', { class: 'source' }, 'Price data by ',
    h('a', { href: 'https://www.coingecko.com?utm_source=walletslip&utm_medium=referral', rel: 'noopener' },
      'CoinGecko'), payload.currency === 'kes' ? bankSource() : ''));
  $('#extras').replaceChildren(box);
}

async function showLocal(event) {
  const code = event.target.value;
  const target = $('#local-total');
  target.textContent = '';
  if (!code) return;
  try {
    const response = await fetch(`/api/rate/${code}`);
    const answer = await response.json();
    if (!response.ok) throw new Error(answer.error);
    const total = (Number(made.payload.totals.value) * Number(answer.per_usd)).toFixed(2);
    target.textContent = `About ${money(total, code)} at today's rate (1 USD = ${group(answer.per_usd)} `
      + `${code.toUpperCase()}). We do not have past rates for this currency, so this is not its value when `
      + 'you were paid.';
  } catch (error) {
    target.textContent = error.message || 'Today\'s rate is not available. Please try again.';
  }
}

async function sign() {
  showAlert('');
  $('#sign').disabled = true;
  try {
    made.signature = await signMessage(made.payload.wallet, made.message);
    // Older browsers cannot pack a link. The file still works there.
    made.link = await checkLink({ payload: made.payload, signature: made.signature, fingerprint: made.fingerprint },
      location.origin).catch(() => null);
    renderMade();
  } catch (error) {
    showAlert(error.message);
  } finally {
    $('#sign').disabled = false;
  }
}

function save(name, type, text) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = h('a', { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const fileName = (extension) => `walletslip-${made.payload.period.from}-to-${made.payload.period.to}.${extension}`;

function saveFile() {
  save(fileName('json'), 'application/json', JSON.stringify({ payload: made.payload, signature: made.signature,
    fingerprint: made.fingerprint }, null, 2));
}

// Spreadsheets run cells that start with these characters as formulas, so such cells get a leading apostrophe.
export function csvCell(value) {
  const text = String(value);
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text;
  return `"${safe.replaceAll('"', '""')}"`;
}

function saveCsv() {
  const { payload } = made;
  const currency = payload.currency.toUpperCase();
  const kes = payload.currency === 'kes';
  const rows = [['Received (UTC)', 'Label', 'From', 'Asset', 'Amount', `Price (${currency})`, 'Price time (UTC)',
    `Value (${currency})`, 'Price source', 'Transaction',
    ...(kes ? ['Price (USD)', 'CBK rate (KES for 1 USD)', 'CBK rate date'] : []),
    'Invoice (signed receipt)', 'For (signed receipt)', 'Receipt signed by'],
  ...payload.payments.map((p) => [p.received_at, p.label, p.senders.join(' '), p.asset, p.amount, p.price,
    p.price_at, p.value, payload.price_source, p.signature,
    ...(kes ? [p.usd_price, p.rate, p.rate_day] : []),
    p.receipt?.invoice ?? '', p.receipt?.purpose ?? '', p.receipt ? signedBy(p.receipt.signatures) : '']),
  ['Total', '', '', '', '', '', '', payload.totals.value, '', '']];
  save(fileName('csv'), 'text/csv;charset=utf-8', `﻿${rows.map((r) => r.map(csvCell).join(',')).join('\r\n')}`);
}

// ------------------------------------------------------------------------------------- start
async function start() {
  $('#find').addEventListener('submit', find);
  $('#confirm').addEventListener('submit', create);
  $('#toggle').addEventListener('click', toggleAll);
  $('#receipts').addEventListener('change', readReceipts);
  $('#receipts').addEventListener('paste', () => setTimeout(readReceipts, 0));
  $('#stop').addEventListener('click', () => running?.abort());
  $('#sign').addEventListener('click', sign);
  $('#save-file').addEventListener('click', saveFile);
  $('#save-csv').addEventListener('click', saveCsv);
  $('#print').addEventListener('click', () => window.print());
  document.querySelectorAll('[data-restart]').forEach((b) => b.addEventListener('click', restart));
  $('#preset').addEventListener('change', () => { $('#dates').hidden = $('#preset').value !== 'custom'; });
  $('#first').max = $('#last').max = day(new Date());
  // On a phone, signing only works inside a wallet app's own browser, so say so before any work is done.
  if (/Android|iPhone|iPad|iPod/i.test(navigator.userAgent) && !hasWallet()) {
    $('#open-in').replaceChildren('To sign your statement later, open WalletSlip in your wallet app: ',
      ...walletAppLinks(location.href, location.origin).flatMap(([name, href], i) => [i ? ' or ' : '',
        h('a', { href, rel: 'noopener' }, name)]), '. You can still look up payments here.');
    $('#open-in').hidden = false;
  }
  $('#connect').addEventListener('click', async () => {
    showAlert('');
    try {
      $('#wallet').value = (await connectWallet()).address;
      $('#wallet-hint').textContent = 'Your address was added. WalletSlip cannot move your money.';
    } catch (error) {
      showAlert(error.message);
    }
  });
  try {
    const response = await fetch('/api/options');
    if (!response.ok) throw new Error();
    options = await response.json();
    $('#currency').replaceChildren(...Object.entries(options.currencies)
      .map(([code, name]) => h('option', { value: code }, `${name} (${code.toUpperCase()})`)));
    $('#wallet-hint').append(` Supports ${options.assets.map((a) => a.symbol).join(', ')}.`);
    $('#find button[type=submit]').disabled = false;  // a click before this would have reloaded the page
    if (!options.full_history) $('#wallet-hint').append(' Prices go back 365 days.');
  } catch {
    showAlert('Could not load WalletSlip. Please refresh the page.');
    $('#find button[type=submit]').disabled = true;
  }
}

start();
