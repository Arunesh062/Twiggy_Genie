"use client";

import React from "react";

/**
 * Lightweight, safe Markdown renderer for Genie chat messages.
 *
 * Security: renders pure React JSX elements only — NEVER uses
 * `dangerouslySetInnerHTML` and never interprets raw HTML tags.
 * Supports: **bold**, *italic*, `inline code`, bullet lists, numbered lists,
 * and line breaks/paragraphs with mobile-friendly wrapping.
 */

const INLINE_TOKEN_RE =
  /(\*\*[^*\n]+\*\*|`[^`\n]+`|\*[^*\n]+\*)/g;

function renderInline(text: string, keyPrefix: string): React.ReactNode[] {
  const parts: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let idx = 0;

  INLINE_TOKEN_RE.lastIndex = 0;
  while ((match = INLINE_TOKEN_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    const key = `${keyPrefix}-${idx++}`;
    if (token.startsWith("**") && token.endsWith("**") && token.length > 4) {
      parts.push(
        <strong key={key} className="font-semibold text-stone-900">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith("`") && token.endsWith("`") && token.length > 2) {
      parts.push(
        <code
          key={key}
          className="rounded bg-stone-100 px-1 py-0.5 font-mono text-[0.85em] text-stone-800"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("*") && token.endsWith("*") && token.length > 2) {
      parts.push(
        <em key={key} className="italic">
          {token.slice(1, -1)}
        </em>,
      );
    } else {
      parts.push(token);
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return parts;
}

const BULLET_RE = /^\s*[-*•]\s+(.*)$/;
const ORDERED_RE = /^\s*\d+[.)]\s+(.*)$/;

export function ChatMarkdown({ content }: { content: string }) {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;
  let blockKey = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Skip blank lines between blocks
    if (line.trim() === "") {
      i++;
      continue;
    }

    // Bullet list
    if (BULLET_RE.test(line)) {
      const items: React.ReactNode[] = [];
      let itemIdx = 0;
      while (i < lines.length) {
        const m = BULLET_RE.exec(lines[i]);
        if (!m) break;
        items.push(
          <li key={`li-${blockKey}-${itemIdx++}`} className="break-words pl-0.5">
            {renderInline(m[1], `ul-${blockKey}-${itemIdx}`)}
          </li>,
        );
        i++;
      }
      blocks.push(
        <ul
          key={`ul-${blockKey++}`}
          className="my-1.5 list-disc space-y-1 pl-5 text-inherit"
        >
          {items}
        </ul>,
      );
      continue;
    }

    // Ordered list
    if (ORDERED_RE.test(line)) {
      const items: React.ReactNode[] = [];
      let itemIdx = 0;
      while (i < lines.length) {
        const m = ORDERED_RE.exec(lines[i]);
        if (!m) break;
        items.push(
          <li key={`oli-${blockKey}-${itemIdx++}`} className="break-words pl-0.5">
            {renderInline(m[1], `ol-${blockKey}-${itemIdx}`)}
          </li>,
        );
        i++;
      }
      blocks.push(
        <ol
          key={`ol-${blockKey++}`}
          className="my-1.5 list-decimal space-y-1 pl-5 text-inherit"
        >
          {items}
        </ol>,
      );
      continue;
    }

    // Paragraph (consecutive non-empty, non-list lines preserve single line breaks)
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !BULLET_RE.test(lines[i]) &&
      !ORDERED_RE.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i++;
    }

    blocks.push(
      <p key={`p-${blockKey++}`} className="break-words leading-relaxed">
        {paraLines.map((pl, lineIdx) => (
          <React.Fragment key={`pl-${blockKey}-${lineIdx}`}>
            {lineIdx > 0 && <br />}
            {renderInline(pl, `p-${blockKey}-${lineIdx}`)}
          </React.Fragment>
        ))}
      </p>,
    );
  }

  return <div className="space-y-1.5 break-words">{blocks}</div>;
}
