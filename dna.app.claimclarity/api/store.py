from __future__ import annotations

import csv
import datetime
import io
import re
import threading
import time
from dataclasses import dataclass

from api.feedback import apply as apply_feedback
from api.ids import new_id

DEFAULT_TITLE = "New analysis"
MAX_TITLE = 120
SNIPPET_RADIUS = 48


@dataclass(frozen=True)
class Principal:
    customer: str
    user: str


def clean_title(title: str) -> str:
    text = " ".join(title.split())
    if any(ord(ch) < 32 for ch in text):
        raise ValueError("title has control characters")
    return text[:MAX_TITLE] or DEFAULT_TITLE


def message_text(message: dict) -> str:
    chunks = [message.get("text") or ""]
    for part in message.get("parts") or []:
        if part.get("type") in ("text", "reasoning") and isinstance(part.get("text"), str):
            chunks.append(part["text"])
        elif part.get("type") in ("callout",):
            chunks.extend(str(i.get("text", "")) for i in part.get("items") or [] if isinstance(i, dict))
    return "\n".join(c for c in chunks if c)


def find_snippet(conv: dict, query: str) -> str | None:
    q = query.casefold()
    if q in conv["title"].casefold():
        return conv["title"][:2 * SNIPPET_RADIUS]
    for message in conv["messages"]:
        text = " ".join(message_text(message).split())
        at = text.casefold().find(q)
        if at >= 0:
            start, end = max(0, at - SNIPPET_RADIUS), min(len(text), at + len(query) + SNIPPET_RADIUS)
            return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")
    return None


def flags(conv: dict) -> dict:
    return {"pinned": bool(conv.get("pinned")), "archived": bool(conv.get("archived"))}


def apply_update(conv: dict, title: str | None, pinned: bool | None, archived: bool | None) -> dict:
    if title is not None:
        conv["title"] = clean_title(title)
    if archived is not None:
        conv["archived"] = archived
        if archived:
            conv["pinned"], conv["pinnedAt"] = False, None
    if pinned is not None:
        if pinned and not conv.get("pinned"):
            conv["pinnedAt"] = time.time()
        elif not pinned:
            conv["pinnedAt"] = None
        conv["pinned"] = pinned
        if pinned:
            conv["archived"] = False
    return {"id": conv["id"], "title": conv["title"], "updatedAt": iso_utc(conv["updatedAt"]), **flags(conv)}


def unarchive_on_user_message(conv: dict, message: dict) -> None:
    if message.get("role") == "user" and conv.get("archived"):
        conv["archived"] = False


def page(convs: list[dict], cursor: str | None, size: int, query: str | None, archived: str = "include") -> dict:
    if query:
        query = query.strip()[:200]
    if archived == "exclude":
        convs = [c for c in convs if not c.get("archived")]
    elif archived == "only":
        convs = [c for c in convs if c.get("archived")]
    if not query:
        convs = sorted(convs, key=lambda c: (not c.get("pinned"), -(c.get("pinnedAt") or 0) if c.get("pinned") else 0))
    rows = []
    for c in convs:
        item = {"id": c["id"], "title": c["title"], "updatedAt": iso_utc(c["updatedAt"]),
                "messageCount": len(c["messages"]), **flags(c)}
        if query:
            snippet = find_snippet(c, query)
            if snippet is None:
                continue
            item["snippet"] = snippet
        rows.append(item)
    try:
        start = max(0, int(cursor or 0))
    except ValueError:
        start = 0
    out = {"items": rows[start:start + size]}
    if start + size < len(rows):
        out["next"] = str(start + size)
    return out


