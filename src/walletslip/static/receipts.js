// Signed receipts pasted on the statement page: which payment each link is for, what WalletSlip's check of it means,
// and the cursor of a field being typed in while the list is drawn again. Nothing here touches the page, so it can be
// tested on its own.
import { base, group, signedBy, signedFrom, when } from './common.js';

export const RECEIPT_WAIT = 60_000;   // milliseconds to wait for WalletSlip to check one receipt
export const BATCH_WAIT = 180_000;    // and for all the receipts pasted at once
export const MAX_LINKS = 200;         // the most payments a statement can have, so the most receipts it can use
export const UNCHECKED = 'Some signed receipts could not be checked. Paste them again, or remove them, then create '
  + 'your statement.';

// The links in what was pasted, one for each word, and how many there are. A paste is never cut short: a receipt after
// the cut would be missed while the statement went ahead. A paste of more than `most` links is refused whole instead
// (see checkLines), so its links are only counted, never put in a list: an enormous paste must not make an enormous
// list. With no limit, as when a receipt's link replaces its payment's older one, every link is kept.
export function linksIn(text, most = Infinity) {
  const links = [];
  let count = 0;
  for (const [word] of String(text).matchAll(/\S+/g)) {
    count += 1;
    if (count <= most) links.push(word);
  }
  return { links: count > most ? [] : links, count };
}

export function receiptWords(receipt) {
  return `Signed receipt: ${receipt.invoice ? `invoice ${receipt.invoice}, ` : ''}for "${receipt.purpose}", signed `
    + `by ${signedBy(receipt.signatures)}.`;
}

