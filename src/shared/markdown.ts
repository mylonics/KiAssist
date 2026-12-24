/** Markdown with code highlighting and formulas, for every window. */
import { marked } from 'marked';
import hljs from 'highlight.js';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import DOMPurify from 'dompurify';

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

/**
 * Render LaTeX math expressions using KaTeX.
 * Protects math blocks from the markdown parser by replacing them with
 * placeholders, running marked, then restoring the rendered KaTeX HTML.
 */
function renderMath(html: string): { text: string; placeholders: string[] } {
  const placeholders: string[] = [];
  const ph = (i: number) => `\x00MATH${i}\x00`;

  html = html.replace(/\$\$([\s\S]+?)\$\$/g, (_match, tex: string) => {
    try {
      placeholders.push(katex.renderToString(tex.trim(), { displayMode: true, throwOnError: false }));
    } catch {
      placeholders.push(`<span class="katex-error">${tex}</span>`);
    }
    return ph(placeholders.length - 1);
  });

  html = html.replace(/(?<!\$)\$(?!\$)([^\n$]+?)(?<!\$)\$(?!\$)/g, (_match, tex: string) => {
    try {
      placeholders.push(katex.renderToString(tex.trim(), { displayMode: false, throwOnError: false }));
    } catch {
      placeholders.push(`<span class="katex-error">${tex}</span>`);
    }
    return ph(placeholders.length - 1);
  });

  return { text: html, placeholders };
}

function restoreMath(html: string, placeholders: string[]): string {
  return html.replace(/\x00MATH(\d+)\x00/g, (_m, idx) => placeholders[Number(idx)] ?? '');
}

/** Render the model's Markdown, or a user's text as it is, to safe HTML. */
export function renderMarkdown(text: string, isUser: boolean = false): string {
  if (!text) return '';
  if (isUser) {
    return text
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/\n/g, '<br>');
  }
  const { text: protectedText, placeholders } = renderMath(text);
  const rawHtml = marked.parse(protectedText) as string;
  const html = DOMPurify.sanitize(rawHtml, { ADD_TAGS: ['span'], ADD_ATTR: ['class', 'style', 'aria-hidden'] });
  return restoreMath(html, placeholders);
}
