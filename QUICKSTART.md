# Install Codex Deck

Use [Node.js](https://nodejs.org/en/download) 22 or newer with npm. The package targets Windows x64 and ARM64, Apple silicon and Intel Macs. Run the commands in PowerShell or Terminal.

## Install from npm

If you already use Codex on this computer, keep your current sign-in. Otherwise install the [Codex CLI](https://github.com/openai/codex) and sign in with your own account.

```sh
npm i -g @openai/codex
codex login
```

Install the [codex-deck-cli package](https://www.npmjs.com/package/codex-deck-cli) and start it in your project folder.

```sh
npm i -g codex-deck-cli
codex-deck
```

For a one-off run, use `npx codex-deck-cli@latest`. If you want the current GitHub source instead, install Git and run `npm i -g Shudufhadzo/codex-deck`.

If you received the packaged ZIP, extract it once and keep the `.tgz` compressed. In the extracted folder, run `npm i -g ./codex-deck-cli-1.7.0.tgz`.

## Choose a project

Press **F3** in an empty pane or **Ctrl+N** to start another chat. Search by project name or folder and check the path. If you type first, Deck asks where to send that first message. Press **Esc** to keep your draft.

Deck inherits the local Codex permissions for that project. Check the bottom bar or use **F11** or **/access** to choose a different mode for this folder until Deck closes. **Full Access** allows commands without routine approval, network access and changes outside the project. Use it only in folders you trust.

## Update Codex Deck

From version 1.7.0, Deck checks npm on startup and every six hours while open. Only a newer stable release on npm triggers the update prompt. Choose **Update on exit**, review the command and confirm. Quit with **Ctrl+Q** when ready. The update runs after Deck closes. Choose **Later** to dismiss this version until the next launch. Use **/update** to check again or cancel a scheduled update.

Run `codex-deck --check-update` to check without opening the interface. If Deck cannot verify a global npm installation, it shows the command for you to run manually. Set `CODEX_DECK_NO_UPDATE_CHECK=1` to disable automatic checks.

Older versions need a one-time manual upgrade after 1.7.0 reaches npm. To install the latest published version, run

```sh
npm i -g codex-deck-cli@latest
codex-deck --version
```

Start a new Deck window to use the update. If you use the optional unpacked browser extension, reload it on the browser's extensions page and refresh the chat tab.

## Check the installation

```sh
codex-deck --version
codex-deck --setup
codex-deck --check
codex-deck
```

`--setup` checks Python and the interface. `--check` connects to the local Codex app server without sending a prompt. If it fails, verify your Codex sign-in and run `codex-deck --models` to check which runtime and models Deck sees.

Open the terminal in your project folder or supply its path in quotes, for example `codex-deck "My Project" --read-only`. Press **F1** for help. Some Mac keyboards require **Fn** for function keys.

## Python runtime

The interface libraries ship with Deck. Deck looks for a compatible local CPython 3.11+ installation. If it cannot find one, the first setup or launch downloads about 25 MiB from [Astral’s standalone CPython release](https://github.com/astral-sh/python-build-standalone/releases/tag/20261211). Deck checks the size and SHA-256 before extracting with the system tar utility. The downloaded runtime is local to your user account.

- Set `CODEX_DECK_PYTHON` to the absolute path of an existing Python executable to choose it explicitly.
- Set `CODEX_DECK_NO_DOWNLOAD=1` to prevent the runtime download. Model requests still require your own Codex account and network access.

## Common setup issues

- **PowerShell blocks a script.** Use `npm.cmd` and `codex-deck.cmd` for the commands above.
- **Command missing.** Reopen the terminal. Check `npm prefix --global` and make sure the prefix on Windows, or its `bin` directory on macOS, is on your PATH.
- **Permission denied.** Use a user-owned Node installation or npm prefix.
- **Command already exists.** Check its location with `Get-Command codex-deck -All` in PowerShell or `type -a codex-deck` on macOS. To try Deck alongside another launcher, run this from your working folder.

```sh
npx codex-deck-cli@latest
```

## Update or remove

Run `npm i -g codex-deck-cli@latest` to update an npm installation. If you connected the browser reader, run `codex-deck --disconnect-browser` before moving or removing Deck and remove the unpacked extension. Reconnect it from the new installation if needed.

```sh
npm uninstall -g codex-deck-cli
```

Preferences, saved copies and any downloaded runtime remain under `%LOCALAPPDATA%\CodexDeck` on Windows or `~/Library/Application Support/CodexDeck` on macOS. Your login stays with Codex. Keep these folders private.
