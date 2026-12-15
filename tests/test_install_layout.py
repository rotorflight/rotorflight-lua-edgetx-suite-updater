"""Which layout a source tree expects, and what an install removes from a card.

Run from the repository root: python -m unittest discover -s tests
"""

import importlib.util
import os
import shutil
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


def write(root, rel, text="x"):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class SourceTreeLayoutTests(unittest.TestCase):
    def test_new_layout_is_read_from_paths_lua(self):
        with tempfile.TemporaryDirectory() as src_core:
            write(src_core, "lib/paths.lua", 'return {\n  core = "/SCRIPTS/RFSUITE/core",\n}\n')
            code, data = updater.source_tree_layout(src_core)
            self.assertEqual(code, ("SCRIPTS", "RFSUITE", "core"))
            self.assertEqual(data, ("SCRIPTS", "RFSUITE", "user"))

    def test_older_paths_lua_keeps_the_older_layout(self):
        with tempfile.TemporaryDirectory() as src_core:
            write(src_core, "lib/paths.lua", 'return {\n  core = "/SCRIPTS/TOOLS/rfsuite-core",\n}\n')
            code, data = updater.source_tree_layout(src_core)
            self.assertEqual(code, ("SCRIPTS", "TOOLS", "rfsuite-core"))
            self.assertEqual(data, ("SCRIPTS", "TOOLS", "rfsuite.user"))

    def test_tree_without_paths_lua_keeps_the_older_layout(self):
        with tempfile.TemporaryDirectory() as src_core:
            code, _ = updater.source_tree_layout(src_core)
            self.assertEqual(code, ("SCRIPTS", "TOOLS", "rfsuite-core"))


class PackageSourceTreeTests(unittest.TestCase):
    def stage(self, core_literal):
        """Runs the real staging on a minimal source tree; returns the staging folder."""

        roots = []
        resolved = []

        class Host:
            def log(self, _message):
                pass

            def _generate_theme_index(self, _core, _user):
                pass

            def _precompile_i18n_dir(self, root):
                roots.append(root)

            def _resolve_i18n_dir(self, root, *_args, **_kwargs):
                resolved.append(root)

        repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        write(repo, "src/main.lua", "-- entry")
        write(repo, "src/rfsuite/lib/paths.lua", 'return {\n  core = "%s",\n}\n' % core_literal)
        write(repo, "src/rfsuite/init.lua", "return {}")
        write(repo, "src/rfsuite/i18n/en.lua", "return {}")
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        updater.RFSuiteUpdaterApp._package_source_tree(Host(), repo, out, "en")
        self.i18n_roots = roots
        self.i18n_resolved_roots = resolved
        return out

    def test_new_layout_source_tree_stages_the_new_folders(self):
        out = self.stage("/SCRIPTS/RFSUITE/core")
        self.assertTrue(os.path.isfile(os.path.join(out, "SCRIPTS", "TOOLS", "rfsuite.lua")))
        self.assertTrue(os.path.isfile(os.path.join(out, "SCRIPTS", "RFSUITE", "core", "lib", "paths.lua")))
        self.assertFalse(os.path.exists(os.path.join(out, "SCRIPTS", "TOOLS", "rfsuite-core")))
        core = os.path.join(out, "SCRIPTS", "RFSUITE", "core")
        self.assertTrue(any(core.startswith(root) for root in self.i18n_roots), self.i18n_roots)
        self.assertTrue(any(core.startswith(root) for root in self.i18n_resolved_roots), self.i18n_resolved_roots)

    def test_older_source_tree_stages_the_older_folders(self):
        out = self.stage("/SCRIPTS/TOOLS/rfsuite-core")
        self.assertTrue(os.path.isfile(os.path.join(out, "SCRIPTS", "TOOLS", "rfsuite.lua")))
        self.assertTrue(os.path.isfile(os.path.join(out, "SCRIPTS", "TOOLS", "rfsuite-core", "lib", "paths.lua")))
        self.assertFalse(os.path.exists(os.path.join(out, "SCRIPTS", "RFSUITE")))


class CodeFoldersByUseTests(unittest.TestCase):
    NEW = ("SCRIPTS", "RFSUITE", "core")
    OLD = ("SCRIPTS", "TOOLS", "rfsuite-core")

    def test_the_entry_decides(self):
        with tempfile.TemporaryDirectory() as card:
            write(card, "SCRIPTS/TOOLS/rfsuite.lua", 'loadScript("/SCRIPTS/TOOLS/rfsuite-core/lib/require.lua")')
            self.assertEqual(updater.code_folders_by_use(card), (self.OLD, self.NEW))
            write(card, "SCRIPTS/TOOLS/rfsuite.lua", 'loadScript("/SCRIPTS/RFSUITE/core/lib/require.lua")')
            self.assertEqual(updater.code_folders_by_use(card), (self.NEW, self.OLD))

    def test_no_entry_keeps_the_newer_first(self):
        with tempfile.TemporaryDirectory() as card:
            self.assertEqual(updater.code_folders_by_use(card), (self.NEW, self.OLD))


