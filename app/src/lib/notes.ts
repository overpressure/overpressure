// SPDX-License-Identifier: Unlicense
// A release's notes (Markdown as GitHub shows it) in blocks the update dialog draws as text, never as HTML: headings
// ("## …", or a line ending in ":" before a list), paragraphs and lists, with `code` and links inline.

/** A piece of a line: plain text, `code`, or a link (http or https only). */
export type Span = { text: string; code?: boolean; href?: string };

export type Block =
  | { kind: "heading"; spans: Span[] }
  | { kind: "paragraph"; spans: Span[] }
  | { kind: "list"; items: Span[][] };

const BULLET = /^\s*[-*+]\s+/;
const HEADING = /^#{1,6}\s+/;
const INLINE = /`([^`]+)`|(https?:\/\/[^\s)]+)|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g;

/** Split @p line into plain text, `code` and links; **bold** and _emphasis_ (or *emphasis*) markers are dropped. */
export function spans(line: string): Span[] {
  const text = line
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/(^|\s)([_*])(\S[^_*]*?)\2(?=\s|$|[.,;:])/g, "$1$3");
  const out: Span[] = [];
  let at = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > at) out.push({ text: text.slice(at, match.index) });
    if (match[1] !== undefined) out.push({ text: match[1], code: true });
    else if (match[2] !== undefined) out.push({ text: match[2], href: match[2] });
    else out.push({ text: match[3] ?? "", href: match[4] });
    at = match.index + match[0].length;
  }
  if (at < text.length) out.push({ text: text.slice(at) });
  return out;
}

/** Return @p notes as blocks: headings, paragraphs (lines joined) and lists. */
export function blocks(notes: string): Block[] {
  const lines = notes.replace(/\r\n?/g, "\n").split("\n");
  const out: Block[] = [];
  let paragraph: string[] = [];
  let list: Span[][] | null = null;
  const flush = (): void => {
    if (paragraph.length) out.push({ kind: "paragraph", spans: spans(paragraph.join(" ")) });
    paragraph = [];
    if (list) out.push({ kind: "list", items: list });
    list = null;
  };
  lines.forEach((raw, i) => {
    const line = raw.trim();
    if (!line) return flush();
    if (HEADING.test(line)) {
      flush();
      out.push({ kind: "heading", spans: spans(line.replace(HEADING, "")) });
    } else if (BULLET.test(raw)) {
      if (paragraph.length) flush();
      list ??= [];
      list.push(spans(line.replace(BULLET, "")));
    } else if (line.endsWith(":") && BULLET.test(lines[i + 1] ?? "")) {
      flush();
      out.push({ kind: "heading", spans: spans(line.slice(0, -1)) });
    } else {
      if (list) flush();
      paragraph.push(line);
    }
  });
  flush();
  return out;
}
