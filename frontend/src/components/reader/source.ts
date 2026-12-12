// Keep the reader's source formatting independent of generated Markdown.
function escapeText(text: string) {
  return text.replace(/[&<>"]/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;',
  })[character]!);
}

function inline(text: string): string {
  const tokens = /\*\*(.+?)\*\*|\*(.+?)\*|\x60(.+?)\x60|(https?:\/\/[^\s<]+)/g;
  let result = '';
  let start = 0;
  for (const match of text.matchAll(tokens)) {
    result += escapeText(text.slice(start, match.index));
    const [, bold, italic, code, url] = match;
    if (bold) result += '<strong>' + inline(bold) + '</strong>';
    else if (italic) result += '<em>' + inline(italic) + '</em>';
    else if (code) result += '<code>' + escapeText(code) + '</code>';
    else result += '<a href="' + escapeText(url) + '" target="_blank" rel="noopener" class="reader-source-link">' + escapeText(url) + '</a>';
    start = match.index + match[0].length;
  }
  return result + escapeText(text.slice(start));
}

function paragraph(text: string) {
  return '<p>' + inline(text) + '</p>';
}

function formatBlock(block: string) {
  const lines = block.split('\n');
  const [first, ...rest] = lines;
  if (first.startsWith('\x60\x60\x60')) {
    const code = lines.map(line => line.replace(/^\x60{3}\w*/, '').replace(/\x60{3}$/, '')).join('\n').trim();
    return '<pre><code>' + escapeText(code) + '</code></pre>';
  }
  if (first.startsWith('>')) {
    return '<blockquote>' + lines.map(line => inline(line.replace(/^>\s*/, ''))).join('<br>') + '</blockquote>';
  }
  const heading = /^(#{1,3})\s(.+)/.exec(first);
  if (heading) {
    const tag = 'h' + (heading[1].length + 1);
    return '<' + tag + '>' + inline(heading[2]) + '</' + tag + '>' + (rest.length ? paragraph(rest.join(' ')) : '');
  }
  if (!rest.length && first === first.toUpperCase() && first.replace(/\s/g, '').length > 3 &&
      first.length < 70 && !/[.?!,;]/.test(first) && !/^https?:\/\//i.test(first)) {
    return '<h2>' + escapeText(first) + '</h2>';
  }
  const bullet = /^[-*•]\s/;
  const numbered = /^\d+[.)]\s/;
  const marker = bullet.test(first) ? bullet : numbered.test(first) ? numbered : undefined;
  if (marker) {
    const tag = marker === bullet ? 'ul' : 'ol';
    const items = lines.filter(line => marker.test(line)).map(line => '<li>' + inline(line.replace(marker, '')) + '</li>');
    const trailing = lines.filter(line => !marker.test(line));
    return '<' + tag + '>' + items.join('') + '</' + tag + '>' + (trailing.length ? paragraph(trailing.join(' ')) : '');
  }
  if (lines.every(line => /^[\w\s\-/]+:\s+.+/.test(line))) {
    return lines.map(line => {
      const colon = line.indexOf(':');
      return '<p><strong>' + escapeText(line.slice(0, colon).trim()) + ':</strong> ' + inline(line.slice(colon + 1).trim()) + '</p>';
    }).join('');
  }
  return paragraph(lines.join(' ').replace(/(?<=[.!?]\s)([a-z])/g, character => character.toUpperCase()));
}

export function readerSource(raw: string) {
  const normalized = raw.replace(/\r\n/g, '\n').replace(/\t/g, '  ').replace(/ {2,}/g, ' ')
    .replace(/\n{3,}/g, '\n\n').replace(/ *\n */g, '\n').trim();
  return normalized ? normalized.split(/\n\n+/).map(formatBlock).join('') : '<p class="reader-empty">No content available.</p>';
}
