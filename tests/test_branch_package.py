"""What a source-branch install stages beside the code: widgets, function scripts, templates,
announcement folders and the build identity, as the suite's own packager stages them.

Run from the repository root: python -m unittest discover -s tests
"""

import importlib.util
import os
import re
import shutil
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
UPDATER_PATH = os.path.join(HERE, "..", "src", "updater.py")

_spec = importlib.util.spec_from_file_location("updater", UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)


def write(root, rel, text="x"):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


def read(root, rel):
    with open(os.path.join(root, *rel.split("/")), "r", encoding="utf-8") as f:
        return f.read()


class Host(updater.RFSuiteUpdaterApp):
    """The app's own staging and i18n methods, without a window."""

    def __init__(self):
        pass

    def log(self, _message):
        pass


def source_tree(repo, version_patch="1"):
    write(repo, "src/main.lua", "-- entry")
    write(repo, "src/rfsuite/lib/paths.lua", 'return {\n  core = "/SCRIPTS/RFSUITE/core",\n}\n')
    write(repo, "src/rfsuite/lib/version.lua", "M.MAJOR = 0\nM.MINOR = 3\nM.PATCH = %s\n" % version_patch)
    write(repo, "src/rfsuite/i18n/init.lua", "return {}")
    write(repo, "src/rfsuite/i18n/en.lua", 'return {\n  templates = {\n    rotorflight = {\n'
                                           '      about = "A model for Rotorflight",\n    },\n  },\n}\n')
    write(repo, "src/widgets/rfsuite/main.lua", "-- dashboard")
    write(repo, "src/widgets/rfsuitesvc/main.lua", "-- service")
    write(repo, "src/functions/rfsbg.lua", "-- background")
    write(repo, "src/functions/notes.txt", "not a script")
    write(repo, "src/templates/5.Rotorflight/Rotorflight.yml", "header: {}")
    write(repo, "src/templates/5.Rotorflight/Rotorflight.lua", 'local s = "@i18n(templates.rotorflight.about)@"')
    write(repo, "src/templates/5.Rotorflight/about.txt", "@i18n(templates.rotorflight.about)@\n")
    for pack in ("en", "de"):
        for sub in ("evt", "inflight"):
            write(repo, f"src/rfsuite/audio/{pack}/default/{sub}/a.wav")


class BranchPackageTests(unittest.TestCase):
    def stage(self, version_patch="1"):
        repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        source_tree(repo, version_patch)
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        Host()._package_source_tree(repo, out, "en")
        return out

    def assertStaged(self, out, rel):
        self.assertTrue(os.path.isfile(os.path.join(out, *rel.split("/"))), rel)

    def test_every_widget_directory_is_staged(self):
        out = self.stage()
        self.assertStaged(out, "WIDGETS/rfsuite/main.lua")
        self.assertStaged(out, "WIDGETS/rfsuitesvc/main.lua")

    def test_function_scripts_are_staged_flat(self):
        out = self.stage()
        self.assertStaged(out, "SCRIPTS/FUNCTIONS/rfsbg.lua")
        self.assertFalse(os.path.exists(os.path.join(out, "SCRIPTS", "FUNCTIONS", "notes.txt")))

    def test_templates_are_staged_and_resolved(self):
        out = self.stage()
        self.assertStaged(out, "TEMPLATES/5.Rotorflight/Rotorflight.yml")
        self.assertEqual(read(out, "TEMPLATES/5.Rotorflight/about.txt"), "A model for Rotorflight\n")
        self.assertEqual(read(out, "TEMPLATES/5.Rotorflight/Rotorflight.lua"), 'local s = "A model for Rotorflight"')

    def test_inflight_announcements_are_staged(self):
        out = self.stage()
        for pack in ("en", "de"):
            self.assertStaged(out, f"SOUNDS/rf/{pack}/evt/a.wav")
            self.assertStaged(out, f"SOUNDS/rf/{pack}/inflight/a.wav")

    def test_the_build_identity_names_the_version_and_follows_the_sources(self):
        first = read(self.stage("1"), "SCRIPTS/RFSUITE/core/build.txt")
        again = read(self.stage("1"), "SCRIPTS/RFSUITE/core/build.txt")
        other = read(self.stage("2"), "SCRIPTS/RFSUITE/core/build.txt")
        self.assertRegex(first, r"^[0-9a-f]{16}-0\.3\.1\n$")
        self.assertEqual(first, again)
        self.assertNotEqual(first.split("-")[0], other.split("-")[0])


