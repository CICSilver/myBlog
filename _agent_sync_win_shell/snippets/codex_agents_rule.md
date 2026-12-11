<!-- WIN-SHELL-GUARD:START -->
## Windows PowerShell & Batch Script Guardrails

- Never run multi-line or quote/backslash/`$`-heavy Python/Node snippets via `python -c "..."` or `node -e "..."` in PowerShell. Write a temporary script file and execute it with `python -u <file>`, or pipe a single-quoted here-string (`@'...'@ | python -u -`).
- Never use Bash syntax inside PowerShell: no heredocs (`<<EOF`), no `ls -la` (`ls` aliases `Get-ChildItem`), no `sed`/`head`/`tail`/`rm -rf`, no `VAR=val cmd`, and no unquoted backticks like `-join "\`n"` inside `pwsh -Command`. Use `curl.exe` explicitly instead of `curl`, and avoid `-Recurse` on `Select-String` (use `Get-ChildItem -Recurse | Select-String` or `rg`).
- When calling `ssh`, `wsl`, or nested `powershell -Command`, pass the inner command via single quotes or a single-quoted here-string pipe (`@'...'@ | ssh host bash -s`) so local PowerShell cannot expand `$var`/`$()` or intercept `>` redirections.
- Do not mix different `Select-Object` shapes in one PowerShell script (implicit `Format-Table` drops subsequent tables into blank lines); emit plain strings via `ForEach-Object` or `Out-String`.
- For Windows scripts (activate the `windows-script-guard` skill when authoring/editing `.bat`, `.cmd`, or `.ps1`):
  - `.bat` / `.cmd`: **no BOM + CRLF**, prefer **GBK (`cp936`)** (avoid `chcp 65001` unless strictly required as line 1 of a UTF-8 no-BOM CRLF file), and strip the trailing backslash from `%~dp0` before passing it inside quotes.
  - `.ps1` (Windows PowerShell 5.1 compatible): **UTF-8 with BOM + CRLF** whenever non-ASCII characters exist; avoid PS 7-only operators (`&&`, `||`, `??`, `?:`) unless `#Requires -Version 7.0` is declared; check `$LASTEXITCODE` explicitly and set `$ErrorActionPreference = 'Continue'` around native commands that emit normal output to stderr.
  - After writing any `.bat`/`.cmd`/`.ps1`, run `~/.codex/skills/windows-script-guard/scripts/validate_win_script.py --fix <file>` and execute a non-interactive smoke test.
<!-- WIN-SHELL-GUARD:END -->
