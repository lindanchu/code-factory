"""Tests for the design's rules (standard library only). Run from the repository root:
    python3 -I -m unittest discover -s tests

fx puts the rules in the prompts of every job that changes a screen, and fails a colour, a font size or a spacing
written as a value instead of a token of the design system, on the lines the job added.
"""

import os
import unittest

from test_project_gate import GateCase
from test_security import fx, sh, slurp, write

TOKENS = {"prefix": "--ds-", "names": {"--ds-sp-12": "12px"}, "by_value": {}}


class RawStyleTest(unittest.TestCase):
    def values(self, path, text):
        return [(n, v) for n, v, _ in fx.raw_style(path, text, TOKENS)]

    def test_values_in_a_style_sheet(self):
        self.assertEqual(self.values("a.css", ".a { font-size: .9rem; gap: calc(var(--ds-sp-12) + 2px); }\n"
                                              ".b { color: #1a2b3c; box-shadow: 0 1px 2px rgba(0,0,0,.1) }\n"
                                              ".c { border: 1px solid red; font: 14px/1.5 Inter }\n"),
                         [(1, ".9rem"), (1, "2px"), (2, "#1a2b3c"), (2, "rgba(0,0,0,.1)"), (3, "14px"), (3, "red")])

    def test_what_is_no_value_of_the_design(self):
        self.assertEqual(self.values("a.scss", "#add { margin: -1px 0 auto; padding: var(--ds-sp-12) 5% }\n"
                                               "/* #000 12px */ .b { color: currentColor; background: url(\"#abc\") }\n"
                                               ".c { width: 40px; padding-inline: 2vw; color: transparent }\n"), [])

    def test_a_component(self):
        text = ("<template>\n<a href=\"#add\" class=\"p-[13px] m-[0] gap-[var(--ds-sp-12)]\" style=\"padding: 7px\">"
                "Color: red &#123; issue #123</a>\n<p :style=\"{ marginTop: '9px' }\" />\n</template>\n"
                "<script>\nconst c = '#14243c' // '#ffffff'\nconst n = 'issue #123 fixed'\n</script>\n")
        self.assertEqual(self.values("A.vue", text), [(2, "13px"), (2, "7px"), (3, "9px"), (6, "#14243c")])

    def test_a_token_that_does_not_exist(self):
        got = fx.raw_style("a.css", ".a { --ds-own: 1; color: var(--ds-nope); top: var(--ds-own); gap: var(--other) }", TOKENS)
        self.assertEqual(got, [(1, "--ds-nope", "no such token")])


