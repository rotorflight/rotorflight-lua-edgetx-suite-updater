"""Every install failure reaches the pilot as a dialog, shown from the Tk event loop.

Run from the repository root: python -m unittest discover -s tests
"""

import ast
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


class Dialogs:
    """Stands in for tkinter.messagebox and records what would have been shown."""

    def __init__(self):
        self.shown = []

    def showerror(self, title, message):
        self.shown.append(("error", title, message))

    def showinfo(self, title, message):
        self.shown.append(("info", title, message))


class InstallFailureDialogTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.card = os.path.join(self.work, "card")
        os.makedirs(self.card)
        self.dialogs = Dialogs()
        self.replace(updater, "messagebox", self.dialogs)

    def replace(self, owner, name, replacement):
        real = getattr(owner, name)
        setattr(owner, name, replacement)
        self.addCleanup(setattr, owner, name, real)

    def run_install(self, package):
        """Runs the install worker, then the callbacks it queued, in order, as the event loop would."""
        queued = []
        state = {"button": "disabled", "bar": "running"}
        host = types.SimpleNamespace(
            install_gate=threading.Lock(),
            install_closing=False,
            log=lambda _message: None,
            set_status=lambda _text, is_error=False: None,
            root=types.SimpleNamespace(after=lambda _ms, fn=None: queued.append(fn)),
            progress_bar=types.SimpleNamespace(stop=lambda: state.update(bar="stopped")),
            install_btn=types.SimpleNamespace(configure=lambda **kw: state.update(button=kw.get("state"))),
            _check_installed_version=lambda _root: None,
        )
        host._merge_copy_tree = types.MethodType(updater.RFSuiteUpdaterApp._merge_copy_tree, host)
        host._install_finished = types.MethodType(updater.RFSuiteUpdaterApp._install_finished, host)
        updater.RFSuiteUpdaterApp._run_installer_worker(host, self.card, None, package, False, "en")
        for callback in queued:
            callback()  # a callback that raises fails the test, as it would lose the dialog
        return state

    def package(self, entries):
        path = os.path.join(self.work, "package.zip")
        with zipfile.ZipFile(path, "w") as zf:
            for rel in entries:
                zf.writestr(rel, "package")
        return path

    def test_a_failed_install_shows_an_error_dialog_with_the_cause(self):
        state = self.run_install(self.package(["README.txt"]))
        self.assertEqual(len(self.dialogs.shown), 1, self.dialogs.shown)
        kind, title, message = self.dialogs.shown[0]
        self.assertEqual((kind, title), ("error", "Installation Failed"))
        self.assertIn("Invalid package structure", message)
        self.assertEqual(state, {"button": "normal", "bar": "stopped"})

    def test_a_package_that_is_no_zip_shows_an_error_dialog(self):
        path = os.path.join(self.work, "package.zip")
        with open(path, "w") as f:
            f.write("not a zip")
        self.run_install(path)
        self.assertEqual([d[0] for d in self.dialogs.shown], ["error"])
        self.assertTrue(self.dialogs.shown[0][2])

    def test_no_temporary_folder_shows_an_error_dialog_and_frees_the_button(self):
        def refuse(*_args, **_kwargs):
            raise OSError("no space for a temporary folder")

        self.replace(tempfile, "mkdtemp", refuse)
        state = self.run_install(self.package(["SCRIPTS/TOOLS/rfsuite.lua"]))
        self.assertEqual(self.dialogs.shown,
                         [("error", "Installation Failed",
                           "no space for a temporary folder\n\n" + updater.CARD_UNCHANGED)])
        self.assertEqual(state, {"button": "normal", "bar": "stopped"})

    def test_an_error_without_text_still_names_itself(self):
        def refuse(*_args, **_kwargs):
            raise MemoryError()

        self.replace(tempfile, "mkdtemp", refuse)
        self.run_install(self.package(["SCRIPTS/TOOLS/rfsuite.lua"]))
        self.assertEqual(self.dialogs.shown, [("error", "Installation Failed", "MemoryError\n\n" + updater.CARD_UNCHANGED)])

    def test_a_successful_install_shows_the_success_dialog(self):
        self.run_install(self.package(["SCRIPTS/TOOLS/rfsuite.lua", "SCRIPTS/RFSUITE/core/main.lua"]))
        self.assertEqual([d[0] for d in self.dialogs.shown], ["info"])
        self.assertTrue(os.path.isfile(os.path.join(self.card, "SCRIPTS", "TOOLS", "rfsuite.lua")))


class HandlerNameInClosureTests(unittest.TestCase):
    """Python deletes an `except ... as name` binding when the block ends; a closure created in the
    block that reads it raises NameError when it runs later, for example from root.after."""

    def test_no_closure_in_an_except_block_reads_the_exception_name(self):
        with open(UPDATER_PATH, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
        offenders = []
        for handler in ast.walk(tree):
            if not isinstance(handler, ast.ExceptHandler) or not handler.name:
                continue
            for statement in handler.body:
                for node in ast.walk(statement):
                    if not isinstance(node, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    # The body only: a default value (`lambda e=e: ...`) is read when the closure is made.
                    body = node.body if isinstance(node.body, list) else [node.body]
                    for inner in (n for part in body for n in ast.walk(part)):
                        if isinstance(inner, ast.Name) and inner.id == handler.name:
                            offenders.append(f"line {inner.lineno}: '{handler.name}'")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
