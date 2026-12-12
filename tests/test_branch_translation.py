"""What a source-branch install translates: the call shapes and key/fallback rows the suite's own
packager translates (.vscode/scripts/precompile_i18n.py in the suite). A package carries no language
table, so whatever is left in place here shows its English fallback on the radio.

Run from the repository root: python -m unittest discover -s tests
"""

import importlib.util
import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
UPDATER_PATH = os.path.join(HERE, "..", "src", "updater.py")

_spec = importlib.util.spec_from_file_location("updater", UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)

EN = """return {
  app = {
    pages = {
      demo = {
        title = "Title",
        row = "Switch",
        value = "On",
        head = "Section",
        only_english = "Only here",
      },
      other = {
        borrowed = "Borrowed",
      },
    },
    dialogs = {
      save = "Save changes?",
    },
  },
}
"""

DE = """return {
  app = {
    pages = {
      demo = {
        title = "Titel",
        row = "Schalter",
        value = "Ein",
        head = "Abschnitt",
      },
      other = {
        borrowed = "Geliehen",
      },
    },
    dialogs = {
      save = "Speichern?",
    },
  },
}
"""

PAGE_T = 'local pageText = Common.pageT("demo")\n'


class Host(updater.RFSuiteUpdaterApp):
    """The app's own i18n methods, without a window."""

    def __init__(self):
        pass

    def log(self, _message):
        pass


