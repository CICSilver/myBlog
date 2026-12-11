#!/usr/bin/env python3
"""Validate and optionally normalize encoding, line endings, and common pitfalls
for Windows .bat/.cmd/.ps1 scripts (and .sh helper scripts).

Usage:
    python -u validate_win_script.py [--fix] [--utf8-bat] [--ps7] <file> [<file> ...]
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

UTF8_BOM = b"\xef\xbb\xbf"
UTF16_LE_BOM = b"\xff\xfe"
UTF16_BE_BOM = b"\xfe\xff"


def detect_line_endings(raw: bytes) -> str:
    has_crlf = b"\r\n" in raw
    raw_no_crlf = raw.replace(b"\r\n", b"")
    has_lf = b"\n" in raw_no_crlf
    has_cr = b"\r" in raw_no_crlf
    if has_crlf and not has_lf and not has_cr:
        return "CRLF"
    if has_lf and not has_crlf and not has_cr:
        return "LF"
    if not has_crlf and not has_lf and not has_cr:
        return "NONE"
    return "MIXED"


def decode_best_effort(raw: bytes, ext: str):
    """Return (text, detected_encoding, has_utf8_bom)."""
    if raw.startswith(UTF8_BOM):
        return raw[3:].decode("utf-8"), "utf-8-sig", True
    if raw.startswith((UTF16_LE_BOM, UTF16_BE_BOM)):
        return raw.decode("utf-16"), "utf-16", False
    # Try UTF-8 first, then GBK (CP936)
    try:
        text = raw.decode("utf-8")
        # Pure ASCII is valid in both ASCII/GBK/UTF-8
        enc = "ascii" if raw.isascii() else "utf-8"
        return text, enc, False
    except UnicodeDecodeError:
        text = raw.decode("gbk")
        return text, "gbk", False


def atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".win_guard_", dir=str(path.parent))
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def normalize_newlines(text: str, target_eol: str) -> str:
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return unified.replace("\n", "\r\n") if target_eol == "CRLF" else unified


def fix_file(path: Path, utf8_bat: bool = False) -> str:
    raw = path.read_bytes()
    ext = path.suffix.lower()
    text, _, _ = decode_best_effort(raw, ext)

    if ext in (".bat", ".cmd"):
        normalized = normalize_newlines(text, "CRLF")
        if utf8_bat:
            out = normalized.encode("utf-8")
            label = "UTF-8 (no BOM) + CRLF"
        else:
            try:
                out = normalized.encode("gbk", errors="strict")
                label = "GBK/CP936 (no BOM) + CRLF"
            except UnicodeEncodeError as exc:
                bad_char = normalized[exc.start:exc.end]
                raise ValueError(
                    f"{path.name} contains non-GBK character {bad_char!r} at offset {exc.start}. "
                    "Replace it with ASCII/GBK text, or re-run with --utf8-bat (and ensure line 1 is '@chcp 65001 >nul')."
                ) from exc
    elif ext == ".ps1":
        normalized = normalize_newlines(text, "CRLF")
        out = UTF8_BOM + normalized.encode("utf-8")
        label = "UTF-8 with BOM + CRLF"
    elif ext == ".sh":
        normalized = normalize_newlines(text, "LF")
        out = normalized.encode("utf-8")
        label = "UTF-8 (no BOM) + LF"
    else:
        raise ValueError(f"Unsupported extension for --fix: {ext}")

    atomic_write_bytes(path, out)
    return label


def ps_ast_check(path: Path, ps7_only: bool = False):
    """Run real PowerShell AST parser check via powershell.exe (5.1) or pwsh."""
    exe = shutil.which("pwsh") if ps7_only else (shutil.which("powershell") or shutil.which("pwsh"))
    if not exe:
        return [], ["PowerShell executable not found; skipped AST check."]

    ps_script = (
        "$tokens = $null; $errors = $null; "
        "$p = [System.IO.Path]::GetFullPath($env:WIN_GUARD_TARGET); "
        "[void][System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$tokens, [ref]$errors); "
        "foreach ($e in $errors) { Write-Output ('AST_ERR|' + $e.Extent.StartLineNumber + '|' + $e.Message) }"
    )
    env = os.environ.copy()
    env["WIN_GUARD_TARGET"] = str(path)
    proc = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=20,
    )
    errs = []
    warns = []
    for line in proc.stdout.splitlines():
        if line.startswith("AST_ERR|"):
            _, ln, msg = line.split("|", 2)
            errs.append(f"PS Parser ({Path(exe).name}) line {ln}: {msg}")
    if proc.returncode != 0 and not errs:
        warns.append(f"AST parser returned exit {proc.returncode}: {proc.stderr.strip()[:200]}")
    return errs, warns


def check_file(path: Path, utf8_bat: bool = False, ps7_only: bool = False):
    errors = []
    warnings = []
    raw = path.read_bytes()
    ext = path.suffix.lower()
    eol = detect_line_endings(raw)
    has_non_ascii = not raw.isascii()

    try:
        text, enc, has_bom = decode_best_effort(raw, ext)
    except UnicodeDecodeError as exc:
        return [f"Cannot decode as UTF-8 or GBK: {exc}"], [], "UNKNOWN", eol

    lines = text.splitlines()

    if ext in (".bat", ".cmd"):
        if has_bom:
            errors.append("UTF-8 BOM detected! cmd.exe will corrupt line 1 (e.g., '锘縸@echo' not recognized).")
        if enc == "utf-16":
            errors.append("UTF-16 encoding detected! cmd.exe cannot execute UTF-16 batch files.")
        if eol in ("LF", "MIXED"):
            errors.append(f"Line endings are {eol} (must be CRLF). LF causes cmd.exe pointer drift and truncated commands.")

        chcp_lines = [
            i + 1 for i, ln in enumerate(lines)
            if re.search(r"\bchcp\s+65001\b", ln, re.I)
        ]
        if enc == "utf-8" and has_non_ascii:
            if not utf8_bat:
                warnings.append("File is UTF-8 with non-ASCII chars. Prefer GBK/CP936 for safest Chinese-path compatibility, or pass --utf8-bat.")
            if not chcp_lines or chcp_lines[0] > 2:
                errors.append("UTF-8 .bat with non-ASCII chars must set '@chcp 65001 >nul' on line 1 (or line 2 right after '@echo off').")
        if chcp_lines and enc == "gbk":
            errors.append(f"Line {chcp_lines[0]} runs 'chcp 65001' inside a GBK-encoded .bat file (guaranteed garbled text / broken paths).")

        for idx, ln in enumerate(lines, 1):
            stripped = ln.strip()
            if stripped.lower().startswith(("rem ", "::")):
                continue
            # Check trailing backslash inside quoted %~dp0 passed to CLI
            if re.search(r'"[^"]*%~dp0"', ln, re.I):
                warnings.append(
                    f"Line {idx}: '\"%~dp0\"' ends with a backslash (\\\" escapes the closing quote in Windows CLI args). "
                    "Strip trailing backslash first."
                )

    elif ext == ".ps1":
        if eol in ("LF", "MIXED"):
            warnings.append(f"Line endings are {eol}; CRLF is recommended for Windows PowerShell 5.1 compatibility.")
        if has_non_ascii and not has_bom:
            errors.append("Non-ASCII .ps1 lacks UTF-8 BOM! Windows PowerShell 5.1 will misread UTF-8 as GBK and eat quotes.")
        if not ps7_only:
            has_req7 = any(re.match(r"^\s*#Requires\s+-Version\s+7", ln, re.I) for ln in lines[:10])
            if not has_req7:
                for idx, ln in enumerate(lines, 1):
                    if ln.lstrip().startswith("#"):
                        continue
                    if re.search(r"&&|\|\||\?\?|-Parallel\b|\$IsWindows\b", ln):
                        warnings.append(
                            f"Line {idx}: Possible PowerShell 7+ syntax detected without '#Requires -Version 7.0': {ln.strip()[:80]}"
                        )
            ast_errs, ast_warns = ps_ast_check(path, ps7_only=False)
            errors.extend(ast_errs)
            warnings.extend(ast_warns)
        else:
            ast_errs, ast_warns = ps_ast_check(path, ps7_only=True)
            errors.extend(ast_errs)
            warnings.extend(ast_warns)

    elif ext == ".sh":
        if has_bom:
            errors.append("UTF-8 BOM detected in .sh script! Linux/WSL shells reject BOM before shebang.")
        if eol in ("CRLF", "MIXED"):
            errors.append(f"Line endings are {eol} (must be LF for Linux/WSL .sh scripts).")

    return errors, warnings, enc + ("+BOM" if has_bom else ""), eol


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate / normalize Windows scripts (.bat, .cmd, .ps1, .sh).")
    parser.add_argument("files", nargs="+", help="Script file paths to check or fix")
    parser.add_argument("--fix", action="store_true", help="Atomically rewrite files to target encoding and line endings before checking")
    parser.add_argument("--utf8-bat", action="store_true", help="Encode .bat/.cmd as UTF-8 (no BOM) instead of default GBK/CP936")
    parser.add_argument("--ps7", action="store_true", help="Treat .ps1 as PowerShell 7+ only")
    args = parser.parse_args()

    exit_code = 0
    for f in args.files:
        p = Path(f)
        if not p.exists():
            print(f"[ERROR] File not found: {p}")
            exit_code = 1
            continue

        if args.fix:
            try:
                fixed_desc = fix_file(p, utf8_bat=args.utf8_bat)
                print(f"[FIXED] {p} -> {fixed_desc}")
            except Exception as exc:
                print(f"[ERROR] Fix failed for {p}: {exc}")
                exit_code = 1
                continue

        errs, warns, enc_label, eol = check_file(p, utf8_bat=args.utf8_bat, ps7_only=args.ps7)
        status = "FAIL" if errs else ("WARN" if warns else "PASS")
        print(f"[{status}] {p} (encoding={enc_label}, eol={eol})")
        for e in errs:
            print(f"  ERROR: {e}")
        for w in warns:
            print(f"  WARN : {w}")
        if errs:
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
