import { existsSync } from 'node:fs';
import { resolve } from 'node:path';

const ARXIV_NEW = /\b(\d{4}\.\d{4,5})(v\d+)?\b/i;
const ARXIV_OLD = /\b([a-z-]+(?:\.[a-z-]+)?\/\d{7})(v\d+)?\b/i;
const DOI_RE = /\b(10\.\d{4,9}\/[-._;()/:A-Za-z0-9]+)\b/;

export function parsePaperIdentifier(input = {}) {
  if (input.filePath) {
    const filePath = resolve(input.filePath);
    if (!existsSync(filePath)) throw new Error(`Local PDF file not found: ${filePath}`);
    return { kind: 'local_pdf', filePath };
  }
  const raw = String(input.arxivId || input.doi || input.url || input.id || '').trim();
  if (!raw) throw new Error('Provide one of arxivId, doi, url, or filePath.');

  // Local path passed via url/id
  if (!/^https?:\/\//i.test(raw) && /\.pdf$/i.test(raw) && existsSync(resolve(raw))) {
    return { kind: 'local_pdf', filePath: resolve(raw) };
  }

  // arXiv URL or ID
  if (/arxiv\.org/i.test(raw) || /^arxiv:/i.test(raw) || input.arxivId) {
    const cleaned = raw.replace(/^arxiv:/i, '').replace(/\.pdf$/i, '').split('?')[0].split('#')[0];
    const mNew = ARXIV_NEW.exec(cleaned);
    if (mNew) {
      return {
        kind: 'arxiv',
        baseId: mNew[1],
        version: mNew[2] ? mNew[2].toLowerCase() : null,
        fullId: `${mNew[1]}${mNew[2] ? mNew[2].toLowerCase() : ''}`,
      };
    }
    const mOld = ARXIV_OLD.exec(cleaned);
    if (mOld) {
      return {
        kind: 'arxiv',
        baseId: mOld[1],
        version: mOld[2] ? mOld[2].toLowerCase() : null,
        fullId: `${mOld[1]}${mOld[2] ? mOld[2].toLowerCase() : ''}`,
      };
    }
  }

  // Bare arXiv ID without prefix
  if (/^\d{4}\.\d{4,5}(?:v\d+)?$/i.test(raw)) {
    const m = ARXIV_NEW.exec(raw);
    return {
      kind: 'arxiv',
      baseId: m[1],
      version: m[2] ? m[2].toLowerCase() : null,
      fullId: `${m[1]}${m[2] ? m[2].toLowerCase() : ''}`,
    };
  }

  // OpenAlex ID
  if (/^W\d+$/i.test(raw) || /openalex\.org\/(W\d+)/i.test(raw)) {
    const id = (/W\d+/i.exec(raw)?.[0] || raw).toUpperCase();
    return { kind: 'openalex', openAlexId: id };
  }

  // DOI
  const doiMatch = DOI_RE.exec(raw.replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '').replace(/^doi:/i, ''));
  if (doiMatch) {
    const doi = doiMatch[1].replace(/[.,;)\]]+$/, '');
    return { kind: 'doi', doi };
  }

  // Direct PDF or web URL
  if (/^https?:\/\//i.test(raw)) {
    return { kind: 'url', url: raw };
  }

  throw new Error(`Unrecognized paper identifier: ${raw}. Use an arXiv ID/URL, DOI, OpenAlex ID, PDF URL, or local filePath.`);
}

export function extractIdsFromCitation(text) {
  const doi = DOI_RE.exec(text)?.[1]?.replace(/[.,;)\]]+$/, '') || null;
  const arxiv = (/arxiv[:\s/]+(\d{4}\.\d{4,5}(?:v\d+)?)/i.exec(text)?.[1])
    || (/arxiv\.org\/(?:abs|pdf|html)\/(\d{4}\.\d{4,5}(?:v\d+)?)/i.exec(text)?.[1])
    || null;
  const url = /(https?:\/\/[^\s)>"']+)/i.exec(text)?.[1]?.replace(/[.,;)]+$/, '') || null;
  return { ...(arxiv ? { arxivId: arxiv } : {}), ...(doi ? { doi } : {}), ...(url ? { url } : {}) };
}
