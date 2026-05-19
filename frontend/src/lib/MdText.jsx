function parseInline(line) {
  const parts = [];
  let rest = line;
  let k = 0;
  while (rest.length > 0) {
    const bold = rest.match(/^(.*?)\*\*(.+?)\*\*/);
    const ital = rest.match(/^(.*?)\*(.+?)\*/);
    const pick = bold && (!ital || bold[0].length <= ital[0].length) ? bold : ital;
    if (!pick) { parts.push(<span key={k++}>{rest}</span>); break; }
    if (pick[1]) parts.push(<span key={k++}>{pick[1]}</span>);
    if (pick === bold)
      parts.push(<strong key={k++} style={{ fontWeight: 700 }}>{pick[2]}</strong>);
    else
      parts.push(<em key={k++}>{pick[2]}</em>);
    rest = rest.slice(pick[0].length);
  }
  return parts;
}

const BLOCKQUOTE_STYLE = {
  borderLeft: "3px solid #a78bfa",
  paddingLeft: 10,
  margin: "8px 0",
  fontStyle: "italic",
  color: "inherit",
};

export default function MdText({ text, streaming, color }) {
  const lines = text.split("\n");
  const els = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    // Markdown blockquote: lines starting with "> "
    if (line.trimStart().startsWith(">")) {
      const blockLines = [];
      while (i < lines.length && lines[i].trimStart().startsWith(">")) {
        blockLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      els.push(
        <div key={`bq-${i}`} style={BLOCKQUOTE_STYLE}>
          {blockLines.map((bl, bi) => (
            <div key={bi} style={{ minHeight: bl === "" ? "0.4em" : undefined }}>
              {parseInline(bl)}
            </div>
          ))}
        </div>
      );
      continue;
    }
    // Transliteration line: italic (*...*) immediately followed by a "quoted" translation
    // — model forgot '>'' but the pattern is still recognisable
    const isItalicOnly = /^\*[^*]+\*$/.test(line.trim());
    const nextLine = lines[i + 1] || "";
    const nextIsQuote = nextLine.trimStart().startsWith('"') && nextLine.trimEnd().endsWith('"');
    if (isItalicOnly && nextIsQuote) {
      els.push(
        <div key={`trlit-${i}`} style={BLOCKQUOTE_STYLE}>
          <div>{parseInline(line)}</div>
          <div>{parseInline(nextLine)}</div>
        </div>
      );
      i += 2;
      continue;
    }
    // Standalone quoted line e.g. "karmany evadhikaras..."
    const isQuote = line.trimStart().startsWith('"') && line.trimEnd().endsWith('"');
    els.push(
      <div key={i} style={isQuote ? BLOCKQUOTE_STYLE : { minHeight: line === "" ? "0.6em" : undefined }}>
        {parseInline(line)}
      </div>
    );
    i++;
  }
  return <div style={{ lineHeight: 1.6, color }}>{els}{streaming && <span style={{ opacity: 0.5 }}>▌</span>}</div>;
}
