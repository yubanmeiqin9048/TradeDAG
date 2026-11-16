param(
    [Parameter(Mandatory=$true)][string]$PythonRuntime,
    [Parameter(Mandatory=$true)][string]$Wheelhouse,
    [string]$BuildPython = "$PSScriptRoot\..\.venv\Scripts\python.exe",
    [string]$NpmCache = "",
    [string]$OutputDirectory = "$PSScriptRoot\..\dist\LightweightTrading"
)
# 在 Windows 构建机使用已验收的 Python 运行环境和固定离线 wheel 集合。
$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path -LiteralPath (Split-Path $PSScriptRoot -Parent)).Path
$PythonRuntime = (Resolve-Path -LiteralPath $PythonRuntime).Path
$Wheelhouse = (Resolve-Path -LiteralPath $Wheelhouse).Path
$BuildPython = (Resolve-Path -LiteralPath $BuildPython).Path
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $OutputDirectory) { throw "输出目录已存在；请选择新目录以保留已有发布包。" }
if (!(Test-Path -LiteralPath "$PythonRuntime\python.exe")) { throw "Python 运行环境缺少 python.exe。" }
if (Test-Path -LiteralPath "$PythonRuntime\pyvenv.cfg") { throw "运行环境必须可复制独立运行，不能使用依赖原安装路径的虚拟环境。" }
if ($OutputDirectory.StartsWith($PythonRuntime + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw "输出目录不能位于待复制的 Python 运行环境内。"
}
Push-Location "$ProjectRoot\web"
try {
    $NpmArguments = @('ci', '--offline', '--no-audit', '--no-fund')
    if ($NpmCache) { $NpmArguments += @('--cache', (Resolve-Path -LiteralPath $NpmCache).Path) }
    & npm @NpmArguments
    if ($LASTEXITCODE -ne 0) { throw "前端依赖安装失败。" }
    & npm run build
    if ($LASTEXITCODE -ne 0) { throw "前端构建失败。" }
} finally { Pop-Location }
# 先用构建机已安装的 build/setuptools/wheel 生成 wheel，离线安装不触发隔离构建。
$WheelDirectory = Join-Path $ProjectRoot 'dist\portable-wheels'
New-Item -ItemType Directory -Path $WheelDirectory -Force | Out-Null
& $BuildPython -m build --wheel --no-isolation --outdir $WheelDirectory $ProjectRoot
if ($LASTEXITCODE -ne 0) { throw "离线项目 wheel 构建失败，未创建便携目标。" }
$ProjectWheel = Get-Item -LiteralPath (Join-Path $WheelDirectory 'local_trading-0.1.0-py3-none-any.whl')
New-Item -ItemType Directory -Path $OutputDirectory | Out-Null
Copy-Item -LiteralPath $PythonRuntime -Destination "$OutputDirectory\python" -Recurse
New-Item -ItemType Directory -Path "$OutputDirectory\app" | Out-Null
& "$OutputDirectory\python\python.exe" -m pip install --no-index --find-links $Wheelhouse --only-binary=:all: --target "$OutputDirectory\app" $ProjectWheel.FullName
if ($LASTEXITCODE -ne 0) { throw "离线依赖或项目安装失败；保留输出以便排查。" }
Copy-Item -LiteralPath "$PSScriptRoot\trading.cmd" -Destination $OutputDirectory
Copy-Item -LiteralPath "$ProjectRoot\docs\deployment\windows-acceptance.md" -Destination "$OutputDirectory\待验收说明.md"
Write-Output "便携目标已构建；必须完成 Windows 实机验收后才可开放交易能力。"