class DropPackagedDataTests(unittest.TestCase):
    def test_no_package_brings_a_data_file_along(self):
        with tempfile.TemporaryDirectory() as stage:
            write(stage, "SCRIPTS/TOOLS/rfsuite.user/preferences.ini", "default")
            write(stage, "SCRIPTS/RFSUITE/user/preferences.lua", "default")
            kept = write(stage, "SCRIPTS/RFSUITE/core/lib/version.lua")
            updater.drop_packaged_data(stage)
            self.assertFalse(os.path.exists(os.path.join(stage, "SCRIPTS", "TOOLS", "rfsuite.user")))
            self.assertFalse(os.path.exists(os.path.join(stage, "SCRIPTS", "RFSUITE", "user")))
            self.assertTrue(os.path.isfile(kept))


class RemovePreviousCodeTests(unittest.TestCase):
    def test_code_of_every_layout_and_entry_bytecode_go_and_data_stays(self):
        with tempfile.TemporaryDirectory() as card:
            for rel in (
                "SCRIPTS/RFSUITE/core/lib/version.lua",
                "SCRIPTS/TOOLS/rfsuite-core/lib/version.lua",
                "SCRIPTS/TOOLS/rfsuite/lib/version.lua",
                "SCRIPTS/TOOLS/rfsuite.luac",
                "SCRIPTS/FUNCTIONS/rfsbg.luac",
                "WIDGETS/rfsuite/main.luac",
                "WIDGETS/rfsuitesvc/main.luac",
            ):
                write(card, rel)
            kept = [
                write(card, "SCRIPTS/RFSUITE/user/preferences.lua"),
                write(card, "SCRIPTS/TOOLS/rfsuite.user/preferences.lua"),
                write(card, "SCRIPTS/TOOLS/rfsuite.lua"),
                write(card, "SCRIPTS/TOOLS/rf2.lua"),
                write(card, "SCRIPTS/TOOLS/rf2.luac"),
                write(card, "WIDGETS/rfsuite/main.lua"),
            ]

            updater.remove_previous_code(card)

            for gone in ("SCRIPTS/RFSUITE/core", "SCRIPTS/TOOLS/rfsuite-core", "SCRIPTS/TOOLS/rfsuite",
                         "SCRIPTS/TOOLS/rfsuite.luac", "SCRIPTS/FUNCTIONS/rfsbg.luac",
                         "WIDGETS/rfsuite/main.luac", "WIDGETS/rfsuitesvc/main.luac"):
                self.assertFalse(os.path.exists(os.path.join(card, *gone.split("/"))), gone)
            for path in kept:
                self.assertTrue(os.path.isfile(path), path)

    def test_a_folder_that_cannot_be_removed_stops_the_install(self):
        with tempfile.TemporaryDirectory() as card:
            write(card, "SCRIPTS/RFSUITE/core/lib/version.lua")
            real = updater.shutil.rmtree

            def refuse(*_args, **_kwargs):
                raise OSError("in use")

            updater.shutil.rmtree = refuse
            try:
                with self.assertRaises(OSError):
                    updater.remove_previous_code(card)
            finally:
                updater.shutil.rmtree = real

    def test_a_card_without_the_suite_is_left_alone(self):
        with tempfile.TemporaryDirectory() as card:
            kept = write(card, "SCRIPTS/TOOLS/other.lua")
            updater.remove_previous_code(card)
            self.assertTrue(os.path.isfile(kept))


