interface SseFrame { id?: string; event: { type: string } & Record<string, unknown> }

export class SseDecoder {
  private buf = '';
  malformed = 0;

  push(chunk: string): SseFrame[] {
    this.buf += chunk;
    const hold = this.buf.endsWith('\r') ? '\r' : '';
    const norm = (hold ? this.buf.slice(0, -1) : this.buf).replace(/\r\n?/g, '\n');
    const lastSep = norm.lastIndexOf('\n\n');
    if (lastSep < 0) {
      this.buf = norm + hold;
      return [];
    }
    this.buf = norm.slice(lastSep + 2) + hold;
    return norm.slice(0, lastSep).split('\n\n').flatMap((f) => this.frame(f));
  }

  end(): SseFrame[] {
    const rest = this.buf.replace(/\r\n?/g, '\n');
    this.buf = '';
    return rest.trim() ? this.frame(rest) : [];
  }

  private frame(text: string): SseFrame[] {
    let id: string | undefined;
    const data: string[] = [];
    for (const line of text.split('\n')) {
      if (!line || line.startsWith(':')) continue;
      const colon = line.indexOf(':');
      const field = colon < 0 ? line : line.slice(0, colon);
      let value = colon < 0 ? '' : line.slice(colon + 1);
      if (value.startsWith(' ')) value = value.slice(1);
      if (field === 'data') data.push(value);
      else if (field === 'id') id = value;
    }
    if (!data.length) return [];
    try {
      const ev: unknown = JSON.parse(data.join('\n'));
      if (ev !== null && typeof ev === 'object' && !Array.isArray(ev) && typeof (ev as { type?: unknown }).type === 'string') {
        return [{ id, event: ev as SseFrame['event'] }];
      }
    } catch {
    }
    this.malformed += 1;
    return [];
  }
}

export function parseSseText(text: string): { frames: SseFrame[]; malformed: number } {
  const d = new SseDecoder();
  const frames = [...d.push(text), ...d.end()];
  return { frames, malformed: d.malformed };
}

export async function* readSse(body: ReadableStream<Uint8Array>, decoder = new SseDecoder()): AsyncIterable<SseFrame> {
  const reader = body.getReader();
  const dec = new TextDecoder();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    yield* decoder.push(dec.decode(value, { stream: true }));
  }
  yield* decoder.push(dec.decode());
  yield* decoder.end();
}
