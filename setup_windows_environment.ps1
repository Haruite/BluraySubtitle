param(
    [ValidateSet("en", "zh")][string]$Language,
    [ValidateSet("Desktop", "Build")][string]$Mode = "Desktop",
    [string]$BuildCacheDirectory,
    [ValidateSet("R79", "Classic")][string]$VapourSynthRuntime = "R79",
    [string]$CompatibilityWorkDirectory,
    [switch]$SkipJava,
    [switch]$InstallJava = (-not $SkipJava)
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version 3.0

function Test-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function ConvertTo-NativeArgument {
    param([Parameter(Mandatory = $true)][string]$Value)

    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') {
        return $Value
    }

    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

function Get-NativePowerShellPath {
    $windowsDirectory = [Environment]::GetFolderPath([Environment+SpecialFolder]::Windows)
    if ([IntPtr]::Size -eq 4 -and [Environment]::Is64BitOperatingSystem) {
        $sysnativePowerShell = Join-Path $windowsDirectory "Sysnative\WindowsPowerShell\v1.0\powershell.exe"
        if (Test-Path -LiteralPath $sysnativePowerShell -PathType Leaf) {
            return $sysnativePowerShell
        }
    }

    return Join-Path $windowsDirectory "System32\WindowsPowerShell\v1.0\powershell.exe"
}

function Start-ElevatedSetup {
    if (-not $PSCommandPath) {
        throw "The setup script path cannot be resolved."
    }

    $arguments = @("-NoProfile")
    if (-not $Language) {
        $arguments += "-NoExit"
    }
    $arguments += @("-ExecutionPolicy", "Bypass", "-File", $PSCommandPath)
    if ($Language) {
        $arguments += @("-Language", $Language)
    }

    if ($VapourSynthRuntime -eq "Classic") {
        $arguments += @("-VapourSynthRuntime", "Classic")
    }
    if (-not $InstallJava) { $arguments += "-SkipJava" }
    $argumentLine = ($arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join " "
    $workingDirectory = (Get-Location).Path
    try {
        $process = Start-Process `
            -FilePath (Get-NativePowerShellPath) `
            -ArgumentList $argumentLine `
            -WorkingDirectory $workingDirectory `
            -Verb RunAs `
            -Wait `
            -PassThru
        return $process.ExitCode
    }
    catch {
        [Console]::Error.WriteLine("Administrator permission is required. / 需要管理员权限。 " + $_.Exception.Message)
        return 1223
    }
}

# Elevation is the first operation performed by the setup script.
if (-not (Test-Administrator)) {
    if ($Mode -eq "Build") {
        [Console]::Error.WriteLine("Build mode requires an elevated PowerShell session. / 构建模式需要管理员权限的 PowerShell 会话。")
        exit 1
    }
    $elevatedExitCode = Start-ElevatedSetup
    if ($elevatedExitCode -ne 0) {
        exit $elevatedExitCode
    }
    return
}

# Keep the API token out of the environment inherited by external build tools.
$script:GitHubApiToken = $env:BLURAYSUBTITLE_GITHUB_TOKEN
$env:BLURAYSUBTITLE_GITHUB_TOKEN = $null

$script:Utf8Encoding = New-Object Text.UTF8Encoding($false)
[Console]::InputEncoding = $script:Utf8Encoding
[Console]::OutputEncoding = $script:Utf8Encoding
$OutputEncoding = $script:Utf8Encoding

$script:SetupDirectory = $PSScriptRoot
$script:SelectedLanguage = "en"
$script:SystemTempRoot = ""
$script:TempRoot = ""
$commonApplicationData = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)
$script:ManifestPath = Join-Path $commonApplicationData "BluraySubtitle\environment-manifest.json"
$script:Manifest = $null
$script:RegisteredComponents = [ordered]@{}
$script:LatestPythonRelease = $null
$script:SelectedPythonRelease = $null
$script:BuildCacheRoot = ""
$script:NativeToolCacheRoot = Join-Path $commonApplicationData "BluraySubtitle\build-cache\artifacts"
$script:LegacyBuildRecipeHashes = @()
# Increment the affected component when changing inline build flags or patches.
$script:WindowsComponentRevisions = @{ tsmuxer = 4 }
# Newer winpthreads and shaderc import Windows 8 time and synchronization APIs.
# Use matching static and dynamic pthreads only in the private Win7 toolchain.
$script:Win7MingwPackages = [ordered]@{
    "libwinpthread-14.0.0.r598.ge3d18511f-1" = "c35d6be83d141c8cfbb61f1637dd4b53aac8f5562d766aa26d0741c40bad4e4d"
    "winpthreads-14.0.0.r598.ge3d18511f-1" = "282485a1e453e972b86639cedcf43686e0000dfe5eff0421e47a4405ecdd85ce"
    "shaderc-2026.4-1" = "a4ad271f76acd2307ed67738770b30d6486bd3c7acff63ba83dd13e56ce9ab82"
}
$script:TsMuxerLinkOptions = @()
if ($CompatibilityWorkDirectory) {
    # Static MinGW winpthreads uses the Windows 8 clock even with a Windows 7 SDK target.
    # tsMuxer replaces the base linker flags in static builds. Release flags are appended afterwards.
    $script:TsMuxerLinkOptions += ('-DCMAKE_EXE_LINKER_FLAGS_RELEASE=-Wl,--wrap=__imp_GetSystemTimePreciseAsFileTime,' +
        '--defsym=__wrap___imp_GetSystemTimePreciseAsFileTime=__imp_GetSystemTimeAsFileTime')
}
$script:X265Arm64BuildProfile = "arm64-assembly"
$script:BuildToolchains = @{
    msvc = @("git", "visual-studio-build-tools", "cmake", "ninja", "nasm")
    msys2 = @("git", "msys2", "msys2-packages")
}
$script:PreparedMsys2Compatibility = $false
$script:PreparedBuildTools = @{}
$script:DesktopVisualStudio = $null

function Select-SetupLanguage {
    Write-Host ""
    Write-Host "Please select a language / 请选择语言："
    Write-Host "  1) English"
    Write-Host "  2) 简体中文"
    Write-Host ""

    while ($true) {
        $choice = Read-Host "Enter 1 or 2 / 请输入 1 或 2"
        switch ($choice.Trim()) {
            "1" { return "en" }
            "2" { return "zh" }
            default {
                Write-Host "Invalid input. Please enter 1 or 2. / 输入无效，请输入 1 或 2。" -ForegroundColor Yellow
            }
        }
    }
}

$script:SelectedLanguage = if ($Language) { $Language } elseif ($Mode -eq "Build") { "en" } else { Select-SetupLanguage }
$script:ProxyAddress = "DIRECT"
$script:RestartRequired = $false
$script:ReleaseCache = [ordered]@{}
$script:BuildJobs = [Math]::Max(1, [Environment]::ProcessorCount)
$script:ToolPaths = [ordered]@{
    PythonRoot = "C:\Program Files\Python314"
    Python = "C:\Program Files\Python314\python.exe"
    PythonScripts = "C:\Program Files\Python314\Scripts"
    GitRoot = "C:\Program Files\Git"
    Git = "C:\Program Files\Git\cmd\git.exe"
    VisualStudioInstaller = "C:\Program Files (x86)\Microsoft Visual Studio\Installer"
    CMake = "C:\Program Files\CMake\bin\cmake.exe"
    Ninja = "C:\Software\ninja.exe"
    Nasm = "C:\Software\nasm.exe"
    Msys2Root = "C:\msys64"
    Msys2Bash = "C:\msys64\usr\bin\bash.exe"
}
$script:CutletDependencies = @("jaconv", "mojimoji", "fugashi")
$script:PythonPackages = @(
    [pscustomobject]@{ Distribution = "pip"; Import = "import pip" },
    [pscustomobject]@{ Distribution = "setuptools"; Import = "import setuptools" },
    [pscustomobject]@{ Distribution = "wheel"; Import = "import wheel" },
    [pscustomobject]@{ Distribution = "Cython"; Import = "import Cython" },
    [pscustomobject]@{ Distribution = "numpy"; Import = "import numpy" },
    [pscustomobject]@{ Distribution = "pycountry"; Import = "import pycountry" },
    [pscustomobject]@{ Distribution = "packaging"; Import = "import packaging.tags" },
    [pscustomobject]@{ Distribution = "cryptography"; Import = "from cryptography.hazmat.primitives.serialization import pkcs7" },
    [pscustomobject]@{ Distribution = "PyQt6"; Import = "from PyQt6 import QtCore" },
    [pscustomobject]@{ Distribution = "mcp"; Import = "from mcp.server import MCPServer" },
    [pscustomobject]@{ Distribution = "soundfile"; Import = "import soundfile" },
    [pscustomobject]@{ Distribution = "pillow"; Import = "from PIL import Image" },
    [pscustomobject]@{ Distribution = "matplotlib"; Import = "import matplotlib" },
    [pscustomobject]@{ Distribution = "PyInstaller"; Import = "import PyInstaller" },
    [pscustomobject]@{ Distribution = "pefile"; Import = "import pefile" }
)
if ($Mode -eq "Desktop") {
    $script:PythonPackages += [pscustomobject]@{
        Distribution = "opencv-python-headless"
        Import = "import cv2; assert cv2.dnn.readNetFromONNX"
    }
}
$script:Msys2Packages = @(
    "base-devel",
    "autoconf",
    "automake",
    "libtool",
    "make",
    "pkgconf",
    "diffutils",
    "patch",
    "tar",
    "xz",
    "unzip",
    "wget",
    "curl",
    "git",
    "dash"
)
$script:MingwPackages = @(
    "cmake", "ninja", "nasm", "yasm", "meson", "python", "python-pip", "autotools", "pkgconf", "libtool",
    "freetype", "fribidi", "harfbuzz", "libunibreak", "libiconv", "gettext-runtime", "glib2", "pcre2",
    "graphite2", "brotli", "bzip2", "libpng", "zlib"
)

$script:FfmpegConfigureOptions = @(
    "--enable-gpl",
    "--enable-version3",
    "--disable-debug",
    "--disable-doc",
    "--disable-ffplay",
    "--enable-static",
    "--disable-shared",
    "--enable-pic",
    "--disable-autodetect",
    "--enable-schannel",
    "--enable-bzlib",
    "--enable-iconv",
    "--enable-lzma",
    "--enable-zlib",
    "--enable-libdav1d",
    "--enable-libopus",
    "--optflags=-O2",
    "--pkg-config-flags=--static",
    "--extra-ldflags=-static",
    # With autodetection disabled, FFmpeg only probes for iconv in libc.
    "--extra-libs=-liconv"
)
$script:FfmpegHardwarePackages = @()
$script:FfmpegHardwareBackends = @()

function Get-SetupText {
    param(
        [Parameter(Mandatory = $true)][string]$English,
        [Parameter(Mandatory = $true)][string]$Chinese
    )

    if ($script:SelectedLanguage -eq "zh") {
        return $Chinese
    }
    return $English
}

function Write-SetupInfo {
    param(
        [Parameter(Mandatory = $true)][string]$English,
        [Parameter(Mandatory = $true)][string]$Chinese,
        [object[]]$FormatArgs = @()
    )

    $message = Get-SetupText $English $Chinese
    if ($FormatArgs.Count -gt 0) {
        $message = $message -f $FormatArgs
    }
    Write-Host ("[BluraySubtitle][SETUP] " + $message) -ForegroundColor Cyan
}

function Write-SetupWarning {
    param(
        [Parameter(Mandatory = $true)][string]$English,
        [Parameter(Mandatory = $true)][string]$Chinese
    )

    Write-Warning (Get-SetupText $English $Chinese)
}

function Get-WindowsOperatingSystem {
    if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
        return Get-CimInstance -ClassName Win32_OperatingSystem
    }
    return Get-WmiObject -Class Win32_OperatingSystem
}

function Get-WindowsProcessor {
    if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
        return Get-CimInstance -ClassName Win32_Processor | Select-Object -First 1
    }
    return Get-WmiObject -Class Win32_Processor | Select-Object -First 1
}

function Assert-SupportedWindows {
    $operatingSystem = Get-WindowsOperatingSystem
    $processor = Get-WindowsProcessor
    $caption = [string]$operatingSystem.Caption
    $build = [int]$operatingSystem.BuildNumber
    $productType = [int]$operatingSystem.ProductType
    $processorArchitecture = [int]$processor.Architecture
    $installationType = [string](Get-ItemPropertyValue `
        -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" `
        -Name "InstallationType")

    # Minimum build checks keep known-incompatible legacy systems out without rejecting future Windows releases.
    $isSupportedWindowsClient = $productType -eq 1 -and $build -ge 18363
    $isWindowsServer = $productType -in @(2, 3)
    # "Server" means Desktop Experience; "Server Core" has no desktop shell for the PyQt GUI.
    $isSupportedWindowsServer = `
        $isWindowsServer -and $build -ge 17763 -and `
        $installationType -eq "Server"
    $architecture = switch ($processorArchitecture) {
        9 { "AMD64" }
        12 { "ARM64" }
    }

    if ($isWindowsServer -and $installationType -eq "Server Core") {
        throw (Get-SetupText `
            "Windows Server requires the Desktop Experience installation option. Server Core cannot run the BluraySubtitle desktop GUI." `
            "Windows Server 必须安装桌面体验。Server Core 无法运行 BluraySubtitle 桌面 GUI。")
    }
    if (-not $architecture -or -not [Environment]::Is64BitOperatingSystem -or
        ($architecture -eq "ARM64" -and ($productType -ne 1 -or $build -lt 22000)) -or
        (-not $isSupportedWindowsClient -and -not $isSupportedWindowsServer)) {
        throw (Get-SetupText `
            "Setup supports Windows 10 version 1909 or later and Windows Server 2019 or later with Desktop Experience on x64, and Windows 11 or later on ARM64. Detected $caption (build $build, processor architecture $processorArchitecture)." `
            "安装脚本支持 x64 的 Windows 10 1909 及以上和带桌面体验的 Windows Server 2019 及以上，以及 ARM64 的 Windows 11 及以上。检测到 $caption（内部版本 $build，处理器架构 $processorArchitecture）。")
    }
    if (-not [Environment]::Is64BitProcess) {
        throw (Get-SetupText `
            "A 64-bit PowerShell process is required." `
            "必须使用 64 位 PowerShell 进程。")
    }

    $family = $caption.Trim()
    return [pscustomobject]@{
        Family = $family
        Caption = $caption
        Build = $build
        Version = [string]$operatingSystem.Version
        InstallationType = $installationType
        IsClient = $productType -eq 1
        Architecture = $architecture
    }
}

function Initialize-SetupArchitecture {
    param([string]$Architecture)

    $script:IsArm64 = $Architecture -eq "ARM64"
    $script:Machine = if ($script:IsArm64) { 0xaa64 } else { 0x8664 }
    $script:InstallerArchitecture = if ($script:IsArm64) { "arm64" } else { "x64" }
    $script:PythonArchitecture = if ($script:IsArm64) { "arm64" } else { "amd64" }
    $script:MsysPrefix = if ($script:IsArm64) { "clangarm64" } else { "ucrt64" }
    $script:MingwPackagePrefix = if ($script:IsArm64) { "mingw-w64-clang-aarch64-" } else { "mingw-w64-ucrt-x86_64-" }
    $script:MingwHost = if ($script:IsArm64) { "aarch64-w64-mingw32" } else { "x86_64-w64-mingw32" }
    $script:VisualStudioTarget = if (-not $script:IsArm64) { "amd64" }
        elseif ($VapourSynthRuntime -eq "Classic") { "arm64_amd64" }
        else { "arm64" }
    $compilerComponent = if ($script:VisualStudioTarget -eq "arm64") { "ARM64" } else { "x86.x64" }
    $script:VisualStudioComponents = @("Microsoft.VisualStudio.Component.VC.Tools.$compilerComponent")
    $script:VisualStudioBuildEnvironment = $null
    $script:SharedFfmpeg = -not $CompatibilityWorkDirectory
    if ($script:SharedFfmpeg) {
        $script:FfmpegConfigureOptions = $script:FfmpegConfigureOptions -replace '^--enable-static$', '--disable-static' -replace '^--disable-shared$', '--enable-shared'
        $script:WindowsComponentRevisions["ffmpeg"] = 2
    }
    $script:FfmpegConfigureOptions = @("--target-os=mingw32", "--arch=$($script:MingwHost.Split('-')[0])") +
        $script:FfmpegConfigureOptions
    if (-not $script:IsArm64 -and -not $CompatibilityWorkDirectory) {
        $script:FfmpegHardwarePackages = @("ffnvcodec-headers", "libvpl", "amf-headers")
        $script:FfmpegHardwareBackends = @("nvenc", "qsv", "amf")
        $script:FfmpegConfigureOptions += @(
            "--enable-d3d11va", "--enable-ffnvcodec", "--enable-nvenc", "--enable-libvpl", "--enable-amf",
            # MSYS2's vpl.pc omits the C++ runtime needed by the static oneVPL dispatcher.
            "--extra-libs=-lstdc++"
        )
    }
    if ($script:IsArm64) {
        $script:FfmpegHardwarePackages = @("ffnvcodec-headers")
        $script:FfmpegHardwareBackends = @("nvenc")
        $script:FfmpegConfigureOptions += @(
            "--enable-d3d11va", "--enable-ffnvcodec", "--enable-nvenc",
            "--cc=clang", "--cxx=clang++", "--ar=llvm-ar", "--nm=llvm-nm", "--ranlib=llvm-ranlib",
            "--strip=llvm-strip", "--windres=llvm-windres"
        )
        $script:NativeToolCacheRoot = Join-Path $script:NativeToolCacheRoot "arm64"
        $script:BuildToolchains.msvc = @("git", "visual-studio-build-tools", "cmake", "ninja")
        $script:BuildToolchains["msys2-cmake"] = $script:BuildToolchains.msys2 + @("cmake", "ninja")
    }
    if ($script:FfmpegHardwareBackends.Count -gt 0) {
        $script:FfmpegHardwarePackages += @("vulkan-headers", "glslang")
        $script:FfmpegConfigureOptions += @("--enable-vulkan", "--enable-encoder=ffv1_vulkan")
    }
}

function Test-SetupBinary {
    param([string]$Path, [int]$Machine = $script:Machine)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($Path))
    try {
        if ($reader.BaseStream.Length -lt 64 -or $reader.ReadUInt16() -ne 0x5a4d) {
            return $false
        }
        $reader.BaseStream.Position = 60
        $offset = $reader.ReadInt32()
        if ($offset -lt 64 -or $offset -gt $reader.BaseStream.Length - 6) {
            return $false
        }
        $reader.BaseStream.Position = $offset
        return $reader.ReadUInt32() -eq 0x4550 -and $reader.ReadUInt16() -eq $Machine
    }
    finally {
        $reader.Dispose()
    }
}

