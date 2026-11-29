"""Issue #38: the design's own style, part by part, not only the properties of the QA's @expect lines (standard library
only). Run from the repository root:
    python3 -I -m unittest discover -s tests

A UI check maps each part it builds to an element of the design package's own page (t.designStyle). The page is drawn
offline, the computed style of both elements read, and a property that differs from the drawing fails the check,
whether an @expect line names it or not, unless the script gives it a reason (library, accessibility, human). The UI
reviewer decides every mapped part in its `## Design` table. The browser test needs Node and the factory's Playwright,
and is skipped without them.
"""

import http.server
import json
import os
import shutil
import subprocess
import threading
import unittest

from test_security import ROOT, fx, load_json, write
from test_design_measure import DesignCase, NODE, node_modules

LABEL = {"font-family": "Inter, sans-serif", "font-size": "11px", "font-weight": "500", "line-height": "16px",
         "letter-spacing": "0.66px", "text-transform": "uppercase", "color": "rgb(107, 114, 128)",
         "background-color": "rgba(0, 0, 0, 0)", "border-top-width": "0px", "border-top-style": "none",
         "border-top-color": "rgb(107, 114, 128)", "padding-top": "8px", "padding-left": "12px",
         "box-shadow": "none", "transform": "none", "width": "200px", "height": "16px", "__root_font_size": "16px"}


def report(app=None, design=None, expect=None, allow=None, **entry):
    """A UI report with one t.designStyle entry of one part, the sidebar's group label."""
    part = {"part": "sidebar group label", "design": ".nav-group .label", "app": ".menu-group-title",
            "designStyle": dict(LABEL, **(design or {})), "appStyle": dict(LABEL, **(app or {})),
            "designCount": 1, "appCount": 1, "expect": expect or {}, "allow": allow or {}}
    e = dict({"file": "Components.html", "package": "v0.2", "parts": [part]}, **entry)
    return {"steps": [{"name": "AC1", "ok": True}], "shots": [], "console": [], "requests": [], "a11y": [],
            "design": [], "design_style": [e]}


class SameValueTest(unittest.TestCase):
    """Values are normalised the way the auto test's comparer reads them."""

    def test_colours(self):
        self.assertTrue(fx.style_same("color", "rgb(31, 111, 235)", "#1F6FEB"))
        self.assertTrue(fx.style_same("color", "rgb(31, 111, 235)", "rgb(32, 112, 235)"))  # within 2 of r+g+b
        self.assertFalse(fx.style_same("color", "rgb(31, 111, 235)", "rgb(31, 111, 240)"))
        self.assertTrue(fx.style_same("background-color", "rgba(0, 0, 0, 0)", "transparent"))
        self.assertTrue(fx.style_same("background-color", "rgba(255, 0, 0, 0)", "rgba(0, 0, 0, 0)"))
        self.assertTrue(fx.style_same("color", "color(srgb 1 1 1)", "#fff"))
        self.assertFalse(fx.style_same("color", "rgba(0, 0, 0, 0.5)", "rgb(0, 0, 0)"))

    def test_lengths(self):
        self.assertTrue(fx.style_same("padding-top", "8px", "8.4px"))
        self.assertFalse(fx.style_same("padding-top", "8px", "9px"))
        self.assertTrue(fx.style_same("width", "200px", "200.9px"))  # a pixel for sizes
        self.assertFalse(fx.style_same("width", "200px", "202px"))
        self.assertTrue(fx.style_same("margin-top", "0", "0px"))
        self.assertTrue(fx.style_same("letter-spacing", "normal", "0px"))
        self.assertTrue(fx.style_same("letter-spacing", "0.06em", "0.66px", {"em": 11}, {"em": 11}))
        self.assertTrue(fx.style_same("font-size", "0.75rem", "12px", {"rem": 16}, {}))
        self.assertTrue(fx.style_same("line-height", "1.5", "21px", {"em": 14}, {}))
        self.assertTrue(fx.style_same("padding", "4px 8px", "4px 8px 4px 8px"))

    def test_words(self):
        self.assertTrue(fx.style_same("font-family", '"Inter", system-ui', "inter, sans-serif"))
        self.assertFalse(fx.style_same("font-family", "Inter", "Roboto"))
        self.assertTrue(fx.style_same("font-weight", "bold", "700"))
        self.assertFalse(fx.style_same("font-weight", "500", "400"))
        self.assertTrue(fx.style_same("transform", "matrix(1, 0, 0, 1, 0, 0)", "none"))
        self.assertTrue(fx.style_same("text-align", "start", "left"))
        self.assertTrue(fx.style_same("box-shadow", "rgba(0, 0, 0, 0.1) 0px 1px 2px 0px",
                                      "rgba(0, 0, 0, 0.1) 0px 1px 2px 0px"))
        self.assertFalse(fx.style_same("box-shadow", "rgba(0, 0, 0, 0.1) 0px 1px 2px 0px", "none"))
        self.assertTrue(fx.style_same("background-image", 'url("file:///pkg/img/a.png")', 'url("http://app/x/a.png")'))


