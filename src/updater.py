#!/usr/bin/env python3
"""
Rotorflight Lua EdgeTX Suite Updater / Installer
A desktop utility to download, install, and update the Rotorflight Lua suite for EdgeTX radios.
"""

import array
import bisect
import errno
import os
import sys
import json
import hashlib
import shutil
import tempfile
from stat import S_ISDIR
import zipfile
import threading
import platform
import re
import ssl
import urllib.request
import urllib.error
import webbrowser
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from typing import List, Dict, Optional, Tuple

APP_TITLE = "Rotorflight EdgeTX Suite Updater"
APP_VERSION = "1.0.5"
try:
    # gen_version_info.py writes the version a build was made for (release tag, snapshot,
    # PR-<n>, commit-<sha>). Without that file, as in a fresh checkout, APP_VERSION stays.
    from _version import VERSION as APP_VERSION
except ImportError:
    pass
DEFAULT_REPO = "rotorflight/rotorflight-lua-edgetx-suite"
GITHUB_API_RELEASES = f"https://api.github.com/repos/{DEFAULT_REPO}/releases"

# The updater's own releases, read once per start to tell the user about a newer updater.
# The list rather than /releases/latest: release candidates are published as ordinary releases,
# so "latest" can be a candidate that hides a newer final release.
UPDATER_REPO = "rotorflight/rotorflight-lua-edgetx-suite-updater"
UPDATER_RELEASES_API = f"https://api.github.com/repos/{UPDATER_REPO}/releases?per_page=10"
UPDATER_RELEASES_PAGE = f"https://github.com/{UPDATER_REPO}/releases"
# x.y.z with an optional suffix such as -RC1; the release tags carry a "release/" prefix.
RELEASE_VERSION_RE = re.compile(r"^(?:release/)?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.]+))?$")


def parse_release_version(text) -> Optional[Tuple[int, int, int, str]]:
    """(major, minor, patch, suffix) of x.y.z[-suffix]; None for PR-<n>, commit-<sha> and other names."""
    m = RELEASE_VERSION_RE.match((text or "").strip()) if isinstance(text, str) else None
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or ""


def is_newer_updater_release(running: str, latest_tag: str) -> bool:
    """True when latest_tag is a final release above the running version.

    A build whose name is not a version (PR, commit, most snapshots) is never told. A release
    candidate is never announced, while the final release of a running candidate is.
    """
    cur = parse_release_version(running)
    new = parse_release_version(latest_tag)
    if cur is None or new is None or new[3]:
        return False
    # A final release sorts above its own candidates.
    return new[:3] + (1,) > cur[:3] + (0 if cur[3] else 1,)


