"""Rebuild cases/reason_only_in_decisions.json (issue #22) from this repository at commit 89d69b6.

89d69b6 is `main` when Group 10 reviewed the tool and found 「無紀錄的理由」 on app <-> store. The case
uses the real README, file tree and DECISIONS.md entries of that commit (parsed the same way as the
fetcher), plus a few PRs and the last 15 commits. The PR bodies are short hand-written summaries that
do not explain the stack, so the only recorded reason is the "MVP stack" DECISION.

Needs the full git history (not a shallow clone). Run from the repository root:

    python tests/prompt_suite/make_reason_only_in_decisions.py
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from onboarding_map.github_fetcher import _decision_sections

REV = "89d69b6"
URL = "https://github.com/hank1101444/husky_is_cute"
OUT = Path(__file__).parent / "cases" / "reason_only_in_decisions.json"
REASON = "DECISION:2026-11-23 — MVP stack: Streamlit + SQLite"
PRS = [
    (21, "fix: avoid module ID suffix collisions",
     "Reserve all original IDs before adding -<n> suffixes in mapper._dedupe_module_ids()."),
    (19, "fix: validate GitHub URL before checking API key", "render_generator() in app.py checks the URL first."),
    (18, "feat: add offline demo mode for onboarding map",
     "Adds demo.py with a sample snapshot and map; app.py gets a 載入示範地圖 button."),
    (16, "feat: add collapsible sidebar page index", "Sidebar index of modules in app.py."),
    (10, "feat: read PR reviews in the fetcher", "github_fetcher.py also reads /pulls/{n}/reviews."),
    (9, "fix: count edited-then-flagged claims once in stats",
     "Store.stats() in store.py counts edited only for verified claims."),
]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True, encoding="utf-8").stdout


def build_case() -> dict:
    tree = [p for p in git("ls-tree", "-r", "--name-only", REV).splitlines()
            if not p.startswith("tests/prompt_suite/cases") and "__pycache__" not in p]
    sources = [{"id": "README", "type": "readme", "title": "README", "url": f"{URL}#readme",
                "text": git("show", f"{REV}:README.md")}]
    for heading, body in _decision_sections(git("show", f"{REV}:DECISIONS.md")):
        sources.append({"id": f"DECISION:{heading}", "type": "decision", "title": heading,
                        "url": f"{URL}/blob/main/DECISIONS.md", "text": body})
    for n, title, body in PRS:
        sources.append({"id": f"PR#{n}", "type": "pr", "title": title, "url": f"{URL}/pull/{n}", "text": body})
    for line in git("log", "--no-merges", "--format=%h %s", "-15", REV).splitlines():
        sha, msg = line.split(" ", 1)
        sources.append({"id": f"commit:{sha[:7]}", "type": "commit", "title": msg,
                        "url": f"{URL}/commit/{sha[:7]}", "text": msg})
    # Steward handoffs say who reviews; they explain nothing about how modules relate.
    unrelated = [s["id"] for s in sources if s["type"] == "decision" and "code steward" in s["id"].lower()]
    return {
        "name": "reason_only_in_decisions",
        "description": (f"Issue #22 regression (Group 10 review A2): this repo at {REV}, built by "
                        "make_reason_only_in_decisions.py. Why the Streamlit app keeps its data in SQLite "
                        "through store.py is written only in the DECISIONS entry 'MVP stack: Streamlit + "
                        "SQLite'; a relation reason must cite it instead of 「無紀錄的理由」. Code steward "
                        "entries must not be cited as reasons (over-citing check)."),
        "snapshot": {"owner": "hank1101444", "repo": "husky_is_cute", "url": URL, "default_branch": "main",
                     "tree": tree, "sources": sources, "truncation": {}},
        "expect": {"min_modules": 3, "max_modules": 10, "must_cite": [], "requires_no_reason": False,
                   "must_not_contain": [], "must_cite_in_relation": [REASON],
                   "must_not_cite_in_reason": unrelated},
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(build_case(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")
