import unittest, pathlib, sys, datetime, tempfile, subprocess
sys.path.insert(0, str((pathlib.Path(__file__).resolve().parents[2] / "assets")))
from render_board import parse_state, parse_charter, render_html, find_room

FIX = pathlib.Path(__file__).parent / "fixtures"
NOW = datetime.datetime(2026, 7, 9, 19, 41, 0)

class TestRender(unittest.TestCase):
    def setUp(self):
        self.m = parse_state((FIX / "STATE.md").read_text())
        self.goal = parse_charter((FIX / "charter.md").read_text())
        self.html = render_html(self.m, self.goal, now=NOW)

    def test_selfcontained_static(self):
        self.assertIn('http-equiv="refresh"', self.html)
        self.assertNotIn("<link", self.html)   # no external css
        self.assertNotIn("src=", self.html)    # no external js/img

    def test_content(self):
        for needle in ["A5", "A4", "A6", "T12", "PR-OPEN #31", "Ship example v1.1", "cycle 7"]:
            self.assertIn(needle, self.html)

    def test_aged_and_escaping(self):
        self.assertIn('class="ask aged"', self.html)
        self.assertNotIn("<script>alert(1)</script>", self.html)
        self.assertIn("&lt;script&gt;", self.html)

    def test_freshness_and_copyref(self):
        self.assertIn('data-rendered-at="2026-07-09T19:41:00"', self.html)
        self.assertIn("stale-guard", self.html)
        self.assertIn("copyRef(", self.html)

    def test_serve_mode(self):
        h = render_html(self.m, self.goal, serve_url="http://127.0.0.1:8377", now=NOW)
        self.assertNotIn('http-equiv="refresh"', h)
        self.assertIn('id="reply-A5"', h)
        self.assertIn("/reply", h)

    def test_serve_values_cannot_break_out_of_script_context(self):
        # serve_url/nonce ride as HTML-escaped data-* attributes on <body>; the
        # script block is static, so a value containing "</script>" can never
        # terminate the script context or land un-escaped in markup.
        evil = "http://x/</script><script>alert(1)</script>"
        h = render_html(self.m, self.goal, serve_url=evil, nonce=evil, now=NOW)
        self.assertNotIn("</script><script>alert(1)", h)
        self.assertIn('data-serve-url="http://x/&lt;/script&gt;', h)
        self.assertIn("getAttribute('data-serve-url')", h)

    def test_warnings_rendered(self):
        m = parse_state("# 🧭 x — board · updated y · cycle 1\n\n## 🟡 IN FLIGHT (1/3)\ngarbage line\n")
        h = render_html(m, "", now=NOW)
        self.assertIn("⚠", h); self.assertIn("garbage line", h)

    # HIGH-1(a): untrusted text must never land inside an inline JS event handler.
    def test_no_inline_event_handlers_from_model_text(self):
        evil = "x');alert(document.domain)//"
        state = (
            "# 🧭 x — board · updated y · cycle 1\n\n"
            "## 🔴 OPEN ASKS FOR ALEX\n"
            "| id | ask | opened | age | waiting on | for task |\n"
            "|--|--|--|--|--|--|\n"
            "| A1 | " + evil + " | d | 1c | Alex | T1 |\n"
        )
        h = render_html(parse_state(state), "", serve_url="http://127.0.0.1:8377", now=NOW)
        # Zero inline event-handler attributes anywhere in the page.
        self.assertNotIn("onclick=", h)
        self.assertNotIn("onsubmit=", h)
        # The payload must not appear inside any handler; id/title ride data-* attrs.
        self.assertIn('data-ref="A1"', h)

    # HIGH-1(b): a row whose id fails ^[A-Za-z0-9._-]+$ is quarantined to warnings.
    def test_bad_id_row_goes_to_warnings(self):
        state = (
            "# 🧭 x — board · updated y · cycle 1\n\n"
            "## 🔴 OPEN ASKS FOR ALEX\n"
            "| id | ask | opened | age | waiting on | for task |\n"
            "|--|--|--|--|--|--|\n"
            "| A1');evil | q? | d | 1c | Alex | T1 |\n"
        )
        m = parse_state(state)
        self.assertEqual(m.asks, [])
        self.assertTrue(any("A1');evil" in w for w in m.warnings))

    # HIGH-1(c): happy path — normal rows still carry data-ref/data-title and the
    # script block binds the copy handler via addEventListener.
    def test_copyref_binding_present(self):
        self.assertIn('data-ref="A4"', self.html)
        self.assertIn("addEventListener", self.html)

    # Kanban layout: the asks column ("Needs You") must render before every other
    # column, so what needs Alex is the first thing in document order.
    def test_asks_column_renders_first(self):
        needs_you = self.html.find("Needs You")
        in_progress = self.html.find("In Progress")
        self.assertNotEqual(needs_you, -1)
        self.assertNotEqual(in_progress, -1)
        self.assertLess(needs_you, in_progress)

    # ---- helpers for the never-drop-a-task suite -------------------------------
    def _inflight_state(self, rows):
        head = ("# 🧭 x — board · updated y · cycle 1\n\n"
                "## 🟡 IN FLIGHT (1/3)\n"
                "| id | task | owner | state | PR-state | age | links |\n"
                "|--|--|--|--|--|--|--|\n")
        return head + "".join(
            "| {0} | {1} | o | {2} | — | 1c |  |\n".format(i, t, s)
            for i, t, s in rows)

    # HIGH-1(a): states are matched case-insensitively — "in progress" is the same
    # lane as "In Progress" and the row still renders (exactly one card).
    def test_inflight_casefold_state_renders(self):
        m = parse_state(self._inflight_state([("T1", "task one", "in progress")]))
        h = render_html(m, "", now=NOW)
        self.assertIn("task one", h)
        self.assertEqual(h.count('<span class="id">'), 1)

    # HIGH-1(b): a still-unrecognized state renders in a fallback bucket AND is
    # surfaced in warnings — a task never silently disappears.
    def test_inflight_unrecognized_state_still_renders_and_warns(self):
        m = parse_state(self._inflight_state([("T1", "cook task", "Cooking")]))
        h = render_html(m, "", now=NOW)
        self.assertIn("cook task", h)
        self.assertIn("unrecognized", h)
        self.assertTrue(any("Cooking" in w for w in m.warnings))

    # HIGH-1(c): across every state (recognized, casefolded, and unknown) the card
    # count equals the row count — no row is dropped.
    def test_inflight_no_row_disappears(self):
        m = parse_state(self._inflight_state([
            ("T1", "a", "To Do"), ("T2", "b", "in progress"),
            ("T3", "c", "In Review"), ("T4", "d", "blocked"),
            ("T5", "e", "Cooking")]))
        h = render_html(m, "", now=NOW)
        self.assertEqual(h.count('<span class="id">'), 5)

    # MED-2: a Done in-flight row and a done bullet naming the same id collapse to
    # one Done card (the bullet wins); the badge counts the deduped set.
    def test_done_dedup_by_id(self):
        state = (
            "# 🧭 x — board · updated y · cycle 1\n\n"
            "## 🟡 IN FLIGHT (1/3)\n"
            "| id | task | owner | state | PR-state | age | links |\n"
            "|--|--|--|--|--|--|--|\n"
            "| T5 | ship it | o | Done | MERGED #7 | 1c |  |\n\n"
            "## 🟢 DONE THIS SESSION\n"
            "- T5 — ship it — MERGED #7\n"
        )
        m = parse_state(state)
        h = render_html(m, "", now=NOW)
        self.assertIn('\U0001f7e2 Done <span class="count">1</span>', h)
        self.assertEqual(h.count('<span class="id">'), 0)
        self.assertIn("ship it", h)

    # LOW-3: TaskRow.links renders as a trailing chip (escaped, no auto-linking).
    def test_links_chip_rendered(self):
        state = (
            "# 🧭 x — board · updated y · cycle 1\n\n"
            "## 🟡 IN FLIGHT (1/3)\n"
            "| id | task | owner | state | PR-state | age | links |\n"
            "|--|--|--|--|--|--|--|\n"
            "| T1 | task | o | To Do | — | 1c | PR#99 design.md |\n"
        )
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn("PR#99 design.md", h)

    # LOW-4: blocked-reason matching is word-boundary; T9's reason must not bleed
    # onto T90's card.
    def test_blocked_reason_word_boundary(self):
        state = (
            "# 🧭 x — board · updated y · cycle 1\n\n"
            "## 🟡 IN FLIGHT (1/3)\n"
            "| id | task | owner | state | PR-state | age | links |\n"
            "|--|--|--|--|--|--|--|\n"
            "| T9 | nine | o | Blocked | — | 1c |  |\n"
            "| T90 | ninety | o | Blocked | — | 1c |  |\n\n"
            "## ⚫ BLOCKED\n"
            "- T9 — waiting on region answer\n"
        )
        h = render_html(parse_state(state), "", now=NOW)
        self.assertEqual(h.count('<div class="blockreason">'), 1)
        self.assertIn("waiting on region answer", h)

    # LOW-6: 🔥AGED asks stable-sort to the top even when listed last in STATE.md.
    def test_aged_asks_sort_to_top(self):
        state = (
            "# 🧭 x — board · updated y · cycle 1\n\n"
            "## 🔴 OPEN ASKS FOR ALEX\n"
            "| id | ask | opened | age | waiting on | for task |\n"
            "|--|--|--|--|--|--|\n"
            "| A1 | young one | d | 1c | Alex | T1 |\n"
            "| A2 | 🔥AGED old one | d | 3c | Alex | T2 |\n"
        )
        h = render_html(parse_state(state), "", now=NOW)
        self.assertLess(h.find("old one"), h.find("young one"))

