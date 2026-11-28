"""PowerShell helper embedded in the legacy Windows audio player."""

WINDOWS_PLAYER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
# Flush the event before playback continues so the UI receives transitions in order.
function Emit([string]$event, [string]$message) {
    [Console]::Out.WriteLine((@{event=$event; message=$message} | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
# The UI synchronizes its audio envelope to the playback cursor in seconds.
function Progress([double]$position) {
    [Console]::Out.WriteLine((@{event='progress'; position_seconds=$position} | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
$reader = $null
$output = $null
$device = $null
$enumerator = $null
$code = 0
try {
    $cfg = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CONFIG_BASE64__')) | ConvertFrom-Json
    # .NET treats a WSL UNC path as remote. Load the installed DLL bytes in memory.
    [void][Reflection.Assembly]::Load([IO.File]::ReadAllBytes($cfg.core))
    [void][Reflection.Assembly]::Load([IO.File]::ReadAllBytes($cfg.wasapi))
    $enumerator = [NAudio.CoreAudioApi.MMDeviceEnumerator]::new()
    if ($cfg.device) {
        try { $device = $enumerator.GetDevice($cfg.device) }
        catch { throw $cfg.messages.unavailable }
        if ($device.State -ne [NAudio.CoreAudioApi.DeviceState]::Active) {
            throw ($cfg.messages.disconnected + $device.FriendlyName + $cfg.messages.check_output)
        }
    } else {
        $device = $enumerator.GetDefaultAudioEndpoint([NAudio.CoreAudioApi.DataFlow]::Render, [NAudio.CoreAudioApi.Role]::Console)
    }
    if ($device.AudioEndpointVolume.Mute) {
        throw ($cfg.messages.muted + $device.FriendlyName)
    }
    if ($device.AudioEndpointVolume.MasterVolumeLevelScalar -eq 0) {
        throw ($cfg.messages.zero_volume + $device.FriendlyName)
    }
    $reader = [NAudio.Wave.WaveFileReader]::new($cfg.path)
    $output = [NAudio.Wave.WasapiOut]::new($device, [NAudio.CoreAudioApi.AudioClientShareMode]::Shared, $true, 200)
    $output.Init($reader)
    $duration = $reader.TotalTime.TotalSeconds
    $cancelled = Test-Path -LiteralPath $cfg.cancel
    $started = $false
    $played = 0.0
    $lastReport = -1.0
    $timer = [Diagnostics.Stopwatch]::StartNew()
    if (-not $cancelled) { $output.Play() }
    while ($output.PlaybackState -eq [NAudio.Wave.PlaybackState]::Playing) {
        if (Test-Path -LiteralPath $cfg.cancel) {
            $cancelled = $true
            $output.Stop()
            break
        }
        $position = $output.GetPosition() / [double]$output.OutputWaveFormat.AverageBytesPerSecond
        $played = [Math]::Max($played, $position)
        if (-not $started -and $played -gt 0) {
            Emit 'started' $device.FriendlyName
            $started = $true
        }
        if ($started -and $timer.Elapsed.TotalSeconds - $lastReport -ge 0.04) {
            Progress $played
            $lastReport = $timer.Elapsed.TotalSeconds
        }
        if ($timer.Elapsed.TotalSeconds -gt $duration + 5) { throw $cfg.messages.stalled }
        Start-Sleep -Milliseconds 20
    }
    if ($cancelled) {
        Emit 'cancelled' 'Reproducao parada.'
    } else {
        if (-not $started -or $played -lt [Math]::Max(0.05, $duration - 0.25)) {
            throw $cfg.messages.stopped
        }
        Emit 'finished' 'Reproducao concluida.'
    }
} catch {
    Emit 'error' $_.Exception.Message
    $code = 1
} finally {
    if ($null -ne $output) { $output.Dispose() }
    if ($null -ne $reader) { $reader.Dispose() }
    if ($null -ne $device) { $device.Dispose() }
    if ($null -ne $enumerator) { $enumerator.Dispose() }
}
exit $code
"""
