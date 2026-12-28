<#
Takes Agent 中控台 off this computer. Without -Apply it only says what it would do.
#>
[CmdletBinding()]
param(
    [switch]$Apply,        # do it; without it nothing is changed
    [switch]$RemoveData,   # settings, caches and the plugins' own data as well
    [switch]$SkipPlugins,  # leave the plugins installed by the console, and the programs they brought, as they are
    [string]$StartMenuDir, [string]$StartupDir
)

$ErrorActionPreference = 'Stop'
$installDir = $PSScriptRoot.TrimEnd('\')
$listFile = Join-Path $installDir 'installed-files.json'
# Where the installed copy tells other programs that it is here (panel_location.py).
$fixed = if ($env:AGENT_CONSOLE_FIXED_ROOT) { $env:AGENT_CONSOLE_FIXED_ROOT } else { $env:LOCALAPPDATA }
$note = if ($fixed) { Join-Path $fixed 'AgentConsole\location.json' }
function Get-Noted {
    try { if ($note -and (Test-Path -LiteralPath $note)) { "$((Get-Content -LiteralPath $note -Raw -Encoding UTF8 | ConvertFrom-Json).installDir)".TrimEnd('\') } } catch { }
}
if (!(Test-Path -LiteralPath $listFile)) {
    $where = Get-Noted
    Write-Host "这里不是装好的那份。请运行安装目录里的 uninstall.ps1：$(if ($where) { Join-Path $where 'uninstall.ps1' } else { '默认在 %LOCALAPPDATA%\Programs\AgentConsole' })" -ForegroundColor Red
    exit 1
}
$record = Get-Content -LiteralPath $listFile -Raw -Encoding UTF8 | ConvertFrom-Json
$files = @($record.files.PSObject.Properties.Name) + 'local.json' + 'installed-files.json'
$dataDir = (Get-Content -LiteralPath (Join-Path $installDir 'local.json') -Raw -Encoding UTF8 | ConvertFrom-Json).dataDir
$startMenu = if ($StartMenuDir) { $StartMenuDir } elseif ($record.startMenu) { $record.startMenu } else { [Environment]::GetFolderPath('Programs') }
$startup = if ($StartupDir) { $StartupDir } elseif ($record.startup) { $record.startup } else { [Environment]::GetFolderPath('Startup') }
$python = if ($record.python -and (Test-Path -LiteralPath $record.python)) { $record.python } else { (Get-Command python.exe -ErrorAction SilentlyContinue).Source }

# A trial run stays out of the real places (panel_guard.py).
foreach ($path in @($installDir, $dataDir, $startMenu, $startup, $note | Where-Object { $_ })) {
    foreach ($place in @("$env:AGENT_CONSOLE_PROTECTED" -split '\|' | Where-Object { $_ })) {
        if ("$([IO.Path]::GetFullPath($path).TrimEnd('\'))\".StartsWith("$([IO.Path]::GetFullPath($place).TrimEnd('\'))\", [StringComparison]::OrdinalIgnoreCase)) {
            Write-Host "测试或试跑要写真实位置，已拦下：$path" -ForegroundColor Red
            exit 1
        }
    }
}

# Its Python part, for the settings folder it was installed with whatever this shell was told.
function Invoke-Step {
    $given = $env:AGENT_CONSOLE_DATA_DIR
    try {
        $env:AGENT_CONSOLE_DATA_DIR = $null
        & $python -B (Join-Path $installDir 'panel_uninstall.py') @args | Out-Host
    } finally { $env:AGENT_CONSOLE_DATA_DIR = $given }
}

if (!$python -and !($SkipPlugins -and !$RemoveData)) {
    Write-Host "原来用的 Python 不在了，停不了插件，也删不了设置目录。装回 Python 3.13（winget install Python.Python.3.13）再来；或者只卸中控台自己：加 -SkipPlugins，不加 -RemoveData，设置目录 $dataDir 之后自己删。" -ForegroundColor Red
    exit 1
}

$shell = New-Object -ComObject WScript.Shell
$links = @(@($startMenu, $startup) | ForEach-Object { Join-Path $_ 'Agent 中控台.lnk' } |
    Where-Object { (Test-Path -LiteralPath $_) -and $shell.CreateShortcut($_).WorkingDirectory.TrimEnd('\') -eq $installDir })

Write-Output "$(if ($Apply) { '开始卸载' } else { '卸载会做这些' })："
Write-Output "关掉开着的中控台。"
foreach ($link in $links) { Write-Output "删快捷方式：$link" }
Write-Output "删程序：$installDir 里装进去的 $($files.Count) 个文件。"
if ($python) { Invoke-Step plan $(if ($RemoveData) { '--remove-data' }) $(if ($SkipPlugins) { '--skip-plugins' }) }
if (!$Apply) {
    Write-Output "以上只是预演，什么都没动。确认后加 -Apply 再运行一次。"
    exit 0
}

$running = '*' + [WildcardPattern]::Escape((Join-Path $installDir 'agent_panel.pyw')) + '*'
Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'pythonw.exe' -and $_.CommandLine -like $running } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 450

# The plugins first: once the console is gone nothing here knows how to stop and remove them.
if (!$SkipPlugins) {
    Invoke-Step plugins $(if ($RemoveData) { '--delete-data' })
    if ($LASTEXITCODE) {
        Write-Host '有插件没卸掉，中控台先留着。按上面说的处理好再运行一次；不管它们、只卸中控台就加 -SkipPlugins。' -ForegroundColor Red
        exit 1
    }
}
$left = 0
if ($RemoveData) {
    Invoke-Step data
    $left = $LASTEXITCODE
}
if ($python) { Invoke-Step left }

foreach ($link in $links) { Remove-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue }
$noted = Get-Noted
$copy = if ($noted) { Join-Path $noted 'installed-files.json' }
$wasThere = $copy -and (Test-Path -LiteralPath $copy)
foreach ($file in $files) {
    $path = Join-Path $installDir $file
    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path -Force }
}
# Another copy may have put its own note there since. The path in it may be spelled another way, through a link say: what went
# with this copy's files was this copy.
if ($noted -and ($noted -eq $installDir -or ($wasThere -and !(Test-Path -LiteralPath $copy)))) {
    Remove-Item -LiteralPath $note -Force -ErrorAction SilentlyContinue
    $folder = Split-Path -Parent $note
    if (!(Get-ChildItem -LiteralPath $folder -Force)) { Remove-Item -LiteralPath $folder -Force -ErrorAction SilentlyContinue }
}
# Compiled leftovers of whoever imported these modules without -B.
Remove-Item -LiteralPath (Join-Path $installDir '__pycache__') -Recurse -Force -ErrorAction SilentlyContinue
# Folders of ours that are now empty, deepest first.
@($files | ForEach-Object { Split-Path -Parent $_ } | ForEach-Object { while ($_) { $_; $_ = Split-Path -Parent $_ } } | Select-Object -Unique |
    Sort-Object Length -Descending) | ForEach-Object { Join-Path $installDir $_ } |
    Where-Object { (Test-Path -LiteralPath $_) -and !(Get-ChildItem -LiteralPath $_ -Force) } | ForEach-Object { Remove-Item -LiteralPath $_ -Force }
if (!(Get-ChildItem -LiteralPath $installDir -Force)) {
    Set-Location -LiteralPath (Split-Path -Parent $installDir)
    try { Remove-Item -LiteralPath $installDir -Force } catch { Write-Output "$installDir 已经空了，还有窗口开在里面，关掉后自己删。" }
} else {
    Write-Output "$installDir 里还有不是中控台装的东西，没动：$(@(Get-ChildItem -LiteralPath $installDir -Force | Select-Object -First 5 | ForEach-Object { $_.Name }) -join '、')"
}
if ($left -eq 0) {
    Write-Output "卸好了：$installDir"
    if (!$RemoveData) { Write-Output "设置和缓存留在 $dataDir。不要了就直接删掉这个文件夹。" }
} elseif ($left -eq 3) {
    Write-Output "中控台卸了：$installDir。设置目录 $dataDir 没删，原因在上面；确认里面没有要留的，再自己删。"
    $left = 0
} else {
    Write-Host "中控台卸了：$installDir。但设置目录没删干净：$dataDir。关掉还在用它的程序（插件的程序、开在里面的窗口），再手动删掉这个文件夹。" -ForegroundColor Red
}
exit $left