class RemoveEntriesNotInTests(unittest.TestCase):
    """A downgrade to a package without the background script or a widget leaves neither behind."""

    NEWER = ("SCRIPTS/FUNCTIONS/rfsbg.lua", "WIDGETS/rfsuite/main.lua", "WIDGETS/rfsuitesvc/main.lua",
             "WIDGETS/rfsuitesvc/app.luac", "TEMPLATES/5.Rotorflight/Rotorflight.lua",
             "TEMPLATES/5.Rotorflight/Rotorflight.luac", "TEMPLATES/5.Rotorflight/Rotorflight.txt",
             "TEMPLATES/5.Rotorflight/Rotorflight.yml", "TEMPLATES/5.Rotorflight/about.txt")
    UNRELATED = ("SCRIPTS/FUNCTIONS/mine.lua", "WIDGETS/Mine/main.lua", "TEMPLATES/1.Personal/mine.yml",
                 "SOUNDS/rf/en/stat/x.wav")

    def card_after(self, staged_files):
        with tempfile.TemporaryDirectory() as card, tempfile.TemporaryDirectory() as stage:
            for rel in self.NEWER + self.UNRELATED:
                write(card, rel)
            for rel in staged_files:
                write(stage, rel)
            updater.remove_entries_not_in(card, stage)
            return sorted(os.path.relpath(os.path.join(dp, f), card).replace(os.sep, "/")
                          for dp, _dn, fn in os.walk(card) for f in fn), os.path.isdir(
                              os.path.join(card, "TEMPLATES", "5.Rotorflight"))

    def test_an_older_package_without_them_removes_them_and_keeps_the_pilots_files(self):
        left, template_folder = self.card_after(["SCRIPTS/TOOLS/rfsuite.lua", "WIDGETS/rfsuite/main.lua"])
        self.assertEqual(left, sorted(self.UNRELATED + ("WIDGETS/rfsuite/main.lua",)))
        self.assertFalse(template_folder)

    def test_a_package_that_carries_them_keeps_them_for_the_copy_to_overwrite(self):
        staged = [rel for rel in self.NEWER if not rel.endswith(".luac")]
        left, template_folder = self.card_after(staged)
        expected = [rel for rel in self.NEWER if rel != "TEMPLATES/5.Rotorflight/Rotorflight.luac"]
        self.assertEqual(left, sorted(tuple(expected) + self.UNRELATED))
        self.assertTrue(template_folder)

    def test_a_card_without_the_suite_is_left_alone(self):
        with tempfile.TemporaryDirectory() as card, tempfile.TemporaryDirectory() as stage:
            for rel in self.UNRELATED:
                write(card, rel)
            updater.remove_entries_not_in(card, stage)
            left = sorted(os.path.relpath(os.path.join(dp, f), card).replace(os.sep, "/")
                          for dp, _dn, fn in os.walk(card) for f in fn)
            self.assertEqual(left, sorted(self.UNRELATED))

    def test_a_folder_named_like_a_suite_file_is_not_removed(self):
        with tempfile.TemporaryDirectory() as card, tempfile.TemporaryDirectory() as stage:
            write(card, "TEMPLATES/5.Rotorflight/about.txt/mine.yml")
            write(card, "SCRIPTS/FUNCTIONS/rfsbg.lua/mine.lua")
            updater.remove_entries_not_in(card, stage)
            self.assertTrue(os.path.isfile(os.path.join(card, "TEMPLATES", "5.Rotorflight", "about.txt", "mine.yml")))
            self.assertTrue(os.path.isfile(os.path.join(card, "SCRIPTS", "FUNCTIONS", "rfsbg.lua", "mine.lua")))

    def test_an_entry_the_package_spells_in_another_case_is_kept(self):
        # The copy has put the package's WIDGETS/RFSuite onto the card's WIDGETS/rfsuite (FAT ignores
        # case); a staging folder on a case-sensitive file system must not make it look absent.
        with tempfile.TemporaryDirectory() as card, tempfile.TemporaryDirectory() as stage:
            widget = write(card, "WIDGETS/rfsuite/main.lua")
            about = write(card, "TEMPLATES/5.Rotorflight/about.txt")
            write(stage, "WIDGETS/RFSuite/main.lua")
            write(stage, "templates/5.rotorflight/About.txt")
            updater.remove_entries_not_in(card, stage)
            self.assertTrue(os.path.isfile(widget))
            self.assertTrue(os.path.isfile(about))

    def test_an_entry_under_any_of_several_spellings_of_a_folder_is_kept(self):
        # Only a case-sensitive staging file system can hold both; the copy merges them on the card.
        # Both arrangements, so the result does not depend on the order the folders are listed in.
        for with_widget, beside in (("widgets", "WIDGETS"), ("WIDGETS", "widgets")):
            with self.subTest(widget_under=with_widget), tempfile.TemporaryDirectory() as card, \
                    tempfile.TemporaryDirectory() as stage:
                write(stage, f"{beside}/Other/main.lua")
                write(stage, f"{with_widget}/rfsuite/main.lua")
                if len(os.listdir(stage)) < 2:
                    self.skipTest("the staging file system ignores case")
                widget = write(card, "WIDGETS/rfsuite/main.lua")
                updater.remove_entries_not_in(card, stage)
                self.assertTrue(os.path.isfile(widget))

    def test_a_staging_folder_that_cannot_be_read_stops_the_cleanup(self):
        with tempfile.TemporaryDirectory() as card, tempfile.TemporaryDirectory() as stage:
            write(stage, "WIDGETS/rfsuite/main.lua")
            widget = write(card, "WIDGETS/rfsuite/main.lua")
            real = updater.os.listdir

            def refuse_stage(path="."):
                if os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(stage))):
                    raise PermissionError("denied")
                return real(path)

            updater.os.listdir = refuse_stage
            try:
                with self.assertRaises(PermissionError):
                    updater.remove_entries_not_in(card, stage)
            finally:
                updater.os.listdir = real
            self.assertTrue(os.path.isfile(widget))


