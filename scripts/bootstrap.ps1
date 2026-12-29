[CmdletBinding(PositionalBinding = $false)]
param(
    [ValidatePattern('\Av?[0-9]+(?:\.[0-9]+){2,3}\z')]
    [string]$Version,
    [string]$InstallDir,
    [string]$DataDir,
    [switch]$NoAutostart,
    [switch]$NoLaunch,
    [ValidateSet('herdwarden', 'emuwarden')]
    [string[]]$WithPlugins = @(),
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$projects = @('agent-console') + @($WithPlugins | ForEach-Object { $_.ToLowerInvariant() } | Select-Object -Unique)
$root = if ($env:AGENT_CONSOLE_FIXED_ROOT) { $env:AGENT_CONSOLE_FIXED_ROOT } else { $env:LOCALAPPDATA }
$tag = if ($Version) { 'v' + $Version.TrimStart('v') }

function Get-ReleaseFile([string]$Url, [string]$Destination) {
    # Resolve /latest without downloading HTML. Follow only GitHub's asset redirect.
    $pattern = '\Ahttps://github\.com/Jiuhau/(agent-console|herdwarden|emuwarden)/releases/(latest|download/v[0-9.]+/[a-z0-9.-]+)\z'
    if ($Url -cnotmatch $pattern) { throw "Invalid release URL: $Url" }
    for ($hop = 0; $hop -lt 2; $hop++) {
        $request = [Net.HttpWebRequest]::Create($Url)
        $request.AllowAutoRedirect = $false
        $request.Timeout = 60000
        $response = $request.GetResponse()
        try {
            $status = [int]$response.StatusCode
            if ($status -eq 200 -and $Destination) {
                $stream = [IO.File]::Create($Destination)
                try { $response.GetResponseStream().CopyTo($stream) } finally { $stream.Dispose() }
                return
            }
            if ($status -notin 301, 302, 303, 307, 308 -or $hop) { throw "Unexpected HTTP status $status" }
            $next = [uri]::new([uri]$Url, $response.Headers['Location'])
            if (!$Destination) { return $next.AbsoluteUri }
            if ($next.Scheme -ne 'https' -or $next.Host -ne 'release-assets.githubusercontent.com' -or
                !$next.IsDefaultPort -or $next.UserInfo -or !$next.AbsolutePath.StartsWith('/github-production-release-asset/')) {
                throw 'Unexpected GitHub asset redirect'
            }
            $Url = $next.AbsoluteUri
        } finally { $response.Dispose() }
    }
}

function Save-VerifiedPackage([string]$Project, [string]$ReleaseTag, [string]$Folder) {
    $base = "https://github.com/Jiuhau/$Project/releases"
    if (!$ReleaseTag) {
        $latest = Get-ReleaseFile "$base/latest"
        $prefix = [regex]::Escape("$base/tag/")
        if ($latest -cnotmatch ('\A' + $prefix + '(v[0-9]+(?:\.[0-9]+){2,3})\z')) {
            throw "Invalid latest tag for $Project"
        }
        $ReleaseTag = $Matches[1]
    }
    $name = "$Project-$($ReleaseTag.Substring(1)).zip"
    $source = "$base/download/$ReleaseTag"
    $sums = Join-Path $Folder "$Project-SHA256SUMS.txt"
    $archive = Join-Path $Folder $name
    Get-ReleaseFile "$source/SHA256SUMS.txt" $sums
    $entry = '^\s*([0-9a-fA-F]{64})[ \t]+\*?' + [regex]::Escape($name) + '\s*$'
    $hashes = @(foreach ($line in [IO.File]::ReadAllLines($sums)) {
        if ($line -cmatch $entry) { $Matches[1] }
    })
    if ($hashes.Count -ne 1) { throw "Missing or ambiguous SHA-256 for $name" }
    Get-ReleaseFile "$source/$name" $archive
    $file = [IO.File]::OpenRead($archive)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $actual = [BitConverter]::ToString($sha.ComputeHash($file)).Replace('-', '') }
    finally { $file.Dispose(); $sha.Dispose() }
    if ($actual -ne $hashes[0]) {
        throw "SHA-256 mismatch for $name"
    }
    return $archive
}

if ($DryRun) {
    foreach ($project in $projects) {
        $base = "https://github.com/Jiuhau/$project/releases"
        $selected = if ($project -eq 'agent-console' -and $tag) { $tag } else { 'v<latest>' }
        if ($selected -eq 'v<latest>') { Write-Output "$base/latest" }
        Write-Output "$base/download/$selected/SHA256SUMS.txt"
        Write-Output "$base/download/$selected/$project-$($selected.Substring(1)).zip"
    }
    if (!$InstallDir) { $InstallDir = Join-Path $root 'Programs\AgentConsole' }
    if (!$DataDir) { $DataDir = Join-Path $root 'AgentConsole' }
    Write-Output "InstallDir: $InstallDir | DataDir: $DataDir (defaults on first install)"
    Write-Output "NoAutostart: $NoAutostart | NoLaunch: $NoLaunch"
    return
}

$folder = Join-Path ([IO.Path]::GetTempPath()) ("agent-console-" + [guid]::NewGuid())
[IO.Directory]::CreateDirectory($folder) | Out-Null
try {
    $packages = @{}
    foreach ($project in $projects) {
        $selected = if ($project -eq 'agent-console') { $tag }
        $packages[$project] = Save-VerifiedPackage $project $selected $folder
    }
    $source = Join-Path $folder 'console'
    Expand-Archive -LiteralPath $packages['agent-console'] -DestinationPath $source
    $options = @{ NoAutostart = $NoAutostart }
    if ($InstallDir) { $options.InstallDir = $InstallDir }
    if ($DataDir) { $options.DataDir = $DataDir }
    $options.Launch = !$NoLaunch -and !$WithPlugins.Count
    $LASTEXITCODE = 0
    & (Join-Path $source 'install.ps1') @options
    if ($LASTEXITCODE) { throw "Installer failed ($LASTEXITCODE)" }

    if ($WithPlugins.Count) {
        $menu = if ($env:AGENT_CONSOLE_FIXED_ROOT) { Join-Path $root 'Start Menu' } else { [Environment]::GetFolderPath('Programs') }
        $link = Join-Path $menu 'Agent 中控台.lnk'
        $app = (New-Object -ComObject WScript.Shell).CreateShortcut($link).WorkingDirectory
        $installed = Get-Content -LiteralPath (Join-Path $app 'installed-files.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $previous = $env:AGENT_CONSOLE_DATA_DIR
        try {
            $env:AGENT_CONSOLE_DATA_DIR = $null
            foreach ($plugin in $projects | Select-Object -Skip 1) {
                & $installed.python -B (Join-Path $app 'console_cli.py') plugin install $packages[$plugin]
                if ($LASTEXITCODE) { throw "Plugin installation failed: $plugin" }
            }
        } finally { $env:AGENT_CONSOLE_DATA_DIR = $previous }
        if (!$NoLaunch) { explorer.exe $link }
    }
} finally {
    Remove-Item -LiteralPath $folder -Recurse -Force
}
