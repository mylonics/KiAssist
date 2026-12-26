/** Markdown with code highlighting and formulas, for every window. */
import { marked } from 'marked';
import hljs from 'highlight.js';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import DOMPurify from 'dompurify';
import { linkNames, NO_NAMES, type KnownNames } from './names';

// Configure marked with code highlighting
marked.use({
  renderer: {
    code({ text, lang }: { text: string; lang?: string }): string {
      const validLang = lang && hljs.getLanguage(lang) ? lang : undefined;
      const highlighted = validLang
        ? hljs.highlight(text, { language: validLang }).value
        : hljs.highlightAuto(text).value;
      return `<pre><code class="hljs${validLang ? ` language-${validLang}` : ''}">${highlighted}</code></pre>`;
    }
  },
  breaks: true,
});

const escapeHtml = (text: string) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

/** Blocks and pieces of code, in which a dollar sign is a dollar sign. */
const CODE = /(```[\s\S]*?(?:```|$)|`[^`\n]+`)/;
const DISPLAY = /\$\$([\s\S]+?)\$\$/g;
/** No blank inside the dollar signs and no digit after them: "$5.60 to $7" and "US$5/US$6" are prices. */
const INLINE = /(?<![\\$\w])\$(?![\s$])([^\n$]*?[^\s$\\])\$(?![\d$])/g;

/**
 * Render LaTeX math expressions using KaTeX.
 * Protects math blocks from the markdown parser by replacing them with
 * placeholders, running marked, then restoring the rendered KaTeX HTML.
 */
function renderMath(text: string): { text: string; placeholders: string[] } {
  const placeholders: string[] = [];
  const formula = (displayMode: boolean) => (_match: string, tex: string) => {
    try {
      placeholders.push(katex.renderToString(tex.trim(), { displayMode, throwOnError: false }));
    } catch {
      placeholders.push(`<span class="katex-error">${escapeHtml(tex)}</span>`);
    }
    return `\uE000${placeholders.length - 1}\uE001`; // private characters, which HTML keeps
  };
  const pieces = text.split(CODE).map((piece, at) =>
    at % 2 ? piece : piece.replace(DISPLAY, formula(true)).replace(INLINE, formula(false)));
  return { text: pieces.join(''), placeholders };
}

function restoreMath(html: string, placeholders: string[]): string {
  return html.replace(/\uE000(\d+)\uE001/g, (_m, idx) => placeholders[Number(idx)] ?? '');
}

/**
 * Render the model's Markdown, or a user's text as it is, to safe HTML.  Known parts and nets become buttons.
 * *link* can turn more of it into buttons.
 */
export function renderMarkdown(text: string, isUser: boolean = false, names: KnownNames = NO_NAMES, link = (html: string) => html): string {
  if (!text) return '';
  if (isUser) return escapeHtml(text).replace(/\n/g, '<br>');
  const { text: protectedText, placeholders } = renderMath(text);
  const rawHtml = link(linkNames(marked.parse(protectedText) as string, names));
  const html = DOMPurify.sanitize(rawHtml, { ADD_TAGS: ['span'], ADD_ATTR: ['class', 'style', 'aria-hidden'] });
  return restoreMath(html, placeholders);
}