function Test-PathIsUnderRoot {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Root
    )

    $fullPath = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $fullRoot = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    return $fullPath.StartsWith($fullRoot + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Initialize-SetupTempRoot {
    $script:SystemTempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    do {
        $name = ".tmp" + [IO.Path]::GetRandomFileName().Replace(".", "").Substring(0, 6)
        $candidate = Join-Path $script:SystemTempRoot $name
    } while (Test-Path -LiteralPath $candidate)
    $script:TempRoot = [IO.Directory]::CreateDirectory($candidate).FullName

    if (-not (Test-PathIsUnderRoot $script:TempRoot $script:SystemTempRoot)) {
        throw (Get-SetupText `
            "The setup temporary directory is outside the system temporary directory." `
            "安装临时目录不在系统临时目录内。")
    }
    return $script:TempRoot
}

function Remove-SetupTempRoot {
    if (-not $script:TempRoot -or -not (Test-Path -LiteralPath $script:TempRoot)) {
        return
    }

    $resolvedTemp = [IO.Path]::GetFullPath($script:TempRoot)
    $leaf = Split-Path -Leaf $resolvedTemp
    if (-not (Test-PathIsUnderRoot $resolvedTemp $script:SystemTempRoot) -or
        $leaf -notmatch '^\.tmp[a-z0-9]{6}$') {
        Write-SetupWarning `
            "Refusing to remove an unexpected temporary path: $resolvedTemp" `
            "拒绝删除非预期的临时路径：$resolvedTemp"
        return
    }

    try {
        Remove-Item -LiteralPath $resolvedTemp -Recurse -Force
    }
    catch {
        Write-SetupWarning `
            "Failed to remove the temporary directory: $resolvedTemp" `
            "无法删除临时目录：$resolvedTemp"
    }
}

function Get-SystemProxyDescription {
    $testUri = [Uri]"https://api.github.com/"
    $proxy = [Net.WebRequest]::DefaultWebProxy
    if ($null -eq $proxy) {
        return "DIRECT"
    }

    $proxy.Credentials = [Net.CredentialCache]::DefaultNetworkCredentials
    $resolved = $proxy.GetProxy($testUri)
    if ($null -eq $resolved -or $resolved.AbsoluteUri -eq $testUri.AbsoluteUri) {
        return "DIRECT"
    }
    return $resolved.GetLeftPart([UriPartial]::Authority)
}

function New-SetupHttpClient {
    Add-Type -AssemblyName System.Net.Http
    $handler = New-Object Net.Http.HttpClientHandler
    $handler.UseProxy = $true
    $handler.Proxy = [Net.WebRequest]::DefaultWebProxy
    if ($null -ne $handler.Proxy) {
        $handler.Proxy.Credentials = [Net.CredentialCache]::DefaultNetworkCredentials
    }

    $client = New-Object Net.Http.HttpClient($handler)
    $client.Timeout = [TimeSpan]::FromMinutes(30)
    $client.DefaultRequestHeaders.UserAgent.ParseAdd("BluraySubtitle-Windows-Setup/1.0")
    return $client
}

function Invoke-SetupDownload {
    param(
        [Parameter(Mandatory = $true)][Uri]$Uri,
        [Parameter(Mandatory = $true)][string]$Destination,
        [string]$Sha256 = "",
        [long]$ExpectedSize = 0,
        [ValidateRange(1, 5)][int]$Attempts = 3,
        [Uri]$FallbackUri
    )

    if (-not $script:TempRoot -or -not (Test-PathIsUnderRoot $Destination $script:TempRoot)) {
        throw (Get-SetupText `
            "Downloads may only be written inside the setup temporary directory." `
            "下载文件只能写入安装临时目录。")
    }

    $destinationDirectory = Split-Path -Parent $Destination
    [IO.Directory]::CreateDirectory($destinationDirectory) | Out-Null
    $fileName = [IO.Path]::GetFileName($Destination)
    $githubApiRequest = $Uri.Scheme -eq "https" -and $Uri.Host -eq "api.github.com"
    $githubReleaseAsset = $githubApiRequest -and (
        $Uri.AbsolutePath -match '^/repos/[^/]+/[^/]+/releases/assets/[0-9]+$'
    )
    $releaseDownload = $githubReleaseAsset -or (
        $Uri.Scheme -eq "https" -and $Uri.Host -eq "github.com" -and
        $Uri.AbsolutePath -match '^/[^/]+/[^/]+/releases/(?:latest/)?download/'
    )
    $client = New-SetupHttpClient
    try {
        if ($githubApiRequest -and $Uri.IsDefaultPort -and $script:GitHubApiToken) {
            # HttpClientHandler clears Authorization when following redirects.
            $client.DefaultRequestHeaders.Authorization = [Net.Http.Headers.AuthenticationHeaderValue]::new(
                "Bearer", $script:GitHubApiToken
            )
        }
        if ($githubReleaseAsset) {
            $client.DefaultRequestHeaders.Accept.ParseAdd("application/octet-stream")
            $client.DefaultRequestHeaders.Add("X-GitHub-Api-Version", "2022-11-28")
        }
        $completionOption = [Net.Http.HttpCompletionOption]::ResponseHeadersRead
        for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
            Write-SetupInfo `
                "Downloading $fileName (attempt $attempt/$Attempts): $Uri" `
                "正在下载 $fileName（第 $attempt/$Attempts 次）：$Uri"
            try {
                $response = $client.GetAsync($Uri, $completionOption).GetAwaiter().GetResult()
                if ($null -ne $client.DefaultRequestHeaders.Authorization -and
                    [int]$response.StatusCode -in @(401, 403, 404)) {
                    # A job token may be denied access to an upstream repository.
                    $response.Dispose()
                    $client.DefaultRequestHeaders.Authorization = $null
                    $response = $client.GetAsync($Uri, $completionOption).GetAwaiter().GetResult()
                }
                try {
                    $response.EnsureSuccessStatusCode() | Out-Null
                    $contentType = $response.Content.Headers.ContentType
                    if ($releaseDownload -and $null -ne $contentType -and
                        ($contentType.MediaType -like "*json" -or $contentType.MediaType -eq "text/html")) {
                        throw (Get-SetupText `
                            "GitHub returned metadata or HTML for the release asset $fileName." `
                            "GitHub 为发布附件 $fileName 返回了元数据或网页。")
                    }
                    $inputStream = $response.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
                    try {
                        $outputStream = New-Object IO.FileStream(
                            $Destination,
                            [IO.FileMode]::Create,
                            [IO.FileAccess]::Write,
                            [IO.FileShare]::None
                        )
                        try {
                            $buffer = New-Object byte[] (1MB)
                            $downloadedBytes = 0L
                            $contentLength = [long]$response.Content.Headers.ContentLength
                            $progressTimer = [Diagnostics.Stopwatch]::StartNew()
                            while (($bytesRead = $inputStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                                $outputStream.Write($buffer, 0, $bytesRead)
                                $downloadedBytes += $bytesRead
                                if ($contentLength -gt 0 -and $progressTimer.Elapsed.TotalSeconds -ge 10) {
                                    $downloadedMiB = [Math]::Round($downloadedBytes / 1MB, 1)
                                    $totalMiB = [Math]::Round($contentLength / 1MB, 1)
                                    $percent = [Math]::Round(($downloadedBytes * 100.0) / $contentLength, 1)
                                    Write-SetupInfo `
                                        "Downloading ${fileName}: $downloadedMiB/$totalMiB MiB ($percent%)" `
                                        "正在下载 ${fileName}：$downloadedMiB/$totalMiB MiB（$percent%）"
                                    $progressTimer.Restart()
                                }
                            }
                        }
                        finally {
                            $outputStream.Dispose()
                        }
                    }
                    finally {
                        $inputStream.Dispose()
                    }
                }
                finally {
                    $response.Dispose()
                }

                if ($ExpectedSize -gt 0 -and (Get-Item -LiteralPath $Destination).Length -ne $ExpectedSize) {
                    throw (Get-SetupText `
                        "Downloaded size mismatch for $Uri" `
                        "下载文件大小不匹配：$Uri")
                }
                if ($ExpectedSize -gt 0) {
                    Write-SetupInfo `
                        "Downloaded size verification succeeded for $fileName." `
                        "$fileName 的文件大小校验成功。"
                }
                if ($Sha256) {
                    $actualHash = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash
                    if ($actualHash -ne $Sha256) {
                        throw "SHA-256 mismatch for $Uri"
                    }
                    Write-SetupInfo `
                        "SHA-256 verification succeeded for $fileName." `
                        "$fileName 的 SHA-256 校验成功。"
                }
                $sizeMiB = [Math]::Round(
                    (Get-Item -LiteralPath $Destination).Length / 1MB,
                    2
                )
                Write-SetupInfo `
                    "Download completed: $fileName ($sizeMiB MiB)" `
                    "下载完成：$fileName（$sizeMiB MiB）"
                return $Destination
            }
            catch {
                $downloadError = $_.Exception.Message
                if (Test-Path -LiteralPath $Destination) {
                    Remove-Item -LiteralPath $Destination -Force
                }
                if ($attempt -eq $Attempts) {
                    if ($githubReleaseAsset -and $null -ne $FallbackUri) {
                        Write-SetupWarning `
                            "GitHub API download failed for $fileName. Trying the official release link." `
                            "GitHub API 下载 $fileName 失败，改用官方发布链接。"
                        return (Invoke-SetupDownload -Uri $FallbackUri -Destination $Destination `
                            -Sha256 $Sha256 -ExpectedSize $ExpectedSize -Attempts $Attempts)
                    }
                    throw
                }
                Write-SetupWarning `
                    "Download attempt $attempt for $fileName failed: $downloadError. Retrying." `
                    "$fileName 第 $attempt 次下载失败：$downloadError。准备重试。"
                Start-Sleep -Seconds ([Math]::Min(2 * $attempt, 6))
            }
        }
    }
    finally {
        $client.Dispose()
    }
}
function Invoke-SetupInstaller {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [int[]]$AcceptedExitCodes = @(0, 3010),
        [string]$NsisInstallDirectory = ""
    )

    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
        throw (Get-SetupText "Installer not found: $FilePath" "未找到安装程序：$FilePath")
    }

    $installerName = [IO.Path]::GetFileName($FilePath)
    Write-SetupInfo `
        "Running installer: $installerName" `
        "正在运行安装程序：$installerName"
    $argumentLine = ($Arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join " "
    if ($NsisInstallDirectory) {
        # NSIS requires /D to be last and unquoted, including paths with spaces.
        $argumentLine += " /D=$NsisInstallDirectory"
    }
    $process = Start-Process -FilePath $FilePath -ArgumentList $argumentLine -Wait -PassThru
    if ($AcceptedExitCodes -notcontains $process.ExitCode) {
        throw (Get-SetupText `
            "Installer failed with exit code $($process.ExitCode): $FilePath" `
            "安装程序执行失败，退出码 $($process.ExitCode)：$FilePath")
    }
    Write-SetupInfo `
        "Installer completed successfully: $installerName (exit code $($process.ExitCode))" `
        "安装程序执行完成：$installerName（退出码 $($process.ExitCode)）"
    if ($process.ExitCode -eq 3010) {
        $script:RestartRequired = $true
        Write-SetupWarning `
            "A restart is required after the current setup run." `
            "本次安装结束后需要重新启动电脑。"
    }
}
function Invoke-SetupCommand {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [int[]]$AcceptedExitCodes = @(0)
    )

    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
        throw (Get-SetupText "Executable not found: $FilePath" "未找到可执行文件：$FilePath")
    }

    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        # A pipeline also waits for GUI-subsystem tools such as mpv.exe.
        $output = & $FilePath @Arguments 2>&1 | ForEach-Object { [string]$_ }
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    $textOutput = $output -join "`n"
    if ($AcceptedExitCodes -notcontains $exitCode) {
        throw (Get-SetupText `
            "Command failed with exit code ${exitCode}: $FilePath $($Arguments -join ' ')`n$textOutput" `
            "命令执行失败，退出码 ${exitCode}：$FilePath $($Arguments -join ' ')`n$textOutput")
    }
    return $textOutput.Trim()
}

function Assert-ValidAuthenticodeSignature {
    param([Parameter(Mandatory = $true)][string]$Path)

    $signature = Get-AuthenticodeSignature -FilePath $Path
    if ($signature.Status -ne [Management.Automation.SignatureStatus]::Valid) {
        throw (Get-SetupText `
            "The downloaded file does not have a valid Authenticode signature: $Path ($($signature.Status))" `
            "下载文件的 Authenticode 签名无效：$Path（$($signature.Status)）")
    }
}

function Expand-SetupZip {
    param(
        [Parameter(Mandatory = $true)][string]$Archive,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    if (-not (Test-PathIsUnderRoot $Destination $script:TempRoot)) {
        throw (Get-SetupText `
            "Archives may only be extracted inside the setup temporary directory." `
            "压缩包只能解压到安装临时目录。")
    }
    $archiveName = [IO.Path]::GetFileName($Archive)
    Write-SetupInfo "Extracting archive: $archiveName" "正在解压压缩包：$archiveName"
    [IO.Directory]::CreateDirectory($Destination) | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($Archive, $Destination)
    Write-SetupInfo "Archive extraction completed: $archiveName" "压缩包解压完成：$archiveName"
}

function Expand-SetupArchiveWithSevenZip {
    param(
        [Parameter(Mandatory = $true)][string]$Archive,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    if (-not (Test-PathIsUnderRoot $Destination $script:TempRoot)) {
        throw (Get-SetupText `
            "Archives may only be extracted inside the setup temporary directory." `
            "压缩包只能解压到安装临时目录。")
    }
    if (-not (Test-Path -LiteralPath $script:ToolPaths.SevenZip -PathType Leaf)) {
        throw (Get-SetupText "7-Zip is required to extract this archive." "解压此压缩包需要 7-Zip。")
    }
    $archiveName = [IO.Path]::GetFileName($Archive)
    Write-SetupInfo "Extracting archive: $archiveName" "正在解压压缩包：$archiveName"
    [IO.Directory]::CreateDirectory($Destination) | Out-Null
    Invoke-SetupCommand `
        -FilePath $script:ToolPaths.SevenZip `
        -Arguments @("x", $Archive, "-o$Destination", "-y", "-bso0", "-bsp0") | Out-Null
    Write-SetupInfo "Archive extraction completed: $archiveName" "压缩包解压完成：$archiveName"
}
function Get-SetupTextFromUri {
    param(
        [Parameter(Mandatory = $true)][Uri]$Uri,
        [Parameter(Mandatory = $true)][string]$CacheName
    )

    $cachePath = Join-Path $script:TempRoot $CacheName
    if (-not (Test-Path -LiteralPath $cachePath -PathType Leaf)) {
        Invoke-SetupDownload -Uri $Uri -Destination $cachePath | Out-Null
    }
    return [IO.File]::ReadAllText($cachePath)
}

function Get-SetupJsonFromUri {
    param(
        [Parameter(Mandatory = $true)][Uri]$Uri,
        [Parameter(Mandatory = $true)][string]$CacheName
    )

    return (Get-SetupTextFromUri -Uri $Uri -CacheName $CacheName | ConvertFrom-Json)
}

function Get-GitHubWebRelease {
    param([Parameter(Mandatory = $true)][string]$Repository)

    $safeName = $Repository.Replace('/', '-')
    $releasePage = Get-SetupTextFromUri `
        -Uri ([Uri]"https://github.com/$Repository/releases/latest") `
        -CacheName "$safeName-latest.html"
    $fragment = [regex]::Match($releasePage,
        '(?i)<include-fragment\b[^>]*\bsrc="(?:https://github\.com)?(?<path>/(?<repo>[^/"]+/[^/"]+)/releases/expanded_assets/(?<tag>[^"?#]+))"')
    if (-not $fragment.Success) {
        throw (Get-SetupText `
            "Could not find the latest release assets on the GitHub page for $Repository." `
            "无法在 $Repository 的 GitHub 页面找到最新版附件。")
    }

    $assetsPath = [Net.WebUtility]::HtmlDecode($fragment.Groups["path"].Value)
    $assetsPage = Get-SetupTextFromUri -Uri ([Uri]("https://github.com" + $assetsPath)) -CacheName "$safeName-assets.html"
    $linkPattern = '(?i)\bhref="(?:https://github\.com)?(?<path>/' +
        [regex]::Escape($fragment.Groups["repo"].Value) + '/releases/download/[^"]+)"'
    $assets = @(
        foreach ($row in [regex]::Matches($assetsPage, '(?is)<li\b[^>]*>.*?</li>')) {
            $link = [regex]::Match($row.Value, $linkPattern)
            if (-not $link.Success) {
                continue
            }
            $path = [Net.WebUtility]::HtmlDecode($link.Groups["path"].Value)
            $uri = [Uri]("https://github.com" + $path)
            [pscustomobject]@{
                name = [Uri]::UnescapeDataString($uri.Segments[-1])
                url = $uri.AbsoluteUri
                browser_download_url = $uri.AbsoluteUri
                digest = [regex]::Match($row.Value, '(?i)\bsha256:[0-9a-f]{64}\b').Value
                size = 0L
                updated_at = [regex]::Match($row.Value, '\bdatetime="([^"]+)"').Groups[1].Value
            }
        }
    )
    return [pscustomobject]@{
        tag_name = [Uri]::UnescapeDataString([Net.WebUtility]::HtmlDecode($fragment.Groups["tag"].Value))
        assets = $assets
        body = [Net.WebUtility]::HtmlDecode([regex]::Replace($releasePage, '(?s)<[^>]+>', ' '))
    }
}

function Get-GitHubLatestReleaseAsset {
    param(
        [Parameter(Mandatory = $true)][string]$Repository,
        [Parameter(Mandatory = $true)][string]$AssetPattern
    )

    $cacheKey = "github:${Repository}:$AssetPattern"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    $safeName = $Repository.Replace('/', '-')
    try {
        $release = Get-SetupJsonFromUri `
            -Uri ([Uri]"https://api.github.com/repos/$Repository/releases/latest") `
            -CacheName "$safeName-latest.json"
    }
    catch {
        Write-SetupWarning `
            "GitHub API release lookup failed for $Repository. Trying the release page." `
            "GitHub API 查询 $Repository 的发布信息失败，改用官方发布页面。"
        $release = Get-GitHubWebRelease -Repository $Repository
    }
    $assets = @($release.assets | Where-Object { [string]$_.name -match $AssetPattern })
    if ($assets.Count -ne 1) {
        throw (Get-SetupText `
            "Expected one release asset for $Repository matching $AssetPattern; found $($assets.Count)." `
            "$Repository 中应有一个匹配 $AssetPattern 的发布文件，实际找到 $($assets.Count) 个。")
    }

    $asset = $assets[0]
    $sha256 = ""
    $digest = [string]$asset.digest
    if ($digest -match '^sha256:([0-9a-fA-F]{64})$') {
        $sha256 = $Matches[1]
    }
    $version = ([string]$release.tag_name).TrimStart('v', 'V')
    $result = [pscustomobject]@{
        Version = $version
        Tag = [string]$release.tag_name
        Name = [string]$asset.name
        Uri = [Uri]$asset.url
        DirectUri = [Uri]$asset.browser_download_url
        Sha256 = $sha256
        Size = [long]$asset.size
        AssetUpdatedAtUtc = [string]$asset.updated_at
        ReleaseBody = [string]$release.body
    }
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Get-GitHubTagsFromGit {
    param([Parameter(Mandatory = $true)][string]$Repository)

    $refs = Invoke-SetupCommand -FilePath $script:ToolPaths.Git `
        -Arguments @("ls-remote", "--refs", "--tags", "https://github.com/$Repository.git")
    foreach ($line in $refs -split '\r?\n') {
        if ($line -match '^[0-9a-f]{40}\s+refs/tags/(.+)$') {
            $Matches[1]
        }
    }
}

function Get-GitHubLatestTaggedSource {
    param(
        [Parameter(Mandatory = $true)][string]$Repository,
        [Parameter(Mandatory = $true)][string]$TagPattern,
        [Parameter(Mandatory = $true)][string]$ArchiveBaseName
    )

    $cacheKey = "github-tagged-source:${Repository}:$TagPattern"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    $safeName = $Repository.Replace('/', '-')
    try {
        $tags = @(Get-SetupJsonFromUri `
            -Uri ([Uri]"https://api.github.com/repos/$Repository/tags?per_page=100") `
            -CacheName "$safeName-tags.json")
    }
    catch {
        $tags = @()
    }
    # A full first page can hide the stable tag behind nightly tags.
    if ($tags.Count -eq 0 -or $tags.Count -eq 100) {
        $tagNames = @(Get-GitHubTagsFromGit -Repository $Repository)
    }
    else {
        $tagNames = @($tags | ForEach-Object { [string]$_.name })
    }
    $candidates = @(
        foreach ($tagName in $tagNames) {
            $match = [regex]::Match($tagName, $TagPattern)
            if ($match.Success -and $match.Groups["version"].Success) {
                [pscustomobject]@{
                    Tag = $tagName
                    Version = $match.Groups["version"].Value
                }
            }
        }
    )
    if ($candidates.Count -eq 0) {
        throw (Get-SetupText `
            "No stable source tag was found for $Repository." `
            "未找到 $Repository 的稳定源码标签。")
    }

    $selected = $candidates |
        Sort-Object { ConvertTo-ComparableVersion $_.Version } -Descending |
        Select-Object -First 1
    $escapedTag = [Uri]::EscapeDataString($selected.Tag)
    $result = [pscustomobject]@{
        Version = $selected.Version
        Tag = $selected.Tag
        Name = "$ArchiveBaseName-$($selected.Version).zip"
        Uri = [Uri]"https://codeload.github.com/$Repository/zip/refs/tags/$escapedTag"
        Sha256 = ""
        Size = 0L
    }
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Invoke-SetupBuildCommand {
    param(
        [Parameter(Mandatory = $true)][string]$DisplayName,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [int[]]$AcceptedExitCodes = @(0)
    )

    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
        throw (Get-SetupText "Build executable not found: $FilePath" "未找到编译程序：$FilePath")
    }
    Write-SetupInfo "Running build step: $DisplayName" "正在执行编译步骤：$DisplayName"
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & $FilePath @Arguments 2>&1 | ForEach-Object { Write-Host ([string]$_) }
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($AcceptedExitCodes -notcontains $exitCode) {
        throw (Get-SetupText `
            "Build step failed with exit code ${exitCode}: $DisplayName" `
            "编译步骤执行失败，退出码 ${exitCode}：$DisplayName")
    }
    $seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 1)
    Write-SetupInfo "Build step completed in $seconds s: $DisplayName" "编译步骤耗时 $seconds 秒：$DisplayName"
}

function ConvertTo-Msys2Path {
    param([Parameter(Mandatory = $true)][string]$Path)

    $cygpath = Join-Path $script:ToolPaths.Msys2Root "usr\bin\cygpath.exe"
    return Invoke-SetupCommand -FilePath $cygpath -Arguments @("-u", $Path)
}

function Write-SetupTempScript {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Content,
        [switch]$X64Toolchain
    )

    $path = Join-Path $script:TempRoot $Name
    if (-not (Test-PathIsUnderRoot $path $script:TempRoot)) {
        throw "Generated build scripts must remain inside the setup temporary directory."
    }
    $prefix = if ($X64Toolchain) { "ucrt64" } else { $script:MsysPrefix }
    $normalized = (@(
        "export PATH=/$prefix/bin:/usr/bin",
        ('export PKG_CONFIG="$(cygpath -m /{0}/bin/pkgconf.exe)"' -f $prefix),
        ('export PKG_CONFIG_LIBDIR="$(cygpath -mp /{0}/lib/pkgconfig:/{0}/share/pkgconfig)"' -f $prefix),
        'unset PKG_CONFIG_PATH'
    ) -join "`n") + "`n"
    if ($prefix -eq "clangarm64") {
        $normalized += "export CC=clang CXX=clang++ AR=llvm-ar NM=llvm-nm RANLIB=llvm-ranlib RC=llvm-windres STRIP=llvm-strip`n"
    }
    $normalized += $Content.Replace("`r`n", "`n")
    [IO.File]::WriteAllText($path, $normalized, (New-Object Text.UTF8Encoding($false)))
    return $path
}

function Set-SourceTextReplacement {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$OldText,
        [Parameter(Mandatory = $true)][string]$NewText,
        [Parameter(Mandatory = $true)][string]$Description
    )

    $source = [IO.File]::ReadAllText($Path)
    $oldNormalized = $OldText.Replace("`r`n", "`n")
    $newNormalized = $NewText.Replace("`r`n", "`n")
    $first = $source.IndexOf($oldNormalized, [StringComparison]::Ordinal)
    $last = $source.LastIndexOf($oldNormalized, [StringComparison]::Ordinal)
    if ($first -ge 0 -and $first -eq $last) {
        [IO.File]::WriteAllText(
            $Path,
            $source.Replace($oldNormalized, $newNormalized),
            (New-Object Text.UTF8Encoding($false))
        )
        return
    }
    if ($source.Contains($newNormalized)) {
        return
    }
    throw (Get-SetupText `
        "Unable to apply source update: $Description" `
        "无法应用源码修改：$Description")
}
function Get-PythonStableVersions {
    $cacheKey = "python-windows-stable-versions"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return @($script:ReleaseCache[$cacheKey])
    }

    $releases = @(Get-SetupJsonFromUri `
        -Uri ([Uri]"https://www.python.org/api/v2/downloads/release/?is_published=true&pre_release=false") `
        -CacheName "python-stable-releases.json")
    $versions = @(
        $releases |
            ForEach-Object {
                $nameMatch = [regex]::Match(
                    [string]$_.name,
                    '^Python (3\.[0-9]+\.[0-9]+)$',
                    'IgnoreCase'
                )
                if ($nameMatch.Success) {
                    $nameMatch.Groups[1].Value
                }
            } |
            Sort-Object -Unique |
            Sort-Object { ConvertTo-ComparableVersion $_ } -Descending
    )
    if ($versions.Count -eq 0) {
        throw (Get-SetupText `
            "Unable to determine the latest stable Python release." `
            "无法确定最新的 Python 稳定版本。")
    }

    $script:ReleaseCache[$cacheKey] = $versions
    return $versions
}

function Get-PythonWindowsRelease {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][string[]]$Versions
    )

    foreach ($version in $Versions) {
        $name = "python-$version-$script:PythonArchitecture.exe"
        $releaseUri = [Uri]"https://www.python.org/ftp/python/$version/"
        $files = Get-SetupTextFromUri -Uri $releaseUri -CacheName "python-$version-files.html"
        # Security-only releases can omit Windows binaries.
        if (-not $files.Contains("href=`"$name`"")) {
            continue
        }
        return [pscustomobject]@{
            Version = $version
            Name = $name
            Uri = [Uri]::new($releaseUri, $name)
            Sha256 = ""
        }
    }
    throw (Get-SetupText `
        "No matching Python Windows package was found." `
        "未找到匹配的 Python Windows 发行包。")
}

function Get-LatestPythonRelease {
    return Get-PythonWindowsRelease -Versions @(Get-PythonStableVersions)
}

function Get-PreviousPythonRelease {
    param([Parameter(Mandatory = $true)][string]$Version)

    $currentVersion = ConvertTo-ComparableVersion $Version
    if ($currentVersion.Minor -le 0) {
        throw (Get-SetupText `
            "No previous Python minor version is available for fallback." `
            "没有可用于回退的 Python 次版本。")
    }
    $targetMinor = $currentVersion.Minor - 1
    $fallbackVersions = @(
        Get-PythonStableVersions |
            Where-Object {
                $candidate = ConvertTo-ComparableVersion $_
                $candidate.Major -eq $currentVersion.Major -and
                $candidate.Minor -eq $targetMinor
            }
    )
    if ($fallbackVersions.Count -eq 0) {
        throw (Get-SetupText `
            "Unable to determine the previous stable Python minor release." `
            "无法确定上一个 Python 稳定次版本。")
    }
    return Get-PythonWindowsRelease -Versions $fallbackVersions
}

function Set-PythonToolPathsForVersion {
    param(
        [Parameter(Mandatory = $true)][string]$Version,
        [switch]$RequireInstalled
    )

    $parsedVersion = ConvertTo-ComparableVersion $Version
    $directoryName = "Python{0}{1}" -f $parsedVersion.Major, $parsedVersion.Minor
    $root = Join-Path "C:\Program Files" $directoryName
    $python = Join-Path $root "python.exe"
    if ($script:IsArm64 -and (Test-SetupBinary $python 0x8664)) {
        $root = Join-Path "C:\Program Files" "$directoryName-arm64"
        $python = Join-Path $root "python.exe"
    }
    $installation = Get-DetectedPythonInstallation -PreferredExecutable $python -ExpectedVersion $Version
    if ($null -ne $installation) {
        if ($python -ne $installation.Executable) {
            Write-SetupInfo `
                "Using Python $Version at $($installation.Executable)." `
                "使用位于 $($installation.Executable) 的 Python $Version。"
        }
        $root = $installation.Root
        $python = $installation.Executable
    }
    elseif ($RequireInstalled) {
        throw (Get-SetupText `
            "Could not locate Python $Version ($script:InstallerArchitecture) after installation. Expected $python or a registered installation of that version." `
            "安装后未找到 Python $Version（$script:InstallerArchitecture）。预期路径为 $python，或使用该版本已注册的安装位置。")
    }

    $script:ToolPaths.PythonRoot = $root
    $script:ToolPaths.Python = $python
    $script:ToolPaths.PythonScripts = Join-Path $root "Scripts"
}

function Initialize-PythonRuntimeSelection {
    $latestRelease = Get-LatestPythonRelease
    $selectedRelease = $latestRelease
    $state = $script:Manifest.components["python-selection"]
    if ($null -ne $state -and [string]$state.status -eq "fallback") {
        $attemptedProperty = $state.PSObject.Properties["attempted_version"]
        if (
            $null -ne $attemptedProperty -and
            [string]$attemptedProperty.Value -eq $latestRelease.Version -and
            [string]$state.version
        ) {
            $selectedRelease = Get-PythonWindowsRelease -Versions @([string]$state.version)
            Write-SetupInfo `
                "Reusing Python $($selectedRelease.Version) because Python $($latestRelease.Version) previously failed dependency installation." `
                "继续使用 Python $($selectedRelease.Version)，因为 Python $($latestRelease.Version) 之前未能完成依赖安装。"
        }
    }

    $script:LatestPythonRelease = $latestRelease
    $script:SelectedPythonRelease = $selectedRelease
    Set-PythonToolPathsForVersion $selectedRelease.Version
}

function Set-PythonFallbackSelection {
    param(
        [Parameter(Mandatory = $true)]$Release,
        [Parameter(Mandatory = $true)][string]$AttemptedVersion
    )

    $script:SelectedPythonRelease = $Release
    Set-PythonToolPathsForVersion $Release.Version
    $script:Manifest.components["python-selection"] = [ordered]@{
        version = $Release.Version
        status = "fallback"
        attempted_version = $AttemptedVersion
        verified_at_utc = [DateTime]::UtcNow.ToString("o")
    }
    Save-SetupManifest
}

function Get-LatestNasmRelease {
    $cacheKey = "nasm-windows-latest"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    $html = Get-SetupTextFromUri `
        -Uri ([Uri]"https://www.nasm.us/pub/nasm/releasebuilds/") `
        -CacheName "nasm-release-index.html"
    $versions = @(
        [regex]::Matches($html, 'href="([0-9]+\.[0-9]+(?:\.[0-9]+)?)/"', 'IgnoreCase') |
            ForEach-Object { $_.Groups[1].Value } |
            Sort-Object -Unique
    )
    if ($versions.Count -eq 0) {
        throw (Get-SetupText "No stable NASM release was found." "未找到 NASM 稳定版本。")
    }
    $version = $versions |
        Sort-Object { ConvertTo-ComparableVersion $_ } -Descending |
        Select-Object -First 1
    $result = [pscustomobject]@{
        Version = $version
        Name = "nasm-$version-win64.zip"
        Uri = [Uri]"https://www.nasm.us/pub/nasm/releasebuilds/$version/win64/nasm-$version-win64.zip"
        Sha256 = ""
    }
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Initialize-SetupVisualStudio {
    param($Windows)

    $useVisualStudio2022 = $Mode -eq "Desktop" -and $Windows.IsClient -and
        $Windows.Architecture -eq "AMD64" -and $Windows.Build -lt 22000
    $script:VisualStudio = if ($useVisualStudio2022) {
        @{
            Year = "2022"
            VersionRange = "[17.0,18.0)"
            Channel = "17/release"
            ChannelId = "VisualStudio.17.Release"
            InstallPath = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools"
        }
    }
    else {
        @{
            Year = "2026"
            VersionRange = "[18.0,19.0)"
            Channel = "stable"
            ChannelId = "VisualStudio.18.Stable"
            InstallPath = "C:\Program Files\Microsoft Visual Studio\18\BuildTools"
        }
    }
}

function Get-LatestVisualStudioRelease {
    $cacheKey = "visual-studio-" + $script:VisualStudio.Channel.Replace("/", "-")
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    $releaseUri = "https://aka.ms/vs/$($script:VisualStudio.Channel)"
    $channel = Get-SetupJsonFromUri -Uri ([Uri]"$releaseUri/channel") -CacheName "$cacheKey-channel.json"
    $version = [string]$channel.info.buildVersion
    if (-not $version) {
        $manifest = $channel.channelItems |
            Where-Object { [string]$_.id -eq "Microsoft.VisualStudio.Manifests.VisualStudio" } |
            Select-Object -First 1
        $version = [string]$manifest.version
    }
    if (-not $version) {
        throw (Get-SetupText `
            "Unable to determine the latest Visual Studio Build Tools version." `
            "无法确定最新的 Visual Studio Build Tools 版本。")
    }

    $result = [pscustomobject]@{
        Version = $version
        Name = "vs_buildtools.exe"
        Uri = [Uri]"$releaseUri/vs_buildtools.exe"
        Sha256 = ""
    }
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Get-LatestPythonPackageVersion {
    param([Parameter(Mandatory = $true)][string]$Distribution)

    $python = Get-ActivePythonExecutable
    $cacheKey = "python-package:${python}:$Distribution"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return [string]$script:ReleaseCache[$cacheKey]
    }
    $arguments = @(
        "-m", "pip", "index", "versions", $Distribution,
        "--json",
        "--disable-pip-version-check"
    )
    if ($Distribution -notin @("opencc", "fugashi", "mojimoji")) { $arguments += "--only-binary=:all:" }
    if ($script:ProxyAddress -ne "DIRECT") {
        $arguments += @("--proxy", $script:ProxyAddress)
    }
    $metadata = Invoke-SetupCommand -FilePath $python -Arguments $arguments | ConvertFrom-Json
    $version = [string]$metadata.latest
    if (-not $version) {
        throw ((Get-SetupText `
            "Unable to determine the latest compatible version for Python package {0}." `
            "无法确定 Python 包 {0} 的最新兼容版本。") -f $Distribution)
    }
    $script:ReleaseCache[$cacheKey] = $version
    return $version
}

function ConvertTo-ComparableVersion {
    param([Parameter(Mandatory = $true)][string]$VersionText)

    $match = [regex]::Match(($VersionText -replace '\.windows\.', '.'), '\d+(?:\.\d+){0,3}')
    if (-not $match.Success) {
        throw "Unable to parse version: $VersionText"
    }

    $parts = @($match.Value.Split('.') | ForEach-Object { [int]$_ })
    while ($parts.Count -lt 4) {
        $parts += 0
    }
    return New-Object Version($parts[0], $parts[1], $parts[2], $parts[3])
}

function Compare-SetupVersion {
    param(
        [Parameter(Mandatory = $true)][string]$Left,
        [Parameter(Mandatory = $true)][string]$Right
    )

    # A different commit must rebuild even if the previous SHA sorts later.
    if ($Right -cmatch '^[0-9a-f]{40}$') {
        return $(if ($Left -ceq $Right) { 0 } else { -1 })
    }
    $leftVersion = ConvertTo-ComparableVersion $Left
    $rightVersion = ConvertTo-ComparableVersion $Right
    return $leftVersion.CompareTo($rightVersion)
}

function Register-SetupComponent {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$EnglishName,
        [Parameter(Mandatory = $true)][string]$ChineseName,
        [Parameter(Mandatory = $true)][scriptblock]$GetInstalledVersion,
        [Parameter(Mandatory = $true)][scriptblock]$GetAvailableVersion,
        [Parameter(Mandatory = $true)][scriptblock]$Install,
        [Parameter(Mandatory = $true)][scriptblock]$Verify,
        [switch]$AlwaysRun,
        [switch]$ReuseInstalled,
        [string]$BuildToolchain,
        [string]$Architecture
    )

    if ($script:RegisteredComponents.Contains($Name)) {
        throw "Duplicate setup component: $Name"
    }
    $script:RegisteredComponents[$Name] = [pscustomobject]@{
        Name = $Name
        EnglishName = $EnglishName
        ChineseName = $ChineseName
        GetInstalledVersion = $GetInstalledVersion
        GetAvailableVersion = $GetAvailableVersion
        Install = $Install
        Verify = $Verify
        AlwaysRun = [bool]$AlwaysRun
        ReuseInstalled = [bool]$ReuseInstalled
        BuildToolchain = $BuildToolchain
        Architecture = $Architecture
    }
}

function Initialize-SetupManifest {
    $components = [ordered]@{}
    if (Test-Path -LiteralPath $script:ManifestPath -PathType Leaf) {
        try {
            $loaded = Get-Content -Raw -Encoding UTF8 -LiteralPath $script:ManifestPath | ConvertFrom-Json
            $savedArchitecture = $loaded.system.PSObject.Properties["architecture"]
            if ($loaded.components -and
                (($savedArchitecture -and [string]$savedArchitecture.Value -eq $script:Architecture) -or
                    (-not $savedArchitecture -and -not $script:IsArm64))) {
                foreach ($property in $loaded.components.PSObject.Properties) {
                    $components[$property.Name] = $property.Value
                }
            }
        }
        catch {
            Write-SetupWarning `
                "The existing installation manifest is invalid and will be rebuilt." `
                "现有安装清单无效，将重新创建。"
        }
    }

    $script:Manifest = [ordered]@{
        schema_version = 1
        updated_at_utc = [DateTime]::UtcNow.ToString("o")
        system = [ordered]@{}
        components = $components
    }
}

function Save-SetupManifest {

    if (-not $script:TempRoot) {
        throw "The temporary directory is not initialized."
    }

    $manifestDirectory = Split-Path -Parent $script:ManifestPath
    [IO.Directory]::CreateDirectory($manifestDirectory) | Out-Null
    $stagedManifest = Join-Path $script:TempRoot "environment-manifest.json"
    $json = $script:Manifest | ConvertTo-Json -Depth 8
    [IO.File]::WriteAllText($stagedManifest, $json, (New-Object Text.UTF8Encoding($false)))
    [IO.File]::Copy($stagedManifest, $script:ManifestPath, $true)
}

function Update-ManifestComponent {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Version,
        [Parameter(Mandatory = $true)][string]$Status,
        [string]$Architecture,
        [string]$Reason
    )

    $script:Manifest.components[$Name] = [ordered]@{
        version = $Version
        status = $Status
        verified_at_utc = [DateTime]::UtcNow.ToString("o")
    }
    if ($Architecture) {
        $script:Manifest.components[$Name].architecture = $Architecture
    }
    if ($Reason) {
        $script:Manifest.components[$Name].reason = $Reason
    }
}

function Get-BuildFingerprint {
    param([string[]]$Inputs)

    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($Inputs -join "`n"))
        return [BitConverter]::ToString($sha256.ComputeHash($bytes)).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $sha256.Dispose()
    }
}

function Get-WindowsComponentRevision {
    param([string]$Name)
    if ($script:WindowsComponentRevisions.ContainsKey($Name)) {
        return [string]$script:WindowsComponentRevisions[$Name]
    }
    return "1"
}

function Get-ComponentBuildCache {
    param([string]$Name, [string]$Version, [string]$BuildToolchain)

    if (-not $script:BuildCacheRoot) {
        return $null
    }

    $revision = Get-WindowsComponentRevision $Name
    $archiveRoot = $script:BuildCacheRoot
    $options = @()
    $sourceInputs = @()
    $legacyExtra = @()
    $acceptLegacy = $revision -eq "1"
    switch ($Name) {
        "7zip" {
            $directory = Split-Path -Parent $script:ToolPaths.SevenZip
            $files = @($script:ToolPaths.SevenZip, (Join-Path $directory "7z.dll"), (Join-Path $directory "License.txt"))
        }
        "ffmpeg" {
            $files = @($script:ToolPaths.Ffmpeg, $script:ToolPaths.Ffprobe, $script:ToolPaths.FfmpegNotices)
            $options += $script:FfmpegConfigureOptions
            if ($script:FfmpegHardwareBackends.Count -gt 0) {
                $files += $script:ToolPaths.GpuCapabilities
                $sourceInputs += (Get-FileHash -LiteralPath (Join-Path $script:SetupDirectory 'tools\gpu_encode_capabilities.cpp')).Hash
            }
        }
        "flac" { $files = @($script:ToolPaths.Flac, $script:ToolPaths.FlacLibrary) }
        "tsmuxer" {
            $files = @($script:ToolPaths.TsMuxer, $script:ToolPaths.TsMuxerNotices, "$($script:ToolPaths.TsMuxer).build.txt")
            $options += $script:TsMuxerLinkOptions
        }
        "dovi-tool" { $files = @($script:ToolPaths.DoviTool) }
        "hdr10plus-tool" { $files = @($script:ToolPaths.Hdr10PlusTool) }
        "x264" {
            $files = @($script:ToolPaths.X264, $script:ToolPaths.X264Version)
            $sourceInputs += (Get-X264Release).Commit
        }
        "x265" {
            $files = @($script:ToolPaths.X265, $script:ToolPaths.X265Version)
            if ($script:IsArm64) { $options += $script:X265Arm64BuildProfile }
        }
        "svt-av1" {
            $files = @($script:ToolPaths.SvtAv1)
            $sourceInputs += (Get-SvtAv1Release).Uri.AbsoluteUri
            $acceptLegacy = $false
            if ($script:IsArm64) { $options += "arm64-lto" }
        }
        "fdkaac" {
            $files = @($script:ToolPaths.FdkAac, $script:ToolPaths.FdkAacBuildRecord)
            $sourceInputs += (Get-FdkAacLibraryBuildKey (Get-FdkAacLibraryRelease).Version)
            $acceptLegacy = $false
        }
        "libudfread" { $files = @($script:ToolPaths.Libudfread, $script:ToolPaths.LibudfreadVersion, $script:ToolPaths.LibudfreadLicense) }
        "libass" { $files = @($script:ToolPaths.Libass, $script:ToolPaths.LibassVersion) }
        "opencv" {
            $files = @($script:OpenCVModule, $script:OpenCVLicense, $script:OpenCVVersion, $script:OpenCVRecipeFile)
            $sourceInputs += $script:OpenCVRecipe
            if ($CompatibilityWorkDirectory) { $archiveRoot = Join-Path $CompatibilityWorkDirectory "cache" }
            $acceptLegacy = $false
        }
        "libsndfile" {
            $files = @($script:ToolPaths.PackagedLibsndfile, (Join-Path $script:LibsndfileDirectory "COPYING"))
            $options += $script:LibsndfileVersion
        }
        "vapoursynth" {
            if (-not $script:IsArm64) { return $null }
            $files = @()
            $pythonVersion = $script:SelectedPythonRelease.Version
            $options += ([version]$pythonVersion).ToString(2)
            $legacyExtra = @(
                $pythonVersion
                (Get-FileHash -LiteralPath (Join-Path $script:SetupDirectory "tools\install_vapoursynth_r79_windows.py")).Hash
                (Get-Command Install-VapourSynthR79).Definition
            )
        }
        "vapoursynth-classic" {
            $files = @(Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth-build.json")
            $legacyExtra += (Get-FileHash -LiteralPath (Join-Path $script:SetupDirectory "tools\build_vapoursynth_windows.py")).Hash
            $options += Invoke-SetupCommand -FilePath $script:ToolPaths.VapourSynthPython -Arguments @(
                "-c", "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))"
            )
            foreach ($dependency in (Get-VapourSynthSourceDependencies).Values) {
                $sourceInputs += $dependency.Version
            }
        }
        default { return $null }
    }

    if ($CompatibilityWorkDirectory -and $BuildToolchain -eq "msys2") {
        $archiveRoot = Join-Path $CompatibilityWorkDirectory "cache"
        $sourceInputs += @($script:Win7MingwPackages.Values)
        $acceptLegacy = $false
    }
    $legacyKeys = @()
    if ($acceptLegacy) {
        foreach ($oldRecipe in $script:LegacyBuildRecipeHashes) {
            $legacyInputs = @($oldRecipe, $Name)
            if ($Name -eq "vapoursynth-classic") {
                $legacyInputs += $legacyExtra + $options
            }
            elseif ($Name -eq "vapoursynth") {
                $legacyInputs += $legacyExtra
            }
            else {
                $legacyInputs += $options
            }
            $legacyKeys += Get-BuildFingerprint $legacyInputs
        }
    }
    return [pscustomobject]@{
        Name = $Name
        Archive = Join-Path $archiveRoot "$Name.zip"
        Key = Get-BuildFingerprint (@("windows-component-v2", $script:Architecture, $Name, $revision, $Version) + $options + $sourceInputs)
        LegacyKeys = $legacyKeys
        Files = $files
        Artifacts = Join-Path $script:TempRoot "artifacts-$Name"
        Restored = Join-Path $script:TempRoot "restored-$Name"
    }
}

function Invoke-BuildArtifactCache {
    param([string]$Operation, [string]$Archive, [string]$Key, [string]$Directory, [string[]]$LegacyKeys = @())

    $helper = Join-Path $script:SetupDirectory "tools\windows_build_cache.py"
    $arguments = @($helper, $Operation, $Archive, $Key, $Directory)
    foreach ($previous in $LegacyKeys) {
        $arguments += @("--legacy-key", $previous)
    }
    return Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments $arguments
}

function Restore-ComponentBuildCache {
    param($Cache)

    $status = Invoke-BuildArtifactCache "restore" $Cache.Archive $Cache.Key $Cache.Restored $Cache.LegacyKeys
    if ($status -notin @("hit", "legacy")) {
        return ""
    }
    if ($Cache.Name -eq "ffmpeg" -and $script:SharedFfmpeg) {
        [IO.Directory]::CreateDirectory($script:FfmpegSdk) | Out-Null
        Get-ChildItem -LiteralPath $Cache.Restored | Copy-Item -Destination $script:FfmpegSdk -Recurse -Force
        return $status
    }
    if ($Cache.Name -eq "vapoursynth") {
        Install-VapourSynthR79 -Artifacts $Cache.Restored
        return $status
    }
    if ($Cache.Name -eq "vapoursynth-classic") {
        Install-VapourSynthClassic -Artifacts $Cache.Restored
        return $status
    }
    foreach ($file in $Cache.Files) {
        $cachedFile = Join-Path $Cache.Restored ([IO.Path]::GetFileName($file))
        if (-not (Test-Path -LiteralPath $cachedFile -PathType Leaf)) {
            return ""
        }
    }
    foreach ($file in $Cache.Files) {
        $cachedFile = Join-Path $Cache.Restored ([IO.Path]::GetFileName($file))
        Install-ConfiguredFile -Source $cachedFile -Destination $file
    }
    return $status
}

function Save-ComponentBuildCache {
    param($Cache, [switch]$Migrating)

    if ($Cache.Name -eq "ffmpeg" -and $script:SharedFfmpeg) {
        Invoke-BuildArtifactCache "save" $Cache.Archive $Cache.Key $script:FfmpegSdk | Out-Null
        return
    }
    if ($Migrating -and $Cache.Name -in @("vapoursynth", "vapoursynth-classic")) {
        Invoke-BuildArtifactCache "save" $Cache.Archive $Cache.Key $Cache.Restored | Out-Null
        return
    }
    [IO.Directory]::CreateDirectory($Cache.Artifacts) | Out-Null
    foreach ($file in $Cache.Files) {
        Copy-Item -LiteralPath $file -Destination $Cache.Artifacts -Force
    }
    Invoke-BuildArtifactCache "save" $Cache.Archive $Cache.Key $Cache.Artifacts | Out-Null
}

function Initialize-SetupBuildToolchain {
    param([string]$Name)

    if (-not $script:BuildCacheRoot -or -not $Name) {
        return
    }
    foreach ($tool in $script:BuildToolchains[$Name]) {
        if (-not $script:PreparedBuildTools.ContainsKey($tool)) {
            Invoke-SetupComponent $script:RegisteredComponents[$tool]
            $script:PreparedBuildTools[$tool] = $true
        }
    }
}

function Invoke-SetupComponent {
    param([Parameter(Mandatory = $true)]$Component)

    $displayName = Get-SetupText $Component.EnglishName $Component.ChineseName
    Write-SetupInfo "Checking $displayName" "正在检查 $displayName"

    $configuredPath = ""
    if ($Mode -eq "Build" -and $Component.Name -in @("git", "cmake", "ninja", "nasm") -and
        -not (Test-Path -LiteralPath $script:ToolPaths[$Component.Name] -PathType Leaf)) {
        $command = Get-Command "$($Component.Name).exe" -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($command) {
            $configuredPath = $script:ToolPaths[$Component.Name]
            $script:ToolPaths[$Component.Name] = $command.Source
        }
    }

    $installedVersion = ""
    if ($Component.ReuseInstalled) {
        try {
            if ([bool](& $Component.Verify)) {
                $installedVersion = [string](& $Component.GetInstalledVersion)
            }
        }
        catch {
            Write-SetupWarning `
                "Unable to use the existing $displayName. $($_.Exception.Message)" `
                "无法使用现有的 $displayName。$($_.Exception.Message)"
        }
        if ($installedVersion) {
            Update-ManifestComponent $Component.Name $installedVersion "satisfied" -Architecture $Component.Architecture
            Write-SetupInfo `
                "Reusing $displayName $installedVersion." `
                "复用 $displayName $installedVersion。"
            return
        }
    }

    Write-SetupInfo `
        "Checking the target version/status for $displayName." `
        "正在查询 $displayName 的目标版本/状态。"
    $availableVersion = [string](& $Component.GetAvailableVersion)
    $cache = Get-ComponentBuildCache $Component.Name $availableVersion $Component.BuildToolchain
    if ($null -ne $cache -and -not $availableVersion) {
        throw (Get-SetupText `
            "Unable to determine the upstream version for $displayName." `
            "无法确定 $displayName 的上游版本。")
    }
    Write-SetupInfo `
        "$displayName target version/status: $availableVersion" `
        "$displayName 目标版本/状态：$availableVersion"

    $restored = ""
    # A standard MinGW binary can report the same version but require Windows 8.
    if (-not $Component.ReuseInstalled -and -not ($CompatibilityWorkDirectory -and $Component.BuildToolchain -eq "msys2")) {
        $installedVersion = [string](& $Component.GetInstalledVersion)
    }
    if ($null -ne $cache -and -not $installedVersion) {
        try {
            $restored = Restore-ComponentBuildCache $cache
            if ($restored) {
                $installedVersion = [string](& $Component.GetInstalledVersion)
            }
        }
        catch [Management.Automation.RuntimeException], [IO.IOException] {
            $detail = $_.Exception.Message
            Write-SetupWarning `
                "Unable to restore cached $displayName. Installing it again. $detail" `
                "无法恢复缓存中的 $displayName，将重新安装。$detail"
            $restored = ""
        }
        if ($restored -and -not $installedVersion) {
            Write-SetupWarning `
                "The cached $displayName did not pass verification. Installing it again." `
                "缓存中的 $displayName 未通过验证，将重新安装。"
        }
    }

    if ($installedVersion) {
        Write-SetupInfo `
            "$displayName detected; installed version/status: $installedVersion" `
            "已检测到 $displayName；当前版本/状态：$installedVersion"
    }
    else {
        Write-SetupInfo `
            "$displayName is not installed or not configured." `
            "$displayName 未安装或尚未配置。"
    }

    $needsInstall = $Component.AlwaysRun -or -not $installedVersion
    if (-not $needsInstall -and $availableVersion) {
        try {
            if ((Compare-SetupVersion $installedVersion $availableVersion) -lt 0) {
                $needsInstall = $true
                Write-SetupInfo `
                    "$displayName requires an upgrade: $installedVersion -> $availableVersion" `
                    "$displayName 需要升级：$installedVersion -> $availableVersion"
            }
        }
        catch {
            $needsInstall = $true
            Write-SetupInfo `
                "$displayName version comparison was inconclusive; installation will repair the component." `
                "$displayName 版本比较无法确定，将通过安装进行修复。"
        }
    }
    if (-not $needsInstall -and -not [bool](& $Component.Verify)) {
        $needsInstall = $true
        Write-SetupInfo `
            "$displayName did not pass verification and will be repaired." `
            "$displayName 未通过验证，将进行修复。"
    }

    if ($needsInstall) {
        Initialize-SetupBuildToolchain $Component.BuildToolchain
        if ($configuredPath) {
            $script:ToolPaths[$Component.Name] = $configuredPath
        }
        Write-SetupInfo `
            "Starting installation or configuration of $displayName $availableVersion." `
            "开始安装或配置 $displayName $availableVersion。"
        & $Component.Install $availableVersion
        Write-SetupInfo `
            "Verifying $displayName after installation." `
            "正在验证安装后的 $displayName。"
        if (-not [bool](& $Component.Verify)) {
            throw (Get-SetupText `
                "$displayName verification failed after installation." `
                "$displayName 安装后验证失败。")
        }
        $installedVersion = [string](& $Component.GetInstalledVersion)
        if (-not $installedVersion) {
            throw ((Get-SetupText `
                "{0} did not report a satisfied version/status after installation." `
                "{0} 安装后未报告满足要求的版本/状态。") -f $displayName)
        }
        if ($null -ne $cache) {
            if ((Compare-SetupVersion $installedVersion $availableVersion) -lt 0) {
                throw (Get-SetupText `
                    "$displayName still reports version $installedVersion after installing $availableVersion." `
                    "$displayName 安装 $availableVersion 后仍报告版本 $installedVersion。")
            }
            Save-ComponentBuildCache $cache
        }
        Write-SetupInfo `
            "$displayName verification succeeded." `
            "$displayName 验证成功。"
        Update-ManifestComponent $Component.Name $installedVersion "installed" -Architecture $Component.Architecture
        Write-SetupInfo `
            "$displayName installation/configuration completed: $installedVersion" `
            "$displayName 安装/配置完成：$installedVersion"
        return
    }

    if ($restored) {
        if ($restored -eq "legacy" -and (Compare-SetupVersion $installedVersion $availableVersion) -eq 0) {
            Save-ComponentBuildCache $cache -Migrating
        }
        Update-ManifestComponent $Component.Name $installedVersion "cached" -Architecture $Component.Architecture
        Write-SetupInfo `
            "Restored and verified current $displayName $installedVersion from the build cache." `
            "已从构建缓存恢复并验证当前版本 $displayName $installedVersion。"
        return
    }
    if ($null -ne $cache -and -not $Component.BuildToolchain -and $Component.Name -ne "vapoursynth" -and
        (Compare-SetupVersion $installedVersion $availableVersion) -eq 0) {
        Save-ComponentBuildCache $cache
    }
    Update-ManifestComponent $Component.Name $installedVersion "satisfied" -Architecture $Component.Architecture
    Write-SetupInfo `
        "$displayName is already satisfied; skipping installation." `
        "$displayName 已满足要求，跳过安装。"
}
function Initialize-ConfiguredToolPaths {
    $settingsFile = Join-Path $script:SetupDirectory "src\core\settings.py"
    $pathSettings = [ordered]@{
        SevenZip = "SEVEN_ZIP_PATH"
        Flac = "FLAC_PATH"
        Ffmpeg = "FFMPEG_PATH"
        Ffprobe = "FFPROBE_PATH"
        X265 = "X265_PATH"
        X264 = "X264_PATH"
        SvtAv1 = "SVT_AV1_PATH"
        FdkAac = "FDK_AAC_PATH"
        DoviTool = "DOVI_TOOL_PATH"
        Hdr10PlusTool = "HDR10PLUS_TOOL_PATH"
        VsEdit = "VSEDIT_PATH"
        VsPipe = "VSPIPE_PATH"
        VapourSynthPlugins = "PLUGIN_PATH"
        Libass = "LIBASS_PATH"
        Libudfread = "LIBUDFREAD_PATH"
        TsMuxer = "TS_MUXER_PATH"
        MkvToolNixRoot = "MKVTOOLNIX_PATH"
    }
    if ($Mode -eq "Build") {
        $reader = Join-Path $script:SetupDirectory "tools\windows_tool_paths.py"
        $arguments = @($reader, $settingsFile) + @($pathSettings.Values)
        $configured = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments $arguments | ConvertFrom-Json
        $pathSource = $settingsFile
    }
    else {
        $pathSettings["Qaac"] = "QAAC_PATH"
        $pathSettings["Mpv"] = "MPV_PATH"
        $reader = Join-Path $script:SetupDirectory "tools\setup_tool_paths.py"
        $initialized = Invoke-SetupCommand -FilePath $script:ToolPaths.Python `
            -Arguments @("-B", "-X", "utf8", $reader, "prepare", $settingsFile, $script:SelectedLanguage)
        if ($initialized) {
            Write-Host $initialized
            [void](Read-Host (Get-SetupText `
                "Edit config.json to change any paths. Press Enter when ready to continue." `
                "如需修改路径，请编辑 config.json。准备好后按回车继续。"))
        }
        $configured = Invoke-SetupCommand -FilePath $script:ToolPaths.Python `
            -Arguments @("-B", "-X", "utf8", $reader, "windows", $settingsFile, $script:SelectedLanguage) | ConvertFrom-Json
        $pathSource = "config.json"
    }
    foreach ($name in $pathSettings.Keys) {
        $script:ToolPaths[$name] = [string]$configured.PSObject.Properties[$pathSettings[$name]].Value
    }
    if ($script:SharedFfmpeg) {
        # Both installation modes build the player against this SDK.
        $script:MediaBuildRoot = Join-Path $script:SetupDirectory "build\windows-runtime"
        $script:FfmpegSdk = Join-Path $script:MediaBuildRoot "ffmpeg-$script:InstallerArchitecture"
        if ($Mode -eq "Build") {
            $script:ToolPaths.Ffmpeg = Join-Path $script:FfmpegSdk "bin\ffmpeg.exe"
            $script:ToolPaths.Ffprobe = Join-Path $script:FfmpegSdk "bin\ffprobe.exe"
        }
    }
    $script:ToolPaths["FfmpegNotices"] = Join-Path (Split-Path -Parent $script:ToolPaths.Ffmpeg) "ffmpeg-licenses.txt"
    $script:ToolPaths["GpuCapabilities"] = Join-Path (Split-Path -Parent $script:ToolPaths.Ffmpeg) "bluraysub-gpu-capabilities.exe"
    $script:ToolPaths["FlacLibrary"] = Join-Path (Split-Path -Parent $script:ToolPaths.Flac) "libFLAC.dll"
    $script:ToolPaths["TsMuxerNotices"] = Join-Path (Split-Path -Parent $script:ToolPaths.TsMuxer) "tsmuxer-licenses.txt"
    $script:ToolPaths["X264Version"] = Join-Path (Split-Path -Parent $script:ToolPaths.X264) "x264-version.txt"
    $script:ToolPaths["X265Version"] = Join-Path (Split-Path -Parent $script:ToolPaths.X265) "x265-version.txt"
    $script:ToolPaths["FdkAacBuildRecord"] = "$($script:ToolPaths.FdkAac).build.txt"
    $script:ToolPaths["LibudfreadVersion"] = Join-Path (Split-Path -Parent $script:ToolPaths.Libudfread) "libudfread-version.txt"
    $script:ToolPaths["LibudfreadLicense"] = Join-Path (Split-Path -Parent $script:ToolPaths.Libudfread) "libudfread-COPYING.txt"
    $script:ToolPaths["LibassVersion"] = Join-Path (Split-Path -Parent $script:ToolPaths.Libass) "libass-version.txt"
    $script:ToolPaths["VapourSynthRoot"] = Split-Path -Parent $script:ToolPaths.VsPipe
    $script:ToolPaths["VapourSynthSitePackages"] = Join-Path $script:ToolPaths.VapourSynthRoot "Lib\site-packages"
    if (-not $script:ToolPaths.VapourSynthPlugins) {
        $pluginDirectory = if ($script:IsArm64 -and $VapourSynthRuntime -eq "R79") {
            "vapoursynth-arm64\plugins"
        }
        else {
            "vapoursynth64\plugins"
        }
        $script:ToolPaths.VapourSynthPlugins = Join-Path $script:ToolPaths.VapourSynthRoot $pluginDirectory
    }
    Write-SetupInfo `
        "Loaded Windows tool paths from {0}." `
        "已从 {0} 读取 Windows 工具路径。" `
        -FormatArgs @($pathSource)
}

function Install-ConfiguredFile {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    if ([IO.Path]::GetFullPath($Source) -eq [IO.Path]::GetFullPath($Destination)) {
        return
    }
    [IO.Directory]::CreateDirectory((Split-Path -Parent $Destination)) | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination -Force
}

function Get-SevenZipRelease {
    $arch = $script:InstallerArchitecture
    return Get-GitHubLatestReleaseAsset -Repository "ip7z/7zip" -AssetPattern ('^7z[0-9]+-' + $arch + '\.exe$')
}

function Get-InstalledSevenZipVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.SevenZip)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.SevenZip
    $match = [regex]::Match($output, '7-Zip\s+([0-9]+\.[0-9]+)', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Install-SevenZip {
    param([string]$Version)

    $release = Get-SevenZipRelease
    if (-not $release.Sha256) {
        throw (Get-SetupText `
            "The 7-Zip release does not provide a SHA-256 digest." `
            "7-Zip 发布信息未提供 SHA-256 摘要。")
    }
    $installer = Join-Path $script:TempRoot $release.Name
    Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $installer -Sha256 $release.Sha256 | Out-Null
    $directory = Split-Path -Parent $script:ToolPaths.SevenZip
    # The 7-Zip installer splits unquoted /D values at spaces.
    Invoke-SetupInstaller -FilePath $installer -Arguments @("/S", "/D=$directory")
    Install-ConfiguredFile -Source (Join-Path $directory "7z.exe") -Destination $script:ToolPaths.SevenZip
}

function Test-SevenZip {
    $version = Get-InstalledSevenZipVersion
    if (-not $version -or (Compare-SetupVersion $version "23.00") -lt 0) {
        return $false
    }
    # Desktop also needs archive handlers for 7z and RAR subtitle files.
    $directory = Split-Path -Parent $script:ToolPaths.SevenZip
    $library = Get-Item -LiteralPath (Join-Path $directory "7z.dll") -ErrorAction SilentlyContinue
    if ($null -eq $library -or -not (Test-SetupBinary $library.FullName)) {
        return $false
    }
    return $Mode -eq "Desktop" -or ($library.VersionInfo.ProductVersion -eq $version -and
        (Test-Path -LiteralPath (Join-Path $directory "License.txt") -PathType Leaf))
}

function Get-PythonVersionFromExecutable {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-SetupBinary $Path)) {
        return ""
    }
    $version = Invoke-SetupCommand -FilePath $Path -Arguments @(
        "-I", "-c",
        "import sys; assert sys.implementation.name == 'cpython' and sys.maxsize > 2**32 and sys.version_info.releaselevel == 'final'; print('.'.join(map(str, sys.version_info[:3])))"
    )
    if ($version -match '^[0-9]+\.[0-9]+\.[0-9]+$') {
        return $version
    }
    return ""
}

function Get-DetectedPythonInstallation {
    param(
        [string]$PreferredExecutable = $script:ToolPaths.Python,
        [string]$ExpectedVersion = ""
    )

    $candidatePaths = @($PreferredExecutable)
    if ($ExpectedVersion) {
        if ($Mode -eq "Build" -and $env:RUNNER_TOOL_CACHE) {
            $cachedVersion = Join-Path $env:RUNNER_TOOL_CACHE "Python\$ExpectedVersion"
            if (Test-Path -LiteralPath (Join-Path $cachedVersion "$script:InstallerArchitecture.complete") -PathType Leaf) {
                $candidatePaths += Join-Path $cachedVersion "$script:InstallerArchitecture\python.exe"
            }
        }

        # A Python installer can retain the existing path for this minor version.
        $version = ConvertTo-ComparableVersion $ExpectedVersion
        $series = "$($version.Major).$($version.Minor)"
        $installKey = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("Software\Python\PythonCore\$series\InstallPath", $false)
        if ($null -ne $installKey) {
            try {
                $registeredPython = [string]$installKey.GetValue("ExecutablePath", "")
                if (-not $registeredPython) {
                    $registeredRoot = [string]$installKey.GetValue("", "")
                    if ($registeredRoot) {
                        $registeredPython = Join-Path $registeredRoot "python.exe"
                    }
                }
                if ($registeredPython) {
                    $candidatePaths += $registeredPython
                }
            }
            finally {
                $installKey.Dispose()
            }
        }
    }

    foreach ($candidate in ($candidatePaths | Select-Object -Unique)) {
        try {
            $detectedVersion = Get-PythonVersionFromExecutable $candidate
        }
        catch {
            continue
        }
        if (-not $detectedVersion -or ($ExpectedVersion -and $detectedVersion -ne $ExpectedVersion)) {
            continue
        }

        $root = Split-Path -Parent $candidate
        return [pscustomobject]@{
            Version = $detectedVersion
            Executable = $candidate
            Root = $root
            Scripts = Join-Path $root "Scripts"
        }
    }
}

function Get-InstalledPythonVersion {
    $installation = Get-DetectedPythonInstallation
    if ($null -eq $installation) {
        return ""
    }
    return $installation.Version
}

function Get-ActivePythonExecutable {
    if (-not (Test-Path -LiteralPath $script:ToolPaths.Python -PathType Leaf)) {
        return ""
    }
    return $script:ToolPaths.Python
}

function Install-PythonRuntime {
    param([string]$Version)

    $release = Get-PythonWindowsRelease -Versions @($Version)
    $installer = Join-Path $script:TempRoot $release.Name
    Invoke-SetupDownload -Uri $release.Uri -Destination $installer | Out-Null
    Assert-ValidAuthenticodeSignature $installer
    [IO.Directory]::CreateDirectory($script:ToolPaths.PythonRoot) | Out-Null
    $installLog = Join-Path $script:TempRoot "python-install.log"
    $desktopIntegration = [int]($Mode -eq "Desktop")
    Invoke-SetupInstaller -FilePath $installer -Arguments @(
        "/quiet",
        "/log", $installLog,
        "InstallAllUsers=1",
        "TargetDir=$($script:ToolPaths.PythonRoot)",
        "PrependPath=0",
        "Include_launcher=$desktopIntegration",
        "InstallLauncherAllUsers=$desktopIntegration",
        "Include_pip=1",
        "Include_test=0",
        "Include_doc=0",
        "Shortcuts=$desktopIntegration"
    )
    Set-PythonToolPathsForVersion $Version -RequireInstalled
}

function Test-PythonRuntime {
    $python = Get-ActivePythonExecutable
    if (-not $python -or -not (Test-SetupBinary $python)) {
        Write-SetupWarning `
            "The selected Python executable was not found at $($script:ToolPaths.Python)." `
            "未在 $($script:ToolPaths.Python) 找到选定的 Python 可执行文件。"
        return $false
    }
    try {
        Invoke-SetupCommand -FilePath $python -Arguments @(
            "-I", "-c",
            "import ssl, sqlite3, ctypes, ensurepip; print('ok')"
        ) | Out-Null
        return $true
    }
    catch {
        Write-SetupWarning `
            "Could not verify Python at $python. $($_.Exception.Message)" `
            "无法验证 $python 处的 Python。$($_.Exception.Message)"
        return $false
    }
}

function Get-MachinePathEntries {
    $registryPath = "SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($registryPath, $false)
    if ($null -eq $key) {
        throw (Get-SetupText `
            "Unable to open the system environment registry key." `
            "无法打开系统环境变量注册表项。")
    }
    try {
        $pathValue = [string]$key.GetValue(
            "Path",
            "",
            [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
        )
    }
    finally {
        $key.Dispose()
    }
    return @($pathValue.Split(';') | Where-Object { $_.Trim() })
}

function Test-PythonMachinePath {
    $installation = Get-DetectedPythonInstallation
    if ($null -eq $installation) {
        return $false
    }
    $requiredPaths = @($installation.Root, $installation.Scripts)
    $normalizedEntries = @(Get-MachinePathEntries | ForEach-Object {
        $_.Trim().Trim('"').TrimEnd('\')
    })
    if ($normalizedEntries.Count -lt $requiredPaths.Count) {
        return $false
    }
    for ($index = 0; $index -lt $requiredPaths.Count; $index++) {
        if ($normalizedEntries[$index] -ne $requiredPaths[$index].TrimEnd('\')) {
            return $false
        }
    }
    return $true
}

function Send-EnvironmentChangeNotification {
    if (-not ("BluraySubtitleEnvironmentNotifier" -as [type])) {
        Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class BluraySubtitleEnvironmentNotifier
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr SendMessageTimeout(
        IntPtr window,
        uint message,
        UIntPtr messageParameter,
        string text,
        uint flags,
        uint timeout,
        out UIntPtr result);
}
"@
    }
    $notificationResult = [UIntPtr]::Zero
    [void][BluraySubtitleEnvironmentNotifier]::SendMessageTimeout(
        [IntPtr]0xffff,
        0x001A,
        [UIntPtr]::Zero,
        "Environment",
        0x0002,
        5000,
        [ref]$notificationResult
    )
}

function Add-PythonToMachinePath {
    $installation = Get-DetectedPythonInstallation
    if ($null -eq $installation) {
        throw (Get-SetupText `
            "No usable Python installation was detected." `
            "未检测到可用的 Python 安装。")
    }
    $requiredPaths = @($installation.Root, $installation.Scripts)
    $normalizedRequiredPaths = @($requiredPaths | ForEach-Object { $_.TrimEnd('\') })
    $entries = @(Get-MachinePathEntries)
    $retainedEntries = @(
        foreach ($entry in $entries) {
            $normalizedEntry = $entry.Trim().Trim('"').TrimEnd('\')
            if ($normalizedRequiredPaths -notcontains $normalizedEntry) {
                $entry
            }
        }
    )
    $updatedEntries = @($requiredPaths) + @($retainedEntries)
    $currentEntries = @($entries | ForEach-Object {
        $_.Trim().Trim('"').TrimEnd('\')
    })
    $updatedNormalizedEntries = @($updatedEntries | ForEach-Object {
        $_.Trim().Trim('"').TrimEnd('\')
    })
    if (($currentEntries -join ';') -eq ($updatedNormalizedEntries -join ';')) {
        return
    }

    $registryPath = "SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($registryPath, $true)
    if ($null -eq $key) {
        throw (Get-SetupText "Unable to update the system PATH." "无法更新系统 PATH。")
    }
    try {
        $valueKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        $existingValue = $key.GetValue(
            "Path",
            $null,
            [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
        )
        if ($null -ne $existingValue) {
            $valueKind = $key.GetValueKind("Path")
        }
        $key.SetValue("Path", $updatedEntries -join ';', $valueKind)
    }
    finally {
        $key.Dispose()
    }

    Send-EnvironmentChangeNotification
    Write-SetupInfo `
        "Added the selected Python and pip to the beginning of the system PATH." `
        "已将选定的 Python 和 pip 添加到系统 PATH 开头。"
}

function Get-PythonPackageVersion {
    param([Parameter(Mandatory = $true)][string]$Distribution)

    $python = Get-ActivePythonExecutable
    if (-not $python) {
        return ""
    }
    $code = "import importlib.metadata as metadata; print(metadata.version('$Distribution'))"
    try {
        return Invoke-SetupCommand -FilePath $python -Arguments @("-c", $code)
    }
    catch {
        return ""
    }
}

function Install-PythonPackage {
    param(
        [Parameter(Mandatory = $true)][string]$Distribution,
        [switch]$ForceReinstall
    )

    $python = Get-ActivePythonExecutable
    if (-not $python) {
        throw (Get-SetupText `
            "No usable Python installation was detected." `
            "未检测到可用的 Python 安装。")
    }
    $arguments = @(
        "-m", "pip", "install",
        "--disable-pip-version-check",
        "--upgrade", "--only-binary=:all:",
        $Distribution
    )
    if ($ForceReinstall) {
        $arguments += "--force-reinstall"
    }
    if ($script:ProxyAddress -ne "DIRECT") {
        $arguments += @("--proxy", $script:ProxyAddress)
    }
    Invoke-SetupCommand -FilePath $python -Arguments $arguments | Out-Null
}

function Test-PythonPackageImport {
    param([Parameter(Mandatory = $true)][string]$ImportStatement)

    $python = Get-ActivePythonExecutable
    if (-not $python) {
        return $false
    }
    try {
        Invoke-SetupCommand -FilePath $python -Arguments @(
            "-c",
            "$ImportStatement; print('ok')"
        ) | Out-Null
        return $true
    }
    catch {
        return $false
    }
}

function Test-PythonDependencies {
    foreach ($package in $script:PythonPackages) {
        if (-not (Test-PythonPackageImport ([string]$package.Import))) {
            return $false
        }
    }
    return $true
}

function Get-PythonDependenciesVersion {
    param([string[]]$Distributions = $script:PythonPackages.Distribution)

    foreach ($distribution in $Distributions) {
        $installedVersion = Get-PythonPackageVersion $distribution
        if (-not $installedVersion) {
            return ""
        }
        $availableVersion = Get-LatestPythonPackageVersion $distribution
        if ((Compare-SetupVersion $installedVersion $availableVersion) -lt 0) {
            return ""
        }
    }
    return "1.0"
}

function Install-AllPythonDependencies {
    foreach ($package in $script:PythonPackages) {
        $distribution = [string]$package.Distribution
        $importStatement = [string]$package.Import
        $installedVersion = Get-PythonPackageVersion $distribution
        $availableVersion = Get-LatestPythonPackageVersion $distribution
        $forceReinstall = $false
        if (
            $installedVersion -and
            (Compare-SetupVersion $installedVersion $availableVersion) -ge 0
        ) {
            if (Test-PythonPackageImport $importStatement) {
                Write-SetupInfo `
                    "Python package {0} {1} is already satisfied; skipping installation." `
                    "Python 包 {0} {1} 已满足要求，跳过安装。" `
                    -FormatArgs @($distribution, $installedVersion)
                continue
            }
            $forceReinstall = $true
        }
        Write-SetupInfo `
            "Installing or repairing Python package {0} (installed: {1}; target: {2})." `
            "正在安装或修复 Python 包 {0}（已安装：{1}；目标：{2}）。" `
            -FormatArgs @($distribution, $installedVersion, $availableVersion)
        Install-PythonPackage $distribution -ForceReinstall:$forceReinstall
        if (-not (Test-PythonPackageImport $importStatement)) {
            throw (Get-SetupText `
                "Python package $distribution could not be imported after installation." `
                "Python 包 $distribution 安装后无法导入。")
        }
    }
}

function Install-PythonDependenciesWithFallback {
    try {
        Install-AllPythonDependencies
        return
    }
    catch {
        $primaryError = $_.Exception.Message
    }

    if (
        $null -eq $script:LatestPythonRelease -or
        $null -eq $script:SelectedPythonRelease -or
        $script:SelectedPythonRelease.Version -ne $script:LatestPythonRelease.Version
    ) {
        throw (Get-SetupText `
            "Python dependency installation failed on the selected fallback version: $primaryError" `
            "在已选回退版本上安装 Python 依赖失败：$primaryError")
    }

    $fallbackRelease = Get-PreviousPythonRelease $script:LatestPythonRelease.Version
    Write-SetupWarning `
        "Python $($script:LatestPythonRelease.Version) could not install every dependency. Falling back to Python $($fallbackRelease.Version)." `
        "Python $($script:LatestPythonRelease.Version) 无法安装全部依赖，回退到 Python $($fallbackRelease.Version)。"
    Set-PythonFallbackSelection `
        -Release $fallbackRelease `
        -AttemptedVersion $script:LatestPythonRelease.Version

    try {
        if ((Get-InstalledPythonVersion) -ne $fallbackRelease.Version -or -not (Test-PythonRuntime)) {
            Install-PythonRuntime $fallbackRelease.Version
            if (-not (Test-PythonRuntime)) {
                throw (Get-SetupText `
                    "The fallback Python runtime failed verification." `
                    "回退后的 Python 运行环境验证失败。")
            }
        }
        Install-AllPythonDependencies
    }
    catch {
        $fallbackError = $_.Exception.Message
        throw (Get-SetupText `
            "Python dependency installation failed on both versions. Latest: $primaryError; fallback: $fallbackError" `
            "两个 Python 版本的依赖安装均失败。最新版：$primaryError；回退版：$fallbackError")
    }
}

function Get-GitRelease {
    $arch = if ($script:IsArm64) { "arm64" } else { "64-bit" }
    return Get-GitHubLatestReleaseAsset `
        -Repository "git-for-windows/git" `
        -AssetPattern ('^PortableGit-[0-9]+(?:\.[0-9]+){2,3}-' + $arch + '\.7z\.exe$')
}

function Get-DetectedGitPath {
    if (Test-Path -LiteralPath $script:ToolPaths.Git -PathType Leaf) {
        return $script:ToolPaths.Git
    }

    foreach ($registryRoot in @(
        [Microsoft.Win32.Registry]::LocalMachine,
        [Microsoft.Win32.Registry]::CurrentUser
    )) {
        $key = $registryRoot.OpenSubKey("Software\GitForWindows", $false)
        if ($null -eq $key) {
            continue
        }
        try {
            $installPath = [string]$key.GetValue(
                "InstallPath",
                "",
                [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
            )
        }
        finally {
            $key.Dispose()
        }
        if ($installPath) {
            $candidate = Join-Path $installPath "cmd\git.exe"
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                return $candidate
            }
        }
    }
    return ""
}

function Get-GitVersionFromExecutable {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (-not (Test-SetupBinary $Path)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $Path -Arguments @("--version")
    $match = [regex]::Match(
        $output,
        'git version\s+([0-9]+\.[0-9]+\.[0-9]+(?:\.windows\.[0-9]+)?)',
        'IgnoreCase'
    )
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Get-InstalledGitVersion {
    return Get-GitVersionFromExecutable $script:ToolPaths.Git
}

function Install-Git {
    param([string]$Version)

    $release = Get-GitRelease
    if (-not $release.Sha256) {
        throw (Get-SetupText `
            "The Portable Git release does not provide a SHA-256 digest." `
            "Portable Git 发布信息未提供 SHA-256 摘要。")
    }
    $archive = Join-Path $script:TempRoot $release.Name
    Invoke-SetupDownload `
        -Uri $release.Uri `
        -FallbackUri $release.DirectUri `
        -Destination $archive `
        -Sha256 $release.Sha256 | Out-Null

    $detectedPath = Get-DetectedGitPath
    if ($detectedPath -and $detectedPath -ne $script:ToolPaths.Git) {
        Write-SetupInfo `
            "Installing the fixed Git toolchain alongside the existing Git installation." `
            "正在保留现有 Git 的同时安装固定路径 Git 工具链。"
    }
    [IO.Directory]::CreateDirectory($script:ToolPaths.GitRoot) | Out-Null
    Invoke-SetupCommand -FilePath $script:ToolPaths.SevenZip -Arguments @(
        "x",
        "-y",
        "-aoa",
        "-o$($script:ToolPaths.GitRoot)",
        $archive
    ) | Out-Null
}

function Test-Git {
    return [bool](Get-GitVersionFromExecutable $script:ToolPaths.Git)
}

function Test-GitMachinePath {
    if (-not (Test-Git)) {
        return $false
    }
    $gitCommandPath = Join-Path $script:ToolPaths.GitRoot "cmd"
    $normalizedEntries = @(Get-MachinePathEntries | ForEach-Object {
        $_.Trim().Trim('"').TrimEnd('\')
    })
    return $normalizedEntries -contains $gitCommandPath.TrimEnd('\')
}

function Add-GitToMachinePath {
    if (-not (Test-Git)) {
        throw (Get-SetupText `
            "The fixed-path Git installation was not detected." `
            "未检测到固定路径的 Git 安装。")
    }
    $gitCommandPath = Join-Path $script:ToolPaths.GitRoot "cmd"
    $entries = @(Get-MachinePathEntries)
    $normalizedEntries = @($entries | ForEach-Object {
        $_.Trim().Trim('"').TrimEnd('\')
    })
    if ($normalizedEntries -contains $gitCommandPath.TrimEnd('\')) {
        return
    }

    $registryPath = "SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($registryPath, $true)
    if ($null -eq $key) {
        throw (Get-SetupText "Unable to update the system PATH." "无法更新系统 PATH。")
    }
    try {
        $valueKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        $existingValue = $key.GetValue(
            "Path",
            $null,
            [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
        )
        if ($null -ne $existingValue) {
            $valueKind = $key.GetValueKind("Path")
        }
        $key.SetValue("Path", (@($entries) + $gitCommandPath) -join ';', $valueKind)
    }
    finally {
        $key.Dispose()
    }

    Send-EnvironmentChangeNotification
    Write-SetupInfo `
        "Added Git to the system PATH." `
        "已将 Git 添加到系统 PATH。"
}

function Get-StartMenuShortcutDefinitions {
    $programs = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonPrograms)
    $pythonVersion = ConvertTo-ComparableVersion $script:SelectedPythonRelease.Version
    $pythonName = "Python {0}.{1}" -f $pythonVersion.Major, $pythonVersion.Minor
    $pythonMenu = Join-Path $programs $pythonName
    $gitMenu = Join-Path $programs "Git"
    return @(
        [pscustomobject]@{
            Path = Join-Path $pythonMenu "$pythonName (64-bit).lnk"
            TargetPath = $script:ToolPaths.Python
            Arguments = ""
            WorkingDirectory = $script:ToolPaths.PythonRoot
        },
        [pscustomobject]@{
            Path = Join-Path $gitMenu "Git Bash.lnk"
            TargetPath = Join-Path $script:ToolPaths.GitRoot "git-bash.exe"
            Arguments = "--cd-to-home"
            WorkingDirectory = "%HOMEDRIVE%%HOMEPATH%"
        },
        [pscustomobject]@{
            Path = Join-Path $gitMenu "Git CMD.lnk"
            TargetPath = Join-Path $script:ToolPaths.GitRoot "git-cmd.exe"
            Arguments = "--cd-to-home"
            WorkingDirectory = "%HOMEDRIVE%%HOMEPATH%"
        },
        [pscustomobject]@{
            Path = Join-Path $gitMenu "Git GUI.lnk"
            TargetPath = Join-Path $script:ToolPaths.GitRoot "cmd\git-gui.exe"
            Arguments = ""
            WorkingDirectory = "%HOMEDRIVE%%HOMEPATH%"
        }
    )
}

function Test-StartMenuShortcuts {
    $shell = New-Object -ComObject WScript.Shell
    foreach ($definition in @(Get-StartMenuShortcutDefinitions)) {
        if (-not (Test-Path -LiteralPath $definition.Path -PathType Leaf) -or
            -not (Test-Path -LiteralPath $definition.TargetPath -PathType Leaf)) {
            return $false
        }
        try {
            $shortcut = $shell.CreateShortcut($definition.Path)
        }
        catch [Runtime.InteropServices.COMException] {
            return $false
        }
        if ($shortcut.TargetPath -ne $definition.TargetPath -or
            $shortcut.Arguments -cne $definition.Arguments -or
            $shortcut.WorkingDirectory -ne $definition.WorkingDirectory) {
            return $false
        }
    }
    return $true
}

function Install-StartMenuShortcuts {
    $definitions = @(Get-StartMenuShortcutDefinitions)
    foreach ($definition in $definitions) {
        if (-not (Test-Path -LiteralPath $definition.TargetPath -PathType Leaf)) {
            throw ((Get-SetupText `
                "Start menu shortcut target not found: {0}" `
                "开始菜单快捷方式的目标不存在：{0}") -f $definition.TargetPath)
        }
    }
    $shell = New-Object -ComObject WScript.Shell
    foreach ($definition in $definitions) {
        [IO.Directory]::CreateDirectory((Split-Path -Parent $definition.Path)) | Out-Null
        $shortcut = $shell.CreateShortcut($definition.Path)
        $shortcut.TargetPath = $definition.TargetPath
        $shortcut.Arguments = $definition.Arguments
        $shortcut.WorkingDirectory = $definition.WorkingDirectory
        $shortcut.IconLocation = $definition.TargetPath + ",0"
        $shortcut.Save()
    }
    Write-SetupInfo `
        "Created Python and Git Start menu shortcuts for all users." `
        "已为所有用户创建 Python 和 Git 开始菜单快捷方式。"
}

function Invoke-VisualStudioWhere {
    param([string[]]$Arguments)

    $vswhere = Join-Path $script:ToolPaths.VisualStudioInstaller "vswhere.exe"
    if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) {
        return ""
    }
    try {
        return Invoke-SetupCommand -FilePath $vswhere -Arguments (@("-version", $script:VisualStudio.VersionRange) + $Arguments)
    }
    catch {
        return ""
    }
}

function Get-VisualStudioProperty {
    param([Parameter(Mandatory = $true)][string]$Property, [switch]$AllowIncomplete)

    if ($script:DesktopVisualStudio) {
        return [string]$script:DesktopVisualStudio.$Property
    }
    $productArguments = if ($Mode -eq "Build" -and -not $AllowIncomplete) {
        @("-products", "*", "-requires", "Microsoft.Component.MSBuild") + $script:VisualStudioComponents
    }
    else {
        @("-products", "Microsoft.VisualStudio.Product.BuildTools", "-requires", "Microsoft.VisualStudio.Workload.VCTools")
    }
    return Invoke-VisualStudioWhere (@("-latest") + $productArguments + @("-property", $Property))
}

function Install-VisualStudioBuildTools {
    param([string]$Version)

    $clientInstaller = Join-Path $script:ToolPaths.VisualStudioInstaller "setup.exe"
    if ($script:VisualStudio.Year -eq "2022") {
        $instance = Find-DesktopVisualStudio -AllowMissingTools
        if ($instance) {
            $workload = if ($instance.productId -eq "Microsoft.VisualStudio.Product.BuildTools") {
                "Microsoft.VisualStudio.Workload.VCTools"
            }
            else {
                "Microsoft.VisualStudio.Workload.NativeDesktop"
            }
            $path = $instance.installationPath
            Write-SetupInfo "Adding C++ tools to Visual Studio 2022 at $path" "正在为 $path 中的 Visual Studio 2022 补装 C++ 工具"
            Invoke-SetupInstaller -FilePath $clientInstaller -Arguments @(
                "modify", "--quiet", "--norestart", "--installPath", $path,
                "--add", $workload, "--add", $script:VisualStudioComponents[0], "--includeRecommended"
            )
            $script:DesktopVisualStudio = Find-DesktopVisualStudio
            return
        }
    }

    $channelUri = "https://aka.ms/vs/$($script:VisualStudio.Channel)/channel"
    $installationPath = Get-VisualStudioProperty "installationPath" -AllowIncomplete:$script:IsArm64
    $components = @()
    if ($script:IsArm64) {
        $components = @("--add", $script:VisualStudioComponents[0])
    }
    if ($installationPath) {
        Write-SetupInfo "Updating the existing Visual Studio Build Tools instance: $installationPath" "正在升级现有 Visual Studio 编译工具实例：$installationPath"
        $operation = if ($script:IsArm64 -and -not (Test-VisualStudioBuildTools $installationPath)) { "modify" } else { "update" }
        $arguments = @(
            $operation,
            "--quiet",
            "--norestart",
            "--installPath", $installationPath,
            "--channelUri", $channelUri
        )
        if ($operation -eq "modify") {
            $arguments += $components + "--includeRecommended"
        }
        Invoke-SetupInstaller -FilePath $clientInstaller -Arguments $arguments
        return
    }

    $release = Get-LatestVisualStudioRelease
    $installer = Join-Path $script:TempRoot $release.Name
    Invoke-SetupDownload -Uri $release.Uri -Destination $installer | Out-Null
    Assert-ValidAuthenticodeSignature $installer
    Invoke-SetupInstaller -FilePath $installer -Arguments (@(
        "--quiet",
        "--wait",
        "--norestart",
        "--nocache",
        "--channelUri", $channelUri,
        "--channelId", $script:VisualStudio.ChannelId,
        "--installPath", $script:VisualStudio.InstallPath,
        "--add", "Microsoft.VisualStudio.Workload.VCTools",
        "--includeRecommended"
    ) + $components)
}

function Test-VisualStudioBuildTools {
    param([string]$InstallationPath = (Get-VisualStudioProperty "installationPath"))

    if (-not $InstallationPath) {
        return $false
    }
    $msbuild = Join-Path $InstallationPath "MSBuild\Current\Bin\MSBuild.exe"
    $vcvars = Join-Path $InstallationPath "VC\Auxiliary\Build\vcvarsall.bat"
    if (-not (Test-Path -LiteralPath $msbuild -PathType Leaf) -or
        -not (Test-Path -LiteralPath $vcvars -PathType Leaf)) {
        return $false
    }
    $compilerDirectories = @(
        Get-ChildItem -LiteralPath (Join-Path $InstallationPath "VC\Tools\MSVC") -Directory -ErrorAction SilentlyContinue
    )
    $hostDirectory = if ($script:IsArm64) { "HostARM64" } else { "Hostx64" }
    $targetDirectory = if ($script:VisualStudioTarget -eq "arm64") { "arm64" } else { "x64" }
    $compiler = foreach ($directory in $compilerDirectories) {
        if (Test-Path -LiteralPath (Join-Path $directory.FullName "bin\$hostDirectory\$targetDirectory\cl.exe") -PathType Leaf) {
            $directory.FullName
            break
        }
    }
    $windowsSdkHeaders = Get-ChildItem -LiteralPath "C:\Program Files (x86)\Windows Kits\10\Include" `
        -Filter "Windows.h" -File -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match '\\um\\Windows\.h$' } |
        Select-Object -First 1
    return $null -ne $compiler -and $null -ne $windowsSdkHeaders
}

function Find-DesktopVisualStudio {
    param([switch]$AllowMissingTools)

    $products = @("Microsoft.VisualStudio.Product.Enterprise")
    if ($script:VisualStudio.Year -eq "2022") {
        $products += @("Microsoft.VisualStudio.Product.Professional", "Microsoft.VisualStudio.Product.Community",
            "Microsoft.VisualStudio.Product.BuildTools")
    }
    $arguments = @("-products") + $products + @("-sort", "-format", "json", "-utf8")
    if ($script:VisualStudio.Year -eq "2026") {
        $arguments += @("-requires", "Microsoft.Component.MSBuild") + $script:VisualStudioComponents
    }
    $installations = Invoke-VisualStudioWhere $arguments
    if (-not $installations) {
        return $null
    }
    foreach ($instance in ($installations | ConvertFrom-Json)) {
        if ($instance.installationVersion -and $instance.installationPath -and
            ($AllowMissingTools -or (Test-VisualStudioBuildTools $instance.installationPath))) {
            return $instance
        }
    }
}

function Get-CMakeRelease {
    $arch = if ($script:IsArm64) { "arm64" } else { "x86_64" }
    return Get-GitHubLatestReleaseAsset `
        -Repository "Kitware/CMake" `
        -AssetPattern ('^cmake-[0-9]+\.[0-9]+\.[0-9]+-windows-' + $arch + '\.msi$')
}

function Get-InstalledCMakeVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.CMake)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.CMake -Arguments @("--version")
    $match = [regex]::Match($output, 'cmake version\s+([0-9]+\.[0-9]+\.[0-9]+)', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Install-CMake {
    param([string]$Version)

    $release = Get-CMakeRelease
    $installer = Join-Path $script:TempRoot $release.Name
    Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $installer -Sha256 $release.Sha256 | Out-Null
    Assert-ValidAuthenticodeSignature $installer
    $windowsDirectory = [Environment]::GetFolderPath([Environment+SpecialFolder]::Windows)
    $msiexec = Join-Path $windowsDirectory "System32\msiexec.exe"
    Invoke-SetupInstaller -FilePath $msiexec -Arguments @(
        "/i", $installer,
        "/qn",
        "/norestart"
    )
}

function Test-CMake {
    if (-not (Get-InstalledCMakeVersion)) {
        return $false
    }
    if ($Mode -eq "Build") {
        $help = Invoke-SetupCommand -FilePath $script:ToolPaths.CMake -Arguments @("--help")
        return $help.Contains("Visual Studio 18 2026")
    }
    return $true
}

function Get-NinjaRelease {
    $asset = if ($script:IsArm64) { '^ninja-winarm64\.zip$' } else { '^ninja-win\.zip$' }
    return Get-GitHubLatestReleaseAsset `
        -Repository "ninja-build/ninja" `
        -AssetPattern $asset
}

function Get-InstalledNinjaVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.Ninja)) {
        return ""
    }
    return Invoke-SetupCommand -FilePath $script:ToolPaths.Ninja -Arguments @("--version")
}

function Install-Ninja {
    param([string]$Version)

    $release = Get-NinjaRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "ninja-extracted"
    Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $archive -Sha256 $release.Sha256 | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $source = Join-Path $extracted "ninja.exe"
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw (Get-SetupText "ninja.exe is missing from the release archive." "发布压缩包中缺少 ninja.exe。")
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.Ninja)) | Out-Null
    Copy-Item -LiteralPath $source -Destination $script:ToolPaths.Ninja -Force
}

