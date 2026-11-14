param(
    [Parameter(Mandatory=$true)][string]$PythonRuntime,
    [Parameter(Mandatory=$true)][string]$Wheelhouse,
    [string]$OutputDirectory = "$PSScriptRoot\..\dist\LightweightTrading"
)
# 在 Windows 构建机使用已验收的 Python 运行环境和固定离线 wheel 集合。
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path $PSScriptRoot -Parent
if (Test-Path $OutputDirectory) { throw "输出目录已存在；请选择新目录以保留已有发布包。" }
if (!(Test-Path "$PythonRuntime\python.exe")) { throw "Python 运行环境缺少 python.exe。" }
if (!(Test-Path $Wheelhouse)) { throw "离线依赖 wheel 目录不存在。" }
Push-Location "$ProjectRoot\frontend"
try {
    & npm ci
    if ($LASTEXITCODE -ne 0) { throw "前端依赖安装失败。" }
    & npm run build
    if ($LASTEXITCODE -ne 0) { throw "前端构建失败。" }
} finally { Pop-Location }
New-Item -ItemType Directory -Path $OutputDirectory | Out-Null
Copy-Item $PythonRuntime "$OutputDirectory\python" -Recurse
New-Item -ItemType Directory -Path "$OutputDirectory\app" | Out-Null
& "$OutputDirectory\python\python.exe" -m pip install --no-index --find-links $Wheelhouse --target "$OutputDirectory\app" $ProjectRoot
if ($LASTEXITCODE -ne 0) { throw "离线依赖或项目安装失败；保留输出以便排查。" }
Copy-Item "$PSScriptRoot\trading.cmd" $OutputDirectory
Copy-Item "$ProjectRoot\docs\deployment\windows-acceptance.md" "$OutputDirectory\待验收说明.md"
Write-Output "便携目标已构建；必须完成 Windows 实机验收后才可开放交易能力。"
