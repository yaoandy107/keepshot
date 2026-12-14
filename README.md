# keepshot

Deduplicate camera rolls and remove bad shots from the command line, powered by **Gemini Decision 1**.

`keepshot` groups visually similar retakes, keeps distinct scenes and candid moments, and builds an offline review gallery alongside a ready-to-upload folder of full-resolution JPGs.

## Quickstart

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/).

```bash
# Install
uv tool install git+https://github.com/yaoandy107/keepshot

# Set your Gemini API key (https://aistudio.google.com/apikey)
export GEMINI_API_KEY="your-api-key"

# Preview groups and estimated cost without calling the API
keepshot "/Volumes/NO NAME/DCIM/121_FUJI" --dry-run

# Run and open the review gallery
keepshot "/Volumes/NO NAME/DCIM/121_FUJI" --open
```

Drag `keepshot_output/<folder>/to_upload/` straight into Google Photos, or tweak picks in `review.html` first.

## How It Works

1. **Visual + session grouping:** Creates 1024px thumbnails and clusters visually similar retakes taken within the same session.
2. **Per-photo group decisions:** Evaluates each group in a single `gemini-decision-1` call (typical cost: ~$0.01 per 100 photos), marking each photo `Keep` or `Reject`.
3. **Offline review & staging:** Writes a self-contained `review.html`, caches results in `results.json` for instant resume, and copies full-res `Keep` JPGs into `to_upload/`.

## Review Gallery

Click any thumbnail in `review.html` to open the lightbox and compare frames in a group:

| Key | Action |
|---|---|
| `←` / `→` | Previous / next photo |
| `↑` / `↓` | Previous / next group |
| `K` / `R` | Mark Keep / Reject |
| `Z` / `Cmd+Z` | Undo |
| `Esc` | Close lightbox |

To export edited picks from `review.html`, click **Export picks.json** and run:

```bash
keepshot export ~/Downloads/picks.json --out ./final_upload
```

## Common Options

Run `keepshot run --help` for the full list.

- `--out <dir>` custom output folder (default: `./keepshot_output/<folder>`)
- `--open` open `review.html` in your browser when done
- `--dry-run` cluster photos and estimate cost without API calls
- `--recursive` scan subdirectories for JPGs
- `--symlink` symlink instead of copying into `to_upload/`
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
