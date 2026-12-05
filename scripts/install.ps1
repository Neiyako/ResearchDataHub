# ResearchDataHub 安装脚本（Windows / PowerShell 5.1+）。
#
# 只改动两处：仓库内 .venv，以及 RDH 状态根（默认 $env:USERPROFILE\.rdh）。
# 不需要管理员权限，不修改系统 PATH。
#
# 用法：
#   .\scripts\install.ps1
#   .\scripts\install.ps1 -DryRun
#   .\scripts\install.ps1 -Root 'D:\rdh'
#   .\scripts\install.ps1 -NoSci
#   .\scripts\install.ps1 -NoSkills
#
# 退出码：0 成功；1 安装失败；2 参数/环境不满足。

[CmdletBinding()]
param(
    [switch]$DryRun,
    [string]$Root = '',
    [string]$Python = 'python',
    [switch]$NoSci,
    [switch]$NoSkills
)

$ErrorActionPreference = 'Stop'

if (-not $Root) {
    $Root = Join-Path $env:USERPROFILE '.rdh'
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$Venv     = Join-Path $RepoRoot '.venv'
$Extras   = if ($NoSci) { 'api,mcp' } else { 'api,mcp,sci' }

function Invoke-Step {
    param([string]$Description, [scriptblock]$Action)
    if ($DryRun) {
        Write-Host "  [dry-run] $Description"
        return
    }
    & $Action
}

if (-not (Test-Path (Join-Path $RepoRoot 'pyproject.toml'))) {
    Write-Error 'pyproject.toml not found; run from the RDH repository'
    exit 2
}

$PythonCommand = Get-Command $Python -ErrorAction SilentlyContinue
if (-not $PythonCommand) {
    Write-Error "python not found: $Python"
    exit 2
}

& $PythonCommand.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Error "RDH requires Python >= 3.12"
    exit 2
}

Write-Host '== ResearchDataHub 安装 =='
Write-Host "  仓库      : $RepoRoot"
Write-Host "  虚拟环境  : $Venv"
Write-Host "  状态根    : $Root"
Write-Host "  可选依赖  : $Extras"
if ($DryRun) { Write-Host '  DRY-RUN：不会写入任何文件' }
Write-Host ''

$VenvPython = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $VenvPython)) {
    Write-Host '-- 创建虚拟环境 --'
    Invoke-Step -Description "$Python -m venv $Venv" -Action { & $PythonCommand.Source -m venv $Venv }
}

Write-Host '-- 安装 RDH 与依赖 --'
$InstallSpec = ".$([char]91)$Extras$([char]93)"
Invoke-Step -Description "$VenvPython -m pip install --upgrade pip" -Action { & $VenvPython -m pip install --upgrade pip }
Invoke-Step -Description "$VenvPython -m pip install -e $InstallSpec" -Action {
    Push-Location $RepoRoot
    try { & $VenvPython -m pip install -e $InstallSpec }
    finally { Pop-Location }
}

Write-Host ''
Write-Host '-- 初始化状态目录与 Manifest --'
Invoke-Step -Description "$VenvPython -m researchdatahub.cli.main init --root `"$Root`"" -Action {
    Push-Location $RepoRoot
    try { & $VenvPython -m researchdatahub.cli.main init --root $Root }
    finally { Pop-Location }
}

if (-not $NoSkills) {
    Write-Host ''
    Write-Host '-- 安装 Agent Skills（Claude Code / Codex）--'
    $SkillsScript = Join-Path $RepoRoot 'scripts\install_skills.ps1'
    if (Test-Path $SkillsScript) {
        Invoke-Step -Description "& $SkillsScript" -Action {
            & $SkillsScript
            if ($LASTEXITCODE -ne 0) { Write-Warning 'Skills 安装未完成；可稍后手动执行 scripts\install_skills.ps1' }
        }
    } else {
        Write-Warning '未找到 scripts\install_skills.ps1，跳过'
    }
}

Write-Host ''
Write-Host '== 完成 =='
Write-Host "  体检      : $VenvPython -m researchdatahub.cli.main doctor --root `"$Root`""
Write-Host "  版本      : $VenvPython -m researchdatahub.cli.main version"
Write-Host "  查看 Agent: $VenvPython -m researchdatahub.cli.main agent list"
Write-Host "  注册 MCP  : $VenvPython -m researchdatahub.cli.main agent config --client claude"
Write-Host ''
Write-Host '  提示：若 rdh 不在 PATH 上，使用上面的绝对路径调用。'
exit 0
