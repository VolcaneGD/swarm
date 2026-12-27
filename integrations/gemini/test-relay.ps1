param([string]$Relay="$PSScriptRoot/relay.ps1")
$ErrorActionPreference='Stop'
$dir=Join-Path $env:TEMP ("swarm-queue-"+[guid]::NewGuid())
[void][IO.Directory]::CreateDirectory("$dir/inbox")
$stub="$dir/mock.ps1"
@'
$op=$args[8]
Add-Content "$PSScriptRoot/calls" $op
if($op -eq 'post' -or ($op -eq 'health' -and !(Test-Path "$PSScriptRoot/tried"))){
    Set-Content "$PSScriptRoot/tried" 1
    '{"ok":false,"error":{"code":"BUSY"}}'
    exit 6
}
'{"ok":true,"data":{"items":[]}}'
exit 0
'@ | Set-Content -LiteralPath $stub -Encoding UTF8
function Submit-Fixture($name,$json){
    [IO.File]::WriteAllText("$dir/inbox/$name.tmp",$json)
    [IO.File]::Move("$dir/inbox/$name.tmp","$dir/inbox/$name.json")
}
function Run-Fixture {
    & $Relay -Once -BaseDir $dir -SwarmExe $stub -DataDir $dir -Session fixture -ProjectId demo
}
function Assert-Relay($value,$message){if(!$value){throw "$message in $dir"}}
$batch='{"id":"read","batch":[{"args":["health","check"]},{"args":["inbox","list"]},{"args":["digest","get","--since","2026-12-28T00:00:00Z"]}]}'
Submit-Fixture a '{'
Submit-Fixture b $batch
Submit-Fixture c '{"id":"mutate","args":["post","create"]}'
Submit-Fixture d '{"id":"expired","args":["health","check"],"expires_at":"2000-01-01T00:00:00Z"}'
Submit-Fixture e '{"id":"../escape","args":["post","create"]}'
Submit-Fixture f '{"id":"mixed","batch":[{"args":["health","check"]},{"args":["post","create"]}]}'
Run-Fixture
$r=Get-Content "$dir/outbox/read.result.json" -Raw|ConvertFrom-Json
Assert-Relay ($r.count -eq 3 -and $r.results[0].attempts -eq 2 -and $r.results[2].json.ok) 'batch'
Assert-Relay ((Get-Content "$dir/outbox/expired.result.json" -Raw|ConvertFrom-Json).status -eq 'EXPIRED') 'expired'
Assert-Relay ((Get-Content "$dir/outbox/mixed.result.json" -Raw|ConvertFrom-Json).status -eq 'INVALID_REQUEST') 'write in batch'
Assert-Relay (Test-Path "$dir/failed/a.json") 'malformed'
Assert-Relay (Test-Path "$dir/failed/e.json") 'unsafe path'
Submit-Fixture g $batch
Submit-Fixture h '{"id":"mutate","args":["post","create"]}'
Submit-Fixture i '{"id":"mutate","args":["post","edit"]}'
Run-Fixture
Assert-Relay (((Get-Content "$dir/calls") -join ',') -eq 'health,health,inbox,digest,post') 'unexpected replay'
Assert-Relay ((Get-Content "$dir/heartbeat.json" -Raw|ConvertFrom-Json).status -eq 'stopped') 'heartbeat'
Assert-Relay ((Get-Content "$dir/logs/relay-errors.log" -Raw) -match 'REQUEST_ID_CONFLICT') 'conflict'
"PASS $dir"