function Test-Ninja {
    return [bool](Get-InstalledNinjaVersion)
}

function Get-InstalledNasmVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.Nasm)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.Nasm -Arguments @("-v")
    $match = [regex]::Match($output, 'NASM version\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Install-Nasm {
    param([string]$Version)

    $release = Get-LatestNasmRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "nasm-extracted"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $nasmExecutable = Get-ChildItem -LiteralPath $extracted -Filter "nasm.exe" -File -Recurse |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.DirectoryName "ndisasm.exe") -PathType Leaf } |
        Select-Object -First 1
    if ($null -eq $nasmExecutable) {
        throw (Get-SetupText "NASM executables are missing from the release archive." "NASM 发布压缩包中缺少可执行文件。")
    }
    $sourceDirectory = $nasmExecutable.Directory
    $destinationDirectory = [IO.Path]::GetDirectoryName($script:ToolPaths.Nasm)
    [IO.Directory]::CreateDirectory($destinationDirectory) | Out-Null
    foreach ($name in @("nasm.exe", "ndisasm.exe")) {
        $source = Join-Path $sourceDirectory.FullName $name
        if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
            throw (Get-SetupText "NASM release file is missing: $name" "NASM 发布文件缺失：$name")
        }
        Copy-Item -LiteralPath $source -Destination (Join-Path $destinationDirectory $name) -Force
    }
}