def fetch_latest_updater_release(timeout: float = 8) -> Optional[Tuple[str, str]]:
    """(tag, release page) of the highest final release among the updater's ten most recent, or None."""
    try:
        req = urllib.request.Request(UPDATER_RELEASES_API, headers={"User-Agent": "RFSuite-EdgeTX-Updater"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        # Offline, rate limited or an unexpected answer: there is nothing worth telling the user.
        return None
    best = None
    for rel in data if isinstance(data, list) else []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        version = parse_release_version(rel.get("tag_name"))
        if version is None or version[3]:
            continue  # not a release tag, or a release candidate
        if best is None or version[:3] > best[0]:
            best = (version[:3], rel)
    if best is None:
        return None
    page = best[1].get("html_url")
    if not isinstance(page, str) or not page.startswith(UPDATER_RELEASES_PAGE + "/"):
        page = UPDATER_RELEASES_PAGE
    return best[1]["tag_name"], page


# Standard EdgeTX SD card folders. A SCRIPTS folder alone is not proof of a
# radio (e.g. C:\SCRIPTS), so it must sit alongside several of these.
RADIO_ROOT_HINTS = ("IMAGES", "LOGS", "MODELS", "RADIO", "SCREENSHOTS", "SOUNDS", "TEMPLATES", "THEMES", "WIDGETS")
AUTO_DETECT_MIN_HINTS = 3
# Where Linux mounts a card: /media/<label>, /media/<user>/<label>, /run/media/<user>/<label>,
# /mnt/<name> (under WSL /mnt/<drive letter>), and on a Chromebook /mnt/chromeos/removable/<label>.
# The scan looks this many levels below each base and never descends into a card it found, so a
# data disk mounted there is not walked.
LINUX_MOUNT_BASES = ("/media", "/run/media", "/mnt", "/mnt/chromeos/removable")
LINUX_SCAN_DEPTH = 2
# Network shares are skipped: a card is never one, and a share that is down can block every look.
# The match is by mount point (a share mounted below a local folder may still be looked at once).
NETWORK_FS_TYPES = frozenset((
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "ncpfs", "afs", "ceph", "glusterfs",
    "davfs", "fuse.davfs2", "fuse.sshfs", "fuse.rclone", "fuse.gvfsd-fuse",
))


# Where the suite's code and the pilot's data sit on the card, by suite version. The newer layout comes
# first. The data folders are named so that a source tree can be staged; an install never removes one.
CODE_FOLDERS = (("SCRIPTS", "RFSUITE", "core"), ("SCRIPTS", "TOOLS", "rfsuite-core"))
DATA_FOLDERS = (("SCRIPTS", "RFSUITE", "user"), ("SCRIPTS", "TOOLS", "rfsuite.user"))

# The radio writes bytecode beside each entry file it runs, and loads it unless the source is newer.
# An entry's old bytecode can point at a code folder an install has just removed.
ENTRY_BYTECODE = (
    ("SCRIPTS", "TOOLS", "rfsuite.luac"),
    ("SCRIPTS", "FUNCTIONS", "rfsbg.luac"),
    ("WIDGETS", "rfsuite", "main.luac"),
    ("WIDGETS", "rfsuitesvc", "main.luac"),
)

# What the suite's packages put on the card outside its code and data folders, in every version so
# far. A package that does not carry one of these leaves the copy of an earlier install behind, and
# such a copy loads code from a folder the install has just removed. Pilots' own scripts, widgets and
# templates sit beside these under other names. The radio writes only bytecode into the widget folders,
# so those two are removed whole; everything else is removed file by file.
SUITE_FOLDERS = (
    ("WIDGETS", "rfsuite"),
    ("WIDGETS", "rfsuitesvc"),
)
SUITE_FILES = (
    ("SCRIPTS", "FUNCTIONS", "rfsbg.lua"),
    ("TEMPLATES", "5.Rotorflight", "Rotorflight.lua"),
    ("TEMPLATES", "5.Rotorflight", "Rotorflight.luac"),
    ("TEMPLATES", "5.Rotorflight", "Rotorflight.txt"),
    ("TEMPLATES", "5.Rotorflight", "Rotorflight.yml"),
    ("TEMPLATES", "5.Rotorflight", "about.txt"),
)


def source_tree_layout(src_core: str) -> tuple:
    """(code folder, data folder) a source tree expects on the card, read from its lib/paths.lua.

    A tree with no such file, or one that names neither known code folder, predates the module and
    uses the older layout.
    """
    try:
        with open(os.path.join(src_core, "lib", "paths.lua"), "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return CODE_FOLDERS[1], DATA_FOLDERS[1]
    match = re.search(r'\bcore\s*=\s*"/([^"]+)"', content)
    named = tuple(match.group(1).split("/")) if match else None
    if named == CODE_FOLDERS[0]:
        return CODE_FOLDERS[0], DATA_FOLDERS[0]
    return CODE_FOLDERS[1], DATA_FOLDERS[1]


def code_folders_by_use(card_root: str) -> tuple:
    """The code folders with the one the tool entry on the card loads first.

    Both can be on a card: an older archive unpacked over a newer install leaves the newer folder
    behind, and it is the entry file that says which of the two runs.
    """
    try:
        with open(os.path.join(card_root, "SCRIPTS", "TOOLS", "rfsuite.lua"), "r", encoding="utf-8", errors="ignore") as f:
            entry = f.read()
    except OSError:
        return CODE_FOLDERS
    if "/".join(CODE_FOLDERS[1]) in entry and "/".join(CODE_FOLDERS[0]) not in entry:
        return (CODE_FOLDERS[1], CODE_FOLDERS[0])
    return CODE_FOLDERS


def read_suite_version(src_core: str) -> str:
    """The version a source tree's lib/version.lua names, as the suite's packager reads it."""
    try:
        with open(os.path.join(src_core, "lib", "version.lua"), "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return "0.1.0"
    parts = [re.search(rf"M\.{name}\s*=\s*(\d+)", content) for name in ("MAJOR", "MINOR", "PATCH")]
    if all(parts):
        return ".".join(m.group(1) for m in parts)
    return "0.1.0"


def announced_languages(src_core: str) -> set:
    """The languages a source tree's lib/system_locale.lua recognises (`normalizeLanguage`).

    Read as the suite's packager reads them (bin/package/build_package.py, runtime_languages), with any
    spacing or line breaks inside each check. A package baked for one of these announces in it unless
    the pilot picks another language.
    """
    try:
        with open(os.path.join(src_core, "lib", "system_locale.lua"), "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return set()
    m = re.search(r"local function normalizeLanguage\(value\)(.*?)\nend", content, re.S)
    return set(re.findall(r'if\s+text\s*==\s*"([a-z]+)"\s+then\s+return\s+"\1"\s+end', m.group(1))) if m else set()


SOUND_CATEGORIES = ("adj", "app", "evt", "stat", "gov", "inflight")


def sound_pack_source(src_audio: str, lang: str) -> str:
    """The folder a language's sound pack is staged from: its `default` folder where there is one, else the
    language folder itself, as the suite's packager reads it (bin/package/build_package.py, copy_audio_pack)."""
    pack = os.path.join(src_audio, lang, "default")
    return pack if os.path.isdir(pack) else os.path.join(src_audio, lang)


def sound_pack_has_files(src_audio: str, lang: str) -> bool:
    """Whether staging a language's sound pack copies at least one file.

    Only the categories in SOUND_CATEGORIES are staged, so a pack holding nothing but a README, or an empty
    `default` folder beside a filled language folder, stages nothing. The suite's packager self-test
    refuses an archive whose pack holds no file (sound_pack_problems).
    """
    pack = sound_pack_source(src_audio, lang)
    for sub in SOUND_CATEGORIES:
        for _, _, files in os.walk(os.path.join(pack, sub)):
            if files:
                return True
    return False


def missing_sound_pack(src_core: str, src_audio: str, lang: str) -> Optional[str]:
    """The language a `lang` install of a tree would announce in, when the tree has no sound pack for it.

    The baked language is both the one the suite announces in and the package language its audio lookup
    falls back to: the chosen language where the tree recognises it, English otherwise. Without that
    pack another one staged in its place is never played. The suite's packager self-test refuses such a
    tree, and an install refuses it too rather than leave the suite silent. A pack whose staged categories
    hold no file counts as missing, as in that self-test. None when the pack is there, when nothing is
    baked (no translation for `lang`), or when the recognised languages cannot be read.
    """
    if not os.path.isdir(src_audio) or not os.path.isfile(os.path.join(src_core, "i18n", f"{lang}.lua")):
        return None
    announced = announced_languages(src_core)
    if not announced:
        return None
    effective = lang if lang in announced else "en"
    return None if sound_pack_has_files(src_audio, effective) else effective


def sound_packs_to_stage(src_core: str, src_audio: str, lang: str) -> list:
    """The sound packs a source tree's own packager puts into the archive for `lang`.

    A tree whose lib/system_locale.lua has packageLanguage() plays an announcement the chosen
    language's pack lacks from the package's own pack, so its packager stages that one pack: the
    pack of the language the package announces in. An older tree has no such fallback
    (a pilot who chose the other language would hear nothing), so it gets both packs as before.
    """
    try:
        with open(os.path.join(src_core, "lib", "system_locale.lua"), "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        content = ""
    # A definition at the start of a line, outside a Lua long bracket of any level -- a long comment
    # (`--[=[ ... ]=]`) or a long string (`[=[ ... ]=]`) -- so one that is only commented out or quoted
    # does not count; a `-- function ...` line does not start with it either.
    content = re.sub(r"(?:--)?\[(=*)\[.*?\]\1\]", "", content, flags=re.DOTALL)
    defined = re.search(r"^[ \t]*(?:function\s+M\.packageLanguage\s*\(|M\.packageLanguage\s*=\s*function\b)",
                        content, re.MULTILINE)
    if not defined:
        return ["en", "de"]
    # The pack the package announces in, as the packager self-test expects it: a language the tree
    # recognises announces in itself, any other in English. Where the recognised languages cannot be
    # read, the pack is chosen by its folder alone, as before.
    announced = announced_languages(src_core)
    if announced:
        return [lang if lang in announced else "en"]
    return [lang if os.path.isdir(os.path.join(src_audio, lang)) else "en"]


def write_build_identity(stage_dir: str, staging_core: str, version: str) -> str:
    """Writes <code folder>/build.txt the way the suite's packager does (bin/package/build_package.py).

    The suite's lib/precompile.lua compares this identity with the one it last compiled and rebuilds
    all bytecode when it changes. Without the file it compares the version number, which two builds
    of different branches share. The identity is a digest over the staged lua sources, so it changes
    whenever they do; the digest leads because the radio compares only a bounded prefix.
    """
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(stage_dir):
        dirs.sort()
        for name in sorted(files):
            if not name.endswith(".lua"):
                continue
            full_p = os.path.join(root, name)
            digest.update(os.path.relpath(full_p, stage_dir).replace(os.sep, "/").encode("utf-8"))
            digest.update(b"\0")
            with open(full_p, "rb") as fh:
                digest.update(fh.read())
            digest.update(b"\0")
    identity = f"{digest.hexdigest()[:16]}-{version}"
    with open(os.path.join(staging_core, "build.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write(identity + "\n")
    return identity


# The folders remove_previous_code empties before the new package is moved into place.
REMOVED_CODE_FOLDERS = CODE_FOLDERS + (("SCRIPTS", "TOOLS", "rfsuite"),)


def remove_previous_code(target_root: str, log=lambda _message: None) -> None:
    """Removes the suite's code from a card, in every layout, and leaves the pilot's data alone.

    A folder that cannot be removed raises: new files merged into a partly removed one would run
    beside the previous version's.
    """
    for parts in REMOVED_CODE_FOLDERS:
        folder = os.path.join(target_root, *parts)
        if os.path.isdir(folder):
            log(f"Cleaning previous installation in {'/'.join(parts)}...")
            shutil.rmtree(folder)
    for parts in ENTRY_BYTECODE:
        bytecode = os.path.join(target_root, *parts)
        if os.path.isfile(bytecode):
            log(f"Removing old bytecode {'/'.join(parts)}...")
            os.remove(bytecode)


def carries_entry(stage_dir: str, parts: tuple) -> bool:
    """Whether the staged package has this entry under any letter case.

    The card's FAT file system ignores case, so a package entry spelled differently has been copied
    onto the card's entry of that name; the staging folder may sit on a file system that does not, and
    may then hold several spellings of one folder side by side. A folder that cannot be read raises
    rather than counting as absent, so it cannot cause the removal of what was copied from it.
    """
    if not parts:
        return True
    try:
        names = os.listdir(stage_dir)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return any(carries_entry(os.path.join(stage_dir, name), parts[1:])
               for name in names if name.lower() == parts[0].lower())


def remove_entries_not_in(target_root: str, stage_dir: str, log=lambda _message: None) -> None:
    """Removes each of the suite's entries outside its code folder that the staged package does not carry.

    An entry the package carries has just been overwritten by the copy. A template folder left empty
    is removed with its last file. Runs after the package is on the card, so an install that fails
    earlier leaves these entries where they were, and a failure here leaves the new package complete.
    """
    for parts in SUITE_FOLDERS + SUITE_FILES:
        if carries_entry(stage_dir, parts):
            continue
        entry = os.path.join(target_root, *parts)
        if parts in SUITE_FOLDERS and os.path.isdir(entry):
            log(f"Removing {'/'.join(parts)}, which this package does not carry...")
            shutil.rmtree(entry)
        elif parts in SUITE_FILES and os.path.isfile(entry):
            log(f"Removing {'/'.join(parts)}, which this package does not carry...")
            os.remove(entry)
    templates = os.path.join(target_root, "TEMPLATES", "5.Rotorflight")
    if os.path.isdir(templates) and not os.listdir(templates):
        os.rmdir(templates)


def drop_packaged_data(stage_dir: str, log=lambda _message: None) -> None:
    """Removes the data folders from what is about to be copied, so no package overwrites the pilot's files."""
    for parts in DATA_FOLDERS:
        folder = os.path.join(stage_dir, *parts)
        if os.path.isdir(folder):
            log(f"Leaving the pilot's data alone: not copying {'/'.join(parts)}...")
            shutil.rmtree(folder)


# Where an install copies the package on the card before it replaces the installed suite. EdgeTX
# opens only its own named folders (SCRIPTS, WIDGETS, TEMPLATES, ...), so a folder here is not loaded.
CARD_STAGING_FOLDER = ".rfsuite-install"

# What the pilot is told about the card when an install fails.
CARD_UNCHANGED = "The suite on the card was not changed."
CARD_INCOMPLETE = ("The suite on the card may now be incomplete and may not start on the radio. "
                   "Run the install again before you fly.")
CARD_NEW_COMPLETE = ("The new suite is complete on the card, but some files of the previous one "
                     "may be left beside it.")


# The cluster size assumed where the card's own cannot be read: the usual FAT32 one of an SDHC card.
DEFAULT_CLUSTER_SIZE = 32 * 1024


def card_cluster_size(path: str) -> Optional[int]:
    """The allocation unit of the file system that holds `path`, or None where it cannot be read.

    On Windows the volume is looked up from the path itself, so a card mounted into a folder of
    another drive answers for the card, not for that drive.
    """
    try:
        if os.name == "nt":
            import ctypes
            volume = ctypes.create_unicode_buffer(1024)
            if not ctypes.windll.kernel32.GetVolumePathNameW(os.path.abspath(path), volume, len(volume)):
                return None
            sectors, sector_size, free_clusters, total_clusters = (ctypes.c_ulong() for _ in range(4))
            if ctypes.windll.kernel32.GetDiskFreeSpaceW(
                    volume.value, ctypes.byref(sectors), ctypes.byref(sector_size),
                    ctypes.byref(free_clusters), ctypes.byref(total_clusters)):
                size = sectors.value * sector_size.value
                return size or None
            return None
        stat = os.statvfs(path)
        return stat.f_frsize or stat.f_bsize or None
    except (OSError, AttributeError, ValueError):
        return None


def _directory_entries(name: str) -> int:
    """32-byte directory entries a name takes: FAT (a short entry plus long-name entries of 13
    characters) or exFAT (two entries plus name entries of 15 characters), whichever is more.
    Both count UTF-16 units, so a character outside the basic plane counts twice."""
    units = len(name.encode("utf-16-le", "surrogatepass")) // 2
    return max(1 + -(-units // 13), 2 + -(-units // 15))


def space_needed_on_card(stage_dir: str, cluster: int) -> int:
    """Bytes the staged package takes on a card with this cluster size.

    Every file takes whole clusters, and every folder the clusters its directory entries fill, so
    many small files with long names need far more than their data. A folder that cannot be read
    raises rather than making the figure too small.
    """
    def unreadable(error):
        raise error

    total = 0
    for root, dirs, files in os.walk(stage_dir, onerror=unreadable):
        entries = 2 + sum(_directory_entries(name) for name in dirs + files)  # with "." and ".."
        total += max(1, -(-entries * 32 // cluster)) * cluster
        for name in files:
            size = os.path.getsize(os.path.join(root, name))
            total += -(-size // cluster) * cluster
    return total


def is_disk_full(error: BaseException) -> bool:
    """Whether an error is a full file system; Windows reports one of its two codes as EINVAL."""
    return getattr(error, "errno", None) == errno.ENOSPC or getattr(error, "winerror", None) in (39, 112)


def card_space_message(stage_dir: str, target_root: str, log=lambda _message: None) -> str:
    """What the pilot is told when the copy onto the card ran out of space."""
    cluster = card_cluster_size(target_root)
    measured = cluster is not None
    needed = space_needed_on_card(stage_dir, cluster or DEFAULT_CLUSTER_SIZE)
    mb = -(-needed // (1024 * 1024))
    log(f"Space this package needs on the card: {mb} MB "
        f"({'cluster size ' + str(cluster) if measured else 'cluster size unknown, assumed ' + str(DEFAULT_CLUSTER_SIZE)} bytes).")
    return (f"This install needs about {mb} MB of free space on the card, because the new version is "
            "copied next to the installed one before it replaces it. Free up that much space, then "
            "install again.")


# Where the per-card install locks are kept; None means the system's temporary folder.
CARD_LOCK_DIR = None


class CardBusy(Exception):
    """Another updater on this PC is installing onto the same card."""


class CardLockUnavailable(Exception):
    """The install lock could not be taken for another reason than another updater holding it."""


def card_lock_path(target_root: str) -> str:
    """The lock file for a card, named by the user and the card's resolved path, links followed.

    The user's id is part of the name where the system has one: in a shared temporary folder a
    lock file another account left behind could not be opened, and would refuse every install.
    A path the system cannot resolve keeps its absolute form, so the lock can still be taken.
    """
    try:
        resolved = os.path.realpath(target_root)
    except (OSError, ValueError):
        resolved = os.path.abspath(target_root)
    key = os.path.normcase(resolved).rstrip(os.sep + (os.altsep or "")) or os.sep
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    user = f"{os.getuid()}-" if hasattr(os, "getuid") else ""
    return os.path.join(CARD_LOCK_DIR or tempfile.gettempdir(), f"rfsuite-updater-{user}{digest}.lock")


def _lock_unavailable(path, error) -> CardLockUnavailable:
    where = path or "in the temporary folder"
    reason = getattr(error, "strerror", None) or str(error) or type(error).__name__
    return CardLockUnavailable(f"The updater could not take its install lock {where} ({reason}). "
                               "It needs to create and write that file to install. "
                               "This updater has not changed anything on the card.")


def acquire_card_lock(target_root: str, log=lambda _message: None):
    """Takes the lock for a card and returns its open file.

    The operating system holds the lock until the file is closed or the process ends, so an updater
    that crashes or is closed leaves no lock behind. A lock another updater holds raises CardBusy.
    Any other failure -- the lock file cannot be made or opened, or the lock call fails for another
    reason -- raises CardLockUnavailable, so two installs can never share the card unguarded. Which
    call failed decides, not the error number alone: Windows reports a refused open and a held lock
    with the same one.
    The file is never deleted: removing it could let a third updater lock a new file of that name.
    """
    path = None
    try:
        path = card_lock_path(target_root)
        handle = open(path, "a+b")
    except OSError as error:
        log(f"Could not open the install lock {path}: {error}")
        raise _lock_unavailable(path, error)
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        handle.close()
        held = (errno.EACCES,) if os.name == "nt" else (errno.EAGAIN, errno.EWOULDBLOCK)
        if error.errno not in held:
            log(f"Could not lock {path}: {error}")
            raise _lock_unavailable(path, error)
        raise CardBusy("Another updater is installing onto this card. Wait for it to finish, then install "
                       "again. This updater has not changed anything on the card.")
    return handle


def release_card_lock(handle) -> None:
    if handle is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass  # closing the file below releases it as well
    finally:
        handle.close()


class InstallClosed(Exception):
    """The window was closed during an install, before the install began to replace the suite."""


def stage_on_card(stage_dir: str, target_root: str, copy_tree, log=lambda _message: None) -> str:
    """Copies the package into a staging folder on the card and returns its path.

    This is the long part of an install. It runs while the installed suite is still complete, so a
    card that fills up or is pulled here, or a window closed here, leaves that suite as it was. A
    staging folder left by an earlier install is removed first; one that cannot be removed raises.

    A package whose top level holds an entry that is the staging folder itself on this card is
    refused before the installed suite is touched: moving it into place would collide with the
    staging folder. The card is asked, not the name, because FAT ignores case, drops a trailing dot
    and also finds a folder by its short 8.3 name.
    """
    staging = os.path.join(target_root, CARD_STAGING_FOLDER)
    if os.path.lexists(staging):
        log("Removing the staging folder an earlier install left on the card...")
        shutil.rmtree(staging)
    copy_tree(stage_dir, staging)
    name = entry_that_is_the_staging_folder(staging, target_root)
    if name is not None:
        raise ValueError(f"The package has an entry '{name}' at its top level that is the same, on this card, "
                         f"as '{CARD_STAGING_FOLDER}', the folder this installer uses for its own copy. Remove "
                         "that entry from the package, then install again.")
    conflict = type_conflict(staging, target_root)
    if conflict is not None:
        path, on_card = conflict
        in_package = "folder" if on_card == "file" else "file"
        raise ValueError(f"The package has a {in_package} '{path}' where the card has a {on_card} of that name. "
                         "Remove or rename it in the package, then install again.")
    mounted = folder_on_another_device(staging, target_root)
    if mounted is not None:
        raise ValueError(f"The folder '{mounted}' in the install folder is on another drive or file system, "
                         "mounted into it. The installer moves the package into place and cannot move files "
                         "onto another drive. Install into a folder without a mounted folder inside it.")
    return staging


def stale_staging_on_another_device(target_root: str) -> Optional[str]:
    """The folder in a staging folder left by an earlier install that is on another device than the
    install folder, or None. Asked before that staging folder is deleted, so that a mount there does
    not lose the files of the other drive. A place that cannot be read raises.
    """
    staging = os.path.join(target_root, CARD_STAGING_FOLDER)
    if not os.path.isdir(staging) or os.path.islink(staging):
        return None
    device = device_of(target_root)

    def fail(error: OSError) -> None:
        raise error

    for folder, _subfolders, _files in os.walk(staging, onerror=fail):
        if device_of(folder) != device:
            return os.path.relpath(folder, target_root).replace(os.sep, "/")
    return None


def type_conflict(staging: str, target_root: str) -> Optional[tuple]:
    """(path, "file" or "folder" on the card) where the move would put a staged file onto a folder or a
    staged folder onto a file, or None.

    Walks the staged tree the way move_staged_into_place moves it and asks the card for each place,
    so it runs before the installed suite is touched. A place that is a folder remove_previous_code
    removes first is free when the move reaches it: a staged folder there is moved whole and not
    looked into, a staged file is no conflict. The same holds for an entry's bytecode file, which
    remove_previous_code deletes first. A place that cannot be read raises.
    """
    def removed_first(rel: tuple, on_card: str) -> bool:
        """Whether rel is, on this card, what remove_previous_code removes under its own name."""
        removed_paths, exists = (REMOVED_CODE_FOLDERS, os.path.isdir) if on_card == "folder" else (ENTRY_BYTECODE, os.path.isfile)
        for parts in removed_paths:
            if tuple(part.lower() for part in parts) != tuple(part.lower() for part in rel):
                continue
            removed = os.path.join(target_root, *parts)
            if not exists(removed):
                return False
            return tuple(rel) == parts or os.path.samefile(removed, os.path.join(target_root, *rel))
        return False

    def kind(path: str) -> Optional[str]:
        try:
            return "folder" if S_ISDIR(os.lstat(path).st_mode) else "file"
        except FileNotFoundError:
            return None

    def walk(rel: tuple) -> Optional[tuple]:
        on_card = kind(os.path.join(target_root, *rel))
        if on_card is None:
            return None  # moved whole, nothing in the way
        if removed_first(rel, on_card):
            return None
        staged = os.path.join(staging, *rel)
        if kind(staged) == "folder":
            if on_card != "folder":
                return "/".join(rel), on_card
            for name in os.listdir(staged):
                found = walk(rel + (name,))
                if found:
                    return found
            return None
        return ("/".join(rel), on_card) if on_card == "folder" else None

    for name in os.listdir(staging):
        found = walk((name,))
        if found:
            return found
    return None


def device_of(path: str) -> int:
    return os.stat(path).st_dev


def folder_on_another_device(staging: str, target_root: str) -> Optional[str]:
    """The card folder the move would write into that is on another device than the staging folder, or None.

    The move renames, and a rename cannot cross devices. On an SD card everything is one device; a folder
    of another drive or file system mounted into the install folder is not, and would stop the move
    after the installed suite was removed. Asked, before the installed suite is touched, for every
    staged folder whose place on the card is a folder already, and for every folder inside the code
    folders remove_previous_code removes, which a mount would stop half way. A place that cannot be
    read raises. A mount of the same device (a bind mount) is not told apart.
    """
    device = device_of(staging)

    def fail(error: OSError) -> None:
        raise error

    def found(place: str) -> str:
        return os.path.relpath(place, target_root).replace(os.sep, "/")

    for folder, subfolders, _files in os.walk(staging, onerror=fail):
        rel = os.path.relpath(folder, staging)
        if rel == os.curdir:
            place = target_root  # the install folder itself, also when it is reached by a link
        else:
            place = os.path.join(target_root, rel)
            try:
                st = os.lstat(place)
            except FileNotFoundError:
                subfolders[:] = []  # moved whole, inside the staging folder's device
                continue
            if not S_ISDIR(st.st_mode):
                subfolders[:] = []
                continue
        if device_of(place) != device:
            return found(place)
    for parts in REMOVED_CODE_FOLDERS:
        removed = os.path.join(target_root, *parts)
        if os.path.isdir(removed) and not os.path.islink(removed):
            for folder, _subfolders, _files in os.walk(removed, onerror=fail):
                if device_of(folder) != device:
                    return found(folder)
    return None


def entry_that_is_the_staging_folder(staging: str, target_root: str) -> Optional[str]:
    """The staged top-level entry whose place on the card is the staging folder itself, or None.

    Asked by path, the way the move will resolve it: an empty marker with a random name is put into
    the staging folder, and an entry whose place on the card shows that marker inside it leads into
    the staging folder, whatever the alias (case, a trailing dot, a short 8.3 name, a link).
    """
    marker_name = "~" + os.urandom(4).hex()
    marker = os.path.join(staging, marker_name)
    open(marker, "x").close()
    try:
        for name in os.listdir(staging):
            if name == marker_name:
                continue
            try:
                os.lstat(os.path.join(target_root, name, marker_name))
            except (FileNotFoundError, NotADirectoryError):
                continue  # an ordinary place: it does not lead into the staging folder
            return name  # any other error raises: an unchecked entry must not reach the swap
        return None
    finally:
        os.remove(marker)


def move_staged_into_place(staging: str, target_root: str) -> None:
    """Moves the staged package from its staging folder to its place on the card.

    Renames on one volume, so no file data is written: a folder the card does not have yet moves
    whole, a file replaces the card's file of that name. The staging folder is removed afterwards.
    """
    def move(src: str, dst: str) -> None:
        if os.path.isdir(src):
            if not os.path.lexists(dst):
                os.rename(src, dst)
                return
            os.makedirs(dst, exist_ok=True)
            for name in os.listdir(src):
                move(os.path.join(src, name), os.path.join(dst, name))
        else:
            os.replace(src, dst)

    for name in os.listdir(staging):
        move(os.path.join(staging, name), os.path.join(target_root, name))
    shutil.rmtree(staging, ignore_errors=True)


def release_install_asset(release: Dict, language: Optional[str] = None) -> Optional[Dict]:
    """The release asset an install downloads: the ZIP for `language`, else any ZIP, else None.

    Without a language it answers whether the release can be installed at all.
    """
    assets = release.get("assets") or []
    if language:
        for asset in assets:
            name = asset.get("name", "")
            if name.endswith((f"_{language}.zip", f"-{language}.zip")):
                return asset
    for asset in assets:
        if asset.get("name", "").endswith(".zip"):
            return asset
    return None


def _strip_lua_comment(line: str) -> str:
    """Remove a trailing Lua '--' comment from one line.

    A '--' inside a quoted string is text, not a comment: the German help
    line `"... steht dort --."` must keep its closing quote. The line ending
    is kept so the caller's line handling is unchanged.
    """
    quote = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif line.startswith("--", i):
            ending = "\n" if line.endswith("\n") else ""
            return line[:i] + ending
        i += 1
    return line


_LUA_SPACE = re.compile(r"[ \t\n\r\f\v]+")
_LUA_LINE_COMMENT = re.compile(r"--[^\n\r]*")
_LUA_FIRST_LINE = re.compile(r"#[^\n\r]*")
_LUA_DIGITS = frozenset("0123456789")
_LUA_LONG_OPEN = re.compile(r"\[(=*)\[")
_LUA_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# As Lua's read_numeral: hex digits and dots, an exponent mark may carry a sign.
_LUA_NUMBER = re.compile(r"0[xX](?:[pP][+-]?|[0-9A-Fa-f.])*|(?:[eE][+-]?|[0-9A-Fa-f.])+")
# A short string: an escape takes the next character, a line break (\r\n or \n\r as one) or, after \z,
# all following white space. An unescaped line break ends an unfinished string, as Lua stops there.
_LUA_SHORT_STRING = {
    quote: re.compile(quote + r"(?:[^%s\\\n\r]|\\z[ \t\n\r\f\v]*|\\(?:\r\n?|\n\r?)|\\.)*%s?" % (quote, quote), re.DOTALL)
    for quote in ('"', "'")
}


def lua_tokens(text: str):
    """Split Lua source into (kind, start, end) spans that cover it without gaps.

    Kinds: "space" (also a leading byte order mark), "comment" (line, long of any level, and a first line
    starting with '#'), "string"
    (short with escapes, long of any level), "name", "number" and "symbol" ('...', '..', '::' and
    every other character on its own). Only as much of Lua as finding token boundaries needs: an
    unfinished string or comment runs to the end of its line or of the text, nothing is rejected.

    """
    i, n = 0, len(text)
    if text.startswith("\ufeff"):
        i = 1
        yield "space", 0, i
    if text.startswith("#", i):
        start, i = i, _LUA_FIRST_LINE.match(text, i).end()
        yield "comment", start, i
    while i < n:
        ch = text[i]
        if ch in " \t\n\r\f\v":
            kind, end = "space", _LUA_SPACE.match(text, i).end()
        elif text.startswith("--", i):
            kind = "comment"
            m = _LUA_LONG_OPEN.match(text, i + 2)
            if m:
                close = text.find("]" + m.group(1) + "]", m.end())
                end = n if close < 0 else close + len(m.group(1)) + 2
            else:
                end = _LUA_LINE_COMMENT.match(text, i).end()
        elif ch == "[" and _LUA_LONG_OPEN.match(text, i):
            m = _LUA_LONG_OPEN.match(text, i)
            close = text.find("]" + m.group(1) + "]", m.end())
            kind, end = "string", n if close < 0 else close + len(m.group(1)) + 2
        elif ch in "\"'":
            kind, end = "string", _LUA_SHORT_STRING[ch].match(text, i).end()
        elif ch == "_" or ch.isascii() and ch.isalpha():
            kind, end = "name", _LUA_NAME.match(text, i).end()
        elif ch in _LUA_DIGITS or ch == "." and text[i + 1:i + 2] in _LUA_DIGITS:
            kind, end = "number", _LUA_NUMBER.match(text, i).end()
        elif text.startswith("...", i):
            kind, end = "symbol", i + 3
        elif text.startswith("..", i) or text.startswith("::", i):
            kind, end = "symbol", i + 2
        else:
            kind, end = "symbol", i + 1
        yield kind, i, end
        i = end


def precompile_i18n(content: str, file_name: str) -> str:
    """One Lua source with its translation calls and key/fallback rows turned into @i18n(...)@ tags.

    The rules of the suite's packager (.vscode/scripts/precompile_i18n.py, process_file), in its order,
    because a package carries no language table: a call left in place shows its English fallback on the
    radio. They are built in rather than run from the branch, so that an install does not execute code
    out of the archive it installs. When the suite adds a rule there, it has to be added here too.

    Stricter than the suite's where a match would leave invalid Lua behind or change what the code
    returns, decided on Lua tokens (lua_tokens):
    - a quoted fallback ends at the first quote that no backslash escapes (lua_string);
    - no call or key/fallback row is taken out of a string or comment, and no call out of a qualified
      name (left_as_written); the page key comes from the first call outside strings and comments;
    - an `x and x("key") or "fallback"` form is replaced only where no operator binding tighter than
      `or` touches it (shares_operands);
    - the help table is the first one outside strings and comments, replaced at its own position, not
      at the first equal text.
    """
    # Whether the call a rule matched has to stay as written, decided on Lua tokens:
    # - it starts inside a string or a comment, so it is text, not a call; replacing it would put the
    #   tag's quotes into the string;
    # - it is the member part of a qualified name (`Other.tr(...)`, `Other. tr(...)`, `obj:tr(...)`):
    #   the last Lua token before it, past white space and comments, is a '.' or ':'. Replacing it
    #   would leave `Other."..."` behind. A concatenation's '..', a label's '::' and a number such as
    #   `1.` are tokens of their own.
    # The text a rule works on is tokenized once, at its first match, and only when a rule matches.
    tokens = {"text": None}

    def scan(text):
        if tokens["text"] is not text:
            # Machine integers rather than lists of int objects: a long page has tens of thousands of tokens.
            starts, ends, text_starts, text_ends = (array.array("q") for _ in range(4))
            for kind, start, end in lua_tokens(text):
                if kind in ("string", "comment"):
                    text_starts.append(start)
                    text_ends.append(end)
                if kind not in ("space", "comment"):
                    starts.append(start)
                    ends.append(end)
            tokens.update(text=text, starts=starts, ends=ends, text_starts=text_starts, text_ends=text_ends)
        return tokens

    def text_end(text, pos):
        # The end of the string or comment pos lies in, or None when it lies in code.
        t = scan(text)
        j = bisect.bisect_right(t["text_starts"], pos) - 1
        return t["text_ends"][j] if j >= 0 and pos < t["text_ends"][j] else None

    def in_text(text, pos):
        return text_end(text, pos) is not None

    def sub_outside_text(pattern, repl, text, name_at=None):
        # As re.sub, but a match that starts inside a string or comment is passed over by searching on from
        # the end of that string or comment, not from the end of the match: a match that starts in a comment
        # can run on into the code after it (`-- buildSimplePage() ...` and the real call on the next line)
        # and would hide the real call. name_at gives the position to judge when the match may open with
        # brackets or white space.
        rx, out, last, pos = re.compile(pattern), [], 0, 0
        while True:
            m = rx.search(text, pos)
            if m is None:
                break
            end = text_end(text, m.start() if name_at is None else name_at(m))
            if end is not None:
                pos = end
                continue
            out.append(text[last:m.start()])
            out.append(repl(m))
            last = pos = m.end()
        if not out:
            return text
        out.append(text[last:])
        return "".join(out)

    def token_before(text, pos):
        # The last Lua token ending at or before pos, past white space and comments ("" at the start).
        t = scan(text)
        i = bisect.bisect_right(t["ends"], pos) - 1
        return text[t["starts"][i]:t["ends"][i]] if i >= 0 else ""

    def left_as_written(m, pos=None):
        pos = m.start() if pos is None else pos
        return in_text(m.string, pos) or token_before(m.string, pos) in (".", ":")

    # The `x and x("key") or "fallback"` forms are replaced as one operand only when no operator that binds
    # tighter than `or` touches them. In `ready and tr and tr("key") or "Save"` the `or` belongs to the whole
    # `ready and ...`; a string in its place turns a false `ready` into `false`. Such a form stays as written
    # and shows its fallback. Keywords are name tokens, and `==`, `~=`, `<=`, `>=` arrive as two symbols.
    binds_tighter = frozenset(("and", "not", "..", "<", ">", "~", "|", "&", "+", "-", "*", "/", "%", "^", "#"))

    def shares_operands(m):
        text, t = m.string, scan(m.string)
        i = bisect.bisect_right(t["ends"], m.start()) - 1
        if i >= 0:
            before = text[t["starts"][i]:t["ends"][i]]
            if before in binds_tighter:
                return True
            if before == "=" and t["starts"][i] > 0 and text[t["starts"][i] - 1] in "=<>~":
                return True
        j = bisect.bisect_left(t["starts"], m.end())
        after = text[t["starts"][j]:t["ends"][j]] if j < len(t["starts"]) else ""
        return after != "not" and after != "#" and (after in binds_tighter or after == "=")

    # A quoted Lua string as the rules below read it: the quote, then its text up to the same quote that no
    # backslash escapes. Stopping at an escaped one would leave the rest of a fallback such as
    # "Say \"yes\"" behind.
    def lua_string(quote_group):
        return r'(["\'])((?:\\.|(?!\%d)[^\\\n])*)\%d' % (quote_group, quote_group)

    # A tag's fallback carries its quotes without a backslash, because the resolving pass escapes what it
    # inserts. While the rules run, a double quote in a fallback is held as a character the source does not
    # contain, so that every tag stays a valid Lua string for the token lookups of the later rules. It is
    # put back before the text is returned.
    held_quote = next(chr(c) for c in range(1, 0x110000) if chr(c) not in content and chr(c) not in '\t\n\r')

    def encode_fallback(s):
        # The quotes without their backslash: the resolving pass escapes what it inserts.
        s = re.sub(r'\\(.)', lambda m: m.group(1) if m.group(1) in '"\'' else m.group(0), s)
        s = s.replace('"', held_quote)
        return s.replace('|', '__PIPE__').replace(')', '__RPAREN__').replace('(', '__LPAREN__').replace(',', '__COMMA__').replace('@', '__AT__')

    def first_outside_text(pattern, text):
        # The first match that does not start inside a string or a comment: a call commented out above the
        # real one must not decide the page's key.
        rx, pos = re.compile(pattern), 0
        while True:
            m = rx.search(text, pos)
            if m is None:
                return None
            end = text_end(text, m.start())
            if end is None:
                return m
            pos = end

    # 1. Find pageT / Common.pageT prefix
    m_prefix = first_outside_text(r'(?:pageT|Common\.pageT)\s*\(\s*["\']([^"\']+)["\']\s*\)', content)
    prefix = m_prefix.group(1) if m_prefix else None

    # 2. If it's a help file, let's also look for keyPrefix
    if not prefix:
        m_keyprefix = first_outside_text(r'keyPrefix\s*=\s*["\']([^"\']+)["\']', content)
        if m_keyprefix:
            prefix = m_keyprefix.group(1)
            # Remove the "app.pages." from keyPrefix if it's there
            if prefix.startswith("app.pages."):
                prefix = prefix[10:]

    # 2b. A page built by Common.buildSimplePage names its own key as the second argument,
    # so it needs neither a pageT call nor a keyPrefix local to be resolvable. Without this
    # such a page produces no marker at all and ships its English fallbacks in every locale.
    if not prefix:
        m_simple = first_outside_text(r'buildSimplePage\s*\(\s*[^,]+,\s*["\']([^"\']+)["\']', content)
        if m_simple:
            prefix = m_simple.group(1)

    if prefix:
        full_prefix = f"app.pages.{prefix}"

        # The cross-page form -- Common.t with a page key of its own, with or without a
        # fallback -- names the page whose block it borrows a key from. It is substituted
        # BEFORE the generic pageText/t pattern below, because both can match the same
        # call and only this one resolves the borrowed page key.
        def sub_commont(m):
            if left_as_written(m):
                return m.group(0)
            page_key = m.group(1)
            key = m.group(2)
            if m.group(4) is not None:
                fallback = encode_fallback(m.group(4))
                return f'"@i18n(app.pages.{page_key}.{key}|{fallback})@"'
            return f'"@i18n(app.pages.{page_key}.{key})@"'
        pattern_common = r'\bCommon\.t\s*\(\s*(?:(?:[a-zA-Z0-9_.]+\.)?i18n|nil)\s*,\s*["\']([^"\']+)["\']\s*,\s*["\']([^"\']+)["\'](?:\s*,\s*' + lua_string(3) + r')?\s*\)'
        content = sub_outside_text(pattern_common, sub_commont, content)

        # Replace pageText(i18n, "key", "fallback") or pageText(ctx.i18n, "key", "fallback") or t(i18n, "key", "fallback") or t(ctx.i18n, "key")
        # The i18n argument may also be guarded, pageText(ctx and ctx.i18n, "key", "fallback"):
        # the marker never uses that argument, and without the guard form every such call
        # shipped as written and showed its English fallback in every locale.
        pattern = r'(?<!\w)(?:pageText|t)\s*\(\s*(?:(?:[a-zA-Z0-9_.]+\s+and\s+)?(?:[a-zA-Z0-9_.]+\.)?i18n|nil)\s*,\s*["\']([^"\']+)["\'](?:\s*,\s*' + lua_string(2) + r')?\s*\)'
        def sub_pagetext(m):
            if left_as_written(m):
                return m.group(0)
            key = m.group(1)
            # A fallback that is itself a marker is not carried inside this one: the resolver
            # makes a single pass, so it would reach the radio as marker text.
            if m.group(3) is not None and not m.group(3).startswith("@i18n("):
                fallback = encode_fallback(m.group(3))
                return f'"@i18n({full_prefix}.{key}|{fallback})@"'
            return f'"@i18n({full_prefix}.{key})@"'
        content = sub_outside_text(pattern, sub_pagetext, content)

        # Support titleKey = "key", titleFallback = "fallback"
        pattern_title = r'\btitleKey\s*=\s*["\']([^"\']+)["\']\s*,\s*titleFallback\s*=\s*' + lua_string(2)
        def sub_title(m):
            if left_as_written(m):
                return m.group(0)
            key = m.group(1)
            fallback = encode_fallback(m.group(3))
            return f'titleKey = "{key}", titleFallback = "@i18n({full_prefix}.{key}|{fallback})@"'
        content = sub_outside_text(pattern_title, sub_title, content)

        # Support labelKey = "key", labelFallback = "fallback" or fallback = "fallback"
        pattern_label = r'\blabelKey\s*=\s*["\']([^"\']+)["\']\s*,\s*(labelFallback|fallback)\s*=\s*' + lua_string(3)
        def sub_label(m):
            if left_as_written(m):
                return m.group(0)
            key = m.group(1)
            prop = m.group(2)
            fallback = encode_fallback(m.group(4))
            return f'labelKey = "{key}", {prop} = "@i18n({full_prefix}.{key}|{fallback})@"'
        content = sub_outside_text(pattern_label, sub_label, content)

        # Support valueKey = "key", valueFallback = "fallback" -- the other half of the
        # row that labelKey/labelFallback above covers. A settings row carries both, and
        # resolving only the label leaves every value in English.
        pattern_value = r'\bvalueKey\s*=\s*["\']([^"\']+)["\']\s*,\s*(valueFallback|fallback)\s*=\s*' + lua_string(3)
        def sub_value(m):
            if left_as_written(m):
                return m.group(0)
            key = m.group(1)
            prop = m.group(2)
            fallback = encode_fallback(m.group(4))
            return f'valueKey = "{key}", {prop} = "@i18n({full_prefix}.{key}|{fallback})@"'
        content = sub_outside_text(pattern_value, sub_value, content)

        # 3. If it's a help file with fallback = { ... }
        m_fallback = first_outside_text(r'(?s)fallback\s*=\s*\{(.*?)\}', content)
        if m_fallback:
            fallback_block = m_fallback.group(1)
            strings = re.findall(r'(["\'])(.*?)\1', fallback_block)
            new_block = fallback_block
            for idx, (quote, string) in enumerate(strings):
                fallback = encode_fallback(string)
                tag = f'"@i18n({full_prefix}.help_p{idx+1}|{fallback})@"'
                new_block = new_block.replace(f'{quote}{string}{quote}', tag, 1)
            # The captured table itself, not the first text equal to it, which may sit earlier in the file.
            start, end = m_fallback.span(1)
            content = content[:start] + new_block + content[end:]

    # 3b. The section header of a simple settings page. It is passed POSITIONALLY --
    # buildSimplePage(ctx, "pageKey", "sectionKey", "Fallback", rows) -- so none of the
    # key = value patterns above can see it, and it stayed English in every locale.
    pattern_section = (r'(\bbuildSimplePage\s*\(\s*[^,]+,\s*)(["\'])([^"\']+)\2(\s*,\s*)'
                       r'(["\'])([^"\']+)\5(\s*,\s*)' + lua_string(8))
    def sub_section(m):
        # Only the string/comment half of the guard: the call itself is qualified (Common.buildSimplePage).
        if in_text(m.string, m.start()):
            return m.group(0)
        page_key, section_key = m.group(3), m.group(6)
        fallback = encode_fallback(m.group(9))
        return (f'{m.group(1)}"{page_key}"{m.group(4)}"{section_key}"{m.group(7)}'
                f'"@i18n(app.pages.{page_key}.{section_key}|{fallback})@"')
    content = sub_outside_text(pattern_section, sub_section, content)

    # 4. Header buttons in header.lua
    if file_name == "header.lua":
        pattern_header = r'\bt\s*\(\s*["\']([^"\']+)["\']\s*,\s*' + lua_string(2) + r'\s*\)'
        def sub_header(m):
            if left_as_written(m):
                return m.group(0)
            key = m.group(1)
            fallback = encode_fallback(m.group(3))
            return f'"@i18n(app.actions.{key}|{fallback})@"'
        content = sub_outside_text(pattern_header, sub_header, content)

    # 5. Widget dynamic translation in runtime.lua & fullscreen_menu.lua
    # Pattern: (t and t("widgets.dashboard.key")) or "fallback"
    pattern_widget_t_and_t = r'\(?\s*\(?\s*\bt\s+and\s+t\s*\(\s*["\']([^"\']+)["\']\s*\)\s*\)?\s*\)?\s*or\s*' + lua_string(2)
    def widget_name_at(m):
        # The match may open with brackets or white space; the guard reads the call's name.
        return m.start() + len(m.group(0)) - len(m.group(0).lstrip("( \t\r\n"))

    def sub_widget_t_and_t(m):
        if left_as_written(m, widget_name_at(m)) or shares_operands(m):
            return m.group(0)
        key = m.group(1)
        fallback = encode_fallback(m.group(3))
        return f'"@i18n({key}|{fallback})@"'
    content = sub_outside_text(pattern_widget_t_and_t, sub_widget_t_and_t, content, widget_name_at)

    # Pattern: t("widgets.dashboard.key", "fallback")
    pattern_widget_t = r'\bt\s*\(\s*["\'](widgets\.dashboard\.[^"\']+)["\']\s*,\s*' + lua_string(2) + r'\s*\)'
    def sub_widget_t(m):
        if left_as_written(m):
            return m.group(0)
        key = m.group(1)
        fallback = encode_fallback(m.group(3))
        return f'"@i18n({key}|{fallback})@"'
    content = sub_outside_text(pattern_widget_t, sub_widget_t, content)

    # Pattern: state.i18n and state.i18n.t and state.i18n.t("key") or "fallback"
    pattern_i18n_full = r'\b(?:[a-zA-Z0-9_]+\.)?i18n\s+and\s+(?:[a-zA-Z0-9_]+\.)?i18n\.t\s+and\s+(?:[a-zA-Z0-9_]+\.)?i18n\.t\s*\(\s*["\']([^"\']+)["\']\s*\)\s*or\s*' + lua_string(2)
    def sub_i18n_full(m):
        if left_as_written(m) or shares_operands(m):
            return m.group(0)
        key = m.group(1)
        fallback = encode_fallback(m.group(3))
        return f'"@i18n({key}|{fallback})@"'
    content = sub_outside_text(pattern_i18n_full, sub_i18n_full, content)

    # Pattern: tr and tr("key") or "fallback"
    pattern_tr_or = r'(?<!\w)tr\s+and\s+tr\s*\(\s*["\']([^"\']+)["\']\s*\)\s*or\s*' + lua_string(2)
    def sub_tr_or(m):
        if left_as_written(m) or shares_operands(m):
            return m.group(0)
        key = m.group(1)
        fallback = encode_fallback(m.group(3))
        return f'"@i18n({key}|{fallback})@"'
    content = sub_outside_text(pattern_tr_or, sub_tr_or, content)

    # Pattern: tr("key", "fallback")
    pattern_tr_call = r'(?<!\w)tr\s*\(\s*["\']([a-zA-Z0-9_]+\.[a-zA-Z0-9_\.]+)["\']\s*,\s*' + lua_string(2) + r'\s*\)'
    def sub_tr_call(m):
        if left_as_written(m):
            return m.group(0)
        key = m.group(1)
        fallback = encode_fallback(m.group(3))
        return f'"@i18n({key}|{fallback})@"'
    content = sub_outside_text(pattern_tr_call, sub_tr_call, content)

    # Pattern: i18n.t("key")
    pattern_i18n_t = r'\b(?:[a-zA-Z0-9_]+\.)?i18n\.t\s*\(\s*["\']([^"\']+)["\']\s*\)'
    content = sub_outside_text(pattern_i18n_t, lambda m: m.group(0) if left_as_written(m) else f'"@i18n({m.group(1)})@"', content)

    # 6. Specific splash screen defaults in runtime.lua and splash.lua
    if file_name == "splash.lua":
        content = re.sub(r'["\']Please wait for telemetry["\']', r'"@i18n(widgets.dashboard.please_wait_for_telemetry)@"', content)

    if file_name == "runtime.lua":
        content = re.sub(r'self\.statusLine\s+or\s+["\']Please wait\.\.\.["\']', r'self.statusLine or "@i18n(widgets.dashboard.please_wait_for_telemetry)@"', content)
    return content.replace(held_quote, '"')


class RadioDetector:
    """Helper to detect connected EdgeTX SD cards / radio drives across OS platforms."""

    @staticmethod
    def is_likely_radio_root(path: str) -> Tuple[bool, int]:
        if not os.path.isdir(path):
            return False, 0

        score = 0
        has_marker = False
        scripts_dir = os.path.join(path, "SCRIPTS")
        sounds_dir = os.path.join(path, "SOUNDS")
        widgets_dir = os.path.join(path, "WIDGETS")
        radio_dir = os.path.join(path, "RADIO")

        if os.path.isfile(os.path.join(path, "radio.cpuid")):
            score += 10
            has_marker = True
        if os.path.isfile(os.path.join(path, "sdcard.cpuid")):
            score += 10
            has_marker = True
        if os.path.isfile(os.path.join(path, "flash.cpuid")):
            score += 8
            has_marker = True
        if os.path.isfile(os.path.join(radio_dir, "radio.yml")) or os.path.isfile(os.path.join(radio_dir, "radio.bin")):
            score += 8
            has_marker = True
        if os.path.isdir(os.path.join(scripts_dir, "TOOLS")):
            score += 5
        if os.path.isdir(scripts_dir):
            score += 3
        if os.path.isdir(widgets_dir):
            score += 2
        if os.path.isdir(sounds_dir):
            score += 2

        hint_count = sum(1 for hint in RADIO_ROOT_HINTS if os.path.isdir(os.path.join(path, hint)))
        is_radio = has_marker or (os.path.isdir(scripts_dir) and hint_count >= AUTO_DETECT_MIN_HINTS)
        return is_radio, score

    @classmethod
    def get_candidate_drives(cls) -> List[Tuple[str, str, int]]:
        candidates = []
        system = platform.system()

        if system == "Windows":
            import string
            for letter in string.ascii_uppercase:
                drive = f"{letter}:\\"
                if os.path.exists(drive):
                    try:
                        is_radio, score = cls.is_likely_radio_root(drive)
                        label = f"{drive} (Radio SD Card)" if is_radio else f"{drive}"
                        candidates.append((drive, label, score, is_radio))
                    except Exception:
                        pass
        elif system == "Darwin":  # macOS
            volumes = "/Volumes"
            if os.path.exists(volumes):
                for item in os.listdir(volumes):
                    path = os.path.join(volumes, item)
                    if os.path.isdir(path):
                        is_radio, score = cls.is_likely_radio_root(path)
                        label = f"{item} (Radio)" if is_radio else item
                        candidates.append((path, label, score, is_radio))
        else:  # Linux
            candidates.extend(cls.scan_linux_mounts())

        # Detected radios first, then highest score
        candidates.sort(key=lambda x: (x[3], x[2]), reverse=True)
        return candidates

    @staticmethod
    def network_mount_points(mounts_text: str) -> List[str]:
        """Mount points of network file systems in /proc/mounts text."""
        points = []
        for line in mounts_text.splitlines():
            fields = line.split()
            if len(fields) >= 3 and fields[2] in NETWORK_FS_TYPES:
                # The kernel writes space, tab, newline and backslash as \040, \011, \012, \134.
                points.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1]))
        return points

    @classmethod
    def scan_linux_mounts(cls, bases=LINUX_MOUNT_BASES, depth: int = LINUX_SCAN_DEPTH,
                          mounts_text: Optional[str] = None) -> List[Tuple[str, str, int, bool]]:
        """Radios up to `depth` levels below each base; a found card is not entered, a network share not looked at."""
        if mounts_text is None:
            try:
                with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
                    mounts_text = f.read()
            except OSError:
                mounts_text = ""
        # A network root file system ("/", a diskless machine) does not make every folder a share.
        network = [m.rstrip("/") for m in cls.network_mount_points(mounts_text) if m.rstrip("/")]

        def on_network_share(path: str) -> bool:
            return any(path == m or path.startswith(m + "/") for m in network)

        found = []
        # The same card under two names, as when /media links to /run/media: listed once, under the
        # name it was first found by. Every name it was found under still counts as a card below.
        found_real = set()
        card_paths = []

        def in_found_card(path: str) -> bool:
            # A card, or a folder on it, reached again from a base nested in another base.
            return any(path == c or path.startswith(c.rstrip(os.sep) + os.sep) for c in card_paths)

        def linked_below_outer_base(base: str) -> bool:
            # A base inside another base (/mnt/chromeos/removable in /mnt) is reached only the way the
            # walk would reach it: through no symbolic link below the outer base. The outer base itself
            # may be a link (some systems link /media or /mnt elsewhere).
            for outer in bases:
                outer = outer.rstrip(os.sep)
                if not outer or not base.startswith(outer + os.sep):
                    continue
                path = outer
                for part in base[len(outer) + 1:].split(os.sep):
                    if part:
                        path = os.path.join(path, part)
                        if os.path.islink(path):
                            return True
            return False

        for base in bases:
            if linked_below_outer_base(base):
                continue
            if on_network_share(base):
                continue
            # /proc/mounts names a share by its resolved path: where /mnt links to /var/mnt, a share
            # at /mnt/nas is listed as /var/mnt/nas. The walk follows no links below the base, so a
            # folder's resolved path is the base's resolved path plus the rest of its own.
            prefix = base.rstrip(os.sep)
            real_prefix = os.path.realpath(base).rstrip(os.sep)
            pending = [(base, 0)]
            while pending:
                path, level = pending.pop()
                if (on_network_share(path) or on_network_share(real_prefix + path[len(prefix):])
                        or in_found_card(path)):
                    continue
                if level > 0:
                    is_radio, score = cls.is_likely_radio_root(path)
                    if is_radio:
                        card_paths.append(path)
                        real = os.path.realpath(path)
                        if real not in found_real:
                            found_real.add(real)
                            found.append((path, f"{os.path.basename(path)} (Radio)", score, True))
                        continue
                if level >= depth:
                    continue
                children = []
                try:
                    with os.scandir(path) as entries:
                        for entry in entries:
                            if entry.name.startswith("."):
                                continue  # never a card: a trash, or what an install cut short left on one
                            try:
                                # Symbolic links are not followed: a link back up the tree would never end.
                                if entry.is_dir(follow_symlinks=False):
                                    children.append(entry.path)
                            except OSError:
                                pass  # this entry only; its siblings are still looked at
                except OSError:
                    continue  # missing, or another user's folder under /media
                children.sort()
                pending.extend((child, level + 1) for child in reversed(children))
        return found


class RFSuiteUpdaterApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_TITLE} {APP_VERSION}")
        self.root.geometry("640x580")
        self.root.minsize(580, 520)

        # Apply icon if exists
        self._set_icon()

        # State
        self.selected_repo = tk.StringVar(value=DEFAULT_REPO)
        self.releases_data = []
        self.local_builds = []
        self.selected_drive = tk.StringVar()
        self.selected_release_tag = tk.StringVar()
        self.selected_language = tk.StringVar(value="de")
        self.include_prereleases = tk.BooleanVar(value=True)
        self.local_zip_path = tk.StringVar()
        self.is_local_mode = tk.BooleanVar(value=False)
        self.install_phase = None  # set while an install runs, see _run_installer_worker
        self.install_temp_dir = None
        # Held by _on_close while it asks, and by the worker when it starts to replace the suite.
        self.install_gate = threading.Lock()
        self.install_closing = False
        self.close_question_open = False

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        if sys.platform == "darwin":
            # Quit from the app or Dock menu calls exit directly unless this command is defined.
            self.root.createcommand("tk::mac::Quit", self._on_close)

        self._configure_styles()
        self._build_ui()

        self.log(f"{APP_TITLE} {APP_VERSION}")

        # Initial background scan
        self.root.after(100, self.refresh_drives)
        self.root.after(200, self.fetch_releases_async)
        self.root.after(300, self.check_for_newer_updater_async)

    def _set_icon(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        ico_path = os.path.join(base_dir, "updater.ico")
        if os.path.isfile(ico_path):
            try:
                self.root.iconbitmap(ico_path)
            except Exception:
                pass

    def _configure_styles(self):
        style = ttk.Style()
        style.theme_use("clam")

        # Palette
        bg_dark = "#1e1e24"
        card_bg = "#2b2d3a"
        fg_text = "#e6e6e6"
        accent = "#0078d4"
        accent_hover = "#106ebe"
        success_color = "#107c41"

        self.root.configure(bg=bg_dark)

        style.configure("TFrame", background=bg_dark)
        style.configure("Card.TFrame", background=card_bg, relief="flat")
        style.configure("TLabel", background=bg_dark, foreground=fg_text, font=("Segoe UI", 9))
        style.configure("Card.TLabel", background=card_bg, foreground=fg_text, font=("Segoe UI", 9))
        style.configure("CardTitle.TLabel", background=card_bg, foreground="#60cdff", font=("Segoe UI", 10, "bold"))
        style.configure("Header.TLabel", background=bg_dark, foreground="#ffffff", font=("Segoe UI", 13, "bold"))
        style.configure("SubHeader.TLabel", background=bg_dark, foreground="#aaaaaa", font=("Segoe UI", 8))
        
        style.configure("TCheckbutton", background=card_bg, foreground=fg_text, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", card_bg)])

        style.configure("TButton", font=("Segoe UI", 9), padding=5)
        style.configure("Accent.TButton", background=accent, foreground="#ffffff", font=("Segoe UI", 10, "bold"), padding=6)
        style.map("Accent.TButton", background=[("active", accent_hover), ("disabled", "#444444")])

        style.configure("Success.TButton", background=success_color, foreground="#ffffff", font=("Segoe UI", 10, "bold"), padding=6)

        style.configure("TCombobox", font=("Segoe UI", 9))
        style.configure("Horizontal.TProgressbar", background=accent, troughcolor="#333333")

    def _build_ui(self):
        # Header container
        header_frame = ttk.Frame(self.root, padding=(16, 10, 16, 4))
        header_frame.pack(fill="x")

        title_lbl = ttk.Label(header_frame, text=APP_TITLE, style="Header.TLabel")
        title_lbl.pack(anchor="w")

        subtitle_lbl = ttk.Label(header_frame, text="Easily install and update Rotorflight Lua scripts on your EdgeTX radio", style="SubHeader.TLabel")
        subtitle_lbl.pack(anchor="w", pady=(2, 0))

        # Shown only when a newer updater release exists.
        self.updater_note_lbl = ttk.Label(header_frame, style="SubHeader.TLabel", foreground="#4ea1ff", cursor="hand2")

        # Main container
        main_frame = ttk.Frame(self.root, padding=(16, 4, 16, 12))
        main_frame.pack(fill="both", expand=True)

        # 1. Drive Selection Card
        self._build_drive_card(main_frame)

        # 2. Release & Language Selection Card
        self._build_release_card(main_frame)

        # 3. Actions & Progress Card
        self._build_actions_card(main_frame)

        # 4. Status and Log Card
        self._build_log_card(main_frame)

    def _build_drive_card(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        card.pack(fill="x", pady=4)

        header_row = ttk.Frame(card, style="Card.TFrame")
        header_row.pack(fill="x", pady=(0, 6))

        title = ttk.Label(header_row, text="1. Select Radio SD Card / Target Drive", style="CardTitle.TLabel")
        title.pack(side="left")

        self.installed_ver_lbl = ttk.Label(header_row, text="Installed: Unknown", style="Card.TLabel", foreground="#888888")
        self.installed_ver_lbl.pack(side="right")

        drive_row = ttk.Frame(card, style="Card.TFrame")
        drive_row.pack(fill="x")

        self.drive_combo = ttk.Combobox(drive_row, textvariable=self.selected_drive, state="normal", width=35)
        self.drive_combo.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.drive_combo.bind("<<ComboboxSelected>>", self._on_drive_selected)
        self.drive_combo.bind("<Return>", self._on_drive_selected)
        self.drive_combo.bind("<FocusOut>", self._on_drive_selected)

        browse_btn = ttk.Button(drive_row, text="Browse...", command=self._browse_drive, width=10)
        browse_btn.pack(side="left", padx=(0, 4))

        refresh_btn = ttk.Button(drive_row, text="🔄", command=self.refresh_drives, width=3)
        refresh_btn.pack(side="left")

    def _build_release_card(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        card.pack(fill="x", pady=4)

        title = ttk.Label(card, text="2. Select Release Version & Language", style="CardTitle.TLabel")
        title.pack(anchor="w", pady=(0, 6))

        # Repository config row
        repo_row = ttk.Frame(card, style="Card.TFrame")
        repo_row.pack(fill="x", pady=(0, 4))

        lbl_repo = ttk.Label(repo_row, text="Repo:", style="Card.TLabel", width=10)
        lbl_repo.pack(side="left")

        self.repo_entry = ttk.Entry(repo_row, textvariable=self.selected_repo, font=("Segoe UI", 9))
        self.repo_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.repo_entry.bind("<Return>", lambda e: self.fetch_releases_async())

        # Version selection row
        rel_row = ttk.Frame(card, style="Card.TFrame")
        rel_row.pack(fill="x", pady=(0, 4))

        lbl_rel = ttk.Label(rel_row, text="Version:", style="Card.TLabel", width=10)
        lbl_rel.pack(side="left")

        self.release_combo = ttk.Combobox(rel_row, textvariable=self.selected_release_tag, state="readonly")
        self.release_combo.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.release_combo.bind("<<ComboboxSelected>>", self._on_release_selected)

        ref_rel_btn = ttk.Button(rel_row, text="🔄", command=self.fetch_releases_async, width=3)
        ref_rel_btn.pack(side="left")

        lang_row = ttk.Frame(card, style="Card.TFrame")
        lang_row.pack(fill="x", pady=(0, 4))

        lbl_lang = ttk.Label(lang_row, text="Language:", style="Card.TLabel", width=10)
        lbl_lang.pack(side="left")

        self.lang_combo = ttk.Combobox(lang_row, textvariable=self.selected_language, state="readonly", width=15)
        self.lang_combo["values"] = self._get_fallback_languages()
        self.lang_combo.pack(side="left", padx=(0, 10))

        prerelease_chk = ttk.Checkbutton(
            lang_row, 
            text="Include Pre-Releases", 
            variable=self.include_prereleases,
            command=self._update_release_list
        )
        prerelease_chk.pack(side="left", padx=(10, 0))

        # Local ZIP alternative
        local_row = ttk.Frame(card, style="Card.TFrame")
        local_row.pack(fill="x", pady=(2, 0))

        self.local_chk = ttk.Checkbutton(
            local_row,
            text="Install from Local ZIP File instead of GitHub",
            variable=self.is_local_mode,
            command=self._on_toggle_local_mode
        )
        self.local_chk.pack(side="left")

        self.local_browse_btn = ttk.Button(local_row, text="Select ZIP...", command=self._browse_local_zip, state="disabled")
        self.local_browse_btn.pack(side="left", padx=(10, 0))

        self.local_file_lbl = ttk.Label(card, textvariable=self.local_zip_path, style="Card.TLabel", foreground="#888888", font=("Segoe UI", 8))
        self.local_file_lbl.pack(anchor="w", pady=(2, 0))

    def _build_actions_card(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        card.pack(fill="x", pady=4)

        btn_row = ttk.Frame(card, style="Card.TFrame")
        btn_row.pack(fill="x")

        self.install_btn = ttk.Button(
            btn_row, 
            text="Install / Update RFSuite", 
            style="Accent.TButton",
            command=self.start_install_async
        )
        self.install_btn.pack(fill="x")

        self.progress_bar = ttk.Progressbar(card, style="Horizontal.TProgressbar", mode="indeterminate")
        self.progress_bar.pack(fill="x", pady=(6, 0))

    def _build_log_card(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=10)
        card.pack(fill="both", expand=True, pady=(4, 0))

        status_row = ttk.Frame(card, style="Card.TFrame")
        status_row.pack(fill="x", pady=(0, 4))

        self.status_lbl = ttk.Label(status_row, text="Ready", style="Card.TLabel", font=("Segoe UI", 9, "bold"))
        self.status_lbl.pack(side="left")

        self.log_text = tk.Text(
            card, 
            bg="#18181c", 
            fg="#cccccc", 
            insertbackground="#ffffff",
            relief="flat", 
            height=5, 
            font=("Consolas", 8),
            wrap="word"
        )
        self.log_text.pack(fill="both", expand=True)

        scrollbar = ttk.Scrollbar(self.log_text, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")

    def log(self, message: str):
        def _append():
            self.log_text.insert("end", message + "\n")
            self.log_text.see("end")
        self.root.after(0, _append)

    def set_status(self, text: str, is_error: bool = False):
        def _set():
            self.status_lbl.configure(text=text, foreground="#ff5555" if is_error else "#ffffff")
        self.root.after(0, _set)

    def _on_toggle_local_mode(self):
        if self.is_local_mode.get():
            self.local_browse_btn.configure(state="normal")
            self.release_combo.configure(state="disabled")
        else:
            self.local_browse_btn.configure(state="disabled")
            self.release_combo.configure(state="readonly")

    def _browse_local_zip(self):
        filename = filedialog.askopenfilename(
            title="Select RFSuite Install ZIP",
            filetypes=[("Zip files", "*.zip"), ("All files", "*.*")]
        )
        if filename:
            self.local_zip_path.set(filename)
            self.log(f"Selected local ZIP: {filename}")

    def refresh_drives(self):
        """Scan for drives off the UI thread; a slow or hanging drive cannot freeze the window."""
        self._drive_scan_id = getattr(self, "_drive_scan_id", 0) + 1
        scan_id = self._drive_scan_id
        if not hasattr(self, "_drive_writes"):
            # Counts every change of the drive field, so a pick during the scan is seen even when
            # the user ends up on the drive that was selected when the scan started.
            self._drive_writes = 0
            self.selected_drive.trace_add("write", lambda *_: setattr(self, "_drive_writes", self._drive_writes + 1))
        chosen_before = self._drive_writes
        self._writes_at_scan_start = chosen_before
        self.log("Scanning for EdgeTX radio drives...")

        def _scan():
            candidates = []
            try:
                candidates = RadioDetector.get_candidate_drives()
            except Exception as exc:
                self.log(f"Drive scan failed: {exc}")
            finally:
                try:
                    self.root.after(0, lambda: self._apply_drive_scan(scan_id, chosen_before, candidates))
                except (RuntimeError, tk.TclError):
                    pass  # the window was closed while the scan ran

        threading.Thread(target=_scan, daemon=True).start()

    def _apply_drive_scan(self, scan_id: int, chosen_before: int, candidates):
        if scan_id != self._drive_scan_id:
            return  # a newer scan was started; its result follows
        radios = sum(1 for c in candidates if c[3])
        self.log(f"Drive scan done: {len(candidates)} drive(s), {radios} detected as a radio.")
        options = []
        best_path = None

        # Check local simulator directory as candidate as well
        script_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.abspath(os.path.join(script_dir, "..", "..", ".."))
        sim_dir = os.path.join(repo_root, "simulator")
        if os.path.isdir(sim_dir):
            options.append(sim_dir)

        for path, label, score, is_radio in candidates:
            if path not in options:
                options.append(path)
            if is_radio and best_path is None:
                best_path = path

        self.drive_combo["values"] = options
        if self._drive_writes != chosen_before:
            return  # the user picked a drive while the scan ran; keep it
        if best_path:
            self.selected_drive.set(best_path)
            self.log(f"Auto-detected Radio SD Card at: {best_path}")
            self._check_installed_version(best_path)
        elif os.path.isdir(sim_dir):
            self.selected_drive.set(sim_dir)
            self._check_installed_version(sim_dir)
        else:
            # Never preselect an unrecognised drive: the user must pick one.
            if options:
                self.log("No radio SD card detected. Select the target drive manually.")
            self.selected_drive.set("")
            self.installed_ver_lbl.configure(text="Installed: No drive selected")

    def _browse_drive(self):
        directory = filedialog.askdirectory(title="Select Radio SD Card or Simulator Root Folder")
        if directory:
            self.selected_drive.set(directory)
            self._on_drive_selected(None)

    def _on_drive_selected(self, _event):
        path = self.selected_drive.get().strip()
        if path:
            self._check_installed_version(path)

    def _check_installed_version(self, root_path: str):
        if not root_path or not os.path.exists(root_path):
            self.installed_ver_lbl.configure(text="Installed: Invalid path", foreground="#aaaaaa")
            return

        in_use, other = code_folders_by_use(root_path)
        candidates = [
            os.path.join(root_path, *in_use, "lib", "version.lua"),
            os.path.join(root_path, *other, "lib", "version.lua"),
            os.path.join(root_path, "SCRIPTS", "TOOLS", "rfsuite", "lib", "version.lua"),
            os.path.join(root_path, "src", "rfsuite", "lib", "version.lua")
        ]

        for ver_file in candidates:
            if os.path.isfile(ver_file):
                try:
                    with open(ver_file, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                    m_maj = re.search(r"M\.MAJOR\s*=\s*(\d+)", content)
                    m_min = re.search(r"M\.MINOR\s*=\s*(\d+)", content)
                    m_pat = re.search(r"M\.PATCH\s*=\s*(\d+)", content)
                    if m_maj and m_min and m_pat:
                        ver_str = f"v{m_maj.group(1)}.{m_min.group(1)}.{m_pat.group(1)}"
                        self.installed_ver_lbl.configure(text=f"Installed: {ver_str}", foreground="#55ff55")
                        self.log(f"Detected installed version on target: {ver_str}")
                        return
                except Exception:
                    pass

        self.installed_ver_lbl.configure(text="Installed: None or Unknown", foreground="#aaaaaa")

    def _scan_local_dist_builds(self) -> List[Dict]:
        """Find locally compiled ZIP packages in dist/ to allow testing without GitHub release."""
        script_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.abspath(os.path.join(script_dir, "..", "..", ".."))
        dist_dir = os.path.join(repo_root, "dist")
        
        builds = []
        if os.path.isdir(dist_dir):
            for f in os.listdir(dist_dir):
                if f.endswith(".zip"):
                    full_p = os.path.join(dist_dir, f)
                    # Pattern: rfsuite-radio-install-v0.0.2_de.zip
                    m_lang = re.search(r"_([a-z]{2})\.zip$", f)
                    lang = m_lang.group(1) if m_lang else "de"
                    m_ver = re.search(r"v([0-9]+\.[0-9]+\.[0-9]+)", f)
                    ver = m_ver.group(1) if m_ver else "local"
                    builds.append({
                        "tag_name": f"Local: {f}",
                        "name": f"Local Build (v{ver} - {lang})",
                        "prerelease": False,
                        "is_local_dist": True,
                        "local_path": full_p,
                        "assets": [{
                            "name": f,
                            "browser_download_url": None,
                            "local_path": full_p
                        }]
                    })
        return builds

    def check_for_newer_updater_async(self):
        """Once per start, off the UI thread: note a newer updater release, say nothing otherwise."""
        if parse_release_version(APP_VERSION) is None:
            return  # a PR or commit build, or a snapshot not named as a version: nothing to compare

        def _check():
            latest = fetch_latest_updater_release()
            if latest and is_newer_updater_release(APP_VERSION, latest[0]):
                version = "{}.{}.{}".format(*parse_release_version(latest[0])[:3])
                try:
                    self.root.after(0, lambda: self._show_updater_note(version, latest[1]))
                except (RuntimeError, tk.TclError):
                    pass  # the window was closed while the request ran

        threading.Thread(target=_check, daemon=True).start()

    def _show_updater_note(self, version: str, page: str):
        self.updater_note_lbl.configure(text=f"Updater {version} is available (this is {APP_VERSION}). Click to open its download page.")
        self.updater_note_lbl.bind("<Button-1>", lambda e: webbrowser.open(page))
        self.updater_note_lbl.pack(anchor="w", pady=(4, 0))
        self.log(f"A newer updater is available: {version} ({page})")

    def fetch_releases_async(self):
        repo = self.selected_repo.get().strip() or DEFAULT_REPO
        self.set_status(f"Fetching branches & releases from GitHub ({repo})...")
        self.progress_bar.start(10)

        def _fetch():
            releases = []
            branches = []
            
            # 1. Fetch Branches from GitHub
            try:
                branches_url = f"https://api.github.com/repos/{repo}/branches"
                req_b = urllib.request.Request(branches_url, headers={"User-Agent": "RFSuite-EdgeTX-Updater"})
                with urllib.request.urlopen(req_b, timeout=8) as resp_b:
                    b_data = json.loads(resp_b.read().decode("utf-8"))
                    if isinstance(b_data, list):
                        for b in b_data:
                            b_name = b.get("name", "")
                            branches.append({
                                "tag_name": f"Branch: {b_name}",
                                "name": f"Branch: {b_name} (Latest Live Code)",
                                "prerelease": True,
                                "is_branch": True,
                                "branch_name": b_name,
                                "download_url": f"https://github.com/{repo}/archive/refs/heads/{b_name}.zip",
                                "assets": []
                            })
            except Exception as e:
                self.log(f"Notice: GitHub branches query for {repo}: {e}")

            # 2. Fetch Releases from GitHub
            try:
                rel_url = f"https://api.github.com/repos/{repo}/releases"
                req_r = urllib.request.Request(rel_url, headers={"User-Agent": "RFSuite-EdgeTX-Updater"})
                with urllib.request.urlopen(req_r, timeout=8) as resp_r:
                    r_data = json.loads(resp_r.read().decode("utf-8"))
                    if isinstance(r_data, list):
                        for r in r_data:
                            r["tag_name"] = f"Release: {r.get('tag_name', '')}"
                            r["is_branch"] = False
                            releases.append(r)
            except Exception as e:
                self.log(f"Notice: GitHub releases query for {repo}: {e}")

            # 3. Local dist ZIPs
            local_builds = self._scan_local_dist_builds()

            # Combine: Branches, Releases, Local builds (the list shows the branches last)
            self.releases_data = branches + releases + local_builds

            if not self.releases_data:
                self.log(f"No branches or releases found on GitHub repo '{repo}'.")
                self.root.after(0, lambda: self.set_status(f"No versions found for {repo}.", is_error=True))
            else:
                self.log(f"Loaded {len(branches)} branch(es), {len(releases)} release(s), {len(local_builds)} local package(s).")
                self.root.after(0, lambda: self.set_status(f"Ready ({len(self.releases_data)} options available)"))

            self.root.after(0, self._update_release_list)
            self.root.after(0, self.progress_bar.stop)

        threading.Thread(target=_fetch, daemon=True).start()

    def _update_release_list(self):
        show_prereleases = self.include_prereleases.get()
        filtered = []
        for r in self.releases_data:
            if r.get("is_branch"):
                if show_prereleases:
                    filtered.append(r)
            elif r.get("prerelease"):
                if show_prereleases:
                    filtered.append(r)
            else:
                filtered.append(r)

        # The first entry is what an install takes when nobody opens the list, so a published package
        # goes before any branch. A branch is built from its source; it comes first only when no
        # release or local package is listed at all. The releases API documents no order, so the
        # releases are sorted newest first by their publication time here.
        releases = [r for r in filtered if not r.get("is_branch") and not r.get("is_local_dist")]
        releases.sort(key=lambda r: r.get("published_at") or r.get("created_at") or "", reverse=True)
        local_builds = [r for r in filtered if r.get("is_local_dist")]
        branches = [r for r in filtered if r.get("is_branch")]
        filtered = releases + local_builds + branches

        filtered = [r for r in filtered if r.get("tag_name")]
        options = [r["tag_name"] for r in filtered]
        self.release_combo["values"] = options
        if options:
            # The default is the newest release that carries a ZIP the install can use, or a local
            # package. A release without one stays in the list. When nothing is installable the
            # first entry stays the default rather than a branch.
            default = next((i for i, r in enumerate(filtered)
                            if r.get("is_local_dist") or (not r.get("is_branch") and release_install_asset(r))), 0)
            self.release_combo.current(default)
            self._on_release_selected(None)
        else:
            self.selected_release_tag.set("")

    def _get_fallback_languages(self) -> List[str]:
        """Scans the local repository i18n directory if available, or returns default languages."""
        script_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.abspath(os.path.join(script_dir, "..", "..", ".."))
        i18n_dir = os.path.join(repo_root, "src", "rfsuite", "i18n")
        if os.path.isdir(i18n_dir):
            langs = [f[:-4].lower() for f in os.listdir(i18n_dir) if f.endswith(".lua") and f != "init.lua"]
            if langs:
                return sorted(list(set(langs)))
        return ["de", "en"]

    def _detect_languages_for_selection(self, rel: Optional[Dict]) -> List[str]:
        """Automatically detects available languages for the selected branch, release, or local build."""
        if not rel:
            return self._get_fallback_languages()

        # 1. From local dist build or release assets
        assets = rel.get("assets", [])
        if assets:
            languages_found = []
            for asset in assets:
                name = asset.get("name", "")
                m = re.search(r"[-_]([a-z]{2})\.zip$", name, re.IGNORECASE)
                if m:
                    languages_found.append(m.group(1).lower())
            if languages_found:
                return sorted(list(set(languages_found)))

        # 2. From GitHub branch: query GitHub contents API for src/rfsuite/i18n
        if rel.get("is_branch"):
            branch_name = rel.get("branch_name", "master")
            repo = self.selected_repo.get().strip() or DEFAULT_REPO
            try:
                contents_url = f"https://api.github.com/repos/{repo}/contents/src/rfsuite/i18n?ref={branch_name}"
                req = urllib.request.Request(contents_url, headers={"User-Agent": "RFSuite-EdgeTX-Updater"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    items = json.loads(resp.read().decode("utf-8"))
                    if isinstance(items, list):
                        langs = [
                            f["name"][:-4].lower() 
                            for f in items 
                            if f.get("name", "").endswith(".lua") and f.get("name") != "init.lua"
                        ]
                        if langs:
                            return sorted(list(set(langs)))
            except Exception as e:
                self.log(f"Notice: Detecting branch languages via API ({branch_name}): {e}")

        # 3. Fallback to local files in repo
        return self._get_fallback_languages()

    def _on_release_selected(self, _event):
        sel = self.selected_release_tag.get().strip()
        if not sel:
            return
        
        rel = next((r for r in self.releases_data if r.get("tag_name") == sel), None)
        available_langs = self._detect_languages_for_selection(rel)
        
        self.lang_combo["values"] = available_langs
        if self.selected_language.get() not in available_langs:
            if "de" in available_langs:
                self.selected_language.set("de")
            elif "en" in available_langs:
                self.selected_language.set("en")
            elif available_langs:
                self.selected_language.set(available_langs[0])

    def start_install_async(self):
        if self.install_phase:  # one install at a time, until its result has been shown
            return
        target_root = self.selected_drive.get().strip()
        if not target_root or not os.path.exists(target_root):
            messagebox.showerror("Error", "Please select a valid Radio SD Card target folder.")
            return

        # No write to the field since the scan started: its result, which always writes it, is still to
        # come and may name another drive. A drive picked in the meantime is a write, and stays.
        at_scan_start = getattr(self, "_writes_at_scan_start", None)
        if at_scan_start is not None and at_scan_start == self._drive_writes:
            messagebox.showinfo("Please wait", "The search for drives is still running and may select another drive. "
                                               "Wait until it is done, or pick the drive yourself.")
            return

        selected_lang = self.selected_language.get().strip() or "de"

        if self.is_local_mode.get():
            zip_path = self.local_zip_path.get().strip()
            if not zip_path or not os.path.isfile(zip_path):
                messagebox.showerror("Error", "Please choose an existing local ZIP file.")
                return
            download_url = None
            is_branch = False
        else:
            sel_tag = self.selected_release_tag.get().strip()
            if not sel_tag:
                messagebox.showerror("Error", "Please select a version or branch.")
                return

            rel = next((r for r in self.releases_data if r.get("tag_name") == sel_tag), None)
            if not rel:
                messagebox.showerror("Error", "Selected version was not found.")
                return

            if rel.get("is_branch"):
                download_url = rel.get("download_url")
                zip_path = None
                is_branch = True
            elif rel.get("is_local_dist"):
                zip_path = rel.get("local_path")
                download_url = None
                is_branch = False
            else:
                matched_asset = release_install_asset(rel, selected_lang)
                if not matched_asset:
                    messagebox.showerror("Error", f"No installation ZIP asset found in {sel_tag} for language '{selected_lang}'.")
                    return

                download_url = matched_asset.get("browser_download_url")
                zip_path = None
                is_branch = False

        self.install_btn.configure(state="disabled")
        self.progress_bar.start(10)
        self.set_status("Installation in progress...")
        self.install_phase = "preparing"  # already now, so closing before the worker starts also asks

        try:
            threading.Thread(
                target=self._run_installer_worker,
                args=(target_root, download_url, zip_path, is_branch, selected_lang),
                daemon=True
            ).start()
        except RuntimeError as e:  # no thread for the install: nothing was touched, say so and allow a retry
            message = f"{e}\n\n{CARD_UNCHANGED}"
            self.log(f"❌ Error during installation: {e}")
            self._install_finished(lambda: messagebox.showerror("Installation Failed", message))

    def _on_close(self):
        """Closes the window; while an install runs, only after the pilot confirms.

        While the question is open the worker cannot start to replace the suite, so the answer is
        given on what the card holds; a confirmed close stops the worker before that point. The
        worker is a daemon thread and may end with the window before its own cleanup, so the
        temporary download folder is removed here while the install has not yet reached the card's
        suite. A staging folder on the card is removed by the next install.
        """
        if self.close_question_open:  # a second close request while the question is open
            return
        self.close_question_open = True
        try:
            with self.install_gate:
                phase = self.install_phase
                if phase and not self._confirm_close_during_install(phase):
                    return
                self.install_closing = bool(phase)
        finally:
            self.close_question_open = False
        # Only while preparing: from "replacing" on the worker still needs the staged files, and
        # without them it would take the new suite's entries for ones the package does not carry.
        if phase == "preparing" and self.install_temp_dir:
            shutil.rmtree(self.install_temp_dir, ignore_errors=True)
        self.root.destroy()

    def _confirm_close_during_install(self, phase: str) -> bool:
        if phase == "replacing":
            text = ("The install is replacing the suite on the card right now. If you close the "
                    "window, the suite on the card may be left incomplete and may not start.")
        elif phase == "finishing":
            text = "The install is almost done. The new suite is already complete on the card."
        else:
            text = ("An install is running. If you close the window now, it stops and the suite "
                    "on the card stays as it was.")
        self.log(f"Close requested during the install ({phase}).")
        if not messagebox.askyesno("Install in progress", f"{text}\n\nClose anyway?",
                                   icon="warning", default="no"):
            self.log("Close cancelled; the install continues.")
            return False
        self.log("Closing during the install.")
        return True

    def _run_installer_worker(self, target_root: str, download_url: Optional[str], local_zip_path: Optional[str], is_branch: bool, language: str):
        import tempfile
        temp_dir = None
        card_lock = None
        staging = None
        stage_out_dir = None
        copying_to_card = False  # the full-card advice is for a failure of this copy only
        show_result = None
        # What a failure, or closing the window, means for the card (read by _on_close):
        # "preparing" leaves the installed suite as it was, "replacing" leaves it incomplete,
        # "finishing" has the new suite complete on the card.
        self.install_phase = "preparing"
        self.install_temp_dir = None

        try:
            # First: a second updater on this PC must not touch a card another one is installing onto.
            card_lock = acquire_card_lock(target_root, self.log)

            # Inside the try, so that a failure to create it reaches the pilot like any other.
            temp_dir = tempfile.mkdtemp(prefix="rfsuite_updater_")
            self.install_temp_dir = temp_dir

            # Step 1: Obtain ZIP
            if download_url:
                zip_dest = os.path.join(temp_dir, "package.zip")
                self.log(f"Downloading from: {download_url}...")
                self.set_status("Downloading package from GitHub...")
                req = urllib.request.Request(download_url, headers={"User-Agent": "RFSuite-EdgeTX-Updater"})
                with urllib.request.urlopen(req, timeout=30) as resp, open(zip_dest, "wb") as f_out:
                    shutil.copyfileobj(resp, f_out)
                self.log("Download complete.")
            else:
                zip_dest = local_zip_path
                self.log(f"Using local package: {zip_dest}")

            # Step 2: Unzip to staging
            extract_dir = os.path.join(temp_dir, "extracted")
            os.makedirs(extract_dir, exist_ok=True)
            self.set_status("Extracting archive...")
            self.log("Extracting package contents...")

            with zipfile.ZipFile(zip_dest, "r") as zf:
                zf.extractall(extract_dir)

            # Step 3: Determine if this is a pre-packaged ZIP (SCRIPTS/WIDGETS) or Source Repo (src/)
            # Find the root folder inside extract_dir
            candidate_roots = [extract_dir]
            for d in os.listdir(extract_dir):
                full_d = os.path.join(extract_dir, d)
                if os.path.isdir(full_d):
                    candidate_roots.append(full_d)

            src_repo_root = None
            packaged_root = None

            for cr in candidate_roots:
                if os.path.exists(os.path.join(cr, "src", "main.lua")) or os.path.exists(os.path.join(cr, "src", "rfsuite")):
                    src_repo_root = cr
                    break
                elif os.path.exists(os.path.join(cr, "SCRIPTS", "TOOLS")):
                    packaged_root = cr
                    break

            stage_out_dir = os.path.join(temp_dir, "stage_out")
            os.makedirs(stage_out_dir, exist_ok=True)

            if src_repo_root:
                # It's a source code archive (e.g. from GitHub branch) -> package and inline translations on the fly
                self.log(f"Building radio package on-the-fly for language '{language}'...")
                self.set_status(f"Compiling & inlining translations ({language})...")
                self._package_source_tree(src_repo_root, stage_out_dir, language)
            elif packaged_root:
                stage_out_dir = packaged_root
            else:
                raise RuntimeError("Invalid package structure: Neither 'src' source tree nor 'SCRIPTS' folder found.")

            self.set_status("Deploying files to radio SD card...")
            # First, so that a failure here stops the install before anything on the card is touched.
            drop_packaged_data(stage_out_dir, self.log)

            # Step 5: Copy the package onto the card beside the installed suite, which stays complete.
            self.log(f"Copying files to the card: {target_root}")
            mounted = stale_staging_on_another_device(target_root)
            if mounted is not None:  # refused before `staging` is set, so the cleanup leaves it alone
                raise ValueError(f"The folder '{mounted}', left by an earlier install, is on another drive or "
                                 "file system, mounted into the install folder. The installer would delete it. "
                                 "Unmount or remove it, then install again.")
            staging = os.path.join(target_root, CARD_STAGING_FOLDER)  # known before the copy, for the cleanup
            copying_to_card = True
            stage_on_card(stage_out_dir, target_root, self._merge_copy_tree, self.log)
            copying_to_card = False

            # Step 6: Replace the installed suite's code with the staged package. Renames only, so
            # the time the card holds an incomplete suite is short. Not while a close question is
            # open, and not at all once the pilot has closed the window.
            with self.install_gate:
                if self.install_closing:
                    raise InstallClosed()
                self.install_phase = "replacing"
            remove_previous_code(target_root, self.log)
            self.log("Moving the new files into place...")
            move_staged_into_place(staging, target_root)
            self.install_phase = "finishing"

            # Last, so that an install that fails earlier leaves the previous suite's scripts and widgets.
            remove_entries_not_in(target_root, stage_out_dir, self.log)

            self.log("✅ Installation completed successfully!")
            self.set_status("Installation complete! ✅")
            self.root.after(0, lambda: self._check_installed_version(target_root))
            show_result = lambda: messagebox.showinfo("Success", f"Rotorflight Lua EdgeTX Suite ({language}) was successfully installed!")

        except Exception as e:
            if self.install_closing:
                return  # the window is gone and has nothing to show; the cleanup below still runs
            # Bound now: Python deletes `e` when this block ends, before the dialog callback runs.
            message = str(e) or type(e).__name__
            self.log(f"❌ Error during installation: {message}")
            self.set_status(f"Installation failed: {message}", is_error=True)
            card_state = None if isinstance(e, (CardBusy, CardLockUnavailable)) else {
                "preparing": CARD_UNCHANGED, "replacing": CARD_INCOMPLETE,
                "finishing": CARD_NEW_COMPLETE}.get(self.install_phase)
            if card_state:
                self.log(card_state)
                message = f"{message}\n\n{card_state}"
            if copying_to_card and self.install_phase == "preparing" and is_disk_full(e):
                try:
                    message = f"{message}\n\n{card_space_message(stage_out_dir, target_root, self.log)}"
                except Exception as space_error:  # a help only: it must not hide the cause
                    self.log(f"Could not work out the space this package needs: {space_error}")
            show_result = lambda: messagebox.showerror("Installation Failed", message)
        finally:
            # A pulled card cannot be cleaned up; that must not replace the cause the pilot is shown.
            if staging:
                shutil.rmtree(staging, ignore_errors=True)
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            release_card_lock(card_lock)
            if not self.install_closing:  # a closed window has no Tk loop left to show anything
                self.root.after(0, lambda: self._install_finished(show_result))

    def _install_finished(self, show_result):
        """On the Tk thread: shows the install's result, and only then ends the install, so that
        closing the window still asks, and no other install starts, until the pilot has seen it."""
        self.progress_bar.stop()
        try:
            if show_result:
                show_result()
        finally:
            self.install_phase = None
            self.install_temp_dir = None
            self.install_btn.configure(state="normal")

    def _package_source_tree(self, repo_root: str, stage_out: str, lang: str):
        """Stages raw source code from a branch archive into EdgeTX structure with translation inlining."""
        src_root = os.path.join(repo_root, "src")
        src_core = os.path.join(src_root, "rfsuite")
        src_widgets = os.path.join(src_root, "widgets")
        src_functions = os.path.join(src_root, "functions")
        src_templates = os.path.join(src_root, "templates")
        src_user = os.path.join(src_root, "rfsuite.user")
        src_audio = os.path.join(src_core, "audio")

        missing = missing_sound_pack(src_core, src_audio, lang)
        if missing:
            announced = announced_languages(src_core)
            packs = sorted(d for d in os.listdir(src_audio)
                           if d in announced and sound_pack_has_files(src_audio, d))
            where = (f"announces in '{lang}'" if missing == lang
                     else f"announces in '{missing}' when installed in '{lang}'")
            raise RuntimeError(f"This branch {where} but has no '{missing}' sound pack, so its "
                               f"announcements would be silent. Install it in a language it has a sound pack "
                               f"for ({', '.join(packs) or 'none'}), or choose a release.")

        code_folder, data_folder = source_tree_layout(src_core)
        staging_tools = os.path.join(stage_out, "SCRIPTS", "TOOLS")
        staging_core = os.path.join(stage_out, *code_folder)
        staging_widgets = os.path.join(stage_out, "WIDGETS")
        staging_functions = os.path.join(stage_out, "SCRIPTS", "FUNCTIONS")
        staging_templates = os.path.join(stage_out, "TEMPLATES")
        staging_sounds = os.path.join(stage_out, "SOUNDS", "rf")
        staging_user = os.path.join(stage_out, *data_folder)

        os.makedirs(staging_tools, exist_ok=True)
        os.makedirs(staging_core, exist_ok=True)
        os.makedirs(staging_widgets, exist_ok=True)
        os.makedirs(staging_sounds, exist_ok=True)
        os.makedirs(staging_user, exist_ok=True)

        # Copy core files
        for item in os.listdir(src_core):
            if item in ["audio", "i18n"]:
                continue
            s = os.path.join(src_core, item)
            d = os.path.join(staging_core, item)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy2(s, d)

        # Copy init.lua
        os.makedirs(os.path.join(staging_core, "i18n"), exist_ok=True)
        init_src = os.path.join(src_core, "i18n", "init.lua")
        if os.path.isfile(init_src):
            shutil.copy2(init_src, os.path.join(staging_core, "i18n", "init.lua"))

        # Copy tool entrypoint
        shutil.copy2(os.path.join(src_root, "main.lua"), os.path.join(staging_tools, "rfsuite.lua"))

        # Copy widgets. EdgeTX discovers one widget per directory under /WIDGETS, so every directory
        # under src/widgets is staged under its own name (the dashboard and its service widget).
        if os.path.isdir(src_widgets):
            for widget_dir in sorted(os.listdir(src_widgets)):
                s = os.path.join(src_widgets, widget_dir)
                if os.path.isdir(s):
                    self.log(f"Staging widget {widget_dir}...")
                    shutil.copytree(s, os.path.join(staging_widgets, widget_dir), dirs_exist_ok=True)

        # Copy special-function scripts. EdgeTX offers every lua file directly under
        # /SCRIPTS/FUNCTIONS to a "Play Script" special function, so the folder is flat.
        if os.path.isdir(src_functions):
            os.makedirs(staging_functions, exist_ok=True)
            for name in sorted(os.listdir(src_functions)):
                s = os.path.join(src_functions, name)
                if os.path.isfile(s) and name.endswith(".lua"):
                    self.log(f"Staging function script {name}...")
                    shutil.copy2(s, os.path.join(staging_functions, name))

        # Copy model templates. EdgeTX lists each directory under /TEMPLATES as a category in its
        # "New model" dialog.
        if os.path.isdir(src_templates):
            self.log("Staging model templates...")
            shutil.copytree(src_templates, staging_templates, dirs_exist_ok=True)

        # Copy user default config
        if os.path.isdir(src_user):
            shutil.copytree(src_user, staging_user, dirs_exist_ok=True)

        # Copy sounds
        if os.path.isdir(src_audio):
            pack_langs = sound_packs_to_stage(src_core, src_audio, lang)
            if not os.path.isfile(os.path.join(src_core, "i18n", f"{lang}.lua")):
                # Without the chosen translation nothing is baked below, so the suite runs as it does
                # from source, with no package language to fall back to: it gets both packs.
                pack_langs = ["en", "de"]
            self.log(f"Staging sound pack(s): {', '.join(pack_langs)}")
            for pack_lang in pack_langs:
                p_src = sound_pack_source(src_audio, pack_lang)
                if os.path.isdir(p_src):
                    for sub in SOUND_CATEGORIES:
                        s_sub = os.path.join(p_src, sub)
                        if os.path.isdir(s_sub):
                            shutil.copytree(s_sub, os.path.join(staging_sounds, pack_lang, sub), dirs_exist_ok=True)

            for wav in ["beep.wav", "multibeep.wav", "warn.wav", "alarm.wav"]:
                w_p = os.path.join(src_audio, wav)
                if os.path.isfile(w_p):
                    shutil.copy2(w_p, staging_sounds)

        # Generate theme index
        self._generate_theme_index(staging_core, staging_user)

        # Precompile and resolve i18n in-process without spawning subprocesses
        lang_file = os.path.join(src_core, "i18n", f"{lang}.lua")
        fallback_file = os.path.join(src_core, "i18n", "en.lua")
        
        staging_scripts = os.path.join(stage_out, "SCRIPTS")
        # Without the chosen translation no tag is resolved below, so none is made either: the calls keep
        # their own English text on the radio.
        if os.path.isfile(lang_file):
            self.log(f"Precompiling i18n tags for {lang}...")
            self._precompile_i18n_dir(staging_scripts)
            self._precompile_i18n_dir(staging_widgets)

            self.log(f"Resolving translations with {lang}.lua...")
            self._resolve_i18n_dir(staging_scripts, lang_file, fallback_file if lang != "en" else None, lang)
            self._resolve_i18n_dir(staging_widgets, lang_file, fallback_file if lang != "en" else None, lang)
            # The templates carry ready tags only, in their lua and in the txt files EdgeTX shows
            # in the template picker, so they are resolved but not precompiled.
            if os.path.isdir(staging_templates):
                self._resolve_i18n_dir(staging_templates, lang_file, fallback_file if lang != "en" else None, lang,
                                       extensions=(".lua", ".txt"))

        identity = write_build_identity(stage_out, staging_core, read_suite_version(src_core))
        self.log(f"Build identity {identity}")

    def _precompile_i18n_dir(self, root_dir: str):
        """In-process i18n precompilation converting UI text macros to @i18n(...)@ tags."""
        for root, _, files in os.walk(root_dir):
            for file in files:
                if not file.endswith(".lua"):
                    continue
                file_path = os.path.join(root, file)
                try:
                    with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                        content = f.read()
                except Exception:
                    continue

                new_content = precompile_i18n(content, file)
                if new_content != content:
                    try:
                        with open(file_path, 'w', encoding='utf-8') as f:
                            f.write(new_content)
                    except Exception:
                        pass

    def _resolve_i18n_dir(self, root_dir: str, lang_lua_path: str, fallback_lua_path: Optional[str], lang_code: str,
                          extensions: Tuple[str, ...] = (".lua",)):
        """In-process resolution of @i18n(...)@ tags using the Lua language table, in files ending in `extensions`."""
        translations = self._load_lua_i18n_table(lang_lua_path)
        fallback = self._load_lua_i18n_table(fallback_lua_path) if fallback_lua_path and os.path.isfile(fallback_lua_path) else None

        tag_regex = re.compile(
            r'@i18n\(\s*([^)@,]+?)\s*(?:,\s*(upper|lower))?\s*\)'
            r'((?::[a-z_]+(?:\([^@]*?\))?)*)@',
            flags=re.IGNORECASE
        )

        def _coerce_atom(s: str):
            try:
                return int(s)
            except ValueError:
                try:
                    return float(s)
                except ValueError:
                    if s.lower() in ('true', 'false'):
                        return s.lower() == 'true'
                    return s

        def _parse_chain(chain: str):
            if not chain:
                return []
            out = []
            for seg in filter(None, chain.split(':')):
                m = re.match(r'([a-z_][a-z0-9_]*)\s*(?:\((.*)\))?$', seg, flags=re.IGNORECASE)
                if not m:
                    continue
                name, argstr = m.group(1).lower(), (m.group(2) or '').strip()
                args = []
                if argstr:
                    import shlex
                    parts = []
                    current = ''
                    depth = 0
                    for ch in argstr:
                        if ch == '(':
                            depth += 1
                            current += ch
                        elif ch == ')':
                            depth = max(0, depth - 1)
                            current += ch
                        elif ch == ',' and depth == 0:
                            parts.append(current.strip())
                            current = ''
                        else:
                            current += ch
                    if current.strip():
                        parts.append(current.strip())
                    for p in parts:
                        parsed = shlex.split(p) if p else []
                        if len(parsed) == 1:
                            args.append(_coerce_atom(parsed[0]))
                        elif len(parsed) == 0:
                            args.append('')
                        else:
                            args.append(_coerce_atom(' '.join(parsed)))
                out.append((name, args, {}))
            return out

        def _upperfirst(s: str) -> str:
            return s[:1].upper() + s[1:].lower() if s else s

        def _truncate(s: str, n: int, ellipsis: Optional[str] = None) -> str:
            if n < 0: 
                return s
            if len(s) <= n:
                return s
            if ellipsis:
                if n <= len(ellipsis):
                    return ellipsis[:n]
                return s[: n - len(ellipsis)] + ellipsis
            return s[:n]

        def _collapse_ws(s: str) -> str:
            return re.sub(r'\s+', ' ', s).strip()

        def _slice(s: str, start: int, end: Optional[int] = None) -> str:
            return s[start:end]

        def _ensure_char(c: str) -> str:
            return c[0] if isinstance(c, str) and c else ' '

        transforms = {
            'upper': lambda s: s.upper(),
            'lower': lambda s: s.lower(),
            'upperfirst': _upperfirst,
            'capitalize': lambda s: s[:1].upper() + s[1:],
            'title': lambda s: s.title(),
            'swapcase': lambda s: s.swapcase(),
            'trim': lambda s: s.strip(),
            'ltrim': lambda s: s.lstrip(),
            'rtrim': lambda s: s.rstrip(),
            'collapse_ws': _collapse_ws,
            'truncate': lambda s, n, ellipsis=None: _truncate(s, int(n), ellipsis),
            'slice': _slice,
            'padleft': lambda s, width, char=' ': s.rjust(int(width), _ensure_char(char)),
            'padright': lambda s, width, char=' ': s.ljust(int(width), _ensure_char(char)),
            'center': lambda s, width, char=' ': s.center(int(width), _ensure_char(char)),
            'replace': lambda s, old, new, count=None: s.replace(str(old), str(new), int(count) if count is not None else -1),
            'remove': lambda s, pattern: re.sub(str(pattern), '', s),
            'keep': lambda s, pattern: ' '.join(re.findall(str(pattern), s)),
            'strip_prefix': lambda s, p: s[len(p):] if s.startswith(str(p)) else s,
            'strip_suffix': lambda s, p: s[:-len(p)] if len(p) and s.endswith(str(p)) else s,
            'prefix': lambda s, p: str(p) + s,
            'suffix': lambda s, p: s + str(p),
            'escape_html': lambda s: html.escape(s, quote=True),
            'escape_json': lambda s: s.replace('\\', '\\\\').replace('"', r'\"'),
        }

        def _apply_pipeline(s: str, basic_mod: Optional[str], chain: str) -> str:
            if basic_mod:
                fn = transforms.get(basic_mod.lower())
                if fn:
                    s = fn(s)
            for name, args, _ in _parse_chain(chain):
                fn = transforms.get(name)
                if fn:
                    try:
                        s = fn(s, *args)
                    except Exception:
                        pass
            return s

        def _resolve_key(tree: dict, dotted: str):
            node = tree
            for part in dotted.split('.'):
                if not isinstance(node, dict) or part not in node:
                    return None
                node = node[part]
            if isinstance(node, dict):
                if 'translation' in node and isinstance(node['translation'], (str, int, float)):
                    return str(node['translation'])
                if 'english' in node and isinstance(node['english'], (str, int, float)):
                    return str(node['english'])
                return None
            if node is None:
                return None
            return str(node)

        def _get_esc_fallback(key: str) -> Optional[str]:
            parts = key.split('.')
            if len(parts) < 6:
                return None
            param = parts[5]
            lookup = {
                "beacondelay": "Beacon Delay",
                "beaconstrength": "Beacon Strength",
                "beepstrength": "Beep Strength",
                "brakeonstop": "Brake On Stop",
                "demagcompensation": "Demag Compensation",
                "motordirection": "Motor Direction",
                "motortiming": "Motor Timing",
                "temperatureprotection": "Temperature Protection",
                "ppmcenterthrottle": "PPM Center Throttle",
                "ppmmaxthrottle": "PPM Max Throttle",
                "ppmminthrottle": "PPM Min Throttle",
                "startuppower": "Startup Power",
                "waitingforesc": "Waiting for ESC...",
                "brakingmode": "Braking Mode",
                "brakingstrength": "Braking Strength",
                "dithering": "Dithering",
                "forceedtarm": "Force DShot Arm",
                "ledcontrol": "LED Control",
                "lowrpmpowerprotection": "Low RPM Power Protection",
                "maxstartuppower": "Max Startup Power",
                "minstartuppower": "Min Startup Power",
                "powerrating": "Power Rating",
                "pwmfrequency": "PWM Frequency",
                "rampuppower": "Rampup Power",
                "rampupstartpower": "Rampup Start Power",
                "startupbeep": "Startup Beep",
                "threshold48to24": "Threshold 48 to 24",
                "threshold96to48": "Threshold 96 to 48",
                "extra_msg_save": "Save successful"
            }
            if param in lookup:
                return lookup[param]
            if '_' in param:
                return ' '.join(w.capitalize() for w in param.split('_'))
            return param.capitalize()

        esc_fallbacks = {
            "app.modules.esc_tools.mfg.blheli_s.name": "BLHeli_S",
            "app.modules.esc_tools.mfg.bluejay.name": "Bluejay",
            "app.modules.esc_tools.mfg.flrtr.name": "Flyrotor",
            "app.modules.esc_tools.mfg.hw5.name": "Hobbywing",
            "app.modules.esc_tools.mfg.omp.name": "OMP",
            "app.modules.esc_tools.mfg.scorp.name": "Scorpion",
            "app.modules.esc_tools.mfg.xdfly.name": "XDFly",
            "app.modules.esc_tools.mfg.yge.name": "YGE",
            "app.modules.esc_tools.mfg.ztw.name": "ZTW",
            "app.modules.esc_tools.mfg.blheli_s.waitingforesc": "Waiting for ESC...",
            "app.modules.esc_tools.mfg.bluejay.waitingforesc": "Waiting for ESC...",
            "app.modules.esc_tools.mfg.blheli_s.basic": "Basic",
            "app.modules.esc_tools.mfg.blheli_s.advanced": "Advanced",
            "app.modules.esc_tools.mfg.blheli_s.input": "Input",
            "app.modules.esc_tools.mfg.bluejay.beacon": "Beacon",
            "app.modules.esc_tools.mfg.bluejay.brake": "Brake",
            "app.modules.esc_tools.mfg.bluejay.general": "General",
            "app.modules.esc_tools.mfg.bluejay.other": "Other",
            "app.modules.esc_tools.mfg.flrtr.advanced": "Advanced",
            "app.modules.esc_tools.mfg.flrtr.basic": "Basic",
            "app.modules.esc_tools.mfg.flrtr.governor": "Governor",
            "app.modules.esc_tools.mfg.flrtr.other": "Other",
            "app.modules.esc_tools.mfg.hw5.advanced": "Advanced",
            "app.modules.esc_tools.mfg.hw5.basic": "Basic",
            "app.modules.esc_tools.mfg.hw5.rotation": "Rotation",
            "app.modules.esc_tools.mfg.omp.advanced": "Advanced",
            "app.modules.esc_tools.mfg.omp.basic": "Basic",
            "app.modules.esc_tools.mfg.omp.governor": "Governor",
            "app.modules.esc_tools.mfg.scorp.advanced": "Advanced",
            "app.modules.esc_tools.mfg.scorp.basic": "Basic",
            "app.modules.esc_tools.mfg.scorp.limits": "Limits",
            "app.modules.esc_tools.mfg.xdfly.advanced": "Advanced",
            "app.modules.esc_tools.mfg.xdfly.basic": "Basic",
            "app.modules.esc_tools.mfg.xdfly.governor": "Governor",
            "app.modules.esc_tools.mfg.yge.advanced": "Advanced",
            "app.modules.esc_tools.mfg.yge.basic": "Basic",
            "app.modules.esc_tools.mfg.yge.other": "Other",
            "app.modules.esc_tools.mfg.ztw.advanced": "Advanced",
            "app.modules.esc_tools.mfg.ztw.basic": "Basic",
            "app.modules.esc_tools.mfg.ztw.governor": "Governor",
            "api.ESC_PARAMETERS_HW5.tbl_disabled": "Disabled",
            "api.ESC_PARAMETERS_HW5.tbl_autocalculate": "Auto-Calculate",
            "api.ESC_PARAMETERS_HW5.tbl_normal": "Normal",
            "api.ESC_PARAMETERS_HW5.tbl_reverse": "Reverse",
            "api.ESC_PARAMETERS_HW5.tbl_cw": "CW",
            "api.ESC_PARAMETERS_HW5.tbl_ccw": "CCW",
            "api.ESC_PARAMETERS_HW5.tbl_proportional": "Proportional",
        }

        def _sub_tag(m):
            key = m.group(1).strip()
            basic_mod = m.group(2)
            chain = m.group(3) or ''

            inline_fallback = None
            if '|' in key:
                key, inline_fallback = key.split('|', 1)
                inline_fallback = (inline_fallback
                                   .replace('__PIPE__', '|')
                                   .replace('__RPAREN__', ')')
                                   .replace('__LPAREN__', '(')
                                   .replace('__COMMA__', ',')
                                   .replace('__AT__', '@'))

            # Aliases
            if key.startswith("app.pages.setup_controls."):
                key = "app.modules.controls." + key[len("app.pages.setup_controls."):]
            elif key == "app.modules.esc_tools.name":
                key = "app.modules.esc_motors.esc_tools"
            elif key == "widgets.governor.THR-OFF":
                key = "widgets.governor.THROFF"

            resolved = _resolve_key(translations, key) if translations else None
            if resolved is None and fallback:
                resolved = _resolve_key(fallback, key)

            if resolved is None:
                esc_fb = _get_esc_fallback(key)
                if esc_fb is not None:
                    resolved = esc_fb
                elif key in esc_fallbacks:
                    resolved = esc_fallbacks[key]
                elif inline_fallback is not None:
                    resolved = inline_fallback
                else:
                    return m.group(0)

            # Apply transform pipeline
            resolved = _apply_pipeline(str(resolved), basic_mod, chain)

            # Sanitize for Lua string insertion
            resolved = resolved.replace("\r\n", "\n").replace("\r", "\n")
            resolved = resolved.replace("\n", r"\n")
            resolved = resolved.replace('"', r'\"')
            return resolved

        for root, _, files in os.walk(root_dir):
            for file in files:
                if not file.endswith(extensions):
                    continue
                fpath = os.path.join(root, file)
                try:
                    with open(fpath, 'r', encoding='utf-8', errors='replace') as f:
                        text = f.read()
                except Exception:
                    continue

                new_text, count = tag_regex.subn(_sub_tag, text)
                if "@i18n_language@" in new_text:
                    new_text = new_text.replace("@i18n_language@", lang_code)
                    count += 1

                if count > 0:
                    try:
                        with open(fpath, 'w', encoding='utf-8') as f:
                            f.write(new_text)
                    except Exception:
                        pass

    def _load_lua_i18n_table(self, path_str: str) -> dict:
        """Parses a Lua return { ... } dictionary into Python dict.

        Raises RuntimeError when the file cannot be parsed or holds no table,
        so a broken language file stops the build instead of silently leaving
        every @i18n(...)@ tag unresolved.
        """
        if not path_str or not os.path.isfile(path_str):
            return {}
        try:
            import codecs
            with open(path_str, 'r', encoding='utf-8', errors='replace') as f:
                lines = f.readlines()

            json_str = ""
            for line in lines:
                line = _strip_lua_comment(line)
                stripped = line.strip()
                if not stripped:
                    continue
                    
                if stripped == "return {":
                    json_str += "{\n"
                    continue
                    
                m = re.match(r'^(?:\[\s*["\']([a-zA-Z0-9_]+)["\']\s*\]|([a-zA-Z0-9_]+))\s*=\s*\{\s*$', stripped)
                if m:
                    key = m.group(1) or m.group(2)
                    json_str += f'"{key}": {{\n'
                    continue
                    
                m = re.match(r'^(?:\[\s*["\']([a-zA-Z0-9_]+)["\']\s*\]|([a-zA-Z0-9_]+))\s*=\s*(.*?),?$', stripped)
                if m:
                    key = m.group(1) or m.group(2)
                    val = m.group(3).strip()
                    
                    # If val is a table on a single line, e.g. { name = "Flight Tuning" }
                    if val.startswith('{') and val.endswith('}'):
                        val_content = val[1:-1].strip()
                        int_m = re.match(r'^(?:\[\s*["\']([a-zA-Z0-9_]+)["\']\s*\]|([a-zA-Z0-9_]+))\s*=\s*["\'](.*?)["\']$', val_content)
                        if int_m:
                            int_key = int_m.group(1) or int_m.group(2)
                            val = f'{{"{int_key}": "{int_m.group(3)}"}}'
                    elif (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                        inner = val[1:-1]
                        raw_bytes = inner.encode('utf-8', errors='replace')
                        try:
                            decoded_bytes, _ = codecs.escape_decode(raw_bytes)
                            val_str = decoded_bytes.decode('utf-8', errors='replace')
                        except Exception:
                            val_str = inner
                        val = json.dumps(val_str, ensure_ascii=False)
                        
                    json_str += f'"{key}": {val},\n'
                    continue
                    
                if stripped == "}" or stripped == "}," or stripped == "};":
                    json_str += "},\n"
                    continue
                    
                json_str += line

            json_str = re.sub(r',\s*([\]}])', r'\1', json_str)
            json_str = re.sub(r',\s*$', '', json_str)

            table = json.loads(json_str)
            if not isinstance(table, dict) or not table:
                raise ValueError("no translation table found")
            return table
        except Exception as e:
            raise RuntimeError(f"Cannot read language file {path_str}: {e}") from e

    def _generate_theme_index(self, target_core_dir: str, target_user_dir: str):
        entries = []
        sys_themes = os.path.join(target_core_dir, "widgets", "dashboard", "themes")
        if os.path.isdir(sys_themes):
            for d in os.listdir(sys_themes):
                init_f = os.path.join(sys_themes, d, "init.lua")
                if os.path.isfile(init_f):
                    with open(init_f, "r", encoding="utf-8", errors="ignore") as f:
                        c = f.read()
                    name_m = re.search(r'name\s*=\s*"([^"]+)"', c)
                    config_m = re.search(r'configure\s*=\s*"([^"]+)"', c)
                    stand_m = re.search(r"standalone\s*=\s*(true|false)", c)
                    if name_m:
                        entries.append({
                            "name": name_m.group(1),
                            "source": "system",
                            "folder": d,
                            "configure": config_m.group(1) if config_m else None,
                            "standalone": stand_m.group(1) == "true" if stand_m else False
                        })

        out_file = os.path.join(target_core_dir, "app", "pages", "settings", "dashboard", "theme_index.lua")
        os.makedirs(os.path.dirname(out_file), exist_ok=True)
        lines = ["return {"]
        for e in entries:
            safe_name = e["name"].replace("\\", "\\\\").replace('"', '\\"')
            safe_folder = e["folder"].replace("\\", "\\\\").replace('"', '\\"')
            cfg_val = f'"{e["configure"]}"' if e["configure"] else "nil"
            stand_val = "true" if e["standalone"] else "false"
            lines.append(f'  {{ name = "{safe_name}", source = "{e["source"]}", folder = "{safe_folder}", configure = {cfg_val}, standalone = {stand_val} }},')
        lines.append("}\n")
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

    def _merge_copy_tree(self, src: str, dst: str):
        """Recursively copy src directory to dst, overwriting existing files."""
        os.makedirs(dst, exist_ok=True)
        for item in os.listdir(src):
            s = os.path.join(src, item)
            d = os.path.join(dst, item)
            if os.path.isdir(s):
                self._merge_copy_tree(s, d)
            else:
                shutil.copy2(s, d)


# Opened by --check-tls; any HTTP answer from it proves the certificate chain verified.
TLS_CHECK_URL = "https://api.github.com/"


def build_tls_context() -> Tuple[ssl.SSLContext, str]:
    """The context every HTTPS request uses: what OpenSSL finds by default plus the certifi bundle.

    A packaged build carries its own OpenSSL, which looks for certificates only where the build
    machine kept them -- on macOS inside a python.org framework a pilot's Mac does not have, on
    Linux in Debian's /usr/lib/ssl. Without a bundle of its own every request then fails to
    verify. What OpenSSL finds by default stays loaded (on Windows the system's store, a bundle
    named by SSL_CERT_FILE), so nothing that verifies today stops verifying; the macOS Keychain
    is not read. Returns the context and a line for the log.
    """
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
        source = "system certificates + certifi " + getattr(certifi, "__version__", "?")
    except ImportError:
        source = "system certificates only (certifi not installed)"
    except (OSError, ssl.SSLError) as exc:
        source = f"system certificates only (certifi bundle not loaded: {exc})"
    return ctx, f"TLS: {source}, {ctx.cert_store_stats().get('x509_ca', 0)} CA certificates loaded"


def install_tls_context() -> str:
    """Make urllib's urlopen use build_tls_context() for every HTTPS request; returns the log line."""
    ctx, note = build_tls_context()
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))
    return note


def check_tls(url: str = TLS_CHECK_URL, timeout: float = 15) -> int:
    """--check-tls: 0 when an HTTPS request to GitHub verifies, 1 when it does not."""
    print(install_tls_context())
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "RFSuite-EdgeTX-Updater"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
    except urllib.error.HTTPError as exc:
        status = exc.code  # rate limited or refused, but the certificate verified
    except (urllib.error.URLError, OSError) as exc:
        print(f"TLS check FAILED for {url}: {getattr(exc, 'reason', exc)}")
        return 1
    print(f"TLS check OK for {url}: HTTP {status}")
    return 0


def main():
    # For scripts and CI, from a source run or any build. The windowed Windows build has no console
    # of its own; it prints when its output is piped or redirected. Its version is also in the
    # window title and the file properties.
    if "--version" in sys.argv[1:]:
        print(APP_VERSION)
        return
    if "--check-tls" in sys.argv[1:]:
        sys.exit(check_tls())
    tls_note = install_tls_context()
    root = tk.Tk()
    app = RFSuiteUpdaterApp(root)
    app.log(tls_note)
    root.mainloop()


if __name__ == "__main__":
    main()
