// Run with: node --test tests/js/receipts.test.mjs
// Signed receipts pasted on the statement page, and the requests that check them. No page is needed: the checks and
// WalletSlip's answers are stand-ins, so every case runs the same way each time.
import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';

import { post, postJson, signedLink } from '../../src/walletslip/static/common.js';
import { MAX_LINKS, RECEIPT_WAIT, UNCHECKED, checkLines, cursorOf, linksIn, matchReceipt, restoreCursor, verdict }
  from '../../src/walletslip/static/receipts.js';

const ORIGIN = 'https://walletslip.example';
const RECEIVER = 'GmaDrppBC7P5ARKV8g3djiwP89vz1jLK23V2GBjuAEGB';
const PAYER = '2KW2XRd9kwqet15Aha2oK3tYvd3nWbTFH1MBiRAv1BE1';
const TX = '5qkp62sixNw64Mq9pcbXgtctxkJor58jC4DcSZGcVgsE291dcwuuZJ7ttfhA39dXL4L3712b5hhF2zP5XW8Vre4S';
const ID = `${TX}:USDC`;
const PAYMENT = { id: ID, signature: TX, asset: 'USDC', amount: '250.5', senders: [PAYER], value: '250.45',
  received_at: '2026-11-11T17:00:00Z', kind: 'payment' };
const SCAN = { wallet: RECEIVER, payments: [PAYMENT] };
const realFetch = globalThis.fetch;

function link(claim = {}, signatures = { to: '4'.repeat(87) }) {
  return signedLink({ claim: { tx: TX, from: PAYER, to: RECEIVER, amount: '250.5', asset: 'USDC', invoice: 'INV-7',
    purpose: 'Logo design', ...claim }, signatures }, 'usd', ORIGIN);
}

afterEach(() => { globalThis.fetch = realFetch; });

// ------------------------------------------------------------------------------------- the cursor
test('a focused checkbox has no cursor, and putting one back never throws', () => {
  const checkbox = { selectionStart: null, selectionEnd: null,
    setSelectionRange() { throw new Error("The input element's type ('checkbox') does not support selection."); } };
  assert.equal(cursorOf(checkbox), null);
  assert.doesNotThrow(() => restoreCursor(checkbox, [1, 1]));
  assert.equal(cursorOf(null), null);
  assert.doesNotThrow(() => restoreCursor(null, [1, 1]));
});

test('a text field keeps its cursor when it is drawn again', () => {
  const typing = { selectionStart: 3, selectionEnd: 5 };
  const again = { selectionStart: 0, setSelectionRange(start, end) { this.set = [start, end]; } };
  restoreCursor(again, cursorOf(typing));
  assert.deepEqual(again.set, [3, 5]);
  const refuses = { selectionStart: 0, setSelectionRange() { throw new Error('no'); } };
  assert.doesNotThrow(() => restoreCursor(refuses, [3, 5]));
});

// ------------------------------------------------------------------------------------- checking pasted links
test('a receipt that passes is attached, and a later link for the same payment replaces the earlier one', async () => {
  const shown = [];
  const done = await checkLines([link(), link({ purpose: 'Logo design, final' })], SCAN, async () => ({ overall: 'both' }),
    () => true, (results) => shown.push(results.map(([kind]) => kind).join()));
  assert.equal(shown[0], 'wait,wait');
  assert.deepEqual(done.results.map(([kind]) => kind), ['note', 'pass']);
  assert.equal(done.attached.size, 1);
  assert.equal(done.attached.get(ID).purpose, 'Logo design, final');
  assert.equal(done.linkFor.get(ID), link({ purpose: 'Logo design, final' }));
  assert.equal(done.unchecked, false);
});

test('a receipt WalletSlip refuses is not attached, and the statement does not wait for it', async () => {
  const refused = async () => { throw Object.assign(new Error('This is not a WalletSlip signed receipt.'), { status: 422 }); };
  let done = await checkLines([link()], SCAN, refused, () => true);
  assert.deepEqual(done.results, [['fail', 'This is not a WalletSlip signed receipt.']]);
  assert.equal(done.attached.size, 0);
  assert.equal(done.unchecked, false);
  const forged = async () => ({ overall: 'problem', checks: [{ name: 'Signed by the receiver', status: 'fail',
    detail: 'This signature does not match.' }] });
  done = await checkLines([link()], SCAN, forged, () => true);
  assert.deepEqual(done.results, [['fail', 'Signed by the receiver: This signature does not match.']]);
  assert.equal(done.unchecked, false);
});

