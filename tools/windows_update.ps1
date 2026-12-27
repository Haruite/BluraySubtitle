$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$workspace = [IO.Path]::GetFullPath($PSScriptRoot)
$install = [IO.Directory]::GetParent($workspace).FullName
$plan = Get-Content -LiteralPath (Join-Path $workspace 'update.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$runtime = Join-Path $install '_internal'
$archive = Join-Path $workspace 'package.7z'
$unpacked = Join-Path $workspace 'unpacked'
$previous = Join-Path $workspace 'previous'
$moves = [Collections.Generic.Stack[hashtable]]::new()

function Assert-PlainTree([string]$Path) {
    $pending = [Collections.Generic.Stack[IO.FileSystemInfo]]::new()
    $pending.Push((Get-Item -LiteralPath $Path -Force))
    while ($pending.Count -gt 0) {
        $entry = $pending.Pop()
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw $plan.unsafePath
        }
        if ($entry -is [IO.DirectoryInfo]) {
            foreach ($child in Get-ChildItem -LiteralPath $entry.FullName -Force) {
                $pending.Push($child)
            }
        }
    }
}

function Get-PackageHash([string]$Path) {
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try {
            return [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '')
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha256.Dispose()
    }
}

function Copy-InternalPreferences {
    if ($null -eq $plan.configDirectory) { return }
    $source = [IO.Path]::GetFullPath((Join-Path $runtime $plan.configDirectory))
    $target = [IO.Path]::GetFullPath((Join-Path $nextRuntime $plan.configDirectory))
    if (($source -ne $runtime -and -not $source.StartsWith("$runtime\", [StringComparison]::OrdinalIgnoreCase)) -or
        ($target -ne $nextRuntime -and -not $target.StartsWith("$nextRuntime\", [StringComparison]::OrdinalIgnoreCase))) {
        throw $plan.unsafePath
    }
    foreach ($name in @('config.json', 'logs', 'mpv', 'languages')) {
        $from = Join-Path $source $name
        if (Test-Path -LiteralPath $from) {
            $to = Join-Path $target $name
            if (Test-Path -LiteralPath $to) { throw $plan.invalidPackage }
            [void][IO.Directory]::CreateDirectory($target)
            Copy-Item -LiteralPath $from -Destination $to -Recurse
        }
    }
}

function Get-UpdateFileUsers([string]$Path) {
    # Restart Manager takes file paths, not directories. Register the affected
    # files together and never ask it to shut down or restart a process.
    if (-not ('UpdateFileUsers' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class UpdateFileUsers {
    // RM_PROCESS_INFO from RestartManager.h, including the RM_UNIQUE_PROCESS prefix.
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct Entry {
        public int ProcessId;
        public System.Runtime.InteropServices.ComTypes.FILETIME StartTime;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string Application;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] public string Service;
        public uint Type, Status, SessionId, Restartable;
    }

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    static extern int RmStartSession(out uint session, uint flags, StringBuilder key);
    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    static extern int RmRegisterResources(uint session, int count, string[] files, int apps,
                                         IntPtr processes, int services, IntPtr names);
    [DllImport("rstrtmgr.dll")]
    static extern int RmGetList(uint session, out uint needed, ref uint count, [Out] Entry[] list, out uint reason);
    [DllImport("rstrtmgr.dll")]
    static extern int RmEndSession(uint session);

    public static Entry[] Find(string[] files) {
        uint session, needed, reason, count = 0;
        if (RmStartSession(out session, 0, new StringBuilder(33)) != 0)
            return null;
        try {
            if (RmRegisterResources(session, files.Length, files, 0, IntPtr.Zero, 0, IntPtr.Zero) != 0)
                return null;
            Entry[] list = null;
            for (int attempt = 0; attempt < 3; ++attempt) {
                int error = RmGetList(session, out needed, ref count, list, out reason);
                if (error == 0) {
                    Array.Resize(ref list, (int)count);
                    return list;
                }
                if (error != 234) // ERROR_MORE_DATA: the process list can change between calls.
                    break;
                count = needed;
                list = new Entry[count];
            }
            return null;
        } finally {
            RmEndSession(session);
        }
    }
}
'@
    }
    $files = if ([IO.Directory]::Exists($Path)) {
        [IO.Directory]::GetFiles($Path, '*', [IO.SearchOption]::AllDirectories)
    } elseif ([IO.File]::Exists($Path)) {
        $Path
    }
    if ($files) { [UpdateFileUsers]::Find([string[]]$files) }
}

function Get-FileUseMessage([string]$FailedPath) {
    # Check only binaries from this installation, including background bridges
    # and bundled tools. Query individual file users only after a move failed.
    $users = @{}
    foreach ($process in Get-Process -ErrorAction SilentlyContinue) {
        $image = $process.Path
        if ($image -and ($image -eq $executable -or $image.StartsWith("$runtime\", [StringComparison]::OrdinalIgnoreCase))) {
            $users[$process.Id] = [IO.Path]::GetFileName($image)
        }
    }
    if ($FailedPath) {
        try {
            foreach ($entry in Get-UpdateFileUsers $FailedPath) {
                if ($entry.ProcessId -ne $PID) { $users[$entry.ProcessId] = $entry.Application }
            }
        } catch {
            # Diagnostics are best effort. Keep the original move error.
        }
    }
    if (-not $users.Count) { return }

    $lines = @($plan.filesInUse)
    foreach ($processId in ($users.Keys | Sort-Object)) {
        $process = try {
            Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $processId" -Property Name, CommandLine
        } catch {
            # A process can exit or deny access to its command line.
            $null
        }
        $name = if ($process.Name) { $process.Name } else { $users[$processId] }
        $line = $plan.fileUser.Replace('{pid}', [string]$processId).Replace('{name}', $name)
        if ($name -eq $plan.executable -and $process.CommandLine -match '(?:^|\s)"?--mcp-bridge"?(?:\s|$)') {
            $line += " - $($plan.mcpBridge)"
        }
        $lines += $line
    }
    return $lines -join "`r`n"
}

function Move-ProgramItem([string]$Source, [string]$Target, [bool]$Directory) {
    try {
        if ($Directory) {
            [IO.Directory]::Move($Source, $Target)
        } else {
            [IO.File]::Move($Source, $Target)
        }
    } catch {
        # Access denied, sharing violation or lock violation during replacement.
        if (($_.Exception.GetBaseException().HResult -band 0xffff) -in 5, 32, 33) {
            $message = Get-FileUseMessage $Source
            if ($message) { throw "$($_.Exception.Message)`r`n`r`n$message" }
        }
        throw
    }
    $moves.Push(@{Source = $Target; Target = $Source; Directory = $Directory})
}

function Undo-ProgramMoves {
    while ($moves.Count -gt 0) {
        $move = $moves.Pop()
        if ($move.Directory) {
            [IO.Directory]::Move($move.Source, $move.Target)
        } else {
            [IO.File]::Move($move.Source, $move.Target)
        }
    }
}

function Start-BluraySubtitle([bool]$CheckStartup) {
    $directory = $install
    if (Test-Path -LiteralPath $plan.workingDirectory -PathType Container) {
        $directory = $plan.workingDirectory
    }
    $startInfo = [Diagnostics.ProcessStartInfo]::new($executable, '--detached-gui')
    $startInfo.WorkingDirectory = $directory
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $process = [Diagnostics.Process]::Start($startInfo)
    try {
        if ($CheckStartup -and $process.WaitForExit(1500) -and $process.ExitCode -ne 0) {
            throw $plan.restartFailed
        }
    } finally {
        $process.Dispose()
    }
}

function Show-UpdateMessage([string]$Message) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show($Message, $plan.title, 'OK', 'Warning')
}

$safeWorkspace = $false
$restartPrevious = $false
$keepWorkspace = $false
$updated = $false
$mutex = $null
$ownsMutex = $false
$failure = $null
try {
    if ([IO.Path]::GetFileName($workspace) -notlike '.bluraysubtitle-update-*' -or
        ((Get-Item -LiteralPath $workspace -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw $plan.unsafePath
    }
    $safeWorkspace = $true
    if ([IO.Path]::GetFileName($plan.executable) -ne $plan.executable -or
        [IO.Path]::GetExtension($plan.executable) -ne '.exe') {
        throw $plan.unsafePath
    }
    $executable = Join-Path $install $plan.executable
    if ($plan.packageName -cnotin @('BluraySubtitle_windows_x64', 'BluraySubtitle_windows_arm64')) {
        throw $plan.invalidPackage
    }
    $package = Join-Path $unpacked $plan.packageName
    $nextExecutable = Join-Path $package "$($plan.packageName).exe"
    $nextRuntime = Join-Path $package '_internal'

    $mutex = [Threading.Mutex]::new($false, [string]$plan.mutex)
    try {
        $ownsMutex = $mutex.WaitOne(0)
    } catch [Threading.AbandonedMutexException] {
        $ownsMutex = $true
    }
    if (-not $ownsMutex) { throw $plan.busy }
    $parentProcess = Get-Process -Id $plan.pid -ErrorAction SilentlyContinue
    if ($null -ne $parentProcess) { $parentProcess.WaitForExit() }
    $restartPrevious = $true
    Assert-PlainTree $executable
    Assert-PlainTree $runtime
    $inUse = Get-FileUseMessage
    if ($inUse) { throw $inUse }
    if (-not (Test-Path -LiteralPath $plan.sevenZip -PathType Leaf)) {
        throw $plan.extractFailed
    }

    $uri = [Uri]$plan.url
    if ($uri.Scheme -ne 'https' -or $uri.Host -notin @('github.com', 'sbx.mysmy.top')) {
        throw $plan.invalidPackage
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $archive
    if ($plan.sha256 -notmatch '^[0-9a-f]{64}$' -or (Get-PackageHash $archive) -ne $plan.sha256) {
        throw $plan.invalidDigest
    }

    [void][IO.Directory]::CreateDirectory($unpacked)
    $sevenZip = $plan.sevenZip
    & $sevenZip x -y -bso0 -bsp0 "-o$unpacked" -- $archive
    if ($LASTEXITCODE -ne 0) { throw $plan.extractFailed }
    if (-not (Test-Path -LiteralPath $nextExecutable -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $nextRuntime 'build-commit.txt') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $nextRuntime '7z.exe') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $nextRuntime '7z.dll') -PathType Leaf)) {
        throw $plan.invalidPackage
    }

    # All directory moves and removals stay within the resolved installation and staging trees.
    Assert-PlainTree $unpacked
    Copy-InternalPreferences
    [void][IO.Directory]::CreateDirectory($previous)
    Move-ProgramItem $executable (Join-Path $previous $plan.executable) $false
    Move-ProgramItem $runtime (Join-Path $previous '_internal') $true
    Move-ProgramItem $nextRuntime $runtime $true
    Move-ProgramItem $nextExecutable $executable $false
    Start-BluraySubtitle $true
    $updated = $true
} catch {
    $failure = "$($plan.failure)`r`n$($_.Exception.Message)"
    try {
        Undo-ProgramMoves
        if ($restartPrevious) { Start-BluraySubtitle $false }
    } catch {
        $keepWorkspace = $true
        $failure += "`r`n$($_.Exception.Message)`r`n$($plan.backup)"
    }
} finally {
    if ($safeWorkspace -and -not $keepWorkspace) {
        try {
            Assert-PlainTree $workspace
            Remove-Item -LiteralPath $workspace -Recurse -Force
        } catch {
            if ($updated) { $failure = $plan.cleanupFailed }
            $failure += "`r`n$($plan.backup)"
        }
    }
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    if ($null -ne $mutex) { $mutex.Dispose() }
}
if ($failure) {
    Show-UpdateMessage $failure
    exit 1
}
