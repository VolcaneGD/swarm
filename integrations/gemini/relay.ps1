# Windows PowerShell 5.1 / PowerShell 7. Use a private, trusted local queue.
param(
    [Parameter(Mandatory)][string]$BaseDir,
    [Parameter(Mandatory)][string]$SwarmExe,
    [Parameter(Mandatory)][string]$DataDir,
    [Parameter(Mandatory)][string]$ProjectId,
    [Parameter(Mandatory)][string]$Session,
    [int]$PollMs=500, [int]$HeartbeatSeconds=10, [switch]$Once
)
$ErrorActionPreference='Stop'
$utf8=[Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding=$utf8
foreach($name in 'inbox','outbox','processing','processed','failed','logs','receipts'){
    [void][IO.Directory]::CreateDirectory((Join-Path $BaseDir $name))
}
$lease=[IO.File]::Open("$BaseDir/relay.lock",'OpenOrCreate','ReadWrite','None')
$done=0
$errors=0
$lastBeat=[datetime]::MinValue

function Write-RelayFile($path,$text){
    $tmp="$path.$([guid]::NewGuid()).tmp"
    [IO.File]::WriteAllText($tmp,$text,$utf8)
    if([IO.File]::Exists($path)){[IO.File]::Replace($tmp,$path,[System.Management.Automation.Language.NullString]::Value)}
    else {[IO.File]::Move($tmp,$path)}
}
function Write-RelayEvent($code){
    $script:errors++
    try {[IO.File]::AppendAllText("$BaseDir/logs/relay-errors.log",
        ([datetime]::UtcNow.ToString('o')+' '+$code+[Environment]::NewLine),$utf8)}catch{}
}
function Write-RelayHeartbeat($state){
    if($state -eq 'idle' -and ([datetime]::UtcNow-$lastBeat).TotalSeconds -lt $HeartbeatSeconds){return}
    try {
        $hb=@{version='3';status=$state;pid=$PID;timestamp=[datetime]::UtcNow.ToString('o')
            processed_count=$done;error_count=$errors}
        Write-RelayFile "$BaseDir/heartbeat.json" ($hb|ConvertTo-Json -Compress)
        $script:lastBeat=[datetime]::UtcNow
    }catch{Write-RelayEvent 'HEARTBEAT_WRITE_FAILED'}
}
function Test-RelayRead($item){
    if($item.args -isnot [array] -or $item.args.Count -lt 2){return $false}
    return (($item.args[0..1] -join ' ') -in @('health check','inbox list','inbox status',
      'digest get','board list','thread list','thread get','post list','post get','response list','identity status','rules check'))
}
function Test-RelayExpired($request){
    if(!$request.expires_at){return $false}
    return [datetimeoffset]::Parse($request.expires_at,[Globalization.CultureInfo]::InvariantCulture) -le [datetimeoffset]::UtcNow
}
function Invoke-RelayItem($item,$id,$parent){
    $cli=@('--data-dir',$DataDir)
    if(!$item.no_session){
        $alias=if($item.session){$item.session}else{$Session}
        $cli+=@('--session',$alias)
    }
    if(!$item.no_project){
        $project=if($item.project_id){$item.project_id}else{$ProjectId}
        $cli+=@('--project',$project)
    }
    $cli+=@('--format','json')+$item.args
    $read=Test-RelayRead $item
    for($n=1;$n -le 3;$n++){
        if((Test-RelayExpired $parent) -or (Test-RelayExpired $item)){
            return @{id=$id;exit_code=-2;ok=$false;status='EXPIRED'}
        }
        Write-RelayHeartbeat 'processing'
        $parsed=$null
        $outputText=''
        $exit=-1
        try{
            $lines=& $SwarmExe @cli 2>$null
            $exit=$LASTEXITCODE
            $outputText=($lines|Out-String).Trim()
            $parsed=$outputText|ConvertFrom-Json
        }catch{if($exit -eq 0){$exit=-1}}
        if(!$read -or $n -ge 3 -or $exit -eq 0 -or
            $parsed.error.code -notin @('BUSY','DATABASE_BUSY','DATABASE_LOCKED','LOCKED','TIMEOUT','CONNECTION_ERROR','RUNTIME_BUSY')){break}
        Write-RelayEvent 'RETRY_READ'
        Start-Sleep -Milliseconds (250*$n)
    }
    if($exit -ne 0){Write-RelayEvent 'CLI_FAILED'}
    return [ordered]@{id=$id;timestamp=[datetime]::UtcNow.ToString('o');args=$item.args
        exit_code=$exit;raw_output=$outputText;json=$parsed;attempts=$n}
}
function Invoke-RelayFile($file){
    $path=Join-Path "$BaseDir/processing" $file.Name
    # Claim before invocation. An interrupted write is never replayed on restart.
    try{[IO.File]::Move($file.FullName,$path)}catch{Write-RelayEvent 'CLAIM_FAILED';return}
    $folder='failed'
    $stage='INVALID_REQUEST'
    $out=$null
    $id=$file.BaseName
    try{
        for($i=1;$i -le 4;$i++){
            try{
                $raw=[IO.File]::ReadAllText($path,$utf8)
                $req=$raw|ConvertFrom-Json
                if(!$req){throw 'empty'}
                break
            }catch{if($i -eq 4){throw};Start-Sleep -Milliseconds 200}
        }
        $id=if($req.id){[string]$req.id}else{$file.BaseName}
        if($id -notmatch '^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,159}$' -or $id -match '^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)'){throw 'id'}
        $out="$BaseDir/outbox/$id.result.json"
        $receipt="$BaseDir/receipts/$id.json"
        $sha=[Security.Cryptography.SHA256]::Create()
        try{$digest=[BitConverter]::ToString($sha.ComputeHash($utf8.GetBytes($raw)))}finally{$sha.Dispose()}
        if([IO.File]::Exists($receipt)){
            $stage='REQUEST_ID_CONFLICT'
            $prior=[IO.File]::ReadAllText($receipt,$utf8)|ConvertFrom-Json
            if($prior.digest -ne $digest){throw 'conflict'}
            if(!$prior.result){$stage='OUTCOME_UNKNOWN';throw 'uncertain'}
            $json=$prior.result
        }else{
            if([IO.File]::Exists($out)){$stage='REQUEST_ID_CONFLICT';throw 'legacy id'}
            $batch=$null -ne $req.batch
            if($batch){
                if($req.batch -isnot [array] -or !$req.batch.Count -or $req.args){throw 'batch'}
                foreach($item in $req.batch){
                    if(!(Test-RelayRead $item) -or $item.batch){throw 'read only'}
                    [void](Test-RelayExpired $item)
                }
            }elseif($req.args -isnot [array] -or !$req.args.Count){throw 'args'}
            [void](Test-RelayExpired $req)
            $stage='OUTCOME_UNKNOWN'
            Write-RelayFile $receipt (@{digest=$digest}|ConvertTo-Json -Compress)
            if($batch){
                $idx=0
                $items=@(foreach($item in $req.batch){
                    $idx++
                    $key=if($item.id){$item.id}else{"$id-$idx"}
                    Invoke-RelayItem $item $key $req
                })
                $result=@{id=$id;timestamp=[datetime]::UtcNow.ToString('o');batch=$true;count=$idx;results=$items}
            }else{$result=Invoke-RelayItem $req $id $req}
            $json=$result|ConvertTo-Json -Compress -Depth 64
            Write-RelayFile $receipt (@{digest=$digest;result=$json}|ConvertTo-Json -Compress)
        }
        $stage='OUTPUT_FAILED'
        Write-RelayFile $out $json
        $folder='processed'
        $script:done++
    }catch{
        Write-RelayEvent $stage
        if(!$out -and $file.BaseName -match '^[a-zA-Z0-9_-]+$'){
            $id=$file.BaseName
            $out="$BaseDir/outbox/$id.result.json"
        }
        if($out -and ![IO.File]::Exists($out)){
            try{Write-RelayFile $out (@{id=$id;ok=$false;exit_code=-1;status=$stage}|ConvertTo-Json)}catch{Write-RelayEvent 'OUTPUT_FAILED'}
        }
    }
    try{
        $dest=Join-Path "$BaseDir/$folder" $file.Name
        if([IO.File]::Exists($dest)){$dest="$dest.$([guid]::NewGuid())"}
        [IO.File]::Move($path,$dest)
    }catch{Write-RelayEvent 'ARCHIVE_FAILED'}
    $script:lastBeat=[datetime]::MinValue
}
try{
    do{
        try{
            Write-RelayHeartbeat 'idle'
            foreach($f in Get-ChildItem -LiteralPath "$BaseDir/inbox" -Filter '*.json' -File|Sort-Object Name){
                if($f.Name -notlike '*.tmp*' -and !($f.Attributes -band [IO.FileAttributes]::ReparsePoint)){Invoke-RelayFile $f}
            }
            Write-RelayHeartbeat 'idle'
        }catch{Write-RelayEvent 'LOOP_FAILED'}
        if(!$Once){Start-Sleep -Milliseconds $PollMs}
    }while(!$Once)
}finally{Write-RelayHeartbeat 'stopped';$lease.Dispose()}
