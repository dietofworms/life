"""Apple Notes via JXA: list folders, search, read, create, append, organise into folders.

Deleting a note only moves it to Recently Deleted (a note already there is refused, since a
delete there is permanent), and only an empty folder can be removed."""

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


# Shared JXA helper: find a folder by name, optionally in one account; refuse an ambiguous name.
_FIND = """
  function findFolder(Notes, name, account) {
    const hits = [];
    Notes.accounts().forEach(a => {
      if (account && a.name() !== account) return;
      a.folders().forEach(f => { if (f.name() === name) hits.push([a.name(), f]); });
    });
    if (!hits.length) throw new Error('No Notes folder named ' + name + (account ? ' in ' + account : ''));
    if (hits.length > 1) throw new Error('More than one folder is named ' + name + ': pass account (' +
      hits.map(h => h[0]).join(', ') + ')');
    return hits[0][1];
  }
  function isRecentlyDeleted(f) { return f.name() === "Recently Deleted"; }
"""


def create_folder(name: str, account: str | None = None) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("Folder name can't be empty.")
    return jxa.run(_FIND + """
      const Notes = Application('Notes');
      const acct = args.account ? Notes.accounts.byName(args.account) : Notes.defaultAccount();
      const acctName = acct.name();
      const existing = acct.folders().filter(f => f.name() === args.name);
      if (existing.length) return {folder: args.name, account: acctName, created: false};
      const f = Notes.Folder({name: args.name});
      acct.folders.push(f);
      return {folder: args.name, account: acctName, created: true};
    """, name=name, account=account)


def move(note_id: str, folder: str, account: str | None = None) -> dict:
    return jxa.run(_FIND + """
      const Notes = Application('Notes');
      const n = Notes.notes.byId(args.id);
      const title = n.name(), from = n.container().name();
      const target = findFolder(Notes, args.folder, args.account);
      if (isRecentlyDeleted(target)) throw new Error('Use delete_note to remove a note.');
      if (from === target.name()) return {id: args.id, title: title, folder: from, moved: false};
      Notes.move(n, {to: target});
      return {id: args.id, title: title, from: from, folder: target.name(), moved: true};
    """, id=note_id, folder=folder, account=account)


def delete(note_id: str) -> dict:
    return jxa.run(_FIND + """
      const Notes = Application('Notes');
      const n = Notes.notes.byId(args.id);
      const title = n.name(), c = n.container();
      if (isRecentlyDeleted(c)) throw new Error('That note is already in Recently Deleted; deleting it there is permanent, so Life won\\'t.');
      Notes.delete(n);
      return {id: args.id, title: title, from: c.name(), deleted: 'moved to Recently Deleted'};
    """, id=note_id)


def delete_folder(folder: str, account: str | None = None) -> dict:
    return jxa.run(_FIND + """
      const Notes = Application('Notes');
      const f = findFolder(Notes, args.folder, args.account);
      if (isRecentlyDeleted(f)) throw new Error("Recently Deleted can't be removed.");
      if (f.notes.length || f.folders.length) throw new Error('Folder ' + args.folder + ' is not empty (' +
        f.notes.length + ' notes, ' + f.folders.length + ' subfolders); move or delete them first.');
      Notes.delete(f);
      return {folder: args.folder, deleted: true};
    """, folder=folder, account=account)


MAX_BULK = 100
BULK_TIMEOUT = 300


def _ids(note_ids: list[str]) -> list[str]:
    ids = list(dict.fromkeys(i for i in note_ids if i))
    if not ids:
        raise ValueError("Pass at least one note id.")
    if len(ids) > MAX_BULK:
        raise ValueError(f"At most {MAX_BULK} notes per call; split the list.")
    return ids


def move_many(note_ids: list[str], folder: str, account: str | None = None) -> dict:
    """Move several notes in one osascript run. Each note succeeds or fails on its own."""
    return jxa.run(_FIND + """
      const Notes = Application('Notes');
      const target = findFolder(Notes, args.folder, args.account);
      if (isRecentlyDeleted(target)) throw new Error('Use delete_notes to remove notes.');
      const moved = [], failed = [];
      args.ids.forEach(id => {
        let title = null;
        try {
          const n = Notes.notes.byId(id);
          title = n.name();
          if (n.passwordProtected()) throw new Error('locked notes can only be moved by hand');
          if (n.container().name() !== target.name()) Notes.move(n, {to: target});
          moved.push({id: id, title: title});
        } catch (e) { failed.push({id: id, title: title, error: String(e.message || e)}); }
      });
      return {folder: target.name(), moved: moved, failed: failed};
    """, _timeout=BULK_TIMEOUT, ids=_ids(note_ids), folder=folder, account=account)


def delete_many(note_ids: list[str]) -> dict:
    """Move several notes to Recently Deleted; notes already there are refused."""
    return jxa.run(_FIND + """
      const Notes = Application('Notes');
      const deleted = [], failed = [];
      args.ids.forEach(id => {
        let title = null;
        try {
          const n = Notes.notes.byId(id);
          title = n.name();
          if (isRecentlyDeleted(n.container())) throw new Error('already in Recently Deleted; deleting there is permanent');
          if (n.passwordProtected()) throw new Error('locked notes can only be deleted by hand');
          Notes.delete(n);
          deleted.push({id: id, title: title});
        } catch (e) { failed.push({id: id, title: title, error: String(e.message || e)}); }
      });
      return {deleted: deleted, failed: failed, note: 'Deleted notes are in Recently Deleted for 30 days.'};
    """, _timeout=BULK_TIMEOUT, ids=_ids(note_ids))
