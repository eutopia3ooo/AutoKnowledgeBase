import {createRequire} from 'node:module';
const require = createRequire(import.meta.url);
import { extractTarGz } from '../common/zip.mjs';
import { extractIdsFromCitation } from './identifiers.mjs';

function cleanInline(str) {
  return String(str || '').replace(/\s+/g, ' ').trim();
}

function renderMdTable(rows) {
  if (!rows.length) return '';
  const width = Math.max(...rows.map(r => r.length));
  if (!width) return '';
  const fmt = row => `| ${Array.from({ length: width }, (_, i) => cleanInline(row[i] ?? '').replaceAll('|', '\\|')).join(' | ')} |`;
  return [fmt(rows[0]), `| ${Array(width).fill('---').join(' | ')} |`, ...rows.slice(1).map(fmt)].join('\n');
}

function extractMathLatex(mathNode) {
  const ann = mathNode.querySelector('annotation[encoding="application/x-tex"]')
    || mathNode.querySelector('annotation[encoding*="tex"]');
  const raw = (ann?.textContent || mathNode.getAttribute('alttext') || mathNode.textContent || '').trim();
  if (!raw) return '';
  const isBlock = mathNode.getAttribute('display') === 'block'
    || Boolean(mathNode.closest?.('.ltx_equation, .ltx_equationgroup, table.ltx_eqn_table'));
  return isBlock ? `\n\n$$\n${raw}\n$$\n\n` : `$${raw}$`;
}

