# Installing and shipping duckblood

## Requirements

- Blood compiler with `blood` on `PATH` (developed/tested with Blood 0.0.25)
- `bash`, `make` (optional convenience targets)
- For the visual demo only: `python3` (3.10+ recommended) and network access on first setup to install `duckdb` into a local venv

`duckblood` is a source-distributed prototype engine written in Blood. It is not a native DuckDB replacement and uses its own persistence format.

## Install the CLI

From the `duckblood/` directory:

```sh
./install.sh
# or choose a prefix:
./install.sh --prefix /usr/local/bin
```

This runs `blood build` and installs the `duckblood` binary (default `$HOME/.local/bin/duckblood`).

Verify:

```sh
duckblood -h
duckblood -c "SELECT 42 AS answer, 6 * 7 AS product;"
```

If `~/.local/bin` is not on your `PATH`:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

## Build from source

```sh
blood check
blood lint
blood build
BLOOD_TEST_TIMEOUT_MS=600000 blood test
```

Or with `make`:

```sh
make check lint build test
make install PREFIX=/usr/local/bin
```

## Run the OLAP Arena demo

```sh
cd examples/olap_arena
./setup.sh
./run_demo.sh --open
```

Outputs:

- `examples/olap_arena/out/index.html` — self-contained visual dashboard
- `examples/olap_arena/out/results.json` — timings, query text, result previews, match flags
- Optional dashboard video: `./record_video.sh` (needs Chrome/Chromium + `ffmpeg`) writes `media/olap_arena_demo.mp4` and poster; Playwright is installed into the demo venv on demand
- Optional terminal side-by-side video: `./record_terminal_video.sh` runs both real CLIs, verifies results, and writes `media/terminal_demo.mp4` + poster; downloads DuckDB CLI v2.0.1 into the demo venv if missing

The demo installs the DuckDB Python package inside `examples/olap_arena/.venv` (not into the system Python) and generates deterministic CSV fixtures in `examples/olap_arena/data/`.

## Ship a source archive

```sh
make dist
# -> dist/duckblood-0.1.0.tar.gz
```

The archive excludes generated demo environments/data and `.blood/` build state.

## Before sharing with others

Keep these expectations visible:

- This is a **DuckDB-inspired partial SQL engine subset**, not full DuckDB parity.
- Native storage formats are `DBLD10` (columnar; legacy `DBLD9` readable)/`DBLB1`/`DBLW2`/`DBLM1`, not DuckDB file formats.
- Not production hardened: no extension loading, limited SQL/catalog/function breadth, no performance parity with DuckDB.
- See `README.md` and `STUDY.md` for detailed feature coverage and limitations.
- See `LICENSE` for licensing terms.

## Platform notes

- Developed and verified on macOS arm64.
- The CLI uses Blood standard library filesystem/stdio APIs; portable builds depend on Blood toolchain support for the target platform.
- The demo orchestration scripts assume a POSIX shell and Python 3.