# The shape of the suite's lib/system_locale.lua: the languages it announces in, the language the
# package was baked for, and the package language the audio lookup falls back to.
PACKAGE_LANGUAGE = """local M = {}
local function normalizeLanguage(value)
  local text = string.lower(tostring(value or ""))
  if text == "de" then return "de" end
  if text == "en" then return "en" end
  return nil
end
local BAKED = "@i18n_language@"
function M.packageLanguage()
  return normalizeLanguage(BAKED) or "en"
end
return M
"""


class SoundPackTests(unittest.TestCase):
    """One pack per archive where the tree falls back to the package's pack, both packs otherwise."""

    def stage(self, lang, fallback, drop_pack=None, extra_pack=None, drop_translation=None, pack_files=None):
        repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        source_tree(repo)
        for translation in ("de", "fr"):
            if translation != drop_translation:
                shutil.copy2(os.path.join(repo, "src", "rfsuite", "i18n", "en.lua"),
                             os.path.join(repo, "src", "rfsuite", "i18n", f"{translation}.lua"))
        if extra_pack:
            write(repo, f"src/rfsuite/audio/{extra_pack}/default/evt/a.wav")
        if drop_pack:
            shutil.rmtree(os.path.join(repo, "src", "rfsuite", "audio", drop_pack))
        if pack_files:
            # Replace one pack with exactly these files (paths below the language folder).
            pack, files = pack_files
            shutil.rmtree(os.path.join(repo, "src", "rfsuite", "audio", pack))
            for rel in files:
                if rel.endswith("/"):
                    os.makedirs(os.path.join(repo, "src", "rfsuite", "audio", pack, *rel.strip("/").split("/")))
                else:
                    write(repo, f"src/rfsuite/audio/{pack}/{rel}")
        if fallback:
            write(repo, "src/rfsuite/lib/system_locale.lua", PACKAGE_LANGUAGE)
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        self.out = out
        Host()._package_source_tree(repo, out, lang)
        sounds = os.path.join(out, "SOUNDS", "rf")
        return sorted(d for d in os.listdir(sounds) if os.path.isdir(os.path.join(sounds, d)))

    def fallback_of_staged_tree(self):
        """The package language the staged system_locale.lua falls back to, read off the staged file."""
        text = read(self.out, "SCRIPTS/RFSUITE/core/lib/system_locale.lua")
        baked = re.search(r'local BAKED = "([^"]*)"', text).group(1)
        announced = set(re.findall(r'if text == "([a-z]+)" then return', text))
        return baked if baked in announced else "en"

    def test_the_staged_pack_is_the_one_the_staged_tree_falls_back_to(self):
        for lang in ("en", "de", "fr"):
            staged = self.stage(lang, fallback=True)
            self.assertEqual(staged, [self.fallback_of_staged_tree()], lang)
        # A pack for a language the tree does not recognise is not the one it announces in.
        staged = self.stage("fr", fallback=True, extra_pack="fr")
        self.assertEqual(staged, [self.fallback_of_staged_tree()], "fr with its own pack")
        self.assertEqual(staged, ["en"])

    def test_without_the_chosen_translation_both_packs_are_staged(self):
        staged = self.stage("de", fallback=True, drop_translation="de")
        self.assertEqual(staged, ["de", "en"])
        text = read(self.out, "SCRIPTS/RFSUITE/core/lib/system_locale.lua")
        self.assertIn('local BAKED = "@i18n_language@"', text)

    def test_a_language_the_tree_announces_in_without_its_pack_is_refused(self):
        with self.assertRaises(RuntimeError) as refused:
            self.stage("de", fallback=True, drop_pack="de")
        self.assertIn("no 'de' sound pack", str(refused.exception))
        self.assertIn("a sound pack for (en)", str(refused.exception))
        self.assertEqual(os.listdir(self.out), [])

    def test_a_language_announced_in_english_without_the_english_pack_is_refused(self):
        with self.assertRaises(RuntimeError) as refused:
            self.stage("fr", fallback=True, drop_pack="en", extra_pack="fr")
        self.assertIn("announces in 'en' when installed in 'fr'", str(refused.exception))
        self.assertIn("a sound pack for (de)", str(refused.exception))
        self.assertEqual(os.listdir(self.out), [])

    def test_the_same_tree_installs_in_english(self):
        self.assertEqual(self.stage("en", fallback=True, drop_pack="de"), ["en"])
        self.assertEqual(self.fallback_of_staged_tree(), "en")

    def test_a_pack_that_stages_no_file_is_refused(self):
        hollow = (
            ("de", ["default/README.txt"]),                        # only a README in default
            ("de", ["README.txt"]),                                # only a README, no default
            ("de", ["default/evt/"]),                              # a category folder without a file
            ("de", ["default/", "evt/a.wav"]),                     # an empty default hides the filled folder
            ("en", ["default/notes/a.wav"]),                       # a file outside the staged categories
        )
        for pack, files in hollow:
            with self.subTest(pack=pack, files=files):
                with self.assertRaises(RuntimeError) as refused:
                    self.stage(pack, fallback=True, pack_files=(pack, files))
                self.assertIn(f"no '{pack}' sound pack", str(refused.exception))
                self.assertEqual(os.listdir(self.out), [])

    def test_the_offered_packs_are_the_ones_that_stage_files(self):
        with self.assertRaises(RuntimeError) as refused:
            self.stage("fr", fallback=True, pack_files=("en", ["default/README.txt"]))
        self.assertIn("a sound pack for (de)", str(refused.exception))

    def test_a_filled_pack_installs_in_either_layout(self):
        for files in (["default/evt/a.wav"], ["evt/a.wav"], ["default/inflight/deep/a.wav"]):
            with self.subTest(files=files):
                self.assertEqual(self.stage("de", fallback=True, pack_files=("de", files)), ["de"])
                sounds = os.path.join(self.out, "SOUNDS", "rf", "de")
                staged = [f for _, _, fs in os.walk(sounds) for f in fs]
                self.assertEqual(staged, ["a.wav"])

    def test_the_announced_languages_are_read_from_normalize_language(self):
        with tempfile.TemporaryDirectory() as core:
            write(core, "lib/system_locale.lua", PACKAGE_LANGUAGE)
            self.assertEqual(updater.announced_languages(core), {"de", "en"})
            spread = PACKAGE_LANGUAGE.replace('if text == "de" then return "de" end',
                                              'if text == "de" then\n    return "de"\n  end')
            self.assertNotEqual(spread, PACKAGE_LANGUAGE)
            write(core, "lib/system_locale.lua", spread)
            self.assertEqual(updater.announced_languages(core), {"de", "en"})
            write(core, "lib/system_locale.lua", PACKAGE_LANGUAGE.replace("normalizeLanguage", "normalise"))
            self.assertEqual(updater.announced_languages(core), set())

    def test_a_tree_with_the_fallback_stages_the_chosen_language_only(self):
        self.assertEqual(self.stage("de", fallback=True), ["de"])
        self.assertEqual(self.stage("en", fallback=True), ["en"])

    def test_a_language_without_its_own_pack_gets_the_english_one(self):
        self.assertEqual(self.stage("fr", fallback=True), ["en"])

    def test_an_older_tree_keeps_both_packs(self):
        self.assertEqual(self.stage("de", fallback=False), ["de", "en"])

    def test_only_a_real_definition_counts(self):
        with tempfile.TemporaryDirectory() as core:
            write(core, "lib/system_locale.lua", "-- function M.packageLanguage() is planned\n")
            self.assertEqual(updater.sound_packs_to_stage(core, core, "de"), ["en", "de"])
            write(core, "lib/system_locale.lua", "M.packageLanguage = function()\n  return nil\nend\n")
            os.makedirs(os.path.join(core, "de"))
            self.assertEqual(updater.sound_packs_to_stage(core, core, "de"), ["de"])

    def test_a_definition_inside_a_long_comment_does_not_count(self):
        with tempfile.TemporaryDirectory() as core:
            os.makedirs(os.path.join(core, "de"))
            opening, closing = "--[" + "[", "]" + "]"  # the level-0 form, the most common one
            for text in (opening + "\nfunction M.packageLanguage()\nend\n" + closing + "\n",
                         "--[==[\nM.packageLanguage = function() end\n]==]\n"):
                write(core, "lib/system_locale.lua", text)
                self.assertEqual(updater.sound_packs_to_stage(core, core, "de"), ["en", "de"], text)
            write(core, "lib/system_locale.lua", "--[=[ a note ]=]\nfunction M.packageLanguage()\nend\n")
            self.assertEqual(updater.sound_packs_to_stage(core, core, "de"), ["de"])

    def test_a_definition_inside_a_long_string_does_not_count(self):
        with tempfile.TemporaryDirectory() as core:
            os.makedirs(os.path.join(core, "de"))
            opening, closing = "[" + "[", "]" + "]"  # the level-0 form
            for text in ("local example = " + opening + "\nfunction M.packageLanguage() end\n" + closing + "\n",
                         "local example = [=[\nM.packageLanguage = function() end\n]=]\n"):
                write(core, "lib/system_locale.lua", text)
                self.assertEqual(updater.sound_packs_to_stage(core, core, "de"), ["en", "de"], text)
            write(core, "lib/system_locale.lua", "local note = [=[ text ]=]\nfunction M.packageLanguage()\nend\n")
            self.assertEqual(updater.sound_packs_to_stage(core, core, "de"), ["de"])


if __name__ == "__main__":
    unittest.main()
