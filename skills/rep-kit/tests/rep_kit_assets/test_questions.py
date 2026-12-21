import unittest, unittest.mock as mock, os, pathlib, sys, datetime, subprocess, tempfile
sys.path.insert(0, str((pathlib.Path(__file__).resolve().parents[2] / "assets")))
from render_board import (parse_state, parse_charter, render_html, unread_line,
                          load_answers, md_to_html)

FIX = pathlib.Path(__file__).parent / "fixtures"
NOW = datetime.datetime(2026, 7, 9, 19, 41, 0)
SCRIPT = (pathlib.Path(__file__).resolve().parents[2] / "assets") / "render_board.py"

LANE_HEAD = ("## 📬 YOUR QUESTIONS\n"
             "| id | question | asked | status | answer | age |\n|--|--|--|--|--|--|\n")


class TestQuestionsParse(unittest.TestCase):
    def setUp(self):
        self.m = parse_state((FIX / "STATE.md").read_text())

    def test_fixture_lane_parses(self):
        self.assertEqual([q.id for q in self.m.questions], ["Q3", "Q4"])
        q3, q4 = self.m.questions
        self.assertTrue(q3.answered)
        self.assertEqual(q3.status, "answered")
        self.assertIn("answers/Q3.md", q3.answer)
        self.assertFalse(q4.answered)
        self.assertEqual(self.m.warnings, [])

    def test_acked_answer_lands_in_closed(self):
        self.assertTrue(any(c.startswith("Q2 ") for c in self.m.closed))

    def test_status_case_insensitive(self):
        m = parse_state(LANE_HEAD + "| Q1 | x? | d | ANSWERED | a.md | 1c |\n")
        self.assertTrue(m.questions[0].answered)

    def test_unknown_status_kept_as_working_and_flagged(self):
        m = parse_state(LANE_HEAD + "| Q1 | x? | d | pondering | — | 1c |\n")
        self.assertEqual(len(m.questions), 1)
        self.assertFalse(m.questions[0].answered)
        self.assertTrue(any("pondering" in w for w in m.warnings))

    def test_bad_id_quarantined(self):
        m = parse_state(LANE_HEAD + "| Q1\"><x | x? | d | answered | a | 1c |\n")
        self.assertEqual(m.questions, [])
        self.assertTrue(any("bad id" in w for w in m.warnings))

    def test_wrong_arity_goes_to_warnings(self):
        m = parse_state(LANE_HEAD + "| Q1 | x? | answered |\n")
        self.assertEqual(m.questions, [])
        self.assertTrue(any("YOUR QUESTIONS" in w for w in m.warnings))

    def test_escaped_pipe_stays_in_question(self):
        m = parse_state(LANE_HEAD +
                        "| Q1 | Why does cmd1 \\| cmd2 fail? | d | answered | answers/Q1.md | 1c |\n")
        self.assertEqual(m.warnings, [])
        self.assertEqual(len(m.questions), 1)
        self.assertEqual(m.questions[0].text, "Why does cmd1 | cmd2 fail?")
        self.assertIn("Q1", unread_line(m))

    def test_escaped_pipe_in_last_cell(self):
        m = parse_state(LANE_HEAD + "| Q1 | x? | d | working | — | 1c \\||\n")
        self.assertEqual(m.warnings, [])
        self.assertEqual(m.questions[0].age, "1c |")

    def test_board_without_lane_is_unchanged(self):
        m = parse_state("# t · updated u · cycle 1\n\n## 🔴 OPEN ASKS FOR X\n")
        self.assertEqual(m.questions, [])
        self.assertEqual(unread_line(m), "")


class TestQuestionsRender(unittest.TestCase):
    def setUp(self):
        self.m = parse_state((FIX / "STATE.md").read_text())
        self.html = render_html(self.m, parse_charter((FIX / "charter.md").read_text()), now=NOW)

    def test_inbox_strip_above_board_unread_first(self):
        self.assertIn('class="inbox"', self.html)
        self.assertLess(self.html.index('class="inbox"'), self.html.index('class="board"'))
        self.assertLess(self.html.index('data-card-key="q-Q3"'),
                        self.html.index('data-card-key="q-Q4"'))
        self.assertIn('unread answers <span class="count">1</span>', self.html)
        self.assertIn("· 1 in progress", self.html)
        self.assertIn("ack Q3", self.html)
        self.assertNotIn("ack Q4", self.html)  # still working → nothing to ack

    def test_question_text_escaped(self):
        self.assertNotIn("<b onmouseover", self.html)
        self.assertIn("&lt;b onmouseover", self.html)

    def test_no_inbox_when_no_questions(self):
        m = parse_state("# t · updated u · cycle 1\n")
        self.assertNotIn('class="inbox"', render_html(m, "", now=NOW))


