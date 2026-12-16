# keepshot

Deduplicate camera rolls (photos and videos) and remove bad shots from the command line, powered by **Gemini Decision 2**.

`keepshot` groups visually similar retakes, keeps distinct scenes and candid moments, lets you review the picks in your browser, and hands you a folder of full-resolution originals ready to upload.

## Quickstart

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/). Video support needs [ffmpeg](https://ffmpeg.org/) on your `PATH` (`brew install ffmpeg`); without it, videos are still listed and kept, just not AI-reviewed.

```bash
# Install
uv tool install git+https://github.com/yaoandy107/keepshot

# Cull, review in your browser, click Finish
keepshot "/Volumes/NO NAME/DCIM/121_FUJI"
```

On first run, if `GEMINI_API_KEY` is not set, keepshot prompts for your key (from [Google AI Studio](https://aistudio.google.com/apikey), hidden input) and saves it to `~/.config/keepshot/config.json` with `0600` permissions. `GEMINI_API_KEY` always takes priority when set. Use `keepshot auth` or `keepshot auth --clear` to update or remove the saved key.

If the folder holds more than one format (say JPEG and MOV), keepshot lists the count and size of each and asks once which to include; press Enter for all. Unsupported files such as RAW (`.raf`, `.arw`, `.dng`) are skipped and counted. Unattended runs (`--no-review` or no terminal) never ask and scan photos only unless `--ext` names video formats.

One command does it all: keepshot evaluates the photos and videos, opens the review gallery, and waits. Adjust any picks, click **Finish**, and it copies the Keep photos to `keepshot_output/<folder>/to_upload/` and opens that folder. Press `Ctrl-C` to cancel without staging anything.

### Auto-upload via a watched folder

Point keepshot at a folder a sync app watches, such as Google Drive for Desktop, and your picks upload on Finish:

```bash
export KEEPSHOT_UPLOAD_DIR="$HOME/Google Drive/My Drive/Photos"
keepshot "/Volumes/NO NAME/DCIM/121_FUJI"   # stages into .../Photos/121_FUJI/
```

`--dest <dir>` does the same for a single run. keepshot only adds Keep photos to `<dir>/<folder>/` and removes earlier copies of photos you since rejected. Other files are never touched.

## How It Works

1. **Visual + session grouping:** Creates 1024px thumbnails and clusters visually similar retakes taken within the same session.
2. **Per-photo group decisions:** Evaluates each group in a single `gemini-decision-2` call (typical cost: ~$0.01 per 100 photos), marking each photo `Keep` or `Reject`.
3. **Video retakes:** Clips that start within 90s of the previous clip ending and look alike are grouped (up to 4). Groups of clips up to 60s each are sent to Gemini as small muted 480px proxies, cached in `<out>/proxies/`. Standalone, longer, or oversized clips are kept for you to judge in the gallery.
4. **Live review & staging:** Serves the gallery from `127.0.0.1` only. On Finish, saves your picks to `results.json` (re-runs reuse them for free) and copies the full-resolution Keep originals to the destination folder, after checking it has enough free space.

## Review Gallery

Click any thumbnail to open the lightbox and compare frames in a group. Videos play in the live gallery; switching between takes keeps the playback position so you can compare them.

| Key | Action |
|---|---|
| `←` / `→` | Previous / next photo |
| `↑` / `↓` | Previous / next group |
| `K` / `R` | Mark Keep / Reject |
| `Space` | Play / pause a video |
| `Z` / `Cmd+Z` | Undo |
| `Esc` | Close lightbox |

A self-contained `review.html` is also saved to the output folder. Opened directly from disk, it has an **Export picks.json** button instead of Finish:

```bash
keepshot export ~/Downloads/picks.json --out ./final_upload
```

## Common Options

Run `keepshot run --help` for the full list.

- `--out <dir>` custom output folder (default: `./keepshot_output/<folder>`)
- `--dest <dir>` stage Keep files into `<dir>/<folder>/` (default: `$KEEPSHOT_UPLOAD_DIR`)
- `--no-review` skip the browser and stage the AI picks right away
- `--no-stage` save picks without copying any files
- `--dry-run` cluster photos and estimate cost without API calls
- `--ext <exts>` only scan specific formats without asking, e.g. `--ext jpg` or `--ext jpg,mov` (supported: jpg, jpeg, png, webp, tif, tiff, mov, mp4, m4v)
- `--recursive` scan subdirectories too
- `--symlink` symlink instead of copying Keep files
- `--force` ignore cached `results.json` and re-evaluate

## Development

```bash
git clone https://github.com/yaoandy107/keepshot.git
cd keepshot
uv sync
uv run pytest
```

## License

[MIT](LICENSE)