function nodeToLatexMarkdown(root) {
  function walk(node) {
    if (!node) return '';
    if (node.nodeType === 3) return node.nodeValue.replace(/\s+/g, ' ');
    if (node.nodeType !== 1) return '';
    const tag = node.tagName.toLowerCase();
    const cls = node.getAttribute('class') || '';
    if (['script', 'style', 'noscript', 'nav'].includes(tag)) return '';
    if (/\bltx_bibliography\b/.test(cls)) return '';

    if (tag === 'math') return extractMathLatex(node);

    // LaTeXML wraps equations in table.ltx_equation / ltx_eqn_table
    if (tag === 'table' && /\bltx_eqn_table\b|\bltx_equation\b/.test(cls)) {
      const maths = [...node.querySelectorAll('math')];
      if (maths.length) {
        const eqNum = cleanInline(node.querySelector('.ltx_tag_equation, .ltx_eqn_eqno')?.textContent || '');
        const formulas = maths.map(m => {
          const ann = m.querySelector('annotation[encoding="application/x-tex"]') || m.querySelector('annotation[encoding*="tex"]');
          return (ann?.textContent || m.getAttribute('alttext') || m.textContent || '').trim();
        }).filter(Boolean);
        if (formulas.length) {
          const body = formulas.join(' \\\\\n');
          return `\n\n$$\n${body}${eqNum ? ` \\quad \\text{${eqNum}}` : ''}\n$$\n\n`;
        }
      }
    }

    if (tag === 'table') {
      const rows = [];
      for (const tr of node.querySelectorAll('tr')) {
        const cells = [...tr.querySelectorAll('th,td')].map(c => cleanInline(children(c)));
        if (cells.some(Boolean)) rows.push(cells);
      }
      return rows.length ? `\n\n${renderMdTable(rows)}\n\n` : '';
    }

    if (/^h[1-6]$/.test(tag)) {
      const level = Number(tag[1]);
      const txt = cleanInline(children(node));
      return txt ? `\n\n${'#'.repeat(level)} ${txt}\n\n` : '';
    }

    if (tag === 'figure') {
      const caption = cleanInline(children(node.querySelector('figcaption')));
      const img = node.querySelector('img[src]');
      const table = node.querySelector('table');
      const pieces = [];
      if (table) pieces.push(walk(table).trim());
      else if (img) pieces.push(`![${caption || 'figure'}](${img.getAttribute('src')})`);
      if (caption) pieces.push(`*${caption}*`);
      return pieces.length ? `\n\n${pieces.join('\n')}\n\n` : '';
    }

    if (tag === 'pre') {
      return `\n\n\`\`\`\n${node.textContent.trim()}\n\`\`\`\n\n`;
    }
    if (tag === 'code') {
      const txt = node.textContent.trim();
      return txt ? `\`${txt.replaceAll('`', '\\`')}\`` : '';
    }
    if (tag === 'ul' || tag === 'ol') {
      const lines = [];
      let i = 1;
      for (const child of node.childNodes) {
        if (child.nodeType === 1 && child.tagName.toLowerCase() === 'li') {
          const line = cleanInline(children(child));
          if (line) {
            lines.push(tag === 'ol' ? `${i}. ${line}` : `- ${line}`);
            i++;
          }
        }
      }
      return lines.length ? `\n\n${lines.join('\n')}\n\n` : '';
    }
    if (tag === 'p' || tag === 'div' || tag === 'section' || tag === 'blockquote') {
      const inner = children(node).trim();
      if (!inner) return '';
      if (tag === 'blockquote') return `\n\n${inner.split('\n').map(l => `> ${l}`).join('\n')}\n\n`;
      return `\n\n${inner}\n\n`;
    }
    if (tag === 'strong' || tag === 'b') {
      const inner = cleanInline(children(node));
      return inner ? `**${inner}**` : '';
    }
    if (tag === 'em' || tag === 'i') {
      const inner = cleanInline(children(node));
      return inner ? `*${inner}*` : '';
    }
    return children(node);
  }

  function children(node) {
    if (!node) return '';
    let out = '';
    for (const c of node.childNodes) out += walk(c);
    return out;
  }

  return walk(root)
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

export function parseArxivHtml(html, baseUrl) {
  const {parseHTML}=require('linkedom');
  const { document } = parseHTML(html);
  const resolveUrl = src => {
    if (!src) return null;
    try { return new URL(src, baseUrl).href; } catch { return src; }
  };

  // Rewrite relative img src to absolute URLs
  for (const img of document.querySelectorAll('img[src]')) {
    const abs = resolveUrl(img.getAttribute('src'));
    if (abs) img.setAttribute('src', abs);
  }

  const title = cleanInline(
    document.querySelector('h1.ltx_title_document, h1.ltx_title, title')?.textContent || ''
  );
  const abstractNode = document.querySelector('.ltx_abstract');
  const abstract = abstractNode ? nodeToLatexMarkdown(abstractNode).replace(/^#+\s*Abstract\s*/i, '').trim() : '';

  // Sections (top-level .ltx_section or .ltx_appendix)
  const sections = [];
  if (abstract) {
    sections.push({ index: 1, number: '0', title: 'Abstract', markdown: `## Abstract\n\n${abstract}`, charCount: abstract.length });
  }

  const sectionNodes = [...document.querySelectorAll('article section.ltx_section, .ltx_document section.ltx_section, section.ltx_section, section.ltx_appendix')];
  const seenNodes = new Set();
  for (const sec of sectionNodes) {
    if (seenNodes.has(sec)) continue;
    // Skip nested sections if their parent section is already included
    if (sec.parentElement?.closest?.('section.ltx_section, section.ltx_appendix')) continue;
    seenNodes.add(sec);
    const headingEl = sec.querySelector(':scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > .ltx_title');
    const numEl = headingEl?.querySelector('.ltx_tag');
    const number = cleanInline(numEl?.textContent || '');
    const secTitle = cleanInline(headingEl?.textContent || `Section ${sections.length + 1}`);
    const markdown = nodeToLatexMarkdown(sec);
    if (!markdown) continue;
    sections.push({
      index: sections.length + 1,
      number: number || String(sections.length),
      title: secTitle,
      markdown,
      charCount: markdown.length,
    });
  }

  if (!sections.length) {
    const main = document.querySelector('article.ltx_document, main, article, body');
    const md = nodeToLatexMarkdown(main);
    if (md) sections.push({ index: 1, number: '1', title: title || 'Paper', markdown: md, charCount: md.length });
  }

  // Figures & tables
  const figures = [];
  for (const fig of document.querySelectorAll('figure.ltx_figure, figure.ltx_table, figure')) {
    const isTable = /\bltx_table\b/.test(fig.getAttribute('class') || '') || Boolean(fig.querySelector('table'));
    const caption = cleanInline(nodeToLatexMarkdown(fig.querySelector('figcaption')));
    const imgs = [...fig.querySelectorAll('img[src]')].map(i => resolveUrl(i.getAttribute('src'))).filter(Boolean);
    if (!caption && !imgs.length) continue;
    figures.push({
      index: figures.length + 1,
      kind: isTable ? 'table' : 'figure',
      caption,
      imageUrls: imgs,
    });
  }

  // Structured references
  const references = [];
  for (const item of document.querySelectorAll('li.ltx_bibitem, .ltx_biblist li')) {
    const tag = cleanInline(item.querySelector('.ltx_tag_bibitem, .ltx_tag')?.textContent || '');
    const text = cleanInline(item.textContent || '');
    if (!text) continue;
    const links = [...item.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).filter(h => /^https?:\/\//i.test(h || ''));
    const ids = extractIdsFromCitation(`${text} ${links.join(' ')}`);
    references.push({
      index: references.length + 1,
      label: tag || `[${references.length + 1}]`,
      text,
      ...ids,
    });
  }

  return {
    sourceFormat: 'arxiv_html',
    title,
    abstract,
    sections,
    figures,
    references,
  };
}

// ============================================================
// LaTeX source bundle fallback (.tar.gz or single .tex)
// ============================================================
function stripLatexComments(tex) {
  return tex.replace(/(^|[^\\])%[^\n]*/g, '$1');
}

function expandLatexInputs(mainTex, files, depth = 0) {
  if (depth > 4) return mainTex;
  return mainTex.replace(/\\(?:input|include)\{([^}]+)\}/g, (full, target) => {
    const clean = target.trim();
    const candidates = [clean, `${clean}.tex`];
    for (const [name, buf] of files.entries()) {
      if (candidates.some(c => name === c || name.endsWith(`/${c}`))) {
        return expandLatexInputs(buf.toString('utf8'), files, depth + 1);
      }
    }
    return full;
  });
}

export function parseLatexArchive(buffer) {
  let files;
  const textSample = buffer.subarray(0, 512).toString('utf8');
  if (/\\documentclass|\\begin\{document\}/.test(textSample)) {
    files = new Map([['main.tex', Buffer.from(buffer)]]);
  } else {
    files = extractTarGz(buffer);
  }

  // Find root .tex file containing \documentclass or \begin{document}
  let mainTex = null;
  let mainName = '';
  for (const [name, buf] of files.entries()) {
    if (!/\.tex$/i.test(name)) continue;
    const txt = buf.toString('utf8');
    if (/\\documentclass/.test(txt) && /\\begin\{document\}/.test(txt)) {
      if (!mainTex || txt.length > mainTex.length) {
        mainTex = txt;
        mainName = name;
      }
    }
  }
  if (!mainTex) throw new Error('No root LaTeX (.tex) document found in source archive.');

  const expanded = stripLatexComments(expandLatexInputs(mainTex, files));
  const titleMatch = /\\title(?:\[[^\]]*\])?\{([\s\S]*?)\}/.exec(expanded);
  const title = cleanInline((titleMatch?.[1] || '').replace(/\\[a-zA-Z]+\*?(?:\[[^\]]*\])?/g, ' ').replace(/[{}]/g, ''));

  const docBody = /\\begin\{document\}([\s\S]*?)\\end\{document\}/.exec(expanded)?.[1] || expanded;
  const absMatch = /\\begin\{abstract\}([\s\S]*?)\\end\{abstract\}/.exec(docBody);
  const abstract = absMatch ? absMatch[1].trim() : '';

  // Split by \section{...}
  const sections = [];
  if (abstract) {
    sections.push({ index: 1, number: '0', title: 'Abstract', markdown: `## Abstract\n\n${abstract}`, charCount: abstract.length });
  }
  const secRe = /\\section\*?\{([^}]+)\}/g;
  const matches = [...docBody.matchAll(secRe)];
  for (let i = 0; i < matches.length; i++) {
    const secTitle = cleanInline(matches[i][1].replace(/[{}]/g, ''));
    const start = matches[i].index + matches[i][0].length;
    const end = i + 1 < matches.length ? matches[i + 1].index : docBody.length;
    const body = docBody.slice(start, end).trim();
    const markdown = `## ${secTitle}\n\n${body}`;
    sections.push({
      index: sections.length + 1,
      number: String(i + 1),
      title: secTitle,
      markdown,
      charCount: markdown.length,
    });
  }
  if (!sections.length) {
    sections.push({ index: 1, number: '1', title: title || mainName, markdown: docBody.trim(), charCount: docBody.length });
  }

  // Extract \bibitem entries or .bbl references
  const references = [];
  let bibSource = docBody;
  for (const [name, buf] of files.entries()) {
    if (/\.bbl$/i.test(name)) bibSource += '\n' + buf.toString('utf8');
  }
  for (const m of bibSource.matchAll(/\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}([\s\S]*?)(?=\\bibitem|\\end\{thebibliography\}|$)/g)) {
    const label = m[1].trim();
    const text = cleanInline(m[2].replace(/\\newblock/g, ' ').replace(/[{}]/g, ''));
    if (text) {
      references.push({ index: references.length + 1, label, text, ...extractIdsFromCitation(text) });
    }
  }

  // Extract figure captions
  const figures = [];
  for (const m of docBody.matchAll(/\\begin\{(figure|table)\*?\}[\s\S]*?\\caption(?:\[[^\]]*\])?\{([\s\S]*?)\}[\s\S]*?\\end\{\1\*?\}/g)) {
    const kind = m[1];
    const caption = cleanInline(m[2]);
    if (caption) figures.push({ index: figures.length + 1, kind, caption, imageUrls: [] });
  }

  return {
    sourceFormat: 'arxiv_latex',
    title,
    abstract,
    sections,
    figures,
    references,
  };
}
