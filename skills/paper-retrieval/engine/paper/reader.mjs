import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { fetchBuffer, fetchJson, fetchText } from '../common/http.mjs';
import { TOOLS_ROOT } from '../registry.mjs';
import { parsePaperIdentifier } from './identifiers.mjs';
import { parseArxivHtml, parseLatexArchive } from './html-latex.mjs';
import { findFreePaperVersions, downloadPaper } from './oa-download.mjs';
import { pdfInfo, pdfExtract, pdfRenderPages } from '../doc/pdf.mjs';

const PAPER_STATE_DIR = join(TOOLS_ROOT, '.state', 'paper');

function decodeXml(s) {
  return String(s || '')
    .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&amp;/g, '&')
    .replace(/\s+/g, ' ').trim();
}

function reconstructAbstract(invertedIndex) {
  if (!invertedIndex || typeof invertedIndex !== 'object') return '';
  const words = [];
  for (const [word, positions] of Object.entries(invertedIndex)) {
    for (const pos of positions) words[pos] = word;
  }
  return words.filter(Boolean).join(' ');
}

export async function fetchArxivMetadata(arxivId, { signal, fetchImpl } = {}) {
  const url = `https://export.arxiv.org/api/query?id_list=${encodeURIComponent(arxivId)}`;
  const { text } = await fetchText(url, { signal, fetchImpl, timeoutMs: 20000 });
  const entry = /<entry>([\s\S]*?)<\/entry>/.exec(text)?.[1];
  if (!entry) throw new Error(`arXiv paper not found: ${arxivId}`);
  const idUrl = /<id>([\s\S]*?)<\/id>/.exec(entry)?.[1]?.trim() || '';
  const fullId = idUrl.split('/abs/').pop() || arxivId;
  const baseId = fullId.replace(/v\d+$/i, '');
  const latestVersion = /v(\d+)$/i.exec(fullId)?.[1] ? Number(/v(\d+)$/i.exec(fullId)[1]) : 1;
  const title = decodeXml(/<title>([\s\S]*?)<\/title>/.exec(entry)?.[1]);
  const summary = decodeXml(/<summary>([\s\S]*?)<\/summary>/.exec(entry)?.[1]);
  const published = /<published>([\s\S]*?)<\/published>/.exec(entry)?.[1]?.trim() || null;
  const updated = /<updated>([\s\S]*?)<\/updated>/.exec(entry)?.[1]?.trim() || null;
  const doi = decodeXml(/<arxiv:doi[^>]*>([\s\S]*?)<\/arxiv:doi>/.exec(entry)?.[1] || '') || null;
  const journalRef = decodeXml(/<arxiv:journal_ref[^>]*>([\s\S]*?)<\/arxiv:journal_ref>/.exec(entry)?.[1] || '') || null;
  const comment = decodeXml(/<arxiv:comment[^>]*>([\s\S]*?)<\/arxiv:comment>/.exec(entry)?.[1] || '') || null;
  const authors = [...entry.matchAll(/<author>\s*<name>([\s\S]*?)<\/name>/g)].map(m => decodeXml(m[1]));
  const categories = [...entry.matchAll(/<category[^>]*term="([^"]+)"/g)].map(m => m[1]);
  return {
    source: 'arxiv',
    arxivId: fullId,
    baseArxivId: baseId,
    latestVersion,
    title,
    authors,
    abstract: summary,
    published,
    updated,
    doi,
    venue: journalRef,
    comment,
    categories,
    absUrl: `https://arxiv.org/abs/${fullId}`,
    htmlUrl: `https://arxiv.org/html/${fullId}`,
    pdfUrl: `https://arxiv.org/pdf/${fullId}.pdf`,
    sourceUrl: `https://arxiv.org/e-print/${fullId}`,
  };
}

