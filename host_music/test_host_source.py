# Copyright (c) 2026 Music Host contributors
# SPDX-License-Identifier: MIT
"""Exercise the client against a local synthetic HTTP service, without any peers."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
import uuid

import host_source as source


TRACK = {"id": "test", "artist": "One", "title": "Two", "duration": 100}
FILE = {"filename": "Album\\01 One - Two.mp3", "length": 100, "size": 11}
PEER = {"username": "test-user", "hasFreeUploadSlot": True, "files": [FILE]}
PIN = {"username": PEER["username"], "filename": FILE["filename"], "size": FILE["size"]}
SEARCH = "/api/v0/searches"
BATCHES = "/api/v0/transfers/downloads/batches"


class Matching(unittest.TestCase):
    def test_song_selection(self):
        self.assertEqual(source._choose(TRACK, [PEER]), PIN)
        self.assertIsNone(source._choose(TRACK, [PEER, PEER]))
        self.assertIsNone(source._choose(TRACK, [dict(PEER, hasFreeUploadSlot=False)]))
        self.assertIsNone(source._choose(dict(TRACK, version="remastered"), [PEER]))
        for attributes in ({"length": 110}, {"isLocked": True}, {"filename": "One - Two (live).mp3"}):
            self.assertIsNone(source._choose(TRACK, [dict(PEER, files=[dict(FILE, **attributes)])]))

    def test_invalid_names_and_sizes(self):
        for name in ("..\\One - Two.mp3", "/tmp/music.mp3", "C:\\music.mp3", "unsafe.exe",
                     "NUL.mp3", "file:stream.mp3", "name.mp3."):
            self.assertIsNone(source._safe_file(name, 10))
        for size in (-1, 0, True, 51 * 1024**2):
            self.assertIsNone(source._safe_file("file.mp3", size))

    @patch.dict(source.os.environ, {"SLSKD_API_KEY": ""})
    def test_disabled(self):
        self.assertIsNone(source.stream(TRACK))


class FakeService(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.respond(request)

    def do_GET(self):
        self.respond(None)

    def respond(self, request):
        state = self.server
        if self.headers.get("X-API-Key") != "unit-test":
            self.send_error(403)
            return
        state.calls.append((self.path, request))
        if self.path == SEARCH:
            state.search = request["id"]
            data = {"id": state.search, "isComplete": True}
        elif self.path == SEARCH + "/" + state.search + "/responses":
            data = [PEER]
        elif self.path == BATCHES:
            state.batch = request
            state.folder = request["options"]["destination"]
            parent = (state.incomplete if state.partial else state.downloads) / state.folder
            parent.mkdir()
            (parent / "01 One - Two.mp3").write_bytes(b"hello" if state.partial else b"hello world")
            data = {"batch": {"id": request["id"]}, "failures": []}
        elif self.path == BATCHES + "/" + state.batch["id"]:
            data = {"id": state.batch["id"], "username": state.returned_username,
                    "transfers": [dict(FILE, state="InProgress")]}
        else:
            self.send_error(404)
            return
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Integration(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        api = self.api = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), FakeService))
        api.search, api.calls = "", []
        api.downloads = root / "finished"
        api.incomplete = root / "partial"
        api.downloads.mkdir()
        api.incomplete.mkdir()
        api.partial, api.returned_username = True, PEER["username"]
        self.config = {"port": api.server_port, "search": True, "downloads": str(api.downloads),
                       "incomplete": str(api.incomplete)}
        self.path = root / "config.json"
        self.path.write_text(json.dumps(self.config))
        self.enterContext(patch.dict(source.os.environ, {"MUSIC_SLSKD_CATALOG": str(self.path),
                                                         "SLSKD_API_KEY": "unit-test"}))
        threading.Thread(target=api.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(api.shutdown)

    def test_first_bytes_before_final_rename(self):
        stream = source.stream(dict(TRACK, filename="ignore.mp3", username="ignore"))
        self.assertEqual(next(stream), b"hello")
        api = self.api
        self.assertEqual(api.calls[0][1]["searchText"], "One Two")
        self.assertEqual(api.batch["username"], PIN["username"])
        self.assertEqual(api.batch["files"], [{"filename": FILE["filename"], "size": FILE["size"]}])
        self.assertEqual(api.folder, "hostmusic-" + uuid.UUID(api.batch["id"]).hex)
        partial = api.incomplete / api.folder / "01 One - Two.mp3"
        with partial.open("ab") as audio:
            audio.write(b" world")
        (api.downloads / api.folder).mkdir()
        partial.rename(api.downloads / api.folder / partial.name)
        self.assertEqual(b"".join(stream), b" world")

    def test_pinned_completed_file_does_not_search(self):
        self.api.partial = False
        self.path.write_text(json.dumps(dict(self.config, tracks={"test": PIN})))
        self.assertEqual(b"".join(source.stream(TRACK)), b"hello world")
        self.assertEqual(self.api.calls[0][0], BATCHES)

    def test_cancel_stream(self):
        stop = threading.Event()
        reader = source.stream(TRACK, stop.is_set)
        self.assertEqual(next(reader), b"hello")
        stop.set()
        self.assertEqual(list(reader), [])

    def test_unpinned_track_with_search_off(self):
        self.path.write_text(json.dumps(dict(self.config, search=False)))
        self.assertIsNone(source.stream(TRACK))
        self.assertEqual(self.api.calls, [])

    def test_mismatched_batch_rejected(self):
        self.api.returned_username = "another-user"
        with self.assertRaisesRegex(source.SourceError, "no longer matches"):
            next(source.stream(TRACK))


if __name__ == "__main__":
    unittest.main()
