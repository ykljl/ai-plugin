# 用 Python 3.13.17 构建 Windows x64 独立 ZIP，最终用户无需另装 Python。
[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$')]
    [string]$Version = '0.5.0',
    [switch]$PrepareOnly
)

$ErrorActionPreference = 'Stop'
$projectDirectory = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$buildDirectory = Join-Path $projectDirectory '.build'
$binaryDirectory = Join-Path $buildDirectory 'bundles'
$buildTemporary = Join-Path $buildDirectory 'temp'
$buildVenv = Join-Path $buildDirectory 'venv'
$distDirectory = Join-Path $projectDirectory 'dist'
$bootstrapPython = @('-3.13', '-B')
$expectedRuntime = '3.13.17|AMD64'
$desktopEntry = Join-Path $projectDirectory 'desktop_entry.py'

# 使用函数检查原生程序退出码，防止打包失败后继续生成旧文件的 ZIP。
function Assert-NativeSuccess([string]$Operation) {
    if ($LASTEXITCODE -ne 0) {
        throw "$Operation exited with code $LASTEXITCODE."
    }
}

New-Item -Path $buildTemporary -ItemType Directory -Force | Out-Null
$savedTemporary = $env:TEMP
$savedTmp = $env:TMP
$savedPyInstallerConfig = $env:PYINSTALLER_CONFIG_DIR
$savedNoBytecode = $env:PYTHONDONTWRITEBYTECODE

try {
    # 子进程的临时文件和缓存都随项目放置，避免用到系统盘的默认构建缓存。
    $env:TEMP = $buildTemporary
    $env:TMP = $buildTemporary
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $buildDirectory 'pyinstaller-cache'
    $env:PYTHONDONTWRITEBYTECODE = '1'

    $runtime = & py.exe @bootstrapPython -c "import platform; print(platform.python_version() + '|' + platform.machine())"
    Assert-NativeSuccess 'Python detection'
    if ($runtime -ne $expectedRuntime) {
        throw "Windows packaging requires Python $expectedRuntime. Found $runtime."
    }

    $isolatedPython = Join-Path $buildVenv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $isolatedPython -PathType Leaf)) {
        & py.exe @bootstrapPython -m venv $buildVenv
        Assert-NativeSuccess 'Create project build environment'
    }
    $runtime = & $isolatedPython -B -c "import platform; print(platform.python_version() + '|' + platform.machine())"
    Assert-NativeSuccess 'Build environment Python detection'
    if ($runtime -ne $expectedRuntime) {
        throw "The local build environment is not running $expectedRuntime."
    }

    $appRequirements = Join-Path $projectDirectory 'requirements.txt'
    if (Test-Path -LiteralPath $appRequirements -PathType Leaf) {
        & $isolatedPython -B -m pip --isolated --disable-pip-version-check install --no-cache-dir --index-url 'https://pypi.org/simple/' --require-hashes --only-binary ':all:' -r $appRequirements
        Assert-NativeSuccess 'Install runtime dependencies'
    } elseif (-not $PrepareOnly) {
        throw 'Project runtime requirements.txt is missing.'
    }

    $buildRequirements = Join-Path $PSScriptRoot 'requirements-build.txt'
    & $isolatedPython -B -m pip --isolated --disable-pip-version-check install --no-cache-dir --index-url 'https://pypi.org/simple/' --require-hashes --only-binary ':all:' -r $buildRequirements
    Assert-NativeSuccess 'Install build dependencies'
    if ($PrepareOnly) { return }

    # onedir 构建保留运行时 DLL 和 Tcl/Tk，不用在用户运行程序时将它们解压到 C 盘。
    & $isolatedPython -B -m PyInstaller --noconfirm --onedir --windowed --name 'AI-Plugin' --paths $projectDirectory --distpath $binaryDirectory --workpath (Join-Path $buildDirectory 'work') --specpath $buildDirectory $desktopEntry
    Assert-NativeSuccess 'Build AI-Plugin'
    $bundleDirectory = Join-Path $binaryDirectory 'AI-Plugin'
    $entry = Join-Path $bundleDirectory 'AI-Plugin.exe'
    if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
        throw "Packaged launcher is missing: $entry"
    }

    foreach ($supportFile in @('README.md', 'LICENSE')) {
        $supportPath = Join-Path $projectDirectory $supportFile
        if (Test-Path -LiteralPath $supportPath -PathType Leaf) {
            Copy-Item -LiteralPath $supportPath -Destination $bundleDirectory
        }
    }
    $noticeScript = Join-Path $PSScriptRoot 'collect-notices.py'
    & $isolatedPython -B $noticeScript $bundleDirectory
    Assert-NativeSuccess 'Collect third-party notices'

    New-Item -Path $distDirectory -ItemType Directory -Force | Out-Null
    $archivePath = Join-Path $distDirectory "ai-plugin-$Version-windows-x64.zip"
    Compress-Archive -LiteralPath $bundleDirectory -DestinationPath $archivePath -CompressionLevel Optimal -Force
    Get-FileHash -LiteralPath $archivePath -Algorithm SHA256 | Select-Object Path, Hash
}
finally {
    $env:TEMP = $savedTemporary
    $env:TMP = $savedTmp
    $env:PYINSTALLER_CONFIG_DIR = $savedPyInstallerConfig
    $env:PYTHONDONTWRITEBYTECODE = $savedNoBytecode
}