test('a receipt that could not be checked in time says so, and the statement waits for it', async () => {
  for (const check of [
    async () => { throw new Error('WalletSlip took too long to answer. Please try again.'); },
    async () => { throw new Error('Could not reach WalletSlip. Check your internet connection and try again.'); },
    async () => { throw Object.assign(new Error('WalletSlip is busy. Please try again in a minute.'), { status: 503 }); },
    async () => ({ overall: 'incomplete', checks: [] }),
  ]) {
    const done = await checkLines([link()], SCAN, check, () => true);
    assert.equal(done.results[0][0], 'fail');
    assert.match(done.results[0][1], /^Not checked: /);
    assert.equal(done.attached.size, 0);
    assert.equal(done.unchecked, true);
  }
});

test('when the links change while one is being checked, the old check gives nothing', async () => {
  let current = true;
  const done = await checkLines([link()], SCAN, async () => { current = false; return { overall: 'both' }; },
    () => current);
  assert.equal(done, null);
});

test('links that do not match a payment are refused without asking WalletSlip', async () => {
  let asked = 0;
  const check = async () => { asked += 1; return { overall: 'both' }; };
  const unpriced = { ...SCAN, payments: [{ ...PAYMENT, value: null }] };
  const cases = [
    ['not a link', SCAN, /not a link/],
    [`${ORIGIN}/receipt/${TX}`, SCAN, /not a signed receipt/],
    [link({ to: PAYER }), SCAN, /another wallet/],
    [link({ amount: '250.6' }), SCAN, /amount/],
    [link({ from: RECEIVER }), SCAN, /payer in this receipt/],
    [link(), unpriced, /no price/],
  ];
  for (const [line, scan, problem] of cases) {
    assert.match(matchReceipt(line, scan).problem, problem);
    const done = await checkLines([line], scan, check, () => true);
    assert.equal(done.results[0][0], 'fail');
  }
  assert.equal(asked, 0);
});

test('a refusal for a link that is too big is about the link, not a failure to check it', () => {
  assert.deepEqual(verdict({ error: 'That file is too big.', status: 413 }), { wrong: 'That file is too big.',
    unchecked: false });
  assert.deepEqual(verdict({ overall: 'one' }), { wrong: '', unchecked: false });
});

// ------------------------------------------------------------------------------------- a whole paste
const timeout = async () => { throw new Error('WalletSlip took too long to answer. Please try again.'); };

test('after one receipt cannot be checked, the rest are not tried, and all of them wait for a new paste', async () => {
  let calls = 0;
  const done = await checkLines([link(), link({ purpose: 'Logo design, part 2' }), 'not a link'], SCAN,
    async () => { calls += 1; return timeout(); }, () => true);
  assert.equal(calls, 1);
  assert.deepEqual(done.results, [
    ['fail', 'Not checked: WalletSlip took too long to answer. Please try again.'],
    ['fail', 'Not checked: an earlier receipt could not be checked, so we stopped. Paste the links again.'],
    ['fail', 'This is not a link.']]);
  assert.equal(done.unchecked, true);
});

test('a whole paste ends within its time limit, and each receipt gets only the time left', async () => {
  let clock = 0;
  const waits = [];
  const slow = async (_found, wait) => { waits.push(wait); clock += 70_000; return { overall: 'both' }; };
  const lines = ['a', 'b', 'c'].map((part) => link({ purpose: `Logo design ${part}` }));
  const done = await checkLines(lines, SCAN, slow, () => true, () => {}, { budget: 120_000, now: () => clock });
  assert.deepEqual(waits, [RECEIPT_WAIT, 50_000]);
  assert.equal(done.results[2][0], 'fail');
  assert.match(done.results[2][1], /took more than 2 minutes, so we stopped/);
  assert.equal(done.unchecked, true);
});

test('a link already judged is not checked again, but one that could not be checked is', async () => {
  const known = new Map();
  let calls = 0;
  const counted = (answer) => async () => { calls += 1; return answer(); };
  await checkLines([link()], SCAN, counted(async () => ({ overall: 'both' })), () => true, () => {}, { known });
  const again = await checkLines([link()], SCAN, counted(timeout), () => true, () => {}, { known });
  assert.equal(calls, 1);
  assert.equal(again.results[0][0], 'pass');
  assert.equal(again.unchecked, false);
  const other = link({ purpose: 'Something else' });
  await checkLines([other], SCAN, counted(timeout), () => true, () => {}, { known });
  await checkLines([other], SCAN, counted(async () => ({ overall: 'one' })), () => true, () => {}, { known });
  assert.equal(calls, 3);  // "not checked" is never kept, so the second paste asked again
});

