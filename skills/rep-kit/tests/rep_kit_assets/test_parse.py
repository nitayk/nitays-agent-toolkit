import unittest, pathlib, sys
sys.path.insert(0, str((pathlib.Path(__file__).resolve().parents[2] / "assets")))
from render_board import (parse_state, parse_charter, _split_why,
                          _infer_github_repo, _normalize_remote, _repo_from_policy)

FIX = pathlib.Path(__file__).parent / "fixtures"

_HEAD = "# 🧭 x — board · updated y · cycle 1\n\n"

class TestParseState(unittest.TestCase):
    def setUp(self):
        self.m = parse_state((FIX / "STATE.md").read_text())

    def test_header(self):
        self.assertEqual(self.m.cycle, "7")
        self.assertEqual(self.m.updated, "2026-07-09 19:40")
        self.assertIn("alex-example-lead", self.m.title)
        self.assertEqual(self.m.wip, "3")

    def test_asks(self):
        self.assertEqual([a.id for a in self.m.asks], ["A5", "A4", "A6"])
        self.assertTrue(self.m.asks[0].aged)
        self.assertFalse(self.m.asks[1].aged)
        self.assertEqual(self.m.asks[1].for_task, "T12")
        self.assertIn("<script>", self.m.asks[2].text)  # raw here; escaped at render

    def test_inflight(self):
        states = {r.id: r.state for r in self.m.inflight}
        self.assertEqual(states["T12"], "In Review")
        self.assertEqual(states["T9"], "Blocked")
        self.assertEqual([r.pr_state for r in self.m.inflight if r.id == "T12"], ["PR-OPEN #31"])

    def test_bullet_lanes(self):
        self.assertEqual(len(self.m.done), 2)
        self.assertEqual(len(self.m.backlog), 3)
        self.assertTrue(self.m.closed and "mcr" in self.m.closed[0])
        self.assertEqual(self.m.warnings, [])

class TestDegraded(unittest.TestCase):
    def test_empty_returns_skeleton(self):
        m = parse_state("")
        self.assertEqual(m.asks, []); self.assertEqual(m.inflight, [])

    def test_mangled_table_goes_to_warnings_not_crash(self):
        bad = "# 🧭 x — board · updated y · cycle 1\n\n## 🟡 IN FLIGHT (1/3)\nnot|a|table\nrow without pipes at all\n"
        m = parse_state(bad)
        self.assertTrue(any("IN FLIGHT" in w for w in m.warnings))

    def test_numbered_backlog_items_parse(self):
        # The backlog lane is often a numbered list; those items must render.
        m = parse_state(_HEAD + "## ⚪ BACKLOG (top of queue)\n"
                        "0. extend the demo TTL · why: keep links alive\n"
                        "1. multi-genre wave\n"
                        "1b. expanded matrix\n"
                        "- dashed item too\n")
        self.assertEqual(len(m.backlog), 4)
        self.assertTrue(m.backlog[0].startswith("extend the demo TTL"))

    def test_missing_lanes_are_empty(self):
        m = parse_state("# 🧭 x — board · updated y · cycle 2\n\n## 🔴 OPEN ASKS FOR ALEX\n| id | ask | opened | age | waiting on | for task |\n|--|--|--|--|--|--|\n| A1 | q? | d | 1c | Alex | T1 |\n")
        self.assertEqual(len(m.asks), 1); self.assertEqual(m.done, [])

class TestTldr(unittest.TestCase):
    def test_absent_is_empty(self):
        self.assertEqual(parse_state((FIX / "STATE.md").read_text()).tldr, [])

    def test_present_bullets_parsed(self):
        state = (_HEAD + "## TL;DR — what we did\n"
                 "- shipped the async-asset foundation\n"
                 "- human grades separate 10x sharper than machine QA\n")
        m = parse_state(state)
        self.assertEqual(len(m.tldr), 2)
        self.assertIn("async-asset", m.tldr[0])

    def test_plain_lines_and_none_ok(self):
        m = parse_state(_HEAD + "## TL;DR\nplain line, no dash\n- none\n")
        self.assertEqual(m.tldr, ["plain line, no dash"])


class TestWhySplit(unittest.TestCase):
    def test_trailing_marker_split(self):
        main, why = _split_why("built the grading pack · why: proves human ground truth")
        self.assertEqual(main, "built the grading pack")
        self.assertEqual(why, "proves human ground truth")

    def test_no_marker_is_backward_compatible(self):
        self.assertEqual(_split_why("just a normal cell"), ("just a normal cell", ""))

    def test_midword_why_not_split(self):
        # "somewhy:" is not preceded by a separator/space → left intact.
        self.assertEqual(_split_why("anywhy: nope"), ("anywhy: nope", ""))

    def test_parsed_off_ask_and_task(self):
        state = (_HEAD +
                 "## 🔴 OPEN ASKS FOR ALEX\n"
                 "| id | ask | opened | age | waiting on | for task |\n"
                 "|--|--|--|--|--|--|\n"
                 "| A1 | approve spend · why: unblocks the wave | d | 1c | Alex | T1 |\n\n"
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | ship it - why: it is done | o | To Do | — | 1c |  |\n")
        m = parse_state(state)
        self.assertEqual(m.asks[0].text, "approve spend")
        self.assertEqual(m.asks[0].why, "unblocks the wave")
        self.assertEqual(m.inflight[0].task, "ship it")
        self.assertEqual(m.inflight[0].why, "it is done")


class TestRepoInference(unittest.TestCase):
    def test_single_repo_inferred(self):
        self.assertEqual(
            _infer_github_repo("see https://github.com/example/example/pull/12 for detail"),
            "example/example")

    def test_none_when_absent(self):
        self.assertIsNone(_infer_github_repo("no links here, #1650 stays plain"))

    def test_ambiguous_when_multiple(self):
        self.assertIsNone(_infer_github_repo(
            "github.com/a/one and github.com/b/two"))


class TestRemoteNormalize(unittest.TestCase):
    def test_scp_form(self):
        self.assertEqual(_normalize_remote("git@github.com:example-org/example"),
                         "example-org/example")

    def test_scp_form_with_dotgit(self):
        self.assertEqual(_normalize_remote("git@github.com:o/r.git"), "o/r")

    def test_https_form(self):
        self.assertEqual(_normalize_remote("https://github.com/o/r.git"), "o/r")

    def test_non_github_is_none(self):
        self.assertIsNone(_normalize_remote("git@gitlab.com:o/r.git"))


class TestRepoPolicyLine(unittest.TestCase):
    def test_blockquote_policy_line(self):
        self.assertEqual(_repo_from_policy("> repo: example-org/example\n"),
                         "example-org/example")

    def test_plain_policy_line(self):
        self.assertEqual(_repo_from_policy("repo: o/r"), "o/r")

    def test_absent_is_none(self):
        self.assertIsNone(_repo_from_policy("no policy here"))

    def test_policy_beats_url_heuristic(self):
        m = parse_state("# x — board · updated y · cycle 1\n"
                        "> repo: a/b\n\nsee github.com/c/d\n")
        self.assertEqual(m.repo, "a/b")


class TestParseCharter(unittest.TestCase):
    def test_goal_line(self):
        g = parse_charter((FIX / "charter.md").read_text())
        self.assertIn("Ship example v1.1", g)

    def test_fallbacks(self):
        self.assertEqual(parse_charter("# Team charter — example\n"), "Team charter — example")
        self.assertEqual(parse_charter(""), "")

if __name__ == "__main__":
    unittest.main()