class JudgedTest(DesignCase):
    def judge(self, rep_):
        return fx.ui_judge(self.f.ctx(), json.loads(json.dumps(rep_)))

    def test_matching_parts_pass(self):
        rep_ = self.judge(report())
        self.assertEqual(rep_["blocking"], [])
        self.assertEqual([r["level"] for r in fx.design_style_results(rep_)], ["OK"])

    def test_a_property_the_qa_left_out_of_expect_still_fails(self):
        rep_ = self.judge(report(app={"font-weight": "400"},
                                 expect={"font-size": "11px", "letter-spacing": "0.06em", "color": "#6B7280"}))
        self.assertEqual(len(rep_["blocking"]), 1, rep_["blocking"])
        b = rep_["blocking"][0]
        self.assertIn("sidebar group label", b)
        self.assertIn("font-weight", b)
        self.assertIn("design 500, app 400", b)
        self.assertIn("not in @expect", b)
        md = fx.ui_markdown(rep_)
        self.assertTrue(md.startswith("UI CHECK: FAIL"))
        self.assertIn("## Design style", md)
        self.assertIn("| font-weight | 500 | 400 |  | differs |", md)

    def test_an_expect_line_the_app_misses_fails(self):
        rep_ = self.judge(report(app={"color": "rgb(75, 85, 99)"}, expect={"color": "#6B7280"}))
        self.assertTrue(any("color" in b and "an @expect line" in b for b in rep_["blocking"]), rep_["blocking"])
        self.assertIn("#6B7280", fx.ui_markdown(rep_))

    def test_a_recorded_reason_exempts(self):
        rep_ = self.judge(report(app={"font-family": "Roboto"},
                                 allow={"font-family": "library: the menu component sets its own font"}))
        self.assertEqual(rep_["blocking"], [])
        self.assertTrue(any("exempt: library: the menu component" in n for n in rep_["notes"]), rep_["notes"])
        self.assertEqual([r["level"] for r in fx.design_style_results(rep_)], ["MINOR"])
        self.assertTrue(fx.ui_markdown(rep_).startswith("UI CHECK: PASS"))

    def test_a_reason_covers_the_longhands(self):
        rep_ = self.judge(report(app={"padding-top": "10px", "padding-left": "16px"},
                                 allow={"padding": "accessibility: a target of 32px at least"}))
        self.assertEqual(rep_["blocking"], [])

    def test_a_reason_of_another_kind_does_not_exempt(self):
        rep_ = self.judge(report(app={"font-weight": "400"}, allow={"font-weight": "looks fine"}))
        self.assertEqual(len(rep_["blocking"]), 1)
        self.assertIn("does not exempt it", rep_["blocking"][0])
        self.assertIn("looks fine", rep_["blocking"][0])

    def test_a_reason_for_nothing_is_a_note(self):
        rep_ = self.judge(report(allow={"height": "human: kept as is"}))
        self.assertEqual(rep_["blocking"], [])
        self.assertTrue(any("does not differ" in n for n in rep_["notes"]))

    def test_the_drawing_against_its_own_expect_is_for_the_design_side(self):
        rep_ = self.judge(report(design={"padding-left": "16px"}, expect={"padding-left": "12px"}))
        self.assertEqual(rep_["blocking"], [])
        self.assertTrue(any("its @expect says 12px" in n for n in rep_["notes"]), rep_["notes"])
        self.assertEqual([r["level"] for r in fx.design_style_results(rep_)], ["MINOR"])

    def test_a_border_not_drawn_keeps_no_colour(self):
        rep_ = self.judge(report(app={"border-top-color": "rgb(255, 0, 0)"}))
        self.assertEqual(rep_["blocking"], [])

    def test_a_part_that_is_not_there_fails(self):
        rep_ = report()
        part = rep_["design_style"][0]["parts"][0]
        part.pop("appStyle")
        part["appCount"] = 0
        rep_ = self.judge(rep_)
        self.assertTrue(any("nothing in the app matches `.menu-group-title`" in b for b in rep_["blocking"]))

    def test_a_page_not_in_the_package_fails(self):
        rep_ = self.judge(report(missingFile="no design package of this run has the page Componets.html"))
        self.assertTrue(any("Componets.html" in b for b in rep_["blocking"]))

    def test_no_package_is_a_note(self):
        rep_ = self.judge({"steps": [], "shots": [], "console": [], "requests": [], "a11y": [], "design": [],
                           "design_style": [{"file": "Components.html", "parts": [], "noPackage": True,
                                             "notComparable": "no design package in this run"}]})
        self.assertEqual(rep_["blocking"], [])
        self.assertTrue(any("not compared" in n for n in rep_["notes"]))

    def test_the_real_desktop_app_is_not_compared_again(self):
        rep_ = self.judge(report(skipped="compared in the browser run"))
        self.assertEqual(rep_["blocking"], [])
        self.assertEqual(fx.design_style_results(rep_), [])


