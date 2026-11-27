# Finbar's Photo Map

An interactive map of photographs I've taken. Pan around, and click on photos to see them.

https://finbar.dev/photomap

## Preview locally

```bash
make setup     # one time: creates .venv and installs Pillow
make serve     # http://localhost:8000
```

`python3 -m http.server` works too, but the page must be served over HTTP —
opening `index.html` directly blocks `photos.json` and the images.

`make setup` needs Python 3. On macOS that means the Command Line Tools
(`xcode-select --install`) or `brew install python`.

## Adding photos

1. Copy the originals into `photos/source/` — subfolders are fine and anything
   nested is picked up (`photos/source/Japan/Kyoto/IMG_1234.HEIC`).
2. Run:

   ```bash
   make prep
   ```

3. Reload the page. Commit and push when you're happy.

`make prep` rescans `photos/source/`, encodes anything new into
`photos/web/`, reads the GPS and capture date from EXIF, and rewrites
`photos.json`. Already-encoded photos are skipped, so adding a few files is
quick even with hundreds in the library.

It handles:

- JPG, PNG, HEIC/HEIF, TIFF and WebP, including iPhone HEIC and Live Photo
  stills (first frame only)
- EXIF orientation, so sideways phone shots come out upright
- Display P3 photos, converted to sRGB so colours don't look oversaturated
- filenames with spaces, accents or duplicates across folders
- photos with no GPS: they are listed in `photos/skipped.txt` instead of
  silently disappearing

Useful flags:

| Command | What it does |
| --- | --- |
| `make prep` | encode new photos, rebuild `photos.json` |
| `.venv/bin/python tools/prep.py --dry-run` | show what would happen, write nothing |
| `.venv/bin/python tools/prep.py --force` | re-encode everything (e.g. after changing the size below) |
| `.venv/bin/python tools/prep.py --prune` | also delete web copies whose source is gone |

Size and quality live at the top of `tools/prep.py` (`MAX_EDGE`,
`JPEG_QUALITY`, `THUMB_SIZE`).

Photos have no captions or place names: the viewer shows the picture and the
date it was taken, and nothing else to keep in sync as the library grows.

Served copies are named `<capture-day>-<short hash>` (for example
`2026-07-02-9f3a1c7d.jpg`), so they sort chronologically in Finder. The hash
comes from the source bytes, so moving or renaming an original keeps the same
served name, while editing one gives it a new name. Run `--prune` to drop copies
whose source is gone.

### What gets committed

Only `photos/web/` and `photos.json` are committed. `photos/source/` is
ignored, so the repo stays around 200–400 KB per photo (plus a 2–6 KB marker
thumbnail) instead of several megabytes, and your original files stay where they
are. Keep your own backup of the originals — they are not in the repo.

## How it fits together

```
index.html            page shell and photo overlay
assets/app.js         load photos.json, draw thumbnails and stacks, open photos/albums
assets/styles.css     thumbnails, stacks, viewer and album
photos.json           generated index: id, file, thumb, lat, lon, date
photos/web/*.jpg      generated 1600px web copies (committed)
photos/web/thumbs/    generated 144px square markers (committed)
photos/source/        your originals (not committed)
tools/prep.py         the only script: EXIF -> web copies, thumbs + photos.json
vendor/               Leaflet 1.9.4 + Leaflet.markercluster 1.5.3
```

Map tiles are Esri's World Topographic Map (no API key): coloured terrain with
blue water and labels. Each photo also has a linkable address, for example
`/#2026-07-02-9f3a1c7d`, which opens that photo directly.
