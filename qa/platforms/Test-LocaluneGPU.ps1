# Developer test, run as the normal Localune owner after setup. Does not install drivers.
[CmdletBinding()]
param([switch]$RunInference)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$root=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'AIStation-Desktop'
$modules=Join-Path $PSScriptRoot '..\..\packaging\windows'
foreach ($name in @('NativeWsl','InstallFiles','InstallState','PrivateStore')) {
    Import-Module (Join-Path $modules ($name+'.psm1')) -ErrorAction Stop
}
Assert-StationWindowsHost
if (-not $RunInference) {
    Write-Output 'Ready for explicit QA. No WSL, network or GPU request made.'
    return
}
$report=[ordered]@{system='windows-wsl';status='failed';stage='installation'}
$lease=$null
try {
    Assert-StationNoReparsePath $root
    foreach ($path in @($root,(Join-Path $root 'install-state.json'),(Join-Path $root 'install.lock'))) {
        Assert-StationPrivateAcl $path
    }
    $lease=New-StationFileLease $root
    $state=Read-StationStateFile $lease
    Assert-StationInstallState $state $root
    if ($state.Phase -cne 'ready') { throw 'Finish setup first.' }
    $report.stage='registration'
    $plan=Get-StationImportPlan -State $state -ExpectedRoot $root -Archive (Join-Path $root 'guest.tar') -Inventory @(Get-StationWslRegistrations)
    if ($plan.Kind -cne 'VerifyGuest') { throw 'Expected an existing verified station.' }
    $wsl=Get-StationWslExecutable
    $report.stage='guest'
    $code=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'cuda.py'))
    if ($code -match '[^\x00-\x7f]') { throw 'Expected ASCII source.' }
    Write-Host 'Testing one GPU in your private Localune WSL guest. First download may take several minutes.'
    $raw=$code | & $wsl --distribution $state.Distribution --user station --cd /home/station --exec /usr/lib/ai-station/python/bin/python3 -IBS - --run-station-wsl-cuda
    $result=$LASTEXITCODE
    $evidence=($raw -join '') | ConvertFrom-Json
    if ($evidence.system -cne 'windows-wsl' -or $evidence.stage -cnotmatch '^(platform|gpu|runtime|model|create|start|health|inference|proof|cleanup|done)$') { throw 'Invalid result.' }
    $report.stage=$evidence.stage
    if ($result -ne 0 -or $evidence.status -cne 'passed' -or $evidence.stage -cne 'done' -or
        $evidence.layers -ne 29 -or $evidence.answered -ne $true -or $evidence.visible_cuda_devices -ne 1 -or $evidence.model_mib -lt 550) {
        throw 'No complete proof of inference.'
    }
    $report.status='passed'
    $report.layers=29
    $report.visible_cuda_devices=1
    $report.model_mib=[double]$evidence.model_mib
    $report.answered=$true
} catch {
    Write-Warning ('GPU check failed at stage '+$report.stage+'. See README.md.')
} finally {
    if ($null -ne $lease) { $lease.Stream.Dispose() }
    $file=Join-Path $PSScriptRoot ('Localune-GPU-'+[guid]::NewGuid().ToString('N')+'.json')
    $stream=[IO.File]::Open($file,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try {
        $json=($report | ConvertTo-Json)
        $bytes=[Text.Encoding]::UTF8.GetBytes($json)
        $stream.Write($bytes,0,$bytes.Length)
        Write-Output $json
        Write-Host ("Report saved to "+$file)
    } finally { $stream.Dispose() }
}
if ($report.status -ne 'passed') { exit 1 }
