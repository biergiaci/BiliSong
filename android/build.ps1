[CmdletBinding()]
param(
    [string]$Gradle = "",
    [string]$JavaHome = "",
    [string]$Sdk = ""
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $here
$toolsRoot = Join-Path (Split-Path -Parent $projectRoot) "tools"

function Resolve-JavaHome {
    param([string]$ExplicitHome)
    if ($ExplicitHome) {
        $java = Join-Path $ExplicitHome "bin\java.exe"
        if (Test-Path -LiteralPath $java) { return (Resolve-Path -LiteralPath $ExplicitHome).Path }
        throw "找不到指定的 Java：$java"
    }
    $localJdkRoot = Join-Path $toolsRoot "jdk21"
    if (Test-Path -LiteralPath $localJdkRoot) {
        $candidates = Get-ChildItem -LiteralPath $localJdkRoot -Directory | Sort-Object Name -Descending
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath (Join-Path $candidate.FullName "bin\java.exe")) {
                return $candidate.FullName
            }
        }
    }
    if ($env:JAVA_HOME -and (Test-Path -LiteralPath (Join-Path $env:JAVA_HOME "bin\java.exe"))) {
        return (Resolve-Path -LiteralPath $env:JAVA_HOME).Path
    }
    throw "找不到 JDK。请安装 JDK 17+，或通过 -JavaHome 指定目录。"
}

function Resolve-AndroidSdk {
    param([string]$ExplicitSdk)
    $candidates = @()
    if ($ExplicitSdk) { $candidates += $ExplicitSdk }
    $candidates += (Join-Path $toolsRoot "android-sdk")
    if ($env:ANDROID_HOME) { $candidates += $env:ANDROID_HOME }
    if ($env:ANDROID_SDK_ROOT) { $candidates += $env:ANDROID_SDK_ROOT }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA "Android\Sdk") }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath (Join-Path $candidate "platforms\android-35"))) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "找不到包含 platforms/android-35 的 Android SDK。请通过 -Sdk 指定 SDK 目录。"
}

function Resolve-Gradle {
    param([string]$ExplicitGradle)
    if ($ExplicitGradle) {
        if (Test-Path -LiteralPath $ExplicitGradle) { return (Resolve-Path -LiteralPath $ExplicitGradle).Path }
        throw "找不到指定的 Gradle：$ExplicitGradle"
    }
    $localGradleRoot = Join-Path $toolsRoot "gradle"
    if (Test-Path -LiteralPath $localGradleRoot) {
        $dirs = Get-ChildItem -LiteralPath $localGradleRoot -Directory | Sort-Object Name -Descending
        foreach ($dir in $dirs) {
            $candidate = Join-Path $dir.FullName "bin\gradle.bat"
            if (Test-Path -LiteralPath $candidate) { return $candidate }
        }
    }
    $command = Get-Command gradle.bat -ErrorAction SilentlyContinue
    if (-not $command) { $command = Get-Command gradle -ErrorAction SilentlyContinue }
    if ($command) { return $command.Source }
    throw "找不到 Gradle。请通过 -Gradle 指定 gradle.bat / gradle 路径。"
}

$JavaHome = Resolve-JavaHome -ExplicitHome $JavaHome
$Sdk = Resolve-AndroidSdk -ExplicitSdk $Sdk
$gradle = Resolve-Gradle -ExplicitGradle $Gradle

$env:JAVA_HOME = $JavaHome
$env:ANDROID_HOME = $Sdk
$env:ANDROID_SDK_ROOT = $Sdk
$env:Path = (Join-Path $JavaHome "bin") + ";" + (Join-Path $Sdk "platform-tools") + ";" + $env:Path

# 本机工具目录里的隔离缓存，避免读写受限的用户目录。
foreach ($pair in @(
        @("ANDROID_USER_HOME", (Join-Path $toolsRoot "android-home")),
        @("GRADLE_USER_HOME", (Join-Path $toolsRoot "gradle-home")),
        @("TEMP", (Join-Path $toolsRoot "tmp")),
        @("TMP", (Join-Path $toolsRoot "tmp"))
    )) {
    if (Test-Path -LiteralPath $pair[1]) {
        Set-Item -Path ("Env:" + $pair[0]) -Value $pair[1]
    }
}

