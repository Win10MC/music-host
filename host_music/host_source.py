# Copyright (c) 2026 Music Host contributors
# SPDX-License-Identifier: MIT
"""Independent host-side API client for a local slskd instance.

Only trusted host configuration can select a service, filesystem root or pinned
remote path. Browsers can request catalog metadata but never submit a filename.
"""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
import uuid


class SourceError(RuntimeError):
    """A diagnostic safe to send to the playback application."""


_MAX_FILE = 50 * 1024**2
_MAX_RESPONSE = 3 * 1024**2
_FORMATS = {".mp3", ".flac", ".ogg", ".opus", ".m4a", ".wav", ".aac"}


def enabled():
    return bool(os.getenv("MUSIC_SLSKD_CATALOG") and os.getenv("SLSKD_API_KEY"))


def _call(port, resource, body=None):
    # Ignore HTTP_PROXY and redirects. The API key belongs only on loopback.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        headers = {"X-API-Key": os.environ["SLSKD_API_KEY"], "Content-Type": "application/json"}
        conn.request("GET" if body is None else "POST", "/api/v0/" + resource,
                     None if body is None else json.dumps(body).encode(), headers)
        reply = conn.getresponse()
        if not 200 <= reply.status < 300:
            raise SourceError(f"The host download service returned HTTP {reply.status}.")
        data = reply.read(_MAX_RESPONSE + 1)
        if len(data) > _MAX_RESPONSE:
            raise SourceError("The host download service returned too many results.")
        return json.loads(data)
    except (OSError, ValueError, http.client.HTTPException):
        raise SourceError("Check the local download service and its API settings.") from None
    finally:
        conn.close()


def _name(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(text)).casefold()))


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 200 and value.isprintable() and value.strip()


def _safe_file(filename, size):
    if type(size) is not int or not 0 < size <= _MAX_FILE or not isinstance(filename, str):
        return None
    parts = filename.replace("\\", "/").split("/")
    if len(filename) > 1024 or any(not _text(p) or p in (".", "..") or p.endswith((".", " "))
                                  or re.search(r'[<>:"|?*]', p) for p in parts):
        return None
    leaf = parts[-1]
    if re.match(r"(?i)^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)", leaf):
        return None
    return leaf if Path(leaf).suffix.lower() in _FORMATS else None


def _choose(track, responses):
    """Only an exact, version-preserving title with artist and duration can win."""
    artist, title = _name(track["artist"]), _name(track["title"])
    version = _name(track.get("version") or "")
    if not artist or not title:
        return None
    if version and version not in title:
        title += " " + version
    possible = []
    for peer in responses:
        if not _text(peer.get("username")) or not peer.get("hasFreeUploadSlot"):
            continue
        for song in peer.get("files", ()):
            if song.get("isLocked"):
                continue
            leaf = _safe_file(song.get("filename"), song.get("size"))
            seconds = song.get("length")
            if not leaf or type(seconds) not in (int, float) or not abs(seconds - track["duration"]) <= 2:
                continue
            stem = re.sub(r"^\s*\d{1,3}[. _-]+", "", Path(leaf).stem)
            if _name(stem) != artist + " " + title:
                continue
            possible.append({"username": peer["username"], "filename": song["filename"], "size": song["size"]})
    # Distinct encodings can also be distinct recordings. Never silently
    # substitute one when the host hasn't pinned the desired result.
    return possible[0] if len(possible) == 1 else None


def _search(port, track, cancelled):
    search_id = str(uuid.uuid4())
    query = " ".join((track["artist"], track["title"]))[:240]
    started = _call(port, "searches", {"id": search_id, "searchText": query, "searchTimeout": 5,
                                      "responseLimit": 24, "fileLimit": 180})
    if started.get("id") != search_id:
        raise SourceError("The local service returned a different search.")
    deadline = time.monotonic() + 12
    while not started.get("isComplete"):
        if cancelled() or time.monotonic() > deadline:
            return None
        time.sleep(0.45)
        started = _call(port, "searches/" + search_id)
    return _choose(track, _call(port, "searches/" + search_id + "/responses"))


