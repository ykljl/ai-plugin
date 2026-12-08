# 用 Python 3.13.17 构建 Windows x64 独立 ZIP，最终用户无需另装 Python。
[CmdletBinding()]
param(
    [string]$Version,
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
# 同一工作区的打包任务共用构建环境和 PyInstaller 工作目录，独占句柄可避免并发覆盖。
$buildLock = [IO.File]::Open((Join-Path $buildDirectory 'packaging.lock'), 'OpenOrCreate', 'ReadWrite', 'None')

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

    # 提前校验所有版本声明，避免将当前代码误打包成旧版本。
    $releaseVersion = & py.exe @bootstrapPython (Join-Path $PSScriptRoot 'release-version.py')
    Assert-NativeSuccess 'Read release version'
    if ($Version -and $Version -cne $releaseVersion) {
        throw "Requested version $Version differs from project version $releaseVersion."
    }
    $releaseDirectory = Join-Path $distDirectory "v$releaseVersion"
    if (-not $PrepareOnly -and (Test-Path -LiteralPath $releaseDirectory)) {
        throw "Release directory already exists: $releaseDirectory. Use a new version for a different build."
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
    # 仅 proxy-tools 没有官方 wheel，其余依赖都使用锁定并校验的 wheel。
    $desktopRequirements = Join-Path $projectDirectory 'requirements-desktop.txt'
    & $isolatedPython -B -m pip --isolated --disable-pip-version-check install --no-cache-dir --index-url 'https://pypi.org/simple/' --require-hashes '--only-binary=:all:' '--no-binary=proxy-tools' --no-build-isolation -r $desktopRequirements
    Assert-NativeSuccess 'Install desktop WebView dependencies'
    if ($PrepareOnly) { return }

    # onedir 保留 WebView SDK、兼容界面和其他运行资源，HTML、CSS 与 JavaScript 一起打包。
    $webAssets = Join-Path $projectDirectory 'ai_plugin\\web'
    & $isolatedPython -B -m PyInstaller --noconfirm --onedir --windowed --name 'MemoryHub' --add-data "$webAssets;ai_plugin/web" --paths $projectDirectory --distpath $binaryDirectory --workpath (Join-Path $buildDirectory 'work') --specpath $buildDirectory $desktopEntry
    Assert-NativeSuccess 'Build MemoryHub'
    $bundleDirectory = Join-Path $binaryDirectory 'MemoryHub'
    $entry = Join-Path $bundleDirectory 'MemoryHub.exe'
    if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
        throw "Packaged launcher is missing: $entry"
    }

    foreach ($supportFile in @('README.md', 'CHANGELOG.md', 'LICENSE')) {
        $supportPath = Join-Path $projectDirectory $supportFile
        if (Test-Path -LiteralPath $supportPath -PathType Leaf) {
            Copy-Item -LiteralPath $supportPath -Destination $bundleDirectory
        }
    }
    $noticeScript = Join-Path $PSScriptRoot 'collect-notices.py'
    & $isolatedPython -B $noticeScript $bundleDirectory
    Assert-NativeSuccess 'Collect third-party notices'

    # ZIP 与校验文件先在同一磁盘生成，完成后一次移动到版本目录。
    # Directory.Move 在目标已存在时失败，可防止同版本被覆盖。
    $stage = Join-Path $buildTemporary ("release-" + [Guid]::NewGuid().ToString('N'))
    New-Item -Path $stage -ItemType Directory | Out-Null
    $archiveName = "memoryhub-$releaseVersion-windows-x64.zip"
    $archivePath = Join-Path $stage $archiveName
    Compress-Archive -LiteralPath $bundleDirectory -DestinationPath $archivePath -CompressionLevel Optimal
    $digest = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $stage 'SHA256SUMS.txt'), "$digest  $archiveName`n", [Text.Encoding]::ASCII)
    New-Item -Path $distDirectory -ItemType Directory -Force | Out-Null
    [IO.Directory]::Move($stage, $releaseDirectory)
    [pscustomobject]@{ Path = Join-Path $releaseDirectory $archiveName; SHA256 = $digest }
}
finally {
    $env:TEMP = $savedTemporary
    $env:TMP = $savedTmp
    $env:PYINSTALLER_CONFIG_DIR = $savedPyInstallerConfig
    $env:PYTHONDONTWRITEBYTECODE = $savedNoBytecode
    $buildLock.Dispose()
}