class ReviewerDecidesEveryPartTest(DesignCase):
    def reports(self, rep_):
        path = os.path.join(self.tmp, "ui-report.json")
        write(path, json.dumps(rep_))
        return fx.design_measured([path])

    def test_every_mapped_part_is_measured(self):
        self.assertEqual(self.reports(report()), {"sidebar group label": "OK"})
        self.assertEqual(self.reports(report(app={"font-weight": "400"})), {"sidebar group label": "BAD"})

    def test_the_table_answers_each_part(self):
        measured = self.reports(report(app={"font-family": "Roboto"}, allow={"font-family": "library: menu font"}))
        problems, _ = fx.design_table_problems("## Design\n| Screen | Same data | Measured | Decision |\n|---|---|---|---|\n"
                                               "| PD-6 | yes | OK | ok |\n", measured)
        self.assertTrue(any("sidebar group label" in p for p in problems), problems)
        problems, code = fx.design_table_problems(
            "## Design\n| Screen | Same data | Measured | Decision |\n|---|---|---|---|\n"
            "| sidebar group label | yes | MINOR | ok |\n", measured)
        self.assertEqual(problems, [])
        self.assertFalse(code)

    def test_the_answer_of_fx_lists_the_parts(self):
        rep_ = fx.ui_judge(self.f.ctx(), report(app={"font-weight": "400"}))
        s = fx.design_summary(rep_)
        self.assertEqual(s[0]["part"], "sidebar group label")
        self.assertEqual(s[0]["level"], "BAD")
        self.assertIn("font-weight: design 500, app 400", s[0]["differs"])


class SetupTest(DesignCase):
    def test_the_drawings_need_no_auto_test_repository(self):
        pkg = self.job_package()
        env_d, tmp, info = fx.design_setup(self.f.ctx(), self.f.job())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertTrue(info["why"])  # t.design cannot measure without the auto test repository
        setup = load_json(env_d["FACTORY_UI_DESIGN"])
        self.assertEqual([d["dir"] for d in setup["drawings"]], [pkg])
        self.assertIn("font-weight", setup["style_props"])
        self.assertIn("box-shadow", setup["style_props"])

    def test_the_prompt_line_says_how(self):
        self.job_package()
        line = fx.design_line(self.f.ctx(), self.f.job())
        self.assertIn("t.designStyle(", line)
        self.assertIn("@expect", line)
        self.assertIn("library|accessibility|human", line)

    def test_no_package_no_style_line(self):
        self.assertNotIn("t.designStyle", fx.design_line(self.f.ctx(), self.f.job()))


class DocsTest(unittest.TestCase):
    def read(self, *p):
        with open(os.path.join(ROOT, "plugins", "auto-factory", *p), encoding="utf-8") as f:
            return f.read()

    def test_each_role_is_told(self):
        self.assertIn("t.designStyle", self.read("skills", "code", "SKILL.md"))
        self.assertIn("t.designStyle", self.read("agents", "factory-builder.md"))
        spec = self.read("agents", "factory-spec-writer.md")
        self.assertIn("style:", spec)
        ui = self.read("agents", "factory-reviewer-ui.md")
        self.assertIn("t.designStyle", ui)
        self.assertIn("every mapped part", ui)