class InstallWorkerOrderTests(unittest.TestCase):
    """A downgrade install that fails part way leaves the card no worse than an install without the cleanup."""

    INSTALLED = ("SCRIPTS/TOOLS/rfsuite.lua", "SCRIPTS/RFSUITE/core/lib/version.lua",
                 "SCRIPTS/RFSUITE/user/preferences.lua")
    ENTRIES = ("SCRIPTS/FUNCTIONS/rfsbg.lua", "WIDGETS/rfsuitesvc/main.lua",
               "TEMPLATES/5.Rotorflight/Rotorflight.lua", "TEMPLATES/5.Rotorflight/about.txt")
    UNRELATED = ("SCRIPTS/FUNCTIONS/mine.lua", "WIDGETS/Mine/main.lua")
    # An older package: no background script, no service widget, no template.
    PACKAGE = ("SCRIPTS/TOOLS/rfsuite.lua", "SCRIPTS/RFSUITE/core/lib/version.lua",
               "SCRIPTS/RFSUITE/core/old_only.lua", "WIDGETS/rfsuite/main.lua")

    def install(self, fail_copy=False):
        """Runs the real install worker on a card with a newer suite; returns (card files, log)."""
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        card = os.path.join(work, "card")
        for rel in self.INSTALLED + self.ENTRIES + self.UNRELATED:
            write(card, rel, "installed")
        package = os.path.join(work, "package.zip")
        with zipfile.ZipFile(package, "w") as zf:
            for rel in self.PACKAGE:
                zf.writestr(rel, "package")

        logs = []
        host = types.SimpleNamespace(
            install_gate=threading.Lock(),
            install_closing=False,
            log=logs.append,
            set_status=lambda _text, is_error=False: None,
            root=types.SimpleNamespace(after=lambda _ms, _fn=None: None),
            progress_bar=types.SimpleNamespace(stop=lambda: None),
            install_btn=types.SimpleNamespace(configure=lambda **_kwargs: None),
        )
        merge = types.MethodType(updater.RFSuiteUpdaterApp._merge_copy_tree, host)

        def merge_or_fail(src, dst):
            if fail_copy:
                raise OSError("card removed")
            merge(src, dst)

        host._merge_copy_tree = merge_or_fail
        updater.RFSuiteUpdaterApp._run_installer_worker(host, card, None, package, False, "en")
        files = {os.path.relpath(os.path.join(dp, f), card).replace(os.sep, "/")
                 for dp, _dn, fn in os.walk(card) for f in fn}
        return files, logs

    def replace(self, name, replacement):
        real = getattr(updater, name)
        setattr(updater, name, replacement)
        self.addCleanup(setattr, updater, name, real)

    @staticmethod
    def refuse(*_args, **_kwargs):
        raise OSError("in use")

    def failed(self, logs):
        return any("Error during installation" in line for line in logs)

    def test_a_downgrade_that_succeeds_removes_the_entries_and_installs_the_package(self):
        files, logs = self.install()
        self.assertFalse(self.failed(logs), logs)
        self.assertEqual(files & set(self.ENTRIES), set())
        self.assertTrue(set(self.PACKAGE) | set(self.UNRELATED) <= files, files)

    def test_a_core_that_cannot_be_removed_leaves_the_entries(self):
        self.replace("remove_previous_code", self.refuse)
        files, logs = self.install()
        self.assertTrue(self.failed(logs), logs)
        self.assertTrue(set(self.INSTALLED) | set(self.ENTRIES) | set(self.UNRELATED) <= files, files)

    def test_a_copy_that_fails_leaves_the_installed_suite_and_the_entries(self):
        files, logs = self.install(fail_copy=True)
        self.assertTrue(self.failed(logs), logs)
        self.assertEqual(files, set(self.INSTALLED) | set(self.ENTRIES) | set(self.UNRELATED))

    def test_an_entry_that_cannot_be_removed_leaves_the_new_package_complete(self):
        self.replace("remove_entries_not_in", self.refuse)
        files, logs = self.install()
        self.assertTrue(self.failed(logs), logs)
        self.assertTrue(set(self.PACKAGE) | set(self.UNRELATED) <= files, files)


if __name__ == "__main__":
    unittest.main()
