# Contributing to Codex Deck

Use Node.js 22 or newer and CPython 3.11 or newer. The terminal libraries are already in `vendor/`. A source checkout needs no npm or pip install step.

## Run locally

On Windows, run `python -B -X utf8 launch.py --setup`. On macOS, substitute `python3` for `python`. With an existing Codex sign-in, run `node bin/codex-deck.cjs --read-only` to open the interface for a review.

## Check a change

Run the following from the repository root. These tests use synthetic data and do not require a Codex login.

```sh
python -B -X utf8 -m unittest discover -s tests -v
node verification/browser.js
npm run verify:install
```

- The Python suite covers the terminal, sessions, helper placement, usage, model selection, browser host and npm launcher. Run `npm test` to check the launcher separately.
- The browser simulation exercises the opt-in reader without installing the extension.
- The installation check packs the allowed files, checks their exact content, installs in a temporary npm prefix, runs the real command and verifies removal. Run `npm run verify:install -- --managed` to also test the first-run Python download and offline reuse.
- Run `python -B -X utf8 verification/grid_preview.py` to render sample 2×2, 3×2 and 3×3 grids under `outputs/`. Use synthetic examples for screenshots.
- The [manual workflow](.github/workflows/portable-install.yml) checks Windows and macOS on Intel/x64 and ARM64 runners. Include the platforms you actually tested in your pull request.

## Where to make changes

| Area | Files |
| --- | --- |
| Terminal controls, layout and theme | `deck/app.py`, `deck/views.py`, `deck/style.tcss` |
| Event handling, conversation state and usage | `deck/engine.py`, `deck/model.py`, `deck/usage.py` |
| Codex discovery and app server communication | `deck/rpc.py`, `launch.py` |
| Local copies and optional browser reader | `deck/library.py`, `follow.py`, `browser/` |
| Launcher, Python runtime and package checks | `bin/`, `scripts/`, `package.json` |

## Distribution

`npm run package` performs the installation check and writes a tarball, a checksum and a ZIP to `outputs/`. It does not publish. Update both `package.json` and `deck/__init__.py` when changing the version.

The pure-Python dependencies and their licence files are included so a checkout and the npm package can run without pip. Keep formatting tools out of `vendor/`. For a dependency change, review the upstream files and licences, update the file list in `package.json` and the [third-party notices](THIRD-PARTY-NOTICES.md), then update the reviewed vendor digest in `scripts/package.py`. The digest covers each sorted file path and its SHA-256.

Keep credentials, session IDs, chat exports, personal paths and debug logs out of issues and pull requests. Include a minimal reproducer, the expected result and the checks you ran.
