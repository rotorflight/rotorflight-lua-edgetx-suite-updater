# 1.0.5

- (in progress)

# 1.0.4

- An install that is cut short while it copies no longer costs you the installed suite. The new version is first copied into a folder `.rfsuite-install` on the card, and the installed suite is replaced only when that copy is complete. If the card runs full or is pulled while copying, the suite on it stays as it was.
- For this, the card needs free space for one more copy of the suite: about 30 MB for suite 0.3.0 on a card with 4 KB clusters, about 90 MB with 32 KB clusters. When the card runs full, the message says about how much this install needs.
- When an install fails, a message now shows the cause and says whether the suite on the card was changed. Before, only the status line and the log showed the cause.
- Closing the window during an install asks first and says what is on the card at that moment.
- While one updater window installs onto a card, a second one of the same user account refuses to install onto it.
- Before the installed suite is touched, an install stops if the package does not fit the card: a file where the card has a folder of that name or the other way round, or a folder of another drive mounted into the install folder. Mounts inside the install folder are not supported.
- Mac and Linux: the version list loads on computers where it stayed empty with an SSL error. The app now brings its own certificates for the connection to GitHub. On Linux this concerned systems such as Fedora.
- Linux: the window no longer freezes at start while it looks for the radio. The search now goes two folders deep below `/media`, `/run/media` and `/mnt` and skips network shares. A card mounted elsewhere is chosen with *Browse...*.
- On Windows, macOS and Linux the search for drives runs in the background, so a slow drive no longer blocks the window. A drive you pick while it runs stays selected. If you press *Install* before the search is done, the updater asks you to wait or to pick the drive yourself.

# 1.0.3

- Branch installs (for example `Branch: master`) stage the suite the way its packager does: the same translation rules, a translation call inside a string, a comment or a qualified name such as `Other.tr(...)` is left as written, and only the chosen language's sound pack is staged. The staged Lua therefore stays valid.
- Installing a package that is older than the installed one removes the leftovers it does not carry: the suite's scripts and widgets, matched regardless of letter case and folder spelling. The cleanup stops when a folder cannot be read.
- The version list opens on the newest release, not on a branch.
- The window title and the log show the updater's version, taken from the build. `--version` prints it from a source run or the Linux build.
- At start, the updater tells you when a newer updater release is available. It reads the ten most recent releases once and shows a note under the title that opens the release page.

# 1.0.2

- Support for the suite's new `SCRIPTS/RFSUITE` layout: code goes to `SCRIPTS/RFSUITE/core`, pilot data to `SCRIPTS/RFSUITE/user`. A source-branch install stages the layout the tree's own `lib/paths.lua` names, so older and newer branches keep working. An install removes the code of every layout plus the bytecode the radio wrote beside the entry files (which can point at a removed folder); the data folders are never touched.
- The installed code version shown in the updater now reflects the code the entry file actually loads, even when both code folders are present on a card (e.g. after an older archive was unpacked over a newer install).
- An install now stops when a folder cannot be removed, instead of merging new files into a partly removed one.
- The settings backup step and its checkbox have been dropped: the suite writes `preferences.lua` and converts a `preferences.ini` itself, and an install no longer removes the data folder, so the step protected nothing.

# 1.0.1

- Radio detection: a drive is only treated as an EdgeTX radio with a firmware marker (`RADIO/radio.yml`, `RADIO/radio.bin` or a `.cpuid` file), or with `SCRIPTS` plus three standard EdgeTX folders. A bare `SCRIPTS` folder such as `C:\SCRIPTS` is no longer selected as the install target. When no radio is found, no drive is preselected.
- Source-branch installs (for example `Branch: master`): language files containing `--` inside a string (such as `steht dort --.`) are read correctly. Before, every `@i18n(...)@` tag stayed unresolved and the menus showed raw keys.
- A language file that cannot be read now stops the installation with an error message instead of silently installing without translations.

# 1.0.0

- Initial standalone release, split out of rotorflight-lua-edgetx-suite's `bin/updater` tool.
- Desktop utility (Windows/macOS/Linux) to detect connected EdgeTX radios/SD cards and install or update the Rotorflight Lua EdgeTX Suite from GitHub releases, pre-releases, or local ZIP files.
