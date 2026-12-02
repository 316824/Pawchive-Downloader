# Save this script as UTF-8. Console messages are ASCII for PowerShell 5.1.
[CmdletBinding()]
param(
    [ValidateSet('Startup', 'Folder')]
    [string]$Scenario = 'Startup',
    [ValidateRange(15, 180)]
    [int]$RecordSeconds = 45,
    [string]$Serial,
    [string]$AdbPath,
    [string]$OutputRoot,
    [switch]$SelfTest
)

$ErrorActionPreference = 'Stop'
$PackageName = 'org.pawchivedownloader.pawchivedownloader'
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function ConvertTo-NativeArgument {
    param([AllowEmptyString()][string]$Value)
    # Windows CommandLineToArgvW escaping; never interpret arguments as code.
    $builder = New-Object System.Text.StringBuilder
    [void]$builder.Append([char]34)
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq [char]92) { $slashes++; continue }
        if ($character -eq [char]34) {
            [void]$builder.Append([char]92, [int](2 * $slashes + 1))
        } else {
            [void]$builder.Append([char]92, [int]$slashes)
        }
        [void]$builder.Append($character)
        $slashes = 0
    }
    [void]$builder.Append([char]92, [int](2 * $slashes))
    [void]$builder.Append([char]34)
    return $builder.ToString()
}

