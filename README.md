# Rotorflight EdgeTX Suite Updater

A standalone desktop utility for Windows, macOS, and Linux to easily install, update, and manage the [Rotorflight Lua EdgeTX Suite](https://github.com/rotorflight/rotorflight-lua-edgetx-suite) on EdgeTX transmitters and SD cards.

## Features

- **SD Card / Radio Auto-Detection**: Automatically identifies connected EdgeTX radios and drives. On Linux it looks
  for a card up to two folder levels below `/media`, `/run/media`, `/mnt` and, on a Chromebook,
  `/mnt/chromeos/removable` (as in `/media/<user>/<card>`); network shares mounted there are skipped. A card mounted elsewhere is
  chosen with *Browse...*.
- **GitHub Release Integration**: Downloads and installs official releases and pre-releases from GitHub.
- **Multi-Language Support**: Installs language-specific packs (`en`, `de`, ...).
- **User Settings Kept**: An install replaces the suite's code and never touches the folder that
  holds the pilot's settings and custom dashboard themes.
- **Interrupted Installs Keep the Suite**: An install copies the new version onto the card first, into a `.rfsuite-install` folder beside the installed suite, and replaces the installed suite only when that copy is complete. A card that fills up or is pulled during the copy keeps the suite it had. The card therefore needs free space for one more copy of the package; for a 0.3.0 release that is about 30 MB on a card with 4 KB clusters and about 90 MB with 32 KB clusters, and more with larger clusters. When the card runs full during the copy, the message says about how much free space this install needs on that card. A second updater window of the same user account cannot start an install onto a card another one is installing onto; when the updater cannot take its install lock, it does not install. Closing the window during an install asks first. When an install fails, the message says whether the suite on the card was changed.
- **Offline / Local Mode**: Supports manual installation from locally downloaded `.zip` files.
- **Updater Update Notice**: At start, the updater reads its ten most recent releases once (one GitHub request) and, when one is a newer final release, shows a note under the title that opens its release page. Builds named `PR-<number>` or `commit-<sha>` skip this. Without a network, or when GitHub refuses, it says nothing.

## Download

Updater binaries are published on GitHub Releases, **but only when**:
- a release is created, or
- the updater source is updated and a release is produced

This means the exact binary link can change or be missing on older releases. Use the Releases page to pick the matching version:

```
https://github.com/rotorflight/rotorflight-lua-edgetx-suite-updater/releases
```

Asset names (when present):
- Windows: `rotorflight-lua-edgetx-suite-updater-<version>-windows-<arch>.zip`
- macOS: `rotorflight-lua-edgetx-suite-updater-<version>-macos-<arch>.zip`
- Linux: `rotorflight-lua-edgetx-suite-updater-<version>-linux-<arch>.zip`

If a release does not include updater assets, the binaries were not rebuilt for that tag. In that case, use the most recent release **that includes** the updater artifacts, or build locally (see below).

## Running from Source

```bash
cd src
pip install -r requirements_updater.txt
python updater.py
```

Or use the launcher scripts:
- Windows: `src/run_updater.bat`
- Linux / macOS: `src/run_updater.sh`

## Building Standalone Executables

### Windows (.exe)
Run `make.cmd` from `src/`. The compiled binary will be placed at `rotorflight-lua-edgetx-suite-updater.exe` in the repo root.

### Linux / macOS
```bash
cd src
pip install -r requirements_updater.txt
pyinstaller --onefile --windowed --name rotorflight-lua-edgetx-suite-updater updater.py
```

### Version

The window title shows the updater's version. The workflows set `UPDATER_VERSION` from the tag (`release/1.0.2` builds as `1.0.2`), or to `PR-<number>` and `commit-<sha>` for pull request and push builds, and run `python src/gen_version_info.py` before PyInstaller; it writes the version to `src/_version.py` (not committed) and, for Windows, to `version_info.txt`. Without `UPDATER_VERSION` (or `GIT_VER`) it writes `APP_VERSION` from `updater.py`. Where no `src/_version.py` was generated, as in a fresh checkout or a build without that step, the version is `APP_VERSION`; a generated one stays in effect for source runs until it is deleted (`make.cmd` deletes it after its build). `--version` prints it from a source run or a build; the windowed Windows build, which has no console of its own, prints it when its output is piped or redirected (`rotorflight-lua-edgetx-suite-updater.exe --version | more`). Every build workflow runs the tests and checks, on each of the six platforms, that the built program starts and reports the version it was built as.

## macOS / Linux Notes

- The updater uses `tkinter` for the GUI. Ensure your Python install includes Tk support.
  - macOS: the python.org installer typically includes Tk.
  - Linux: install your distro's `python3-tk` package.
- HTTPS: the packaged app carries its own CA certificates (`certifi`, in `requirements_updater.txt`) in addition to
  those OpenSSL finds by default (the Windows certificate store, `SSL_CERT_FILE`, the system bundle where the build's
  path exists). The macOS Keychain is not read; a certificate only the Keychain holds needs `SSL_CERT_FILE`. `--check-tls`, from a source run or the macOS or Linux build, opens a connection to GitHub
  and exits with 0 when it verifies (any HTTP answer), 1 otherwise; the log names the certificates loaded at start.
- macOS icon: generate `icon.icns` from the Windows `.ico` with:
  - `python3 src/build_icon_icns.py`

## License

GPLv3 — see [LICENSE](LICENSE).