class TestInlineAnswers(unittest.TestCase):
    def setUp(self):
        self.m = parse_state((FIX / "STATE.md").read_text())

    def test_loads_only_answered_refs_inside_room(self):
        answers = load_answers(FIX, self.m.questions)
        self.assertEqual(list(answers), ["Q3"])  # Q4 is still working
        self.assertIn("cache TTL was halved", answers["Q3"])

    def test_path_traversal_and_subdirs_rejected(self):
        for ref in ("answers/../STATE.md", "../answers/Q3.md", "answers/sub/Q3.md",
                    "/etc/answers/passwd.md"):
            m = parse_state(LANE_HEAD + "| Q1 | x? | d | answered | {0} | 1c |\n".format(ref))
            self.assertEqual(load_answers(FIX, m.questions), {}, ref)

    def test_missing_file_skipped(self):
        m = parse_state(LANE_HEAD + "| Q1 | x? | d | answered | answers/nope.md | 1c |\n")
        self.assertEqual(load_answers(FIX, m.questions), {})

    def test_oversized_answer_truncated(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "answers").mkdir()
            (pathlib.Path(d) / "answers" / "Q1.md").write_text("x" * 70000)
            m = parse_state(LANE_HEAD + "| Q1 | x? | d | answered | answers/Q1.md | 1c |\n")
            text = load_answers(pathlib.Path(d), m.questions)["Q1"]
        self.assertIn("truncated", text)
        self.assertLess(len(text), 66000)

    def test_never_reads_more_than_the_cap_into_memory(self):
        # review #309: read_bytes()[:cap] loads the whole file first.
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "answers").mkdir()
            (pathlib.Path(d) / "answers" / "Q1.md").write_bytes(b"x" * 300000)
            m = parse_state(LANE_HEAD + "| Q1 | x? | d | answered | answers/Q1.md | 1c |\n")
            with mock.patch.object(pathlib.Path, "read_bytes",
                                   side_effect=AssertionError("read whole file")):
                text = load_answers(pathlib.Path(d), m.questions)["Q1"]
        self.assertIn("truncated", text)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_unreadable_answer_skipped_and_board_still_renders(self):
        # review #309: a mode-000 file raised PermissionError and no board was written.
        with tempfile.TemporaryDirectory() as d:
            room = pathlib.Path(d)
            (room / "answers").mkdir()
            (room / "answers" / "Q3.md").write_text("secret")
            (room / "STATE.md").write_text((FIX / "STATE.md").read_text())
            os.chmod(room / "answers" / "Q3.md", 0)
            try:
                r = subprocess.run([sys.executable, str(SCRIPT), "--room", d],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                page = (room / "board.html").read_text()
                self.assertIn('data-card-key="q-Q3"', page)   # the question still shows
                self.assertNotIn("secret", page)               # ...just without the answer
            finally:
                os.chmod(room / "answers" / "Q3.md", 0o644)

    def test_bold_around_a_bare_url_keeps_a_clean_link(self):
        # review #309: the closing ** was swallowed into the href.
        out = md_to_html("**see http://e.com/x** and **http://e.com/y**, done")
        self.assertIn('href="http://e.com/x"', out)
        self.assertIn('href="http://e.com/y"', out)
        self.assertNotIn("**", out)
        self.assertNotIn('href="http://e.com/x*', out)
        self.assertEqual(out.count("<strong>"), out.count("</strong>"))
        self.assertNotRegex(out, r'href="[^"]*<')   # no tags inside an attribute

    def test_answer_rendered_inside_card_and_escaped(self):
        html = render_html(self.m, "", now=NOW, answers=load_answers(FIX, self.m.questions))
        card = html[html.index('data-card-key="q-Q3"'):html.index('data-card-key="q-Q4"')]
        self.assertIn('<div class="answer">', card)
        self.assertIn("<h4>Evidence</h4>", card)
        self.assertIn("<strong>Short answer:</strong>", card)
        self.assertIn("<code>COST_CACHE_TTL</code>", card)
        self.assertIn("<ol><li>Restore the TTL to 3600.</li>", card)
        self.assertIn("<pre>COST_CACHE_TTL=3600</pre>", card)
        self.assertIn('href="https://example.com/dash/cost?range=7d"', card)
        self.assertNotIn("<script>alert(3)", html)
        self.assertIn("&lt;script&gt;alert(3)", card)

    def test_md_subset_edge_cases(self):
        self.assertEqual(md_to_html(""), "")
        self.assertEqual(md_to_html("```\nunclosed <b>"), "<pre>unclosed &lt;b&gt;</pre>")
        self.assertEqual(md_to_html("- a\n1. b"), "<ul><li>a</li></ul><ol><li>b</li></ol>")
        self.assertEqual(md_to_html("`<i>` **x**"), "<p><code>&lt;i&gt;</code> <strong>x</strong></p>")

    def test_cli_render_inlines_answer(self):
        with tempfile.TemporaryDirectory() as d:
            room = pathlib.Path(d)
            (room / "STATE.md").write_text((FIX / "STATE.md").read_text())
            (room / "answers").mkdir()
            (room / "answers" / "Q3.md").write_text((FIX / "answers" / "Q3.md").read_text())
            subprocess.run([sys.executable, str(SCRIPT), "--room", d], check=True,
                           capture_output=True)
            self.assertIn("<h4>Evidence</h4>", (room / "board.html").read_text())


LANE = LANE_HEAD + "| Q1 | x? | d | answered | answers/Q1.md | 1c |\n"


def _cli(args, timeout=10):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          timeout=timeout)


