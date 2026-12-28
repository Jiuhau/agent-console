import isolation  # noqa: F401  first of all

import re
import unittest
from pathlib import Path

from panel_styles import COMMENT, INSIDE, scoped_style

ROOT = Path(__file__).resolve().parents[1]


def inner(css):
    return scoped_style("demo", css).split("{\n", 1)[1].rsplit("\n}", 1)[0].replace(INSIDE, "~")


class ScopedStyle(unittest.TestCase):
    def test_every_selector_is_held_to_the_inside(self):
        for css, wanted in (
            (".a { color: red }", ".a~ { color: red }"),
            ("#view-demo .a, [data-theme=\"light\"] .b{x:y}", "#view-demo .a~, [data-theme=\"light\"] .b~{x:y}"),
            (".a:hover::before,.b:after{}", ".a:hover~::before,.b~:after{}"),
            (".a:is(.b, .c):not([x=\"{,}\"]) > d{}", ".a:is(.b, .c):not([x=\"{,}\"]) > d~{}"),
            ("/* one, two { */ .a{} /* end */", ".a~{}"),
            (".w-1\\,5 , .md\\:x{}", ".w-1\\,5~ , .md\\:x~{}"),
        ):
            with self.subTest(css):
                self.assertEqual(inner(css), wanted)

    def test_groups_are_entered_and_the_rest_left_alone(self):
        self.assertEqual(inner("@media (max-width: 9px) { .a{x:y} @supports (a:b){ .b{} } }"),
                         "@media (max-width: 9px) { .a~{x:y} @supports (a:b){ .b~{}}}")
        for css in ("@keyframes spin { from { x: y } to { x: z } }", "@font-face{ src: url(a;b{c.woff) }", "@charset \"utf-8\";"):
            with self.subTest(css):
                self.assertEqual(inner(css), css)
        self.assertEqual(inner(".a{ content: \"}\"; .b & { x: y } } .c{}"), ".a~{ content: \"}\"; .b & { x: y } } .c~{}")

    def test_a_broken_file_does_not_get_out(self):
        for css, wanted in (("} .a{}", ".a~{}"), (".a{x:y", ".a~{x:y}"), (".a{x:y}} .b{}", ".a~{x:y} .b~{}"),
                            (".a", ""), ("@media x { .a{", "@media x { .a~{}}"), ('.a{content:"\n} .b{}', '.a~{content:"\n} .b~{}')):
            with self.subTest(css):
                self.assertEqual(inner(css), wanted)

KEYFRAMES = re.compile(r"(@keyframes [\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*)\s*\}")


def rules(css):
    """What each selector of a stylesheet is given, and each animation, without what only holds in a narrow window."""
    css = COMMENT.sub("", css)
    found = {name: [" ".join(body.split())] for name, body in KEYFRAMES.findall(css)}
    css = re.sub(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", KEYFRAMES.sub("", css))
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        for one in re.split(r",(?![^(]*\))", selectors):
            found.setdefault(" ".join(one.split()), []).extend(" ".join(part.split()) for part in body.split(";") if part.strip())
    return found


class BaseStyles(unittest.TestCase):
    """What docs/plugin-contract.md promises plugins is really in the console's own stylesheet, in both themes."""

    def setUp(self):
        self.css = COMMENT.sub("", (ROOT / "ui/styles.css").read_text(encoding="utf-8"))
        # The rules the promised classes are made of, as they were promised. Changing one changes how the pages of every
        # plugin look, so it has to be done in both files, on purpose.
        self.wanted = rules((ROOT / "tests/base-styles.css").read_text(encoding="utf-8"))
        text = (ROOT / "docs/plugin-contract.md").read_text(encoding="utf-8")
        self.promised = re.findall(r"`([^`]+)`", text.split("<!-- base-styles -->")[1].split("<!-- /base-styles -->")[0])

    def test_every_class_and_animation(self):
        names = [n for n in self.promised if re.fullmatch(r"[a-z][A-Za-z-]*", n) and n not in ("time", "renderAgentIcon", "highlightText")]
        self.assertGreater(len(names), 45)
        there = rules(self.css)
        for selector, given in self.wanted.items():
            with self.subTest(selector):
                self.assertEqual(there.get(selector), given)
        for name in names:
            with self.subTest(name):
                self.assertTrue(any(re.search(rf"(\.|@keyframes ){name}(?![\w-])", rule) for rule in self.wanted))

    def test_out_of_the_front_and_under_reduced_motion_nothing_loops(self):
        """One rule in the shell's own sheet, so the pages of every plugin stop too and none of them has to do anything."""
        reduced = re.search(r"@media \(prefers-reduced-motion: reduce\)\s*\{((?:[^{}]*\{[^{}]*\})*)", self.css)
        self.assertTrue(reduced, "系统设了「减少动画」时也不动")
        for text, selectors in ((self.css, ("html.not-in-front *", "html.not-in-front *::before", "html.not-in-front *::after")),
                                (reduced.group(1), ("*", "*::before", "*::after"))):
            for selector in selectors:
                with self.subTest(selector):
                    self.assertIn("animation: none !important", rules(text).get(selector, []))
        # Taken away, not paused: a paused dot can be left at its faintest, where it is hard to make out.
        self.assertNotIn("animation-play-state", self.css)

    def test_every_variable_and_none_left_out(self):
        defined = set(re.findall(r"^\s*(--[a-z0-9-]+):", self.css, re.M))
        self.assertEqual({n for n in self.promised if n.startswith("--")}, defined)


if __name__ == "__main__":
    unittest.main()
