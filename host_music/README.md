# Music Host source for slskd

This optional, independent Python client runs on the PC with your music host.
It submits a one-file batch to the local slskd HTTP API and reads bytes from
that batch's directory. The browser never receives the peer, file path or
service key. The client does not create accounts, open ports or share folders.

## Connect your PC

1. Set up slskd on the same PC with your own account and the API listening
   on loopback. Use a dedicated ReadWrite API key. Use only audio you have
   permission to download and serve. Leave shared directories empty unless
   you intend to share them. Check that the download destination template
   allows per-batch destinations. The special template "{}" disables them.
2. Save a private JSON file outside the website and repository. Use your
   existing slskd download and incomplete directories. For example,

       {
         "port": 5030,
         "downloads": "C:\\Music\\downloads",
         "incomplete": "C:\\Music\\incomplete",
         "search": true,
         "tracks": {}
       }

3. Set MUSIC_SLSKD_CATALOG to the absolute path of that file and
   SLSKD_API_KEY to your dedicated key in the host worker's environment.
   Restart the worker in that environment. Never put the key into website
   settings, browser storage or the JSON file. Leaving either variable unset
   disables this adapter.

## Choosing a recording

Enabling search sends artist and title queries through the daemon to its
network. The client accepts one unlocked result with a free upload slot, a
matching artist and title in its filename, matching version if specified and
duration within two seconds. It rejects ambiguity. Matching metadata does
not establish download rights. To control exactly which recordings are used,
disable search and put specific selections in the tracks object keyed by
catalog track ID. Each selection contains the slskd username, exact remote
filename including folders and exact size in bytes. For example,

    {
      "catalog-track-id": {
        "username": "authorized-source",
        "filename": "Album\\Artist - Recording.mp3",
        "size": 4194304
      }
    }

Selections override search. Individual files are capped at 50 MiB. The
client supports MP3, FLAC, OGG, Opus, M4A, WAV and AAC. The worker handles
decoding and playback. Keep untrusted users out of the download directories.

## Playback and retention

Stock slskd supplies the completed file. A compatible local daemon that
makes the growing file readable in the requested batch directory under
the incomplete root enables early playback. That root is optional. This
client ships without a daemon. Network speed, queuing and audio format
affect startup. The reader stops after 180 seconds or on cancellation.
Canceling a reader does not cancel a separate slskd transfer.

The client uses POST /api/v0/searches, GET for status and responses, and
POST and GET under /api/v0/transfers/downloads/batches. It only reads a
generated hostmusic-<batch-id> subdirectory. Downloads retained by slskd
are independent of the web player's fragment cache. Manage those files
in slskd or on the PC.

## Integration

Import host_source.py from the worker. enabled() reports whether both
environment variables are present. stream(track, cancelled) returns a byte
iterator, or None when the adapter has no configuration for the track.
Supply id, artist, title, duration in seconds and optionally version.
The callback should return true to stop. SourceError contains a diagnostic
suitable for playback feedback. Run the local tests from this directory
with python -B -m unittest discover -v. They use a simulated loopback API.

The code in this directory is independently authored under the MIT license
in LICENSE. The upstream slskd project is separately licensed under AGPLv3
with additional terms. This client has no affiliation with its authors.
