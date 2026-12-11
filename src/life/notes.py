"""Apple Notes via JXA: list folders, search, read, create, append. Deliberately no delete."""

from __future__ import annotations

import html

from . import jxa

MAX_TEXT = 20_000


def _to_html(text: str) -> str:
    lines = text.splitlines() or [""]
    return "".join(f"<div>{html.escape(line) or '<br>'}</div>" for line in lines)


def list_folders() -> list[dict]:
    return jxa.run("""
      const Notes = Application('Notes');
      const out = [];
      Notes.accounts().forEach(a => a.folders().forEach(f => {
        out.push({account: a.name(), folder: f.name(), notes: f.notes.length});
      }));
      return out;
    """)


def search(query: str | None = None, folder: str | None = None, limit: int = 20) -> list[dict]:
    # Bulk-fetch ids and dates in one Apple Event each, sort locally, then load details for the top N.
    return jxa.run("""
      const Notes = Application('Notes');
      let coll = Notes;
      if (args.folder) {
        const hits = [];
        Notes.accounts().forEach(a => a.folders().forEach(f => { if (f.name() === args.folder) hits.push(f); }));
        if (!hits.length) throw new Error('No Notes folder named ' + args.folder);
        coll = hits[0];
      }
      const set = coll.notes;
      const ids = set.id(), dates = set.modificationDate();
      let rows = ids.map((id, i) => [id, dates[i], i]);
      if (args.query) {
        // Notes' own whose-filter on body text is very slow; bulk-fetch and match locally (case-insensitive).
        const q = args.query.toLowerCase(), names = set.name(), texts = set.plaintext();
        rows = rows.filter(([, , i]) => (names[i] || '').toLowerCase().includes(q) || (texts[i] || '').toLowerCase().includes(q));
      }
      const order = rows.sort((a, b) => b[1] - a[1]).slice(0, args.limit);
      return order.map(([id, d]) => {
        const n = Notes.notes.byId(id);
        const locked = n.passwordProtected();
        return {id: id, title: n.name(), folder: n.container().name(), modified: d.toISOString(),
                locked: locked, snippet: locked ? null : n.plaintext().slice(0, 200)};
      });
    """, query=query, folder=folder, limit=max(1, min(limit, 100)))


def read(note_id: str) -> dict:
    r = jxa.run("""
      const n = Application('Notes').notes.byId(args.id);
      if (n.passwordProtected()) return {id: args.id, title: n.name(), locked: true};
      return {id: n.id(), title: n.name(), folder: n.container().name(),
              created: n.creationDate().toISOString(), modified: n.modificationDate().toISOString(),
              text: n.plaintext()};
    """, id=note_id)
    if r.get("text") and len(r["text"]) > MAX_TEXT:
        r["text"] = r["text"][:MAX_TEXT]
        r["truncated"] = True
    return r


def create(title: str, body: str = "", folder: str | None = None) -> dict:
    return jxa.run("""
      const Notes = Application('Notes');
      let target = Notes.defaultAccount().defaultFolder();
      if (args.folder) {
        const hits = [];
        Notes.accounts().forEach(a => a.folders().forEach(f => { if (f.name() === args.folder) hits.push(f); }));
        if (!hits.length) throw new Error('No Notes folder named ' + args.folder);
        target = hits[0];
      }
      const n = Notes.Note({name: args.title, body: args.html});
      target.notes.push(n);
      return {id: n.id(), title: n.name(), folder: target.name()};
    """, title=title, html=f"<h1>{html.escape(title)}</h1>" + _to_html(body), folder=folder)


def append(note_id: str, text: str) -> dict:
    return jxa.run("""
      const n = Application('Notes').notes.byId(args.id);
      if (n.passwordProtected()) throw new Error('That note is locked.');
      n.body = n.body() + args.html;
      return {id: n.id(), title: n.name(), modified: n.modificationDate().toISOString()};
    """, id=note_id, html=_to_html(text))
