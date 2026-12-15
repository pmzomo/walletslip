// A check link carries a whole signed statement after the "#", compressed. Whoever opens it, from the PDF or a message,
// sees the Check page check it straight away, with no file to download. Browsers never send the part after "#" to a
// server. The Check page then sends the statement to be checked, exactly as it does with a file, and nothing is saved.

export const LINK_LIMIT = 60_000;  // characters after "#s=". A longer statement is checked with its file instead
export const MAX_BYTES = 900_000;  // the same size limit as a file

function toBase64Url(bytes) {
  let text = '';
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
}

function fromBase64Url(text) {
  const plain = atob(text.replaceAll('-', '+').replaceAll('_', '/'));
  return Uint8Array.from(plain, (c) => c.charCodeAt(0));
}

export async function pack(statement) {
  const stream = new Blob([JSON.stringify(statement)]).stream().pipeThrough(new CompressionStream('deflate-raw'));
  return toBase64Url(new Uint8Array(await new Response(stream).arrayBuffer()));
}

// Never trust a link: it may be cut short, changed, or made to unpack into something huge.
export async function unpack(text) {
  const damaged = new Error('This check link is damaged or incomplete. Ask for the file that ends in .json instead.');
  if (typeof text !== 'string' || !/^[A-Za-z0-9_-]+$/.test(text) || text.length > LINK_LIMIT) throw damaged;
  const parts = [];
  let size = 0;
  try {
    const reader = new Blob([fromBase64Url(text)]).stream().pipeThrough(new DecompressionStream('deflate-raw'))
      .getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > MAX_BYTES) {
        await reader.cancel();
        throw new Error('too big');
      }
      parts.push(value);
    }
    const bytes = new Uint8Array(size);
    let at = 0;
    for (const part of parts) {
      bytes.set(part, at);
      at += part.length;
    }
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
  } catch {
    throw damaged;
  }
}

// The link for a signed statement, or null when the statement is too long for a link.
export async function checkLink(statement, origin) {
  const packed = await pack(statement);
  return packed.length > LINK_LIMIT ? null : `${origin}/verify#s=${packed}`;
}

// The packed statement in a Check page address, or null when there is none.
// The statement in a check link written into a PDF, or null. Browsers save a link's address in the PDF as a plain
// "/URI" entry, so it can be read without a PDF library. Takes the PDF's bytes as text, one character per byte.
export function linkInPdf(text) {
  const found = [];
  for (const [, raw] of text.matchAll(/\/URI\s*\(((?:\\[\s\S]|[^\\)])*)\)/g)) found.push(pdfString(raw));
  for (const [, hex] of text.matchAll(/\/URI\s*<([0-9A-Fa-f\s]*)>/g)) found.push(hexString(hex));
  for (const url of found) {
    const at = url.indexOf('/verify#s=');
    if (at >= 0) return url.slice(at + '/verify#s='.length);
  }
  return null;
}

const ESCAPES = { n: '\n', r: '\r', t: '\t', b: '\b', f: '\f', '\n': '', '\r': '' };
function pdfString(raw) {
  return raw.replace(/\\([0-7]{1,3}|[\s\S])/g, (_, c) => (/^[0-7]/.test(c) ? String.fromCharCode(parseInt(c, 8))
    : ESCAPES[c] ?? c));
}

function hexString(hex) {
  const digits = hex.replace(/\s/g, '');
  let text = '';
  for (let i = 0; i < digits.length; i += 2) text += String.fromCharCode(parseInt(digits.slice(i, i + 2).padEnd(2, '0'), 16));
  return text;
}

export function fromAddress(hash) {
  return typeof hash === 'string' && hash.startsWith('#s=') ? hash.slice(3) : null;
}

// Which check the Check page shows. A newer file or link replaces an older check, whose answer is then dropped. A
// check that came from a link also ends when the address stops holding a statement (Back, or the address edited), so
// its answer never lands on a page that no longer asks for it.
export class Checks {
  #latest = 0;
  #fromLink = false;

  start(fromLink) {
    this.#latest += 1;
    this.#fromLink = fromLink;
    return this.#latest;
  }

  current(id) {
    return id === this.#latest;
  }

  // The address no longer holds a statement. True when the check on the page came from a link: it is dropped, and the
  // page should be cleared. A file's check has nothing to do with the address, so it stays.
  unlink() {
    if (!this.#fromLink) return false;
    this.start(false);
    return true;
  }
}