DESIGN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="http://127.0.0.1:%(port)d/font.css">
<style>
  .nav-group .label { font: 500 11px/16px Inter, sans-serif; letter-spacing: 0.06em; text-transform: uppercase;
    color: #6B7280; padding: 8px 12px; display: block; width: 200px; }
</style></head>
<body><img src="http://127.0.0.1:%(port)d/pixel.png" alt="">
<nav class="nav-group"><span class="label">Quản trị</span></nav>
<script>fetch('http://127.0.0.1:%(port)d/ping').catch(() => {});</script></body></html>
"""

APP_PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
  .menu-group-title { font: 400 11px/16px Inter, sans-serif; letter-spacing: 0.06em; text-transform: uppercase;
    color: #6B7280; padding: 8px 12px; display: block; width: 200px; }
</style></head><body><div class="menu-group-title">Quản trị</div></body></html>
"""

CHECK_JS = r"""
const ui = require(process.env.FACTORY_UI);
const { pathToFileURL } = require('url');
ui.run(async (t) => {
  await t.page.goto(pathToFileURL(process.env.APP_PAGE).href);
  await t.designStyle('Parts.html', [
    { part: 'sidebar group label', design: '.nav-group .label', app: '.menu-group-title',
      expect: { 'font-size': '11px', 'letter-spacing': '0.06em', color: '#6B7280' } },
    { part: 'missing title', design: '.nav-group .label', app: '.nothing-here' },
  ]);
  await t.designStyle('Nowhere.html', []);
});
"""


class Hits(http.server.BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        Hits.hits.append(self.path)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


@unittest.skipUnless(NODE and node_modules(), "needs Node and Playwright for the factory")
class InTheBrowserTest(DesignCase):
    def test_the_drawing_is_read_offline_and_compared(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), Hits)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        Hits.hits = []
        pkg = self.job_package()
        write(os.path.join(pkg, "Parts.html"), DESIGN_PAGE % {"port": srv.server_address[1]})
        app = os.path.join(self.tmp, "app.html")
        write(app, APP_PAGE)
        env_d, tmp, _ = fx.design_setup(self.f.ctx(), self.f.job())
        self.addCleanup(shutil.rmtree, tmp, True)
        out = os.path.join(self.tmp, "ui-out")
        script = os.path.join(self.tmp, "check.js")
        write(script, CHECK_JS)
        env = dict(os.environ, NODE_PATH=node_modules(), APP_PAGE=app,
                   PATH=os.path.dirname(NODE) + os.pathsep + os.environ.get("PATH", ""),
                   FACTORY_UI=os.path.join(ROOT, "plugins", "auto-factory", "skills", "code", "factory-ui.js"),
                   FACTORY_UI_REPORT=os.path.join(out, "ui-report.json"), FACTORY_UI_SHOTS=os.path.join(out, "shots"),
                   FACTORY_UI_VIEWPORTS="[[1280,800]]", HOME=os.path.expanduser("~"), **env_d)
        p = subprocess.run([NODE, script], cwd=self.tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, timeout=300)
        rep_ = load_json(os.path.join(out, "ui-report.json"))
        if rep_.get("browser_missing"):
            self.skipTest("Playwright could not launch Chromium: %s" % rep_["browser_missing"])
        self.assertIsNone(rep_.get("error"), p.stdout)
        self.assertEqual(Hits.hits, [])  # the drawing reached nothing on the network
        found, nowhere = rep_["design_style"]
        label, missing = found["parts"]
        self.assertEqual(label["designStyle"]["font-weight"], "500")
        self.assertEqual(label["appStyle"]["font-weight"], "400")
        self.assertEqual(label["designStyle"]["letter-spacing"], "0.66px")
        self.assertEqual(missing["appCount"], 0)
        self.assertIn("Nowhere.html", nowhere["missingFile"])
        rep_ = fx.ui_judge(self.f.ctx(), rep_)
        blocking = "\n".join(rep_["blocking"])
        self.assertIn("font-weight differs (design 500, app 400), not in @expect", blocking)
        self.assertNotIn("letter-spacing", blocking)
        self.assertNotIn("color", blocking)
        self.assertIn("nothing in the app matches `.nothing-here`", blocking)
        self.assertIn("Nowhere.html", blocking)


if __name__ == "__main__":
    unittest.main()