class TestHardening(unittest.TestCase):
    """Found by an adversarial review of the answer renderer: these all ran through the
    --unread Stop hook / the 5 s render loop, so a hang or crash here costs every turn."""

    def _room(self, state=None):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        (d / "STATE.md").write_bytes((state if state is not None else LANE).encode()
                                     if not isinstance(state, bytes) else state)
        return d

    def test_long_whitespace_runs_do_not_stall_the_hook(self):
        # \s*(.+?)\s* nested quantifiers were cubic: 5 KB took ~18 s, 20 KB minutes.
        for state in ("# t · updated " + " " * 20000 + "\n" + LANE,
                      LANE + "\n" * 20000,
                      LANE + " " * 20000 + "\n> repo:" + " " * 20000 + "\n"):
            r = _cli(["--room", str(self._room(state)), "--unread"])  # TimeoutExpired = fail
            self.assertEqual(r.returncode, 0)
            self.assertIn("Q1", r.stdout)

    def test_header_and_repo_policy_still_parse(self):
        m = parse_state("# 🧭 my-lead — board   ·   updated 2026-07-09 19:40   ·   cycle 7\n"
                        "> repo: acme/widgets\n")
        self.assertEqual((m.title, m.updated, m.cycle), ("🧭 my-lead — board", "2026-07-09 19:40", "7"))
        self.assertEqual(m.repo, "acme/widgets")
        self.assertEqual(parse_state("  >  repo: a/b  \r\n").repo, "a/b")  # CRLF + spacing

    def test_invalid_utf8_does_not_stop_the_board(self):
        d = self._room(LANE.encode() + b"\n\xff\xfe stray latin-1 byte\n")
        self.assertEqual(_cli(["--room", str(d), "--unread"]).returncode, 0)
        self.assertIn("Q1", _cli(["--room", str(d), "--unread"]).stdout)
        self.assertEqual(_cli(["--room", str(d)]).returncode, 0)
        self.assertTrue((d / "board.html").exists())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_in_place_of_state_md_does_not_hang(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        os.mkfifo(d / "STATE.md")
        r = _cli(["--room", str(d), "--unread"], timeout=8)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_answer_file_is_skipped_without_hanging(self):
        d = self._room()
        (d / "answers").mkdir()
        os.mkfifo(d / "answers" / "Q1.md")
        self.assertEqual(_cli(["--room", str(d)], timeout=8).returncode, 0)
        self.assertNotIn('class="answer"', (d / "board.html").read_text())

    def test_answers_cannot_escape_the_room(self):
        outside = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        (outside / "Q1.md").write_text("PRIVATE-OUTSIDE")
        # (a) answers/ itself is a symlink out of the room
        d = self._room()
        os.symlink(outside, d / "answers")
        self.assertEqual(load_answers(d, parse_state(LANE).questions), {})
        # (b) a symlinked answer file
        d = self._room()
        (d / "answers").mkdir()
        os.symlink(outside / "Q1.md", d / "answers" / "Q1.md")
        self.assertEqual(load_answers(d, parse_state(LANE).questions), {})
        # (c) a hard link to a file outside the room
        d = self._room()
        (d / "answers").mkdir()
        os.link(outside / "Q1.md", d / "answers" / "Q1.md")
        self.assertEqual(load_answers(d, parse_state(LANE).questions), {})
        # and the normal case still works
        d = self._room()
        (d / "answers").mkdir()
        (d / "answers" / "Q1.md").write_text("fine")
        self.assertEqual(load_answers(d, parse_state(LANE).questions), {"Q1": "fine"})

    def test_duplicate_question_ids_render_one_card_and_warn(self):
        state = LANE_HEAD + "| Q1 | a? | d | answered | x | 1c |\n| Q1 | b? | d | working | — | 1c |\n"
        m = parse_state(state)
        self.assertEqual([q.text for q in m.questions], ["a?"])
        self.assertTrue(any("duplicate id" in w for w in m.warnings))
        self.assertEqual(render_html(m, "", now=NOW).count('data-card-key="q-Q1"'), 1)


class TestUnreadCli(unittest.TestCase):
    def _run(self, state):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "STATE.md").write_text(state)
            r = subprocess.run([sys.executable, str(SCRIPT), "--room", d, "--unread"],
                               capture_output=True, text=True)
            wrote = (pathlib.Path(d) / "board.html").exists()
        return r, wrote

    def test_prints_unread_ids_and_does_not_render(self):
        r, wrote = self._run((FIX / "STATE.md").read_text())
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "📬 1 unread answer: Q3 — read, then `ack <id>`")
        self.assertFalse(wrote)

    def test_silent_when_nothing_unread(self):
        r, _ = self._run(LANE_HEAD + "| Q1 | x? | d | working | — | 1c |\n")
        self.assertEqual((r.returncode, r.stdout), (0, ""))


    def test_decorated_answered_status_is_unread(self):
        r, _ = self._run(LANE_HEAD + "| Q3 | x? | d | Answered ✅ | answers/Q3.md — y | 1c |\n")
        self.assertEqual(r.stdout.strip(), "📬 1 unread answer: Q3 — read, then `ack <id>`")
        m = parse_state(LANE_HEAD + "| Q3 | x? | d | answered (unread) | a | 1c |\n")
        self.assertTrue(m.questions[0].answered)
        self.assertEqual(m.warnings, [])

    def test_duplicate_id_answer_appended_under_working_wins(self):
        m = parse_state(LANE_HEAD + "| Q3 | x? | d | working | — | 2c |\n"
                                    "| Q3 | x? | d | answered | answers/Q3.md | 1c |\n")
        self.assertEqual(len(m.questions), 1)
        self.assertTrue(m.questions[0].answered)
        self.assertTrue(any("duplicate id" in w for w in m.warnings))
        r, _ = self._run(LANE_HEAD + "| Q3 | x? | d | working | — | 2c |\n"
                                     "| Q3 | x? | d | answered | a | 1c |\n")
        self.assertIn("Q3", r.stdout)

    def test_duplicate_id_answered_is_not_undone_by_a_later_working_row(self):
        m = parse_state(LANE_HEAD + "| Q3 | x? | d | answered | a | 2c |\n"
                                    "| Q3 | x? | d | working | — | 1c |\n")
        self.assertTrue(m.questions[0].answered)


class TestHeaderRegexIsLinear(unittest.TestCase):
    """The --unread Stop hook parses the header every turn; a pathological header must
    not stall it. Each case took 1.4 s to ~99 s with the old pattern."""

    def _timed(self, header):
        import time
        t = time.perf_counter()
        parse_state(header + "\n")
        return time.perf_counter() - t

    def test_header_of_only_spaces(self):
        self.assertLess(self._timed("# " + " " * 32000), 0.5)

    def test_header_of_many_updated_repeats(self):
        self.assertLess(self._timed("# a" + "·updated" * 32000), 0.5)

    def test_normal_header_still_parses(self):
        m = parse_state("# My Team · updated 2026-10-01 19:00 · cycle 7\n")
        self.assertEqual((m.title, m.updated, m.cycle), ("My Team", "2026-10-01 19:00", "7"))


if __name__ == "__main__":
    unittest.main()