def _read(root, directory, leaf, offset, size):
    """Close each read handle promptly so the daemon can finalize on Windows."""
    path = root / directory / leaf
    try:
        if path.parent.is_symlink() or path.is_symlink() or path.resolve() != path:
            raise SourceError("The host download location is invalid.")
        with path.open("rb") as source:
            meta = os.fstat(source.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not offset <= meta.st_size <= size:
                raise SourceError("The downloaded file changed during playback.")
            source.seek(offset)
            return source.read(min(65536, size - offset))
    except (FileNotFoundError, PermissionError):
        return b""


def _follow(config, track, pinned, cancelled):
    port = config.get("port", 5030)
    if type(port) is not int or not 1 <= port <= 65535:
        raise SourceError("Invalid local download service port.")
    downloads = Path(config["downloads"]).resolve(strict=True)
    partial = Path(config["incomplete"]).resolve(strict=True) if config.get("incomplete") else None
    if not downloads.is_dir() or (partial and (not partial.is_dir() or partial == downloads)):
        raise SourceError("Check the host download directories.")
    selected = pinned or _search(port, track, cancelled)
    if cancelled():
        return
    if not selected:
        raise SourceError("No unique match. Select a specific recording on the host PC.")
    name, size, username = selected.get("filename"), selected.get("size"), selected.get("username")
    leaf = _safe_file(name, size)
    if not leaf or not _text(username):
        raise SourceError("This source did not identify a supported audio file.")
    batch = uuid.uuid4()
    folder = "hostmusic-" + batch.hex
    if (downloads / folder).exists() or (partial and (partial / folder).exists()):
        raise SourceError("The host download location is already in use.")
    enqueued = _call(port, "transfers/downloads/batches", {
        "id": str(batch), "username": username, "files": [{"filename": name, "size": size}],
        "options": {"destination": folder},
    })
    if enqueued.get("failures") or enqueued.get("batch", {}).get("id") != str(batch):
        raise SourceError("The local service could not queue the selected transfer.")
    deadline = time.monotonic() + 180
    offset = 0
    last_poll = 0.0
    while not cancelled():
        now = time.monotonic()
        if now > deadline:
            raise SourceError("The local transfer timed out.")
        if now - last_poll >= 1:
            info = _call(port, "transfers/downloads/batches/" + str(batch))
            transfers = info.get("transfers") or []
            if (info.get("id") != str(batch) or info.get("username") != username or len(transfers) != 1
                    or transfers[0].get("filename") != name or transfers[0].get("size") != size):
                raise SourceError("The transfer no longer matches the selected recording.")
            state = str(transfers[0].get("state", "")).lower()
            if any(term in state for term in ("cancelled", "canceled", "errored", "rejected", "timedout", "failed")):
                raise SourceError("The selected transfer was interrupted.")
            last_poll = now
        chunk = _read(downloads, folder, leaf, offset, size)
        if not chunk and partial:
            chunk = _read(partial, folder, leaf, offset, size)
        if not chunk:
            time.sleep(0.15)
            continue
        offset += len(chunk)
        yield chunk
        if offset == size:
            return


def stream(track, cancelled=lambda: False):
    """Return a cancellable byte iterator or None if another source should be used."""
    if not enabled() or cancelled():
        return None
    try:
        config = json.loads(Path(os.environ["MUSIC_SLSKD_CATALOG"]).read_text(encoding="utf-8-sig"))
        pinned = config.get("tracks", {}).get(track.get("id"))
        if not pinned and (config.get("search") is not True or not _text(track.get("artist"))
                           or not _text(track.get("title")) or type(track.get("duration")) not in (int, float)
                           or not 0 < track["duration"] <= 3600):
            return None
    except (OSError, ValueError, TypeError, AttributeError):
        raise SourceError("Check the music source configuration on the host PC.") from None

    def read():
        try:
            yield from _follow(config, track, pinned, cancelled)
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            raise SourceError("The local download service returned invalid data.") from None

    return read()