function Test-Nasm {
    return [bool](Get-InstalledNasmVersion)
}

function Get-InstalledMsys2Version {
    $pacman = Join-Path $script:ToolPaths.Msys2Root "usr\bin\pacman.exe"
    if (-not (Test-Path -LiteralPath $script:ToolPaths.Msys2Bash -PathType Leaf) -or
        -not (Test-Path -LiteralPath $pacman -PathType Leaf)) {
        return ""
    }
    $package = Invoke-Msys2Pacman -Arguments @("-Q", "msys2-runtime")
    $fields = $package -split '\s+', 2
    if ($fields.Count -eq 2) {
        return $fields[1]
    }
    return ""
}

function Install-Msys2 {
    $pacman = Join-Path $script:ToolPaths.Msys2Root "usr\bin\pacman.exe"
    $reuseExistingCore =
        (Test-Path -LiteralPath $script:ToolPaths.Msys2Bash -PathType Leaf) -and
        (Test-Path -LiteralPath $pacman -PathType Leaf)
    if ($reuseExistingCore) {
        Write-SetupInfo `
            "Existing MSYS2 core files detected; reusing the installation for a full system upgrade." `
            "检测到现有 MSYS2 核心文件；将复用现有安装并执行完整系统升级。"
    }
    else {
        $release = Get-GitHubLatestReleaseAsset `
            -Repository "msys2/msys2-installer" `
            -AssetPattern '^msys2-base-x86_64-latest\.sfx\.exe$'
        $installer = Join-Path $script:TempRoot $release.Name
        Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $installer -Sha256 $release.Sha256 | Out-Null
        if (-not $release.Sha256) {
            $checksumPath = "$installer.sha256"
            try {
                Invoke-SetupDownload `
                    -Uri ([Uri]($release.DirectUri.AbsoluteUri + ".sha256")) `
                    -Destination $checksumPath | Out-Null
                $checksumText = [IO.File]::ReadAllText($checksumPath)
                $checksumMatch = [regex]::Match($checksumText, '\b([0-9a-fA-F]{64})\b')
                if (-not $checksumMatch.Success) {
                    throw "MSYS2 checksum file is invalid."
                }
                $actualHash = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash
                if ($actualHash -ne $checksumMatch.Groups[1].Value) {
                    throw (Get-SetupText "MSYS2 SHA-256 verification failed." "MSYS2 SHA-256 校验失败。")
                }
            }
            catch {
                throw (Get-SetupText `
                    "Unable to verify the official MSYS2 SHA-256 checksum: $($_.Exception.Message)" `
                    "无法验证 MSYS2 官方 SHA-256：$($_.Exception.Message)")
            }
        }

        $installParent = Split-Path -Parent $script:ToolPaths.Msys2Root
        Invoke-SetupInstaller -FilePath $installer -Arguments @("-y", "-o$installParent") -AcceptedExitCodes @(0)
        if (-not (Test-Path -LiteralPath $script:ToolPaths.Msys2Bash -PathType Leaf) -or
            -not (Test-Path -LiteralPath $pacman -PathType Leaf)) {
            throw (Get-SetupText `
                "MSYS2 extraction did not create a valid $($script:ToolPaths.Msys2Root)." `
                "MSYS2 解压后未创建有效的 $($script:ToolPaths.Msys2Root)。")
        }
    }

    Write-SetupInfo `
        "Running MSYS2 first-start initialization." `
        "正在执行 MSYS2 首次启动初始化。"
    Invoke-SetupCommand -FilePath $script:ToolPaths.Msys2Bash -Arguments @("-lc", "true") | Out-Null
    Write-SetupInfo `
        "MSYS2 first-start initialization completed." `
        "MSYS2 首次启动初始化完成。"
    $certificateBundle = Join-Path $script:ToolPaths.Msys2Root "usr\ssl\certs\ca-bundle.crt"
    if (-not (Test-Path -LiteralPath $certificateBundle -PathType Leaf) -or
        (Get-Item -LiteralPath $certificateBundle).Length -eq 0) {
        Write-SetupInfo `
            "Repairing the MSYS2 CA certificate bundle." `
            "正在修复 MSYS2 CA 证书包。"
        Invoke-SetupCommand `
            -FilePath $script:ToolPaths.Msys2Bash `
            -Arguments @("-lc", "/usr/bin/update-ca-trust && test -s /usr/ssl/certs/ca-bundle.crt") | Out-Null
    }
    Write-SetupInfo `
        "Upgrading MSYS2 and all installed packages." `
        "正在升级 MSYS2 及所有已安装的软件包。"
    Invoke-Msys2Pacman -Arguments @("--noconfirm", "-Syu") | Out-Null
    # A core upgrade exits pacman before other packages; restart it to complete the full upgrade.
    Write-SetupInfo `
        "Completing the MSYS2 system upgrade with a new pacman process." `
        "正在启动新的 pacman 进程以完成 MSYS2 系统升级。"
    Invoke-Msys2Pacman -Arguments @("--noconfirm", "-Syu") | Out-Null
}
function Test-Msys2 {
    if (-not (Test-Path -LiteralPath $script:ToolPaths.Msys2Bash -PathType Leaf)) {
        return $false
    }
    $pacman = Join-Path $script:ToolPaths.Msys2Root "usr\bin\pacman.exe"
    if (-not (Test-Path -LiteralPath $pacman -PathType Leaf)) {
        return $false
    }
    try {
        Invoke-SetupCommand `
            -FilePath $script:ToolPaths.Msys2Bash `
            -Arguments @("-lc", "test -s /usr/ssl/certs/ca-bundle.crt") | Out-Null
        return $true
    }
    catch {
        return $false
    }
}

function Get-Msys2PacmanConfigArguments {
    if ($script:ProxyAddress -eq "DIRECT") {
        return @()
    }

    $sourceConfig = Join-Path $script:ToolPaths.Msys2Root "etc\pacman.conf"
    $temporaryConfig = Join-Path $script:TempRoot "pacman-proxy.conf"
    if (-not (Test-Path -LiteralPath $temporaryConfig -PathType Leaf)) {
        $configText = [IO.File]::ReadAllText($sourceConfig)
        $proxyCommand = "XferCommand = /usr/bin/curl --location --continue-at - --fail --output %o --url %u --proxy '$($script:ProxyAddress)' --proxy-anyauth --proxy-user :"
        $configText = $configText.Replace("[options]", "[options]`n$proxyCommand")
        [IO.File]::WriteAllText($temporaryConfig, $configText, (New-Object Text.UTF8Encoding($false)))
    }

    $cygpath = Join-Path $script:ToolPaths.Msys2Root "usr\bin\cygpath.exe"
    $unixConfig = Invoke-SetupCommand -FilePath $cygpath -Arguments @("-u", $temporaryConfig)
    return @("--config", $unixConfig)
}

function Invoke-Msys2Pacman {
    param(
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [int[]]$AcceptedExitCodes = @(0)
    )

    $pacman = Join-Path $script:ToolPaths.Msys2Root "usr\bin\pacman.exe"
    $effectiveArguments = @(Get-Msys2PacmanConfigArguments) + $Arguments
    $previousPath = $env:PATH
    try {
        # Package hooks need MSYS2 tools in the pacman process's inherited PATH.
        $msysBin = Join-Path $script:ToolPaths.Msys2Root "usr\bin"
        $env:PATH = "$msysBin;$previousPath"
        return Invoke-SetupCommand `
            -FilePath $pacman `
            -Arguments $effectiveArguments `
            -AcceptedExitCodes $AcceptedExitCodes
    }
    finally {
        $env:PATH = $previousPath
    }
}

function Get-Msys2PackagesVersion {
    if (-not (Test-Msys2)) {
        return ""
    }
    try {
        $individualPackages = $script:Msys2Packages +
            @($script:MingwPackages | ForEach-Object { "$script:MingwPackagePrefix$_" })
        $compiler = if ($script:IsArm64) { "clang.exe" } else { "gcc.exe" }
        Invoke-Msys2Pacman -Arguments (@("-Q") + $individualPackages) | Out-Null
        if (-not (Test-SetupBinary (Join-Path $script:ToolPaths.Msys2Root "$script:MsysPrefix\bin\$compiler"))) {
            return ""
        }
        return "1.0"
    }
    catch {
        return ""
    }
}

function Install-Msys2Packages {
    param([string]$Version)

    Write-SetupInfo `
        "Installing or upgrading required MSYS2 build packages." `
        "正在安装或升级所需的 MSYS2 编译依赖包。"
    if ($CompatibilityWorkDirectory -and $script:ToolPaths.Msys2Root -ne (Join-Path $script:TempRoot "msys64")) {
        throw (Get-SetupText "Win7 requires a private MSYS2 directory." "Win7 需要独立的 MSYS2 目录。")
    }
    $toolchain = @(
        if ($script:IsArm64) {
            "clang", "llvm-tools", "lld", "compiler-rt", "gcc-compat"
        }
        else {
            "toolchain"
        }
    )
    $packages = @($toolchain + $script:MingwPackages | ForEach-Object { "$script:MingwPackagePrefix$_" })
    Invoke-Msys2Pacman -Arguments (@("--noconfirm", "--needed", "-S") + $script:Msys2Packages + $packages) | Out-Null
    if ($CompatibilityWorkDirectory) {
        $archives = foreach ($entry in $script:Win7MingwPackages.GetEnumerator()) {
            $name = "$script:MingwPackagePrefix$($entry.Key)-any.pkg.tar.zst"
            $archive = Join-Path $script:TempRoot $name
            Invoke-SetupDownload -Uri ([Uri]"https://repo.msys2.org/mingw/ucrt64/$name") `
                -Destination $archive -Sha256 $entry.Value | Out-Null
            ConvertTo-Msys2Path $archive
        }
        Invoke-Msys2Pacman -Arguments (@("--noconfirm", "--needed", "-U") + $archives) | Out-Null
    }
}

function Test-Msys2Packages {
    return (Get-Msys2PackagesVersion) -eq "1.0"
}

function Initialize-Msys2X64Compatibility {
    if ($script:PreparedMsys2Compatibility) {
        return
    }
    Initialize-SetupBuildToolchain "msys2"
    $packages = @("toolchain") + $script:MingwPackages
    $packages = @($packages | ForEach-Object { "mingw-w64-ucrt-x86_64-$_" })
    Invoke-Msys2Pacman -Arguments (@("--noconfirm", "--needed", "-S") + $packages) | Out-Null
    $script:PreparedMsys2Compatibility = $true
}

function Install-WindowsMpv {
    if ($Mode -eq "Desktop" -and (Test-Path -LiteralPath $script:ToolPaths.Mpv -PathType Leaf)) {
        # Upgrade the old default installation without replacing a user's external player.
        $directory = Split-Path -Parent $script:ToolPaths.Mpv
        if (-not (Test-Path -LiteralPath (Join-Path $directory "mpv-defaults\mpv.conf") -PathType Leaf)) {
            $defaults = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
                "-B", (Join-Path $script:SetupDirectory "tools\windows_tool_paths.py"),
                (Join-Path $script:SetupDirectory "src\core\settings.py"), "MPV_PATH"
            ) | ConvertFrom-Json
            if ($script:ToolPaths.Mpv -ne $defaults.MPV_PATH) {
                Write-SetupInfo "Keeping the configured external player." "保留已配置的外部播放器。"
                return
            }
        }
    }
    Write-SetupInfo "Preparing mpv and uosc" "正在准备 mpv 和 uosc"
    $mpv = Get-GitHubLatestTaggedSource "mpv-player/mpv" '^v(?<version>\d+(?:\.\d+)+)$' "mpv"
    $uosc = Get-GitHubLatestTaggedSource "tomasklaen/uosc" '^(?<version>\d+(?:\.\d+)+)$' "uosc"
    $builder = Join-Path $script:SetupDirectory "tools\build_windows_mpv.py"
    $work = Join-Path $script:TempRoot "mpv-player"
    $stage = Join-Path $work "stage"
    [IO.Directory]::CreateDirectory($work) | Out-Null
    $uoscStage = Join-Path $work "controls"
    $cacheRoot = if ($Mode -eq "Desktop") { $script:NativeToolCacheRoot } else { $script:BuildCacheRoot }
    $mpvStatus = $uoscStatus = "miss"
    if ($cacheRoot) {
        $recipes = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
            "-B", "-X", "utf8", $builder, "recipes"
        ) | ConvertFrom-Json
        $mpvArchive = Join-Path $cacheRoot "mpv.zip"
        $uoscArchive = Join-Path $cacheRoot "uosc.zip"
        $ffmpegVersion = Get-InstalledFfmpegVersion
        $mpvKey = Get-BuildFingerprint @(
            $script:Architecture, $mpv.Tag, $ffmpegVersion, $VapourSynthRuntime, $recipes.mpv
        )
        $uoscKey = Get-BuildFingerprint @($script:Architecture, $uosc.Tag, $recipes.uosc)
        $mpvStatus = Invoke-BuildArtifactCache "restore" $mpvArchive $mpvKey $stage
        $uoscStatus = Invoke-BuildArtifactCache "restore" $uoscArchive $uoscKey $uoscStage
        if ($mpvStatus -ne "hit" -and (Test-Path -LiteralPath $mpvArchive -PathType Leaf)) {
            $migration = @(
                "-B", "-X", "utf8", $builder, "migrate", "--cache", $cacheRoot, "--work", $work,
                "--sdk", $script:FfmpegSdk, "--vs", $script:ToolPaths.VapourSynthRoot, "--libass", $script:ToolPaths.Libass,
                "--mpv-version", $mpv.Version, "--ffmpeg-version=$ffmpegVersion", "--uosc-version", $uosc.Version,
                "--mpv-key", $mpvKey
            )
            if ($uoscStatus -ne "hit") { $migration += @("--uosc-key", $uoscKey) }
            $migrated = (Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments $migration | ConvertFrom-Json).migrated
            if ($migrated -contains "mpv") {
                $mpvStatus = Invoke-BuildArtifactCache "restore" $mpvArchive $mpvKey $stage
            }
            if ($migrated -contains "uosc") {
                $uoscStatus = Invoke-BuildArtifactCache "restore" $uoscArchive $uoscKey $uoscStage
            }
            if ($migrated.Count) {
                $items = $migrated -join ", "
                Write-SetupInfo "Migrated the combined mpv cache ($items)." "已迁移旧版 mpv 合并缓存（$items）。"
            }
        }
        if ($mpvStatus -eq "hit") {
            Write-SetupInfo "Restored mpv $($mpv.Version) from the build cache." "已从构建缓存恢复 mpv $($mpv.Version)。"
        }
        if ($uoscStatus -eq "hit") {
            Write-SetupInfo "Restored uosc $($uosc.Version) from the build cache." "已从构建缓存恢复 uosc $($uosc.Version)。"
        }
    }
    if ($mpvStatus -ne "hit") {
        Initialize-SetupBuildToolchain "msys2"
        $packages = @("meson", "ninja", "libbluray", "libass", "libplacebo", "luajit", "lcms2",
                      "vulkan-headers", "vulkan-loader", "shaderc", "spirv-cross", "zlib")
        Invoke-Msys2Pacman -Arguments (@("--noconfirm", "--needed", "-S") + @(
            $packages | ForEach-Object { "$script:MingwPackagePrefix$_" }
        )) | Out-Null
        $zip = Join-Path $work $mpv.Name
        Invoke-SetupDownload -Uri $mpv.Uri -Destination $zip | Out-Null
        Expand-SetupZip -Archive $zip -Destination $work
        Invoke-SetupBuildCommand -DisplayName "mpv" -FilePath $script:ToolPaths.Python -Arguments @(
            "-B", "-X", "utf8", $builder, "build", "--source", (Join-Path $work "mpv-$($mpv.Version)"),
            "--sdk", $script:FfmpegSdk, "--vs", $script:ToolPaths.VapourSynthRoot,
            "--msys", (Join-Path $script:ToolPaths.Msys2Root $script:MsysPrefix),
            "--work", $work, "--stage", $stage, "--jobs", [string]$script:BuildJobs
        )
        if ($cacheRoot) { Invoke-BuildArtifactCache "save" $mpvArchive $mpvKey $stage | Out-Null }
    }
    if ($uoscStatus -ne "hit") {
        $zip = Join-Path $work $uosc.Name
        Invoke-SetupDownload -Uri $uosc.Uri -Destination $zip | Out-Null
        Expand-SetupZip -Archive $zip -Destination $work
        Invoke-SetupBuildCommand -DisplayName "uosc" -FilePath $script:ToolPaths.Python -Arguments @(
            "-B", "-X", "utf8", $builder, "build-uosc", "--source", (Join-Path $work "uosc-$($uosc.Version)"),
            "--work", $work, "--stage", $uoscStage
        )
        if ($cacheRoot) { Invoke-BuildArtifactCache "save" $uoscArchive $uoscKey $uoscStage | Out-Null }
    }

    # Always generate the controls for the current checkout and installed VapourSynth plugins.
    $assemble = @(
        "-B", "-X", "utf8", $builder, "assemble", "--stage", $stage, "--uosc", $uoscStage,
        "--plugins", $script:ToolPaths.VapourSynthPlugins
    )
    if ($cacheRoot) { $assemble += @("--cache", $cacheRoot) }
    Write-SetupInfo "Staging mpv scripts, menus and shaders." "正在组装 mpv 脚本、菜单和着色器。"
    Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments $assemble | Out-Null
    if ($Mode -eq "Desktop") {
        Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
            "-B", "-X", "utf8", $builder, "install", "--stage", $stage, "--sdk", $script:FfmpegSdk,
            "--vs", $script:ToolPaths.VapourSynthRoot, "--libass", $script:ToolPaths.Libass,
            "--ffmpeg", $script:ToolPaths.Ffmpeg, "--player", $script:ToolPaths.Mpv,
            "--plugins", $script:ToolPaths.VapourSynthPlugins
        ) | Out-Null
        Update-ManifestComponent "mpv" $mpv.Version "installed" -Architecture $script:Architecture
        Write-SetupInfo "Verified mpv $($mpv.Version) and uosc $($uosc.Version)." "已验证 mpv $($mpv.Version) 和 uosc $($uosc.Version)。"
    }
    else {
        $output = Join-Path $script:MediaBuildRoot "mpv-$script:InstallerArchitecture"
        [IO.Directory]::CreateDirectory($output) | Out-Null
        Get-ChildItem -LiteralPath $stage | Copy-Item -Destination $output -Recurse -Force
    }
}

