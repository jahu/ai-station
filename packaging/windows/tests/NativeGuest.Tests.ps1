# Launch one harmless PowerShell child through the actual shared transport.
# Import only this module: caller-global imports must not supply dependencies.
$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSScriptRoot '../NativeGuest.psm1') -Force
$folder=Join-Path ([IO.Path]::GetTempPath()) ('station-guest-transport-'+[Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($folder)
$process=$null;$old=$env:WSLENV
try{
 $env:WSLENV='SYNTHETIC_SHOULD_NOT_REACH_GUEST'
 $script='$line=[Console]::ReadLine();[Console]::WriteLine((@{fixture="native-transport";stdin_closed=($null -eq $line);stdin_is_bom=($line -ceq [string][char]0xFEFF);no_forwarding=([string]::IsNullOrEmpty($env:WSLENV));expects_bom=([Console]::InputEncoding.GetPreamble().Length -eq 3);synthetic_marker=($env:WSLENV -ceq "SYNTHETIC_SHOULD_NOT_REACH_GUEST")}|ConvertTo-Json -Compress))'
 $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
 $binary=$(if($PSVersionTable.PSEdition -eq 'Desktop'){'powershell.exe'}elseif([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT){'pwsh.exe'}else{'pwsh'})
 $process=Start-StationWslProcess (Join-Path $PSHOME $binary) @('-NoProfile','-NonInteractive','-EncodedCommand',$encoded) $folder
 $read=$process.StandardOutput.ReadToEndAsync();$errors=$process.StandardError.ReadToEndAsync()
 if(-not $process.WaitForExit(30000)){throw 'The owned harmless transport child did not finish'}
 $body=$read.GetAwaiter().GetResult()|ConvertFrom-Json -ErrorAction Stop
 # WinPS5 may emit first-use module progress as CLIXML on stderr even on
 # success. Like the real waiter, drain it and trust exit status plus framing.
 [void]$errors.GetAwaiter().GetResult()
 Write-Host ('[nativeguestdiag-312f91] exit={0} framing={1} stdinClosed={2} noForwarding={3} syntheticMarker={4} parentExpectsBom={5} childExpectsBom={6} stdinIsBom={7}' -f $process.ExitCode,($body.fixture -ceq 'native-transport'),$body.stdin_closed,$body.no_forwarding,$body.synthetic_marker,([Console]::InputEncoding.GetPreamble().Length -eq 3),$body.expects_bom,$body.stdin_is_bom)
 if($process.ExitCode -ne 0 -or $body.fixture -cne 'native-transport' -or $body.stdin_closed -isnot [bool] -or -not $body.stdin_closed -or $body.no_forwarding -isnot [bool] -or -not $body.no_forwarding) {throw 'Shared transport changed framing, stdin lifetime or guest environment'}
 Write-Output 'PASS shared native transport with actual owned child; no WSL, installer or model was run'
}finally{
 $env:WSLENV=$old
 if($null -ne $process){try{if(-not $process.HasExited){$process.Kill();[void]$process.WaitForExit(10000)}}finally{$process.Dispose()}}
 [IO.Directory]::Delete($folder,$true)
}