// A signed receipt's link, matched to a payment in this scan. Returns { problem } or { payment, found }.
export function matchReceipt(line, scan) {
  let url;
  try {
    url = new URL(line.trim());
  } catch {
    return { problem: 'This is not a link.' };
  }
  let path;
  try {
    path = decodeURIComponent(url.pathname);
  } catch {  // broken percent signs, such as "%E0%A4%A"
    return { problem: 'This link is damaged. Copy it again from the payment\'s receipt.' };
  }
  const tx = path.startsWith(`${base()}/receipt/`)
    && path.slice(base().length).match(/^\/receipt\/([1-9A-HJ-NP-Za-km-z]{80,90})$/)?.[1];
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

// What WalletSlip's answer about one receipt means. `wrong` is what to show when the receipt is not attached, and
// `unchecked` says the receipt itself was not judged: WalletSlip or Solana could not answer in time, so it should be
// pasted again rather than left out. Only a receipt whose every signature matches is attached.
export function verdict(answer) {
  if (answer.error) {
    const judged = answer.status === 422 || answer.status === 413;  // WalletSlip read the link and refused it
    return { wrong: judged ? answer.error : `Not checked: ${answer.error}`, unchecked: !judged };
  }
  if (answer.overall === 'both' || answer.overall === 'one') return { wrong: '', unchecked: false };
  if (answer.overall === 'incomplete') {
    return { wrong: 'Not checked: Solana could not be read just now. Paste it again in a minute.', unchecked: true };
  }
  const failed = (answer.checks || []).find((c) => c.status === 'fail');
  return { wrong: failed ? `${failed.name}: ${failed.detail}` : 'This receipt did not pass its check.', unchecked: false };
}

// Checks pasted links one after another. `check(found)` asks WalletSlip about one receipt: it gives the answer, or
// throws an Error with the reason (and the HTTP status, if WalletSlip answered). `isCurrent()` says whether these are
// still the links pasted: if they changed while one was being checked, this gives null. `show(results, changed)` draws
// the lines: all of them first (changed is undefined), then only the lines each step changed, so a long paste is
// drawn once, not once a link. A later link for the same payment replaces an earlier one.
//
// However many links are pasted, this ends within `budget` milliseconds: `check(found, wait)` is told how long it may
// take, at most RECEIPT_WAIT and never more than is left. At the first receipt that cannot be checked (too slow, or
// WalletSlip or Solana busy) the rest are not tried: they would most likely fail the same way, one minute each. They
// all say "Not checked", so the statement waits until they are pasted again. `known` keeps WalletSlip's answers that
// judged a link, by link: a link pasted again is not checked again, so each paste gets further, even past the
// server's limit of requests a minute.
//
// A statement can use at most `most` signed receipts, one for each payment, so a paste of more links is not checked
// at all: one line says so, and nothing is left out quietly. `count` is how many links were pasted, when `lines` does
// not hold them all (see linksIn). `why` is what the statement says while it waits, or ''.
export async function checkLines(lines, scan, check, isCurrent, show = () => {},
  { budget = BATCH_WAIT, now = () => Date.now(), known = new Map(), most = MAX_LINKS, count = lines.length } = {}) {
  const attached = new Map();  // payment id -> { from, invoice, purpose, signatures }
  const linkFor = new Map();   // payment id -> the link its receipt came from
  const lineOf = new Map();    // payment id -> the line its receipt came from
  if (count > most) {
    const why = `You pasted ${count} links, and a statement can use at most ${most} signed receipts, one for each `
      + 'payment. Paste fewer links, then try again.';
    const results = [['fail', why]];
    show(results);
    return { results, attached, linkFor, unchecked: true, why };
  }
  const results = lines.map(() => ['wait', 'Checking this receipt…']);
  const started = now();
  let unchecked = false;
  let stopped = '';            // why the rest of the links are not checked
  show(results);
  for (const [i, line] of lines.entries()) {
    let read;
    try {
      read = matchReceipt(line, scan);
    } catch {
      // Whatever goes wrong reading one link stays with that link: it is not checked, and the others still are.
      results[i] = ['fail', 'Not checked: we could not read this link. Paste it again, or remove it.'];
      unchecked = true;
      show(results, [i]);
      continue;
    }
    const { problem, payment, found } = read;
    const left = budget - (now() - started);
    const changed = [i];
    if (problem) {
      results[i] = ['fail', problem];
    } else if (!known.has(line.trim()) && (stopped || left <= 0)) {
      stopped ||= `checking the receipts took more than ${Math.round(budget / 60_000)} minutes, so we stopped.`;
      results[i] = ['fail', `Not checked: ${stopped} Paste the links again.`];
      unchecked = true;
    } else {
      let answer = known.get(line.trim());
      if (!answer) {
        try {
          answer = await check(found, Math.min(RECEIPT_WAIT, left));
        } catch (error) {
          answer = { error: error.message, status: error.status };
        }
        if (!isCurrent()) return null;
      }
      const judged = verdict(answer);
      if (judged.unchecked) {
        unchecked = true;
        stopped ||= 'an earlier receipt could not be checked, so we stopped.';
      } else {
        known.set(line.trim(), answer);
      }
      if (judged.wrong) {
        results[i] = ['fail', judged.wrong];
      } else {
        const { claim, signatures } = found;
        if (lineOf.has(payment.id)) {
          results[lineOf.get(payment.id)] = ['note', 'Replaced by a later link for the same payment.'];
          changed.push(lineOf.get(payment.id));
        }
        lineOf.set(payment.id, i);
        linkFor.set(payment.id, line.trim());
        attached.set(payment.id, { from: claim.from, invoice: claim.invoice, purpose: claim.purpose,
          signatures: { to: signatures.to || '', from: signatures.from || '' } });
        results[i] = ['pass', `${when(payment.received_at)}, ${group(payment.amount)} ${payment.asset}: `
          + receiptWords(attached.get(payment.id))];
      }
    }
    show(results, changed);
  }
  return { results, attached, linkFor, unchecked, why: unchecked ? UNCHECKED : '' };
}

// Where the cursor is in a field being typed in, so it can be put back after the list is drawn again. Only fields
// that hold text have one: a checkbox has selectionStart too, but it is null, and asking a checkbox to select text
// throws.
export function cursorOf(element) {
  return typeof element?.selectionStart === 'number' ? [element.selectionStart, element.selectionEnd] : null;
}

export function restoreCursor(element, where) {
  if (!where || typeof element?.selectionStart !== 'number') return;
  try {
    element.setSelectionRange(...where);
  } catch {
    // this field cannot hold a cursor after all: keeping the focus is enough
  }
}
