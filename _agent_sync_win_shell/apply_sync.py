#!/usr/bin/env python3
"""Idempotent sync helper for Windows PowerShell & Batch guardrails.

Copies `windows-script-guard` skill and merges guardrail snippets into:
  - ~/.gemini/config/skills/windows-script-guard & ~/.gemini/config/GEMINI.md
  - ~/.codex/skills/windows-script-guard         & ~/.codex/AGENTS.md (if ~/.codex exists or --force-codex)
"""

import argparse
import re
import shutil
from pathlib import Path

START_MARKER = "<!-- WIN-SHELL-GUARD:START -->"
END_MARKER = "<!-- WIN-SHELL-GUARD:END -->"


def upsert_marked_block(target_file: Path, snippet_text: str) -> str:
    block = snippet_text.strip()
    target_file.parent.mkdir(parents=True, exist_ok=True)
    if not target_file.exists():
        target_file.write_text(block + "\n", encoding="utf-8")
        return "created"

    existing = target_file.read_text(encoding="utf-8")
    pattern = re.compile(
        re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER),
        re.S,
    )
    if pattern.search(existing):
        updated = pattern.sub(lambda _: block, existing, count=1)
        action = "updated"
    else:
        sep = "\n\n" if existing.strip() else ""
        updated = existing.rstrip() + sep + block + "\n"
        action = "appended"

    target_file.write_text(updated, encoding="utf-8")
    return action


def sync_skill(src_skill: Path, dst_skill: Path) -> None:
    dst_skill.parent.mkdir(parents=True, exist_ok=True)
    if dst_skill.exists():
        shutil.rmtree(dst_skill)
    shutil.copytree(src_skill, dst_skill)


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply Windows PowerShell & Batch guardrails locally.")
    parser.add_argument("--force-codex", action="store_true", help="Create ~/.codex config even if ~/.codex does not exist yet")
    args = parser.parse_args()

    bundle_dir = Path(__file__).resolve().parent
    src_skill = bundle_dir / "windows-script-guard"
    gemini_snippet = (bundle_dir / "snippets" / "gemini_rule.md").read_text(encoding="utf-8")
    codex_snippet = (bundle_dir / "snippets" / "codex_agents_rule.md").read_text(encoding="utf-8")

    home = Path.home()

    # 1. Antigravity (~/.gemini/config)
    gemini_root = home / ".gemini" / "config"
    sync_skill(src_skill, gemini_root / "skills" / "windows-script-guard")
    g_action = upsert_marked_block(gemini_root / "GEMINI.md", gemini_snippet)
    print(f"[Antigravity] Skill synced -> {gemini_root / 'skills' / 'windows-script-guard'}")
    print(f"[Antigravity] GEMINI.md {g_action} -> {gemini_root / 'GEMINI.md'}")

    # 2. Codex (~/.codex)
    codex_root = home / ".codex"
    if codex_root.exists() or args.force_codex:
        sync_skill(src_skill, codex_root / "skills" / "windows-script-guard")
        c_action = upsert_marked_block(codex_root / "AGENTS.md", codex_snippet)
        print(f"[Codex] Skill synced -> {codex_root / 'skills' / 'windows-script-guard'}")
        print(f"[Codex] AGENTS.md {c_action} -> {codex_root / 'AGENTS.md'}")
    else:
        print(f"[Codex] Skipped ({codex_root} not found; pass --force-codex to force create)")


if __name__ == "__main__":
    main()
