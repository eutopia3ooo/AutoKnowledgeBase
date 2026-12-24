import { gunzipSync } from 'node:zlib';
import { extractTarGz } from '../common/zip.mjs';
import { createHash } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';
import { fetchBuffer, fetchJson, fetchText } from '../common/http.mjs';
import { TOOLS_ROOT } from '../registry.mjs';

const DEFAULT_DOWNLOAD_DIR = join(TOOLS_ROOT, '.state', 'paper', 'downloads');

function normalizeTitle(s) {
  return String(s || '')
    .toLowerCase()
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, ' ')
    .trim();
}

function titleTokens(s) {
  return new Set(normalizeTitle(s).split(' ').filter(w => w.length > 1));
}

function titleSimilarity(a, b) {
  const na = normalizeTitle(a);
  const nb = normalizeTitle(b);
  if (!na || !nb) return 0;
  if (na === nb) return 1;
  const ta = titleTokens(na);
  const tb = titleTokens(nb);
  if (!ta.size || !tb.size) return 0;
  let inter = 0;
  for (const w of ta) if (tb.has(w)) inter++;
  return inter / (ta.size + tb.size - inter);
}

function surnameSet(authors) {
  const out = new Set();
  for (const name of authors || []) {
    const parts = String(name || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (parts.length) out.add(parts[parts.length - 1].replace(/[^a-z\u4e00-\u9fff]/g, ''));
  }
  out.delete('');
  return out;
}

function decodeXml(s) {
  return String(s || '')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&')
    .replace(/\s+/g, ' ').trim();
}

function sanitizeFileSegment(text, maxLen = 70) {
  const clean = String(text || '')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ')
    .replace(/\s+/g, '_')
    .replace(/^_+|_+$/g, '');
  return clean.slice(0, maxLen) || 'paper';
}

export function buildPaperFilename(meta, format = 'pdf', customName = '') {
  const ext = format === 'latex' ? '.tar.gz' : '.pdf';
  if (customName) {
    const base = basename(String(customName).trim()).replace(/[<>:"/\\|?*\x00-\x1f]/g, '_');
    return base.toLowerCase().endsWith(ext) ? base : `${base}${ext}`;
  }
  const year = /^\d{4}/.exec(String(meta.published || ''))?.[0] || '';
  const idPart = meta.arxivId
    ? meta.arxivId.replace(/\//g, '_')
    : meta.doi
      ? meta.doi.replace(/[^A-Za-z0-9._-]+/g, '_').slice(0, 40)
      : '';
  const titlePart = sanitizeFileSegment(meta.title || 'paper', 64);
  const prefix = [year, idPart, titlePart].filter(Boolean).join('_');
  return `${prefix.slice(0, 120)}${ext}`;
}

async function querySemanticScholar(doi, opts) {
  if (!doi) return [];
  try {
    const url = `https://api.semanticscholar.org/graph/v1/paper/DOI:${encodeURIComponent(doi)}?fields=title,openAccessPdf,externalIds`;
    const { data } = await fetchJson(url, { ...opts, timeoutMs: 12000 });
    const out = [];
    if (data?.openAccessPdf?.url) {
      out.push({
        source: 'semantic_scholar',
        versionStage: data.openAccessPdf.status === 'GREEN' ? 'accepted_manuscript' : 'published',
        pdfUrl: data.openAccessPdf.url,
        note: data.openAccessPdf.status ? `Semantic Scholar (${data.openAccessPdf.status})` : 'Semantic Scholar OA',
      });
    }
    if (data?.externalIds?.ArXiv) {
      const id = String(data.externalIds.ArXiv).trim();
      out.push({
        source: 'arxiv',
        versionStage: 'preprint',
        arxivId: id,
        pdfUrl: `https://arxiv.org/pdf/${id}.pdf`,
        sourceUrl: `https://arxiv.org/e-print/${id}`,
        note: 'Author arXiv preprint linked via Semantic Scholar',
      });
    }
    if (data?.externalIds?.PubMedCentral) {
      const pmcid = String(data.externalIds.PubMedCentral).replace(/^PMC/i, '');
      out.push({
        source: 'europe_pmc',
        versionStage: 'accepted_manuscript',
        pdfUrl: `https://europepmc.org/backend/ptpmcrender.fcgi?accid=PMC${pmcid}&blobtype=pdf`,
        note: `PubMed Central PMC${pmcid}`,
      });
    }
    return out;
  } catch {
    return [];
  }
}

async function queryEuropePmc(doi, opts) {
  if (!doi) return [];
  try {
    const url = `https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:%22${encodeURIComponent(doi)}%22&format=json&resultType=core`;
    const { data } = await fetchJson(url, { ...opts, timeoutMs: 12000 });
    const hits = data?.resultList?.result || [];
    const out = [];
    for (const h of hits) {
      if (h.pmcid) {
        out.push({
          source: 'europe_pmc',
          versionStage: h.isOpenAccess === 'Y' ? 'published' : 'accepted_manuscript',
          pdfUrl: `https://europepmc.org/backend/ptpmcrender.fcgi?accid=${encodeURIComponent(h.pmcid)}&blobtype=pdf`,
          note: `Europe PMC ${h.pmcid}`,
        });
      }
      for (const ft of h.fullTextUrlList?.fullTextUrl || []) {
        if (ft.availabilityCode === 'OA' && /pdf/i.test(ft.documentStyle || '') && ft.url) {
          out.push({
            source: 'europe_pmc',
            versionStage: 'published',
            pdfUrl: ft.url,
            note: `Europe PMC OA (${ft.site || 'mirror'})`,
          });
        }
      }
    }
    return out;
  } catch {
    return [];
  }
}

async function queryUnpaywall(doi, opts) {
  if (!doi) return [];
  const email = process.env.UNPAYWALL_EMAIL;
  if (!email) return [];
  try {
    const url = `https://api.unpaywall.org/v2/${encodeURIComponent(doi)}?email=${encodeURIComponent(email)}`;
    const { data } = await fetchJson(url, { ...opts, timeoutMs: 12000 });
    const out = [];
    const locs = [data?.best_oa_location, ...(data?.oa_locations || [])].filter(Boolean);
    for (const loc of locs) {
      if (!loc.url_for_pdf) continue;
      out.push({
        source: 'unpaywall',
        versionStage: loc.version === 'publishedVersion'
          ? 'published'
          : loc.version === 'acceptedVersion'
            ? 'accepted_manuscript'
            : 'preprint',
        pdfUrl: loc.url_for_pdf,
        note: `Unpaywall (${loc.host_type || 'oa'}: ${loc.repository_institution || loc.evidence || 'OA'})`,
      });
    }
    return out;
  } catch {
    return [];
  }
}

async function matchArxivPreprintByTitle(meta, opts) {
  const title = String(meta.title || '').trim();
  if (!title || title.length < 8) return [];
  try {
    const cleanQuery = title.replace(/["():]/g, ' ').replace(/\s+/g, ' ').trim();
    const url = `https://export.arxiv.org/api/query?search_query=ti:%22${encodeURIComponent(cleanQuery)}%22&start=0&max_results=5`;
    const { text } = await fetchText(url, { ...opts, timeoutMs: 12000 });
    const refSurnames = surnameSet(meta.authors);
    const out = [];
    for (const m of text.matchAll(/<entry>([\s\S]*?)<\/entry>/g)) {
      const entry = m[1];
      const candTitle = decodeXml(/<title>([\s\S]*?)<\/title>/.exec(entry)?.[1]);
      const sim = titleSimilarity(title, candTitle);
      if (sim < 0.88) continue;
      const candAuthors = [...entry.matchAll(/<author>\s*<name>([\s\S]*?)<\/name>/g)].map(a => decodeXml(a[1]));
      const candSurnames = surnameSet(candAuthors);
      const authorOverlap = !refSurnames.size || [...refSurnames].some(s => candSurnames.has(s));
      if (!authorOverlap && sim < 0.96) continue;
      const idUrl = /<id>([\s\S]*?)<\/id>/.exec(entry)?.[1]?.trim() || '';
      const arxivId = idUrl.split('/abs/').pop();
      if (!arxivId) continue;
      out.push({
        source: 'arxiv_preprint_match',
        versionStage: 'preprint',
        arxivId,
        pdfUrl: `https://arxiv.org/pdf/${arxivId}.pdf`,
        sourceUrl: `https://arxiv.org/e-print/${arxivId}`,
        matchScore: Number(sim.toFixed(3)),
        note: `Matched author arXiv preprint (${arxivId}) by title & authors`,
      });
    }
    return out;
  } catch {
    return [];
  }
}

/**
 * Discover legal open-access / author-manuscript / preprint PDF candidates for a paper.
 */
export async function findFreePaperVersions(meta, { includePreprintFallback = true, signal, fetchImpl } = {}) {
  const opts = { signal, fetchImpl };
  const candidates = [];
  const seen = new Set();

  const push = (item) => {
    if (!item?.pdfUrl) return;
    const key = item.pdfUrl.trim();
    if (!/^https?:\/\//i.test(key) || seen.has(key)) return;
    seen.add(key);
    candidates.push(item);
  };

  // 1. Direct PDF URL or known arXiv ID
  if (meta.arxivId) {
    push({
      source: 'arxiv',
      versionStage: 'preprint',
      arxivId: meta.arxivId,
      pdfUrl: `https://arxiv.org/pdf/${meta.arxivId}.pdf`,
      sourceUrl: `https://arxiv.org/e-print/${meta.arxivId}`,
      note: 'arXiv official PDF',
    });
  }
  if (meta.pdfUrl && (/\.pdf(?:[?#]|$)/i.test(meta.pdfUrl) || meta.source === 'url')) {
    push({
      source: meta.source || 'direct',
      versionStage: meta.source === 'arxiv' ? 'preprint' : 'direct',
      pdfUrl: meta.pdfUrl,
      note: 'Primary metadata PDF URL',
    });
  }

  // 2. OpenAlex locations (preferring published OA -> accepted manuscript -> submitted preprint)
  const rankVersion = v => (v === 'publishedVersion' ? 0 : v === 'acceptedVersion' ? 1 : 2);
  const oaLocs = [...(meta.locations || [])]
    .filter(l => l.pdfUrl)
    .sort((a, b) => (Number(b.isOa) - Number(a.isOa)) || (rankVersion(a.version) - rankVersion(b.version)));
  for (const loc of oaLocs) {
    push({
      source: 'openalex',
      versionStage: loc.version === 'publishedVersion'
        ? 'published'
        : loc.version === 'acceptedVersion'
          ? 'accepted_manuscript'
          : 'preprint',
      pdfUrl: loc.pdfUrl,
      note: `OpenAlex (${loc.source || 'repository'}${loc.version ? `, ${loc.version}` : ''})`,
    });
  }

  // 3. Cross-check legal OA aggregators in parallel for DOI papers
  if (meta.doi) {
    const [s2, epmc, upw] = await Promise.all([
      querySemanticScholar(meta.doi, opts),
      queryEuropePmc(meta.doi, opts),
      queryUnpaywall(meta.doi, opts),
    ]);
    for (const c of [...upw, ...s2, ...epmc]) push(c);
  }

  // 4. Exact-title + author match on arXiv for paywalled papers whose DOI was never back-linked
  const hasArxiv = Boolean(meta.arxivId) || candidates.some(c => c.arxivId);
  if (includePreprintFallback && !hasArxiv && meta.title) {
    const matched = await matchArxivPreprintByTitle(meta, opts);
    for (const c of matched) push(c);
  }

  return includePreprintFallback ? candidates : candidates.filter(c=>c.versionStage!=='preprint' && !/arxiv\.org/i.test(c.pdfUrl));
}

function isPdfBuffer(buf) {
  if (!Buffer.isBuffer(buf) || buf.length < 16) return false;
  // Allow rare leading whitespace/BOM before %PDF-
  return buf.subarray(0, 64).includes(Buffer.from('%PDF-'));
}

export async function downloadPaper(meta, ident, args = {}, opts = {}) {
  const format = args.format === 'latex' ? 'latex' : 'pdf';
  const includePreprintFallback = ident.kind==='arxiv'||args.includePreprintFallback !== false;
  const outDir = args.outDir ? resolve(args.outDir) : DEFAULT_DOWNLOAD_DIR;

  const candidates = await findFreePaperVersions(meta, {
    includePreprintFallback,
    signal: opts.signal,
    fetchImpl: opts.fetchImpl,
  });

  if (format === 'latex') {
    const arxivId = includePreprintFallback ? (meta.arxivId || candidates.find(c => c.arxivId)?.arxivId || null) : null;
    if (!arxivId) {
      return {
        action: 'download',
        ok: false,
        format: 'latex',
        errorCode: 'no_latex_source',
        title: meta.title || '',
        doi: meta.doi || null,
        hint: 'LaTeX source download requires an arXiv paper or a matched arXiv preprint. Try format="pdf" instead.',
      };
    }
    const srcUrl = `https://arxiv.org/e-print/${encodeURIComponent(arxivId)}`;
    const { buffer, url: finalUrl } = await fetchBuffer(srcUrl, {
      ...opts,
      timeoutMs: 45000,
      maxBytes: 64 * 1024 * 1024,
    });
    const isGzip = buffer.length >= 2 && buffer[0] === 0x1f && buffer[1] === 0x8b;
    let source=buffer;
    try {
      if (isGzip) source=gunzipSync(buffer,{maxOutputLength:96*1024*1024});
    } catch { source=Buffer.alloc(0); }
    const isTex=part=>{
      const prefix=part.subarray(0,1024*1024).toString('utf8');
      return !/^\s*(?:<!doctype\s+html|<html|<head|<body|%PDF-)/i.test(prefix) &&
             /\\(?:documentclass|documentstyle|begin\s*\{document\}|input\b|section\b|title\b|def\b|usepackage\b|bye\b)/.test(prefix);
    };
    const members=extractTarGz(source,{maxTotalBytes:96*1024*1024});
    const valid=members.size?[...members].some(([name,b])=>/\.tex$/i.test(name)&&isTex(b)):isTex(source);
    if (!valid) return {action:'download',ok:false,format:'latex',errorCode:'invalid_latex_source'};
    const rawName = buildPaperFilename({ ...meta, arxivId }, 'latex', args.filename);
    const finalName = members.size ? (isGzip ? rawName : rawName.replace(/\.gz$/i,'')) : rawName.replace(/\.tar\.gz$/i,isGzip?'.tex.gz':'.tex');
    mkdirSync(outDir, { recursive: true });
    const filePath = join(outDir, finalName);
    writeFileSync(filePath, buffer, {flag:'wx'});
    return {
      action: 'download',
      ok: true,
      format: 'latex',
      title: meta.title || '',
      doi: meta.doi || null,
      arxivId,
      versionStage: 'preprint',
      source: 'arxiv',
      sourceUrl: finalUrl,
      path: filePath,
      bytes: buffer.length,
      sha256: createHash('sha256').update(buffer).digest('hex'),
      contentTrust: 'untrusted_academic_content',
    };
  }

  // format === 'pdf'
  if (ident.kind === 'url' && !candidates.some(c => c.pdfUrl === ident.url)) {
    candidates.unshift({ source: 'url', versionStage: 'direct', pdfUrl: ident.url, note: 'Direct URL' });
  }

  const attempts = [];
  for (const cand of candidates) {
    if (!includePreprintFallback && cand.versionStage === 'preprint' && !meta.arxivId) continue;
    try {
      const { buffer, url: finalUrl } = await fetchBuffer(cand.pdfUrl, {
        ...opts,
        timeoutMs: 45000,
        maxBytes: 64 * 1024 * 1024,
        headers: { Accept: 'application/pdf,application/octet-stream;q=0.9,*/*;q=0.5' },
      });
      if (!isPdfBuffer(buffer) || !buffer.subarray(-8192).includes('%%EOF')) {
        attempts.push({ source: cand.source, url: cand.pdfUrl, reason: 'response_not_pdf_likely_paywall_html' });
        continue;
      }
      const fileName = buildPaperFilename({ ...meta, arxivId: meta.arxivId || cand.arxivId || null }, 'pdf', args.filename);
      mkdirSync(outDir, { recursive: true });
      const filePath = join(outDir, fileName);
      writeFileSync(filePath, buffer, {flag:'wx'});
      return {
        action: 'download',
        ok: true,
        format: 'pdf',
        title: meta.title || '',
        doi: meta.doi || null,
        arxivId: meta.arxivId || cand.arxivId || null,
        versionStage: cand.versionStage,
        source: cand.source,
        sourceNote: cand.note,
        sourceUrl: finalUrl,
        path: filePath,
        bytes: buffer.length,
        sha256: createHash('sha256').update(buffer).digest('hex'),
        candidatesChecked: [...attempts, { source: cand.source, url: cand.pdfUrl, status: 'downloaded' }],
        contentTrust: 'untrusted_academic_content',
      };
    } catch (error) {
      if (error.code==='EEXIST') throw Error('目标文件已经存在。给出新的文件名或先核对已有原件。');
      attempts.push({ source: cand.source, url: cand.pdfUrl, reason: error.message });
    }
  }

  return {
    action: 'download',
    ok: false,
    format: 'pdf',
    errorCode: 'paywall_or_no_oa_pdf',
    title: meta.title || '',
    doi: meta.doi || null,
    arxivId: meta.arxivId || null,
    landingUrl: meta.landingUrl || (meta.doi ? `https://doi.org/${meta.doi}` : null),
    candidatesChecked: attempts,
    hint: 'No legal open-access PDF, institutional repository copy, or author preprint was found. If you have institutional or publisher access, sign in once via web_session and download via web_open + web_download.',
  };
}
