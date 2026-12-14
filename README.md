# keepshot

Keep-by-default JPG photo deduplication and culling CLI powered by **Gemini Decision 1** (`gemini-decision-1`).

Instead of trying to pick a few "portfolio winners", `keepshot` keeps everything worth saving (distinct dishes, scenes, and candid moments) and removes only **redundant retakes** and **genuinely unusable mistakes**. Typical cost is around **$0.01 per 100 photos** ($0.10 / 1M input tokens, $0 output tokens).

## Quickstart

**1. Install** (requires Python 3.13+ and [uv](https://docs.astral.sh/uv/)):

```bash
uv tool install git+https://github.com/yaoandy107/keepshot
```

Or run locally from a clone:

```bash
git clone https://github.com/yaoandy107/keepshot.git
cd keepshot
uv sync
```

**2. Set your Gemini API key** (get one from [Google AI Studio](https://aistudio.google.com/apikey)):

```bash
export GEMINI_API_KEY="your-api-key"
```

**3. Deduplicate & review a folder of JPGs:**

```bash
# Preview visual groups and estimated cost (0 API calls)
keepshot "/Volumes/NO NAME/DCIM/121_FUJI" --dry-run

# Run and open the interactive review gallery
keepshot "/Volumes/NO NAME/DCIM/121_FUJI" --open
```

When you're happy with the picks, drag `keepshot_output/<folder>/to_upload/` straight into Google Photos (or export edited picks from the review gallery).

## How It Works

1. **Local visual + session clustering:** Generates 1024px thumbnails and groups visually similar retakes within a time session (`--session-gap`, default 10 min), without lumping distinct subjects shot seconds apart into the same group.
2. **Single-pass per-index judging:** Sends each group to `gemini-decision-1` in one call with an independent `keep` / `drop_duplicate` / `drop_bad` decision per photo. Borderline frames default to **Keep**.
3. **Resumable cache:** Saves evaluations to `results.json`. Re-runs skip already-evaluated groups with 0 API calls, and `Ctrl-C` saves completed work so you can resume anytime.
4. **Offline dark-room review gallery:** Builds a self-contained `review.html` with zero external dependencies and copies full-resolution `Keep` JPGs into `to_upload/`.

## Output Layout

```text
keepshot_output/<folder_name>/
├── review.html     # Self-contained interactive review gallery
├── to_upload/      # Full-resolution Keep JPGs ready to upload
├── thumbs/         # 1024px thumbnails used for API + review
└── results.json    # Cached evaluations for offline resume
```

## Review Gallery Shortcuts

Click any photo in `review.html` to open the full-screen lightbox with a group filmstrip:

| Key | Action |
|---|---|
| `←` / `→` | Previous / next photo |
| `↑` / `↓` | Previous / next visual group |
| `K` / `R` | Mark **Keep** / **Reject** |
| `Z` / `Cmd+Z` | Undo last decision |
| `Esc` | Close lightbox |

Edits persist in `localStorage`. Click **Export picks.json**, then copy your final picks into a folder (existing files in `--out` are never deleted):

```bash
keepshot export ~/Downloads/picks.json --out ./final_upload
```

## CLI Options

| Flag | Default | Description |
|---|---:|---|
| `--out <dir>` | `./keepshot_output/<name>` | Output directory |
| `--open` | `false` | Open `review.html` in your browser when done |
| `--dry-run` | `false` | Cluster photos and estimate cost without API calls |
| `--recursive` | `false` | Scan subdirectories for JPGs |
| `--symlink` | `false` | Symlink instead of copying into `to_upload/` |
| `--no-stage` | `false` | Skip populating `to_upload/` |
| `--session-gap <sec>` | `600` | Max seconds between shots in the same visual session |
| `--sim-threshold <0-1>` | `0.68` | Visual similarity threshold for grouping retakes |
| `--workers <n>` | `8` | Concurrent API requests |
| `--force` | `false` | Ignore `results.json` cache and re-evaluate |
| `--api-key-file <path>` | none | Read `GEMINI_API_KEY` from a file |

## Development

```bash
uv run pytest
uv run ruff check
uv run ruff format --check
```

## License

[MIT](LICENSE)