export async function fetchOpenAlexWork(idOrDoi, { signal, fetchImpl } = {}) {
  const endpoint = /^W\d+$/i.test(idOrDoi)
    ? `https://api.openalex.org/works/${idOrDoi.toUpperCase()}`
    : `https://api.openalex.org/works/https://doi.org/${encodeURIComponent(idOrDoi)}`;
  const { data } = await fetchJson(endpoint, { signal, fetchImpl, timeoutMs: 20000 });
  const arxivLoc = (data.locations || []).find(l => /arxiv\.org/i.test(l.landing_page_url || l.pdf_url || ''));
  const arxivMatch = /(\d{4}\.\d{4,5}(?:v\d+)?)/.exec(arxivLoc?.landing_page_url || arxivLoc?.pdf_url || '');
  return {
    source: 'openalex',
    openAlexId: data.id?.split('/').pop() || null,
    doi: data.doi?.replace(/^https?:\/\/doi\.org\//i, '') || null,
    arxivId: arxivMatch?.[1] || null,
    title: data.display_name || data.title || '',
    authors: (data.authorships || []).map(a => a.author?.display_name).filter(Boolean),
    abstract: reconstructAbstract(data.abstract_inverted_index),
    published: data.publication_date || (data.publication_year ? String(data.publication_year) : null),
    venue: data.primary_location?.source?.display_name || null,
    citedByCount: data.cited_by_count ?? null,
    isOpenAccess: Boolean(data.open_access?.is_oa),
    pdfUrl: data.open_access?.oa_url || data.best_oa_location?.pdf_url || null,
    landingUrl: data.primary_location?.landing_page_url || data.doi || null,
    referencedWorkIds: (data.referenced_works || []).slice(0, 100).map(u => u.split('/').pop()),
    locations: (data.locations || []).map(l => ({
      source: l.source?.display_name || null,
      version: l.version || null,
      isOa: Boolean(l.is_oa),
      landingUrl: l.landing_page_url || null,
      pdfUrl: l.pdf_url || null,
    })),
  };
}

async function fetchArxivVersionHistory(baseId, { signal, fetchImpl } = {}) {
  try {
    const { text } = await fetchText(`https://arxiv.org/abs/${encodeURIComponent(baseId)}`, { signal, fetchImpl, timeoutMs: 15000 });
    const history = [];
    for (const m of text.matchAll(/\[v(\d+)\](?:<\/a>)?\s*<\/strong>\s*([^<\n]+)/gi)) {
      if (!history.some(v=>v.version==='v'+m[1]))
        history.push({version:'v'+m[1], arxivId:baseId+'v'+m[1], submitted:decodeXml(m[2])});
    }
    return history;
  } catch {
    return [];
  }
}

async function loadStructuredArxiv(fullId, { preferSource = 'auto', signal, fetchImpl } = {}) {
  const attempts = [];
  if (preferSource === 'auto' || preferSource === 'html') {
    const htmlUrl = `https://arxiv.org/html/${encodeURIComponent(fullId)}`;
    try {
      const { text, url } = await fetchText(htmlUrl, { signal, fetchImpl, timeoutMs: 25000, maxBytes: 24 * 1024 * 1024 });
      if (/ltx_document|ltx_section|<article/i.test(text)) {
        return parseArxivHtml(text, url);
      }
      attempts.push('arxiv_html: no LaTeXML body');
    } catch (e) {
      attempts.push(`arxiv_html: ${e.message}`);
    }
  }
  if (preferSource === 'auto' || preferSource === 'latex') {
    const srcUrl = `https://arxiv.org/e-print/${encodeURIComponent(fullId)}`;
    try {
      const { buffer } = await fetchBuffer(srcUrl, { signal, fetchImpl, timeoutMs: 30000, maxBytes: 32 * 1024 * 1024 });
      return parseLatexArchive(buffer);
    } catch (e) {
      attempts.push(`arxiv_latex: ${e.message}`);
    }
  }
  return { unavailable: true, attempts };
}

async function resolveMeta(ident, opts) {
  if (ident.kind === 'local_pdf') {
    const buf = readFileSync(ident.filePath);
    const info = await pdfInfo(buf);
    return { source: 'local_pdf', filePath: ident.filePath, ...info };
  }
  if (ident.kind === 'arxiv') {
    const arxiv = await fetchArxivMetadata(ident.fullId, opts);
    let openAlex = null;
    if (arxiv.doi) {
      try { openAlex = await fetchOpenAlexWork(arxiv.doi, opts); } catch {}
    }
    return {
      ...arxiv,
      ...(openAlex?.citedByCount !== undefined ? { citedByCount: openAlex.citedByCount } : {}),
      ...(openAlex?.venue && !arxiv.venue ? { venue: openAlex.venue } : {}),
      ...(openAlex?.openAlexId ? { openAlexId: openAlex.openAlexId } : {}),
    };
  }
  if (ident.kind === 'doi' || ident.kind === 'openalex') {
    let oa;
    try { oa=await fetchOpenAlexWork(ident.doi || ident.openAlexId, opts); }
    catch(e) {
      if (!ident.doi) throw e;
      oa={source:'doi',doi:ident.doi,title:'',locations:[],metadataIncomplete:true};
      try {
        const {data}=await fetchJson('https://api.crossref.org/works/'+encodeURIComponent(ident.doi),opts);
        const row=data.message||{};
        oa.title=row.title?.[0]||'';
        oa.authors=(row.author||[]).map(a=>[a.given,a.family].filter(Boolean).join(' '));
        oa.venue=row['container-title']?.[0]||null;
        oa.source='crossref';
      } catch {}
    }
    if (oa.arxivId) {
      try {
        const arxiv = await fetchArxivMetadata(oa.arxivId, opts);
        return { ...oa, ...arxiv, doi: oa.doi || ident.doi || arxiv.doi, requestedDoi: ident.doi || null, preprintDoi: arxiv.doi || null, locations: oa.locations || [], citedByCount: oa.citedByCount, venue: oa.venue || arxiv.venue, openAlexId: oa.openAlexId };
      } catch {}
    }
    return oa;
  }
  return { source: 'url', pdfUrl: ident.url, title: '' };
}

async function searchPapers(args, opts) {
  const query = String(args.query || '').trim();
  if (!query) throw new Error('action="search" requires query.');
  const limit = Math.min(20, Math.max(1, Number(args.limit) || 8));
  const results = [];
  const seen = new Set();

  // OpenAlex search (rich metadata + citations + venue + DOI)
  try {
    const oaUrl = `https://api.openalex.org/works?search=${encodeURIComponent(query)}&per-page=${limit}&sort=relevance_score:desc`;
    const { data } = await fetchJson(oaUrl, opts);
    for (const w of data.results || []) {
      const doi = w.doi?.replace(/^https?:\/\/doi\.org\//i, '') || null;
      const arxivLoc = (w.locations || []).find(l => /arxiv\.org/i.test(l.landing_page_url || l.pdf_url || ''));
      const arxivId = /(\d{4}\.\d{4,5}(?:v\d+)?)/.exec(arxivLoc?.landing_page_url || arxivLoc?.pdf_url || '')?.[1] || null;
      const arxivBase = arxivId ? arxivId.replace(/v\d+$/i, '').toLowerCase() : null;
      const titleKey = (w.display_name || w.title || '').trim().toLowerCase();
      const doiKey = doi ? doi.toLowerCase() : null;
      const keys = [doiKey, arxivBase, titleKey].filter(Boolean);
      if (!keys.length || keys.some(k => seen.has(k))) continue;
      for (const k of keys) seen.add(k);
      results.push({
        title: w.display_name || w.title || '',
        authors: (w.authorships || []).slice(0, 6).map(a => a.author?.display_name).filter(Boolean),
        year: w.publication_year || null,
        venue: w.primary_location?.source?.display_name || null,
        citedByCount: w.cited_by_count ?? null,
        doi,
        arxivId,
        openAlexId: w.id?.split('/').pop() || null,
        pdfUrl: w.open_access?.oa_url || w.best_oa_location?.pdf_url || null,
        abstract: reconstructAbstract(w.abstract_inverted_index).slice(0, 400),
      });
    }
  } catch {}

  // arXiv Atom search (catches latest preprints not yet in OpenAlex)
  try {
    const axUrl = `https://export.arxiv.org/api/query?search_query=all:${encodeURIComponent(query)}&start=0&max_results=${limit}`;
    const { text } = await fetchText(axUrl, opts);
    for (const m of text.matchAll(/<entry>([\s\S]*?)<\/entry>/g)) {
      const entry = m[1];
      const idUrl = /<id>([\s\S]*?)<\/id>/.exec(entry)?.[1]?.trim() || '';
      const arxivId = idUrl.split('/abs/').pop() || '';
      const baseKey = arxivId.replace(/v\d+$/i, '').toLowerCase();
      const title = decodeXml(/<title>([\s\S]*?)<\/title>/.exec(entry)?.[1]);
      const doi = decodeXml(/<arxiv:doi[^>]*>([\s\S]*?)<\/arxiv:doi>/.exec(entry)?.[1] || '') || null;
      const keys = [doi?.toLowerCase(), baseKey, title.toLowerCase()].filter(Boolean);
      if (!arxivId || keys.some(k => seen.has(k))) continue;
      for (const k of keys) seen.add(k);
      const published = /<published>([\s\S]*?)<\/published>/.exec(entry)?.[1]?.trim() || '';
      results.push({
        title,
        authors: [...entry.matchAll(/<author>\s*<name>([\s\S]*?)<\/name>/g)].slice(0, 6).map(a => decodeXml(a[1])),
        year: published ? Number(published.slice(0, 4)) : null,
        venue: 'arXiv preprint',
        citedByCount: null,
        doi,
        arxivId,
        pdfUrl: `https://arxiv.org/pdf/${arxivId}.pdf`,
        abstract: decodeXml(/<summary>([\s\S]*?)<\/summary>/.exec(entry)?.[1]).slice(0, 400),
      });
    }
  } catch {}

  return {
    action: 'search',
    query,
    count: Math.min(limit, results.length),
    results: results.slice(0, limit),
    contentTrust: 'untrusted_academic_content',
  };
}

export async function runPaperRead(args = {}, context = {}) {
  const action = args.action;
  const opts = { signal: context.signal, fetchImpl: context.fetchImpl };

  if (action === 'search') return searchPapers(args, opts);

  const ident = parsePaperIdentifier(args);
  if (ident.kind==='local_pdf' && ['versions','download'].includes(action))
    throw new Error('本地 PDF 不自动联网。请显式传入已确认的公开 DOI 或 arXiv 标识。');
  const meta = await resolveMeta(ident, opts);

  if (action === 'info') {
    return {
      action,
      ...meta,
      contentTrust: 'untrusted_academic_content',
    };
  }

  if (action === 'versions') {
    const arxivVersions = meta.baseArxivId ? await fetchArxivVersionHistory(meta.baseArxivId, opts) : [];
    const freeVersions = await findFreePaperVersions(meta, {
      includePreprintFallback: args.includePreprintFallback !== false,
      ...opts,
    });
    const published = meta.doi
      ? { stage: 'published', doi: meta.doi, venue: meta.venue || null, url: `https://doi.org/${meta.doi}` }
      : null;
    return {
      action,
      title: meta.title,
      baseArxivId: meta.baseArxivId || null,
      latestArxivVersion: meta.latestVersion || null,
      preprintVersions: arxivVersions,
      publishedEdition: published,
      freeVersions,
      locations: meta.locations || [],
      contentTrust: 'untrusted_academic_content',
    };
  }

  if (action === 'download') {
    if (ident.kind === 'local_pdf') {
      throw new Error(`Paper is already a local file: ${ident.filePath}`);
    }
    return downloadPaper(meta, ident, args, opts);
  }

  // Try structured HTML / LaTeX first for arXiv papers (or free arXiv preprint matched from DOI)
  const noPreprint = args.includePreprintFallback === false && ident.kind !== 'arxiv';
  let effectiveArxivId = noPreprint ? null : meta.arxivId || null;
  let freeFallbackPdfUrl = noPreprint && (meta.source==='arxiv'||/arxiv\.org/i.test(meta.pdfUrl||'')) ? null : meta.pdfUrl || null;
  if (!effectiveArxivId && !freeFallbackPdfUrl && ident.kind !== 'local_pdf') {
    const freeVersions = await findFreePaperVersions(meta, {...opts,includePreprintFallback: !noPreprint});
    effectiveArxivId = freeVersions.find(v => v.arxivId)?.arxivId || null;
    freeFallbackPdfUrl = freeVersions[0]?.pdfUrl || null;
  }

  let structured = null;
  if (effectiveArxivId && args.preferSource !== 'pdf') {
    const loaded = await loadStructuredArxiv(effectiveArxivId, { preferSource: args.preferSource || 'auto', ...opts });
    if (!loaded.unavailable) structured = loaded;
  }

  if (action === 'sections') {
    if (structured) {
      return {
        action,
        title: structured.title || meta.title,
        sourceFormat: structured.sourceFormat,
        totalSections: structured.sections.length,
        sections: structured.sections.map(s => ({
          index: s.index,
          number: s.number,
          title: s.title,
          charCount: s.charCount,
        })),
        figureCount: structured.figures.length,
        referenceCount: structured.references.length,
        contentTrust: 'untrusted_academic_content',
      };
    }
    // PDF fallback outline/pages
    const pdfBuf = ident.kind === 'local_pdf'
      ? readFileSync(ident.filePath)
      : (freeFallbackPdfUrl ? (await fetchBuffer(freeFallbackPdfUrl, opts)).buffer : null);
    if (!pdfBuf) throw new Error('No HTML, LaTeX source, or open-access PDF available for this paper.');
    const info = await pdfInfo(pdfBuf);
    return {
      action,
      title: meta.title || info.title,
      sourceFormat: 'pdf',
      totalPages: info.totalItems,
      outline: info.outline,
      contentTrust: 'untrusted_academic_content',
    };
  }

  if (action === 'references') {
    const offset = args.offset ?? 0;
    const limit = Math.min(100, Math.max(1, Number(args.limit) || 30));
    const q = (args.query || '').trim().toLowerCase();
    if (structured) {
      let refs = structured.references;
      if (q) refs = refs.filter(r => r.text.toLowerCase().includes(q) || (r.label || '').toLowerCase().includes(q));
      return {
        action,
        title: structured.title || meta.title,
        sourceFormat: structured.sourceFormat,
        totalReferences: refs.length,
        offset,
        references: refs.slice(offset, offset + limit),
        nextOffset: offset + limit < refs.length ? offset + limit : null,
        contentTrust: 'untrusted_academic_content',
      };
    }
    return {
      action,
      title: meta.title,
      sourceFormat: meta.source || 'metadata',
      totalReferences: (meta.referencedWorkIds || []).length,
      referencedOpenAlexIds: (meta.referencedWorkIds || []).slice(offset, offset + limit),
      note: 'Structured bibliography requires arXiv HTML/LaTeX; OpenAlex referenced work IDs are returned when available.',
      contentTrust: 'untrusted_academic_content',
    };
  }

  if (action === 'figures') {
    if (structured && (!args.pages || !args.pages.length)) {
      return {
        action,
        title: structured.title || meta.title,
        sourceFormat: structured.sourceFormat,
        totalFigures: structured.figures.length,
        figures: structured.figures,
        contentTrust: 'untrusted_academic_content',
      };
    }
    const pdfBuf = ident.kind === 'local_pdf'
      ? readFileSync(ident.filePath)
      : (freeFallbackPdfUrl ? (await fetchBuffer(freeFallbackPdfUrl, opts)).buffer : null);
    if (!pdfBuf) throw new Error('No PDF available to render figures/pages.');
    const tag = createHash('sha256').update(meta.arxivId || meta.doi || ident.filePath || meta.pdfUrl).digest('hex').slice(0, 12);
    const rendered = await pdfRenderPages(pdfBuf, {
      pages: args.pages || [1],
      width: args.width || 1440,
      outDir: join(PAPER_STATE_DIR, 'pages', tag),
    });
    return {
      action,
      title: meta.title,
      sourceFormat: 'pdf_rendered',
      ...rendered,
      contentTrust: 'untrusted_academic_content',
    };
  }

  if (action === 'read') {
    const maxChars = Math.min(50000, Math.max(500, Number(args.maxChars) || 16000));
    const offset = Math.max(0, Number(args.offset) || 0);
    if (structured) {
      let chosen = structured.sections;
      if (args.sectionIndex !== undefined) {
        const idx = Number(args.sectionIndex);
        chosen = structured.sections.filter(s => s.index === idx);
        if (!chosen.length) throw new Error(`Section index ${idx} out of range (1..${structured.sections.length}).`);
      } else if (args.sectionQuery) {
        const q = String(args.sectionQuery).toLowerCase();
        chosen = structured.sections.filter(s => s.title.toLowerCase().includes(q) || s.number.toLowerCase() === q);
        if (!chosen.length) throw new Error(`No section matched "${args.sectionQuery}".`);
      }
      const combined = chosen.map(s => s.markdown).join('\n\n');
      const clipped = combined.slice(offset, offset + maxChars);
      return {
        action,
        title: structured.title || meta.title,
        sourceFormat: structured.sourceFormat,
        sectionCount: chosen.length,
        sectionsIncluded: chosen.map(s => ({ index: s.index, title: s.title })),
        content: clipped,
        offset,
        totalChars: combined.length,
        nextOffset: offset + clipped.length < combined.length ? offset + clipped.length : null,
        contentTrust: 'untrusted_academic_content',
      };
    }

    // PDF fallback
    const pdfBuf = ident.kind === 'local_pdf'
      ? readFileSync(ident.filePath)
      : (freeFallbackPdfUrl ? (await fetchBuffer(freeFallbackPdfUrl, opts)).buffer : null);
    if (!pdfBuf) throw new Error('No open-access HTML, LaTeX source, or PDF available for this paper.');
    const extracted = await pdfExtract(pdfBuf, {
      startItem: args.startPage ?? 1,
      endItem: args.endPage,
      maxChars,
      offset,
    });
    return {
      action,
      title: meta.title,
      sourceFormat: 'pdf',
      ...extracted,
      contentTrust: 'untrusted_academic_content',
    };
  }

  throw new Error(`Unsupported paper_read action: ${action}`);
}
