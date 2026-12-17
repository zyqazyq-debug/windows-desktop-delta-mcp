<#
.SYNOPSIS
Runs a synthetic Windows Desktop Delta walkthrough in a temporary profile. No AI, network server or Python.
.DESCRIPTION
Starts only its own WPF order samples. Windows may show the sample windows briefly. All actions use UI
Automation on the test process. No desktop-wide clicks, keystrokes, clipboard access or focus activation.
Requires 64-bit Windows PowerShell 5.1 or PowerShell 7 and the Windows .NET Framework C# compiler.
#>
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$Exe,
    [switch]$AsJson
)

$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 can bind parameter defaults before PSScriptRoot is available.
if (!$PSBoundParameters.ContainsKey('Exe')) {
    $Exe = Join-Path $PSScriptRoot '..\WindowsDesktopDelta.exe'
}
$exePath = (Resolve-Path -LiteralPath $Exe).ProviderPath
$base = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $base 'csc.exe'
if (!(Test-Path -LiteralPath $compiler -PathType Leaf)) { throw 'The .NET Framework 4.x C# compiler was not found.' }
$template = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot 'OrderLookup.template.json')
$source = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'QueryFixture.cs')).ProviderPath
$parent = (Resolve-Path -LiteralPath ([System.IO.Path]::GetTempPath())).ProviderPath.TrimEnd('\')
$leaf = 'Delta-OrderDemo-' + [guid]::NewGuid().ToString('N')
$folder = Join-Path $parent $leaf
$script:service = $null
$script:sample = $null
$script:sequence = 0
$script:iteration = 0
$taskKey = 'orders.lookup'
$inputs = @{query='SYNTH-QUERY'; number='SYNTH-0027'}
$report = [ordered]@{verified_paths=@(); replay=@(); extra_actions=0; ai_calls=0; transport='stdio'}

function New-DemoProcess([string]$Program, [string]$Arguments, [bool]$Rpc) {
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Hidden
    $info.WorkingDirectory = $folder
    $info.EnvironmentVariables['LOCALAPPDATA'] = $folder
    $info.EnvironmentVariables['TMP'] = $folder
    $info.EnvironmentVariables['TEMP'] = $folder
    $info.FileName = $Program
    $info.Arguments = $Arguments
    if ($Rpc) {
        $info.RedirectStandardInput = $true
        $info.RedirectStandardOutput = $true
        $info.StandardOutputEncoding = [System.Text.UTF8Encoding]::new($false)
    }
    return [System.Diagnostics.Process]::Start($info)
}

function Close-DemoService {
    if ($null -eq $script:service) { return }
    try {
        if (!$script:service.HasExited) {
            $script:service.StandardInput.Close()
            if (!$script:service.WaitForExit(20000)) {
                $script:service.Kill()
                throw 'The isolated MCP process did not exit.'
            }
        }
    } finally {
        $script:service.Dispose()
        $script:service = $null
    }
}

function Send-DemoRequest([string]$Method, [hashtable]$Body, [switch]$Notify) {
    $script:sequence++
    $request = @{jsonrpc='2.0'; method=$Method; params=$Body}
    if (!$Notify) { $request.id = $script:sequence }
    $line = (ConvertTo-Json -InputObject $request -Depth 28 -Compress)
    $script:service.StandardInput.WriteLine($line)
    $script:service.StandardInput.Flush()
    if ($Notify) { return }
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    while ($watch.ElapsedMilliseconds -lt 45000) {
        $pending = $script:service.StandardOutput.ReadLineAsync()
        if (!$pending.Wait([Math]::Max(1, [int](45000 - $watch.ElapsedMilliseconds)))) { break }
        if ($null -eq $pending.Result) { throw "The demo service stopped during $Method." }
        $reply = ConvertFrom-Json -InputObject $pending.Result
        if ($reply.id -ne $script:sequence) { continue }
        if ($reply.error) { throw "MCP request failed ($Method, $($reply.error.code))." }
        return $reply.result
    }
    throw "Timeout waiting for $Method."
}

function Open-DemoService([switch]$Tasks) {
    $arguments = if ($Tasks) { '--mcp --tasks-only' } else { '--mcp' }
    $script:service = New-DemoProcess $exePath $arguments $true
    $null = Send-DemoRequest 'initialize' @{
        protocolVersion='2025-06-18'; capabilities=@{}; clientInfo=@{name='OrderDemo';version='1'}
    }
    Send-DemoRequest 'notifications/initialized' @{} -Notify
}

function Invoke-DemoTool([string]$ToolName, [hashtable]$Values) {
    $result = Send-DemoRequest 'tools/call' @{name=$ToolName; arguments=$Values}
    if ($result.isError -or !$result.structuredContent) { throw "MCP tool failed ($ToolName)." }
    return $result.structuredContent
}

function Close-DemoWindow {
    if ($null -eq $script:sample) { return }
    try {
        if (!$script:sample.HasExited) {
            $null = $script:sample.CloseMainWindow()
            if (!$script:sample.WaitForExit(1200)) {
                $script:sample.Kill()
                $null = $script:sample.WaitForExit(3000)
            }
        }
    } finally {
        $script:sample.Dispose()
        $script:sample = $null
    }
}

function Open-DemoWindow([string]$Mode) {
    Close-DemoWindow
    $script:iteration++
    $name = 'trial-' + $script:iteration
    $script:trialDir = Join-Path $folder $name
    $null = New-Item -ItemType Directory -Path $script:trialDir
    $script:sample = New-DemoProcess $fixture "$name $Mode" $false
    $ready = Join-Path $script:trialDir 'ready'
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    while (!(Test-Path -LiteralPath $ready -PathType Leaf)) {
        if ($script:sample.HasExited -or $watch.ElapsedMilliseconds -gt 12000) { throw "Sample unavailable ($Mode)." }
        Start-Sleep -Milliseconds 60
    }
    $handle = [long](Get-Content -Raw -LiteralPath $ready)
    if ($handle -le 0 -or $script:sample.HasExited) { throw 'No live test window.' }
    return @{pid=$script:sample.Id; hwnd=$handle}
}

function Confirm-DemoEvents([string]$Mode) {
    $seen = @(Get-Content -LiteralPath (Join-Path $script:trialDir 'events.txt'))
    $expected = switch ($Mode) {
        'multi' { 'query,correct' }
        'upgraded' { 'query,correct' }
        'prompt' { 'query,dismiss' }
        default { 'query' }
    }
    if (($seen -join ',') -ne $expected) { throw "Unexpected or repeated action ($Mode)." }
}


$null = New-Item -Path $folder -ItemType Directory
try {
    $fixture = Join-Path $folder 'OrderSample.exe'
    $references = foreach ($assembly in @('WindowsBase','PresentationCore','PresentationFramework','UIAutomationTypes','UIAutomationProvider')) {
        '/r:' + (Join-Path $base "WPF\$assembly.dll")
    }
    $log = & $compiler /nologo /target:winexe "/out:$fixture" /r:System.Xaml.dll @references $source
    if ($LASTEXITCODE -ne 0) { throw ("The synthetic fixture did not compile. " + ($log -join ' ')) }
    if (!$AsJson) { Write-Host 'Discovering sample windows with Windows UI Automation...' }
    Open-DemoService
    $identity = $null
    foreach ($layout in @('home','one','multi','upgraded','empty','prompt','loading')) {
        $mode = if ($layout -eq 'home') { 'one' } else { 'preview-' + $layout }
        $window = Open-DemoWindow $mode
        $context = Invoke-DemoTool 'recipe_context' $window
        if ($context.status -ne 'ready' -or $context.page_id -notmatch '^[0-9a-f]{24}$' -or
            $context.app_id -notmatch '^[0-9a-f]{64}$') { throw "Layout unavailable ($layout)." }
        if (!$identity) { $identity = $context.app_id }
        if ($identity -ne $context.app_id) { throw 'The sample application changed.' }
        $template = $template.Replace("@$layout@", $context.page_id)
    }
    $draft = ConvertFrom-Json -InputObject ($template.Replace('@app_id@', $identity))
    if (!$AsJson) { Write-Host 'Verifying five paths independently...' }
    foreach ($mode in @('one','multi','upgraded','empty','prompt')) {
        $window = Open-DemoWindow $mode
        $uid = [guid]::NewGuid().ToString()
        $result = Invoke-DemoTool 'verify_recipe' ($window + @{
            request_id=$uid; recipe=$draft; verify_path=@($mode); parameters=$inputs; timeout_ms=7500
        })
        if ($result.status -ne 'verified') { throw "Verification stopped ($mode, $($result.reason))." }
        Confirm-DemoEvents $mode
        $report.verified_paths += $mode
        if ($mode -eq 'one') {
            $binding = Invoke-DemoTool 'bind_recipe_variant' @{task_key=$taskKey; verification_request_id=$uid}
            if ($binding.status -ne 'bound') { throw 'Could not register the synthetic task.' }
        }
    }
    Close-DemoWindow
    Close-DemoService
    if (!$AsJson) { Write-Host 'Restarting with only five task tools. Checking retries and safe stops...' }
    Open-DemoService -Tasks
    $tools = Send-DemoRequest 'tools/list' @{}
    if ($tools.tools.Count -ne 5 -or 'run_task' -notin $tools.tools.name) { throw 'Unexpected tool list.' }
    foreach ($mode in @('late','multi','upgraded','empty','prompt','duplicate','unknown')) {
        $window = Open-DemoWindow $mode
        $call = $window + @{request_id=[guid]::NewGuid().ToString(); task_key=$taskKey; parameters=$inputs; timeout_ms=7500}
        $result = Invoke-DemoTool 'run_task' $call
        $expected = switch ($mode) {
            'duplicate' { 'ambiguous_row' }
            'unknown' { 'unknown_branch' }
            default { 'verified' }
        }
        if ($expected -eq 'verified') {
            if ($result.status -ne 'verified') { throw "Run failed ($mode, $($result.reason))." }
            if ($mode -eq 'empty') {
                if ($result.output -or $result.branch_choices[-1].case -ne 'empty') { throw 'Unexpected empty result.' }
            } elseif ($result.output.fields.record -ne $inputs.number -or $result.output.fields.amount -cne '125.40') {
                throw 'Returned the wrong record.'
            }
        } elseif ($result.status -ne 'needs_review' -or $result.reason -ne $expected -or $result.output) {
            throw "Missing stop ($mode, $($result.reason))."
        }
        $repeat = Invoke-DemoTool 'run_task' $call
        if (!$repeat.existing_request -or $repeat.output -or $repeat.status -ne $result.status) {
            throw "Missing receipt on retry ($mode)."
        }
        Confirm-DemoEvents $mode
        $report.replay += [pscustomobject]@{sample=$mode; outcome=$expected; retry=$repeat.next_action}
    }
} finally {
    try {
        Close-DemoWindow
    } finally {
        try {
            Close-DemoService
        } finally {
            $item = Get-Item -LiteralPath $folder -Force
            if ($item.PSIsContainer -and $item.Parent.FullName.TrimEnd('\') -eq $parent -and
                $item.Name -ceq $leaf -and $leaf -match '^Delta-OrderDemo-[0-9a-f]{32}$' -and
                !($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                Remove-Item -LiteralPath $item.FullName -Recurse -Force
            } else {
                throw 'Unexpected temporary path. The demo did not remove it.'
            }
        }
    }
}
if ($AsJson) { ConvertTo-Json -InputObject $report -Depth 6 -Compress }
else {
    $report.replay | Format-Table -AutoSize
    Write-Host 'Passed. Five verified paths, seven replay checks, no duplicate actions.'
}
