#!/usr/bin/env python3
"""Turn off Electron's titleBarOverlay in Claude Desktop's app.asar.

On Linux the overlay draws window buttons on top of the application's own
navigation bar. The replacement has the same length as the original text, so
no offset in the archive changes; only the integrity hashes of the patched
file are rewritten in the header.

The patch is cosmetic. If a release no longer contains the text, the script
prints a warning and exits with status 0, so the image still builds.

Adapted from https://github.com/amazingakai/copr (MIT, see LICENSE in this
directory).

    patch-titlebar.py APP_ASAR
"""

import hashlib
import json
import struct
import sys
from pathlib import Path

OLD = b"titleBarOverlay:!0"
NEW = b"titleBarOverlay:!1"
BUILD_DIR = (".vite", "build")


def main():
    path = Path(sys.argv[1])
    archive = bytearray(path.read_bytes())
    # An asar starts with two Chromium pickles: the size of the header pickle,
    # then the header itself, a JSON string preceded by its length.
    _, header_size, _, json_size = struct.unpack("<4I", archive[:16])
    header = bytes(archive[16:16 + json_size])
    data_start = 8 + header_size

    entries = json.loads(header)["files"]
    for part in BUILD_DIR:
        entries = entries.get(part, {}).get("files", {})

    patched = []
    for name, info in entries.items():
        # Directories have no offset; unpacked files are not in the archive.
        if not name.endswith(".js") or "offset" not in info:
            continue
        start = data_start + int(info["offset"])
        end = start + info["size"]
        old_data = bytes(archive[start:end])
        if OLD not in old_data:
            continue
        new_data = old_data.replace(OLD, NEW)
        archive[start:end] = new_data

        integrity = info["integrity"]
        block = integrity["blockSize"]
        old_hashes = [integrity["hash"], *integrity["blocks"]]
        new_hashes = [hashlib.sha256(new_data).hexdigest()]
        new_hashes += [hashlib.sha256(new_data[i:i + block]).hexdigest()
                       for i in range(0, len(new_data), block)]
        for old, new in zip(old_hashes, new_hashes, strict=True):
            header = header.replace(old.encode(), new.encode())
        patched.append(name)

    if not patched:
        print(f"warning: {OLD.decode()} not found in {path}, title bar left as is", file=sys.stderr)
        return
    if len(header) != json_size:
        sys.exit("the asar header changed size, refusing to write a corrupt archive")
    archive[16:16 + json_size] = header
    path.write_bytes(archive)
    print(f"Disabled titleBarOverlay in {', '.join(patched)}")


if __name__ == "__main__":
    main()