$gradleFile = Join-Path $here "app\build.gradle"
$gradleText = Get-Content -Raw -LiteralPath $gradleFile
$pythonMatch = [regex]::Match($gradleText, "buildPython\s*\(\s*['""]([^'""]+)['""]\s*\)")
if ($pythonMatch.Success) {
    $buildPython = $pythonMatch.Groups[1].Value
    if (-not (Test-Path -LiteralPath $buildPython)) {
        throw "android/app/build.gradle 中的 buildPython 不存在：$buildPython。请改为本机 Python 3.12 路径。"
    }
}

$pythonRoot = Join-Path $here "app\src\main\python"
Write-Host "[1/4] 同步 Python 后端和移动端静态资源"
New-Item -ItemType Directory -Force -Path $pythonRoot | Out-Null
$appSource = Join-Path $projectRoot "app.py"
if (-not (Test-Path -LiteralPath $appSource)) { throw "找不到源文件：$appSource" }
Copy-Item -LiteralPath $appSource -Destination (Join-Path $pythonRoot "app.py") -Force

foreach ($dirName in @("backend", "static")) {
    $sourceRoot = Join-Path $projectRoot $dirName
    $destRoot = Join-Path $pythonRoot $dirName
    if (-not (Test-Path -LiteralPath $sourceRoot)) { throw "找不到源目录：$sourceRoot" }
    if (Test-Path -LiteralPath $destRoot) {
        Remove-Item -LiteralPath $destRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $destRoot | Out-Null
    Get-ChildItem -LiteralPath $sourceRoot -Recurse -File | Where-Object {
        $_.FullName -notmatch '\\__pycache__\\' -and $_.FullName -notmatch '\\download\\'
    } | ForEach-Object {
        $relative = $_.FullName.Substring($sourceRoot.Length).TrimStart('\')
        $target = Join-Path $destRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $_.FullName -Destination $target -Force
    }
}

Write-Host "[2/4] Gradle assembleRelease"
Push-Location -LiteralPath $here
try {
    & $gradle assembleRelease --console=plain
    if ($LASTEXITCODE -ne 0) { throw "Gradle 构建失败（退出码 $LASTEXITCODE）" }
} finally {
    Pop-Location
}

$releaseApk = Join-Path $here "app\build\outputs\apk\release\app-release.apk"
if (-not (Test-Path -LiteralPath $releaseApk)) { throw "找不到构建产物：$releaseApk" }

$versionMatch = [regex]::Match($gradleText, "versionName\s+['""]([^'""]+)['""]")
if (-not $versionMatch.Success) { throw "无法从 android/app/build.gradle 读取 versionName" }
$version = $versionMatch.Groups[1].Value

Write-Host "[3/4] 校验 APK 签名"
$buildToolsRoot = Join-Path $Sdk "build-tools"
$buildTools = Get-ChildItem -LiteralPath $buildToolsRoot -Directory -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | Select-Object -First 1
if (-not $buildTools) { throw "找不到 Android SDK build-tools" }
$apksigner = Join-Path $buildTools.FullName "apksigner.bat"
if (-not (Test-Path -LiteralPath $apksigner)) { throw "找不到 apksigner：$apksigner" }
& $apksigner verify --verbose $releaseApk
if ($LASTEXITCODE -ne 0) { throw "APK 签名校验失败" }

Write-Host "[4/4] 复制 APK 到 dist 和 static/download"
$apkName = "BiliSongMobile-$version.apk"
foreach ($distDir in @((Join-Path $here "dist"), (Join-Path $projectRoot "static\download"))) {
    New-Item -ItemType Directory -Force -Path $distDir | Out-Null
    Get-ChildItem -LiteralPath $distDir -Filter "BiliSongMobile-*.apk*" -File -ErrorAction SilentlyContinue |
        Remove-Item -Force
    $target = Join-Path $distDir $apkName
    Copy-Item -LiteralPath $releaseApk -Destination $target -Force
    $hash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
    Write-Host "已生成：$target"
    Write-Host "SHA256：$hash"
}
