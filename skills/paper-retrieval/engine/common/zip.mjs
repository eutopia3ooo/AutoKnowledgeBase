import { inflateRawSync, gunzipSync } from 'node:zlib';

const EOCD_SIG = 0x06054b50;
const CD_SIG = 0x02014b50;
const LFH_SIG = 0x04034b50;

const MAX_ENTRY_BYTES = 50 * 1024 * 1024;
const MAX_TOTAL_BYTES = 200 * 1024 * 1024;

function sanitizeEntryName(name) {
  const normalized = String(name || '').replaceAll('\\', '/').replace(/^\/+/, '');
  if (!normalized || normalized.includes('\0')) return null;
  const parts = normalized.split('/');
  if (parts.some(p => p === '..')) return null;
  return normalized;
}

export class ZipArchive {
  constructor(buffer) {
    this.buffer = Buffer.isBuffer(buffer) ? buffer : Buffer.from(buffer);
    this.entries = new Map();
    this._parse();
  }

  _parse() {
    const buf = this.buffer;
    const minEocd = Math.max(0, buf.length - 65557);
    let eocdOffset = -1;
    for (let i = buf.length - 22; i >= minEocd; i--) {
      if (buf.readUInt32LE(i) === EOCD_SIG) {
        eocdOffset = i;
        break;
      }
    }
    if (eocdOffset < 0) throw new Error('Invalid ZIP archive: end-of-central-directory record not found.');

    const entryCount = buf.readUInt16LE(eocdOffset + 10);
    const cdSize = buf.readUInt32LE(eocdOffset + 12);
    const cdOffset = buf.readUInt32LE(eocdOffset + 16);
    if (cdOffset + cdSize > buf.length) throw new Error('Invalid ZIP archive: central directory out of bounds.');

    let cursor = cdOffset;
    for (let i = 0; i < entryCount && cursor + 46 <= buf.length; i++) {
      if (buf.readUInt32LE(cursor) !== CD_SIG) break;
      const flags = buf.readUInt16LE(cursor + 8);
      const method = buf.readUInt16LE(cursor + 10);
      const compressedSize = buf.readUInt32LE(cursor + 20);
      const uncompressedSize = buf.readUInt32LE(cursor + 24);
      const nameLen = buf.readUInt16LE(cursor + 28);
      const extraLen = buf.readUInt16LE(cursor + 30);
      const commentLen = buf.readUInt16LE(cursor + 32);
      const localHeaderOffset = buf.readUInt32LE(cursor + 42);
      const encoding = (flags & 0x0800) ? 'utf8' : 'utf8';
      const rawName = buf.subarray(cursor + 46, cursor + 46 + nameLen).toString(encoding);
      cursor += 46 + nameLen + extraLen + commentLen;

      const name = sanitizeEntryName(rawName);
      if (!name || name.endsWith('/')) continue;
      this.entries.set(name, {
        name,
        method,
        compressedSize,
        uncompressedSize,
        localHeaderOffset,
      });
    }
  }

  list() {
    return [...this.entries.keys()];
  }

  has(name) {
    return this.entries.has(sanitizeEntryName(name));
  }

  readBuffer(name, { maxBytes = MAX_ENTRY_BYTES } = {}) {
    const clean = sanitizeEntryName(name);
    const entry = clean ? this.entries.get(clean) : null;
    if (!entry) return null;
    if (entry.uncompressedSize > maxBytes) {
      throw new Error(`ZIP entry exceeds size limit (${maxBytes} bytes): ${clean}`);
    }
    const buf = this.buffer;
    const lh = entry.localHeaderOffset;
    if (lh + 30 > buf.length || buf.readUInt32LE(lh) !== LFH_SIG) {
      throw new Error(`Invalid ZIP local header for entry: ${clean}`);
    }
    const nameLen = buf.readUInt16LE(lh + 26);
    const extraLen = buf.readUInt16LE(lh + 28);
    const dataStart = lh + 30 + nameLen + extraLen;
    const dataEnd = dataStart + entry.compressedSize;
    if (dataEnd > buf.length) throw new Error(`ZIP entry data out of bounds: ${clean}`);
    const slice = buf.subarray(dataStart, dataEnd);
    if (entry.method === 0) return Buffer.from(slice);
    if (entry.method === 8) return inflateRawSync(slice, { maxOutputLength: maxBytes });
    throw new Error(`Unsupported ZIP compression method (${entry.method}) for entry: ${clean}`);
  }

  readText(name, options) {
    const data = this.readBuffer(name, options);
    return data ? data.toString('utf8') : null;
  }
}

export function readZip(buffer) {
  return new ZipArchive(buffer);
}

// Parse POSIX ustar / GNU tar archives (optionally gzipped), used for arXiv e-print source bundles.
export function extractTarGz(buffer, { maxFiles = 200, maxTotalBytes = MAX_TOTAL_BYTES } = {}) {
  let tar = Buffer.isBuffer(buffer) ? buffer : Buffer.from(buffer);
  if (tar.length >= 2 && tar[0] === 0x1f && tar[1] === 0x8b) {
    tar = gunzipSync(tar, { maxOutputLength: maxTotalBytes });
  }
  const files = new Map();
  let offset = 0;
  let totalRead = 0;
  while (offset + 512 <= tar.length && files.size < maxFiles) {
    const header = tar.subarray(offset, offset + 512);
    if (header.every(b => b === 0)) break;
    const rawName = header.subarray(0, 100).toString('utf8').replace(/\0.*$/, '');
    const prefix = header.subarray(345, 500).toString('utf8').replace(/\0.*$/, '');
    const sizeText = header.subarray(124, 136).toString('ascii').replace(/\0.*$/, '').trim();
    const typeFlag = String.fromCharCode(header[156]);
    const size = parseInt(sizeText || '0', 8);
    offset += 512;
    if (!Number.isFinite(size) || size < 0 || offset + size > tar.length) break;
    const fullName = sanitizeEntryName(prefix ? `${prefix}/${rawName}` : rawName);
    if (fullName && (typeFlag === '0' || typeFlag === '\0' || typeFlag === '')) {
      totalRead += size;
      if (totalRead > maxTotalBytes) break;
      files.set(fullName, Buffer.from(tar.subarray(offset, offset + size)));
    }
    offset += Math.ceil(size / 512) * 512;
  }
  return files;
}
