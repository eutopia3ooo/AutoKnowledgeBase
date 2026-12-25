import { lookup } from 'node:dns/promises';
import { isIP } from 'node:net';

const DEFAULT_UA='auto-knowledge-base/1.0.3';
const MAX_REDIRECTS=5;

function isPrivateIp(ip) {
  if (!ip) return true;
  const clean = ip.replace(/^::ffff:/i, '');
  if (clean === '::1' || clean === '::' || /^fe[89ab][0-9a-f]:/i.test(clean) || /^f[cd][0-9a-f]{2}:/i.test(clean)) {
    return true;
  }
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(clean);
  if (!v4) return false;
  const [a, b] = [Number(v4[1]), Number(v4[2])];
  if (a === 0 || a === 10 || a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  return false;
}

export async function assertSafeUrl(rawUrl, { allowPrivate = false } = {}) {
  const parsed = new URL(rawUrl);
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error(`Unsupported URL protocol: ${parsed.protocol}`);
  }
  if (parsed.username || parsed.password) {
    throw new Error('URLs with embedded credentials are not allowed.');
  }
  if (allowPrivate) return parsed;
  const host = parsed.hostname.replace(/^\[|\]$/g, '').toLowerCase();
  if (host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local')) {
    throw new Error(`Refused to access local host: ${host}`);
  }
  if (isIP(host)) {
    if (isPrivateIp(host)) throw new Error(`Refused to access private IP: ${host}`);
    return parsed;
  }
  try {
    const records = await lookup(host, { all: true });
    if (records.some(r => isPrivateIp(r.address))) {
      throw new Error(`Refused to access host resolving to private IP: ${host}`);
    }
  } catch (error) {
    throw error;
  }
  return parsed;
}

export async function safeFetch(url, {
  headers = {},
  timeoutMs = 25000,
  maxBytes = 32 * 1024 * 1024,
  signal,
  allowPrivate = false,
  fetchImpl = fetch,
} = {}) {

  let current = (await assertSafeUrl(url, { allowPrivate })).href;
  const combinedSignal = signal
    ? AbortSignal.any([signal, AbortSignal.timeout(timeoutMs)])
    : AbortSignal.timeout(timeoutMs);

  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    const response = await fetchImpl(current, {
      method: 'GET',
      redirect: 'manual',
      headers: { 'User-Agent': DEFAULT_UA, ...headers },
      signal: combinedSignal,
    });
    if (response.status >= 300 && response.status < 400 && response.headers.get('location')) {
      const nextUrl = new URL(response.headers.get('location'), current).href;
      current = (await assertSafeUrl(nextUrl, { allowPrivate })).href;
      continue;
    }
    const declaredLength = Number(response.headers.get('content-length') || 0);
    if (declaredLength > maxBytes) {
      throw new Error(`Response exceeds size limit (${maxBytes} bytes).`);
    }
    const chunks = [];
    let total = 0;
    if (response.body) {
      for await (const chunk of response.body) {
        total += chunk.length;
        if (total > maxBytes) throw new Error(`Response stream exceeded size limit (${maxBytes} bytes).`);
        chunks.push(chunk);
      }
    } else if (typeof response.arrayBuffer === 'function') {
      const ab = Buffer.from(await response.arrayBuffer());
      if (ab.length > maxBytes) throw new Error(`Response exceeded size limit (${maxBytes} bytes).`);
      chunks.push(ab);
    }
    const buffer = Buffer.concat(chunks);
    return {
      ok: response.ok,
      status: response.status,
      url: response.url || current,
      headers: response.headers,
      buffer,
      text: () => buffer.toString('utf8'),
      json: () => JSON.parse(buffer.toString('utf8')),
    };
  }
  throw new Error('Too many HTTP redirects.');
}

export async function fetchJson(url, options = {}) {
  const res = await safeFetch(url, {
    ...options,
    headers: { Accept: 'application/json', ...(options.headers || {}) },
  });
  if (!res.ok) {
    const err = new Error(`HTTP ${res.status} for ${url}`);
    err.status = res.status;
    err.body = res.text().slice(0, 500);
    throw err;
  }
  return { url: res.url, status: res.status, headers: res.headers, data: res.json() };
}

export async function fetchText(url, options = {}) {
  const res = await safeFetch(url, options);
  if (!res.ok) {
    const err = new Error(`HTTP ${res.status} for ${url}`);
    err.status = res.status;
    err.body = res.text().slice(0, 500);
    throw err;
  }
  return { url: res.url, status: res.status, headers: res.headers, text: res.text() };
}

export async function fetchBuffer(url, options = {}) {
  const res = await safeFetch(url, options);
  if (!res.ok) {
    const err = new Error(`HTTP ${res.status} for ${url}`);
    err.status = res.status;
    throw err;
  }
  return { url: res.url, status: res.status, headers: res.headers, buffer: res.buffer };
}