_HEAD = "# 🧭 x — board · updated y · cycle 1\n\n"


class TestExpandableCards(unittest.TestCase):
    def setUp(self):
        self.m = parse_state((FIX / "STATE.md").read_text())
        self.html = render_html(self.m, "", now=NOW)

    def test_cards_carry_expand_markup(self):
        # Every ask/task card is a keyed, toggleable, aria-wired card.
        self.assertIn('data-card-key="ask-A5"', self.html)
        self.assertIn('data-card-key="task-T12"', self.html)
        self.assertIn('role="button"', self.html)
        self.assertIn('aria-expanded="false"', self.html)
        self.assertIn("data-toggle", self.html)
        self.assertIn('class="card-body"', self.html)
        self.assertIn("aria-controls=", self.html)

    def test_body_is_collapsed_by_default(self):
        # Collapsed = the body div carries the boolean `hidden` attribute.
        self.assertIn('class="card-body" id="b-ask-A5" hidden', self.html)

    def test_state_badge_colorcoded(self):
        self.assertIn('<span class="badge review">', self.html)   # T12 In Review
        self.assertIn('<span class="badge blocked">', self.html)  # T9 Blocked
        self.assertIn('<span class="badge aged">', self.html)     # A5 aged ask

    def test_toggle_and_persistence_js_present(self):
        self.assertIn("sessionStorage", self.html)
        self.assertIn("tlb-open-cards", self.html)
        # keyboard accessibility: Enter / Space toggle
        self.assertIn("'Enter'", self.html)
        self.assertIn("addEventListener('keydown'", self.html)

    def test_labeled_fields_in_body(self):
        self.assertIn('<span class="fk">Waiting on</span>', self.html)
        self.assertIn('<span class="fk">State</span>', self.html)


