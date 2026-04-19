# manhwa-dl

a cli tool for downloading manhwa chapters from supported sources as `.cbz` files.

## features

- downloads chapters as `.cbz` files, organized by series
- interactive mode — paste a url, browse chapters, select by range or individual number
- skip already-downloaded chapters automatically
- parallel image downloads with configurable worker count
- retries with exponential backoff and rate-limit handling
- atomic writes — no corrupt files on interruption
- per-series lockfile to prevent concurrent download conflicts
- `--info` flag to preview series metadata without downloading

## installation

requires python 3.10+.

```bash
git clone https://github.com/youruser/manhwa-dl
cd manhwa-dl
pip install -e .
```

> **windows:** if `manhwa-dl` is not found after install, python's `Scripts` folder may not be on your `PATH`. add `%APPDATA%\Python\PythonXXX\Scripts` to your environment variables, or use a virtual environment.

## usage

```bash
# interactive mode — prompts for url and chapter selection
manhwa-dl

# download all chapters
manhwa-dl download <url>

# download a single chapter
manhwa-dl download <url> --chapter 42

# download a range
manhwa-dl download <url> --start 10 --end 50

# preview series info without downloading
manhwa-dl download <url> --info

# list all available chapters
manhwa-dl chapters <url>

# save to a specific folder
manhwa-dl download <url> --output D:\comics

# change parallel worker count (default: 4)
manhwa-dl download <url> --workers 8
```

### interactive chapter selection

when running `manhwa-dl`, you'll be prompted for a url and then asked to select chapters:

```
all          → every chapter
5            → chapter 5 only
1-10         → chapters 1 through 10
1,5,10       → specific chapters
1-10,50,206  → mixed ranges and singles
```

## configuration

config is stored at `~/.config/manhwa-dl/config.json` (linux/mac) or `%USERPROFILE%\.config\manhwa-dl\config.json` (windows).

```bash
manhwa-dl config show
manhwa-dl config set output-dir ~/comics
```

| key | default | description |
|-----|---------|-------------|
| `output-dir` | `~/manhwa` | where `.cbz` files are saved |
| `timeout` | `30` | http request timeout in seconds |
| `retries` | `3` | retry attempts per failed request |

## output

chapters are saved as `.cbz` files (zip archives of images), organized by series name:

```
~/manhwa/
└── Solo Leveling/
    ├── ch0001.cbz
    ├── ch0002.cbz
    └── ch0010.5.cbz
```

`.cbz` files can be opened with [kavita](https://www.kavitareader.com/), [yacreader](https://www.yacreader.com/), [cdisplayex](https://www.cdisplayex.com/), or any comic reader.

## supported sources

| source | domains |
|--------|---------|
| asura | asurascans.com, asuracomic.net |
| comick | comick.io, comick.fun, comick.app, comick.dev |

## logs

download logs (retries, errors, per-chapter results) are written to `~/.config/manhwa-dl/download.log`.
