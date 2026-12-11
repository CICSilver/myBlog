---
name: windows-script-guard
description: >-
  Windows `.bat` / `.cmd` / `.ps1` 脚本编码、换行符、语法防踩坑与自动校验指南。
  只要需要在 Windows 上创建、修改、封装双击启动器或排查 `.bat` / `.cmd` / `.ps1` 脚本
  （以及遇到 `'xxx' 不是内部或外部命令`、中文乱码、PowerShell 5.1 吃引号、`%~dp0` 吞参数、
  stderr 误中断等问题）时激活此技能。Use whenever creating, editing, or debugging Windows
  `.bat`, `.cmd`, or `.ps1` scripts.
---

# Windows Script Guard (`.bat` / `.cmd` / `.ps1` 防翻车规范)

写 Windows 脚本时，常规文件写入工具默认输出 **UTF-8 无 BOM + LF (`\n`)**，这在 `cmd.exe` 和 Windows 自带 PowerShell 5.1 下极易第一遍就炸。写完或修改任何 Windows 脚本后，必须按本规范落盘并用配套脚本校验。

---

## 1. 编码、BOM 与换行符黄金矩阵（切忌写反！）

| 文件类型 | 目标运行环境 | 推荐编码 | BOM | 换行符 | 写错的典型症状 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`.bat` / `.cmd`** | `cmd.exe`（默认中文系统 CP936） | **GBK (`cp936`)**（纯英文可用 ASCII） | **严禁带 BOM** | **必须 CRLF** | 带 BOM 首行报 `'锘縸@echo' 不是内部或外部命令`；用 LF 或乱切 `chcp 65001` 导致字节指针错位，把下句命令拦腰截断（如 `where` 变 `'ere'`、`EXIT_CODE` 变 `'IT_CODE'`）。 |
| **`.ps1`** | 双击/外部调 `powershell.exe` 5.1（兼容 7+） | **UTF-8 with BOM (`utf-8-sig`)** | **含中文必带 BOM** | **必须 CRLF** | 无 BOM 含中文时，PS 5.1 按 GBK 解码，中文尾字节会与 `"` 粘连吞掉闭合引号导致语法崩溃。 |
| **`.sh`** | WSL / 远端 Linux | **UTF-8** | **无 BOM** | **必须 LF** | 带 CRLF 报 `/bin/bash^M: bad interpreter` 或变量尾部多出 `\r`。 |

> **关于 `.bat` 编码与 `chcp 65001`（含 Agent 终端 65001 vs 双击 936 分裂坑）**：
> * **最稳工程实践**：让 `.bat` 外壳尽量保持**纯 ASCII + CRLF**（在 CP936 和 CP65001 下均 100% 无歧义），把中文提示与交互逻辑放进由它启动的 `.ps1`（UTF-8 with BOM）或 `.py`（UTF-8）里。
> * 若 `.bat` 内部必须含中文且可能放在中文路径（如 `G:\我的云端硬盘\...`）双击：**保存为 GBK (`cp936`) + CRLF + 无 BOM，不要写 `chcp 65001`**，避免 `%~dp0` 乱码和旧工具不兼容。
> * 若脚本输出确实必须 UTF-8：文件必须 **UTF-8 无 BOM + 严格 CRLF**，且**第一行**必须是 `@chcp 65001 >nul`，之前不得有任何中文注释或非 ASCII 字符。
> * **终端验收切忌被父进程代码页误导**：IDE/Agent 终端常将 `Active code page` 设为 `65001`，而桌面双击默认是系统 `OEMCP=936`。Agent 验收 GBK `.bat` 时必须显式切回 936 模拟真实双击：`cmd /c "chcp 936 >nul && call \"C:\path\to\script.bat\" --no-pause"`。

---

## 2. `.bat` / `.cmd` 必避暗坑与安全样板

1. **`%~dp0` 末尾反斜杠吞引号**：
   `%~dp0` 自带末尾 `\`，写成 `-Dir "%~dp0"` 会展开为 `-Dir "C:\foo\"`，在 Windows CLI 规则下 `\"` 变成字面引号，毁掉后面所有参数。必须先去尾斜杠：
   ```bat
   @echo off
   setlocal
   set "SCRIPT_DIR=%~dp0"
   if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
   ```
