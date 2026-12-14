"""An install that is cut short leaves the installed suite as it was, or tells the pilot it did not.

Run from the repository root: python -m unittest discover -s tests
"""

import errno
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
UPDATER_PATH = os.path.join(HERE, "..", "src", "updater.py")

_spec = importlib.util.spec_from_file_location("updater", UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)


def setUpModule():
    # Installs take a per-card lock; keep the lock files out of the system's temporary folder.
    global _LOCK_DIR
    _LOCK_DIR = tempfile.mkdtemp()
    updater.CARD_LOCK_DIR = _LOCK_DIR


def tearDownModule():
    shutil.rmtree(_LOCK_DIR, ignore_errors=True)


def write(root, rel, text):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def snapshot(root):
    """Every file under root with its text, by path relative to root."""
    found = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            with open(path, "r", encoding="utf-8") as f:
                found[os.path.relpath(path, root).replace(os.sep, "/")] = f.read()
    return found


class Dialogs:
    def __init__(self, answer=False):
        self.shown = []
        self.answer = answer

    def showerror(self, title, message):
        self.shown.append(("error", title, message))

    def showinfo(self, title, message):
        self.shown.append(("info", title, message))

    def askyesno(self, title, message, **_kwargs):
        self.shown.append(("ask", title, message))
        return self.answer


