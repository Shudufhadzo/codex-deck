# Contributing to Codex Deck

End users install Deck with `npm install -g codex-deck-cli` on Node.js 22 or newer. For a source checkout, run the commands below from the repository root. npm installs the pinned Codex runtime and image libraries. The terminal libraries are already in `vendor/`, so no pip install is needed.

## Run locally

```sh
npm ci --ignore-scripts --no-audit --no-fund
node bin/codex-deck.cjs --setup
node bin/codex-deck.cjs --codex-version
```

This exercises the fallback path for npm configurations that disable lifecycle scripts. The launcher finds a compatible Python or downloads and verifies a private runtime on first use. A normal npm installation prepares it during postinstall. Use `node bin/codex-deck.cjs login` if you need to sign in. Run `node bin/codex-deck.cjs --read-only` to open the interface for review.

## Check a change

These checks use synthetic data and do not require a Codex login. The Python test command uses CPython 3.11 or newer. On macOS, substitute `python3` for `python`.

```sh
python -B -X utf8 -m unittest discover -s tests -v
node verification/browser.js
npm run verify:install
```

- The Python suite covers the terminal, sessions, helper placement, usage, model selection, browser host and npm launcher. Run `npm test` to check the launcher separately.
- The browser simulation exercises the opt-in reader without installing the extension.
- The installation check packs the allowed files, checks their exact content, installs to a temporary npm prefix with a fresh npm cache, runs the command and checks removal. This needs access to the npm registry.
- Run `npm run verify:install -- --managed` to test npm setup in a fresh profile with a verified Python download from GitHub. It disables further downloads before the first launch. Add `--skip-hooks` to test the deferred download on first use instead.
- Run `python -B -X utf8 verification/grid_preview.py` to render sample 2×2, 3×2 and 3×3 grids under `outputs/`. Use synthetic examples for screenshots.
- The [manual workflow](.github/workflows/portable-install.yml) checks Windows and macOS on Intel/x64 and ARM64 runners. Include the platforms you actually tested in your pull request.

## Where to make changes

| Area | Files |
| --- | --- |
| Terminal controls, layout and theme | `deck/app.py`, `deck/views.py`, `deck/style.tcss` |
| Event handling, conversation state and usage | `deck/engine.py`, `deck/model.py`, `deck/usage.py` |
| Agent interactions and saved workflows | `deck/commands.py`, `deck/compose.py`, `deck/inbox.py`, `deck/workflow.py` |
| Image handling and preview | `deck/media.py`, `deck/gallery.py`, `deck/viewer.py`, `deck/viewer.html`, `bin/pixels.cjs` |
| Codex discovery and app server communication | `deck/rpc.py`, `launch.py` |
| Local copies and optional browser reader | `deck/library.py`, `follow.py`, `browser/` |
| Launcher, Python runtime and package checks | `bin/`, `scripts/`, `package.json` |

## Distribution

`npm run package` performs the installation check and writes a tarball, a checksum and a ZIP to `outputs/`. It does not publish. Keep `package.json`, `package-lock.json` and `deck/__init__.py` in sync when changing the version. Review the file lists in both `package.json` and `scripts/package.py` for new runtime files.

The pure-Python dependencies and their licence files are included so a checkout and the npm package can run without pip. Keep formatting tools out of `vendor/`. For a dependency change, review the upstream files and licences, update the file list in `package.json` and the [third-party notices](THIRD-PARTY-NOTICES.md), then update the reviewed vendor digest in `scripts/package.py`. The digest covers each sorted file path and its SHA-256.

Keep credentials, session IDs, chat exports, personal paths and debug logs out of issues and pull requests. Include a minimal reproducer, the expected result and the checks you ran.
