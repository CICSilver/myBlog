# 临时同步包：Windows PowerShell & 批处理防绊脚规则与技能

本目录仅用于跨机器临时同步 Antigravity / Codex 的全局规则与 `windows-script-guard` 技能，同步完成后可直接删除本目录并提交删除。

## 另一台机器一键同步步骤

```powershell
git pull
python -u _agent_sync_win_shell/apply_sync.py
```

脚本会自动且幂等地完成：
1. 安装 `windows-script-guard` 技能至 `~/.gemini/config/skills/windows-script-guard` 与 `~/.codex/skills/windows-script-guard`（若 `~/.codex` 存在）。
2. 按 `<!-- WIN-SHELL-GUARD:START -->` 标记将精简硬约束追加/更新至 `~/.gemini/config/GEMINI.md` 和 `~/.codex/AGENTS.md`（不破坏原有内容，重复执行不会叠加）。

## 同步完成后的清理命令

```powershell
Remove-Item -Recurse -Force _agent_sync_win_shell
git add -A _agent_sync_win_shell
git commit -m "chore: remove temporary windows-shell-guard sync bundle"
git push
```