class BranchTranslationTests(unittest.TestCase):
    def translate(self, source, file_name="page.lua"):
        """One Lua source after the two passes a branch install in German runs over it."""
        with tempfile.TemporaryDirectory() as tmp:
            tree = os.path.join(tmp, "tree")
            os.makedirs(tree)
            for name, text in ((os.path.join(tmp, "en.lua"), EN), (os.path.join(tmp, "de.lua"), DE),
                               (os.path.join(tree, file_name), source)):
                with open(name, "w", encoding="utf-8") as f:
                    f.write(text)
            host = Host()
            host._precompile_i18n_dir(tree)
            host._resolve_i18n_dir(tree, os.path.join(tmp, "de.lua"), os.path.join(tmp, "en.lua"), "de")
            with open(os.path.join(tree, file_name), "r", encoding="utf-8") as f:
                return f.read()

    def assertTranslates(self, cases):
        for line, expected in cases:
            with self.subTest(line=line):
                self.assertEqual(self.translate(PAGE_T + line), PAGE_T + expected)

    def test_a_page_text_call_with_a_qualified_or_guarded_i18n_argument(self):
        self.assertTranslates((
            ('x = t(ctx.i18n, "title", "Title")', 'x = "Titel"'),
            ('x = pageText(state.i18n, "title")', 'x = "Titel"'),
            ('x = pageText(ctx and ctx.i18n, "title", "Title")', 'x = "Titel"'),
        ))

    def test_a_page_text_call_with_a_plain_i18n_argument(self):
        self.assertTranslates((
            ('x = t(i18n, "title", "Title")', 'x = "Titel"'),
            ('x = pageText(nil, "title", "Title")', 'x = "Titel"'),
        ))

    def test_a_key_and_fallback_row(self):
        self.assertTranslates((
            ('{ titleKey = "head", titleFallback = "Section" }',
             '{ titleKey = "head", titleFallback = "Abschnitt" }'),
            ('{\n  titleKey = "head",\n  titleFallback = "Section",\n}',
             '{\n  titleKey = "head", titleFallback = "Abschnitt",\n}'),
            ('{ labelKey = "row", labelFallback = "Switch" }',
             '{ labelKey = "row", labelFallback = "Schalter" }'),
            ('{ labelKey = "row", fallback = "Switch" }',
             '{ labelKey = "row", fallback = "Schalter" }'),
            ('{ labelKey = "row", labelFallback = "Switch", valueKey = "value", valueFallback = "On" }',
             '{ labelKey = "row", labelFallback = "Schalter", valueKey = "value", valueFallback = "Ein" }'),
        ))

    def test_a_call_that_borrows_another_pages_key(self):
        self.assertTranslates((
            ('x = Common.t(i18n, "other", "borrowed", "Borrowed")', 'x = "Geliehen"'),
            ('x = Common.t(ctx.i18n, "other", "borrowed")', 'x = "Geliehen"'),
            ('x = Common.t(nil, "other", "borrowed", "Borrowed")', 'x = "Geliehen"'),
        ))

    def test_a_qualified_call_stays_valid_lua(self):
        # The plain t(...) rule must not match inside Common.t(...): that left `Common."..."`, which
        # no Lua parser accepts, so the radio could not load the page at all.
        for line in ('return Common.t(i18n, "other", "borrowed", "Borrowed")',
                     'return Common.t(i18n, key_of(mode), "Borrowed")',
                     'return Other.t(i18n, "other", "borrowed", "Borrowed")',
                     'return Other.tr("app.dialogs.save", "Save changes?")',
                     'return Other. tr("app.dialogs.save", "Save changes?")',
                     'return Other.\n  tr("app.dialogs.save", "Save changes?")',
                     'return obj : tr("app.dialogs.save", "Save changes?")',
                     'return Other. tr and tr("app.dialogs.save") or "Save changes?"',
                     'return Common. t(i18n, "title", "Title")'):
            with self.subTest(line=line):
                self.assertNotRegex(self.translate(PAGE_T + line), re.compile(r'\w\s*[.:]\s*"'))

    def test_a_page_built_by_build_simple_page(self):
        self.assertEqual(
            self.translate('return Common.buildSimplePage(ctx, "demo", "head", "Section", {\n'
                           '  { labelKey = "row", fallback = "Switch" },\n})\n'),
            'return Common.buildSimplePage(ctx, "demo", "head", "Abschnitt", {\n'
            '  { labelKey = "row", fallback = "Schalter" },\n})\n')

    def test_a_tr_call(self):
        for line in ('x = tr("app.dialogs.save", "Save changes?")',
                     'x = tr("app.dialogs.save",\n  "Save changes?")',
                     'x = tr and tr("app.dialogs.save") or "Save changes?"'):
            with self.subTest(line=line):
                self.assertEqual(self.translate(line), 'x = "Speichern?"')

    def test_a_tr_call_after_a_concatenation(self):
        self.assertEqual(self.translate('x = "> "..tr("app.dialogs.save", "Save changes?")'),
                         'x = "> ".."Speichern?"')
        for comment in ("-- Save prompt:", "-- Save prompt.", "-- a.b:c"):
            with self.subTest(comment=comment):
                self.assertEqual(self.translate('x = ' + comment + '\n  tr("app.dialogs.save", "Save changes?")'),
                                 'x = ' + comment + '\n  "Speichern?"')
        self.assertEqual(self.translate('x = Other. -- note\n  tr("app.dialogs.save", "Save changes?")'),
                         'x = Other. -- note\n  tr("app.dialogs.save", "Save changes?")')
        opening, closing = "[" + "[", "]" + "]"  # a level-0 long bracket
        for prefix in ('x = ' + opening + '.--' + closing + ' .. ', 'x = 1. --' + opening + ' note ' + closing + ' .. ',
                       'x = ' + opening + '.--' + closing + ' ..\n  ', 'x = 1. --[=[ note ]=] ..\n  '):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.translate(prefix + 'tr("app.dialogs.save", "Save changes?")'),
                                 prefix + '"Speichern?"')
        self.assertEqual(self.translate('x = "> " .. tr("app.dialogs.save", "Save changes?")'),
                         'x = "> " .. "Speichern?"')

    def test_a_key_only_english_has_shows_the_english_table(self):
        self.assertTranslates((
            ('x = t(ctx.i18n, "only_english", "Fallback of the call")', 'x = "Only here"'),
        ))

    def test_a_key_no_table_has_shows_the_fallback_of_the_call(self):
        # With the characters a tag cannot carry as they are.
        self.assertTranslates((
            ('x = t(ctx.i18n, "nowhere", "A (b), c | d @ e")', 'x = "A (b), c | d @ e"'),
        ))

    def test_a_fallback_that_is_a_tag_already_is_not_nested(self):
        # The resolving pass runs once, so a tag inside a tag would stay on the radio as text. Read off
        # the precompiled source: a key that resolves hides what its fallback looks like.
        with tempfile.TemporaryDirectory() as tree:
            page = os.path.join(tree, "page.lua")
            with open(page, "w", encoding="utf-8") as f:
                f.write(PAGE_T + 'x = t(ctx.i18n, "title", "@i18n(app.pages.demo.title)@")')
            Host()._precompile_i18n_dir(tree)
            with open(page, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), PAGE_T + 'x = "@i18n(app.pages.demo.title)@"')

    def test_without_the_chosen_translation_the_calls_stay(self):
        call = 'return tr("app.dialogs.save", "Save changes?")\n'
        with tempfile.TemporaryDirectory() as tmp:
            repo, out = os.path.join(tmp, "repo"), os.path.join(tmp, "out")
            for rel, text in (("src/main.lua", "-- entry"), ("src/rfsuite/i18n/en.lua", EN),
                              ("src/rfsuite/page.lua", call)):
                path = os.path.join(repo, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            Host()._package_source_tree(repo, out, "de")
            staged = [os.path.join(d, "page.lua") for d, _, files in os.walk(out) if "page.lua" in files]
            self.assertEqual(len(staged), 1)
            with open(staged[0], "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), call)

    def test_a_fallback_with_an_escaped_quote(self):
        # Cut at the escaped quote, the rest of the string would stay behind as invalid Lua. A key no
        # table has shows the fallback as it was written.
        self.assertTranslates((
            (r'{ titleKey = "head", titleFallback = "The \"head\"" }',
             '{ titleKey = "head", titleFallback = "Abschnitt" }'),
            (r'{ labelKey = "row", fallback = "The \"row\"", x = 1 }',
             '{ labelKey = "row", fallback = "Schalter", x = 1 }'),
            (r'{ valueKey = "value", valueFallback = "Say \"yes\"" }',
             '{ valueKey = "value", valueFallback = "Ein" }'),
            (r'{ valueKey = "nowhere", valueFallback = "Say \"yes\"" }',
             r'{ valueKey = "nowhere", valueFallback = "Say \"yes\"" }'),
            (r"{ valueKey = 'nowhere', valueFallback = 'It\'s \\ on\n' }",
             r'{ valueKey = "nowhere", valueFallback = "It' + "'" + r's \\ on\n" }'),
            (r'return buildSimplePage(ctx, "demo", "head", "The \"head\"", {})',
             'return buildSimplePage(ctx, "demo", "head", "Abschnitt", {})'),
            (r'x = t(ctx.i18n, "nowhere", "Say \"yes\"")', r'x = "Say \"yes\""'),
            (r'x = tr and tr("app.dialogs.save") or "Say \"yes\""', 'x = "Speichern?"'),
        ))

    def test_a_qualified_call_behind_a_comment_or_a_string(self):
        # Decided on Lua tokens: a block comment between the qualifier and the call is no token, and
        # neither a long string over several lines nor a quoted bracket hides a qualifier or makes one.
        opening, closing = "[" + "[", "]" + "]"  # a level-0 long bracket
        call = 'tr("app.dialogs.save", "Save changes?")'
        for line in ('return Other. --' + opening + 'note' + closing + ' ' + call,
                     'return obj: --[=[note]=] ' + call,
                     'return Other.\n  --' + opening + ' a\n  b ' + closing + '\n  ' + call,
                     'return Other. --' + opening + 'n' + closing + ' tr and tr("app.dialogs.save") or "Save changes?"'):
            with self.subTest(line=line):
                self.assertEqual(self.translate(line), line)
        line = PAGE_T + 'return Common. --' + opening + 'n' + closing + ' t(i18n, "title", "Title")'
        self.assertEqual(self.translate(line), line)

    def test_a_call_after_a_tag_with_a_quote_in_its_fallback(self):
        # The rules run one after another, and a tag keeps its fallback's quotes unescaped. Read as Lua,
        # that quote would open a string, hide what follows, and decide the next call wrongly.
        first = 'x = {tr and tr("app.dialogs.save") or "Say \\"yes", '
        self.assertEqual(self.translate(first + 'Other.\ntr("app.dialogs.save", "Save changes?")}'),
                         'x = {"Speichern?", Other.\ntr("app.dialogs.save", "Save changes?")}')
        self.assertEqual(self.translate(first + 'tr("app.dialogs.save", "Save changes?")}'),
                         'x = {"Speichern?", "Speichern?"}')
        # Also with a key no table has, which shows the fallback as written.
        self.assertEqual(self.translate('return {tr and tr("missing(key") or \'Say "yes\', '
                                        'tr("app.dialogs.save", "Save changes?")}'),
                         'return {"Say \\"yes", "Speichern?"}')
        # A source string that merely looks like a tag is an ordinary string.
        self.assertEqual(self.translate('return "@i18n(" .. tr("app.dialogs.save", "Save changes?") .. ")@"'),
                         'return "@i18n(" .. "Speichern?" .. ")@"')
        line = 'local x = "@i18n(" .. [=[)@" --' + "[" + '[ ]=]\nreturn '
        self.assertEqual(self.translate(line + 'tr("app.dialogs.save", "Save changes?")'), line + '"Speichern?"')

    def test_a_call_inside_a_string_or_comment_stays_as_written(self):
        # Text, not a call: replacing it would put the tag's quotes into the string.
        opening, closing = "[" + "[", "]" + "]"  # a level-0 long bracket
        for line in ('local label = "Other.tr(\'app.dialogs.save\', \'Save changes?\')"',
                     'local label = "tr(\'app.dialogs.save\', \'Save changes?\')"',
                     "local label = 'tr(\"app.dialogs.save\", \"Save changes?\")'",
                     'local label = ' + opening + ' tr("app.dialogs.save", "Save changes?") ' + closing,
                     'x = 1 -- tr("app.dialogs.save", "Save changes?")',
                     'x = 1 --' + opening + ' tr and tr("app.dialogs.save") or "Save changes?" ' + closing,
                     PAGE_T + "x = 'see t(i18n, \"title\", \"Title\")'"):
            with self.subTest(line=line):
                self.assertEqual(self.translate(line), line)

    def test_a_call_after_a_string_or_comment_that_holds_a_dot(self):
        # The other direction: a '.' or ':' inside a string or comment is no qualifier, so the call is
        # translated, also when a long string spans lines or a short one is continued.
        opening, closing = "[" + "[", "]" + "]"  # a level-0 long bracket
        call = 'tr("app.dialogs.save", "Save changes?")'
        for prefix in ('x = ' + opening + ' a.\n-- b' + closing + ' ..\n  ',
                       'local x = "' + opening + '" .. ' + "'" + closing + "'" + ' .. -- note.\n  ',
                       'local x = "foo\\\n.--bar" ..\n  ',
                       'local x = "a\\z\n  .--b" ..\n  ',
                       "local x = 'it\\'s.' .. -- note :\n  ",
                       'x = f(...) .. ',
                       'x = 0x1p-2 .. 1. .. '):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.translate(prefix + call), prefix + '"Speichern?"')

    def test_a_source_without_translations_is_left_as_it_is(self):
        source = 'local M = {}\nfunction M.t(a) return a end\nlocal at = format("x", "y")\nreturn M\n'
        self.assertEqual(self.translate(source), source)


class LuaTokensTests(unittest.TestCase):
    def significant(self, text):
        return [(kind, text[start:end]) for kind, start, end in updater.lua_tokens(text)
                if kind not in ("space", "comment")]

    def test_the_spans_cover_the_text_without_gaps(self):
        opening, closing = "[" + "[", "]" + "]"
        text = ('#!/usr/bin/lua\nlocal a = { b = "x\\"y", c = ' + "'z'" + ' } -- end\n'
                '--' + opening + ' block\n' + closing + ' s = ' + opening + 'long ]=] ' + closing + '\n'
                '::top:: a.b:c(1.5e+3, 0xFFp-1, ...) .. "open\nx = "a\\z\n  b" --[==[ x ]=] ]==]')
        position = 0
        for _kind, start, end in updater.lua_tokens(text):
            self.assertEqual(start, position)
            self.assertGreater(end, start)
            position = end
        self.assertEqual(position, len(text))

    def test_the_kinds_of_tokens(self):
        opening, closing = "[" + "[", "]" + "]"
        self.assertEqual(self.significant('a.b:c::d..e...f'), [
            ("name", "a"), ("symbol", "."), ("name", "b"), ("symbol", ":"), ("name", "c"),
            ("symbol", "::"), ("name", "d"), ("symbol", ".."), ("name", "e"), ("symbol", "..."), ("name", "f")])
        self.assertEqual(self.significant('1. .5 0x1p-2 1e+5 3..x'), [
            ("number", "1."), ("number", ".5"), ("number", "0x1p-2"), ("number", "1e+5"), ("number", "3.."),
            ("name", "x")])
        self.assertEqual(self.significant('x = [==[ ' + closing + ' ]=] ]==] .. --[ line\n y'), [
            ("name", "x"), ("symbol", "="), ("string", "[==[ " + closing + " ]=] ]==]"), ("symbol", ".."), ("name", "y")])
        self.assertEqual(self.significant('--[==[ a\n' + closing + ' ]==] z'), [("name", "z")])
        self.assertEqual(self.significant('s = "a\\\r\nb" t = "c\\z\r\n   d" u'), [
            ("name", "s"), ("symbol", "="), ("string", '"a\\\r\nb"'), ("name", "t"), ("symbol", "="),
            ("string", '"c\\z\r\n   d"'), ("name", "u")])
        self.assertEqual(self.significant('"open\nx --' + opening + ' unfinished'), [("string", '"open'), ("name", "x")])
        self.assertEqual(self.significant('[' + '=[ unfinished'), [("string", "[=[ unfinished")])
        self.assertEqual(self.significant('\ufeff#!/usr/bin/lua --' + opening + '\nx'), [("name", "x")])
        self.assertEqual(self.significant('"@i18n(" .. f(x) .. ")@"'), [
            ("string", '"@i18n("'), ("symbol", ".."), ("name", "f"), ("symbol", "("), ("name", "x"),
            ("symbol", ")"), ("symbol", ".."), ("string", '")@"')])


if __name__ == "__main__":
    unittest.main()