test('more receipts than the server checks in a minute get through when pasted again', async () => {
  const known = new Map();
  const lines = Array.from({ length: 40 }, (_, n) => link({ purpose: `Invoice ${n}` }));
  let minute = 0;
  const server = async () => {
    minute += 1;
    if (minute > 30) throw Object.assign(new Error('Too many requests. Please wait a minute.'), { status: 429 });
    return { overall: 'both' };
  };
  const first = await checkLines(lines, SCAN, server, () => true, () => {}, { known });
  assert.equal(first.unchecked, true);
  assert.equal(minute, 31);
  minute = 0;  // a minute later
  const second = await checkLines(lines, SCAN, server, () => true, () => {}, { known });
  assert.equal(second.unchecked, false);
  assert.equal(minute, 10);
});

test('a paste is never cut short: a valid receipt as the last of 200 links is still found', async () => {
  const junk = Array.from({ length: MAX_LINKS - 1 }, (_, n) => `junk-${n}`);
  const pasted = [...junk, `  ${link()}  `].join(String.fromCharCode(10));  // one link a line, as pasted
  const { links: lines, count } = linksIn(pasted, MAX_LINKS);
  assert.equal(lines.length, MAX_LINKS);
  assert.equal(count, MAX_LINKS);
  const done = await checkLines(lines, SCAN, async () => ({ overall: 'both' }), () => true, undefined, { count });
  assert.equal(done.results.length, MAX_LINKS);
  assert.equal(done.results[MAX_LINKS - 1][0], 'pass');
  assert.equal(done.attached.size, 1);
  assert.equal(done.unchecked, false);
  assert.equal(done.why, '');
});

test('a paste longer than a statement can use is refused in one line, and the statement waits', async () => {
  let asked = 0;
  const lines = [...Array.from({ length: MAX_LINKS }, (_, n) => `junk-${n}`), link()];
  const shown = [];
  const done = await checkLines(lines, SCAN, async () => { asked += 1; return { overall: 'both' }; }, () => true,
    (results, changed) => shown.push([results.length, changed]));
  assert.equal(asked, 0);
  assert.deepEqual(shown, [[1, undefined]]);
  assert.equal(done.results.length, 1);
  assert.match(done.results[0][1], /You pasted 201 links, and a statement can use at most 200 signed receipts/);
  assert.equal(done.attached.size, 0);
  assert.equal(done.unchecked, true);
  assert.equal(done.why, done.results[0][1]);
});

test('a huge paste costs no more than a short one, timed from the pasted text', async () => {
  const pasted = Array.from({ length: 100_000 }, (_, n) => `word${n}`).join(' ');
  let drawn = 0;
  let asked = 0;
  const started = Date.now();
  const { links, count } = linksIn(pasted, MAX_LINKS);
  const done = await checkLines(links, SCAN, async () => { asked += 1; return { overall: 'both' }; }, () => true,
    (results) => { drawn += results.length; }, { count });
  assert.ok(Date.now() - started < 1000);
  assert.deepEqual(links, []);  // only counted, never split into a list
  assert.equal(count, 100_000);
  assert.equal(asked, 0);
  assert.equal(drawn, 1);
  assert.match(done.why, /You pasted 100000 links/);
});

test('links are split on any white space; a paste over the limit is only counted; with no limit all are kept', () => {
  const tab = String.fromCharCode(9);
  const newline = String.fromCharCode(10);
  assert.deepEqual(linksIn(''), { links: [], count: 0 });
  assert.deepEqual(linksIn(`  a${newline}${newline}b${tab}c  `), { links: ['a', 'b', 'c'], count: 3 });
  assert.deepEqual(linksIn('a b c', 3), { links: ['a', 'b', 'c'], count: 3 });
  assert.deepEqual(linksIn('a b c d', 3), { links: [], count: 4 });
  const all = Array.from({ length: 1000 }, (_, n) => `w${n}`);
  assert.deepEqual(linksIn(all.join(' ')), { links: all, count: 1000 });  // as when a receipt replaces an older link
});

