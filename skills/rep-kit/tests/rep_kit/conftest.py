"""Pytest options for the rep-kit test package.

`--update-golden` regenerates the checked-in golden fixtures (every
claude-code and pi combo in GOLDEN_COMBOS x both skills) in place instead of
failing the comparison; see TestGoldenRender. The fixtures live at the repo
level, in `scripts/tests/fixtures/rep-kit-goldens/` (outside the skill folder,
so the AppSec scanner's 60-file limit isn't hit).
"""
from __future__ import annotations


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Regenerate rep-kit golden fixture files in place, then skip the "
             "comparison test.",
    )
