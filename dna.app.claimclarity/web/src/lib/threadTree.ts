import type { ID } from './contract';

type Node = { id: ID; role: 'user' | 'assistant'; parentId?: ID; editOf?: ID; regenerateOf?: ID };

export function foldThread<M extends Node>(msgs: M[]): { visible: M[]; branches: Record<number, { versions: M[][]; idx: number }> } {
  if (msgs.length === 0) return { visible: [], branches: {} };
  const byId = new Map(msgs.map((m) => [m.id, m]));
  const order = new Map(msgs.map((m, i) => [m.id, i]));
  const parent = new Map<ID, ID | null>();
  msgs.forEach((m, i) => {
    const earlier = (id?: ID) => !!id && byId.has(id) && order.get(id)! < i;
    const p = earlier(m.parentId) ? m.parentId!
      : earlier(m.regenerateOf) ? parent.get(m.regenerateOf!) ?? null
      : earlier(m.editOf) ? parent.get(m.editOf!) ?? null
      : i > 0 ? msgs[i - 1].id : null;
    parent.set(m.id, p);
  });
  const children = new Map<ID | null, M[]>();
  for (const m of msgs) {
    const p = parent.get(m.id)!;
    children.set(p, [...(children.get(p) ?? []), m]);
  }
  const tail = (m: M): M[] => {
    const out = [m];
    for (let k = children.get(m.id); k?.length; k = children.get(out[out.length - 1].id)) out.push(k[k.length - 1]);
    return out;
  };
  const pathTo = (leaf: M): M[] => {
    const out: M[] = [];
    for (let m: M | undefined = leaf; m; m = byId.get(parent.get(m.id) ?? '')) out.unshift(m);
    return out;
  };
  const visible = pathTo(msgs[msgs.length - 1]);
  const branches: Record<number, { versions: M[][]; idx: number }> = {};
  visible.forEach((m, i) => {
    if (m.role !== 'user') return;
    const sibs = (children.get(parent.get(m.id)!) ?? []).filter((s) => s.role === 'user');
    const versions: M[][] = [];
    let idx = 0;
    for (const s of sibs) {
      const answers = (children.get(s.id) ?? []).filter((a) => a.role === 'assistant');
      if (s.id === m.id && answers.length > 1) {
        for (const a of answers) {
          if (a.id === visible[i + 1]?.id) { idx = versions.length; versions.push(visible.slice(i)); }
          else versions.push([s, ...tail(a)]);
        }
      } else {
        if (s.id === m.id) idx = versions.length;
        versions.push(s.id === m.id ? visible.slice(i) : tail(s));
      }
    }
    if (versions.length < 2) return;
    branches[i] = { versions, idx };
  });
  return { visible, branches };
}
