# Extract a private runtime from the official installer without running the MSI.
param(
    [Parameter(Mandatory)][string]$Itunes,
    [Parameter(Mandatory)][string]$SevenZip,
    [Parameter(Mandatory)][string]$Runtime
)
$ErrorActionPreference = 'Stop'
$signature = Get-AuthenticodeSignature -FilePath $Itunes
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|,\s*)CN=Apple Inc\.(,|$)') {
    throw "Unexpected iTunes installer signature."
}
$work = Split-Path -Parent $Itunes
& $SevenZip e $Itunes iTunes64.msi "-o$work" -y | Out-Null
if ($LASTEXITCODE) { throw "Could not extract iTunes64.msi." }
# The cabinet uses MSI File keys instead of the installed DLL names.
$installer = New-Object -ComObject WindowsInstaller.Installer
$msi = Join-Path $work "iTunes64.msi"
$db = $installer.OpenDatabase($msi, 0)
$view = $db.OpenView('SELECT `File`, `FileName` FROM `File`')
$view.Execute()
$files = @{}
while ($record = $view.Fetch()) {
    $name = $record.StringData(2).Split('|')[-1]
    if ($name -match '^(CoreAudioToolbox|CoreFoundation|libdispatch|objc|ASL|libicuin|libicuuc|icudt\d+|msvc[pr]\w+|vcruntime\w+)\.dll$') {
        $files[$record.StringData(1)] = $name
    }
}
$view.Close()
if ($files.Values -notcontains "CoreAudioToolbox.dll") {
    throw "iTunes does not contain CoreAudioToolbox."
}
$arguments = @("e", $msi, "-o$work", "-y") + @($files.Keys)
& $SevenZip @arguments | Out-Null
if ($LASTEXITCODE) { throw "Could not extract CoreAudioToolbox." }
[IO.Directory]::CreateDirectory($Runtime) | Out-Null
foreach ($key in $files.Keys) {
    [IO.File]::Copy((Join-Path $work $key), (Join-Path $Runtime $files[$key]), $true)
}
