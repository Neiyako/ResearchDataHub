# ResearchDataHub 卸载脚本（Windows / PowerShell 5.1+）。
#
# 默认只预览；确认删除仓库内 .venv 时加 -Yes。
# 绝不删除研究数据：状态根（默认 $env:USERPROFILE\.rdh）始终保留。
#
# 用法：
#   .\scripts\uninstall.ps1
#   .\scripts\uninstall.ps1 -Yes
#   .\scripts\uninstall.ps1 -Yes -Root 'D:\rdh'

[CmdletBinding()]
param(
    [switch]$Yes,
    [string]$Root = ''
)

$ErrorActionPreference = 'Stop'

if (-not $Root) {
    $Root = Join-Path $env:USERPROFILE '.rdh'
}
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $RepoRoot '.venv'

Write-Host '== ResearchDataHub 卸载 =='
Write-Host "  将删除 : $Venv"
Write-Host "  会保留 : $Root（研究数据、Manifest、凭据）"
Write-Host "  会保留 : $env:USERPROFILE\.claude\skills 与 .codex\skills 中由其他方式安装的内容"
Write-Host ''

if (-not $Yes) {
    Write-Host '这是预览。确认删除请重新运行：.\scripts\uninstall.ps1 -Yes'
    exit 0
}

if (Test-Path $Venv) {
    Remove-Item -Recurse -Force -Path $Venv
    Write-Host "已删除虚拟环境：$Venv"
} else {
    Write-Host "虚拟环境不存在，无需删除：$Venv"
}

Write-Host ''
Write-Host '如需移除 Agent Skills，请运行：'
Write-Host '  .\scripts\install_skills.ps1 -Uninstall'
Write-Host '如需彻底删除研究数据（不可恢复），请自行确认后执行：'
Write-Host "  Remove-Item -Recurse -Force -Path '$Root'"
exit 0