function Invoke-BoundedProcess {
    param([string]$Program, [string[]]$Arguments, [int]$TimeoutSeconds = 15)
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $Program
    $info.Arguments = (($Arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $Utf8
    $info.StandardErrorEncoding = $Utf8
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { throw 'Could not start the diagnostic command.' }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $timedOut = -not $process.WaitForExit($TimeoutSeconds * 1000)
        if ($timedOut) {
            # Only stop our client command, never the app or the ADB server.
            $process.Kill()
            if (-not $process.WaitForExit(3000)) { throw 'Diagnostic command would not exit.' }
        }
        if (-not $stdout.Wait(3000) -or -not $stderr.Wait(3000)) {
            throw 'Diagnostic command output did not complete.'
        }
        return [pscustomobject]@{
            ExitCode = $process.ExitCode
            TimedOut = $timedOut
            StdOut = $stdout.Result
            StdErr = $stderr.Result
        }
    } finally { $process.Dispose() }
}

function Invoke-Adb {
    param([string[]]$Arguments, [int]$TimeoutSeconds = 15, [switch]$WithoutDevice)
    $allArguments = @()
    if (-not $WithoutDevice) { $allArguments += @('-s', $script:SelectedDevice) }
    $allArguments += $Arguments
    return Invoke-BoundedProcess $script:AdbExecutable $allArguments $TimeoutSeconds
}

function Select-AppCrashBlocks {
    param([string]$Text, [string]$Package)
    $lines = @($Text -split '\r?\n')
    $selected = New-Object 'System.Collections.Generic.SortedSet[int]'
    $packagePattern = [regex]::Escape($Package)
    for ($index = 0; $index -lt $lines.Count; $index++) {
        if ($lines[$index] -notmatch "(?:Cmdline:|Process:|>>>)\s*$packagePattern(?:[\s,:]|$)") { continue }
        $start = $index
        for ($previous = $index - 1; $previous -ge [Math]::Max(0, $index - 12); $previous--) {
            if ($lines[$previous] -match '(?:Cmdline:|Process:)') { break }
            if ($lines[$previous] -match '(?:\*\*\* \*\*\* \*\*\*|FATAL EXCEPTION:)') {
                $start = $previous
                break
            }
        }
        $end = [Math]::Min($lines.Count - 1, $index + 160)
        for ($next = $index + 1; $next -le $end; $next++) {
            if ($lines[$next] -match '(?:\*\*\* \*\*\* \*\*\*|FATAL EXCEPTION:|Cmdline:|Process:)') {
                $end = $next - 1
                break
            }
        }
        for ($entry = $start; $entry -le $end; $entry++) { [void]$selected.Add($entry) }
    }
    if (-not $selected.Count) { return 'No matching Pawchive crash block was found in the recent crash buffer.' }
    return (($selected | ForEach-Object { $lines[$_] }) -join "`r`n")
}

function Save-CommandResult {
    param([string]$Filename, $Result)
    $text = $Result.StdOut
    if ($Result.ExitCode -ne 0) { $text += "`r`n[Diagnostic command exit code: $($Result.ExitCode)]" }
    if ($Result.TimedOut) { $text += "`r`n[Diagnostic command timed out.]" }
    if ($Result.StdErr) { $text += "`r`n[Command diagnostics]`r`n" + $Result.StdErr }
    if ($script:SelectedDevice) { $text = $text.Replace($script:SelectedDevice, '[device]') }
    [System.IO.File]::WriteAllText((Join-Path $script:SessionDirectory $Filename), $text, $Utf8)
}

function Invoke-SelfTest {
    if ((ConvertTo-NativeArgument '') -cne '""') { throw 'Empty argument escaping failed.' }
    if ((ConvertTo-NativeArgument 'two words') -cne '"two words"') { throw 'Space escaping failed.' }
    if ((ConvertTo-NativeArgument 'C:\with space\') -cne '"C:\with space\\"') { throw 'Trailing slash escaping failed.' }
    if ((ConvertTo-NativeArgument 'a"b') -cne '"a\"b"') { throw 'Quote escaping failed.' }
    $sample = "Cmdline: other.package`n12-02 10:00:00.000 F DEBUG: *** *** ***`n12-02 10:00:00.000 F DEBUG: Cmdline: $PackageName`n12-02 10:00:00.001 F DEBUG: #00 pc example`n12-02 10:00:01.000 F DEBUG: *** *** ***`nCmdline: other.package"
    $filtered = Select-AppCrashBlocks $sample $PackageName
    if (-not $filtered.Contains('#00 pc example') -or $filtered.Contains('other.package')) { throw 'Crash filter failed.' }
    $shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $roundTrip = Invoke-BoundedProcess $shell @('-NoProfile', '-NonInteractive', '-Command', '[Console]::Write("argument with spaces")')
    if ($roundTrip.ExitCode -ne 0 -or $roundTrip.StdOut -cne 'argument with spaces') { throw 'Native process argument round trip failed.' }
    $timeout = Invoke-BoundedProcess $shell @('-NoProfile', '-NonInteractive', '-Command', 'Start-Sleep -Seconds 10') 1
    if (-not $timeout.TimedOut) { throw 'Native command timeout failed.' }
    Write-Output 'PASS: PowerShell 5.1 syntax, argument escaping, crash filtering, process output and timeout.'
}

try {
    if ($SelfTest) { Invoke-SelfTest; return }
    if ($AdbPath) {
        if (-not (Test-Path -LiteralPath $AdbPath -PathType Leaf)) { throw 'The supplied AdbPath does not exist.' }
        $script:AdbExecutable = (Resolve-Path -LiteralPath $AdbPath).Path
    } else {
        $candidates = @(
            (Join-Path $PSScriptRoot 'platform-tools\adb.exe'),
            (Join-Path $PSScriptRoot 'adb.exe'),
            (Join-Path (Split-Path -Parent $PSScriptRoot) 'platform-tools\adb.exe')
        )
        $script:AdbExecutable = $null
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                $script:AdbExecutable = (Resolve-Path -LiteralPath $candidate).Path
                break
            }
        }
        if (-not $script:AdbExecutable) {
            $command = Get-Command 'adb.exe' -CommandType Application -ErrorAction SilentlyContinue
            if ($command) { $script:AdbExecutable = $command.Source }
        }
        if (-not $script:AdbExecutable) { throw 'ADB not found. Put the official platform-tools folder beside scripts, or pass -AdbPath. See android/DIAGNOSTICS.md.' }
    }

    $deviceResult = Invoke-Adb @('devices') -WithoutDevice
    if ($deviceResult.TimedOut -or $deviceResult.ExitCode -ne 0) { throw 'ADB could not list devices. Check the USB cable and debugging authorization.' }
    $connected = @()
    foreach ($line in ($deviceResult.StdOut -split '\r?\n')) {
        if ($line -match '^([^\s]+)\s+device\s*$') { $connected += $Matches[1] }
    }
    if ($Serial) {
        if ($connected -notcontains $Serial) { throw 'The selected device is not connected and authorized. Check the phone USB debugging prompt.' }
        $script:SelectedDevice = $Serial
    } elseif ($connected.Count -eq 1) {
        $script:SelectedDevice = $connected[0]
    } elseif ($connected.Count -gt 1) {
        throw 'Multiple devices are connected. Disconnect the others, or explicitly pass -Serial. Device identifiers are not saved in reports.'
    } else { throw 'No authorized Android device found. Unlock the phone, enable USB debugging, and accept its computer authorization prompt.' }

    $packageResult = Invoke-Adb @('shell', 'dumpsys', 'package', $PackageName)
    if ($packageResult.TimedOut -or $packageResult.ExitCode -ne 0 -or $packageResult.StdOut -notmatch 'versionCode=(\d+)') {
        throw 'Pawchive is not installed, or its package information could not be read. This script will not install or remove apps.'
    }
    $versionCode = $Matches[1]
    $versionName = ''
    if ($packageResult.StdOut -match '(?m)^\s*versionName=([^\r\n]+)') { $versionName = $Matches[1].Trim() }
    $currentUser = Invoke-Adb @('shell', 'am', 'get-current-user')
    if ($currentUser.ExitCode -ne 0 -or $currentUser.StdOut.Trim() -notmatch '^\d+$') { throw 'Could not determine the current Android user.' }
    $packageUid = Invoke-Adb @('shell', 'cmd', 'package', 'list', 'packages', '-U', '--user', $currentUser.StdOut.Trim(), $PackageName)
    if ($packageUid.ExitCode -ne 0 -or $packageUid.StdOut -notmatch ('package:' + [regex]::Escape($PackageName) + '\s+uid:(\d+)')) {
        throw 'Could not determine the app UID; refusing to collect unrelated app logs.'
    }
    $appUid = $Matches[1]

    if (-not $OutputRoot) { $OutputRoot = Join-Path $PSScriptRoot 'diagnostics' }
    [void][System.IO.Directory]::CreateDirectory([System.IO.Path]::GetFullPath($OutputRoot))
    $sessionName = 'Pawchive-' + $Scenario + '-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6)
    $script:SessionDirectory = Join-Path ([System.IO.Path]::GetFullPath($OutputRoot)) $sessionName
    [void][System.IO.Directory]::CreateDirectory($script:SessionDirectory)
    $metadata = [ordered]@{
        scenario = $Scenario
        collected_at = (Get-Date -Format 'o')
        reproduction_seconds = $RecordSeconds
        package = $PackageName
        version_name = $versionName
        version_code = $versionCode
        device_identifiers_saved = $false
    }
    foreach ($property in @('ro.product.manufacturer', 'ro.product.model', 'ro.build.version.release', 'ro.build.version.sdk', 'ro.product.cpu.abilist')) {
        $result = Invoke-Adb @('shell', 'getprop', $property)
        $metadata[$property] = if ($result.ExitCode -eq 0 -and -not $result.TimedOut) { $result.StdOut.Trim() } else { 'unavailable' }
    }
    $pageSize = Invoke-Adb @('shell', 'getconf', 'PAGESIZE')
    $metadata['page_size'] = if ($pageSize.ExitCode -eq 0 -and -not $pageSize.TimedOut) { $pageSize.StdOut.Trim() } else { 'unavailable' }
    [System.IO.File]::WriteAllText((Join-Path $script:SessionDirectory 'device-and-build.json'), ($metadata | ConvertTo-Json), $Utf8)

    Write-Host ('Connected. Installed Pawchive version: ' + $versionName + ' (build ' + $versionCode + ').')
    Write-Host 'Do not uninstall the app or clear its data. This script does not change app permissions.'
    if ($Scenario -eq 'Startup') {
        Write-Host 'NOW tap the Pawchive icon on the PHONE and reproduce the startup crash.'
    } else {
        Write-Host 'NOW open Pawchive on the PHONE, choose a save folder, and reproduce the freeze.'
    }
    Write-Host ('Logs will be collected automatically after ' + $RecordSeconds + ' seconds. No keyboard input is needed.')
    for ($second = 0; $second -lt $RecordSeconds; $second++) {
        Write-Progress -Activity 'Reproduce the problem on the phone' -Status (($RecordSeconds - $second).ToString() + ' seconds remaining') -PercentComplete (100 * $second / $RecordSeconds)
        Start-Sleep -Seconds 1
    }
    Write-Progress -Activity 'Reproduce the problem on the phone' -Completed

    $appLog = Invoke-Adb @('logcat', '-d', '-v', 'threadtime', '-t', '2000', ('--uid=' + $appUid))
    Save-CommandResult 'app-logcat.txt' $appLog
    $crashes = Invoke-Adb @('logcat', '-b', 'crash', '-d', '-v', 'threadtime', '-t', '1000')
    $crashes.StdOut = Select-AppCrashBlocks $crashes.StdOut $PackageName
    Save-CommandResult 'crash-logcat.txt' $crashes
    $exitInfo = Invoke-Adb @('shell', 'dumpsys', 'activity', 'exit-info', $PackageName)
    Save-CommandResult 'app-exit-info.txt' $exitInfo
    $lastAnr = Invoke-Adb @('shell', 'dumpsys', 'activity', 'lastanr')
    if ($lastAnr.StdOut -notmatch ('(?:ANR in|Process:)\s*' + [regex]::Escape($PackageName) + '(?:[\s,:]|$)')) {
        $lastAnr.StdOut = 'No matching latest ANR report was found for Pawchive. Reports for other apps were excluded.'
        $lastAnr.StdErr = ''
    }
    Save-CommandResult 'app-last-anr.txt' $lastAnr
    $note = @'
This report is diagnostic evidence, not a fix or a device test pass.
The script did not clear logcat, stop the app, delete app data, install software,
or change app permissions. Device serial numbers were not saved.
Reports may contain folder URIs, artist URLs, file names, timestamps, or snippets
of system thread state. Inspect the files and redact personal details before
sharing. Only recent app logs and matching crash/ANR records were selected.
'@
    [System.IO.File]::WriteAllText((Join-Path $script:SessionDirectory 'READ-BEFORE-SHARING.txt'), $note, $Utf8)
    $archive = $script:SessionDirectory + '.zip'
    Compress-Archive -LiteralPath $script:SessionDirectory -DestinationPath $archive -CompressionLevel Optimal
    Write-Host 'DONE. Inspect and redact private details before sharing this ZIP:'
    Write-Output $archive
} catch {
    Write-Error $_.Exception.Message -ErrorAction Continue
    exit 1
}
