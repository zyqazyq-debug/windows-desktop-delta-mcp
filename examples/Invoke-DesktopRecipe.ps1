[CmdletBinding(DefaultParameterSetName='Run')]
param(
    [Parameter(Mandatory, ParameterSetName='Run')][Parameter(Mandatory, ParameterSetName='Variant')]
    [Parameter(Mandatory, ParameterSetName='Verify')][Parameter(Mandatory, ParameterSetName='Bind')]
    [Parameter(Mandatory, ParameterSetName='Status')][Parameter(Mandatory, ParameterSetName='ReadResult')]
    [guid]$RequestId,
    [Parameter(Mandatory, ParameterSetName='Verify')][ValidateNotNullOrEmpty()][string]$VerifyFile,
    [Parameter(ParameterSetName='Verify')][ValidatePattern('^[A-Za-z][A-Za-z0-9_]{0,47}(,[A-Za-z][A-Za-z0-9_]{0,47})*$')][string]$VerifyPath,
    [Parameter(Mandatory, ParameterSetName='Bind')][ValidateNotNullOrEmpty()][string]$BindTask,
    [Parameter(Mandatory, ParameterSetName='List')][switch]$ListTasks,
    [Parameter(Mandatory, ParameterSetName='Maps')][switch]$ListMaps,
    [Parameter(Mandatory, ParameterSetName='PageMap')]
    [ValidatePattern('^[a-f0-9]{64}$')][string]$MapAppId,
    [Parameter(ParameterSetName='PageMap')]
    [ValidatePattern('^[a-f0-9]{32}$')][string]$MapId,
    [Parameter(ParameterSetName='PageMap')][ValidatePattern('^[a-f0-9]{24}$')][string]$PageId,
    [Parameter(ParameterSetName='PageMap')][switch]$IncludeLabels,
    [Parameter(ParameterSetName='PageMap')][switch]$Review,
    [Parameter(ParameterSetName='PageMap')][switch]$Drafts,
    [Parameter(ParameterSetName='Maps')][Parameter(ParameterSetName='PageMap')]
    [Parameter(ParameterSetName='List')][ValidateRange(0, 2147483647)][int]$Offset = 0,
    [Parameter(ParameterSetName='Maps')][Parameter(ParameterSetName='PageMap')]
    [Parameter(ParameterSetName='List')][ValidateRange(1, 100)][int]$Limit = 20,
    [Parameter(Mandatory, ParameterSetName='Find')][ValidateNotNullOrEmpty()][string]$FindTaskWindows,
    [Parameter(Mandatory, ParameterSetName='Run')][ValidatePattern('^[a-f0-9]{64}$')][string]$RecipeId,
    [Parameter(Mandatory, ParameterSetName='Variant')][ValidateNotNullOrEmpty()][string]$TaskKey,
    [Parameter(ParameterSetName='Variant')][ValidateSet('uia','win32')][string]$Provider = 'uia',
    [Parameter(Mandatory, ParameterSetName='Run')][Parameter(Mandatory, ParameterSetName='Variant')]
    [Parameter(Mandatory, ParameterSetName='ReadResult')][Parameter(Mandatory, ParameterSetName='Verify')]
    [Parameter(ParameterSetName='Find')]
    [ValidateRange(1, 2147483647)][int]$ProcessId,
    [Parameter(Mandatory, ParameterSetName='Run')][Parameter(Mandatory, ParameterSetName='Variant')]
    [Parameter(Mandatory, ParameterSetName='ReadResult')][Parameter(Mandatory, ParameterSetName='Verify')]
    [ValidateRange(1, [long]::MaxValue)][long]$WindowHandle,
    [Parameter(ParameterSetName='ReadResult')][Parameter(ParameterSetName='Verify')]
    [Parameter(ParameterSetName='Run')][Parameter(ParameterSetName='Variant')][hashtable]$Parameters = @{},
    [Parameter(ParameterSetName='ReadResult')][Parameter(ParameterSetName='Verify')]
    [Parameter(ParameterSetName='Run')][Parameter(ParameterSetName='Variant')][string]$ParametersFile,
    [Parameter(ParameterSetName='ReadResult')][Parameter(ParameterSetName='Verify')]
    [Parameter(ParameterSetName='Run')][Parameter(ParameterSetName='Variant')]
    [ValidateRange(0, 10000)][int]$TimeoutMs = 3000,
    [Parameter(Mandatory, ParameterSetName='Status')][switch]$Status,
    [Parameter(Mandatory, ParameterSetName='ReadResult')][switch]$ReadResult,
    [Parameter(ParameterSetName='Variant')][Parameter(ParameterSetName='Status')]
    [Parameter(ParameterSetName='List')][Parameter(ParameterSetName='Find')]
    [Parameter(ParameterSetName='ReadResult')][switch]$TasksOnly,
    [ValidateRange(1, 65535)][int]$Port = 17867,
    [ValidateNotNullOrEmpty()][string]$PairedExe,
    [switch]$AsJson
)