class FakeCardInstallTests(unittest.TestCase):
    INSTALLED = {
        "SCRIPTS/TOOLS/rfsuite.lua": "old entry",
        "SCRIPTS/RFSUITE/core/main.lua": "old core",
        "SCRIPTS/RFSUITE/core/lib/a.lua": "old a",
        "SCRIPTS/RFSUITE/core/lib/b.lua": "old b",
        "SCRIPTS/RFSUITE/user/preferences.lua": "pilot data",
        "WIDGETS/rfsuite/main.lua": "old widget",
        "SCRIPTS/FUNCTIONS/mine.lua": "foreign",
        "MODELS/model01.yml": "model",
    }
    PACKAGE = {
        "SCRIPTS/TOOLS/rfsuite.lua": "new entry",
        "SCRIPTS/RFSUITE/core/main.lua": "new core",
        "SCRIPTS/RFSUITE/core/lib/a.lua": "new a",
        "SCRIPTS/RFSUITE/core/lib/b.lua": "new b",
        "SCRIPTS/RFSUITE/core/lib/c.lua": "new c",
        "WIDGETS/rfsuite/main.lua": "new widget",
        "WIDGETS/rfsuitesvc/main.lua": "new service",
    }

    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.card = os.path.join(self.work, "card")
        for rel, text in self.INSTALLED.items():
            write(self.card, rel, text)
        self.package = os.path.join(self.work, "package.zip")
        with zipfile.ZipFile(self.package, "w") as zf:
            for rel, text in self.PACKAGE.items():
                zf.writestr(rel, text)
        self.dialogs = Dialogs()
        self.replace(updater, "messagebox", self.dialogs)

    def replace(self, owner, name, replacement):
        real = getattr(owner, name)
        setattr(owner, name, replacement)
        self.addCleanup(setattr, owner, name, real)

    def fail_after(self, owner, name, calls, error):
        """Lets `calls` calls of owner.name through, then raises `error` on every later one."""
        real = getattr(owner, name)
        count = {"n": 0}

        def wrapper(*args, **kwargs):
            count["n"] += 1
            if count["n"] > calls:
                raise error
            return real(*args, **kwargs)

        self.replace(owner, name, wrapper)

    def install(self, run_callbacks=True):
        self.logs = []
        queued = []
        self.queued = queued
        self.host = types.SimpleNamespace(
            install_gate=threading.Lock(),
            install_closing=False,
            close_question_open=False,
            log=self.logs.append,
            set_status=lambda _text, is_error=False: None,
            root=types.SimpleNamespace(after=lambda _ms, fn=None: queued.append(fn)),
            progress_bar=types.SimpleNamespace(stop=lambda: None),
            install_btn=types.SimpleNamespace(configure=lambda **_kw: None),
            _check_installed_version=lambda _root: None,
        )
        self.host._merge_copy_tree = types.MethodType(updater.RFSuiteUpdaterApp._merge_copy_tree, self.host)
        self.host._install_finished = types.MethodType(updater.RFSuiteUpdaterApp._install_finished, self.host)
        updater.RFSuiteUpdaterApp._run_installer_worker(self.host, self.card, None, self.package, False, "en")
        if run_callbacks:
            for callback in queued:
                callback()
        return snapshot(self.card)

    def error_dialog(self):
        errors = [d for d in self.dialogs.shown if d[0] == "error"]
        self.assertEqual(len(errors), 1, self.dialogs.shown)
        return errors[0][2]

    def test_a_complete_install_puts_the_package_on_the_card_and_leaves_no_staging_folder(self):
        files = self.install()
        expected = dict(self.PACKAGE)
        for rel in ("SCRIPTS/RFSUITE/user/preferences.lua", "SCRIPTS/FUNCTIONS/mine.lua", "MODELS/model01.yml"):
            expected[rel] = self.INSTALLED[rel]
        self.assertEqual(files, expected)
        self.assertFalse(os.path.lexists(os.path.join(self.card, updater.CARD_STAGING_FOLDER)))
        self.assertEqual([d[0] for d in self.dialogs.shown], ["info"])
        self.assertIsNone(self.host.install_phase)

    def test_a_card_that_fills_up_during_the_copy_keeps_the_installed_suite(self):
        self.fail_after(shutil, "copy2", 3, OSError(errno.ENOSPC, "No space left on device"))
        files = self.install()
        self.assertEqual(files, self.INSTALLED)
        self.assertFalse(os.path.lexists(os.path.join(self.card, updater.CARD_STAGING_FOLDER)))
        message = self.error_dialog()
        self.assertIn("No space left on device", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertIsNone(self.host.install_phase)

    def test_a_full_card_is_told_how_much_space_the_install_needs(self):
        # 7 files and 9 folders in the staged package, each one cluster: 16 clusters of 1 MiB.
        self.replace(updater, "card_cluster_size", lambda _path: 1024 * 1024)
        self.fail_after(shutil, "copy2", 3, OSError(errno.ENOSPC, "No space left on device"))
        self.install()
        message = self.error_dialog()
        self.assertIn("This install needs about 16 MB of free space on the card", message)
        self.assertLess(message.index(updater.CARD_UNCHANGED), message.index("needs about"))
        self.assertTrue(any("cluster size 1048576" in line for line in self.logs), self.logs)

    def test_an_unknown_cluster_size_is_assumed_to_be_an_sd_cards(self):
        self.replace(updater, "card_cluster_size", lambda _path: None)
        self.fail_after(shutil, "copy2", 3, OSError(errno.ENOSPC, "No space left on device"))
        self.install()
        self.assertIn("needs about 1 MB", self.error_dialog())  # 16 clusters of 32 KiB
        self.assertTrue(any("assumed 32768" in line for line in self.logs), self.logs)

    def test_a_space_figure_that_cannot_be_worked_out_leaves_the_cause(self):
        def refuse(*_args, **_kwargs):
            raise OSError(errno.EIO, "unreadable")

        calls = []

        def refuse(*_args, **_kwargs):
            calls.append(True)
            raise OSError(errno.EIO, "unreadable")

        self.replace(updater, "space_needed_on_card", refuse)
        self.fail_after(shutil, "copy2", 3, OSError(errno.ENOSPC, "No space left on device"))
        self.install()
        self.assertEqual(calls, [True])
        self.assertTrue(any("Could not work out the space" in line and "unreadable" in line
                            for line in self.logs), self.logs)
        message = self.error_dialog()
        self.assertIn("No space left on device", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertNotIn("needs about", message)

    def test_a_full_local_disk_before_the_card_copy_gets_no_card_advice(self):
        def full(*_args, **_kwargs):
            raise OSError(errno.ENOSPC, "No space left on device")

        # After the package is staged on the PC and before anything is copied to the card.
        self.replace(updater, "drop_packaged_data", full)
        files = self.install()
        message = self.error_dialog()
        self.assertIn("No space left on device", message)
        self.assertNotIn("needs about", message)
        self.assertEqual(files, self.INSTALLED)

    @unittest.skipUnless(os.name == "nt", "Windows error codes")
    def test_windows_handle_disk_full_also_gets_the_space_figure(self):
        self.replace(updater, "card_cluster_size", lambda _path: 1024 * 1024)
        self.fail_after(shutil, "copy2", 3, OSError(None, "The disk is full", None, 39))
        self.install()
        self.assertIn("needs about 16 MB", self.error_dialog())

    def test_a_card_pulled_during_the_copy_is_reported_with_its_own_cause(self):
        self.fail_after(shutil, "copy2", 2, OSError(errno.EIO, "Input/output error"))
        real_rmtree = shutil.rmtree

        def pulled_rmtree(path, ignore_errors=False, *args, **kwargs):
            if os.path.abspath(path).startswith(os.path.abspath(self.card)):
                if ignore_errors:
                    return  # the card is gone: nothing can be removed, and nothing is raised
                raise OSError(errno.ENOENT, "No such device")
            return real_rmtree(path, ignore_errors, *args, **kwargs)

        self.replace(shutil, "rmtree", pulled_rmtree)
        files = self.install()
        # What the pulled card kept in the staging folder is ignored; the installed suite must be whole.
        files = {rel: text for rel, text in files.items() if not rel.startswith(updater.CARD_STAGING_FOLDER + "/")}
        self.assertEqual(files, self.INSTALLED)
        message = self.error_dialog()
        self.assertTrue(message.startswith("[Errno 5] Input/output error"), message)
        self.assertNotIn("needs about", message)
        self.assertIn(updater.CARD_UNCHANGED, message)

    def test_a_failure_while_the_files_are_moved_into_place_says_the_suite_is_incomplete(self):
        self.fail_after(os, "replace", 1, OSError(errno.EIO, "Input/output error"))
        self.install()
        message = self.error_dialog()
        self.assertIn("Input/output error", message)
        self.assertIn(updater.CARD_INCOMPLETE, message)
        self.assertNotIn(updater.CARD_UNCHANGED, message)
        self.assertIn(updater.CARD_INCOMPLETE, self.logs)
        self.assertIsNone(self.host.install_phase)

    def test_a_card_lost_before_anything_was_removed_is_not_called_incomplete_for_certain(self):
        # The card goes away right after the install has started to replace the suite, before
        # anything was removed: the dialog must not state as a fact that the suite is incomplete.
        self.replace(updater, "remove_previous_code", lambda *_args, **_kwargs: None)

        def card_gone(*_args, **_kwargs):
            raise OSError(errno.EIO, "Input/output error")

        self.replace(updater, "move_staged_into_place", card_gone)
        files = self.install()
        message = self.error_dialog()
        self.assertIn(updater.CARD_INCOMPLETE, message)
        self.assertNotIn("is now incomplete", message)
        self.assertIn("may now be incomplete", message)
        self.assertEqual(files, self.INSTALLED)

    def test_a_failure_after_the_new_suite_is_in_place_says_so(self):
        def refuse(*_args, **_kwargs):
            raise PermissionError(errno.EACCES, "Permission denied")

        self.replace(updater, "remove_entries_not_in", refuse)
        files = self.install()
        message = self.error_dialog()
        self.assertIn(updater.CARD_NEW_COMPLETE, message)
        self.assertNotIn(updater.CARD_INCOMPLETE, message)
        self.assertEqual(files["SCRIPTS/RFSUITE/core/lib/c.lua"], "new c")

    def add_to_package(self, entries):
        with zipfile.ZipFile(self.package, "a") as zf:
            for rel, text in entries.items():
                zf.writestr(rel, text)

    def assert_refused_with_the_suite_unchanged(self):
        files = self.install()
        message = self.error_dialog()
        self.assertIn("at its top level that is the same, on this card, as '.rfsuite-install'", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertNotIn("needs about", message)
        self.assertEqual(files, self.INSTALLED)

    def test_a_package_with_a_top_level_file_of_the_staging_name_is_refused(self):
        self.add_to_package({updater.CARD_STAGING_FOLDER: "x"})
        self.assert_refused_with_the_suite_unchanged()

    def test_a_package_with_a_top_level_folder_of_the_staging_name_is_refused(self):
        # Without the check this folder was merged over the package's own files, and reported success.
        self.add_to_package({updater.CARD_STAGING_FOLDER + "/SCRIPTS/RFSUITE/core/main.lua": "planted"})
        self.assert_refused_with_the_suite_unchanged()

    def test_the_staging_name_in_another_case_is_refused_where_the_card_ignores_case(self):
        probe = os.path.join(self.work, "CaseProbe")
        os.makedirs(probe)
        if not os.path.exists(probe.lower()):
            self.skipTest("this file system tells the two names apart, so they do not collide")
        self.add_to_package({updater.CARD_STAGING_FOLDER.upper() + "/x.lua": "x"})
        self.assert_refused_with_the_suite_unchanged()

    def test_the_staging_name_deeper_in_the_package_is_installed(self):
        self.add_to_package({"SCRIPTS/" + updater.CARD_STAGING_FOLDER + "/x.lua": "deep"})
        files = self.install()
        self.assertEqual([d[0] for d in self.dialogs.shown], ["info"])
        self.assertEqual(files["SCRIPTS/" + updater.CARD_STAGING_FOLDER + "/x.lua"], "deep")

    def test_a_staging_folder_left_by_an_earlier_install_is_replaced(self):
        write(self.card, updater.CARD_STAGING_FOLDER + "/SCRIPTS/RFSUITE/core/stale.lua", "stale")
        files = self.install()
        self.assertNotIn("SCRIPTS/RFSUITE/core/stale.lua", files)
        self.assertEqual(files["SCRIPTS/RFSUITE/core/lib/c.lua"], "new c")
        self.assertFalse(os.path.lexists(os.path.join(self.card, updater.CARD_STAGING_FOLDER)))

    def test_a_staging_folder_that_cannot_be_removed_stops_before_the_card_changes(self):
        write(self.card, updater.CARD_STAGING_FOLDER + "/x.lua", "stale")
        real_rmtree = shutil.rmtree

        def refuse(path, ignore_errors=False, *args, **kwargs):
            if os.path.basename(path) == updater.CARD_STAGING_FOLDER:
                if ignore_errors:
                    return
                raise PermissionError(errno.EACCES, "Permission denied")
            return real_rmtree(path, ignore_errors, *args, **kwargs)

        self.replace(shutil, "rmtree", refuse)
        files = self.install()
        expected = dict(self.INSTALLED)
        expected[updater.CARD_STAGING_FOLDER + "/x.lua"] = "stale"
        self.assertEqual(files, expected)
        self.assertIn(updater.CARD_UNCHANGED, self.error_dialog())


    def test_a_failure_is_still_an_install_in_progress_until_the_pilot_has_seen_it(self):
        self.fail_after(os, "replace", 1, OSError(errno.EIO, "Input/output error"))
        self.install(run_callbacks=False)
        self.assertEqual(self.host.install_phase, "replacing")  # closing now still asks
        for callback in self.queued:
            callback()
        self.assertIn(updater.CARD_INCOMPLETE, self.error_dialog())
        self.assertIsNone(self.host.install_phase)

    def test_a_window_closed_while_the_files_are_copied_stops_before_the_suite_is_replaced(self):
        """The copy ends while the close question is open: the install waits at the gate, then stops."""
        copying = threading.Event()
        copied = threading.Event()
        real_copy = shutil.copy2

        def slow_copy(src, dst, *args, **kwargs):
            copying.set()
            copied.wait(5)
            return real_copy(src, dst, *args, **kwargs)

        class WatchedGate:
            """The install's gate, recording when the worker thread tries to take it."""

            def __init__(self):
                self.lock = threading.Lock()
                self.worker_waits = threading.Event()

            def __enter__(self):
                if threading.current_thread() is not threading.main_thread():
                    self.worker_waits.set()
                self.lock.acquire()
                return self

            def __exit__(self, *_exc):
                self.lock.release()

            def locked(self):
                return self.lock.locked()

        self.replace(shutil, "copy2", slow_copy)
        worker = threading.Thread(target=self.install, daemon=True)
        self.addCleanup(worker.join, 5)
        self.addCleanup(copied.set)
        worker.start()
        self.assertTrue(copying.wait(5))
        host = self.host
        gate = WatchedGate()
        host.install_gate = gate  # the worker is still copying and has not reached the gate
        host.root.destroy = lambda: None
        host._confirm_close_during_install = types.MethodType(
            updater.RFSuiteUpdaterApp._confirm_close_during_install, host)
        seen_while_asking = []

        def ask(*_args, **_kwargs):
            copied.set()  # the copy finishes while the question is open
            seen_while_asking.append(gate.worker_waits.wait(5))
            worker.join(0.2)
            seen_while_asking.append(worker.is_alive())
            seen_while_asking.append(host.install_phase)
            return True

        self.dialogs.askyesno = ask
        updater.RFSuiteUpdaterApp._on_close(host)
        worker.join(5)
        self.assertFalse(worker.is_alive())
        # The worker reached the gate during the question, was held there, and had not switched phase.
        self.assertEqual(seen_while_asking, [True, True, "preparing"])
        self.assertEqual(snapshot(self.card), self.INSTALLED)
        self.assertEqual(self.dialogs.shown, [])
        self.assertEqual(self.queued, [])  # nothing for a window that is gone
        self.assertFalse([line for line in self.logs if "Error during installation" in line], self.logs)
        self.assertFalse(os.path.lexists(os.path.join(self.card, updater.CARD_STAGING_FOLDER)))

    def test_the_install_button_stays_disabled_until_the_result_has_been_shown(self):
        self.fail_after(os, "replace", 1, OSError(errno.EIO, "Input/output error"))
        self.install(run_callbacks=False)
        button = []
        self.host.install_btn = types.SimpleNamespace(configure=lambda **kw: button.append(kw.get("state")))
        show = self.dialogs.showerror

        def showerror(title, message):
            show(title, message)
            button.append("dialog shown")

        self.dialogs.showerror = showerror
        for callback in self.queued:
            callback()
        self.assertEqual(button, ["dialog shown", "normal"])

    def test_no_second_install_starts_while_one_is_in_progress(self):
        host = types.SimpleNamespace(install_phase="replacing")  # anything else it touched would raise
        updater.RFSuiteUpdaterApp.start_install_async(host)
        self.assertEqual(host.install_phase, "replacing")


    def test_an_install_that_gets_no_thread_says_so_and_can_be_tried_again(self):
        class NoThread:
            def __init__(self, *_args, **_kwargs):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")

        self.replace(updater, "threading", types.SimpleNamespace(Thread=NoThread, Lock=threading.Lock))
        value = lambda v: types.SimpleNamespace(get=lambda: v)
        button = []
        host = types.SimpleNamespace(
            install_phase=None,
            selected_drive=value(self.card),
            selected_language=value("en"),
            is_local_mode=value(True),
            local_zip_path=value(self.package),
            install_btn=types.SimpleNamespace(configure=lambda **kw: button.append(kw.get("state"))),
            progress_bar=types.SimpleNamespace(start=lambda _ms: None, stop=lambda: None),
            set_status=lambda _text, is_error=False: None,
            log=lambda _message: None,
            _run_installer_worker=None,  # never started
        )
        host._install_finished = types.MethodType(updater.RFSuiteUpdaterApp._install_finished, host)
        updater.RFSuiteUpdaterApp.start_install_async(host)
        message = self.error_dialog()
        self.assertIn("can't start new thread", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertIsNone(host.install_phase)
        self.assertEqual(button, ["disabled", "normal"])
        self.assertEqual(snapshot(self.card), self.INSTALLED)


class MoveStagedIntoPlaceTests(unittest.TestCase):
    def test_moves_new_folders_whole_merges_existing_ones_and_replaces_files(self):
        with tempfile.TemporaryDirectory() as card:
            write(card, "WIDGETS/Mine/main.lua", "foreign")
            write(card, "SCRIPTS/TOOLS/rfsuite.lua", "old")
            staging = os.path.join(card, updater.CARD_STAGING_FOLDER)
            write(staging, "WIDGETS/rfsuite/main.lua", "new widget")
            write(staging, "SCRIPTS/TOOLS/rfsuite.lua", "new")
            updater.move_staged_into_place(staging, card)
            self.assertEqual(snapshot(card), {
                "WIDGETS/Mine/main.lua": "foreign",
                "WIDGETS/rfsuite/main.lua": "new widget",
                "SCRIPTS/TOOLS/rfsuite.lua": "new",
            })


class CardSpaceTests(unittest.TestCase):
    def test_every_file_and_folder_takes_whole_clusters(self):
        with tempfile.TemporaryDirectory() as stage:
            write(stage, "a.lua", "x")
            write(stage, "b.lua", "x" * 40000)
            self.assertEqual(updater.space_needed_on_card(stage, 32768), 32768 + 32768 + 2 * 32768)

    def test_a_folder_of_long_names_takes_the_clusters_its_entries_fill(self):
        with tempfile.TemporaryDirectory() as stage:
            names = [("n%03d" % i) + "x" * 116 for i in range(253)]  # 120 characters each
            for name in names:
                write(stage, name, "x")
            # FAT: 1 short + 10 long-name entries per file, plus "." and "..": 2785 entries of
            # 32 bytes fill 22 clusters of 4 KiB; each file takes one more.
            self.assertEqual(updater.space_needed_on_card(stage, 4096), 22 * 4096 + 253 * 4096)

    def test_a_name_is_counted_in_utf16_units(self):
        # 13 characters outside the basic plane are 26 UTF-16 units: FAT needs 1 + 2 entries.
        self.assertEqual(updater._directory_entries("\U0001F681" * 13), 4)  # exFAT: 2 + 2
        self.assertEqual(updater._directory_entries("a" * 13), 3)

    def test_an_unreadable_folder_raises_instead_of_counting_less(self):
        with tempfile.TemporaryDirectory() as stage:
            write(stage, "sub/a.lua", "x")
            real = os.scandir

            def refuse(path="."):
                if os.path.basename(str(path)) == "sub":
                    raise PermissionError(errno.EACCES, "Permission denied")
                return real(path)

            os.scandir = refuse
            try:
                with self.assertRaises(PermissionError):
                    updater.space_needed_on_card(stage, 4096)
            finally:
                os.scandir = real

    @unittest.skipUnless(os.name == "nt", "Windows volume lookup")
    def test_a_card_mounted_into_a_folder_answers_for_the_card(self):
        import ctypes
        kernel32 = ctypes.windll.kernel32
        asked = []
        # A card mounted into a folder of another drive; the doubles below never touch the disk.
        mount = os.path.join(tempfile.gettempdir(), "Cards", "Radio") + os.sep
        target = os.path.join(mount, "SCRIPTS")

        def volume_path(path, buffer, _length):
            asked.append(("volume", path))
            buffer.value = mount  # the card's own volume
            return 1

        def free_space(root, sectors, sector_size, _free, _total):
            asked.append(("space", root))
            sectors._obj.value, sector_size._obj.value = 64, 512  # 32 KiB clusters
            return 1

        for name, double in (("GetVolumePathNameW", volume_path), ("GetDiskFreeSpaceW", free_space)):
            real = getattr(kernel32, name)
            self.addCleanup(setattr, kernel32, name, real)
            setattr(kernel32, name, double)
        self.assertEqual(updater.card_cluster_size(target), 32768)
        self.assertEqual(asked, [("volume", target), ("space", mount)])

    def test_the_cluster_size_of_a_real_folder_is_read(self):
        with tempfile.TemporaryDirectory() as folder:
            size = updater.card_cluster_size(folder)
        self.assertIsInstance(size, int)
        self.assertGreaterEqual(size, 512)
        self.assertEqual(size & (size - 1), 0)  # a power of two


class TypeConflictTests(unittest.TestCase):
    """A package file where the card has a folder, or a package folder where the card has a file."""

    BASE_CARD = {
        "SCRIPTS/TOOLS/rfsuite.lua": "old entry",
        "SCRIPTS/RFSUITE/core/main.lua": "old core",
        "WIDGETS/rfsuite/main.lua": "old widget",
    }
    BASE_PACKAGE = {
        "SCRIPTS/TOOLS/rfsuite.lua": "new entry",
        "SCRIPTS/RFSUITE/core/main.lua": "new core",
    }

    def install(self, path, in_package, on_card, card_path=None, via_link=False):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        card = os.path.join(work, "card")
        for rel, text in self.BASE_CARD.items():
            write(card, rel, text)
        card_path = card_path or path
        if on_card == "file":
            write(card, card_path, "card file")
        elif on_card == "folder":
            write(card, card_path + "/inside.lua", "card folder")
        package = os.path.join(work, "package.zip")
        with zipfile.ZipFile(package, "w") as zf:
            for rel, text in self.BASE_PACKAGE.items():
                zf.writestr(rel, text)
            if in_package == "file":
                zf.writestr(path, "package file")
            elif in_package == "folder":
                zf.writestr(path + "/inside.lua", "package folder")
        before = snapshot(card)
        shown = []
        dialogs = types.SimpleNamespace(showerror=lambda _t, m: shown.append(("error", m)),
                                        showinfo=lambda _t, m: shown.append(("info", m)))
        real = updater.messagebox
        updater.messagebox = dialogs
        self.addCleanup(setattr, updater, "messagebox", real)
        queued = []
        host = types.SimpleNamespace(
            install_gate=threading.Lock(), install_closing=False, log=lambda _m: None,
            set_status=lambda _t, is_error=False: None,
            root=types.SimpleNamespace(after=lambda _ms, fn=None: queued.append(fn)),
            progress_bar=types.SimpleNamespace(stop=lambda: None),
            install_btn=types.SimpleNamespace(configure=lambda **_kw: None),
            _check_installed_version=lambda _root: None)
        host._merge_copy_tree = types.MethodType(updater.RFSuiteUpdaterApp._merge_copy_tree, host)
        host._install_finished = types.MethodType(updater.RFSuiteUpdaterApp._install_finished, host)
        target = card
        if via_link:  # the install folder chosen through a link to it
            target = os.path.join(work, "link")
            os.symlink(card, target, target_is_directory=True)
        updater.RFSuiteUpdaterApp._run_installer_worker(host, target, None, package, False, "en")
        for callback in queued:
            callback()
        self.assertEqual(len(shown), 1, shown)
        return shown[0], before, snapshot(card)

    def test_every_combination_installs_or_is_refused_with_the_suite_unchanged(self):
        outside, inside = "WIDGETS/w", "SCRIPTS/RFSUITE/core/x"
        refused = {(outside, "file", "folder"), (outside, "folder", "file")}
        for path in (outside, inside):
            for in_package in (None, "file", "folder"):
                for on_card in (None, "file", "folder"):
                    with self.subTest(path=path, in_package=in_package, on_card=on_card):
                        (kind, message), before, after = self.install(path, in_package, on_card)
                        self.assertNotIn(updater.CARD_INCOMPLETE, message)
                        if (path, in_package, on_card) in refused:
                            self.assertEqual(kind, "error", message)
                            self.assertIn(f"'{path}' where the card has a {on_card} of that name", message)
                            self.assertIn(updater.CARD_UNCHANGED, message)
                            self.assertEqual(after, before)
                        else:
                            self.assertEqual(kind, "info", message)
                            self.assertEqual(after["SCRIPTS/RFSUITE/core/main.lua"], "new core")
                            at_path = {rel: text for rel, text in after.items()
                                       if rel == path or rel.startswith(path + "/")}
                            self.assertEqual(at_path, self.expected_at(path, in_package, on_card, inside))

    def test_a_package_file_where_the_card_has_a_folder_the_install_removes_first(self):
        for path in ("SCRIPTS/TOOLS/rfsuite", "SCRIPTS/TOOLS/rfsuite-core"):
            with self.subTest(path=path):
                (kind, message), _before, after = self.install(path, "file", "folder")
                self.assertEqual(kind, "info", message)
                self.assertEqual(after[path], "package file")
                self.assertNotIn(path + "/inside.lua", after)
                self.assertEqual(after["SCRIPTS/RFSUITE/core/main.lua"], "new core")

    def test_a_package_folder_where_the_card_has_bytecode_the_install_removes_first(self):
        for parts in updater.ENTRY_BYTECODE:
            path = "/".join(parts)
            with self.subTest(path=path):
                (kind, message), _before, after = self.install(path, "folder", "file")
                self.assertEqual(kind, "info", message)
                self.assertEqual(after[path + "/inside.lua"], "package folder")
                self.assertNotIn(path, after)
                self.assertEqual(after["SCRIPTS/RFSUITE/core/main.lua"], "new core")

    def test_bytecode_in_other_letter_case_counts_as_removed_only_where_the_removal_reaches_it(self):
        path = "SCRIPTS/FUNCTIONS/RFSBG.LUAC"
        (kind, message), before, after = self.install(path, "folder", "file")
        self.assertNotIn(updater.CARD_INCOMPLETE, message)
        probe = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, probe, True)
        open(os.path.join(probe, "a"), "w").close()
        if os.path.exists(os.path.join(probe, "A")):  # the temporary folder the card is made in ignores case
            self.assertEqual(kind, "info", message)
            self.assertEqual(after[path + "/inside.lua"], "package folder")
        else:
            self.assertEqual(kind, "error", message)
            self.assertIn(f"'{path}' where the card has a file of that name", message)
            self.assertIn(updater.CARD_UNCHANGED, message)
            self.assertEqual(after, before)

    def test_a_folder_in_other_letter_case_counts_as_removed_only_where_the_removal_reaches_it(self):
        path = card_path = "SCRIPTS/TOOLS/RFSUITE"
        (kind, message), before, after = self.install(path, "file", "folder", card_path)
        self.assertNotIn(updater.CARD_INCOMPLETE, message)
        probe = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, probe, True)
        open(os.path.join(probe, "a"), "w").close()
        if os.path.exists(os.path.join(probe, "A")):  # the temporary folder the card is made in ignores case
            # The card ignores case: remove_previous_code removes this folder under the suite's spelling.
            self.assertEqual(kind, "info", message)
            self.assertEqual(after[path], "package file")
            self.assertNotIn(card_path + "/inside.lua", after)
        else:
            # The card is case-sensitive: the removal does not reach this folder, so the file is refused.
            self.assertEqual(kind, "error", message)
            self.assertIn(f"'{path}' where the card has a folder of that name", message)
            self.assertIn(updater.CARD_UNCHANGED, message)
            self.assertEqual(after, before)

    @staticmethod
    def expected_at(path, in_package, on_card, code_path):
        """What a successful install leaves at `path`, written down before the test was run."""
        if in_package == "file":
            return {path: "package file"}
        if in_package == "folder":
            return {path + "/inside.lua": "package folder"}
        if path == code_path:
            return {}  # removed with the old code folder
        if on_card == "file":
            return {path: "card file"}
        if on_card == "folder":
            return {path + "/inside.lua": "card folder"}
        return {}

    def test_a_file_where_the_card_should_have_the_code_folder_is_refused(self):
        # The exemption for the folders the install empties holds only where the card has a folder.
        self.BASE_CARD = {k: v for k, v in self.BASE_CARD.items() if not k.startswith("SCRIPTS/RFSUITE/core/")}
        self.BASE_CARD["SCRIPTS/RFSUITE/core"] = "a file"
        (kind, message), before, after = self.install("WIDGETS/w", None, None)
        self.assertEqual(kind, "error", message)
        self.assertIn("folder 'SCRIPTS/RFSUITE/core' where the card has a file", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertEqual(after, before)

    def test_a_place_that_cannot_be_read_stops_the_check(self):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        card, staging = os.path.join(work, "card"), os.path.join(work, "card", updater.CARD_STAGING_FOLDER)
        write(card, "WIDGETS/rfsuite/main.lua", "x")
        write(staging, "WIDGETS/rfsuite/main.lua", "x")
        real = os.lstat

        def unreadable(path, *args, **kwargs):
            if os.path.normcase(str(path)) == os.path.normcase(os.path.join(card, "WIDGETS", "rfsuite")):
                raise OSError(errno.EIO, "Input/output error")
            return real(path, *args, **kwargs)

        os.lstat = unreadable
        try:
            with self.assertRaises(OSError):
                updater.type_conflict(staging, card)
        finally:
            os.lstat = real


class MountedFolderTests(unittest.TestCase):
    """A folder of another drive or file system mounted into the install folder: the move cannot rename
    across it, so the install is refused before the installed suite is touched."""

    BASE_CARD = dict(TypeConflictTests.BASE_CARD, **{"SOUNDS/en/hello.wav": "pilot sound",
                                                     "SCRIPTS/RFSUITE/core/obsolete/old.lua": "old only"})
    BASE_PACKAGE = TypeConflictTests.BASE_PACKAGE
    install = TypeConflictTests.install

    def mount(self, rel):
        """Reports the card folder `rel` (under any card made by install) as another device."""
        real = updater.device_of

        def device_of(path):
            parts = os.path.normcase(os.path.abspath(path)).replace(os.sep, "/")
            mounted = os.path.normcase(rel).replace(os.sep, "/")
            if parts.endswith("/card/" + mounted) or parts.endswith("/link/" + mounted):
                return real(path) + 1
            return real(path)

        updater.device_of = device_of
        self.addCleanup(setattr, updater, "device_of", real)

    def test_a_mounted_folder_the_package_writes_into_is_refused_with_the_card_unchanged(self):
        for rel in ("SCRIPTS", "SCRIPTS/RFSUITE", "SCRIPTS/RFSUITE/core", "SCRIPTS/TOOLS",
                    "SCRIPTS/RFSUITE/core/obsolete"):  # the last only on the card, inside a removed folder
            with self.subTest(rel=rel):
                self.mount(rel)
                (kind, message), before, after = self.install("WIDGETS/w", None, None)
                self.assertEqual(kind, "error", message)
                self.assertIn(f"The folder '{rel}' in the install folder is on another drive", message)
                self.assertIn(updater.CARD_UNCHANGED, message)
                self.assertEqual(after, before)
                self.doCleanups()

    def test_a_mounted_folder_is_found_when_the_install_folder_is_chosen_through_a_link(self):
        probe = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, probe, True)
        try:
            os.symlink(probe, os.path.join(probe, "link"), target_is_directory=True)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"no symbolic links here: {e}")
        self.mount("SCRIPTS/TOOLS")
        (kind, message), before, after = self.install("WIDGETS/w", None, None, via_link=True)
        self.assertEqual(kind, "error", message)
        self.assertIn("The folder 'SCRIPTS/TOOLS' in the install folder is on another drive", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertEqual(after, before)

    def test_a_mounted_folder_in_a_staging_folder_left_behind_is_not_deleted(self):
        self.BASE_CARD = dict(type(self).BASE_CARD, **{".rfsuite-install/mnt/kept.txt": "on the other drive",
                                                      ".rfsuite-install/old.lua": "left behind"})
        self.mount(".rfsuite-install/mnt")
        (kind, message), before, after = self.install("WIDGETS/w", None, None)
        self.assertEqual(kind, "error", message)
        self.assertIn("The folder '.rfsuite-install/mnt', left by an earlier install, is on another drive", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertEqual(after, before)  # nothing deleted, the stale staging folder included

    def test_an_ordinary_staging_folder_left_behind_is_removed(self):
        self.BASE_CARD = dict(type(self).BASE_CARD, **{".rfsuite-install/old.lua": "left behind"})
        (kind, message), _before, after = self.install("WIDGETS/w", None, None)
        self.assertEqual(kind, "info", message)
        self.assertFalse([rel for rel in after if rel.startswith(".rfsuite-install")], after)

    def test_a_mounted_folder_the_package_does_not_write_into_installs(self):
        self.mount("SOUNDS")
        (kind, message), _before, after = self.install("WIDGETS/w", None, None)
        self.assertEqual(kind, "info", message)
        self.assertEqual(after["SCRIPTS/RFSUITE/core/main.lua"], "new core")
        self.assertEqual(after["SOUNDS/en/hello.wav"], "pilot sound")

    def test_a_folder_the_card_does_not_have_yet_is_not_asked(self):
        asked = []
        real = updater.device_of
        updater.device_of = lambda path: asked.append(path) or real(path)
        self.addCleanup(setattr, updater, "device_of", real)
        (kind, message), _before, _after = self.install("NEWTOP/w", "folder", None)
        self.assertEqual(kind, "info", message)
        self.assertTrue(any(os.path.normcase(p).endswith(os.path.normcase(os.path.join("card", "SCRIPTS"))) for p in asked), asked)
        self.assertFalse([p for p in asked if "newtop" in os.path.normcase(p).lower()], asked)

    def test_a_place_that_cannot_be_read_stops_the_install_with_the_card_unchanged(self):
        real = updater.device_of

        def device_of(path):
            if os.path.normcase(path).endswith(os.path.normcase(os.path.join("card", "SCRIPTS"))):
                raise PermissionError(errno.EACCES, "denied", path)
            return real(path)

        updater.device_of = device_of
        self.addCleanup(setattr, updater, "device_of", real)
        (kind, message), before, after = self.install("WIDGETS/w", None, None)
        self.assertEqual(kind, "error", message)
        self.assertIn(updater.CARD_UNCHANGED, message)
        self.assertEqual(after, before)


class CardLockTests(unittest.TestCase):
    """Two updaters on one PC must not install onto the same card at the same time."""

    PACKAGE = {f"SCRIPTS/RFSUITE/core/m{i:02}.lua": "new" for i in range(10)}
    PACKAGE.update({"SCRIPTS/TOOLS/rfsuite.lua": "new entry", "WIDGETS/rfsuite/main.lua": "new widget"})

    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.package = os.path.join(self.work, "package.zip")
        with zipfile.ZipFile(self.package, "w") as zf:
            for rel, text in self.PACKAGE.items():
                zf.writestr(rel, text)
        self.shown = {}
        dialogs = types.SimpleNamespace(
            showerror=lambda _t, m: self.shown.setdefault(threading.current_thread().name, []).append(("error", m)),
            showinfo=lambda _t, m: self.shown.setdefault(threading.current_thread().name, []).append(("info", m)))
        real = updater.messagebox
        updater.messagebox = dialogs
        self.addCleanup(setattr, updater, "messagebox", real)

    def card(self, name="card"):
        card = os.path.join(self.work, name)
        for i in range(10):
            write(card, f"SCRIPTS/RFSUITE/core/m{i:02}.lua", "old")
        write(card, "SCRIPTS/TOOLS/rfsuite.lua", "old entry")
        return card

    def install(self, card, copy_tree=None):
        queued = []
        host = types.SimpleNamespace(
            install_gate=threading.Lock(), install_closing=False, log=lambda _m: None,
            set_status=lambda _t, is_error=False: None,
            root=types.SimpleNamespace(after=lambda _ms, fn=None: queued.append(fn)),
            progress_bar=types.SimpleNamespace(stop=lambda: None),
            install_btn=types.SimpleNamespace(configure=lambda **_kw: None),
            _check_installed_version=lambda _root: None)
        merge = types.MethodType(updater.RFSuiteUpdaterApp._merge_copy_tree, host)
        host._merge_copy_tree = (lambda src, dst: copy_tree(merge, src, dst)) if copy_tree else merge
        host._install_finished = types.MethodType(updater.RFSuiteUpdaterApp._install_finished, host)
        updater.RFSuiteUpdaterApp._run_installer_worker(host, card, None, self.package, False, "en")
        for callback in queued:
            callback()

    def complete(self, card):
        files = snapshot(card)
        return all(files.get(rel) == text for rel, text in self.PACKAGE.items())

    def run_a_while(self, card_a, card_b):
        """A copies its package onto card_a and waits there; meanwhile B installs onto card_b."""
        staged, b_done = threading.Event(), threading.Event()

        def hold(merge, src, dst):
            merge(src, dst)
            if os.path.basename(dst) == updater.CARD_STAGING_FOLDER:
                staged.set()
                b_done.wait()  # only the test lets A go, in its finally

        a = threading.Thread(target=self.install, args=(card_a, hold), name="A", daemon=True)
        b = threading.Thread(target=self.install, args=(card_b,), name="B", daemon=True)
        a.start()
        try:
            self.assertTrue(staged.wait(10))
            b.start()
            b.join(10)
            self.assertFalse(b.is_alive())  # B ran to its end while A was still holding its card
            self.assertTrue(a.is_alive())
        finally:
            b_done.set()
            a.join(10)
            if b.ident is not None:
                b.join(10)
        self.assertFalse(a.is_alive() or b.is_alive())

    def test_a_second_install_onto_the_same_card_is_refused_and_the_first_completes(self):
        card = self.card()
        before = {}

        real_install = self.install

        def install(card_path, copy_tree=None):
            if threading.current_thread().name == "B":
                before.update(snapshot(card_path))
            real_install(card_path, copy_tree)
            if threading.current_thread().name == "B":
                self.after_b = snapshot(card_path)

        self.install = install
        self.run_a_while(card, card)
        (kind_b, message_b), = self.shown["B"]
        self.assertEqual(kind_b, "error")
        self.assertIn("Another updater is installing onto this card", message_b)
        self.assertNotIn(updater.CARD_UNCHANGED, message_b)
        self.assertEqual(self.after_b, before)  # B touched nothing, A's staging folder included
        self.assertEqual([k for k, _m in self.shown["A"]], ["info"])
        self.assertTrue(self.complete(card))

    def test_two_cards_install_at_the_same_time(self):
        card_a, card_b = self.card("a"), self.card("b")
        self.run_a_while(card_a, card_b)
        self.assertEqual([k for k, _m in self.shown["A"]], ["info"])
        self.assertEqual([k for k, _m in self.shown["B"]], ["info"])
        self.assertTrue(self.complete(card_a) and self.complete(card_b))

    def test_the_lock_is_released_after_each_install(self):
        card = self.card()
        self.install(card)
        self.install(card)
        self.assertEqual([k for k, _m in self.shown[threading.current_thread().name]], ["info", "info"])

    def test_spellings_of_one_card_path_share_a_lock(self):
        card = self.card()
        key = updater.card_lock_path(card)
        self.assertEqual(updater.card_lock_path(card + os.sep), key)
        self.assertEqual(updater.card_lock_path(os.path.join(card, ".")), key)
        if os.path.normcase("A") == os.path.normcase("a"):
            self.assertEqual(updater.card_lock_path(card.upper()), key)
        self.assertNotEqual(updater.card_lock_path(self.card("other")), key)
        if os.altsep is None and os.sep != "\\":  # a backslash is part of a folder name here
            self.assertNotEqual(updater.card_lock_path(card + "\\"), key)
        link = os.path.join(self.work, "link")
        try:
            os.symlink(card, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            return  # no symbolic links here
        self.assertEqual(updater.card_lock_path(link), key)

    def test_a_path_that_cannot_be_resolved_still_gets_its_lock(self):
        card = self.card()

        def realpath(path, *args, **kwargs):
            raise OSError(errno.EIO, "cannot resolve", path)

        # Without the resolved path the key is the one the absolute path gives.
        expected = updater.card_lock_path(card)
        if os.path.realpath(card) != os.path.abspath(card):  # the temporary folder is reached by a link
            self.skipTest("the temporary folder is reached through a link here")
        key = expected

        real = updater.os.path.realpath
        updater.os.path.realpath = realpath
        self.addCleanup(setattr, updater.os.path, "realpath", real)
        self.assertEqual(updater.card_lock_path(card), key)
        self.install(card)
        self.assertEqual([k for k, _m in self.shown[threading.current_thread().name]], ["info"])

    def assert_refused_as_unavailable(self, card, before):
        name = threading.current_thread().name
        (kind, message), = self.shown[name]
        self.assertEqual(kind, "error", message)
        self.assertIn("could not take its install lock", message)
        self.assertIn(updater.card_lock_path(card), message)
        self.assertIn("has not changed anything on the card", message)
        self.assertIn("needs to create and write that file", message)
        self.assertNotIn("Another updater", message)
        self.assertNotIn("Wait for it to finish", message)
        self.assertNotIn(updater.CARD_UNCHANGED, message)
        self.assertEqual(snapshot(card), before)
        self.assertFalse(os.path.lexists(os.path.join(card, updater.CARD_STAGING_FOLDER)))

    def test_a_lock_file_that_cannot_be_opened_refuses_the_install(self):
        for code in (errno.EACCES, errno.ENOENT, errno.EROFS):
            with self.subTest(errno=errno.errorcode[code]):
                self.shown.clear()
                card = self.card(f"card-{code}")
                before = snapshot(card)
                real_open = open

                def refuse_lock_file(path, *args, **kwargs):
                    if str(path).endswith(".lock"):
                        raise OSError(code, os.strerror(code))
                    return real_open(path, *args, **kwargs)

                updater.open = refuse_lock_file  # the module's own name shadows the builtin
                try:
                    self.install(card)
                finally:
                    del updater.open
                self.assert_refused_as_unavailable(card, before)

    def test_a_lock_call_that_fails_for_another_reason_refuses_the_install(self):
        name = "locking" if os.name == "nt" else "flock"
        module = __import__("msvcrt" if os.name == "nt" else "fcntl")
        real = getattr(module, name)
        codes = [errno.ENOLCK, errno.EIO] + ([errno.EACCES] if os.name != "nt" else [])
        for code in codes:
            with self.subTest(errno=errno.errorcode[code]):
                self.shown.clear()
                card = self.card(f"card-{code}")
                before = snapshot(card)

                def fail(*_args, **_kwargs):
                    raise OSError(code, os.strerror(code))

                setattr(module, name, fail)
                try:
                    self.install(card)
                finally:
                    setattr(module, name, real)
                self.assert_refused_as_unavailable(card, before)

    @unittest.skipUnless(hasattr(os, "getuid"), "user ids")
    def test_the_lock_file_name_carries_the_user(self):
        self.assertIn(f"rfsuite-updater-{os.getuid()}-", os.path.basename(updater.card_lock_path(self.card())))

    def test_a_lock_held_by_another_process_refuses_and_ends_with_that_process(self):
        card = self.card()
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import importlib.util, sys, time\n"
             "s = importlib.util.spec_from_file_location('u', sys.argv[1]); u = importlib.util.module_from_spec(s)\n"
             "s.loader.exec_module(u); u.CARD_LOCK_DIR = sys.argv[2]\n"
             "lock = u.acquire_card_lock(sys.argv[3]); print('held' if lock else 'none', flush=True); time.sleep(60)",
             UPDATER_PATH, updater.CARD_LOCK_DIR, card],
            stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        before = snapshot(card)
        self.install(card)
        name = threading.current_thread().name
        self.assertIn("Another updater is installing onto this card", self.shown[name][-1][1])
        self.assertEqual(snapshot(card), before)
        self.assertFalse(os.path.lexists(os.path.join(card, updater.CARD_STAGING_FOLDER)))
        holder.kill()  # not a clean exit: the operating system must release the lock
        holder.wait(10)
        self.install(card)
        self.assertEqual(self.shown[name][-1][0], "info")
        self.assertTrue(self.complete(card))


class StagingAliasTests(unittest.TestCase):
    def setUp(self):
        self.card = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.card, True)
        self.staging = os.path.join(self.card, updater.CARD_STAGING_FOLDER)
        write(self.staging, "SCRIPTS/TOOLS/rfsuite.lua", "x")
        write(self.card, "SCRIPTS/TOOLS/rfsuite.lua", "installed")

    def test_ordinary_entries_are_not_the_staging_folder(self):
        self.assertIsNone(updater.entry_that_is_the_staging_folder(self.staging, self.card))

    def test_an_entry_whose_place_leads_into_the_staging_folder_is_found(self):
        # Stands in for any other name of the staging folder on the card (a short 8.3 name, say).
        try:
            os.symlink(self.staging, os.path.join(self.card, "ALIAS"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no symbolic links here")
        write(self.staging, "ALIAS/x.lua", "x")
        self.assertEqual(updater.entry_that_is_the_staging_folder(self.staging, self.card), "ALIAS")

    def test_a_place_that_cannot_be_read_stops_the_install(self):
        real = os.lstat

        def unreadable(path, *args, **kwargs):
            if os.path.basename(os.path.dirname(str(path))) == "SCRIPTS":
                raise OSError(errno.EIO, "Input/output error")
            return real(path, *args, **kwargs)

        os.lstat = unreadable
        try:
            with self.assertRaises(OSError):
                updater.entry_that_is_the_staging_folder(self.staging, self.card)
        finally:
            os.lstat = real
        self.assertEqual(sorted(os.listdir(self.staging)), ["SCRIPTS"])  # the marker is gone

    def test_the_marker_is_removed_again(self):
        before = sorted(os.listdir(self.staging))
        updater.entry_that_is_the_staging_folder(self.staging, self.card)
        self.assertEqual(sorted(os.listdir(self.staging)), before)


class CloseDuringInstallTests(unittest.TestCase):
    def close(self, phase, answer, during_question=None):
        dialogs = Dialogs(answer)
        real = updater.messagebox
        updater.messagebox = dialogs
        self.addCleanup(setattr, updater, "messagebox", real)
        temp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, temp_dir, True)
        destroyed = []
        host = types.SimpleNamespace(
            install_phase=phase,
            install_temp_dir=temp_dir if phase else None,
            install_gate=threading.Lock(),
            install_closing=False,
            close_question_open=False,
            log=lambda _message: None,
            root=types.SimpleNamespace(destroy=lambda: destroyed.append(True)),
        )
        host._confirm_close_during_install = types.MethodType(
            updater.RFSuiteUpdaterApp._confirm_close_during_install, host)
        gate_held = []
        ask = dialogs.askyesno

        def ask_and_record(*args, **kwargs):
            gate_held.append(host.install_gate.locked())
            if during_question:
                during_question(host)
            return ask(*args, **kwargs)

        dialogs.askyesno = ask_and_record
        updater.RFSuiteUpdaterApp._on_close(host)
        self.gate_held = gate_held
        self.host = host
        return dialogs.shown, bool(destroyed), os.path.isdir(temp_dir)

    def test_without_an_install_the_window_closes_without_asking(self):
        shown, destroyed, _temp_kept = self.close(None, answer=False)
        self.assertEqual(shown, [])
        self.assertTrue(destroyed)
        self.assertFalse(self.host.install_closing)

    def test_during_an_install_the_window_stays_open_unless_the_pilot_confirms(self):
        shown, destroyed, temp_kept = self.close("preparing", answer=False)
        self.assertEqual(len(shown), 1)
        self.assertIn("stays as it was", shown[0][2])
        self.assertFalse(destroyed)
        self.assertTrue(temp_kept)
        self.assertFalse(self.host.install_closing)

    def test_the_question_holds_the_install_back_from_replacing_the_suite(self):
        self.close("preparing", answer=False)
        self.assertEqual(self.gate_held, [True])
        self.assertFalse(self.host.install_gate.locked())

    def test_a_confirmed_close_stops_the_install_and_removes_the_temporary_folder(self):
        _shown, destroyed, temp_kept = self.close("preparing", answer=True)
        self.assertTrue(destroyed)
        self.assertTrue(self.host.install_closing)
        self.assertFalse(temp_kept)

    def test_a_close_after_the_install_reached_the_suite_keeps_the_staged_files(self):
        """From "replacing" on the worker still reads the staged package; removing it would make it
        take the new suite's entries for ones the package does not carry."""
        for phase in ("replacing", "finishing"):
            _shown, destroyed, temp_kept = self.close(phase, answer=True)
            self.assertTrue(destroyed)
            self.assertTrue(temp_kept, phase)

    def test_a_second_close_request_during_the_question_is_ignored(self):
        nested = []

        def close_again(host):
            closer = threading.Thread(target=updater.RFSuiteUpdaterApp._on_close, args=(host,), daemon=True)
            closer.start()
            closer.join(2)
            nested.append(closer.is_alive())

        shown, destroyed, _temp_kept = self.close("preparing", answer=False, during_question=close_again)
        self.assertEqual(nested, [False])  # it returned instead of waiting for the question's lock
        self.assertEqual(len(shown), 1)
        self.assertFalse(destroyed)
        self.assertFalse(self.host.close_question_open)

    def test_closing_while_the_suite_is_replaced_warns_that_it_is_left_incomplete(self):
        shown, _destroyed, _temp_kept = self.close("replacing", answer=False)
        self.assertIn("may be left incomplete", shown[0][2])


class WindowCloseIsGuardedTests(unittest.TestCase):
    def test_the_window_registers_the_close_handler(self):
        with open(UPDATER_PATH, "r", encoding="utf-8") as f:
            source = f.read()
        self.assertIn('self.root.protocol("WM_DELETE_WINDOW", self._on_close)', source)
        self.assertIn('self.root.createcommand("tk::mac::Quit", self._on_close)', source)


if __name__ == "__main__":
    unittest.main()