class InMemoryTranscriptStore:
    page_size = 50

    def __init__(self, audit=None):
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}
        self._owners: dict[str, Principal] = {}
        self._audit = audit or (lambda event, **kw: None)

    def list_conversations(self, principal, cursor=None, query=None, archived="include"):
        with self._lock:
            mine = sorted((c for cid, c in self._items.items() if self._owners[cid] == principal),
                          key=lambda c: c["updatedAt"], reverse=True)
            snapshot = [{**c, "messages": list(c["messages"])} for c in mine]
        return page(snapshot, cursor, self.page_size, query, archived)

    def get_conversation(self, principal, conversation_id):
        with self._lock:
            conv = self._mine(principal, conversation_id)
            if conv is None:
                return None
            return {"id": conv["id"], "title": conv["title"], "updatedAt": iso_utc(conv["updatedAt"]), **flags(conv),
                    "messages": [dict(m) for m in conv["messages"]]}

    def append_message(self, principal, conversation_id, message, *, create_if_missing=True):
        with self._lock:
            conv = self._items.get(conversation_id)
            if conv is None:
                if not create_if_missing:
                    return
                conv = {"id": conversation_id, "title": DEFAULT_TITLE, "updatedAt": time.time(), "messages": []}
                self._items[conversation_id] = conv
                self._owners[conversation_id] = principal
            elif self._owners[conversation_id] != principal:
                raise PermissionError("conversation belongs to another principal")
            unarchive_on_user_message(conv, message)
            conv["messages"].append(dict(message))
            conv["updatedAt"] = time.time()

    def update_conversation(self, principal, conversation_id, *, title=None, pinned=None, archived=None):
        if title is not None:
            clean_title(title)
        with self._lock:
            conv = self._mine(principal, conversation_id)
            if conv is None:
                return None
            return apply_update(conv, title, pinned, archived)

    def auto_title(self, principal, conversation_id, title):
        with self._lock:
            conv = self._mine(principal, conversation_id)
            if conv is None or conv["title"] != DEFAULT_TITLE:
                return False
            conv["title"] = clean_title(title)
            return True

    def set_feedback(self, principal, conversation_id, message_id, feedback):
        with self._lock:
            conv = self._mine(principal, conversation_id)
            return "missing" if conv is None else apply_feedback(conv, message_id, feedback)

    def owned_by_other(self, principal, conversation_id) -> bool:
        with self._lock:
            owner = self._owners.get(conversation_id)
        return owner is not None and owner != principal

    def delete_conversation(self, principal, conversation_id):
        with self._lock:
            if self._mine(principal, conversation_id) is None:
                return False
            del self._items[conversation_id], self._owners[conversation_id]
        self._audit("conversation_deleted", customer=principal.customer, user=principal.user,
                    conversation_id=conversation_id)
        return True

    def _mine(self, principal, conversation_id):
        conv = self._items.get(conversation_id)
        if conv is None or self._owners.get(conversation_id) != principal:
            return None
        return conv


def csv_filename(title: str | None, when: float | None = None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (title or "table").lower())
    slug = re.sub(r"^_|_$", "", slug)[:48] or "table"
    day = datetime.datetime.fromtimestamp(time.time() if when is None else when, datetime.timezone.utc).date()
    return f"claimclarity_{slug}_{day.isoformat()}.csv"


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def defuse_cell(value):
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


@dataclass
class Download:
    id: str
    owner: Principal
    name: str
    columns: list
    rows: list
    expires_at: float
    conversation_id: str | None = None

    def csv_bytes(self) -> bytes:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow([defuse_cell(c) for c in self.columns])
        for row in self.rows:
            writer.writerow(["" if v is None else defuse_cell(v) for v in row])
        return buf.getvalue().encode("utf-8")


class DownloadRegistry:
    def __init__(self, ttl_seconds: float = 900.0):
        self.ttl = ttl_seconds
        self._lock = threading.Lock()
        self._items: dict[str, Download] = {}

    def put(self, owner: Principal, name: str, columns: list, rows: list,
            conversation_id: str | None = None) -> Download:
        item = Download(new_id("f_"), owner, name, list(columns), [list(r) for r in rows], time.time() + self.ttl,
                        conversation_id)
        with self._lock:
            self._purge()
            self._items[item.id] = item
        return item

    def get(self, owner: Principal, download_id: str) -> Download | None:
        with self._lock:
            self._purge()
            item = self._items.get(download_id)
        if item is None or item.owner != owner:
            return None
        return item

    def scoped(self, conversation_id: str | None) -> "_ScopedDownloads":
        return _ScopedDownloads(self, conversation_id)

    def revoke(self, owner: Principal, conversation_id: str | None = None) -> int:
        with self._lock:
            keys = [k for k, v in self._items.items()
                    if v.owner == owner and (conversation_id is None or v.conversation_id == conversation_id)]
            for key in keys:
                del self._items[key]
        return len(keys)

    def _purge(self):
        now = time.time()
        for key in [k for k, v in self._items.items() if v.expires_at < now]:
            del self._items[key]


class _ScopedDownloads:
    def __init__(self, registry: DownloadRegistry, conversation_id: str | None):
        self._registry, self._conversation_id = registry, conversation_id

    def put(self, owner: Principal, name: str, columns: list, rows: list) -> Download:
        return self._registry.put(owner, name, columns, rows, self._conversation_id)


def iso_utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