2. **避免直接用 `write_file` 交付 `.bat`**：
   写完后立刻跑本技能自带的校验/修复脚本自动转为标准编码和 CRLF。
3. **双击启动器支持非交互测试**：
   双击给用户看的 `.bat` 可用 `pause` 留屏，但建议支持 `--no-pause` 参数（或检测环境变量），方便 Agent 在交付前无阻塞冒烟测试：
   ```bat
   @echo off
   setlocal
   set "SCRIPT_DIR=%~dp0"
   if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"

   powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%\run_task.ps1" %*
   set "RC=%ERRORLEVEL%"

   if /I not "%~1"=="--no-pause" (
       echo.
       if not "%RC%"=="0" (
           echo [FAILED] Exit code: %RC%
       ) else (
           echo [DONE] Completed successfully.
       )
       pause
   )
   exit /b %RC%
   ```
4. **延迟扩展慎用**：`setlocal EnableDelayedExpansion` 会把路径或文本中的 `!` 吞掉；只在 `for` / `if (...)` 块内确实需要动态读取变量时局部开启。

---

## 3. `.ps1` 跨版本兼容（PS 5.1 / 7+）与原生命令坑

1. **双击默认跑的是系统内置 `powershell.exe`（5.1）**：
   面向终端用户或系统计划任务的 `.ps1` 严禁使用 PS 7+ 专属语法：`&&`、`||`、`??`、`? :`、`ForEach-Object -Parallel`、`$IsWindows`。若脚本仅限 7+，顶行加 `#Requires -Version 7.0` 并在启动 `.bat` 中显式调 `pwsh.exe`。
2. **PS 5.1 中 `$ErrorActionPreference = 'Stop'` 遇原生命令 stderr 会误杀**：
   `wsl`、`git`、`ssh`、`curl.exe` 等原生程序常把正常进度写到 stderr，在 PS 5.1 的 `'Stop'` 模式下会触发 `NativeCommandError` 直接终止脚本。调用原生命令前局部切换并显式检查 `$LASTEXITCODE`：
   ```powershell
   $prevEAP = $ErrorActionPreference
   $ErrorActionPreference = 'Continue'
   try {
       & git status 2>&1 | Out-Host
       if ($LASTEXITCODE -ne 0) { throw "git exited with $LASTEXITCODE" }
   } finally {
       $ErrorActionPreference = $prevEAP
   }
   ```
3. **禁用同脚本混用不同字段的 `Select-Object` 隐式表格**：
   PowerShell 默认 `Format-Table` 按第一个对象的列宽锁定输出流，后续不同字段的 `Select-Object` 会被吞成空行；改用 `ForEach-Object { "..." }` 输出纯文本或接 `| Out-String`。
4. **原生工具防别名冲突**：调用真 `curl` 必须写 `curl.exe`，避免命中 `Invoke-WebRequest` 别名；删除/列目录/过滤写标准 cmdlet，不用 `ls -la`、`rm -rf`、`sed`、`head`。
5. **后台子进程句柄隔离**：禁止对会拉起常驻后台进程（服务/隧道/`sshd`）的命令用 `$out = ... 2>&1` 或 `Start-Process -Wait`。

---

## 4. 强制落盘与交付验收 SOP

写完或改完任何 `.bat` / `.cmd` / `.ps1` 后，必须按顺序执行：

1. **自动规范编码/换行 + 静态与 AST 校验**（脚本位于本技能目录的 `scripts/validate_win_script.py`）：
   ```powershell
   # 一键修正编码与换行符并执行全量静态 + PS 5.1 AST 语法检查
   python -u "<skill_dir>\scripts\validate_win_script.py" --fix "<target_file>"
   ```
   * `.bat` 若确需 UTF-8 无 BOM（而非默认 GBK），追加 `--utf8-bat`。
   * 若只想检查不改写，省略 `--fix`。
2. **真实环境非交互冒烟测试**（至少跑通语法解析与入口路径）：
   * `.bat`（GBK 模拟真实双击 CP936）：`cmd /c "chcp 936 >nul && call ""C:\path\to\script.bat"" --no-pause"`（检查无 `'xxx' 不是内部或外部命令`、无乱码、退出码符合预期）。
   * `.ps1`：`powershell.exe -NoProfile -ExecutionPolicy Bypass -File "C:\path\to\script.ps1" -WhatIf`（或脚本自身的 `-DryRun` / `-Help` 参数）。
