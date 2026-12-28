import isolation  # noqa: F401  first of all

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The programs whose pages this console was first written for, and those pages. The console knows none of them; only
# the source list (plugins/sources.json) names some.
PAGES = "quota|workbench|dispatch|emulators|billing|memory|ai-access|herdwarden|status|map|access"
NAMED = re.compile("|".join((
    r"herdr|herdwarden|emuwarden|ai-access|workbench|billing",
    r"(?<![A-Za-z])(?:quota|dispatch|emulators|memory)(?![A-Za-z])",
    r"额度|工作台|派活|模拟器|接入|订阅|共用记忆",
    # status, map and access are everyday words in code, so those only where something is picked by its name.
    rf"""["'`#-](?:view|state)-(?:{PAGES})\b""",
    rf"""(["'`])(?:{PAGES})\1""",
    rf"[{{,]\s*(?:{PAGES})\s*:",
    rf"\b(?:metas|instances|failures|placed|extensions|pages|plugins)\.(?:{PAGES})\b(?!\()",
    rf"""\bdata-[\w-]+=["'\\]*(?:{PAGES})\b""",
    rf"(?<!\|)\|(?:{PAGES})\b|\b(?:{PAGES})\|(?!\|)",
)), re.I)
# What is not a page: the fields of the accounts that `GET /accounts` answers with (docs/plugin-contract.md) and what is
# said about them, the ARIA role, a reason WebView2 gives for a crash.
OTHER = re.compile(r"""\ba\.(?:quota|dispatch)\b|\.get\("quota"\)|\bquota ?=(?!=)|\bin quota\[|, quota\]|\? quota \|\| '额度未知'|\bai-quota\b"""
                   r"""|"dispatch", "mode", "blocked"|'派活停用'|role="[^>]*|"out-of-memory\"""")


def named(line):
    return NAMED.search(OTHER.sub("", line))


class NoPluginNames(unittest.TestCase):
    def test_the_console_names_no_plugin_and_no_page_of_one(self):
        files = [*ROOT.glob("*.py"), *ROOT.glob("*.pyw"), *(p for p in (ROOT / "ui").iterdir() if p.is_file())]
        self.assertGreater(len(files), 15)
        for file in files:
            for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(named(line), f"{file.name}:{number} {line.strip()[:120]}")

    def test_the_ways_to_name_one_are_seen(self):
        for line in ("const ORDER = { quota: 1 };", "const ORDER = { map: 1 };", "{ a: 1, status: 2 }", "metas.memory", "metas.access.state",
                     "/^(quota|map)$/", "/^(status|other)$/", "<i data-nav-alert=access>", '<i data-nav-alert="map">', "if (page === 'status')",
                     "#view-map .a {", "getElementById('state-access')", "title === '额度'", "// 工作台自己画", "page == \"dispatch\"",
                     "openHerdr()", "Herdwarden", "EmuWarden", "a.quota || 'quota'"):
            with self.subTest(line):
                self.assertTrue(named(line))

    def test_everyday_code_is_not(self):
        for line in ("res.status", "if status == 200:", "rows.map(function (a) {", "pages.map(draw)", "a.status || b", '.status-pill .dot {', "*map(str, x)"):
            with self.subTest(line):
                self.assertIsNone(named(line))


if __name__ == "__main__":
    unittest.main()