function Get-FfmpegRelease {
    return Get-GitHubLatestTaggedSource `
        -Repository "FFmpeg/FFmpeg" `
        -TagPattern '^n(?<version>[0-9]+(?:\.[0-9]+){1,3})$' `
        -ArchiveBaseName "ffmpeg"
}

function Get-FfmpegExecutableInfo {
    param([string]$Path, [string]$Program)

    if (-not (Test-SetupBinary $Path)) {
        return $null
    }
    try {
        $output = Invoke-SetupCommand -FilePath $Path -Arguments @("-version")
    }
    catch {
        return $null
    }
    $match = [regex]::Match($output, "^$Program version\s+([0-9]+(?:\.[0-9]+){1,3})", "IgnoreCase")
    if ($match.Success) {
        return [pscustomobject]@{
            Program = $Program
            Version = $match.Groups[1].Value
            Configuration = [regex]::Match($output, '(?m)^[ \t]*configuration: ([^\r\n]*)').Groups[1].Value.Trim()
        }
    }
    return $null
}

function Get-InstalledFfmpegVersion {
    if (Test-Path -LiteralPath $script:ToolPaths.Ffprobe -PathType Leaf) {
        $info = Get-FfmpegExecutableInfo $script:ToolPaths.Ffmpeg "ffmpeg"
        if ($null -ne $info) {
            return $info.Version
        }
    }
    return ""
}

function Test-Ffmpeg {
    param(
        [string]$Ffmpeg = $script:ToolPaths.Ffmpeg,
        [string]$Ffprobe = $script:ToolPaths.Ffprobe,
        [string]$ExpectedVersion
    )

    $encoder = Get-FfmpegExecutableInfo $Ffmpeg "ffmpeg"
    $probe = Get-FfmpegExecutableInfo $Ffprobe "ffprobe"
    if ($null -eq $encoder -or $null -eq $probe -or
        (Compare-SetupVersion $encoder.Version $probe.Version) -ne 0 -or
        ($ExpectedVersion -and (Compare-SetupVersion $encoder.Version $ExpectedVersion) -ne 0)) {
        return $false
    }
    if ($script:FfmpegHardwareBackends.Count -gt 0) {
        $capabilities = Join-Path (Split-Path -Parent $Ffmpeg) "bluraysub-gpu-capabilities.exe"
        if (-not (Test-SetupBinary $capabilities)) { return $false }
        try {
            if ((Invoke-SetupCommand -FilePath $capabilities -Arguments @("--version")) -ne "2") { return $false }
        }
        catch {
            return $false
        }
        $encoders = Invoke-SetupCommand -FilePath $Ffmpeg -Arguments @("-hide_banner", "-encoders")
        if ($encoders -notmatch '(?m)^\s*V\S*\s+ffv1_vulkan\s') { return $false }
        foreach ($backend in $script:FfmpegHardwareBackends) {
            foreach ($codec in @("h264", "hevc", "av1")) {
                if ($encoders -notmatch "(?m)^\s*V\S*\s+${codec}_${backend}\s") { return $false }
            }
        }
    }
    if ($script:SharedFfmpeg -and $Ffmpeg -eq $script:ToolPaths.Ffmpeg) {
        $sdkRecord = Join-Path $script:FfmpegSdk "bin\ffmpeg-licenses.txt"
        if (-not (Test-Path -LiteralPath (Join-Path $script:FfmpegSdk "lib\pkgconfig\libavcodec.pc")) -or
            -not (Test-Path -LiteralPath $sdkRecord) -or
            (Get-Content -LiteralPath $sdkRecord -Encoding UTF8 -TotalCount 1) -cne "FFmpeg $($encoder.Version)") {
            return $false
        }
    }
    if ($Mode -ne "Build") {
        return $true
    }

    $configuration = $script:FfmpegConfigureOptions -join ' '
    # Newer builds also record the build host's native pkgconf path before the profile.
    $pkgconfOption = "^--pkg-config='[^']+/$script:MsysPrefix/bin/pkgconf\.exe' "
    foreach ($info in @($encoder, $probe)) {
        if (($info.Configuration -creplace $pkgconfOption, '') -cne $configuration) {
            Write-SetupInfo `
                "$($info.Program) build profile mismatch. Expected: $configuration. Reported: $($info.Configuration)" `
                "$($info.Program) 的构建参数与打包配置不符。预期：$configuration。实际：$($info.Configuration)"
            return $false
        }
    }
    $notices = Join-Path (Split-Path -Parent $Ffmpeg) "ffmpeg-licenses.txt"
    return (Test-Path -LiteralPath $notices -PathType Leaf) -and
        (Get-Content -LiteralPath $notices -Encoding UTF8 -TotalCount 1) -ceq "FFmpeg $($encoder.Version)"
}

function Install-Ffmpeg {
    param([string]$Version)

    $packagePrefix = $script:MingwPackagePrefix
    $libraries = @("dav1d", "opus", "bzip2", "libiconv", "xz", "zlib") + $script:FfmpegHardwarePackages
    $packages = @($libraries | ForEach-Object { "$packagePrefix$_" })
    Invoke-Msys2Pacman -Arguments (@("--noconfirm", "--needed", "-S") + $packages) | Out-Null

    $release = Get-FfmpegRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $buildRoot = Join-Path $script:TempRoot "ff"
    $sourceRoot = Join-Path $buildRoot "src"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $buildRoot
    Rename-Item -LiteralPath (Join-Path $buildRoot "FFmpeg-$($release.Tag)") -NewName "src"
    # FFmpeg checks FF_VERSION before accepting a revision from an enclosing Git checkout.
    [IO.File]::WriteAllText((Join-Path $sourceRoot "FF_VERSION"), "$Version`n", $script:Utf8Encoding)

    if ($script:IsArm64) {
        # The native ARM64 NVIDIA driver uses nvEncodeAPIa64.dll.
        $mingwRoot = Join-Path $script:ToolPaths.Msys2Root $script:MsysPrefix
        $headers = Join-Path $buildRoot "arm64-ffnvcodec"
        $include = Join-Path $headers "include"
        $pkgconfig = Join-Path $headers "lib\pkgconfig"
        New-Item -ItemType Directory -Path $include, $pkgconfig -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $mingwRoot "include\ffnvcodec") -Destination $include -Recurse
        $loader = Join-Path $include "ffnvcodec\dynlink_loader.h"
        $loaderText = [IO.File]::ReadAllText($loader)
        $loaderText = $loaderText.Replace('"nvEncodeAPI64.dll"', '"nvEncodeAPIa64.dll"').Replace('"nvEncodeAPI.dll"', '"nvEncodeAPIa64.dll"')
        if (-not $loaderText.Contains('"nvEncodeAPIa64.dll"')) {
            throw (Get-SetupText "The NVENC headers do not define an expected Windows driver name." "NVENC 头文件未定义预期的 Windows 驱动名称。")
        }
        [IO.File]::WriteAllText($loader, $loaderText, $script:Utf8Encoding)
        $metadata = [IO.File]::ReadAllText((Join-Path $mingwRoot "lib\pkgconfig\ffnvcodec.pc"))
        $metadata = $metadata -creplace '(?m)^prefix=[^\r\n]*', 'prefix=${pcfiledir}/../..'
        [IO.File]::WriteAllText((Join-Path $pkgconfig "ffnvcodec.pc"), $metadata, $script:Utf8Encoding)
    }

    $buildScriptContent = @'
set -eu
cd "$1"
jobs=$2
probe_source=$3
probe_profile=$4
shift 4
export TMPDIR=.
if [ -d arm64-ffnvcodec ]; then
    export PKG_CONFIG_PATH="$(cygpath -m "$PWD/arm64-ffnvcodec/lib/pkgconfig")"
