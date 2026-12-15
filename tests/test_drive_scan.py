"""Drive detection: how far the Linux scan looks, and that the scan runs off the UI thread.

Runs on any OS: the Linux scan is called with a fake mount tree in a temporary folder, and the
app is a stand-in whose Tk calls must come from the main thread. No window is created.

Run from the repository root: python -m unittest discover -s tests
"""

import importlib.util
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
UPDATER_PATH = os.path.join(HERE, "..", "src", "updater.py")

_spec = importlib.util.spec_from_file_location("updater", UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)

App = updater.RFSuiteUpdaterApp
Detector = updater.RadioDetector


def make_card(path):
    """A folder the detector takes for an SD card: it carries the firmware's RADIO/radio.yml."""
    os.makedirs(os.path.join(path, "RADIO"), exist_ok=True)
    with open(os.path.join(path, "RADIO", "radio.yml"), "w") as f:
        f.write("board: tx16s\n")
    os.makedirs(os.path.join(path, "SCRIPTS"), exist_ok=True)


class ScanLinuxMountsTest(unittest.TestCase):
    def setUp(self):
        # Resolved, as /proc/mounts names a share: on macOS the temporary folder is reached through a link.
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.media = os.path.join(self.tmp, "media")
        self.mnt = os.path.join(self.tmp, "mnt")
        os.makedirs(self.media)
        os.makedirs(self.mnt)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self, mounts_text=""):
        checked = []
        real = Detector.is_likely_radio_root

        def counting(path):
            checked.append(path)
            return real(path)

        with mock.patch.object(Detector, "is_likely_radio_root", staticmethod(counting)):
            found = Detector.scan_linux_mounts(bases=(self.media, self.mnt), mounts_text=mounts_text)
        return [path for path, *_ in found], checked

    def test_a_card_at_media_user_label_is_found(self):
        card = os.path.join(self.media, "pilot", "TX16S")
        make_card(card)
        found, _ = self.scan()
        self.assertEqual(found, [card])

    def test_a_deep_data_disk_is_not_walked(self):
        # /mnt/data stands for a big disk: 30 folders with 20 subfolders each, and a copy of an
        # SD card kept deep inside. The old os.walk visited all 630 folders and listed the copy.
        disk = os.path.join(self.mnt, "data")
        for i in range(30):
            for j in range(20):
                os.makedirs(os.path.join(disk, f"d{i}", f"s{j}"))
        make_card(os.path.join(disk, "d0", "s0", "backup", "sdcard"))
        card = os.path.join(self.media, "pilot", "TX16S")
        make_card(card)
        found, checked = self.scan()
        self.assertEqual(found, [card])
        # Depth 2: /mnt/data and its 30 folders, /media/pilot and the card -- nothing deeper.
        self.assertEqual(len(checked), 1 + 30 + 1 + 1)
        self.assertTrue(all(os.path.relpath(p, self.tmp).count(os.sep) <= 2 for p in checked), checked)

    def test_a_found_card_is_not_entered(self):
        card = os.path.join(self.media, "TX16S")
        make_card(card)
        make_card(os.path.join(card, "BACKUP"))  # a copy of the card kept on the card
        found, checked = self.scan()
        self.assertEqual(found, [card])
        self.assertNotIn(os.path.join(card, "BACKUP"), checked)

    def test_a_hidden_folder_is_not_a_card(self):
        # A copy of card folders in a hidden folder: a trash, or an install cut short on a card that
        # is mounted at the base itself and so is not looked at.
        for hidden in (".rfsuite-install", ".Trash-1000"):
            for folder in ("SCRIPTS", "SOUNDS", "TEMPLATES", "WIDGETS"):
                os.makedirs(os.path.join(self.mnt, hidden, folder))
        make_card(os.path.join(self.mnt, ".hidden-card"))
        card = os.path.join(self.mnt, "TX16S")
        make_card(card)
        found, checked = self.scan()
        self.assertEqual(found, [card])
        self.assertEqual([path for path in checked if os.path.basename(path).startswith(".")], [])

    def test_a_network_share_is_not_looked_at(self):
        # A share that is down can block every look, so not even its mount point is checked.
        share = os.path.join(self.mnt, "nas")
        make_card(share)
        make_card(os.path.join(self.mnt, "nas", "radio-backup"))
        mounts = f"//server/share {share} cifs rw,relatime 0 0\nsysfs /sys sysfs rw 0 0\n"
        found, checked = self.scan(mounts)
        self.assertEqual(found, [])
        self.assertFalse([p for p in checked if p.startswith(share)], checked)
        # Control: the same tree on a local file system is found.
        found, _ = self.scan(mounts.replace(" cifs ", " ext4 "))
        self.assertEqual(found, [share])

    def test_a_network_root_file_system_does_not_hide_every_card(self):
        card = os.path.join(self.media, "pilot", "TX16S")
        make_card(card)
        found, _ = self.scan("server:/export / nfs4 rw 0 0\n")
        self.assertEqual(found, [card])

    def test_a_card_below_a_further_base_is_found(self):
        # A Chromebook mounts cards at /mnt/chromeos/removable/<label>, three levels below /mnt.
        removable = os.path.join(self.mnt, "chromeos", "removable")
        card = os.path.join(removable, "TX16S")
        make_card(card)
        found, _ = self.scan()
        self.assertEqual(found, [])  # out of reach from /mnt alone
        found = Detector.scan_linux_mounts(bases=(self.media, self.mnt, removable), mounts_text="")
        self.assertEqual([f[0] for f in found], [card])
        self.assertIn("/mnt/chromeos/removable", updater.LINUX_MOUNT_BASES)

    def test_a_card_reached_from_two_bases_is_listed_once(self):
        card = os.path.join(self.mnt, "TX16S")
        make_card(card)
        found = Detector.scan_linux_mounts(bases=(self.mnt, self.mnt), mounts_text="")
        self.assertEqual([f[0] for f in found], [card])

    def test_a_card_that_is_itself_a_base_is_not_entered_from_it(self):
        # A card mounted at /mnt/chromeos/removable itself is found from /mnt; the base of its own
        # must not then list a copy kept on it.
        removable = os.path.join(self.mnt, "removable")
        make_card(removable)
        make_card(os.path.join(removable, "BACKUP"))
        found = Detector.scan_linux_mounts(bases=(self.mnt, removable), mounts_text="")
        self.assertEqual([f[0] for f in found], [removable])

    def test_a_base_inside_a_found_card_is_not_scanned(self):
        card = os.path.join(self.mnt, "chromeos")
        make_card(card)
        removable = os.path.join(card, "removable")
        make_card(os.path.join(removable, "COPY"))
        found = Detector.scan_linux_mounts(bases=(self.mnt, removable), mounts_text="")
        self.assertEqual([f[0] for f in found], [card])

    def link(self, target, path):
        try:
            os.symlink(target, path, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links cannot be made here")

    def test_a_base_reached_through_a_link_below_another_base_is_not_scanned(self):
        # /mnt/chromeos as a link to a backup disk: its "removable" folder is not a Chromebook's.
        backups = os.path.join(self.tmp, "backups")
        make_card(os.path.join(backups, "removable", "COPY"))
        self.link(backups, os.path.join(self.mnt, "chromeos"))
        removable = os.path.join(self.mnt, "chromeos", "removable")
        found = Detector.scan_linux_mounts(bases=(self.media, self.mnt, removable), mounts_text="")
        self.assertEqual(found, [])

    def test_a_base_that_is_itself_a_link_below_another_base_is_not_scanned(self):
        backups = os.path.join(self.tmp, "backups")
        make_card(os.path.join(backups, "COPY"))
        os.makedirs(os.path.join(self.mnt, "chromeos"))
        removable = os.path.join(self.mnt, "chromeos", "removable")
        self.link(backups, removable)
        found = Detector.scan_linux_mounts(bases=(self.mnt, removable), mounts_text="")
        self.assertEqual(found, [])

    def test_an_outer_base_that_is_a_link_is_still_scanned(self):
        # Some systems link /media and /mnt to folders elsewhere; those are still the places to look.
        real_mnt = os.path.join(self.tmp, "var", "mnt")
        card = os.path.join(real_mnt, "TX16S")
        make_card(card)
        chromebook_card = os.path.join(real_mnt, "chromeos", "removable", "TX15")
        make_card(chromebook_card)
        linked_mnt = os.path.join(self.tmp, "linked_mnt")
        self.link(real_mnt, linked_mnt)
        removable = os.path.join(linked_mnt, "chromeos", "removable")
        found = Detector.scan_linux_mounts(bases=(linked_mnt, removable), mounts_text="")
        self.assertEqual(sorted(f[0] for f in found),
                         sorted([os.path.join(linked_mnt, "TX16S"), os.path.join(removable, "TX15")]))

    def test_a_card_reached_through_a_linked_base_and_its_target_is_listed_once(self):
        # Some systems link /media to /run/media: both bases reach the same card.
        run_media = os.path.join(self.tmp, "run", "media")
        make_card(os.path.join(run_media, "pilot", "TX16S"))
        media = os.path.join(self.tmp, "linked_media")
        self.link(run_media, media)
        found = Detector.scan_linux_mounts(bases=(media, run_media), mounts_text="")
        # Listed under the name it was found by first, not under its resolved name.
        self.assertEqual([f[0] for f in found], [os.path.join(media, "pilot", "TX16S")])

    def test_a_base_inside_a_card_found_under_its_second_name_is_not_scanned(self):
        # The card is listed under the linked name; the nested base below its other name is still in it.
        card = os.path.join(self.mnt, "chromeos")
        make_card(card)
        removable = os.path.join(card, "removable")
        make_card(os.path.join(removable, "COPY"))
        linked = os.path.join(self.tmp, "linked_mnt")
        self.link(self.mnt, linked)
        found = Detector.scan_linux_mounts(bases=(linked, self.mnt, removable), mounts_text="")
        self.assertEqual([f[0] for f in found], [os.path.join(linked, "chromeos")])

    def scan_looked_at(self, bases, mounts_text):
        """The scan's result, and every folder it listed or took for a possible card."""
        looked_at = []
        real_scandir = os.scandir
        real_probe = Detector.is_likely_radio_root

        def listing(path):
            looked_at.append(os.fspath(path))
            return real_scandir(path)

        def probing(path):
            looked_at.append(path)
            return real_probe(path)

        with mock.patch.object(updater.os, "scandir", listing), \
                mock.patch.object(Detector, "is_likely_radio_root", staticmethod(probing)):
            found = Detector.scan_linux_mounts(bases=bases, mounts_text=mounts_text)
        return [f[0] for f in found], looked_at

    def linked_share_tree(self):
        # /media linking to /run/media, a share mounted at /run/media/nas, a card beside it.
        run_media = os.path.join(self.tmp, "run", "media")
        share = os.path.join(run_media, "nas")
        make_card(os.path.join(share, "COPY"))
        make_card(os.path.join(run_media, "pilot", "TX16S"))
        media = os.path.join(self.tmp, "linked_media")
        self.link(run_media, media)
        return media, share

    def test_a_share_named_by_its_resolved_path_is_not_looked_at_through_a_linked_base(self):
        media, share = self.linked_share_tree()
        found, looked_at = self.scan_looked_at((media,), f"server:/export {share} nfs4 rw 0 0\n")
        self.assertEqual(found, [os.path.join(media, "pilot", "TX16S")])
        self.assertFalse([p for p in looked_at if os.path.basename(p.rstrip(os.sep)) in ("nas", "COPY")])

    def test_a_linked_base_with_a_trailing_separator_still_skips_the_share(self):
        media, share = self.linked_share_tree()
        found, looked_at = self.scan_looked_at((media + os.sep,), f"server:/export {share} nfs4 rw 0 0\n")
        self.assertEqual([os.path.basename(f) for f in found], ["TX16S"])
        self.assertFalse([p for p in looked_at if os.path.basename(p.rstrip(os.sep)) in ("nas", "COPY")])

    def test_a_share_below_a_nested_base_of_a_linked_outer_base_is_not_looked_at(self):
        real_mnt = os.path.join(self.tmp, "var", "mnt")
        real_removable = os.path.join(real_mnt, "chromeos", "removable")
        share = os.path.join(real_removable, "nas")
        make_card(os.path.join(share, "COPY"))
        make_card(os.path.join(real_removable, "TX15"))
        linked_mnt = os.path.join(self.tmp, "linked_mnt")
        self.link(real_mnt, linked_mnt)
        removable = os.path.join(linked_mnt, "chromeos", "removable")
        found, looked_at = self.scan_looked_at((linked_mnt, removable), f"server:/export {share} nfs4 rw 0 0\n")
        self.assertEqual(found, [os.path.join(removable, "TX15")])
        self.assertFalse([p for p in looked_at if os.path.basename(p.rstrip(os.sep)) in ("nas", "COPY")])

    def test_cards_with_the_same_label_for_two_users_are_both_listed(self):
        first = os.path.join(self.media, "anna", "TX16S")
        second = os.path.join(self.media, "ben", "TX16S")
        make_card(first)
        make_card(second)
        found, _ = self.scan()
        self.assertEqual(sorted(found), sorted([first, second]))

    def test_an_unreadable_folder_is_skipped(self):
        card = os.path.join(self.media, "pilot", "TX16S")
        make_card(card)
        other = os.path.join(self.media, "other-user")
        os.makedirs(os.path.join(other, "CARD"))
        real = os.scandir

        def refusing(path):
            if path == other:
                raise PermissionError(13, "Permission denied", path)
            return real(path)

        with mock.patch.object(updater.os, "scandir", refusing):
            found, _ = self.scan()
        self.assertEqual(found, [card])

    def test_an_entry_that_cannot_be_read_does_not_hide_its_siblings(self):
        card = os.path.join(self.media, "TX16S")
        make_card(card)
        os.makedirs(os.path.join(self.media, "broken"))
        real = os.scandir

        class Entry:
            def __init__(self, entry):
                self.entry, self.path, self.name = entry, entry.path, entry.name

            def is_dir(self, follow_symlinks=True):
                if self.name == "broken":
                    raise PermissionError(13, "Permission denied", self.path)
                return self.entry.is_dir(follow_symlinks=follow_symlinks)

        class Listing:
            def __init__(self, path):
                self.it = real(path)

            def __enter__(self):
                return (Entry(e) for e in self.it)

            def __exit__(self, *exc):
                self.it.close()

        with mock.patch.object(updater.os, "scandir", Listing):
            found, _ = self.scan()
        self.assertEqual(found, [card])

    def test_missing_bases_are_fine(self):
        found = Detector.scan_linux_mounts(bases=(os.path.join(self.tmp, "none"),), mounts_text="")
        self.assertEqual(found, [])

    def test_mount_point_escapes(self):
        text = ("//srv/a /mnt/my\\040share cifs rw 0 0\n"
                "//srv/b /mnt/team\\011nas smb3 rw 0 0\n"
                "//srv/c /mnt/back\\134slash nfs rw 0 0\n"
                "/dev/sdb1 /media/x vfat rw 0 0\n")
        self.assertEqual(Detector.network_mount_points(text),
                         ["/mnt/my share", "/mnt/team\tnas", "/mnt/back\\slash"])

    def test_linux_detection_uses_the_bounded_scan(self):
        hit = ("/media/pilot/TX16S", "TX16S (Radio)", 18, True)
        with mock.patch.object(updater.platform, "system", return_value="Linux"), \
                mock.patch.object(Detector, "scan_linux_mounts", return_value=[hit]) as scan, \
                mock.patch.object(updater.os, "walk", side_effect=AssertionError("os.walk used")):
            self.assertEqual(Detector.get_candidate_drives(), [hit])
        scan.assert_called_once_with()


def on_main_thread():
    assert threading.current_thread() is threading.main_thread(), "Tk object touched off the main thread"


class Root:
    """Collects root.after callbacks; the test runs them on the main thread, as Tk's loop would."""

    def __init__(self):
        self.pending = []
        self.lock = threading.Lock()

    def after(self, _ms, callback=None):
        with self.lock:
            self.pending.append(callback)

    def wait_for(self, count, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                if len(self.pending) >= count:
                    return True
            time.sleep(0.01)
        return False

    def run_pending(self):
        while True:
            with self.lock:
                if not self.pending:
                    return
                callback = self.pending.pop(0)
            callback()


class Var:
    """A StringVar stand-in: write traces fire on every set, as Tk's do."""

    def __init__(self, value=""):
        self.value = value
        self.traces = []

    def get(self):
        on_main_thread()
        return self.value

    def set(self, value):
        on_main_thread()
        self.value = value
        for callback in self.traces:
            callback("var", "", "write")

    def trace_add(self, mode, callback):
        on_main_thread()
        assert mode == "write"
        self.traces.append(callback)


class Combo(dict):
    def __setitem__(self, key, value):
        on_main_thread()
        super().__setitem__(key, value)


class Label:
    def configure(self, text=None):
        on_main_thread()
        self.text = text


class FakeApp:
    def __init__(self):
        self.root = Root()
        self.selected_drive = Var()
        self.drive_combo = Combo()
        self.installed_ver_lbl = Label()
        self.lines = []
        self.checked = []

    def log(self, message):
        # The real log hands its text to root.after; any thread may call it.
        self.root.after(0, lambda: self.lines.append(message))

    def _check_installed_version(self, path):
        on_main_thread()
        self.checked.append(path)

    def refresh_drives(self):
        App.refresh_drives(self)

    def _apply_drive_scan(self, *args):
        App._apply_drive_scan(self, *args)


CARD = ("/media/pilot/TX16S", "TX16S (Radio)", 18, True)
DISK = ("/mnt/data", "data", 0, False)


class RefreshDrivesTest(unittest.TestCase):
    def test_the_scan_runs_off_the_ui_thread_and_the_result_comes_back_on_it(self):
        app = FakeApp()
        release = threading.Event()
        finished = threading.Event()
        threads = []

        def slow_scan():
            threads.append(threading.current_thread())
            release.wait(60)  # a hanging network drive; the timeout only ends a broken run
            finished.set()
            return [CARD, DISK]

        with mock.patch.object(Detector, "get_candidate_drives", side_effect=slow_scan):
            app.refresh_drives()
            # refresh_drives came back while the scan still hangs: the UI loop goes on.
            self.assertFalse(finished.is_set(), "refresh_drives waited for the scan")
            self.assertTrue(app.root.wait_for(1))
            app.root.run_pending()  # the "Scanning..." line only
            self.assertEqual(app.drive_combo.get("values"), None)
            release.set()
            self.assertTrue(app.root.wait_for(1))
            app.root.run_pending()
        self.assertEqual(len(threads), 1)
        self.assertIsNot(threads[0], threading.main_thread())
        self.assertEqual(app.drive_combo["values"][-2:], [CARD[0], DISK[0]])
        self.assertEqual(app.selected_drive.value, CARD[0])
        self.assertEqual(app.checked, [CARD[0]])
        self.assertIn("Drive scan done: 2 drive(s), 1 detected as a radio.", app.lines)

    def run_scans(self, app, results):
        """Start one refresh per result; each scan returns its result when its event is set."""
        events = []

        def scan():
            event, result = events[len(scans)], results[len(scans)]
            scans.append(threading.current_thread())
            event.wait(60)  # the timeout only ends a broken run
            return result

        scans = []
        with mock.patch.object(Detector, "get_candidate_drives", side_effect=scan):
            for _ in results:
                events.append(threading.Event())
                app.refresh_drives()
                while len(scans) < len(events):
                    time.sleep(0.01)
        return events

    def test_an_older_scan_finishing_last_is_ignored(self):
        app = FakeApp()
        old, new = self.run_scans(app, ([DISK], [CARD]))
        new.set()
        self.assertTrue(app.root.wait_for(3))  # two "Scanning..." lines + the new result
        old.set()
        self.assertTrue(app.root.wait_for(4))
        app.root.run_pending()
        self.assertEqual(app.selected_drive.value, CARD[0])
        self.assertNotIn(DISK[0], app.drive_combo["values"])

    def test_a_pick_back_to_the_drive_selected_at_the_start_is_kept(self):
        app = FakeApp()
        app.selected_drive.value = "/media/pilot/OLD"
        (done,) = self.run_scans(app, ([CARD],))
        app.root.run_pending()
        app.selected_drive.set("/mnt/data")
        app.selected_drive.set("/media/pilot/OLD")  # back where it started, by the user's hand
        done.set()
        self.assertTrue(app.root.wait_for(1))
        app.root.run_pending()
        self.assertEqual(app.selected_drive.value, "/media/pilot/OLD")
        self.assertEqual(app.checked, [])

    def test_a_drive_picked_during_the_scan_is_kept(self):
        app = FakeApp()
        (done,) = self.run_scans(app, ([CARD],))
        app.root.run_pending()
        app.selected_drive.set("/home/pilot/sim-card")  # browsed while the scan ran
        done.set()
        self.assertTrue(app.root.wait_for(1))
        app.root.run_pending()
        self.assertEqual(app.selected_drive.value, "/home/pilot/sim-card")
        self.assertIn(CARD[0], app.drive_combo["values"])
        self.assertEqual(app.checked, [])

    def test_a_failing_scan_still_reports_back(self):
        app = FakeApp()
        with mock.patch.object(Detector, "get_candidate_drives", side_effect=OSError("device gone")):
            app.refresh_drives()
            self.assertTrue(app.root.wait_for(3))
        app.root.run_pending()
        self.assertIn("Drive scan failed: device gone", app.lines)
        self.assertIn("Drive scan done: 0 drive(s), 0 detected as a radio.", app.lines)
        self.assertEqual(app.selected_drive.value, "")


class InstallDuringScanTest(unittest.TestCase):
    """Install pressed while a drive scan runs: never onto a drive the scan is about to replace."""

    def setUp(self):
        self.old, self.other = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.old, True)
        self.addCleanup(shutil.rmtree, self.other, True)
        self.zip = os.path.join(self.old, "package.zip")
        open(self.zip, "w").close()

    def press(self, picked=None, finish=False):
        """Refresh with the old drive in the field, then Install; returns (targets installed to, messages)."""
        app = FakeApp()
        app.selected_drive.value = self.old
        app.selected_language, app.is_local_mode, app.local_zip_path = Var("en"), Var(True), Var(self.zip)
        app.install_btn = app.progress_bar = mock.Mock()
        app.set_status = lambda *_args, **_kw: None
        app.install_phase = None
        installed, messages, release = [], [], threading.Event()
        app._run_installer_worker = lambda target, *_args: installed.append(target)

        def scan():
            release.wait(60)  # the timeout only ends a broken run
            return [(self.other, "TX16S (Radio)", 20, True)]

        boxes = mock.Mock(showinfo=lambda _t, m, **_kw: messages.append(m), showerror=lambda _t, m, **_kw: messages.append(m))
        threads = threading.enumerate()
        with mock.patch.object(Detector, "get_candidate_drives", side_effect=scan), \
                mock.patch.object(updater, "messagebox", boxes):
            app.refresh_drives()
            try:
                if picked:
                    app.selected_drive.set(picked)
                if finish:
                    release.set()
                    self.assertTrue(app.root.wait_for(2))
                    app.root.run_pending()
                App.start_install_async(app)
            finally:
                release.set()
            for thread in threading.enumerate():
                if thread not in threads:
                    thread.join(10)
        return installed, messages

    def test_the_install_waits_for_the_scan(self):
        installed, messages = self.press()
        self.assertEqual(installed, [])
        self.assertEqual(len(messages), 1)
        self.assertIn("search for drives is still running", messages[0])

    def test_a_drive_picked_during_the_scan_can_be_installed_to(self):
        self.assertEqual(self.press(picked=self.old), ([self.old], []))

    def test_after_the_scan_the_install_goes_to_the_drive_it_selected(self):
        self.assertEqual(self.press(finish=True), ([self.other], []))


if __name__ == "__main__":
    unittest.main()