class DesignCheckTest(GateCase):
    extra = {"be": {"ui_paths": ["src/*.vue", "src/*.ts"], "design": {
        "tokens": {"files": ["public/tokens.css"], "prefix": "--ds-", "ignore": ["src/gen/*"]},
        "texts": ["content/*.json"]}}}

    def setUp(self):
        super().setUp()
        self.push_base("be", {"public/tokens.css": ":root { --ds-sp-12: 12px; --ds-ink: #14243C; }\n",
                              "src/Old.vue": "<style>\n.old { padding: 3px }\n.keep { color: var(--ds-ink) }\n</style>\n"})
        self.job = self.job_for("be")
        self.wt = self.work(self.job, "be")
        self.jd = os.path.join(self.factory, "jobs", self.job)

    def check(self):
        code, res = self.fx("design", "check", self.job)
        self.assertEqual(code, 0 if res["pass"] else 1, res)
        return res

    def test_only_what_the_job_wrote_counts_and_the_token_is_named(self):
        self.assertTrue(self.check()["pass"])
        write(os.path.join(self.wt, "src", "Old.vue"),
              "<style>\n.old { padding: 3px }\n.keep { color: #14243c; gap: 12px }\n</style>\n")
        write(os.path.join(self.wt, "src", "gen", "x.css"), ".x { gap: 5px }\n")
        write(os.path.join(self.wt, "docs", "x.ts"), "const c = '#fff'\n")
        got = self.check()["problems"]  # not committed yet
        self.assertEqual(len(got), 2, got)
        self.assertIn("src/Old.vue:3 writes `#14243c` (a colour) instead of a token: it is `var(--ds-ink)`", got[0])
        self.assertIn("`var(--ds-sp-12)`", got[1])

    def test_a_row_with_a_reason_excuses_one_value(self):
        write(os.path.join(self.wt, "src", "New.vue"), "<style>\n.n { gap: 5px; margin: 6px }\n</style>\n")
        write(os.path.join(self.jd, fx.DESIGN_VS_DS), "| src/New.vue | 5px | 5px | because |\n"
                                                      "| src/New.vue | 6px | 6px | library: the grid needs it |\n")
        res = self.check()
        self.assertEqual((len(res["problems"]), len(res["excused"])), (1, 1), res)
        self.assertIn("`5px`", res["problems"][0])

    def test_fx_checks_and_the_gate_run_it(self):
        self.commit_in(self.wt, "src/New.vue", "<style>\n.n { gap: 5px }\n</style>\n")
        code, res = self.fx("checks", self.job)
        self.assertNotEqual(code, 0)
        self.assertIn("src/New.vue:2 writes `5px`", str(res))
        code, res = self.gate()
        self.assertEqual(res["gate"], "FAIL", res)
        self.assertIn("src/New.vue:2 writes `5px`", self.checks_md())

    def test_the_token_file_is_the_design_systems(self):
        self.commit_in(self.wt, "public/tokens.css", ":root { --ds-sp-12: 13px; }\n")
        ctx = self.ctx()
        self.assertTrue(any("design system file changed: public/tokens.css" in f
                            for f in fx.ds_flags(fx.repo_ctx(ctx, "be"), fx.repo_view(ctx, ctx.load(self.job), "be"))))

    def test_a_token_file_that_is_not_there_is_said(self):
        self.commit_in(self.wt, "src/New.vue", "<style>\n.n { gap: 5px }\n</style>\n")
        sh(["git", "rm", "-q", "public/tokens.css"], self.wt)
        self.assertIn("names no file", self.check()["problems"][0])

    def test_the_rules_are_in_the_prompts_of_a_screen_job(self):
        ctx = self.ctx()
        job = ctx.load(self.job)
        rctx = fx.repo_ctx(ctx, "be")
        said = fx.design_rules(rctx, job, "builder", self.jd)
        for part in ("exactly what the design draws", "`token:`", "`spec:`", "`accessibility:`", "`--ds-*`",
                     "content/*.json", "design check %s" % self.job, " > ".join(fx.DESIGN_ORDER)):
            self.assertIn(part, said)
        self.assertIn("design check %s --wp ui`" % self.job, fx.design_rules(rctx, job, "builder", self.jd, " --wp ui"))
        res = self.ok("ctx", self.job, "--agent", "approver")  # it runs one criterion's test, in its turn like the others
        self.assertIn("Heavy commands (", slurp(res["prompt_file"]) if res.get("prompt_file") else str(res))
        for surfaces, there in ((["ui"], True), (["api"], False)):
            j = ctx.load(self.job)
            j["surfaces"] = surfaces
            ctx.save(j)
            res = self.ok("ctx", self.job, "--agent", "builder")
            text = slurp(res["prompt_file"]) if res.get("prompt_file") else str(res)
            self.assertEqual("Design rules (" in text, there, surfaces)
            ctx = self.ctx()


class NoTokensTest(GateCase):
    extra = {"be": {"ui_paths": ["src/*.vue"]}}

    def test_a_project_without_tokens_is_not_checked(self):
        job = self.job_for("be")
        self.commit_in(self.work(job, "be"), "src/New.vue", "<style>\n.n { gap: 5px }\n</style>\n")
        res = self.ok("design", "check", job)
        self.assertTrue(res["pass"])
        self.assertIn("not set", res["repos"]["be"])
        ctx = self.ctx()
        rules = fx.design_rules(fx.repo_ctx(ctx, "be"), ctx.load(job), "spec", "/j")
        self.assertIn("the project knowledge names them", rules)


class ReasonKindsTest(unittest.TestCase):
    def test_token_and_spec_exempt_a_difference(self):
        self.assertEqual(fx.style_exemption({"padding": "token: 13px has none, took sp-12"}, "padding-top")[1], None)
        self.assertEqual(fx.style_exemption({"color": "spec: the ticket says navy"}, "color")[1], None)
        self.assertEqual(fx.style_exemption({"color": "nicer: so"}, "color")[0], None)


if __name__ == "__main__":
    unittest.main()