fi
# FFmpeg 9.1 predates the removal of this beta macro in Vulkan-Headers 1.4.370.
sed -i 's/{ VK_KHR_PORTABILITY_SUBSET_EXTENSION_NAME,/{ "VK_KHR_portability_subset",/' src/libavutil/hwcontext_vulkan.c
/usr/bin/dash.exe src/configure --pkg-config="$PKG_CONFIG" "$@" || {
    if [ -f ffbuild/config.log ]; then tail -n 80 ffbuild/config.log; fi
    exit 1
}
make -j"$jobs" SHELL=/usr/bin/dash.exe ffmpeg.exe ffprobe.exe
case " $* " in
    *" --enable-shared "*)
        make -j"$jobs" SHELL=/usr/bin/dash.exe install-libs install-headers DESTDIR=out
        cp out/usr/local/bin/*.dll .
        ;;
esac
case "$probe_profile" in
    arm64)
        clang++ -std=c++17 -O2 -static -DBLURAY_GPU_NVENC $("$PKG_CONFIG" --cflags ffnvcodec) \
            "$probe_source" -o bluraysub-gpu-capabilities.exe -ld3d11 -ldxgi
        ;;
    x64)
        g++ -std=c++17 -O2 -static -DBLURAY_GPU_NVENC -DBLURAY_GPU_QSV -DBLURAY_GPU_AMF -DBLURAY_GPU_MF \
            "$probe_source" -o bluraysub-gpu-capabilities.exe $("$PKG_CONFIG" --static --cflags --libs ffnvcodec vpl) \
            -ld3d11 -ldxgi -lmfuuid -lole32 -lstrmiids
        ;;
esac
'@
    $buildScript = Write-SetupTempScript -Name "build-ffmpeg.sh" -Content $buildScriptContent
    $probeProfile = if ($script:IsArm64) { "arm64" } elseif ($script:FfmpegHardwareBackends.Count -gt 0) { "x64" } else { "none" }
    $probeSource = Join-Path $script:SetupDirectory "tools\gpu_encode_capabilities.cpp"
    Invoke-SetupBuildCommand `
        -DisplayName "official FFmpeg and FFprobe source build" `
        -FilePath (Join-Path $script:ToolPaths.Msys2Root "usr\bin\dash.exe") `
        -Arguments (@(
            (ConvertTo-Msys2Path $buildScript),
            (ConvertTo-Msys2Path $buildRoot),
            [string]$script:BuildJobs,
            (ConvertTo-Msys2Path $probeSource),
            $probeProfile
        ) + $script:FfmpegConfigureOptions)

    $installedPackages = Invoke-Msys2Pacman -Arguments (@("-Q") + $packages)
    $notices = @(
        "FFmpeg $Version"
        "Source: $($release.Uri.AbsoluteUri)"
        "Configuration: $($script:FfmpegConfigureOptions -join ' ')"
        foreach ($file in @("LICENSE.md", "COPYING.GPLv3", "COPYING.LGPLv3")) {
            ""
            "FFmpeg $file"
            [IO.File]::ReadAllText((Join-Path $sourceRoot $file))
        }
        foreach ($line in $installedPackages -split '\r?\n') {
            $package, $packageVersion = $line -split ' ', 2
            $library = $package.Substring($packagePrefix.Length)
            ""
            "$package $packageVersion"
            "Source: https://mirror.msys2.org/mingw/sources/mingw-w64-$library-$packageVersion.src.tar.zst"
            $licenseRoot = Join-Path $script:ToolPaths.Msys2Root "$script:MsysPrefix\share\licenses\$library"
            foreach ($file in Get-ChildItem -LiteralPath $licenseRoot -File -Recurse | Sort-Object FullName) {
                $file.Name
                [IO.File]::ReadAllText($file.FullName)
            }
        }
    )
    $noticesPath = Join-Path $buildRoot "ffmpeg-licenses.txt"
    [IO.File]::WriteAllLines($noticesPath, [string[]]$notices, $script:Utf8Encoding)

    $ffmpegExecutable = Join-Path $buildRoot "ffmpeg.exe"
    $ffprobeExecutable = Join-Path $buildRoot "ffprobe.exe"
    if (-not (Test-Ffmpeg -Ffmpeg $ffmpegExecutable -Ffprobe $ffprobeExecutable -ExpectedVersion $Version)) {
        throw (Get-SetupText "The compiled FFmpeg and FFprobe failed verification." "编译生成的 FFmpeg 和 FFprobe 未通过验证。")
    }
    if ($script:SharedFfmpeg) {
        $sdk = Join-Path $buildRoot "out\usr\local"
        [IO.Directory]::CreateDirectory($script:FfmpegSdk) | Out-Null
        Get-ChildItem -LiteralPath $sdk | Copy-Item -Destination $script:FfmpegSdk -Recurse -Force
        if ($Mode -eq "Desktop") {
            Install-ConfiguredFile $noticesPath (Join-Path $script:FfmpegSdk "bin\ffmpeg-licenses.txt")
            $directories = @($script:ToolPaths.Ffmpeg, $script:ToolPaths.Ffprobe) | Split-Path -Parent | Sort-Object -Unique
            foreach ($dll in Get-ChildItem -LiteralPath (Join-Path $sdk "bin") -Filter "*.dll" -File) {
                foreach ($directory in $directories) {
                    Install-ConfiguredFile $dll.FullName (Join-Path $directory $dll.Name)
                }
            }
        }
    }
    Install-ConfiguredFile -Source $noticesPath -Destination $script:ToolPaths.FfmpegNotices
    Install-ConfiguredFile -Source $ffmpegExecutable -Destination $script:ToolPaths.Ffmpeg
    Install-ConfiguredFile -Source $ffprobeExecutable -Destination $script:ToolPaths.Ffprobe
    if ($script:FfmpegHardwareBackends.Count -gt 0) {
        Install-ConfiguredFile -Source (Join-Path $buildRoot "bluraysub-gpu-capabilities.exe") -Destination $script:ToolPaths.GpuCapabilities
    }
}

function Get-FlacRelease {
    if ($script:IsArm64) {
        return Get-GitHubLatestTaggedSource -Repository "xiph/flac" `
            -TagPattern '^(?<version>[0-9]+\.[0-9]+\.[0-9]+)$' -ArchiveBaseName "flac"
    }
    $release = Get-GitHubLatestReleaseAsset `
        -Repository "xiph/flac" `
        -AssetPattern '^flac-[0-9]+(?:\.[0-9]+){1,3}-win\.zip$'
    if (-not $release.Sha256) {
        $checksumPattern = '(?im)`?([0-9a-fA-F]{64})`?\s+' + [regex]::Escape($release.Name)
        $checksumMatch = [regex]::Match($release.ReleaseBody, $checksumPattern)
        if (-not $checksumMatch.Success) {
            throw (Get-SetupText "The FLAC release does not provide a SHA-256 checksum." "FLAC 发布信息未提供 SHA-256。")
        }
        $release.Sha256 = $checksumMatch.Groups[1].Value
    }
    return $release
}

function Get-InstalledFlacVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.Flac)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.Flac -Arguments @("--version")
    $match = [regex]::Match($output, 'flac\s+([0-9]+(?:\.[0-9]+){1,3})', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Install-Flac {
    param([string]$Version)

    $release = Get-FlacRelease
    if ($script:IsArm64) {
        $archive = Join-Path $script:TempRoot $release.Name
        $extracted = Join-Path $script:TempRoot "flac-source"
        Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
        Expand-SetupZip -Archive $archive -Destination $extracted
        $source = Join-Path $extracted "flac-$($release.Tag)"
        $build = Join-Path $script:TempRoot "flac-build"
        $package = $script:MingwPackagePrefix + "libogg"
        Invoke-Msys2Pacman -Arguments @("--noconfirm", "--needed", "-S", $package) | Out-Null
        $scriptFile = Write-SetupTempScript -Name "build-flac.sh" -Content (@(
            'set -eu',
            'cmake -S "$1" -B "$2" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON -DBUILD_CXXLIBS=OFF -DBUILD_TESTING=OFF -DBUILD_EXAMPLES=OFF -DBUILD_DOCS=OFF -DINSTALL_MANPAGES=OFF -DWITH_OGG=ON "-DOGG_LIBRARY=$3" "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,-Bstatic -lwinpthread -Wl,-Bdynamic"',
            'cmake --build "$2" --target flacapp --parallel "$4"'
        ) -join "`n")
        $ogg = Join-Path $script:ToolPaths.Msys2Root "$script:MsysPrefix\lib\libogg.a"
        Invoke-SetupBuildCommand -DisplayName (Get-SetupText "FLAC ARM64 source build" "FLAC ARM64 源码构建") -FilePath $script:ToolPaths.Msys2Bash `
            -Arguments @((ConvertTo-Msys2Path $scriptFile), (ConvertTo-Msys2Path $source), (ConvertTo-Msys2Path $build),
                ($ogg.Replace('\', '/')), [string]$script:BuildJobs)
        $exe = Get-ChildItem -LiteralPath $build -Filter "flac.exe" -File -Recurse | Select-Object -First 1
        $dll = Get-ChildItem -LiteralPath $build -Filter "libFLAC.dll" -File -Recurse | Select-Object -First 1
        if (-not $exe -or -not $dll -or -not (Test-SetupBinary $exe.FullName) -or -not (Test-SetupBinary $dll.FullName)) {
            throw (Get-SetupText "The ARM64 FLAC source build did not produce its executable and DLL." "ARM64 FLAC 源码构建未生成可执行文件和 DLL。")
        }
        Install-ConfiguredFile -Source $dll.FullName -Destination $script:ToolPaths.FlacLibrary
        Install-ConfiguredFile -Source $exe.FullName -Destination $script:ToolPaths.Flac
        return
    }

    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "flac-extracted"
    Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $archive -Sha256 $release.Sha256 | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $flacExecutable = Get-ChildItem -LiteralPath $extracted -Filter "flac.exe" -File -Recurse |
        Where-Object { $_.FullName -match '\\Win64\\flac\.exe$' } |
        Select-Object -First 1
    if ($null -eq $flacExecutable) {
        throw (Get-SetupText "The Win64 FLAC executable is missing from the release archive." "发布压缩包中缺少 Win64 FLAC 可执行文件。")
    }
    $flacLibrary = Join-Path $flacExecutable.DirectoryName "libFLAC.dll"
    if (-not (Test-Path -LiteralPath $flacLibrary -PathType Leaf)) {
        throw (Get-SetupText "libFLAC.dll is missing from the release archive." "发布压缩包中缺少 libFLAC.dll。")
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.Flac)) | Out-Null
    Copy-Item -LiteralPath $flacExecutable.FullName -Destination $script:ToolPaths.Flac -Force
    Copy-Item -LiteralPath $flacLibrary -Destination $script:ToolPaths.FlacLibrary -Force
}

function Test-Flac {
    return [bool](Get-InstalledFlacVersion) -and
        (Test-SetupBinary $script:ToolPaths.FlacLibrary)
}

function Get-MkvToolNixRelease {
    $cacheKey = "mkvtoolnix-windows-latest"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    $version = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
        "-B", (Join-Path $script:SetupDirectory "tools/mkvtoolnix_source.py"), $script:SelectedLanguage
    )
    $name = "mkvtoolnix-$version.tar.xz"
    $sourceUri = [Uri]"https://mkvtoolnix.download/sources/$name"
    $checksumText = Get-SetupTextFromUri `
        -Uri ([Uri]($sourceUri.AbsoluteUri + ".sha256")) `
        -CacheName "$name.sha256"
    $checksumPattern = '(?im)^([0-9a-fA-F]{64})\s+' + [regex]::Escape($name) + '\s*$'
    $checksumMatch = [regex]::Match($checksumText, $checksumPattern)
    if (-not $checksumMatch.Success) {
        throw (Get-SetupText "Unable to find the MKVToolNix source SHA-256 checksum." "无法找到 MKVToolNix 源码的 SHA-256。")
    }
    $result = [pscustomobject]@{
        Version = $version
        Uri = $sourceUri
        Sha256 = $checksumMatch.Groups[1].Value.ToLowerInvariant()
    }
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Get-MkvToolNixBuildArguments {
    param([string]$Operation)

    return @(
        (Join-Path $script:SetupDirectory "tools\build_mkvtoolnix_windows.py"),
        $Operation, $script:ToolPaths.MkvToolNixRoot
    )
}

function Get-InstalledMkvToolNixVersion {
    return Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments (Get-MkvToolNixBuildArguments "version")
}

function Initialize-MkvToolNixBuildToolchain {
    Initialize-SetupBuildToolchain "msys2"
    $packages = @("boost", "flac", "libogg", "libvorbis", "libxslt", "docbook-xml", "docbook-xsl", "ruby", "gettext-tools")
    if (-not $CompatibilityWorkDirectory) {
        $packages += @("qt6-base", "libdvdcss", "libdvdread")
    }
    $packages = $packages | ForEach-Object { "$script:MingwPackagePrefix$_" }
    Invoke-Msys2Pacman -Arguments (@("--noconfirm", "--needed", "-S", "dash") + $packages) | Out-Null
}

function Install-MkvToolNix {
    param([string]$Version)

    $release = Get-MkvToolNixRelease
    $arguments = (Get-MkvToolNixBuildArguments "install") + @(
        "--version", $Version, "--source", $release.Uri.AbsoluteUri, "--sha256", $release.Sha256,
        "--cache", $script:NativeToolCacheRoot, "--work", (Join-Path $script:TempRoot "mkvtoolnix"),
        "--msys2-root", $script:ToolPaths.Msys2Root, "--jobs", [string]$script:BuildJobs
    )
    $msysRequired = 75
    Invoke-SetupBuildCommand -DisplayName "MKVToolNix build cache" -FilePath $script:ToolPaths.Python `
        -Arguments ($arguments + "--defer-msys2") -AcceptedExitCodes @(0, $msysRequired)
    if ($LASTEXITCODE -eq $msysRequired) {
        Initialize-MkvToolNixBuildToolchain
        Invoke-SetupBuildCommand -DisplayName "MKVToolNix (MinGW QtCore)" -FilePath $script:ToolPaths.Python -Arguments $arguments
    }
    else {
        Write-SetupInfo "Restored the MKVToolNix build cache." "已恢复 MKVToolNix 构建缓存。"
    }
}

function Test-MkvToolNix {
    return [bool](Get-InstalledMkvToolNixVersion)
}

function Get-TsMuxerRelease {
    $repository = "Haruite/tsMuxer"
    $key = "github:$repository/master"
    if (-not $script:ReleaseCache.Contains($key)) {
        if (Test-Path -LiteralPath $script:ToolPaths.Git -PathType Leaf) {
            $ref = Invoke-SetupCommand -FilePath $script:ToolPaths.Git -Arguments @(
                "ls-remote", "--exit-code", "https://github.com/$repository.git", "refs/heads/master"
            )
            $sha = [regex]::Match($ref, '(?m)^([0-9a-f]{40})\s+refs/heads/master$').Groups[1].Value
        }
        else {
            $commit = Get-SetupJsonFromUri -Uri ([Uri]"https://api.github.com/repos/$repository/commits/master") -CacheName "tsmuxer-master.json"
            $sha = [string]$commit.sha
        }
        if ($sha -cnotmatch '^[0-9a-f]{40}$') {
            throw (Get-SetupText "Cannot resolve $repository master." "无法确定 $repository master 的最新提交。")
        }
        $script:ReleaseCache[$key] = [pscustomobject]@{
            Version = $sha
            Name = "tsMuxer-$sha.zip"
            Uri = "https://codeload.github.com/$repository/zip/$sha"
        }
    }
    return $script:ReleaseCache[$key]
}

function Get-TsMuxerBuildRecord {
    # Both x64 variants install to the same configured path and report the same Git SHA.
    return Get-BuildFingerprint (@(
        (Get-WindowsComponentRevision "tsmuxer"), (Get-FileHash -LiteralPath $script:ToolPaths.TsMuxer).Hash
    ) + $script:TsMuxerLinkOptions)
}

function Get-InstalledTsMuxerVersion {
    param([string]$Path = $script:ToolPaths.TsMuxer)

    if (-not (Test-SetupBinary $Path)) {
        return ""
    }
    if ($Mode -eq "Build" -and $Path -eq $script:ToolPaths.TsMuxer) {
        $record = "$Path.build.txt"
        if (-not (Test-Path -LiteralPath $record -PathType Leaf) -or
            [IO.File]::ReadAllText($record) -ne (Get-TsMuxerBuildRecord)) {
            return ""
        }
    }
    $output = Invoke-SetupCommand -FilePath $Path -Arguments @("--help")
    if ($output.Contains("--playlist-ranges=") -and $output.Contains("--demux-result=") -and $output.Contains("--check-pmt")) {
        return [regex]::Match($output, '^tsMuxeR version\s+\S+ \(git-([a-f0-9]{40})\)').Groups[1].Value
    }
    return ""
}

function Install-TsMuxer {
    param([string]$Version)

    $release = Get-TsMuxerRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "tsmuxer-extracted"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $build = Join-Path $script:TempRoot "tsmuxer-build"
    $source = Join-Path $extracted "tsMuxer-$Version"
    $scriptFile = Write-SetupTempScript -Name "build-tsmuxer.sh" -Content (@(
        'set -eu',
        'export GIT_CEILING_DIRECTORIES="$(cygpath -m "$(dirname "$1")")"',
        'cmake -S "$1" -B "$2" -G Ninja -DCMAKE_POLICY_VERSION_MINIMUM=3.10 -DCMAKE_BUILD_TYPE=Release -DTSMUXER_GUI=OFF -DTSMUXER_STATIC_BUILD=ON -DWITHOUT_PKGCONFIG=OFF "-DCMAKE_CXX_FLAGS=-L$3" "-DTSMUXER_GIT_REV=$5" "${@:6}"',
        'cmake --build "$2" --target tsmuxer --parallel "$4"'
    ) -join "`n")
    $libraryDirectory = Join-Path $script:ToolPaths.Msys2Root "$script:MsysPrefix\lib"
    Invoke-SetupBuildCommand -DisplayName (Get-SetupText "tsMuxeR source build" "tsMuxeR 源码构建") -FilePath $script:ToolPaths.Msys2Bash `
        -Arguments (@((ConvertTo-Msys2Path $scriptFile), (ConvertTo-Msys2Path $source), (ConvertTo-Msys2Path $build),
            ($libraryDirectory.Replace('\', '/')), [string]$script:BuildJobs, $Version) + $script:TsMuxerLinkOptions)
    $executable = Join-Path $build "tsMuxer\tsmuxer.exe"
    if ((Get-InstalledTsMuxerVersion $executable) -ne $Version) {
        throw (Get-SetupText "Expected Haruite/tsMuxer $Version." "需要 Haruite/tsMuxer $Version。")
    }
    $notices = foreach ($name in @("NOTICE", "LICENSE", "licenses\zlib.txt")) {
        [IO.File]::ReadAllText((Join-Path $source $name))
    }
    Install-ConfiguredFile -Source $executable -Destination $script:ToolPaths.TsMuxer
    if ($Mode -eq "Build") {
        [IO.File]::WriteAllText("$($script:ToolPaths.TsMuxer).build.txt", (Get-TsMuxerBuildRecord), $script:Utf8Encoding)
    }
    [IO.File]::WriteAllText($script:ToolPaths.TsMuxerNotices, ($notices -join "`n"), $script:Utf8Encoding)
}

function Test-TsMuxer {
    return [bool](Get-InstalledTsMuxerVersion) -and
        ($Mode -ne "Build" -or (Test-Path -LiteralPath $script:ToolPaths.TsMuxerNotices -PathType Leaf))
}

function Get-DoviToolRelease {
    $arch = $script:MingwHost.Split('-')[0]
    return Get-GitHubLatestReleaseAsset `
        -Repository "quietvoid/dovi_tool" `
        -AssetPattern ('^dovi_tool-[0-9]+(?:\.[0-9]+){1,3}-' + $arch + '-pc-windows-msvc\.zip$')
}

function Get-InstalledDoviToolVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.DoviTool)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.DoviTool -Arguments @("--version")
    $match = [regex]::Match($output, 'dovi_tool\s+([0-9]+(?:\.[0-9]+){1,3})', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Install-DoviTool {
    param([string]$Version)

    $release = Get-DoviToolRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "dovi-tool-extracted"
    Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $archive -Sha256 $release.Sha256 | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $executable = Get-ChildItem -LiteralPath $extracted -Filter "dovi_tool.exe" -File -Recurse |
        Select-Object -First 1
    if ($null -eq $executable) {
        throw (Get-SetupText "dovi_tool.exe is missing from the release archive." "发布压缩包中缺少 dovi_tool.exe。")
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.DoviTool)) | Out-Null
    Copy-Item -LiteralPath $executable.FullName -Destination $script:ToolPaths.DoviTool -Force
}

function Test-DoviTool {
    return [bool](Get-InstalledDoviToolVersion)
}

function Get-Hdr10PlusToolRelease {
    $arch = $script:MingwHost.Split('-')[0]
    return Get-GitHubLatestReleaseAsset `
        -Repository "quietvoid/hdr10plus_tool" `
        -AssetPattern ('^hdr10plus_tool-[0-9]+(?:\.[0-9]+){1,3}-' + $arch + '-pc-windows-msvc\.zip$')
}

function Get-InstalledHdr10PlusToolVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.Hdr10PlusTool)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.Hdr10PlusTool -Arguments @("--version")
    $match = [regex]::Match($output, 'hdr10plus_tool\s+([0-9]+(?:\.[0-9]+){1,3})', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups[1].Value } else { "" })
}

function Install-Hdr10PlusTool {
    param([string]$Version)

    $release = Get-Hdr10PlusToolRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "hdr10plus-tool-extracted"
    Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $archive -Sha256 $release.Sha256 | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $executable = Get-ChildItem -LiteralPath $extracted -Filter "hdr10plus_tool.exe" -File -Recurse |
        Select-Object -First 1
    if ($null -eq $executable) {
        throw (Get-SetupText "hdr10plus_tool.exe is missing from the release archive." "发布压缩包中缺少 hdr10plus_tool.exe。")
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.Hdr10PlusTool)) | Out-Null
    Copy-Item -LiteralPath $executable.FullName -Destination $script:ToolPaths.Hdr10PlusTool -Force
}

function Test-Hdr10PlusTool {
    return [bool](Get-InstalledHdr10PlusToolVersion)
}

function Get-X264Release {
    $cacheKey = "gitlab:x264:official-master"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    $commits = @(Get-SetupJsonFromUri `
        -Uri ([Uri]"https://code.videolan.org/api/v4/projects/videolan%2Fx264/repository/commits?ref_name=master&per_page=1") `
        -CacheName "x264-master-commit.json")
    $commit = $commits | Select-Object -First 1
    $commitId = [string]$commit.id
    $committedDate = [string]$commit.committed_date
    if (-not $commitId -or -not $committedDate) {
        throw (Get-SetupText `
            "The latest official x264 master revision could not be determined." `
            "无法确定官方 x264 master 的最新版本。")
    }
    $timestamp = [DateTimeOffset]::Parse(
        $committedDate,
        [Globalization.CultureInfo]::InvariantCulture
    ).UtcDateTime.ToString("yyyy.MM.dd.HHmmss", [Globalization.CultureInfo]::InvariantCulture)
    $result = [pscustomobject]@{
        Version = $timestamp
        Branch = "master"
        Repository = "https://code.videolan.org/videolan/x264.git"
        Commit = $commitId
    }
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Get-InstalledX264Version {
    if (-not (Test-SetupBinary $script:ToolPaths.X264) -or
        -not (Test-Path -LiteralPath $script:ToolPaths.X264Version -PathType Leaf)) {
        return ""
    }
    return ([IO.File]::ReadAllText($script:ToolPaths.X264Version)).Trim()
}

function Install-X264 {
    param([string]$Version)

    $release = Get-X264Release
    $sourceRoot = Join-Path $script:TempRoot "x264-source"
    Invoke-SetupBuildCommand `
        -DisplayName "latest official x264 source checkout" `
        -FilePath $script:ToolPaths.Git `
        -Arguments @("clone", $release.Repository, $sourceRoot)
    Invoke-SetupBuildCommand `
        -DisplayName "resolved official x264 master checkout" `
        -FilePath $script:ToolPaths.Git `
        -Arguments @("-C", $sourceRoot, "checkout", "--detach", $release.Commit)

    $trainingY4m = Join-Path $script:TempRoot "x264-pgo-training.y4m"
    if (-not $script:IsArm64) {
        Invoke-SetupBuildCommand `
            -DisplayName "x264 PGO training video generation" `
            -FilePath $script:ToolPaths.Ffmpeg `
            -Arguments @(
                "-hide_banner", "-loglevel", "error",
                "-f", "lavfi",
                "-i", "testsrc2=size=1280x720:rate=24000/1001",
                "-frames:v", "120",
                "-pix_fmt", "yuv420p",
                "-f", "yuv4mpegpipe",
                "-y", $trainingY4m
            )
    }

    $buildScriptContent = @(
        'set -euo pipefail',
        'source_root=$1',
        'training_y4m=$2',
        'jobs=$3',
        'cd "$source_root"'
        if ($script:IsArm64) {
            # The Clang PGO build faults during the first encode on Windows ARM64.
            './configure --host=aarch64-w64-mingw32 --enable-static --bit-depth=all --chroma-format=all --disable-opencl --extra-ldflags="-static"'
            'make -j"$jobs"'
        }
        else {
            './configure --enable-static --bit-depth=all --chroma-format=all --disable-opencl --enable-lto --extra-ldflags="-static -static-libgcc"'
            'sed -i -E ''/^LDFLAGS[[:space:]]*=/s/-flto([[:space:]]|$)/-flto=auto\1/g'' config.mak'
            'make -j"$jobs" fprofiled VIDS="$training_y4m"'
        }
        '"${STRIP:-strip}" --strip-unneeded x264.exe'
    ) -join "`n"
    $buildScript = Write-SetupTempScript -Name "build-x264.sh" -Content $buildScriptContent
    $buildName = if ($script:IsArm64) {
        Get-SetupText "official x264 ARM64 8/10-bit compilation" "官方 x264 ARM64 8/10-bit 编译"
    }
    else {
        "official x264 8/10-bit PGO compilation"
    }
    Invoke-SetupBuildCommand `
        -DisplayName $buildName `
        -FilePath $script:ToolPaths.Msys2Bash `
        -Arguments @(
            (ConvertTo-Msys2Path $buildScript),
            (ConvertTo-Msys2Path $sourceRoot),
            (ConvertTo-Msys2Path $trainingY4m),
            [string]$script:BuildJobs
        )

    $executable = Join-Path $sourceRoot "x264.exe"
    if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
        throw (Get-SetupText `
            "The official x264 executable is missing after compilation." `
            "官方 x264 编译完成后未找到可执行文件。")
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.X264)) | Out-Null
    Copy-Item -LiteralPath $executable -Destination $script:ToolPaths.X264 -Force
    Add-StaticBuildArtifact "x264" (Join-Path $sourceRoot "libx264.a") "libx264.a"
    [IO.File]::WriteAllText(
        $script:ToolPaths.X264Version,
        $release.Version,
        (New-Object Text.UTF8Encoding($false))
    )
}

function Test-X264 {
    try {
        if (-not (Get-InstalledX264Version)) {
            return $false
        }
        $help = Invoke-SetupCommand -FilePath $script:ToolPaths.X264 -Arguments @("--fullhelp")
        $requiredOptions = @(
            "--output-depth",
            "--mastering-display",
            "--cll",
            "--colorprim",
            "--transfer",
            "--colormatrix"
        )
        $missingOptions = @($requiredOptions | Where-Object {
            $help.IndexOf($_, [StringComparison]::OrdinalIgnoreCase) -lt 0
        })
        return $missingOptions.Count -eq 0
    }
    catch {
        return $false
    }
}
function Update-X265Hdr10PlusSource {
    param([Parameter(Mandatory = $true)][string]$SourceRoot)

    $sourceFile = Join-Path $SourceRoot "dynamicHDR10\json11\json11.cpp"
    if (-not (Test-Path -LiteralPath $sourceFile -PathType Leaf)) {
        throw (Get-SetupText "The x265 HDR10+ json11 source file is missing." "x265 HDR10+ json11 源文件不存在。")
    }
    $encoding = New-Object Text.UTF8Encoding($false)
    $source = [IO.File]::ReadAllText($sourceFile, $encoding)
    if ($source.Contains("#include <cstdint>")) {
        return
    }
    $lineEnding = if ($source.Contains("`r`n")) { "`r`n" } else { "`n" }
    $context = "#include <limits>$lineEnding"
    if (-not $source.Contains($context)) {
        throw (Get-SetupText "The x265 HDR10+ json11 compatibility patch context is missing." "x265 HDR10+ json11 兼容补丁上下文不存在。")
    }
    $updated = $source.Replace($context, "${context}#include <cstdint>$lineEnding")
    [IO.File]::WriteAllText($sourceFile, $updated, $encoding)
}

function Get-X265Release {
    return Get-GitHubLatestTaggedSource `
        -Repository "Multicorewareinc/x265" `
        -TagPattern '^(?<version>[0-9]+(?:\.[0-9]+){1,3})$' `
        -ArchiveBaseName "x265"
}
function Get-InstalledX265Version {
    if (-not (Test-SetupBinary $script:ToolPaths.X265) -or
        -not (Test-Path -LiteralPath $script:ToolPaths.X265Version -PathType Leaf)) {
        return ""
    }
    $versionFile = [IO.File]::ReadAllText($script:ToolPaths.X265Version)
    return (($versionFile -split '\r?\n', 2)[0]).Trim()
}

function Get-NinjaCMakeArguments {
    $ninjaPath = $script:ToolPaths.Ninja.Replace('\', '/')
    $arguments = @("-G", "Ninja", "-DCMAKE_MAKE_PROGRAM=$ninjaPath", "-DCMAKE_BUILD_TYPE=Release")
    if ($script:IsArm64) {
        # CMake copies the RC compiler path into CMakeRCCompiler.cmake without escaping it.
        $bin = (Join-Path $script:ToolPaths.Msys2Root "clangarm64\bin").Replace('\', '/')
        return $arguments + @(
            "-DCMAKE_C_COMPILER=$bin/clang.exe", "-DCMAKE_CXX_COMPILER=$bin/clang++.exe",
            "-DCMAKE_ASM_COMPILER=$bin/clang.exe", "-DCMAKE_RC_COMPILER:FILEPATH=$bin/llvm-windres.exe"
        )
    }
    return $arguments + @("-DCMAKE_C_COMPILER=cl.exe", "-DCMAKE_CXX_COMPILER=cl.exe")
}

function Invoke-VisualStudioBuild {
    param([scriptblock]$Build)

    $target = $script:VisualStudioTarget
    if ($null -eq $script:VisualStudioBuildEnvironment) {
        $visualStudio = Get-VisualStudioProperty "installationPath"
        $vcvars = Join-Path $visualStudio "VC\Auxiliary\Build\vcvarsall.bat"
        $processInfo = New-Object Diagnostics.ProcessStartInfo
        $processInfo.FileName = Join-Path $env:WINDIR "System32\cmd.exe"
        $processInfo.Arguments = '/d /u /s /c "call "' + $vcvars + '" ' + $target + ' >nul && set"'
        $processInfo.UseShellExecute = $false
        $processInfo.RedirectStandardOutput = $true
        $processInfo.StandardOutputEncoding = [Text.Encoding]::Unicode
        $process = [Diagnostics.Process]::Start($processInfo)
        try {
            $output = $process.StandardOutput.ReadToEnd()
            $process.WaitForExit()
            if ($process.ExitCode -ne 0) {
                throw (Get-SetupText "Could not initialize the MSVC build environment ($target)." "无法初始化 MSVC 构建环境（$target）。")
            }
        }
        finally {
            $process.Dispose()
        }
        $environment = @{}
        foreach ($line in $output -split '\r?\n') {
            $separator = $line.IndexOf("=")
            if ($separator -gt 0) {
                $name = $line.Substring(0, $separator)
                if ($name -in @("Path", "Include", "Lib", "LibPath", "VCINSTALLDIR", "VCToolsInstallDir",
                    "VCToolsVersion", "VCToolsRedistDir", "WindowsSdkDir", "WindowsSDKVersion", "UniversalCRTSdkDir", "UCRTVersion",
                    "VSCMD_ARG_HOST_ARCH", "VSCMD_ARG_TGT_ARCH")) {
                    $environment[$name] = $line.Substring($separator + 1)
                }
            }
        }
        if (-not $environment["Path"] -or -not $environment["Include"] -or -not $environment["Lib"]) {
            throw (Get-SetupText "The MSVC build environment is incomplete ($target)." "MSVC 构建环境不完整（$target）。")
        }
        # Setuptools uses this initialized MSVC environment for native extensions.
        $environment["DISTUTILS_USE_SDK"] = "1"
        $script:VisualStudioBuildEnvironment = $environment
    }
    $buildEnvironment = $script:VisualStudioBuildEnvironment
    $previous = @{}
    try {
        foreach ($name in $buildEnvironment.Keys) {
            $previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
            [Environment]::SetEnvironmentVariable($name, $buildEnvironment[$name], "Process")
        }
        & $Build
    }
    finally {
        foreach ($name in $previous.Keys) {
            [Environment]::SetEnvironmentVariable($name, $previous[$name], "Process")
        }
    }
}

function Add-StaticBuildArtifact {
    param([string]$Component, [string]$Source, [string]$Name)

    if ($script:BuildCacheRoot -and $Source -and (Test-Path -LiteralPath $Source -PathType Leaf)) {
        $directory = Join-Path $script:TempRoot "artifacts-$Component"
        [IO.Directory]::CreateDirectory($directory) | Out-Null
        Copy-Item -LiteralPath $Source -Destination (Join-Path $directory $Name) -Force
    }
}

function Install-X265 {
    param([string]$Version)

    $release = Get-X265Release
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "x265-extracted"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $sourceCmake = Get-ChildItem -LiteralPath $extracted -Filter "CMakeLists.txt" -File -Recurse |
        Where-Object {
            $_.Directory.Name -eq "source" -and
            (Test-Path -LiteralPath (Join-Path $_.DirectoryName "x265.h") -PathType Leaf)
        } |
        Select-Object -First 1
    if ($null -eq $sourceCmake) {
        throw (Get-SetupText "x265 source directory is missing." "未找到 x265 源码目录。")
    }
    $sourceRoot = $sourceCmake.Directory.FullName
    Update-X265Hdr10PlusSource -SourceRoot $sourceRoot

    $buildRoot = Join-Path $script:TempRoot "x265-build"
    $build12 = Join-Path $buildRoot "12bit"
    $build10 = Join-Path $buildRoot "10bit"
    $build8 = Join-Path $buildRoot "8bit"
    $commonArguments = @(Get-NinjaCMakeArguments) + @(
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.10",
        "-DNATIVE_BUILD=OFF",
        "-DENABLE_ASSEMBLY=ON",
        "-DSTATIC_LINK_CRT=ON",
        "-DENABLE_SHARED=OFF",
        "-DENABLE_LIBNUMA=OFF",
        "-DENABLE_LSMASH=OFF",
        "-DENABLE_LAVF=OFF",
        "-DENABLE_AVISYNTH=OFF",
        "-DENABLE_VPYSYNTH=OFF"
    )
    if ($script:IsArm64) {
        $commonArguments += @("-DAARCH64_RUNTIME_CPU_DETECT=ON", "-DCMAKE_EXE_LINKER_FLAGS=-static")
    }
    else {
        $nasmPath = $script:ToolPaths.Nasm.Replace('\', '/')
        $commonArguments += @("-DNASM_EXECUTABLE=$nasmPath", "-DCMAKE_ASM_NASM_COMPILER=$nasmPath")
    }

    Invoke-SetupBuildCommand `
        -DisplayName "x265 12-bit core configuration" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments (@("-S", $sourceRoot, "-B", $build12) + $commonArguments + @(
            "-DHIGH_BIT_DEPTH=ON",
            "-DMAIN12=ON",
            "-DEXPORT_C_API=OFF",
            "-DENABLE_HDR10_PLUS=ON",
            "-DENABLE_CLI=OFF"
        ))
    Invoke-SetupBuildCommand `
        -DisplayName "x265 12-bit core compilation" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments @("--build", $build12, "--config", "Release", "--target", "x265-static", "--parallel", $script:BuildJobs)
    $staticLibraryName = if ($script:IsArm64) { "libx265.a" } else { "x265-static.lib" }
    $library12 = Get-ChildItem -LiteralPath $build12 -Filter $staticLibraryName -File -Recurse |
        Select-Object -First 1
    if ($null -eq $library12) {
        throw (Get-SetupText "The x265 12-bit static library is missing." "未找到 x265 12-bit 静态库。")
    }

    Invoke-SetupBuildCommand `
        -DisplayName "x265 10-bit core configuration" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments (@("-S", $sourceRoot, "-B", $build10) + $commonArguments + @(
            "-DHIGH_BIT_DEPTH=ON",
            "-DMAIN12=OFF",
            "-DEXPORT_C_API=OFF",
            "-DENABLE_HDR10_PLUS=ON",
            "-DENABLE_CLI=OFF"
        ))
    Invoke-SetupBuildCommand `
        -DisplayName "x265 10-bit core compilation" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments @("--build", $build10, "--config", "Release", "--target", "x265-static", "--parallel", $script:BuildJobs)
    $library10 = Get-ChildItem -LiteralPath $build10 -Filter $staticLibraryName -File -Recurse |
        Select-Object -First 1
    if ($null -eq $library10) {
        throw (Get-SetupText "The x265 10-bit static library is missing." "未找到 x265 10-bit 静态库。")
    }

    $library10Path = $library10.FullName.Replace('\', '/')
    $library12Path = $library12.FullName.Replace('\', '/')
    Invoke-SetupBuildCommand `
        -DisplayName "x265 8/10/12-bit CLI configuration" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments (@("-S", $sourceRoot, "-B", $build8) + $commonArguments + @(
            "-DHIGH_BIT_DEPTH=OFF",
            "-DEXTRA_LIB=$library10Path;$library12Path",
            "-DLINKED_10BIT=ON",
            "-DLINKED_12BIT=ON",
            "-DENABLE_HDR10_PLUS=ON",
            "-DENABLE_CLI=ON"
        ))
    Invoke-SetupBuildCommand `
        -DisplayName "x265 8/10/12-bit CLI compilation" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments @("--build", $build8, "--config", "Release", "--target", "cli", "--parallel", $script:BuildJobs)
    $executable = Get-ChildItem -LiteralPath $build8 -Filter "x265.exe" -File -Recurse |
        Select-Object -First 1
    if ($null -eq $executable) {
        throw (Get-SetupText "The x265 executable is missing after compilation." "编译后未找到 x265 可执行文件。")
    }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.X265)) | Out-Null
    Copy-Item -LiteralPath $executable.FullName -Destination $script:ToolPaths.X265 -Force
    $libraryExtension = [IO.Path]::GetExtension($staticLibraryName)
    Add-StaticBuildArtifact "x265" $library12.FullName "x265-main12$libraryExtension"
    Add-StaticBuildArtifact "x265" $library10.FullName "x265-main10$libraryExtension"
    if ($script:BuildCacheRoot) {
        $library8 = Get-ChildItem -LiteralPath $build8 -Filter $staticLibraryName -File -Recurse | Select-Object -First 1
        if ($library8) {
            Add-StaticBuildArtifact "x265" $library8.FullName "x265-main$libraryExtension"
        }
    }
    $buildFeatures = @($release.Version, "hdr10plus-all-depths")
    if ($script:IsArm64) {
        $buildFeatures += $script:X265Arm64BuildProfile
    }
    [IO.File]::WriteAllText(
        $script:ToolPaths.X265Version,
        ($buildFeatures -join "`r`n"),
        (New-Object Text.UTF8Encoding($false))
    )
}

function Test-X265 {
    try {
        $output = Invoke-SetupCommand -FilePath $script:ToolPaths.X265 -Arguments @("--version")
        $help = Invoke-SetupCommand -FilePath $script:ToolPaths.X265 -Arguments @("--help") -AcceptedExitCodes @(0, 1)
        $buildMarker = [IO.File]::ReadAllText($script:ToolPaths.X265Version)
        return (
            $output.IndexOf("8bit+10bit+12bit", [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            $help.IndexOf("--dhdr10-info", [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            $help.IndexOf("--dolby-vision-profile", [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            $help.IndexOf("--dolby-vision-rpu", [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            $buildMarker.IndexOf("hdr10plus-all-depths", [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
            (-not $script:IsArm64 -or (($buildMarker -split '\r?\n') -contains $script:X265Arm64BuildProfile))
        )
    }
    catch {
        return $false
    }
}

function Get-SvtAv1Release {
    return Get-GitHubLatestTaggedSource `
        -Repository "AOMediaCodec/SVT-AV1" `
        -TagPattern '^v(?<version>[0-9]+(?:\.[0-9]+){1,3})$' `
        -ArchiveBaseName "SVT-AV1"
}

function Get-InstalledSvtAv1Version {
    if (-not (Test-SetupBinary $script:ToolPaths.SvtAv1)) {
        return ""
    }
    $output = Invoke-SetupCommand -FilePath $script:ToolPaths.SvtAv1 -Arguments @("--version")
    $match = [regex]::Match($output, '\bv?(?<version>[0-9]+(?:\.[0-9]+){1,3})\b', 'IgnoreCase')
    return $(if ($match.Success) { $match.Groups['version'].Value } else { "" })
}

function Build-SvtAv1Executable {
    param(
        [Parameter(Mandatory = $true)][string]$SourceRoot,
        [Parameter(Mandatory = $true)][string]$BuildRoot
    )

    $buildArguments = @(Get-NinjaCMakeArguments) + "-DSVT_AV1_LTO=ON"
    if ($script:IsArm64) {
        # The upstream ARM64 assembly and flags use the Clang/GNU interface.
        $buildArguments += @("-DNATIVE=OFF", "-DCMAKE_EXE_LINKER_FLAGS=-static")
    }
    else {
        $nasmPath = $script:ToolPaths.Nasm.Replace('\', '/')
        $buildArguments += @("-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded", "-DCMAKE_ASM_NASM_COMPILER=$nasmPath")
    }
    Invoke-SetupBuildCommand `
        -DisplayName "SVT-AV1 configuration" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments (@(
            "-S", $SourceRoot,
            "-B", $BuildRoot
        ) + $buildArguments + @(
            "-DBUILD_SHARED_LIBS=OFF",
            "-DBUILD_TESTING=OFF",
            "-DBUILD_APPS=ON"
        ))
    Invoke-SetupBuildCommand `
        -DisplayName "SVT-AV1 compilation" `
        -FilePath $script:ToolPaths.CMake `
        -Arguments @("--build", $BuildRoot, "--config", "Release", "--target", "SvtAv1EncApp", "--parallel", $script:BuildJobs)
    $executable = Get-ChildItem -LiteralPath $SourceRoot -Filter "SvtAv1EncApp.exe" -File -Recurse |
        Select-Object -First 1
    if ($null -eq $executable) {
        $executable = Get-ChildItem -LiteralPath $BuildRoot -Filter "SvtAv1EncApp.exe" -File -Recurse |
            Select-Object -First 1
    }
    if ($null -eq $executable) {
        throw (Get-SetupText "The SVT-AV1 executable is missing after compilation." "编译后未找到 SVT-AV1 可执行文件。")
    }
    if ($script:BuildCacheRoot) {
        $libraryName = if ($script:IsArm64) { "libSvtAv1Enc.a" } else { "SvtAv1Enc.lib" }
        $library = Get-ChildItem -LiteralPath $SourceRoot, $BuildRoot -Filter $libraryName -File -Recurse |
            Select-Object -First 1
        if ($library) {
            Add-StaticBuildArtifact "svt-av1" $library.FullName $library.Name
        }
    }
    return $executable.FullName
}

function Install-SvtAv1 {
    param([string]$Version)

    $release = Get-SvtAv1Release
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "svt-av1-extracted"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $marker = Get-ChildItem -LiteralPath $extracted -Filter "enc_settings.c" -File -Recurse |
        Where-Object { $_.FullName -match '[\\/]Source[\\/]Lib[\\/]Globals[\\/]enc_settings\.c$' } |
        Select-Object -First 1
    if ($null -eq $marker) {
        throw (Get-SetupText "SVT-AV1 source directory is missing." "未找到 SVT-AV1 源码目录。")
    }
    $sourceRoot = $marker.Directory.Parent.Parent.Parent.FullName
    $executable = Build-SvtAv1Executable `
        -SourceRoot $sourceRoot `
        -BuildRoot (Join-Path $script:TempRoot "svt-av1-build")

    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.SvtAv1)) | Out-Null
    Copy-Item -LiteralPath $executable -Destination $script:ToolPaths.SvtAv1 -Force
}
function Test-SvtAv1 {
    return [bool](Get-InstalledSvtAv1Version)
}

function Save-DesktopReleaseAsset {
    param([Parameter(Mandatory = $true)]$Release, [Parameter(Mandatory = $true)][string]$Destination)

    if (-not (Test-PathIsUnderRoot $Destination $script:TempRoot)) {
        throw (Get-SetupText "Downloads may only be written inside the setup temporary directory." "下载文件只能写入安装临时目录。")
    }
    if (-not $Release.Sha256) {
        throw (Get-SetupText "Missing SHA-256 digest for $($Release.Name)." "缺少 $($Release.Name) 的 SHA-256 摘要。")
    }
    [IO.Directory]::CreateDirectory((Split-Path -Parent $Destination)) | Out-Null
    Write-SetupInfo "Downloading $($Release.Name)" "正在下载 $($Release.Name)"
    $downloader = Join-Path $script:SetupDirectory "src\core\github_asset.py"
    Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
        "-B", "-X", "utf8", $downloader, $script:SelectedLanguage,
        $Release.DirectUri.AbsoluteUri, $Release.Uri.AbsoluteUri, $Release.Sha256, [string]$Release.Size, $Destination
    ) | Write-Host
}

function Get-QaacRelease {
    return Get-GitHubLatestReleaseAsset -Repository "nu774/qaac" -AssetPattern '^qaac_[0-9.]+\.zip$'
}

function Get-QaacVersion {
    param([string]$Path = $script:ToolPaths.Qaac)

    # qaac64 and the matching Apple runtime are x64, also on Windows on Arm.
    if (-not (Test-SetupBinary $Path -Machine 0x8664)) { return "" }
    try {
        $output = Invoke-SetupCommand -FilePath $Path -Arguments @("--check")
        if ($output -match 'qaac\s+([0-9.]+),\s+CoreAudioToolbox\s+[0-9.]+') { return $Matches[1] }
    }
    catch { return "" }
    return ""
}

function Install-Qaac {
    # The desktop installation uses a private QTfiles64 directory. No MSI is run.
    $release = Get-QaacRelease
    $work = Join-Path $script:TempRoot "qaac"
    $zip = Join-Path $work "qaac.zip"
    Save-DesktopReleaseAsset $release $zip
    Expand-SetupZip $zip (Join-Path $work "package")
    $exe = Get-ChildItem -LiteralPath (Join-Path $work "package") -Recurse -File -Filter "qaac64.exe" |
        Select-Object -First 1
    if (-not $exe) { throw (Get-SetupText "qaac64.exe is missing from the release." "发布包中缺少 qaac64.exe。") }

    $itunes = Join-Path $work "iTunes64Setup.exe"
    Invoke-SetupDownload -Uri "https://www.apple.com/itunes/download/win64" -Destination $itunes | Out-Null
    $runtime = Join-Path $exe.DirectoryName "QTfiles64"
    $destination = Split-Path -Parent $script:ToolPaths.Qaac
    & (Join-Path $script:SetupDirectory "tools\qaac_runtime.ps1") -Itunes $itunes -SevenZip $script:ToolPaths.SevenZip -Runtime $runtime
    if (-not (Get-QaacVersion $exe.FullName)) {
        throw (Get-SetupText "qaac could not load the extracted Apple runtime." "qaac 无法加载提取的 Apple 运行库。")
    }
    foreach ($name in (Get-ChildItem -LiteralPath $runtime -File -Filter "*.dll").Name) {
        Install-ConfiguredFile (Join-Path $runtime $name) (Join-Path $destination "QTfiles64\$name")
    }
    Install-ConfiguredFile $exe.FullName $script:ToolPaths.Qaac
}

function Get-FdkAacLibraryRelease {
    return Get-GitHubLatestTaggedSource `
        -Repository "mstorsjo/fdk-aac" `
        -TagPattern '^v(?<version>[0-9]+(?:\.[0-9]+){1,3})$' `
        -ArchiveBaseName "fdk-aac"
}

function Get-FdkAacLibraryBuildKey {
    param([string]$Version)

    return Get-BuildFingerprint @(
        "fdkaac-library-v2", $script:Architecture, (Get-WindowsComponentRevision "fdkaac-library"), $Version
    )
}

function Get-FdkAacRelease {
    return Get-GitHubLatestTaggedSource `
        -Repository "nu774/fdkaac" `
        -TagPattern '^v(?<version>[0-9]+(?:\.[0-9]+){1,3})$' `
        -ArchiveBaseName "fdkaac"
}

function Get-InstalledFdkAacVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.FdkAac)) {
        return ""
    }

    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $output = (& $script:ToolPaths.FdkAac -h 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    # fdkaac returns 1 after printing its valid help/version banner.
    if ($exitCode -ne 0 -and $exitCode -ne 1) {
        return ""
    }
    $versionLine = $output.Replace("`r", "").Split([char]"`n") |
        Where-Object { $_.TrimStart().StartsWith("fdkaac ", [StringComparison]::OrdinalIgnoreCase) } |
        Select-Object -First 1
    if (-not $versionLine) {
        return ""
    }
    return $versionLine.Trim().Substring("fdkaac ".Length).Trim()
}

function Install-FdkAac {
    param([string]$Version)

    $libraryRelease = Get-FdkAacLibraryRelease
    $prefix = Join-Path $script:TempRoot "fdkaac-prefix"
    $restoredPrefix = Join-Path $script:TempRoot "fdkaac-restored-prefix"
    $libraryArchive = Join-Path $script:NativeToolCacheRoot "fdkaac-library.zip"
    $libraryKey = Get-FdkAacLibraryBuildKey $libraryRelease.Version
    $legacyKeys = @()
    if ((Get-WindowsComponentRevision "fdkaac-library") -eq "1") {
        foreach ($recipe in $script:LegacyBuildRecipeHashes) {
            $legacyKeys += Get-BuildFingerprint @($recipe, "fdkaac-library")
        }
    }
    $pkgConfig = Join-Path $restoredPrefix "lib\pkgconfig\fdk-aac.pc"
    $status = Invoke-BuildArtifactCache "restore" $libraryArchive $libraryKey $restoredPrefix $legacyKeys
    if ($status -in @("hit", "legacy") -and
        (Test-Path -LiteralPath (Join-Path $restoredPrefix "lib\libfdk-aac.a") -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $restoredPrefix "lib\libfdk-xhe-aac.a") -PathType Leaf) -and
        (Test-Path -LiteralPath $pkgConfig -PathType Leaf) -and
        (Select-String -LiteralPath $pkgConfig -Pattern "^Version:\s+$([regex]::Escape($libraryRelease.Version))\s*$" -Quiet)) {
        $prefix = $restoredPrefix
        if ($status -eq "legacy") {
            Invoke-BuildArtifactCache "save" $libraryArchive $libraryKey $prefix | Out-Null
        }
        Write-SetupInfo "Restored FDK-AAC static libraries from the build cache." "已从构建缓存恢复 FDK-AAC 静态库。"
    }

    if ($prefix -ne $restoredPrefix) {
        $archive = Join-Path $script:TempRoot $libraryRelease.Name
        $extracted = Join-Path $script:TempRoot "fdk-aac-extracted"
        Invoke-SetupDownload -Uri $libraryRelease.Uri -Destination $archive | Out-Null
        Expand-SetupZip -Archive $archive -Destination $extracted
        $cmakeFile = Get-ChildItem -LiteralPath $extracted -Filter "CMakeLists.txt" -File -Recurse |
            Where-Object { Test-Path -LiteralPath (Join-Path $_.DirectoryName "fdk-aac.pc.in") -PathType Leaf } |
            Select-Object -First 1
        if ($null -eq $cmakeFile) {
            throw (Get-SetupText "The FDK-AAC library source directory is missing." "未找到 FDK-AAC 库源码目录。")
        }
        $build = Join-Path $script:TempRoot "fdk-aac-build"
        $buildScriptContent = @(
            'set -euo pipefail',
            'source=$1',
            'build=$2',
            'prefix=$3',
            'jobs=$4',
            'cmake -S "$source" -B "$build" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DBUILD_PROGRAMS=OFF -DFDK_AAC_INSTALL_CMAKE_CONFIG_MODULE=OFF -DFDK_AAC_INSTALL_PKGCONFIG_MODULE=ON -DCMAKE_INSTALL_LIBDIR=lib -DCMAKE_INSTALL_PREFIX="$prefix"',
            'cmake --build "$build" --parallel "$jobs"',
            'cmake --install "$build"',
            'sed -i ''s|^prefix=.*|prefix=${pcfiledir}/../..|'' "$prefix"/lib/pkgconfig/fdk*.pc'
        ) -join "`n"
        $buildScript = Write-SetupTempScript -Name "build-fdk-aac-library.sh" -Content $buildScriptContent
        Invoke-SetupBuildCommand `
            -DisplayName "FDK-AAC and xHE-AAC static libraries" `
            -FilePath $script:ToolPaths.Msys2Bash `
            -Arguments @(
                (ConvertTo-Msys2Path $buildScript),
                (ConvertTo-Msys2Path $cmakeFile.Directory.FullName),
                (ConvertTo-Msys2Path $build),
                (ConvertTo-Msys2Path $prefix),
                [string]$script:BuildJobs
            )
        Invoke-BuildArtifactCache "save" $libraryArchive $libraryKey $prefix | Out-Null
    }

    $cliRelease = Get-FdkAacRelease
    $cliArchive = Join-Path $script:TempRoot $cliRelease.Name
    $cliExtracted = Join-Path $script:TempRoot "fdkaac-extracted"
    Invoke-SetupDownload -Uri $cliRelease.Uri -Destination $cliArchive | Out-Null
    Expand-SetupZip -Archive $cliArchive -Destination $cliExtracted
    $cliConfigure = Get-ChildItem -LiteralPath $cliExtracted -Filter "configure.ac" -File -Recurse |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.DirectoryName "src") -PathType Container } |
        Select-Object -First 1
    if ($null -eq $cliConfigure) {
        throw (Get-SetupText "The fdkaac source directory is missing." "未找到 fdkaac 源码目录。")
    }
    $linkFlags = if ($script:IsArm64) { "-static" } else { "-static -static-libgcc" }
    $cliScriptContent = @(
        'set -euo pipefail',
        'cd "$1"',
        'prefix=$2',
        'jobs=$3',
        'autoreconf -fi',
        ('PKG_CONFIG_PATH="$prefix/lib/pkgconfig" LDFLAGS="' + $linkFlags + '" ./configure --host=' + $script:MingwHost +
            ' --prefix="$prefix" --disable-dependency-tracking --disable-shared --enable-static'),
        'make -j"$jobs"'
    ) -join "`n"
    $cliScript = Write-SetupTempScript -Name "build-fdkaac.sh" -Content $cliScriptContent
    Invoke-SetupBuildCommand `
        -DisplayName "fdkaac static command-line build" `
        -FilePath $script:ToolPaths.Msys2Bash `
        -Arguments @(
            (ConvertTo-Msys2Path $cliScript),
            (ConvertTo-Msys2Path $cliConfigure.Directory.FullName),
            (ConvertTo-Msys2Path $prefix),
            [string]$script:BuildJobs
        )
    $executable = Get-ChildItem -LiteralPath $cliConfigure.Directory.FullName -Filter "fdkaac.exe" -File -Recurse |
        Select-Object -First 1
    if ($null -eq $executable) {
        throw (Get-SetupText "The fdkaac executable is missing after compilation." "编译后未找到 fdkaac 可执行文件。")
    }
    $strip = if ($script:IsArm64) { "llvm-strip.exe" } else { "strip.exe" }
    Invoke-SetupCommand -FilePath (Join-Path $script:ToolPaths.Msys2Root "$script:MsysPrefix\bin\$strip") `
        -Arguments @("--strip-unneeded", $executable.FullName) | Out-Null
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:ToolPaths.FdkAac)) | Out-Null
    Copy-Item -LiteralPath $executable.FullName -Destination $script:ToolPaths.FdkAac -Force
    [IO.File]::WriteAllLines($script:ToolPaths.FdkAacBuildRecord, [string[]]@(
        $libraryRelease.Version, $libraryKey, (Get-FileHash -LiteralPath $script:ToolPaths.FdkAac).Hash
    ), $script:Utf8Encoding)
}

function Test-FdkAac {
    if (-not (Get-InstalledFdkAacVersion) -or
        -not (Test-Path -LiteralPath $script:ToolPaths.FdkAacBuildRecord -PathType Leaf)) {
        return $false
    }
    $expected = (Get-FdkAacLibraryRelease).Version
    $record = [IO.File]::ReadAllLines($script:ToolPaths.FdkAacBuildRecord)
    return ($record.Count -eq 3 -and $record[0] -eq $expected -and
        $record[1] -eq (Get-FdkAacLibraryBuildKey $expected) -and
        $record[2] -eq (Get-FileHash -LiteralPath $script:ToolPaths.FdkAac).Hash)
}

function Install-PackagedLibsndfile {
    param([string]$Version)

    $archive = Join-Path $script:TempRoot "libsndfile-$Version.zip"
    $extracted = Join-Path $script:TempRoot "libsndfile-source"
    $source = Join-Path $extracted "libsndfile-$Version"
    $build = Join-Path $script:TempRoot "libsndfile-build"
    Invoke-SetupDownload -Uri ([Uri]"https://codeload.github.com/libsndfile/libsndfile/zip/refs/tags/$Version") -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $linkFlags = if ($script:IsArm64) { "-static -s" } else { "-static-libgcc -s" }
    $buildScript = Write-SetupTempScript -Name "build-libsndfile.sh" -Content (@(
        'set -euo pipefail',
        ('cmake -S "$1" -B "$2" -G Ninja -DCMAKE_POLICY_VERSION_MINIMUM=3.10 -DCMAKE_BUILD_TYPE=MinSizeRel -DBUILD_SHARED_LIBS=ON -DBUILD_PROGRAMS=OFF -DBUILD_EXAMPLES=OFF -DBUILD_TESTING=OFF -DENABLE_EXTERNAL_LIBS=OFF -DENABLE_MPEG=OFF "-DCMAKE_SHARED_LINKER_FLAGS=' + $linkFlags + '"'),
        'cmake --build "$2" --parallel "$3"'
    ) -join "`n")
    Invoke-SetupBuildCommand `
        -DisplayName "libsndfile with built-in audio formats" `
        -FilePath $script:ToolPaths.Msys2Bash `
        -Arguments @(
            (ConvertTo-Msys2Path $buildScript), (ConvertTo-Msys2Path $source),
            (ConvertTo-Msys2Path $build), [string]$script:BuildJobs
        )
    [IO.Directory]::CreateDirectory($script:LibsndfileDirectory) | Out-Null
    Copy-Item -LiteralPath (Join-Path $source "COPYING") -Destination $script:LibsndfileDirectory -Force
    Copy-Item -LiteralPath (Join-Path $build "libsndfile.dll") -Destination $script:ToolPaths.PackagedLibsndfile -Force
}

function Get-LibudfreadVersion {
    $index = Get-SetupTextFromUri "https://download.videolan.org/pub/videolan/libudfread/" "libudfread-index.html"
    $version = [regex]::Matches($index, 'href="libudfread-(\d+\.\d+\.\d+)\.tar\.xz"') |
        ForEach-Object { [version]$_.Groups[1].Value } | Sort-Object -Descending | Select-Object -First 1
    if (-not $version) {
        throw (Get-SetupText "No stable libudfread release found." "未找到 libudfread 稳定版。")
    }
    return $version.ToString()
}

function Get-InstalledLibudfreadVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.Libudfread) -or
        -not (Test-Path -LiteralPath $script:ToolPaths.LibudfreadLicense -PathType Leaf) -or
        -not (Test-Path -LiteralPath $script:ToolPaths.LibudfreadVersion -PathType Leaf)) {
        return ""
    }
    return ([IO.File]::ReadAllText($script:ToolPaths.LibudfreadVersion)).Trim()
}

function Install-Libudfread {
    param([string]$Version)

    $name = "libudfread-$Version.tar.xz"
    $uri = "https://download.videolan.org/pub/videolan/libudfread/$name"
    $archive = Join-Path $script:TempRoot $name
    $checksum = Get-SetupTextFromUri "$uri.sha512" "$name.sha512"
    Invoke-SetupDownload -Uri $uri -Destination $archive | Out-Null
    $hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA512).Hash
    if ($hash -ne ($checksum -split '\s+')[0]) {
        throw (Get-SetupText "libudfread SHA-512 mismatch." "libudfread 的 SHA-512 校验失败。")
    }

    $source = Join-Path $script:TempRoot "libudfread-source"
    $build = Join-Path $script:TempRoot "libudfread-build"
    $buildScript = Write-SetupTempScript -Name "build-libudfread.sh" -Content (@(
        'set -euo pipefail',
        'mkdir -p "$2"',
        'tar -xJf "$1" --strip-components=1 -C "$2"',
        'meson setup "$3" "$2" --buildtype=release --default-library=shared --strip -Dc_link_args=-static',
        'meson compile -C "$3" -j "$4"'
    ) -join "`n")
    Invoke-SetupBuildCommand -DisplayName "libudfread" -FilePath $script:ToolPaths.Msys2Bash -Arguments @(
        (ConvertTo-Msys2Path $buildScript), (ConvertTo-Msys2Path $archive),
        (ConvertTo-Msys2Path $source), (ConvertTo-Msys2Path $build), [string]$script:BuildJobs
    )
    $dll = Get-ChildItem -LiteralPath (Join-Path $build "src") -Filter "*udfread*.dll" -File | Select-Object -First 1
    if (-not $dll -or -not (Test-SetupBinary $dll.FullName)) {
        throw (Get-SetupText "Invalid libudfread DLL." "编译所得的 libudfread DLL 无效。")
    }
    Install-ConfiguredFile -Source $dll.FullName -Destination $script:ToolPaths.Libudfread
    Install-ConfiguredFile -Source (Join-Path $source "COPYING") -Destination $script:ToolPaths.LibudfreadLicense
    [IO.File]::WriteAllText($script:ToolPaths.LibudfreadVersion, $Version, $script:Utf8Encoding)
}

function Test-Libudfread {
    if (-not (Get-InstalledLibudfreadVersion)) { return $false }
    try {
        $code = 'import ctypes,sys; lib=ctypes.CDLL(sys.argv[1]); lib.udfread_file_read; lib.udfread_readdir'
        Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @("-c", $code, $script:ToolPaths.Libudfread) | Out-Null
        return $true
    }
    catch {
        return $false
    }
}

function Get-LibassRelease {
    return Get-GitHubLatestTaggedSource `
        -Repository "libass/libass" `
        -TagPattern '^(?<version>[0-9]+(?:\.[0-9]+){1,3})$' `
        -ArchiveBaseName "libass"
}

function Get-InstalledLibassVersion {
    if (-not (Test-SetupBinary $script:ToolPaths.Libass) -or
        -not (Test-Path -LiteralPath $script:ToolPaths.LibassVersion -PathType Leaf)) {
        return ""
    }
    return ([IO.File]::ReadAllText($script:ToolPaths.LibassVersion)).Trim()
}

function Install-Libass {
    param([string]$Version, [switch]$X64Compatibility)

    $destination = if ($X64Compatibility) { Join-Path $script:ToolPaths.VapourSynthRoot "libass-9.dll" } else { $script:ToolPaths.Libass }
    $nativeArm64 = $script:IsArm64 -and -not $X64Compatibility
    $buildName = if ($X64Compatibility) { "libass-x64" } else { "libass" }

    $release = Get-LibassRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "$buildName-extracted"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $mesonFile = Get-ChildItem -LiteralPath $extracted -Filter "meson.build" -File -Recurse |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.DirectoryName "RELEASEVERSION") -PathType Leaf } |
        Select-Object -First 1
    if ($null -eq $mesonFile) {
        throw (Get-SetupText "libass source directory is missing." "未找到 libass 源码目录。")
    }

    $build = Join-Path $script:TempRoot "$buildName-build"
    $runtimeLink = if ($nativeArm64) { "-lc++" } else { "-lstdc++" }
    $linkFlags = if ($nativeArm64) { "-static" } else { "-static -static-libgcc" }
    $buildScriptContent = @(
        'set -euo pipefail',
        'source=$1',
        'build=$2',
        'jobs=$3',
        ('meson setup "$build" "$source" --buildtype=release -Ddefault_library=shared -Dprefer_static=true -Db_lto=true -Dfontconfig=disabled -Ddirectwrite=enabled -Dlibunibreak=enabled -Dasm=enabled -Dtest=disabled -Dcompare=disabled -Dprofile=disabled -Dfuzz=disabled -Dcheckasm=disabled "-Dc_link_args=' +
            $linkFlags + '" -Dc_winlibs=-lkernel32,-luser32,-lgdi32,-lwinspool,-lshell32,-lole32,-loleaut32,-luuid,-lcomdlg32,-ladvapi32,' + $runtimeLink),
        'meson compile -C "$build" -j "$jobs"'
    ) -join "`n"
    $buildScript = Write-SetupTempScript -Name "build-$buildName.sh" -Content $buildScriptContent -X64Toolchain:$X64Compatibility
    Invoke-SetupBuildCommand `
        -DisplayName "libass shared library with static dependencies" `
        -FilePath $script:ToolPaths.Msys2Bash `
        -Arguments @(
            (ConvertTo-Msys2Path $buildScript),
            (ConvertTo-Msys2Path $mesonFile.Directory.FullName),
            (ConvertTo-Msys2Path $build),
            [string]$script:BuildJobs
        )
    $library = Get-ChildItem -LiteralPath $build -Filter "*ass-9.dll" -File -Recurse |
        Select-Object -First 1
    if ($null -eq $library) {
        throw (Get-SetupText "The libass-9 DLL is missing after compilation." "编译后未找到 libass-9 DLL。")
    }
    $strip = if ($nativeArm64) { "clangarm64\bin\llvm-strip.exe" } else { "ucrt64\bin\strip.exe" }
    Invoke-SetupCommand -FilePath (Join-Path $script:ToolPaths.Msys2Root $strip) `
        -Arguments @("--strip-unneeded", $library.FullName) | Out-Null
    $machine = if ($nativeArm64) { 0xaa64 } else { 0x8664 }
    if (-not (Test-SetupBinary $library.FullName $machine)) {
        throw (Get-SetupText "The compiled libass DLL has the wrong architecture." "libass 编译所得的 DLL 架构错误。")
    }
    Install-ConfiguredFile -Source $library.FullName -Destination $destination
    $marker = if ($X64Compatibility) { "$destination.version" } else { $script:ToolPaths.LibassVersion }
    [IO.File]::WriteAllText($marker, $release.Version, $script:Utf8Encoding)
}

function Test-Libass {
    if (-not (Get-InstalledLibassVersion)) {
        return $false
    }
    try {
        $tool = if ($script:IsArm64) { "llvm-objdump.exe" } else { "objdump.exe" }
        $objdump = Join-Path $script:ToolPaths.Msys2Root "$script:MsysPrefix\bin\$tool"
        if (Test-Path -LiteralPath $objdump -PathType Leaf) {
            $imports = Invoke-SetupCommand -FilePath $objdump -Arguments @("-p", $script:ToolPaths.Libass)
            if ($imports -match '(?i)DLL Name:\s+(?:libgcc|libstdc\+\+|libc\+\+|libunwind|libwinpthread|libfreetype|libfribidi|libharfbuzz|libunibreak|libiconv|libintl|libglib|libpcre|libgraphite|libbrotli|libbz2|libpng|zlib)[^\r\n]*\.dll') {
                return $false
            }
        }
        $pythonCode = "import ctypes; ctypes.WinDLL(r'$($script:ToolPaths.Libass)')"
        Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @("-c", $pythonCode) | Out-Null
        return $true
    }
    catch {
        return $false
    }
}
function Get-VapourSynthClassicRelease {
    $cacheKey = "github:vapoursynth-classic:latest-source"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }

    try {
        $releases = @(Get-SetupJsonFromUri `
            -Uri ([Uri]"https://api.github.com/repos/AmusementClub/vapoursynth-classic/releases?per_page=100") `
            -CacheName "vapoursynth-classic-releases.json")
    }
    catch {
        $releases = @(Get-GitHubTagsFromGit -Repository "AmusementClub/vapoursynth-classic" |
            ForEach-Object { [pscustomobject]@{ draft = $false; tag_name = $_ } })
    }
    $candidates = @(
        foreach ($release in $releases) {
            if ([bool]$release.draft) {
                continue
            }
            $tag = ([string]$release.tag_name).Trim()
            $separatorIndex = $tag.IndexOf(".A", [StringComparison]::OrdinalIgnoreCase)
            if (-not $tag.StartsWith("R", [StringComparison]::OrdinalIgnoreCase) -or $separatorIndex -le 1) {
                continue
            }
            $releaseNumber = 0
            $apiNumber = 0
            if (-not [int]::TryParse($tag.Substring(1, $separatorIndex - 1), [ref]$releaseNumber) -or
                -not [int]::TryParse($tag.Substring($separatorIndex + 2), [ref]$apiNumber)) {
                continue
            }
            [pscustomobject]@{
                Version = "$releaseNumber.$apiNumber"
                Tag = $tag
                SortVersion = New-Object Version($releaseNumber, $apiNumber)
                Name = "vapoursynth-classic-$tag-source.zip"
                Uri = [Uri]"https://codeload.github.com/AmusementClub/vapoursynth-classic/zip/refs/tags/$tag"
            }
        }
    )
    if ($candidates.Count -eq 0) {
        throw (Get-SetupText `
            "No x64 vapoursynth-classic release was found." `
            "未找到 vapoursynth-classic 的 x64 发布版本。")
    }
    $result = $candidates | Sort-Object SortVersion -Descending | Select-Object -First 1
    $script:ReleaseCache[$cacheKey] = $result
    return $result
}

function Get-VapourSynthSourceDependencies {
    $cacheKey = "vapoursynth-source-dependencies"
    if ($script:ReleaseCache.Contains($cacheKey)) {
        return $script:ReleaseCache[$cacheKey]
    }
    $dependencies = [ordered]@{}
    # Classic's resize integration uses the upstream v3.0 compatibility branch.
    foreach ($dependency in @(
        @{ Name = "zimg"; Repository = "AmusementClub/zimg"; Ref = "v3.0" },
        @{ Name = "libp2p"; Repository = "sekrit-twc/libp2p"; Ref = "HEAD" }
    )) {
        $repository = $dependency.Repository
        try {
            $commit = Get-SetupJsonFromUri -Uri ([Uri]"https://api.github.com/repos/$repository/commits/$($dependency.Ref)") -CacheName "vapoursynth-$($dependency.Name)-commit.json"
            $sha = [string]$commit.sha
        }
        catch {
            $ref = if ($dependency.Ref -eq "HEAD") { "HEAD" } else { "refs/heads/$($dependency.Ref)" }
            $refs = Invoke-SetupCommand -FilePath $script:ToolPaths.Git `
                -Arguments @("ls-remote", "--exit-code", "https://github.com/$repository.git", $ref)
            $match = [regex]::Match($refs, '(?m)^([0-9a-f]{40})\s')
            if (-not $match.Success) {
                throw
            }
            $sha = $match.Groups[1].Value
        }
        $dependencies[$dependency.Name] = [pscustomobject]@{
            Version = $sha
            Name = "vapoursynth-$($dependency.Name)-$sha.zip"
            Uri = [Uri]"https://codeload.github.com/$repository/zip/$sha"
        }
    }
    foreach ($dependency in @(
        @{ Name = "mimalloc"; Repository = "microsoft/mimalloc" },
        @{ Name = "AviSynthPlus"; Repository = "AviSynth/AviSynthPlus" }
    )) {
        $dependencies[$dependency.Name] = Get-GitHubLatestTaggedSource -Repository $dependency.Repository -TagPattern '^v(?<version>[0-9]+\.[0-9]+\.[0-9]+)$' -ArchiveBaseName "vapoursynth-$($dependency.Name)"
    }
    $script:ReleaseCache[$cacheKey] = $dependencies
    return $dependencies
}

function Get-InstalledVapourSynthClassicVersion {
    $marker = Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth-classic-version.txt"
    foreach ($file in @(
        $marker,
        (Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth-build.json"),
        (Join-Path $script:ToolPaths.VapourSynthRoot "python-runtime.ini"),
        $script:ToolPaths.VsPipe,
        (Join-Path $script:ToolPaths.VapourSynthRoot "VapourSynth.dll"),
        (Join-Path $script:ToolPaths.VapourSynthRoot "VSScript.dll"),
        (Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth64\coreplugins\RemoveGrainVS.dll")
    )) {
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
            return ""
        }
    }
    if (-not (Test-SetupBinary $script:ToolPaths.VsPipe 0x8664) -or
        -not (Test-SetupBinary $script:ToolPaths.VapourSynthPython 0x8664)) {
        return ""
    }
    return ([IO.File]::ReadAllText($marker)).Trim()
}

function Install-VapourSynthCompatibilityPython {
    $version = $script:SelectedPythonRelease.Version
    $python = $script:ToolPaths.VapourSynthPython
    $root = Split-Path -Parent $python
    if (-not (Test-SetupBinary $python 0x8664)) {
        # NuGet supplies the x64 headers and import libraries without registering another system Python.
        $package = Join-Path $script:TempRoot "python-x64.nupkg"
        Invoke-SetupDownload -Uri ([Uri]"https://api.nuget.org/v3-flatcontainer/python/$version/python.$version.nupkg") -Destination $package | Out-Null
        $extracted = Join-Path $script:TempRoot "python-x64"
        Expand-SetupZip -Archive $package -Destination $extracted
        $payload = Join-Path $extracted "tools"
        if (-not (Test-SetupBinary (Join-Path $payload "python.exe") 0x8664)) {
            throw (Get-SetupText "The private VapourSynth Python package is not x64." "VapourSynth 专用 Python 的软件包架构有误。")
        }
        # Install each interpreter version separately so an interrupted upgrade leaves the old VSPipe Python home usable.
        $staged = "$root-$([Guid]::NewGuid().ToString('N'))"
        [IO.Directory]::CreateDirectory((Split-Path -Parent $root)) | Out-Null
        try {
            Copy-Item -LiteralPath $payload -Destination $staged -Recurse
            [IO.Directory]::Move($staged, $root)
        }
        finally {
            if (Test-Path -LiteralPath $staged) {
                Remove-Item -LiteralPath $staged -Recurse -Force
            }
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $root "Lib\site-packages\pip") -PathType Container)) {
        Invoke-SetupCommand -FilePath $python -Arguments @("-I", "-m", "ensurepip", "--upgrade") | Out-Null
    }
    $packages = @("Cython", "setuptools", "wheel", "pefile", "numpy", "Pillow", "PyQt6", "SoundFile")
    $arguments = @("-I", "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:", "--upgrade") + $packages
    if ($script:ProxyAddress -ne "DIRECT") {
        $arguments += @("--proxy", $script:ProxyAddress)
    }
    $displayName = Get-SetupText "VapourSynth x64 Python dependencies" "VapourSynth x64 Python 依赖"
    Invoke-SetupBuildCommand -DisplayName $displayName -FilePath $python -Arguments $arguments
    Update-ManifestComponent "vapoursynth-python" $version "satisfied" -Architecture "AMD64"
}

function Install-VapourSynthClassic {
    param([string]$Version, [string]$Artifacts)

    $buildFromSource = -not $Artifacts
    if ($buildFromSource) {
        $dependencies = Get-VapourSynthSourceDependencies
        $dependencyVersions = [ordered]@{}
        foreach ($name in $dependencies.Keys) {
            $dependencyVersions[$name] = $dependencies[$name].Version
        }
    }
    else {
        $state = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $Artifacts "vapoursynth-build.json") |
            ConvertFrom-Json
        $Version = [string]$state.version
        $dependencyVersions = $state.dependencies
    }
    $dependencyState = Join-Path $script:TempRoot "vapoursynth-dependencies.json"
    [IO.File]::WriteAllText($dependencyState, ($dependencyVersions | ConvertTo-Json), $script:Utf8Encoding)
    $buildArguments = @(
        (Join-Path $script:SetupDirectory "tools\build_vapoursynth_windows.py"),
        "--runtime-root", $script:ToolPaths.VapourSynthRoot,
        "--vspipe-path", $script:ToolPaths.VsPipe,
        "--version", $Version,
        "--dependencies", $dependencyState
    )
    if ($buildFromSource) {
        $release = Get-VapourSynthClassicRelease
        $archive = Join-Path $script:TempRoot $release.Name
        $extracted = Join-Path $script:TempRoot "vapoursynth-classic"
        Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
        Expand-SetupZip -Archive $archive -Destination $extracted
        $source = (Get-ChildItem -LiteralPath $extracted -Directory | Select-Object -First 1).FullName
        foreach ($name in $dependencies.Keys) {
            $dependency = $dependencies[$name]
            $dependencyArchive = Join-Path $script:TempRoot $dependency.Name
            $dependencyExtracted = Join-Path $script:TempRoot "vapoursynth-dependency-$name"
            Invoke-SetupDownload -Uri $dependency.Uri -Destination $dependencyArchive | Out-Null
            Expand-SetupZip -Archive $dependencyArchive -Destination $dependencyExtracted
            $dependencySource = Get-ChildItem -LiteralPath $dependencyExtracted -Directory | Select-Object -First 1
            Copy-Item -LiteralPath $dependencySource.FullName -Destination (Join-Path $source $name) -Recurse
        }
        $Artifacts = Join-Path $script:TempRoot "artifacts-vapoursynth-classic"
        $msbuild = Join-Path (Get-VisualStudioProperty "installationPath") "MSBuild\Current\Bin\MSBuild.exe"
        $buildArguments += @(
            "--source", $source,
            "--msbuild", $msbuild,
            "--cmake", $script:ToolPaths.CMake,
            "--ninja", $script:ToolPaths.Ninja,
            "--jobs", [string]$script:BuildJobs
        )
    }
    $buildArguments += @("--artifacts", $Artifacts)
    $displayName = Get-SetupText "VapourSynth source and system Python module" "VapourSynth 源码及系统 Python 模块"
    $build = {
        Invoke-SetupBuildCommand -DisplayName $displayName -FilePath $script:ToolPaths.VapourSynthPython -Arguments $buildArguments
    }
    if ($buildFromSource) {
        Invoke-VisualStudioBuild $build
    }
    else {
        & $build
    }
}

function Test-VapourSynthClassic {
    $installedVersion = Get-InstalledVapourSynthClassicVersion
    if (-not $installedVersion) {
        return $false
    }
    if ($installedVersion -ne (Get-VapourSynthClassicRelease).Version) {
        return $false
    }
    $dependencies = Get-VapourSynthSourceDependencies
    try {
        $statePath = Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth-build.json"
        $state = Get-Content -Raw -Encoding UTF8 -LiteralPath $statePath | ConvertFrom-Json
        foreach ($name in $dependencies.Keys) {
            if ([string]$state.dependencies.$name -ne [string]$dependencies[$name].Version) {
                return $false
            }
        }
        $escapedStatePath = $statePath.Replace('\', '\\').Replace("'", "\'")
        $pythonCode = "import json,sys,vapoursynth as vs; state=json.load(open('$escapedStatePath',encoding='utf-8-sig')); assert state['python_tag']==sys.implementation.cache_tag; assert state['python_executable'].lower()==sys.executable.lower(); assert hasattr(vs.core,'rgvs'); print(vs.core.version())"
        Invoke-SetupCommand -FilePath $script:ToolPaths.VapourSynthPython -Arguments @("-c", $pythonCode) | Out-Null
        Invoke-SetupCommand -FilePath $script:ToolPaths.VsPipe -Arguments @("--version") | Out-Null
        return $true
    }
    catch {
        return $false
    }
}

function Install-VapourSynthUpstreamComponents {
    $installer = Join-Path $script:SetupDirectory "tools\install_vapoursynth_windows_components.py"
    $libass = $script:ToolPaths.Libass
    $libassVersion = Get-InstalledLibassVersion
    $classicOnArm = $script:IsArm64 -and $VapourSynthRuntime -eq "Classic"
    if ($classicOnArm) {
        Initialize-Msys2X64Compatibility
        $libass = Join-Path $script:ToolPaths.VapourSynthRoot "libass-9.dll"
        if (-not (Test-SetupBinary $libass 0x8664) -or
            -not (Test-Path -LiteralPath "$libass.version" -PathType Leaf) -or
            [IO.File]::ReadAllText("$libass.version") -ne $libassVersion) {
            Install-Libass $libassVersion -X64Compatibility
        }
    }
    $arguments = @(
        $installer,
        "--runtime-root", $script:ToolPaths.VapourSynthRoot,
        "--plugins-dir", $script:ToolPaths.VapourSynthPlugins,
        "--editor-path", $script:ToolPaths.VsEdit,
        "--editor-cache", $script:NativeToolCacheRoot,
        "--libass", $libass,
        "--libass-version", $libassVersion,
        "--work-root", (Join-Path $script:TempRoot "vapoursynth-components"),
        "--msys2-root", $script:ToolPaths.Msys2Root,
        "--seven-zip", $script:ToolPaths.SevenZip,
        "--git", $script:ToolPaths.Git,
        "--jobs", [string]$script:BuildJobs,
        "--language", $script:SelectedLanguage
    )
    if ($script:VisualStudio.Year -eq "2022") {
        $arguments += @("--visual-studio-installation", (Get-VisualStudioProperty "installationPath"))
    }
    $runInstaller = {
        param([string[]]$InstallArguments, [int[]]$AcceptedExitCodes = @(0))
        $env:BLURAYSUBTITLE_GITHUB_TOKEN = $script:GitHubApiToken
        try {
            Invoke-SetupBuildCommand -DisplayName "VapourSynth upstream components" `
                -FilePath $script:ToolPaths.VapourSynthPython -Arguments $InstallArguments -AcceptedExitCodes $AcceptedExitCodes
        }
        finally {
            $env:BLURAYSUBTITLE_GITHUB_TOKEN = $null
        }
    }
    if ($classicOnArm) {
        $arguments += "--windows-on-arm"
    }
    elseif ($Mode -eq "Build") {
        $arguments += "--build-with-vulkan"
    }
    if ($script:BuildCacheRoot) {
        $arguments += @("--build-cache", $script:BuildCacheRoot)
        $msysRequired = 75
        & $runInstaller ($arguments + "--defer-msys2") @(0, $msysRequired)
        if ($LASTEXITCODE -eq $msysRequired) {
            Initialize-SetupBuildToolchain "msys2"
            & $runInstaller $arguments
        }
    }
    else {
        & $runInstaller $arguments
    }
    $statePath = Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth-components.json"
    $state = [IO.File]::ReadAllText($statePath) | ConvertFrom-Json
    $componentArchitecture = if ($classicOnArm) { "AMD64" } else { $script:Architecture }
    foreach ($component in $state.components.PSObject.Properties) {
        Update-ManifestComponent ("vapoursynth-" + $component.Name) $component.Value.ref "satisfied" -Architecture $componentArchitecture
    }
    if ($state.PSObject.Properties["skipped"]) {
        foreach ($component in $state.skipped.PSObject.Properties) {
            Update-ManifestComponent ("vapoursynth-" + $component.Name) "" "skipped" -Reason $component.Value
        }
    }
    $script:Manifest.components.Remove("vapoursynth-tools")
}

function Register-VisualStudioBuildTools {
    $visualStudioEnglishName = "Visual Studio $($script:VisualStudio.Year) C++ Build Tools"
    $visualStudioChineseName = "Visual Studio $($script:VisualStudio.Year) C++ 编译工具"
    if ($Mode -eq "Desktop") {
        $script:DesktopVisualStudio = Find-DesktopVisualStudio
        if ($script:DesktopVisualStudio -and $script:VisualStudio.Year -eq "2026") {
            $visualStudioEnglishName = "Visual Studio Enterprise 2026"
            $visualStudioChineseName = $visualStudioEnglishName
        }
    }
    Register-SetupComponent `
        -Name "visual-studio-build-tools" `
        -EnglishName $visualStudioEnglishName `
        -ChineseName $visualStudioChineseName `
        -GetInstalledVersion { Get-VisualStudioProperty "installationVersion" } `
        -GetAvailableVersion { (Get-LatestVisualStudioRelease).Version } `
        -Install { param($Version) Install-VisualStudioBuildTools $Version } `
        -Verify { $null -ne $script:DesktopVisualStudio -or (Test-VisualStudioBuildTools) } `
        -ReuseInstalled:($Mode -eq "Build" -or $null -ne $script:DesktopVisualStudio)
}

function Register-StageTwoComponents {
    Register-SetupComponent `
        -Name "python" `
        -EnglishName "Python runtime" `
        -ChineseName "Python 运行环境" `
        -GetInstalledVersion { Get-InstalledPythonVersion } `
        -GetAvailableVersion { $script:SelectedPythonRelease.Version } `
        -Install { param($Version) Install-PythonRuntime $Version } `
        -Verify { Test-PythonRuntime }

    Register-SetupComponent `
        -Name "7zip" `
        -EnglishName "7-Zip" `
        -ChineseName "7-Zip" `
        -GetInstalledVersion { Get-InstalledSevenZipVersion } `
        -GetAvailableVersion { (Get-SevenZipRelease).Version } `
        -Install { param($Version) Install-SevenZip $Version } `
        -Verify { Test-SevenZip }

    Register-SetupComponent `
        -Name "python-dependencies" `
        -EnglishName "Python dependencies" `
        -ChineseName "Python 依赖" `
        -GetInstalledVersion { Get-PythonDependenciesVersion } `
        -GetAvailableVersion { "1.0" } `
        -Install { param($Version) Install-PythonDependenciesWithFallback } `
        -Verify { Test-PythonDependencies }

    Register-SetupComponent `
        -Name "git" `
        -EnglishName "Git for Windows" `
        -ChineseName "Git for Windows" `
        -GetInstalledVersion { Get-InstalledGitVersion } `
        -GetAvailableVersion { (Get-GitRelease).Version } `
        -Install { param($Version) Install-Git $Version } `
        -Verify { Test-Git } `
        -ReuseInstalled:($Mode -eq "Build")

    if ($Mode -eq "Desktop") {
        Register-SetupComponent `
            -Name "python-system-path" `
            -EnglishName "Python and pip system PATH" `
            -ChineseName "Python 和 pip 系统 PATH" `
            -GetInstalledVersion { if (Test-PythonMachinePath) { "1.0" } else { "" } } `
            -GetAvailableVersion { "1.0" } `
            -Install { param($Version) Add-PythonToMachinePath } `
            -Verify { Test-PythonMachinePath }

        Register-SetupComponent `
            -Name "git-system-path" `
            -EnglishName "Git system PATH" `
            -ChineseName "Git 系统 PATH" `
            -GetInstalledVersion { if (Test-GitMachinePath) { "1.0" } else { "" } } `
            -GetAvailableVersion { "1.0" } `
            -Install { param($Version) Add-GitToMachinePath } `
            -Verify { Test-GitMachinePath }

        Register-SetupComponent `
            -Name "start-menu-shortcuts" `
            -EnglishName "Python and Git Start menu shortcuts" `
            -ChineseName "Python 和 Git 开始菜单快捷方式" `
            -GetInstalledVersion { if (Test-StartMenuShortcuts) { "1.0" } else { "" } } `
            -GetAvailableVersion { "1.0" } `
            -Install { param($Version) Install-StartMenuShortcuts } `
            -Verify { Test-StartMenuShortcuts }
    }

    Register-VisualStudioBuildTools

    Register-SetupComponent `
        -Name "cmake" `
        -EnglishName "CMake" `
        -ChineseName "CMake" `
        -GetInstalledVersion { Get-InstalledCMakeVersion } `
        -GetAvailableVersion { (Get-CMakeRelease).Version } `
        -Install { param($Version) Install-CMake $Version } `
        -Verify { Test-CMake } `
        -ReuseInstalled:($Mode -eq "Build")

    Register-SetupComponent `
        -Name "ninja" `
        -EnglishName "Ninja" `
        -ChineseName "Ninja" `
        -GetInstalledVersion { Get-InstalledNinjaVersion } `
        -GetAvailableVersion { (Get-NinjaRelease).Version } `
        -Install { param($Version) Install-Ninja $Version } `
        -Verify { Test-Ninja } `
        -ReuseInstalled:($Mode -eq "Build")

    # OpenCC may require a native build on the newest Python or on ARM64.
    Register-SetupComponent `
        -Name "opencc" `
        -EnglishName "OpenCC" `
        -ChineseName "OpenCC" `
        -GetInstalledVersion { Get-PythonPackageVersion "opencc" } `
        -GetAvailableVersion { Get-LatestPythonPackageVersion "opencc" } `
        -Install {
            param($Version)
            $previousPath = $env:PATH
            try {
                $env:PATH = "$(Split-Path -Parent $script:ToolPaths.CMake);$previousPath"
                $arguments = @("-B", (Join-Path $script:SetupDirectory "tools\install_native_opencc.py"),
                    $Version, "--jobs", [string]$script:BuildJobs)
                if ($script:IsArm64 -and $script:BuildCacheRoot) {
                    $arguments += @("--wheel-cache", (Join-Path $script:BuildCacheRoot "opencc.zip"))
                }
                if ($script:ProxyAddress -ne "DIRECT") {
                    $arguments += @("--proxy", $script:ProxyAddress)
                }
                Invoke-SetupBuildCommand -DisplayName "OpenCC" -FilePath (Get-ActivePythonExecutable) -Arguments $arguments
            }
            finally { $env:PATH = $previousPath }
        } `
        -Verify { Test-PythonPackageImport "from opencc import OpenCC; OpenCC('s2twp'); OpenCC('s2hkp')" } `
        -BuildToolchain "msvc"

    Register-SetupComponent `
        -Name "cutlet" `
        -EnglishName "Cutlet" `
        -ChineseName "Cutlet" `
        -GetInstalledVersion {
            if (Get-PythonDependenciesVersion -Distributions $script:CutletDependencies) {
                Get-PythonPackageVersion "cutlet"
            }
        } `
        -GetAvailableVersion { Get-LatestPythonPackageVersion "cutlet" } `
        -Install {
            param($Version)
            $arguments = @("-B", (Join-Path $script:SetupDirectory "tools\install_cutlet.py"), "--cutlet", $Version)
            foreach ($package in $script:CutletDependencies) {
                $arguments += @("--$package", (Get-LatestPythonPackageVersion $package))
            }
            if ($script:BuildCacheRoot) {
                $arguments += @("--wheel-cache", (Join-Path $script:BuildCacheRoot "cutlet.zip"))
            }
            if ($script:ProxyAddress -ne "DIRECT") {
                $arguments += @("--proxy", $script:ProxyAddress)
            }
            Invoke-SetupBuildCommand -DisplayName "Cutlet" -FilePath (Get-ActivePythonExecutable) -Arguments $arguments
        } `
        -Verify { Test-PythonPackageImport "from cutlet import Cutlet; from cutlet.cutlet import load_exceptions; load_exceptions()" } `
        -BuildToolchain "msvc"

    if (-not $script:IsArm64) {
        Register-SetupComponent `
            -Name "nasm" `
            -EnglishName "NASM" `
            -ChineseName "NASM" `
            -GetInstalledVersion { Get-InstalledNasmVersion } `
            -GetAvailableVersion { (Get-LatestNasmRelease).Version } `
            -Install { param($Version) Install-Nasm $Version } `
            -Verify { Test-Nasm } `
            -ReuseInstalled:($Mode -eq "Build")
    }

    Register-SetupComponent `
        -Name "msys2" `
        -EnglishName "MSYS2 $($script:MsysPrefix.ToUpperInvariant())" `
        -ChineseName "MSYS2 $($script:MsysPrefix.ToUpperInvariant())" `
        -GetInstalledVersion { Get-InstalledMsys2Version } `
        -GetAvailableVersion { Get-SetupText "Latest repository versions" "仓库最新版本" } `
        -Install { param($Version) Install-Msys2 } `
        -Verify { Test-Msys2 } `
        -AlwaysRun

    Register-SetupComponent `
        -Name "msys2-packages" `
        -EnglishName "MSYS2 build packages" `
        -ChineseName "MSYS2 编译依赖包" `
        -GetInstalledVersion { Get-Msys2PackagesVersion } `
        -GetAvailableVersion { Get-SetupText "Latest repository versions" "仓库最新版本" } `
        -Install { param($Version) Install-Msys2Packages $Version } `
        -Verify { Test-Msys2Packages } `
        -AlwaysRun
}

function Register-StageThreeComponents {
    $flacToolchain = if ($script:IsArm64) { "msys2" }
    Register-SetupComponent `
        -Name "ffmpeg" `
        -EnglishName "FFmpeg and FFprobe" `
        -ChineseName "FFmpeg 和 FFprobe" `
        -GetInstalledVersion { Get-InstalledFfmpegVersion } `
        -GetAvailableVersion { (Get-FfmpegRelease).Version } `
        -Install { param($Version) Install-Ffmpeg $Version } `
        -Verify { Test-Ffmpeg } `
        -BuildToolchain "msys2"

    Register-SetupComponent `
        -Name "flac" `
        -EnglishName "FLAC" `
        -ChineseName "FLAC" `
        -GetInstalledVersion { Get-InstalledFlacVersion } `
        -GetAvailableVersion { (Get-FlacRelease).Version } `
        -Install { param($Version) Install-Flac $Version } `
        -Verify { Test-Flac } `
        -BuildToolchain $flacToolchain

    Register-SetupComponent `
        -Name "mkvtoolnix" `
        -EnglishName "MKVToolNix" `
        -ChineseName "MKVToolNix" `
        -GetInstalledVersion { Get-InstalledMkvToolNixVersion } `
        -GetAvailableVersion { (Get-MkvToolNixRelease).Version } `
        -Install { param($Version) Install-MkvToolNix $Version } `
        -Verify { Test-MkvToolNix }

    Register-SetupComponent `
        -Name "tsmuxer" `
        -EnglishName "tsMuxeR" `
        -ChineseName "tsMuxeR" `
        -GetInstalledVersion { Get-InstalledTsMuxerVersion } `
        -GetAvailableVersion { (Get-TsMuxerRelease).Version } `
        -Install { param($Version) Install-TsMuxer $Version } `
        -Verify { Test-TsMuxer } `
        -BuildToolchain "msys2"

    Register-SetupComponent `
        -Name "dovi-tool" `
        -EnglishName "dovi_tool" `
        -ChineseName "dovi_tool" `
        -GetInstalledVersion { Get-InstalledDoviToolVersion } `
        -GetAvailableVersion { (Get-DoviToolRelease).Version } `
        -Install { param($Version) Install-DoviTool $Version } `
        -Verify { Test-DoviTool }

    Register-SetupComponent `
        -Name "hdr10plus-tool" `
        -EnglishName "hdr10plus_tool" `
        -ChineseName "hdr10plus_tool" `
        -GetInstalledVersion { Get-InstalledHdr10PlusToolVersion } `
        -GetAvailableVersion { (Get-Hdr10PlusToolRelease).Version } `
        -Install { param($Version) Install-Hdr10PlusTool $Version } `
        -Verify { Test-Hdr10PlusTool }

}
function Register-StageFourComponents {
    $encoderToolchain = if ($script:IsArm64) { "msys2-cmake" } else { "msvc" }
    Register-SetupComponent `
        -Name "x264" `
        -EnglishName "x264 8/10-bit encoder" `
        -ChineseName "x264 8/10-bit 编码器" `
        -GetInstalledVersion { Get-InstalledX264Version } `
        -GetAvailableVersion { (Get-X264Release).Version } `
        -Install { param($Version) Install-X264 $Version } `
        -Verify { Test-X264 } `
        -BuildToolchain "msys2"

    Register-SetupComponent `
        -Name "x265" `
        -EnglishName "x265 8/10/12-bit encoder" `
        -ChineseName "x265 8/10/12-bit 编码器" `
        -GetInstalledVersion { Get-InstalledX265Version } `
        -GetAvailableVersion { (Get-X265Release).Version } `
        -Install {
            param($Version)
            if ($script:IsArm64) { Install-X265 $Version }
            else { Invoke-VisualStudioBuild { Install-X265 $Version } }
        } `
        -Verify { Test-X265 } `
        -BuildToolchain $encoderToolchain

    Register-SetupComponent `
        -Name "svt-av1" `
        -EnglishName "SVT-AV1 encoder" `
        -ChineseName "SVT-AV1 编码器" `
        -GetInstalledVersion { Get-InstalledSvtAv1Version } `
        -GetAvailableVersion { (Get-SvtAv1Release).Version } `
        -Install {
            param($Version)
            if ($script:IsArm64) { Install-SvtAv1 $Version }
            else { Invoke-VisualStudioBuild { Install-SvtAv1 $Version } }
        } `
        -Verify { Test-SvtAv1 } `
        -BuildToolchain $encoderToolchain

    Register-SetupComponent `
        -Name "fdkaac" `
        -EnglishName "FDK-AAC and fdkaac" `
        -ChineseName "FDK-AAC 和 fdkaac" `
        -GetInstalledVersion { Get-InstalledFdkAacVersion } `
        -GetAvailableVersion { (Get-FdkAacRelease).Version } `
        -Install { param($Version) Install-FdkAac $Version } `
        -Verify { Test-FdkAac } `
        -BuildToolchain "msys2"

    if ($Mode -eq "Desktop") {
        Register-SetupComponent `
            -Name "qaac" `
            -EnglishName "qaac and Apple CoreAudioToolbox" `
            -ChineseName "qaac 和 Apple CoreAudioToolbox" `
            -GetInstalledVersion { Get-QaacVersion } `
            -GetAvailableVersion { (Get-QaacRelease).Version } `
            -Install { Install-Qaac } `
            -Verify { [bool](Get-QaacVersion) }
    }

    Register-SetupComponent `
        -Name "libudfread" `
        -EnglishName "libudfread for Blu-ray images" `
        -ChineseName "蓝光镜像读取库 libudfread" `
        -GetInstalledVersion { Get-InstalledLibudfreadVersion } `
        -GetAvailableVersion { Get-LibudfreadVersion } `
        -Install { param($Version) Install-Libudfread $Version } `
        -Verify { Test-Libudfread } `
        -BuildToolchain "msys2"

    Register-SetupComponent `
        -Name "libass" `
        -EnglishName "libass with static dependencies" `
        -ChineseName "静态依赖版 libass" `
        -GetInstalledVersion { Get-InstalledLibassVersion } `
        -GetAvailableVersion { (Get-LibassRelease).Version } `
        -Install { param($Version) Install-Libass $Version } `
        -Verify { Test-Libass } `
        -BuildToolchain "msys2"
}

function Get-InstalledVapourSynthR79Version {
    try {
        $state = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $script:ToolPaths.VapourSynthRoot "vapoursynth-build.json") |
            ConvertFrom-Json
        if ($state.version -eq "79" -and $state.PSObject.Properties["package"]) {
            return "79"
        }
    }
    catch {}
    return ""
}

function Test-VapourSynthR79 {
    try {
        $installer = Join-Path $script:SetupDirectory "tools\install_vapoursynth_r79_windows.py"
        Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @($installer, $script:ToolPaths.VsPipe) | Out-Null
        return $true
    }
    catch {
        return $false
    }
}

function Install-VapourSynthR79 {
    param([string]$Artifacts)

    $arguments = @(
        (Join-Path $script:SetupDirectory "tools\install_vapoursynth_r79_windows.py"),
        $script:ToolPaths.VsPipe,
        "--plugins", $script:ToolPaths.VapourSynthPlugins
    )
    if ($Artifacts) {
        $arguments += @("--artifacts", $Artifacts)
        Invoke-SetupBuildCommand -DisplayName "VapourSynth R79 build cache" -FilePath $script:ToolPaths.Python -Arguments $arguments
        return
    }
    $archive = Join-Path $script:TempRoot "vapoursynth-R79.zip"
    $extracted = Join-Path $script:TempRoot "vapoursynth-R79"
    Invoke-SetupDownload -Uri ([Uri]"https://codeload.github.com/vapoursynth/vapoursynth/zip/refs/tags/R79") -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted
    $arguments += @("--source", (Join-Path $extracted "vapoursynth-R79"))
    if ($script:IsArm64) {
        Initialize-SetupBuildToolchain "msys2"
        $arguments += @("--msys2-root", $script:ToolPaths.Msys2Root, "--jobs", [string]$script:BuildJobs,
            "--artifacts", (Join-Path $script:TempRoot "artifacts-vapoursynth"))
        # The pinned revisions match the R79 Meson ARM64 build, including zimg's submodule.
        $subprojects = Join-Path $extracted "vapoursynth-R79\subprojects"
        $sources = @(
            @{ Repo = "sekrit-twc/libp2p"; Ref = "869fa993041f9f3af7d9ac8b10158920c6ddce66"; Name = "libp2p"; Root = $subprojects },
            @{ Repo = "sekrit-twc/zimg"; Ref = "67e0603271c080e22c8429856dd4a8a56587e61e"; Name = "zimg"; Root = $subprojects },
            @{ Repo = "sekrit-twc/graphengine"; Ref = "cb5b2ce13384ec2491f0c37256ea210034799f69"; Name = "graphengine"; Root = (Join-Path $subprojects "zimg") }
        )
        foreach ($dependency in $sources) {
            $name = $dependency.Name
            $dependencyArchive = Join-Path $script:TempRoot "r79-$name.zip"
            $dependencyTree = Join-Path $script:TempRoot "r79-$name"
            $uri = [Uri]"https://codeload.github.com/$($dependency.Repo)/zip/$($dependency.Ref)"
            Invoke-SetupDownload -Uri $uri -Destination $dependencyArchive | Out-Null
            Expand-SetupZip -Archive $dependencyArchive -Destination $dependencyTree
            $directory = Get-ChildItem -LiteralPath $dependencyTree -Directory | Select-Object -First 1
            $destination = Join-Path $dependency.Root $name
            [IO.Directory]::CreateDirectory($destination) | Out-Null
            Get-ChildItem -LiteralPath $directory.FullName -Force |
                Copy-Item -Destination $destination -Recurse -Force
            $packageFile = Join-Path $subprojects "packagefiles\$name\meson.build"
            if (Test-Path -LiteralPath $packageFile -PathType Leaf) {
                Copy-Item -LiteralPath $packageFile -Destination $destination -Force
            }
        }
    }
    if ($script:ProxyAddress -ne "DIRECT") {
        $arguments += @("--proxy", $script:ProxyAddress)
    }
    Invoke-SetupBuildCommand -DisplayName "VapourSynth R79" -FilePath $script:ToolPaths.Python -Arguments $arguments
}

function Register-StageFiveComponents {
    if ($VapourSynthRuntime -eq "R79") {
        Register-SetupComponent `
            -Name "vapoursynth" `
            -EnglishName "VapourSynth R79" `
            -ChineseName "VapourSynth R79" `
            -GetInstalledVersion { Get-InstalledVapourSynthR79Version } `
            -GetAvailableVersion { "79" } `
            -Install { Install-VapourSynthR79 } `
            -Verify { Test-VapourSynthR79 } `
            -Architecture $script:Architecture
        return
    }

    Register-SetupComponent `
        -Name "vapoursynth-classic" `
        -EnglishName "VapourSynth Classic and system Python module" `
        -ChineseName "VapourSynth Classic 和系统 Python 模块" `
        -GetInstalledVersion { Get-InstalledVapourSynthClassicVersion } `
        -GetAvailableVersion { (Get-VapourSynthClassicRelease).Version } `
        -Install { param($Version) Install-VapourSynthClassic $Version } `
        -Verify { Test-VapourSynthClassic } `
        -Architecture "AMD64" `
        -BuildToolchain "msvc"

}

function Get-MenuOpenCVRelease {
    return Get-GitHubLatestTaggedSource -Repository "opencv/opencv" `
        -TagPattern '^(?<version>[0-9]+\.[0-9]+\.[0-9]+)$' -ArchiveBaseName "opencv"
}

function Install-MenuOpenCV {
    param([string]$Version)

    $release = Get-MenuOpenCVRelease
    $archive = Join-Path $script:TempRoot $release.Name
    $extracted = Join-Path $script:TempRoot "src-ocv"
    $source = Join-Path $extracted "opencv-$Version"
    $buildRoot = Join-Path $script:TempRoot "ocv"
    Invoke-SetupDownload -Uri $release.Uri -Destination $archive | Out-Null
    Expand-SetupZip -Archive $archive -Destination $extracted

    # Both architectures use the compiler for the packaged interpreter, including PythonVista.
    $python = $script:ToolPaths.Python
    $paths = Invoke-SetupCommand -FilePath $python -Arguments @("-I", "-c", @'
import sysconfig
from pathlib import Path
print(Path(sysconfig.get_path('include')).as_posix())
library = Path(sysconfig.get_config_var('LIBDIR')) / sysconfig.get_config_var('LDLIBRARY')
print(library.with_suffix('.lib').as_posix())
'@
    )
    $include, $library = $paths -split '\r?\n'
    $configure = @(
        "-S", $source, "-B", $buildRoot, "-G", "Ninja", "-C", $script:OpenCVProfile,
        "-DCMAKE_POLICY_VERSION_MINIMUM=3.10", "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_C_COMPILER=cl.exe", "-DCMAKE_CXX_COMPILER=cl.exe",
        "-DCMAKE_MAKE_PROGRAM=$($script:ToolPaths.Ninja.Replace('\', '/'))",
        "-DPYTHON3_EXECUTABLE=$($python.Replace('\', '/'))", "-DPYTHON3_LIBRARY=$library", "-DPYTHON3_INCLUDE_DIR=$include",
        "-DBUILD_WITH_STATIC_CRT=OFF", "-DWITH_MSMF=OFF", "-DWITH_DSHOW=OFF", "-DWITH_WIN32UI=OFF"
    )
    if ($CompatibilityWorkDirectory) {
        $configure += @("-DOPENCV_CMAKE_FORCE_MACRO_WIN32_WINNT=ON", "-DOPENCV_CMAKE_MACRO_WIN32_WINNT=0x0601")
    }
    Invoke-VisualStudioBuild {
        Invoke-SetupBuildCommand -DisplayName (Get-SetupText "Configure OpenCV DNN" "配置 OpenCV DNN") `
            -FilePath $script:ToolPaths.CMake -Arguments $configure
        Invoke-SetupBuildCommand -DisplayName (Get-SetupText "Build OpenCV DNN" "编译 OpenCV DNN") `
            -FilePath $script:ToolPaths.CMake -Arguments @("--build", $buildRoot, "--target", "opencv_python3", "--parallel", $script:BuildJobs)
    }
    $modules = @(Get-ChildItem -LiteralPath $buildRoot -Filter "cv2*.pyd" -File -Recurse)
    if ($modules.Count -ne 1) {
        throw (Get-SetupText "Expected one OpenCV Python module." "应生成一个 OpenCV Python 模块。")
    }
    $licenses = foreach ($name in @("LICENSE", "3rdparty/protobuf/LICENSE", "3rdparty/flatbuffers/LICENSE.txt",
            "3rdparty/harfbuzz/COPYING", "3rdparty/zlib/LICENSE", "3rdparty/zlib-ng/LICENSE.md")) {
        [IO.File]::ReadAllText((Join-Path $source $name))
    }
    Install-ConfiguredFile -Source $modules[0].FullName -Destination $script:OpenCVModule
    [IO.File]::WriteAllText($script:OpenCVLicense, ($licenses -join "`r`n`r`n"))
    [IO.File]::WriteAllText($script:OpenCVVersion, $Version)
    [IO.File]::WriteAllText($script:OpenCVRecipeFile, $script:OpenCVRecipe)
}

function Initialize-PackagedOpenCV {
    $flavor = if ($CompatibilityWorkDirectory) { "x64-compat" } else { $script:InstallerArchitecture }
    $directory = Join-Path $script:SetupDirectory "build\windows-runtime\opencv-$flavor"
    $script:OpenCVProfile = Join-Path $script:SetupDirectory "tools\menu_opencv.cmake"
    $script:OpenCVModule = Join-Path $directory "cv2.pyd"
    $script:OpenCVLicense = Join-Path $directory "LICENSE.txt"
    $script:OpenCVVersion = Join-Path $directory "version.txt"
    $script:OpenCVRecipeFile = Join-Path $directory "recipe.txt"
    $abi = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
        "-I", "-c", "import numpy, sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'), numpy.__version__)"
    )
    $script:OpenCVRecipe = Get-BuildFingerprint @(
        $flavor, $abi, (Get-FileHash -LiteralPath $script:OpenCVProfile).Hash, (Get-Command Install-MenuOpenCV).Definition
    )
    Register-SetupComponent `
        -Name "opencv" -EnglishName "OpenCV for menu OCR" -ChineseName "菜单 OCR 用 OpenCV" `
        -GetInstalledVersion {
            if ((Test-Path -LiteralPath $script:OpenCVRecipeFile -PathType Leaf) -and
                [IO.File]::ReadAllText($script:OpenCVRecipeFile) -eq $script:OpenCVRecipe -and
                (Test-Path -LiteralPath $script:OpenCVVersion -PathType Leaf)) {
                [IO.File]::ReadAllText($script:OpenCVVersion).Trim()
            }
        } `
        -GetAvailableVersion { (Get-MenuOpenCVRelease).Version } `
        -Install { param($Version) Install-MenuOpenCV $Version } `
        -Verify {
            if (-not (Test-SetupBinary $script:OpenCVModule) -or -not (Test-Path -LiteralPath $script:OpenCVLicense -PathType Leaf)) {
                return $false
            }
            $verify = @'
import sys
from pathlib import Path
module = Path(sys.argv[1])
sys.path.insert(0, str(module.parent))
import cv2
assert Path(cv2.__file__).samefile(module) and cv2.dnn.readNetFromONNX and not hasattr(cv2, 'VideoCapture')
print(cv2.__version__)
'@
            try {
                $actual = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @("-I", "-c", $verify, $script:OpenCVModule)
                return $actual -eq [IO.File]::ReadAllText($script:OpenCVVersion).Trim()
            }
            catch { return $false }
        } `
        -BuildToolchain "msvc"
    Invoke-SetupComponent $script:RegisteredComponents["opencv"]
}

function Initialize-WindowsCompatibilityPython {
    $release = Get-GitHubLatestReleaseAsset -Repository "adang1345/PythonVista" -AssetPattern '^python\.3\.\d+\.\d+\.nupkg$'
    if ($release.Name -ne "python.$($release.Version).nupkg" -or -not $release.Sha256) {
        throw (Get-SetupText "Invalid PythonVista release or checksum." "PythonVista 发布文件或校验和无效。")
    }
    $installRoot = Join-Path $CompatibilityWorkDirectory "pythonvista-$($release.Version)"
    $python = Join-Path $installRoot "tools\python.exe"
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        $archive = Join-Path $CompatibilityWorkDirectory "downloads\$($release.Name)"
        if (-not (Test-Path -LiteralPath $archive -PathType Leaf) -or
            (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $release.Sha256) {
            $download = Join-Path $script:TempRoot $release.Name
            Invoke-SetupDownload -Uri $release.Uri -FallbackUri $release.DirectUri -Destination $download `
                -Sha256 $release.Sha256 -ExpectedSize $release.Size | Out-Null
            Install-ConfiguredFile -Source $download -Destination $archive
        }
        $staging = Join-Path $script:TempRoot "pythonvista"
        Expand-SetupZip -Archive $archive -Destination $staging
        # Publish python.exe last so that an interrupted copy can be retried.
        $launcher = Join-Path $script:TempRoot "pythonvista-launcher.exe"
        Move-Item -LiteralPath (Join-Path $staging "tools\python.exe") -Destination $launcher
        [IO.Directory]::CreateDirectory($installRoot) | Out-Null
        Get-ChildItem -LiteralPath $staging -Force | Copy-Item -Destination $installRoot -Recurse -Force
        Install-ConfiguredFile -Source $launcher -Destination $python
    }
    $script:ToolPaths.Python = $python
    $script:ToolPaths.PythonRoot = Split-Path -Parent $python
    $script:ToolPaths.PythonScripts = Join-Path $script:ToolPaths.PythonRoot "Scripts"
}

function Invoke-WindowsCompatibilityPackageBuild {
    param([Parameter(Mandatory = $true)][string]$Component)

    $arguments = @(
        "-u", (Join-Path $script:SetupDirectory "tools/build_windows_compat_package.py"),
        "--component", $Component,
        "--work-dir", $CompatibilityWorkDirectory, "--seven-zip", $script:ToolPaths.SevenZip,
        "--msys2-root", $script:ToolPaths.Msys2Root, "--jobs", [string]$script:BuildJobs, "--git", $script:ToolPaths.Git,
        "--language", $script:SelectedLanguage
    )
    $msysRequired = 75
    $displayName = Get-SetupText "Windows x64 compatibility package ($Component)" "Windows x64 兼容包（$Component）"
    try {
        $env:BLURAYSUBTITLE_GITHUB_TOKEN = $script:GitHubApiToken
        if ($Component -notin @("vapoursynth", "mkvtoolnix", "plugins")) {
            Invoke-SetupBuildCommand -DisplayName $displayName -FilePath $script:ToolPaths.Python -Arguments $arguments
            return
        }
        Invoke-SetupBuildCommand -DisplayName $displayName -FilePath $script:ToolPaths.Python `
            -Arguments ($arguments + "--defer-msys2") -AcceptedExitCodes @(0, $msysRequired)
        if ($LASTEXITCODE -eq $msysRequired) {
            Remove-Item Env:BLURAYSUBTITLE_GITHUB_TOKEN -ErrorAction SilentlyContinue
            if ($Component -eq "mkvtoolnix") { Initialize-MkvToolNixBuildToolchain }
            else { Initialize-SetupBuildToolchain "msys2" }
            $env:BLURAYSUBTITLE_GITHUB_TOKEN = $script:GitHubApiToken
            Invoke-SetupBuildCommand -DisplayName $displayName -FilePath $script:ToolPaths.Python -Arguments $arguments
        }
    }
    finally {
        Remove-Item Env:BLURAYSUBTITLE_GITHUB_TOKEN -ErrorAction SilentlyContinue
    }
}

function Get-BdjJdk {
    $homes = @($env:JAVA_HOME)
    foreach ($vendor in @("Microsoft", "Java", "Eclipse Adoptium")) {
        $root = Join-Path $env:ProgramFiles $vendor
        if (Test-Path -LiteralPath $root -PathType Container) {
            $homes += @(Get-ChildItem -LiteralPath $root -Directory | Select-Object -ExpandProperty FullName)
        }
    }
    foreach ($javaDirectory in $homes) {
        if (-not $javaDirectory) { continue }
        $release = Join-Path $javaDirectory "release"
        if ((Test-Path -LiteralPath $release -PathType Leaf) -and
            (Test-SetupBinary (Join-Path $javaDirectory "bin\server\jvm.dll")) -and
            (Test-Path -LiteralPath (Join-Path $javaDirectory "bin\javac.exe") -PathType Leaf) -and
            (Select-String -LiteralPath $release -Pattern '^JAVA_VERSION="(17|21)(\.|")' -Quiet)) {
            return $javaDirectory
        }
    }
}

function Invoke-DesktopPythonBuild {
    param(
        [string]$DisplayName,
        [string[]]$Arguments,
        [switch]$VisualStudio
    )

    $state = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments ($Arguments + "--check")
    if ($state -eq "ready") {
        Write-SetupInfo "Reusing verified {0}." "已校验并复用 {0}。" @($DisplayName)
        return
    }
    $build = {
        Invoke-SetupBuildCommand -DisplayName $DisplayName -FilePath $script:ToolPaths.Python -Arguments $Arguments
    }
    if (-not $VisualStudio) {
        & $build
    }
    elseif (Test-VisualStudioBuildTools) {
        Invoke-VisualStudioBuild $build
    }
}

function Install-BdjJava {
    $javaDirectory = Get-BdjJdk
    if (-not $javaDirectory) {
        Write-SetupInfo "Installing Microsoft OpenJDK 17 for BD-J" "安装 Microsoft OpenJDK 17 以分析 BD-J"
        $manager = Get-Command winget.exe -ErrorAction SilentlyContinue
        if ($manager) {
            & $manager.Source install --exact --id Microsoft.OpenJDK.17 --source winget
        } else {
            # Windows Server and some desktop installations do not include WinGet.
            $arch = if ($script:IsArm64) { "aarch64" } else { "x64" }
            $name = "microsoft-jdk-17-windows-$arch.msi"
            $installer = Join-Path $script:TempRoot $name
            Invoke-SetupDownload -Uri "https://aka.ms/download-jdk/$name" -Destination $installer | Out-Null
            Assert-ValidAuthenticodeSignature $installer
            Invoke-SetupInstaller -FilePath (Join-Path $env:SystemRoot "System32\msiexec.exe") -Arguments @(
                "/i", $installer, "/qn", "/norestart", "ADDLOCAL=FeatureMain"
            )
        }
        $javaDirectory = Get-BdjJdk
        if (-not $javaDirectory) {
            throw (Get-SetupText "Could not find JDK 17 or 21 after installation." "安装后未找到 JDK 17 或 21。")
        }
    }
    Write-SetupInfo "Using Java for BD-J at {0}" "使用 {0} 中的 Java 分析 BD-J" @($javaDirectory)
    $versions = Join-Path (Split-Path -Parent $script:ToolPaths.Mpv) "legal\mpv\versions.json"
    if (-not (Test-Path -LiteralPath $versions -PathType Leaf)) {
        Write-SetupWarning "Install the matching BD-J JARs for your external libbluray." "请为外部 libbluray 安装配套的 BD-J JAR 文件。"
        return
    }
    $version = (Get-Content -LiteralPath $versions -Raw -Encoding UTF8 | ConvertFrom-Json).libbluray
    Invoke-DesktopPythonBuild -DisplayName "libbluray $version BD-J" `
        -Arguments @("-B", "-X", "utf8", (Join-Path $script:SetupDirectory "tools\build_bdj.py"),
                     $version, $javaDirectory)
}

function Invoke-WindowsSetup {
    $windows = Assert-SupportedWindows
    if ($CompatibilityWorkDirectory -and ($Mode -ne "Build" -or $windows.Architecture -ne "AMD64")) {
        throw (Get-SetupText "The compatibility package requires x64 Windows Build mode." "兼容包需要在 x64 Windows 上使用 Build 模式。")
    }
    $script:Architecture = $windows.Architecture
    Initialize-SetupArchitecture $script:Architecture
    Initialize-SetupVisualStudio $windows
    Write-SetupInfo `
        "Supported system detected: $($windows.Family) build $($windows.Build), $($windows.Architecture)." `
        "检测到受支持的系统：$($windows.Family) 内部版本 $($windows.Build)，$($windows.Architecture)。"

    Write-SetupInfo `
        "Parallel compilation workers: $script:BuildJobs" `
        "并行编译线程数：$script:BuildJobs"

    $temporaryDirectory = Initialize-SetupTempRoot
    Write-SetupInfo `
        "Using the system temporary directory: $temporaryDirectory" `
        "使用系统临时目录：$temporaryDirectory"

    $proxyDescription = Get-SystemProxyDescription
    $script:ProxyAddress = $proxyDescription
    Write-SetupInfo `
        "System proxy route: $proxyDescription" `
        "系统代理路由：$proxyDescription"

    if ($CompatibilityWorkDirectory) {
        $CompatibilityWorkDirectory = [IO.Path]::GetFullPath($CompatibilityWorkDirectory)
        $script:ManifestPath = Join-Path $CompatibilityWorkDirectory "environment-manifest.json"
        $script:ToolPaths.Msys2Root = Join-Path $script:TempRoot "msys64"
        $env:BLURAY_MSYS2_ROOT = $script:ToolPaths.Msys2Root
        $script:ToolPaths.Msys2Bash = Join-Path $script:ToolPaths.Msys2Root "usr\bin\bash.exe"
    }
    Initialize-SetupManifest
    # Windows tool recipe hashes used by v3 snapshots with CRLF or LF checkout settings.
    $script:LegacyBuildRecipeHashes = if ($script:IsArm64) {
        @("894d5a109af54d060ba17b68b2392c9745ebce61a854e5190b154e5be7dbd607",
            "ae41e36dcfbb16a4db7fa7cc2bd526530c1e7e99a3d6d5deb69a59614e2b1652")
    }
    else {
        @("6113ac72e0b18f821e4e1dc2161e6a09c9c61dcfa7c536b937f5b7b58df46403",
            "c8465146402b202e74e742727815da12ee9d26ed5f9ecae58d43d1da03ff776a")
    }
    if ($Mode -eq "Build" -and $BuildCacheDirectory) {
        $script:BuildCacheRoot = Join-Path ([IO.Path]::GetFullPath($BuildCacheDirectory)) "artifacts"
        if ($script:IsArm64) {
            $script:BuildCacheRoot = Join-Path $script:BuildCacheRoot "arm64"
        }
        $script:NativeToolCacheRoot = $script:BuildCacheRoot
    }
    if ($CompatibilityWorkDirectory) { Initialize-WindowsCompatibilityPython }
    else { Initialize-PythonRuntimeSelection }
    $script:Manifest.system = [ordered]@{
        family = $windows.Family
        caption = $windows.Caption
        build = $windows.Build
        version = $windows.Version
        installationType = $windows.InstallationType
        architecture = $windows.Architecture
        proxy = $proxyDescription
    }

    $probePath = Join-Path $script:TempRoot "setup-probe.tmp"
    [IO.File]::WriteAllText($probePath, "ok", (New-Object Text.UTF8Encoding($false)))
    if (-not (Test-Path -LiteralPath $probePath -PathType Leaf)) {
        throw (Get-SetupText `
            "Temporary directory write test failed." `
            "临时目录写入测试失败。")
    }

    Register-StageTwoComponents
    Register-StageThreeComponents
    Register-StageFourComponents
    if ($CompatibilityWorkDirectory) {
        Initialize-ConfiguredToolPaths
        foreach ($name in @("python", "python-dependencies", "opencc", "cutlet", "mkvtoolnix", "dovi-tool", "hdr10plus-tool")) {
            $script:RegisteredComponents.Remove($name)
        }
    }
    else { Register-StageFiveComponents }
    $buildTools = @($script:BuildToolchains.Values | ForEach-Object { $_ })
    foreach ($component in $script:RegisteredComponents.Values) {
        # Release lookup needs Git. Packaging needs cl.exe.
        if ($script:BuildCacheRoot -and $component.Name -in $buildTools -and
            $component.Name -notin @("git", "visual-studio-build-tools")) {
            continue
        }
        if ($component.Name -in @("vapoursynth", "vapoursynth-classic")) {
            $script:ToolPaths.VapourSynthPython = $script:ToolPaths.Python
            if ($script:IsArm64 -and $component.Name -eq "vapoursynth-classic") {
                $script:ToolPaths.VapourSynthPython = Join-Path $script:ToolPaths.VapourSynthRoot "python-x64-$($script:SelectedPythonRelease.Version)\python.exe"
                Install-VapourSynthCompatibilityPython
            }
        }
        Invoke-SetupComponent $component
        if ($component.Name -in $buildTools) {
            $script:PreparedBuildTools[$component.Name] = $true
        }
        if ($component.Name -eq "python") {
            Initialize-ConfiguredToolPaths
        }
    }
    $ocrSetup = Join-Path $script:SetupDirectory "tools\install_menu_ocr.py"
    Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @("-B", "-X", "utf8", $ocrSetup, "--models-only")
    $oldVapourSynthComponent = if ($VapourSynthRuntime -eq "R79") { "vapoursynth-classic" } else { "vapoursynth" }
    $script:Manifest.components.Remove($oldVapourSynthComponent)
    if ($VapourSynthRuntime -eq "R79") {
        $script:Manifest.components.Remove("vapoursynth-python")
    }
    else {
        foreach ($classicPlugin in @("eedi3", "misc", "vivtc")) {
            $script:Manifest.components.Remove("vapoursynth-$classicPlugin")
        }
    }
    if ($CompatibilityWorkDirectory) { Invoke-WindowsCompatibilityPackageBuild "python-qt" }
    if ($Mode -eq "Build") { Initialize-PackagedOpenCV }
    # Use the libsndfile version of the interpreter that will run the packaged worker.
    $script:LibsndfileVersion = Invoke-SetupCommand -FilePath $script:ToolPaths.Python -Arguments @(
        "-c", "import soundfile; print(soundfile.__libsndfile_version__)"
    )
    $script:LibsndfileDirectory = Join-Path $script:SetupDirectory "build\windows-runtime\libsndfile-$script:LibsndfileVersion"
    $script:ToolPaths["PackagedLibsndfile"] = Join-Path $script:LibsndfileDirectory "libsndfile_$script:InstallerArchitecture.dll"
    Register-SetupComponent `
        -Name "libsndfile" `
        -EnglishName "Packaged libsndfile" `
        -ChineseName "打包用 libsndfile" `
        -GetInstalledVersion {
            if (Test-Path -LiteralPath $script:ToolPaths.PackagedLibsndfile -PathType Leaf) { $script:LibsndfileVersion }
        } `
        -GetAvailableVersion { $script:LibsndfileVersion } `
        -Install { param($Version) Install-PackagedLibsndfile $Version } `
        -Verify { Test-SetupBinary $script:ToolPaths.PackagedLibsndfile } `
        -BuildToolchain "msys2"
    Invoke-SetupComponent $script:RegisteredComponents["libsndfile"]
    if ($CompatibilityWorkDirectory) {
        foreach ($component in @("vapoursynth", "plugins", "mkvtoolnix", "zsmooth", "vsedit", "rust-tools", "package")) {
            Invoke-WindowsCompatibilityPackageBuild $component
        }
    }
    else {
        Install-VapourSynthUpstreamComponents
        if ($script:SharedFfmpeg) { Install-WindowsMpv }
    }
    if ($Mode -eq "Desktop") {
        Invoke-DesktopPythonBuild -VisualStudio -DisplayName (Get-SetupText "ASS subtitle acceleration" "ASS 字幕加速") `
            -Arguments @("-B", "-X", "utf8", (Join-Path $script:SetupDirectory "tools/build_ass_extension.py"), "--incremental")
    }
    if ($Mode -eq "Build") {
        $script:Manifest.system.python_executable = $script:ToolPaths.Python
        $script:Manifest.system.seven_zip_executable = $script:ToolPaths.SevenZip
    }
    Save-SetupManifest
    if ($InstallJava -and $Mode -eq "Desktop") {
        Install-BdjJava
    }

    if ($script:RestartRequired) {
        Write-SetupWarning `
            "Restart Windows before running the next setup stage." `
            "请重新启动 Windows 后再运行下一阶段。"
    }
}

$exitCode = 0
try {
    Invoke-WindowsSetup
}
catch {
    [Console]::Error.WriteLine("[BluraySubtitle][ERROR] " + $_.Exception.Message)
    $exitCode = 1
}
finally {
    Remove-SetupTempRoot
}

$global:LASTEXITCODE = $exitCode
