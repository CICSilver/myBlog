<!-- WIN-SHELL-GUARD:START -->
7. **Windows PowerShell 传参与批处理脚本防绊脚规范**：
   - **禁止复杂内联命令引号嵌套**：在 PowerShell 中执行超过 2 行、或含双引号/反斜杠/f-string/`$` 的 Python/Node 逻辑时，**禁止**写 `python -c "..."` / `node -e "..."`；一律先 `write_file` 到临时脚本再 `python -u script.py`，或使用单引号 Here-String 管道（`@'...'@ | python -u -`）。
   - **远端与嵌套 Shell 严防本地提前展开**：调用 `ssh`、`wsl` 或嵌套 `powershell -Command` 时，远端命令一律用单引号 `'...'` 或 `@'...'@ | ssh ... bash -s` 管道传递，严防本地 PowerShell 提前展开 `$var` / `$()` 或拦截 `>` 重定向。
   - **禁止在 PowerShell 中混用 Unix 语法与冲突别名**：禁用 Bash Heredoc（`<<EOF`）、`ls -la`、`sed`、`head`、`rm -rf`、`VAR=val cmd`；调用真实 curl 必须写 `curl.exe`；同脚本内不要混用不同字段的 `Select-Object` 隐式表格输出（改用 `ForEach-Object` 拼文本或 `Out-String`）。
   - **`.bat`/`.ps1` 编码与换行铁律（两者 BOM 相反）**：创建或修改 `.bat`/`.cmd`/`.ps1` 前先激活 `windows-script-guard` 技能；`.bat`/`.cmd` 必须**无 BOM + CRLF + 优先 GBK(`cp936`)**（避免 LF/`chcp 65001` 引发 `'xx' 不是内部或外部命令`），传 `%~dp0` 前必去尾反斜杠；兼容 PowerShell 5.1 的含中文 `.ps1` 必须 **UTF-8 with BOM + CRLF**。写完必用 `validate_win_script.py --fix` 落盘校验并非交互实测。
<!-- WIN-SHELL-GUARD:END -->
