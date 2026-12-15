// Run with: node --test tests/js/link.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Checks, LINK_LIMIT, MAX_BYTES, checkLink, fromAddress, linkInPdf, pack, unpack }
  from '../../src/walletslip/static/link.js';
import { walletAppLinks } from '../../src/walletslip/static/wallet.js';

const statement = {
  payload: { wallet: '7Np41oeYqPefeNQEHSv1UDhYrehxin3NStELsSKCT4K2', currency: 'kes', name: 'Amina Otieno',
    payments: Array.from({ length: 12 }, (_, i) => ({ signature: `sig${i}`.padEnd(88, 'x'), amount: `${i}.5`,
      asset: 'USDC', label: 'Logo design – Nairobi ☕' })) },
  signature: 'c2lnbmF0dXJl', fingerprint: 'ab'.repeat(32),
};

test('a statement comes back exactly as it went in, including any text', async () => {
  const packed = await pack(statement);
  assert.match(packed, /^[A-Za-z0-9_-]+$/);
  assert.deepEqual(await unpack(packed), statement);
});

test('the link points at the Check page and carries the statement after the #', async () => {
  const link = await checkLink(statement, 'https://walletslip.example');
  assert.ok(link.startsWith('https://walletslip.example/verify#s='));
  assert.deepEqual(await unpack(fromAddress(new URL(link).hash)), statement);
  assert.equal(fromAddress('#other'), null);
  assert.equal(fromAddress(''), null);
});

test('a statement too long for a link gets none, so the file is used instead', async () => {
  const noisy = { ...statement, payload: { ...statement.payload,
    payments: Array.from({ length: 2000 }, () => ({ signature: crypto.randomUUID() + crypto.randomUUID() })) } };
  assert.ok((await pack(noisy)).length > LINK_LIMIT);
  assert.equal(await checkLink(noisy, 'https://walletslip.example'), null);
});

test('a damaged, changed or cut link is refused with a plain message', async () => {
  const packed = await pack(statement);
  for (const bad of [packed.slice(0, packed.length / 2), `${packed}!`, 'not base64 at all', '', 'x'.repeat(LINK_LIMIT + 1),
    `A${packed.slice(1)}`]) {
    await assert.rejects(unpack(bad), /damaged or incomplete/, bad.slice(0, 20));
  }
});

test('a link that would unpack into something huge is refused', async () => {
  const stream = new Blob([new Uint8Array(MAX_BYTES * 3)]).stream().pipeThrough(new CompressionStream('deflate-raw'));
  const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
  const bomb = btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
  assert.ok(bomb.length < LINK_LIMIT);
  await assert.rejects(unpack(bomb), /damaged or incomplete/);
});

test('wallet app links use each app\'s official browse address, with the page encoded', () => {
  const [[phantom, a], [solflare, b]] = walletAppLinks('https://walletslip.example/?x=1&y=2', 'https://walletslip.example');
  assert.equal(phantom, 'Phantom');
  assert.equal(a, 'https://phantom.app/ul/browse/https%3A%2F%2Fwalletslip.example%2F%3Fx%3D1%26y%3D2?ref=https%3A%2F%2Fwalletslip.example');
  assert.equal(solflare, 'Solflare');
  assert.equal(b, 'https://solflare.com/ul/v1/browse/https%3A%2F%2Fwalletslip.example%2F%3Fx%3D1%26y%3D2?ref=https%3A%2F%2Fwalletslip.example');
});

test("a link's check ends when the address stops holding a statement; a file's check does not", () => {
  const checks = new Checks();
  assert.equal(checks.unlink(), false);  // nothing checked yet
  const first = checks.start(true);
  const second = checks.start(true);     // a newer link replaces an older one
  assert.equal(checks.current(first), false);
  assert.equal(checks.current(second), true);
  assert.equal(checks.unlink(), true);   // Back, or the address edited: the link's check is dropped
  assert.equal(checks.current(second), false);
  assert.equal(checks.unlink(), false);  // and only once
  checks.start(true);
  const file = checks.start(false);      // a file chosen after a link replaces the link's check
  assert.equal(checks.unlink(), false);  // so the address changing then leaves the file's check alone
  assert.equal(checks.current(file), true);
});

test('the check link is read from inside a PDF, as browsers write it, escaped or in hex', async () => {
  const link = await checkLink(statement, 'https://walletslip.example/devnet');
  const packed = fromAddress(link.slice(link.indexOf('#')));
  const hex = [...link].map((c) => c.charCodeAt(0).toString(16).padStart(2, '0')).join('');
  const pdf = (uri) => `%PDF-1.4\n1 0 obj\n<< /Type /Annot /Subtype /Link /A << /S /URI /URI ${uri} >> >>\nendobj\n%%EOF`;
  assert.equal(linkInPdf(pdf(`(${link})`)), packed);
  assert.equal(linkInPdf(pdf(`<${hex}>`)), packed);
  assert.equal(linkInPdf(pdf(`(${link.replace('verify', 'ver\\\nify').replace('#', '\\043')})`)), packed);
  assert.deepEqual(await unpack(linkInPdf(pdf(`(${link})`))), statement);
  // other links in the PDF are not check links, and a PDF with none gives nothing
  assert.equal(linkInPdf(pdf('(https://explorer.solana.com/tx/abc\\(1\\))')), null);
  assert.equal(linkInPdf('%PDF-1.4 no links here'), null);
});