class TestTldrStrip(unittest.TestCase):
    def test_absent_renders_no_strip(self):
        h = render_html(parse_state((FIX / "STATE.md").read_text()), "", now=NOW)
        self.assertNotIn('class="tldr"', h)

    def test_present_renders_prominent_strip(self):
        state = (_HEAD + "## TL;DR\n- built the wave-2 evidence\n- authors wake to done reviews\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn('class="tldr"', h)
        self.assertIn("built the wave-2 evidence", h)
        # strip sits above the board columns
        self.assertLess(h.find('class="tldr"'), h.find('class="board"'))


class TestPerItemWhy(unittest.TestCase):
    def _one_task(self, cell):
        return (_HEAD +
                "## 🟡 IN FLIGHT (1/3)\n"
                "| id | task | owner | state | PR-state | age | links |\n"
                "|--|--|--|--|--|--|--|\n"
                "| T1 | " + cell + " | o | To Do | — | 1c |  |\n")

    def test_why_rendered_as_prominent_whatwhy_lead(self):
        h = render_html(parse_state(self._one_task("do the thing · why: it matters a lot")),
                        "", now=NOW)
        self.assertIn('<div class="whatwhy">', h)
        self.assertIn("What &amp; why", h)
        self.assertIn("it matters a lot", h)
        # the marker text is gone from the (linkified) title cell
        self.assertNotIn("why: it matters a lot", h)

    def test_whatwhy_leads_before_labeled_fields(self):
        # Defect-2 contract: the What & why paragraph precedes the fields grid.
        h = render_html(parse_state(self._one_task("ship it · why: because reasons")),
                        "", now=NOW)
        self.assertLess(h.find('class="whatwhy"'), h.find('class="fields"'))


class TestAutoLinking(unittest.TestCase):
    def test_bare_url_becomes_anchor_escaped(self):
        state = (_HEAD +
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | see https://x.test/a?b=1&c=2 now | o | To Do | — | 1c |  |\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn('<a href="https://x.test/a?b=1&amp;c=2"', h)
        self.assertIn('target="_blank"', h)
        self.assertIn('rel="noopener noreferrer"', h)

    def test_issue_ref_plain_without_repo(self):
        state = (_HEAD +
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | fix #1650 | o | To Do | — | 1c |  |\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertNotIn("github.com", h)
        self.assertIn("#1650", h)

    def test_issue_ref_linked_with_inferred_repo(self):
        state = (_HEAD +
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | fix #1650 | o | To Do | — | 1c | https://github.com/e/example/pull/1 |\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn('href="https://github.com/e/example/issues/1650"', h)

    def test_issue_ref_linked_via_repo_policy_line(self):
        # `> repo: owner/name` policy line drives #NNN links (no URL in the file).
        state = (_HEAD + "> repo: example-org/example\n\n"
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | #1572 guard | o | In Review | PR-OPEN #1647 | 3h | Design doc §5 |\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn('href="https://github.com/example-org/example/issues/1572"', h)
        self.assertIn('href="https://github.com/example-org/example/issues/1647"', h)
        # a non-URL, non-#NNN ref stays plain and does not break the others
        self.assertIn("Design doc §5", h)

    def test_escape_then_linkify_does_not_eat_anchor_or_leak_html(self):
        # The escape-order bug guard: a cell with BOTH a #ref and angle brackets
        # must yield a real anchor AND an escaped (non-executable) script tag.
        state = (_HEAD + "> repo: o/r\n\n"
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | patch #42 <script>x</script> | o | To Do | — | 1c |  |\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn('href="https://github.com/o/r/issues/42"', h)
        self.assertNotIn("<script>x</script>", h)
        self.assertIn("&lt;script&gt;", h)

    def test_url_linkified_in_both_collapsed_title_and_expanded_field(self):
        # A URL in the task title appears in the (always-present) title, and a URL
        # in the links cell appears in the expanded field — both as anchors.
        state = (_HEAD +
                 "## 🟡 IN FLIGHT (1/3)\n"
                 "| id | task | owner | state | PR-state | age | links |\n"
                 "|--|--|--|--|--|--|--|\n"
                 "| T1 | see https://a.test/x | o | To Do | — | 1c | https://b.test/y |\n")
        h = render_html(parse_state(state), "", now=NOW)
        self.assertIn('href="https://a.test/x"', h)   # collapsed title
        self.assertIn('href="https://b.test/y"', h)   # expanded links field


class TestLegacyIdentical(unittest.TestCase):
    # A legacy STATE.md (no TL;DR, no why:) still renders with every row present
    # and no new-feature markup leaking in.
    def test_legacy_all_rows_present_no_tldr(self):
        m = parse_state((FIX / "STATE.md").read_text())
        h = render_html(m, "", now=NOW)
        for _id in ["A5", "A4", "A6", "T12", "T13", "T9", "T14"]:
            self.assertIn(_id, h)
        self.assertNotIn('class="tldr"', h)
        self.assertNotIn('<div class="why">', h)


class TestCli(unittest.TestCase):
    def test_main_writes_board(self):
        with tempfile.TemporaryDirectory() as d:
            room = pathlib.Path(d) / "docs" / "team-room"; room.mkdir(parents=True)
            (room / "STATE.md").write_text((FIX / "STATE.md").read_text())
            (room / "charter.md").write_text((FIX / "charter.md").read_text())
            script = (pathlib.Path(__file__).resolve().parents[2] / "assets") / "render_board.py"
            r = subprocess.run([sys.executable, str(script), "--room", str(room)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((room / "board.html").exists())

    def test_missing_room_exit2(self):
        with tempfile.TemporaryDirectory() as d:
            script = (pathlib.Path(__file__).resolve().parents[2] / "assets") / "render_board.py"
            r = subprocess.run([sys.executable, str(script), "--room", d + "/nope"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)

if __name__ == "__main__":
    unittest.main()