test('the lines are drawn once, then only the lines that changed', async () => {
  const shown = [];
  const lines = [link(), 'not a link', link({ purpose: 'Logo design, final' })];
  await checkLines(lines, SCAN, async () => ({ overall: 'both' }), () => true,
    (results, changed) => shown.push(changed));
  assert.deepEqual(shown, [undefined, [0], [1], [2, 0]]);  // the last link replaced the first, so both lines changed
});

test('links the time limit does not reach are marked, and the statement waits for them', async () => {
  let clock = 0;
  const lines = Array.from({ length: MAX_LINKS }, (_, n) => link({ purpose: `Invoice ${n}` }));
  const slow = async () => { clock += 1_000; return { overall: 'both' }; };
  const done = await checkLines(lines, SCAN, slow, () => true, () => {}, { budget: 180_000, now: () => clock });
  const reached = done.results.filter(([kind]) => kind !== 'fail').length;
  assert.equal(reached, 180);
  assert.ok(done.results.slice(180).every(([kind, text]) => kind === 'fail' && /took more than 3 minutes/.test(text)));
  assert.equal(done.unchecked, true);
  assert.equal(done.why, UNCHECKED);
});

// ------------------------------------------------------------------------------------- the requests
test('a request that never answers stops at its time limit', { timeout: 5000 }, async () => {
  globalThis.fetch = (_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
  });
  const started = Date.now();
  await assert.rejects(postJson('/api/receipt/check', {}, 50), { message: 'WalletSlip took too long to answer. Please try again.' });
  assert.ok(Date.now() - started < 2000);
});

test('an answer that starts but never finishes stops at the time limit too', { timeout: 5000 }, async () => {
  globalThis.fetch = (_url, { signal }) => Promise.resolve({ ok: true, status: 200,
    json: () => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    }) });
  await assert.rejects(postJson('/api/receipt/check', {}, 50), /took too long/);
});

test('an answer in time is returned, and a refusal carries its message and status', async () => {
  globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ overall: 'both' }) });
  assert.deepEqual(await postJson('/api/receipt/check', {}, 1000), { overall: 'both' });
  globalThis.fetch = async () => ({ ok: false, status: 422, json: async () => ({ error: 'Bad link.' }) });
  await assert.rejects(postJson('/api/receipt/check', {}, 1000), (error) => error.message === 'Bad link.'
    && error.status === 422);
  globalThis.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await assert.rejects(postJson('/api/receipt/check', {}, 1000), (error) => /Could not reach/.test(error.message)
    && error.status === undefined);
});

test('a request with no time limit can still be stopped by its caller, as a scan is', async () => {
  const stop = new AbortController();
  let given = null;
  globalThis.fetch = (_url, { signal }) => {
    given = signal;
    return new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
    });
  };
  const running = post('/api/scan', {}, stop.signal);
  assert.equal(given, stop.signal);  // the caller's own signal, so it can also stop the answer being read later
  stop.abort();
  await assert.rejects(running, { name: 'AbortError' });
});

test('a link with broken percent signs is refused on its own line, and the other links are still checked', async () => {
  const broken = 'https://wslip.sayaricyber.co.ke/receipt/%E0%A4%A';
  assert.match(matchReceipt(broken, SCAN).problem, /damaged/);
  assert.doesNotThrow(() => matchReceipt(link().replace('purpose=', 'purpose=%E0%A4%A'), SCAN));
  const done = await checkLines([broken, link()], SCAN, async () => ({ overall: 'both' }), () => true);
  assert.deepEqual(done.results.map(([kind]) => kind), ['fail', 'pass']);
  assert.equal(done.attached.size, 1);
  assert.equal(done.unchecked, false);  // refused, not left unchecked: the statement can be made without it
  assert.equal(done.why, '');
});

test('whatever goes wrong reading one link stays with that link, and the others are still checked', async () => {
  let first = true;
  const scan = {
    wallet: SCAN.wallet,
    get payments() {  // fails once, standing in for any mistake met while reading a link
      if (first) {
        first = false;
        throw new Error('unexpected');
      }
      return SCAN.payments;
    },
  };
  const done = await checkLines([link(), link({ purpose: 'Logo design, final' })], scan,
    async () => ({ overall: 'both' }), () => true);
  assert.equal(done.results[0][0], 'fail');
  assert.match(done.results[0][1], /^Not checked: /);
  assert.equal(done.results[1][0], 'pass');
  assert.equal(done.attached.size, 1);
  assert.equal(done.unchecked, true);  // not judged, so the statement waits until it is pasted again or removed
  assert.equal(done.why, UNCHECKED);
});