$ErrorActionPreference = 'Stop'
if (($PSBoundParameters.ContainsKey('TasksOnly') -and !$TasksOnly) -or
    ($PSCmdlet.ParameterSetName -eq 'Status' -and !$Status) -or
    ($PSCmdlet.ParameterSetName -eq 'ReadResult' -and !$ReadResult) -or
    ($PSCmdlet.ParameterSetName -eq 'Maps' -and !$ListMaps) -or
    ($PSCmdlet.ParameterSetName -eq 'List' -and !$ListTasks)) {
    throw 'Omit unused switches instead of passing false.'
}
if ($Drafts -and ($PageId -or $IncludeLabels -or $Review -or $Limit -gt 25)) {
    throw 'Drafts takes an application, optional map token and up to 25 items per call.'
}
Add-Type -AssemblyName System.Net.Http
$handler = [System.Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$handler.AllowAutoRedirect = $false
$client = [System.Net.Http.HttpClient]::new($handler)
$client.Timeout = [TimeSpan]::FromMinutes(8)
$client.DefaultRequestHeaders.Accept.ParseAdd('application/json, text/event-stream')
$path = if ($TasksOnly -or $ListTasks -or $FindTaskWindows) { '/tasks/mcp' }
        elseif ($Status -or $ReadResult -or $ListMaps -or $MapAppId) { '/read-only/mcp' }
        else { '/mcp' }
$endpoint = "http://127.0.0.1:$Port$path"

function Send-McpRequest([hashtable]$Body) {
    $bodyText = ConvertTo-Json -InputObject $Body -Depth 16 -Compress
    $content = [System.Net.Http.StringContent]::new($bodyText, [Text.Encoding]::UTF8, 'application/json')
    try {
        $response = $client.PostAsync($endpoint, $content).GetAwaiter().GetResult()
        try {
            if (-not $response.IsSuccessStatusCode) {
                throw "MCP HTTP $([int]$response.StatusCode) at $endpoint"
            }
            if ($response.Headers.Contains('Mcp-Session-Id') -and -not $client.DefaultRequestHeaders.Contains('Mcp-Session-Id')) {
                $client.DefaultRequestHeaders.Add('Mcp-Session-Id', $response.Headers.GetValues('Mcp-Session-Id'))
            }
            $bodyText = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            if ($bodyText) {
                $message = ConvertFrom-Json -InputObject $bodyText
                if ($message.error) { throw "MCP error $($message.error.code): $($message.error.message)" }
                return $message.result
            }
        } finally { $response.Dispose() }
    } finally { $content.Dispose() }
}

function Invoke-RecipeTool([int]$CallId, [string]$Name, [hashtable]$ToolArguments) {
    $result = Send-McpRequest @{jsonrpc='2.0'; id=$CallId; method='tools/call'; params=@{name=$Name; arguments=$ToolArguments}}
    if ($result.isError) { throw $result.content[0].text }
    return $result.structuredContent
}

try {
    $oldOutputEncoding = $null
    if ($AsJson -and [Console]::IsOutputRedirected) {
        $oldOutputEncoding = [Console]::OutputEncoding
        [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    }
    if ($ListMaps) {
        $toolName = 'list_page_maps'
        $arguments = @{offset = $Offset; limit = $Limit}
    } elseif ($MapAppId) {
        $toolName = if ($Drafts) { 'read_workflow_candidates' } else { 'read_page_map' }
        $arguments = @{app_id = $MapAppId.ToLowerInvariant(); offset = $Offset; limit = $Limit}
        if ($MapId) { $arguments.map_id = $MapId.ToLowerInvariant() }
        if ($PageId) { $arguments.page_id = $PageId.ToLowerInvariant() }
        if ($IncludeLabels) { $arguments.include_labels = $true }
        if ($Review) { $arguments.review = $true }
    } elseif ($ListTasks) {
        $toolName = 'list_tasks'
        $arguments = @{offset = $Offset; limit = $Limit}
    } elseif ($FindTaskWindows) {
        $toolName = 'task_windows'
        $arguments = @{task_key = $FindTaskWindows}
        if ($ProcessId) { $arguments.pid = $ProcessId }
    } elseif ($BindTask) {
        $toolName = 'bind_recipe_variant'
        $arguments = @{task_key = $BindTask; verification_request_id = $RequestId.ToString()}
    } elseif ($Status) {
        $toolName = 'read_recipes'
        $arguments = @{request_id = $RequestId.ToString()}
    } else {
        if ($ParametersFile) {
            if ($PSBoundParameters.ContainsKey('Parameters')) { throw 'Choose Parameters or ParametersFile.' }
            $json = Get-Content -LiteralPath $ParametersFile -Encoding UTF8 -Raw | ConvertFrom-Json
            if ($json -isnot [pscustomobject]) { throw 'ParametersFile must contain a JSON object of strings.' }
            foreach ($field in $json.PSObject.Properties) { $Parameters[$field.Name] = $field.Value }
        }
        foreach ($value in $Parameters.Values) {
            if ($value -isnot [string]) { throw 'Every recipe argument must be a string.' }
        }
        $toolName = 'run_recipe'
        $arguments = @{request_id = $RequestId.ToString(); recipe_id = $RecipeId; pid = $ProcessId
                       hwnd = $WindowHandle; parameters = $Parameters; timeout_ms = $TimeoutMs}
        if ($VerifyFile) {
            $toolName = 'verify_recipe'
            $arguments.Remove('recipe_id')
            $draft = Get-Content -LiteralPath $VerifyFile -Encoding UTF8 -Raw | ConvertFrom-Json
            if ($draft -isnot [pscustomobject] -or !$draft.app_id -or !$draft.steps) {
                throw 'VerifyFile must contain one recipe definition. Review the steps before verification.'
            }
            $arguments.recipe = $draft
            if ($VerifyPath) { $arguments.verify_path = $VerifyPath.Split(',') }
        } elseif ($ReadResult) {
            $toolName = 'read_recipe_output'
            $arguments.Remove('recipe_id')
        }
    }
    if ($PairedExe) {
        # Run the user's trusted local EXE directly. The token stays in a pipe, never on the command line.
        $item = Get-Item -LiteralPath $PairedExe -ErrorAction Stop
        if ($item -isnot [System.IO.FileInfo] -or $item.Extension -ne '.exe' -or
            $item.FullName -notmatch '^[a-zA-Z]:\\') { throw 'Expected a trusted local WindowsDesktopDelta.exe.' }
        $info = [Diagnostics.ProcessStartInfo]::new()
        $info.FileName = $item.FullName
        $info.Arguments = '--http-headers'
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        $helper = [Diagnostics.Process]::Start($info)
        try {
            $stdout = $helper.StandardOutput.ReadToEndAsync()
            $stderr = $helper.StandardError.ReadToEndAsync()
            if (!$helper.WaitForExit(30000)) {
                $helper.Kill()
                throw 'Pairing helper timed out.'
            }
            if ($helper.ExitCode -ne 0) { throw 'Pairing unavailable for the current Windows user.' }
            try {
                $header = (ConvertFrom-Json -InputObject $stdout.GetAwaiter().GetResult()).Authorization
                if ($header -isnot [string] -or $header -cnotmatch '\ABearer [0-9a-f]{64}\z') {
                    throw 'Unexpected header.'
                }
                $client.DefaultRequestHeaders.Authorization = [Net.Http.Headers.AuthenticationHeaderValue]::Parse($header)
            } catch { throw 'Invalid local pairing response.' }
        } finally {
            $helper.Dispose()
            $header = $stdout = $stderr = $null
        }
    }
    $init = Send-McpRequest @{jsonrpc='2.0'; id=1; method='initialize'; params=@{
        protocolVersion='2025-06-18'; capabilities=@{}; clientInfo=@{name='desktop-recipe-powershell'; version='2'}
    }}
    $client.DefaultRequestHeaders.Add('MCP-Protocol-Version', [string]$init.protocolVersion)
    $null = Send-McpRequest @{jsonrpc='2.0'; method='notifications/initialized'}
    if ($TasksOnly -and !$ListTasks -and !$FindTaskWindows) {
        if ($Status) {
            $toolName = 'read_task_status'
        } elseif ($ReadResult) {
            $toolName = 'read_task_output'
        } else {
            $toolName = 'run_task'
            $arguments.Remove('recipe_id')
            $arguments.task_key = $TaskKey
            $arguments.provider = $Provider
        }
    } elseif ($PSCmdlet.ParameterSetName -eq 'Variant') {
        $previous = Invoke-RecipeTool 2 'read_recipes' @{request_id=$RequestId.ToString()}
        if ($previous.status -eq 'unknown_request') {
            $selection = Invoke-RecipeTool 3 'select_recipe_variant' @{task_key=$TaskKey; hwnd=$WindowHandle; pid=$ProcessId; provider=$Provider}
            if ($selection.status -ne 'matched') {
                if ($AsJson) { ConvertTo-Json -InputObject $selection -Depth 16 -Compress }
                else { $selection }
                return
            }
            $arguments.variant_page_id = $selection.page_id
            $arguments.recipe_id = $selection.recipe_id
        } else {
            if ($previous.operation -ne 'run' -or $previous.variant_task_key -cne $TaskKey -or
                !$previous.recipe_id -or !$previous.variant_page_id) {
                throw 'The request UUID belongs to a different operation or task. Check the stored receipt.'
            }
            $arguments.recipe_id = $previous.recipe_id
            $arguments.variant_page_id = $previous.variant_page_id
        }
        $arguments.variant_task_key = $TaskKey
    }
    $receipt = Invoke-RecipeTool 4 $toolName $arguments
    if ($AsJson) { ConvertTo-Json -InputObject $receipt -Depth 16 -Compress }
    else { $receipt }
} finally {
    $client.Dispose()
    if ($null -ne $oldOutputEncoding) { [Console]::OutputEncoding = $oldOutputEncoding }
}
