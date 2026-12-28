[CmdletBinding()]
param(
    [string]$InstallDir,  # where the program goes; default: where it already is, else %LOCALAPPDATA%\Programs\AgentConsole
    [string]$DataDir,     # settings and caches; default: what the installed copy uses, else %LOCALAPPDATA%\AgentConsole
    [string]$Overlay,     # optional folder of your own config.json and plugins\ to copy into the data folder
    [string]$Python,      # the python.exe to run it with; default: the first one that will do
    [string]$StartMenuDir,
    [string]$StartupDir,
    # Starting at login: made by the first install, unless -NoAutostart; an upgrade leaves it as it is. -Autostart turns it
    # on, -DisableAutostart turns it off and does nothing else.
    [switch]$Autostart, [switch]$NoAutostart, [switch]$DisableAutostart, [switch]$Launch, [switch]$PreserveRunning
)

$ErrorActionPreference = 'Stop'

function Stop-Install([string]$why) {
    Write-Host $why -ForegroundColor Red
    exit 1
}

# Not Get-FileHash: it goes missing when Windows PowerShell is started from a PowerShell 7 shell.
function Get-ContentHash([string]$path) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($path))).Replace('-', '').ToLowerInvariant() } finally { $sha.Dispose() }
}

# One of the console's own scripts, for the settings folder it is installed with whatever this shell was told.
function Invoke-Own {
    $given = $env:AGENT_CONSOLE_DATA_DIR
    try {
        $env:AGENT_CONSOLE_DATA_DIR = $null
        & $python -B @args | Out-Host
    } finally { $env:AGENT_CONSOLE_DATA_DIR = $given }
}

# A trial run stays out of the real places (panel_guard.py): the first stands in for all this script finds by itself, in the
# others it must not write.
$root = $env:AGENT_CONSOLE_FIXED_ROOT
$localData = if ($root) { $root } else { $env:LOCALAPPDATA }
function Assert-Trial([string[]]$paths) {
    foreach ($path in $paths) {
        foreach ($place in @("$env:AGENT_CONSOLE_PROTECTED" -split '\|' | Where-Object { $_ })) {
            if ("$([IO.Path]::GetFullPath($path).TrimEnd('\'))\".StartsWith("$([IO.Path]::GetFullPath($place).TrimEnd('\'))\", [StringComparison]::OrdinalIgnoreCase)) {
                Stop-Install "测试或试跑要写真实位置，已拦下：$path"
            }
        }
    }
}

$appTitle = 'Agent 中控台'
$startMenu = if ($StartMenuDir) { $StartMenuDir } elseif ($root) { Join-Path $root 'Start Menu' } else { [Environment]::GetFolderPath('Programs') }
$startup = if ($StartupDir) { $StartupDir } elseif ($root) { Join-Path $root 'Startup' } else { [Environment]::GetFolderPath('Startup') }
if (!$startMenu -or !$startup) { throw 'The current user Windows shortcut folders could not be found.' }
Assert-Trial $startMenu, $startup, (Join-Path $localData 'AgentConsole')
if ($root) { New-Item -ItemType Directory -Force -Path $startMenu, $startup | Out-Null }
$shortcutName = 'Agent 中控台.lnk'
$startupLink = Join-Path $startup $shortcutName

if ($DisableAutostart) {
    if (Test-Path -LiteralPath $startupLink) { Remove-Item -LiteralPath $startupLink -Force }
    Write-Output 'Login startup disabled. The Start menu entry remains available.'
    return
}

# An upgrade stays where the program already is, with the data folder it already uses.
if (!$InstallDir) {
    $link = Join-Path $startMenu $shortcutName
    if (Test-Path -LiteralPath $link) {
        $previous = (New-Object -ComObject WScript.Shell).CreateShortcut($link).WorkingDirectory
        if ($previous -and (Test-Path -LiteralPath (Join-Path $previous 'agent_panel.pyw'))) { $InstallDir = $previous }
    }
    if (!$InstallDir) { $InstallDir = Join-Path $localData 'Programs\AgentConsole' }
}
$installDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir).TrimEnd('\')
if ($installDir -eq $PSScriptRoot.TrimEnd('\')) { Stop-Install '安装目录不能是源码目录，也不能是安装包解压的目录。' }
$localFile = Join-Path $installDir 'local.json'
if (!$DataDir) {
    if (Test-Path -LiteralPath $localFile) {
        $DataDir = (Get-Content -LiteralPath $localFile -Raw -Encoding UTF8 | ConvertFrom-Json).dataDir
    } elseif (Test-Path -LiteralPath (Join-Path $installDir 'agent_panel.pyw')) {
        throw "$installDir 里是旧版安装，没记下数据目录。请用 -DataDir 指明原来的数据目录，免得设置看着像丢了。"
    }
    if (!$DataDir) { $DataDir = Join-Path $localData 'AgentConsole' }
}
$stateDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DataDir).TrimEnd('\')
Assert-Trial $installDir, $stateDir
# Only a data folder that was ours from the start may later be deleted whole by uninstall.ps1 -RemoveData.
$ownsData = $stateDir -eq (Join-Path $localData 'AgentConsole') -or !(Test-Path -LiteralPath $stateDir) -or
    !(Get-ChildItem -LiteralPath $stateDir -Force)
if ($Overlay -and !(Test-Path -LiteralPath $Overlay)) { throw "Overlay folder not found: $Overlay" }

# A package says what is in it; a source folder has no such note.
$releaseFile = Join-Path $PSScriptRoot 'release.json'
$release = if (Test-Path -LiteralPath $releaseFile) { Get-Content -LiteralPath $releaseFile -Raw -Encoding UTF8 | ConvertFrom-Json }
if ($release) {
    $broken = @($release.files.PSObject.Properties | Where-Object {
        $file = Join-Path $PSScriptRoot $_.Name
        !(Test-Path -LiteralPath $file) -or (Get-ContentHash $file) -ne $_.Value } | ForEach-Object { $_.Name })
    if ($broken) { Stop-Install "安装包不完整，缺了或变了 $($broken.Count) 个文件（$(@($broken | Select-Object -First 3) -join '、')）。重新下载，解压到一个新的空文件夹再装。" }
    $version, $commit = $release.version, $release.commit
} else {
    $version = [regex]::Match([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'panel_data.py')), '(?m)^VERSION = "([^"]+)"').Groups[1].Value
    $commit = ''
}

$getPython = "装法：winget install Python.Python.3.13 ，或到 https://www.python.org/downloads/ 下载 3.13 以上（安装时保留 tcl/tk 那一项）。装好后重开一个终端再运行。"
function Find-Python {
    $places = if ($Python) { @($Python) } else {
        @('C:\Program Files\Python313\python.exe') +
        @(Get-Command python.exe -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source }) +
        @(Get-ItemProperty 'HKCU:\Software\Python\PythonCore\*\InstallPath', 'HKLM:\Software\Python\PythonCore\*\InstallPath' -ErrorAction SilentlyContinue |
            ForEach-Object { $_.ExecutablePath })
    }
    $seen = @()
    $ErrorActionPreference = 'Continue'  # what a Python that will not do has to say about it is no error of this script
    foreach ($place in @($places | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique)) {
        $said = @(& $place -I -B -c "import sys; print('%d.%d' % sys.version_info[:2]); import tkinter; print('tk')" 2>$null)
        if (!$said -or "$($said[0])" -notmatch '^(\d+)\.(\d+)$') { continue }  # the Store's placeholder, for one
        if ([version]$said[0] -ge [version]'3.13' -and $said -contains 'tk' -and
            (Test-Path -LiteralPath (Join-Path (Split-Path -Parent $place) 'pythonw.exe'))) { return $place }
        $seen += [pscustomobject]@{ version = [version]$said[0]; path = $place }
    }
    $fits = @($seen | Where-Object { $_.version -ge [version]'3.13' })
    if ($fits) { Stop-Install "Python $($fits[0].version)（$($fits[0].path)）没有带 Tkinter，中控台的窗口开不了。重跑它的安装程序，选 Modify，勾上 tcl/tk；或另装一份。$getPython" }
    if ($seen) { Stop-Install "找到的 Python 太旧（$(@($seen | ForEach-Object { "$($_.version)：$($_.path)" }) -join '；')），中控台要 3.13 以上。$getPython" }
    Stop-Install "没有找到能用的 Python$(if ($Python) { "（$Python）" })，中控台要 3.13 以上。$getPython"
}
$python = Find-Python
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
Invoke-Own (Join-Path $PSScriptRoot 'panel_doctor.py') 'webview2' $PSScriptRoot
$browserMissing = $LASTEXITCODE -ne 0  # said now and once more at the end; everything else can be put in place without it

$appFiles = @(Get-Content -LiteralPath (Join-Path $PSScriptRoot 'scripts\app-files.txt') -Encoding UTF8 |
    ForEach-Object { $_.Trim() } | Where-Object { $_ -and !$_.StartsWith('#') })

# Only the copy installed in this folder.
$running = '*' + [WildcardPattern]::Escape((Join-Path $installDir 'agent_panel.pyw')) + '*'

function Stop-RunningPanel {
    $all = @(Get-CimInstance Win32_Process)
    $procs = @($all | Where-Object { $_.Name -eq 'pythonw.exe' -and $_.CommandLine -like $running })
    # The browser behind the window outlives the program for a moment and still holds the data folder.
    # Its processes are known by that folder: the one in this data directory, and the one a panel about
    # to be stopped started (spelled however it resolved it). Other programs' WebView2 is left alone.
    $folders = @("$stateDir\webview2\EBWebView")
    $ids = @($procs | ForEach-Object { $_.ProcessId })
    $folders += @($all | Where-Object { $_.Name -eq 'msedgewebview2.exe' -and $ids -contains $_.ParentProcessId } |
        ForEach-Object { if ($_.CommandLine -match '--user-data-dir="?([^"]*?\\webview2\\EBWebView)(?=["\s]|$)') { $Matches[1] } })
    $patterns = @($folders | ForEach-Object { '--user-data-dir="?' + [regex]::Escape($_) + '(?=["\s]|$)' })
    $browsers = @($all | Where-Object {
        $line = $_.CommandLine
        $_.Name -eq 'msedgewebview2.exe' -and @($patterns | Where-Object { $line -match $_ }).Count
    } | ForEach-Object { $_.ProcessId })
    $procs | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
    if ($procs) { Start-Sleep -Milliseconds 450 }
    if ($browsers) {
        $deadline = (Get-Date).AddSeconds(10)
        while ($left = @(Get-Process -Id $browsers -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'msedgewebview2' })) {
            if ((Get-Date) -ge $deadline) {
                Write-Warning "旧的浏览器进程 10 秒内没退完（还剩 $($left.Count) 个），继续安装。"
                break
            }
            Start-Sleep -Milliseconds 200
        }
    }
}

if ($Launch -and $PreserveRunning) { throw 'Launch cannot be combined with PreserveRunning.' }
if ($Autostart -and $NoAutostart) { throw 'Autostart cannot be combined with NoAutostart.' }
if ($Launch) {
    Stop-RunningPanel
}

New-Item -ItemType Directory -Force -Path $installDir, $stateDir, (Join-Path $installDir 'assets'), (Join-Path $installDir 'ui') | Out-Null
$digests = [ordered]@{}
foreach ($file in $appFiles) {
    $from = Join-Path $PSScriptRoot $file
    $to = Join-Path $installDir $file
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to) | Out-Null
    $srcHash = (Get-ContentHash $from)
    $digests[$file] = $srcHash
    if ((Test-Path -LiteralPath $to) -and ((Get-ContentHash $to) -eq $srcHash)) {
        continue
    }
    try {
        Copy-Item -LiteralPath $from -Destination $to -Force
    } catch {
        if ($PreserveRunning) { throw "File is in use; panel preserved: $file" }
        Stop-RunningPanel
        Copy-Item -LiteralPath $from -Destination $to -Force
    }
    if ($srcHash -ne (Get-ContentHash $to)) {
        throw "Verification failed for $file"
    }
}

# What the version before put here and this one does not have. The list below is of versions that kept no such account.
$listFile = Join-Path $installDir 'installed-files.json'
$before = if (Test-Path -LiteralPath $listFile) { try { Get-Content -LiteralPath $listFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch { } }
$gone = @(if ($before.files) { $before.files.PSObject.Properties.Name } else { $before | ForEach-Object { $_ } }) |
    Where-Object { $_ -is [string] -and $_ -notmatch '\.\.|:|^[\\/]' -and $_ -notin $appFiles -and $_ -notin 'local.json', 'installed-files.json' }
$obsoleteFiles = @($gone) + @('window_map.py', 'pool_bridge.mjs', 'live_accounts.mjs', 'claude_auth.ps1',
    # pages and what they needed, now in the plugins of the programs they belong to
    'ui/access.js', 'ui/work.js', 'ui/window-detail.js', 'ui/dispatch.js', 'ui/emulators.js',
    'panel_access.py', 'panel_tasks.py', 'panel_dispatch.py', 'panel_emulators.py', 'panel_open.py',
    'manager-path.mjs', 'open-window.mjs', 'window-live.mjs', 'window-last.mjs',
    'plugins/quota/plugin.json', 'plugins/quota/ui/quota.js', 'plugins/workbench/plugin.json', 'plugins/workbench/ui/window-detail.js',
    'plugins/workbench/ui/work.js', 'plugins/workbench/ui/workbench.js', 'plugins/dispatch/plugin.json', 'plugins/dispatch/ui/dispatch.js',
    'plugins/emulators/plugin.json', 'plugins/emulators/ui/emulators.js',
    'billing_web.py', 'panel_memory.py', 'plugins/billing/plugin.json', 'plugins/billing/ui/billing.js',
    'plugins/memory/plugin.json', 'plugins/memory/ui/memory.js',
    'plugins/ai-access/plugin.json', 'plugins/ai-access/ui/access.js',
    # signing in to DSH, given up long ago
    'dsh_auth.mjs', 'dsh_auth_plugin/cordis.patch.yml', 'dsh_auth_plugin/package.json',
    'dsh_auth_plugin/plugin.mjs', 'assets/dsh.png')
foreach ($old in $obsoleteFiles) {
    $oldPath = Join-Path $installDir $old
    if (Test-Path -LiteralPath $oldPath) {
        Remove-Item -LiteralPath $oldPath -Force -ErrorAction SilentlyContinue
    }
}

foreach ($old in @('plugins/billing/ui', 'plugins/billing', 'plugins/memory/ui', 'plugins/memory', 'plugins/ai-access/ui', 'plugins/ai-access',
        'plugins/quota/ui', 'plugins/quota', 'plugins/workbench/ui', 'plugins/workbench', 'plugins/dispatch/ui', 'plugins/dispatch',
        'plugins/emulators/ui', 'plugins/emulators', 'dsh_auth_plugin')) {
    $oldPath = Join-Path $installDir $old
    if ((Test-Path -LiteralPath $oldPath) -and !(Get-ChildItem -LiteralPath $oldPath -Force)) {
        Remove-Item -LiteralPath $oldPath -Force
    }
}

# Compiled leftovers of whoever imported these modules without -B.
Remove-Item -LiteralPath (Join-Path $installDir '__pycache__') -Recurse -Force -ErrorAction SilentlyContinue

$utf8 = New-Object System.Text.UTF8Encoding($false)
if ($ownsData) { [IO.File]::WriteAllText((Join-Path $stateDir '.agent-console-data'), '', $utf8) }
[IO.File]::WriteAllText($localFile, (@{ dataDir = $stateDir } | ConvertTo-Json), $utf8)
[IO.File]::WriteAllText($listFile, ([ordered]@{
    version = $version; commit = $commit; installedAt = (Get-Date -Format s); python = $python
    startMenu = $startMenu; startup = $startup; files = $digests
} | ConvertTo-Json), $utf8)
Invoke-Own (Join-Path $installDir 'panel_location.py') 'publish'
if ($LASTEXITCODE) { Write-Warning "没写成位置文件，别的程序暂时找不到中控台；打开一次中控台会补上。" }

if ($Overlay) {
    $overlayRoot = (Resolve-Path -LiteralPath $Overlay).Path.TrimEnd('\')
    $own = @(Get-ChildItem -LiteralPath (Join-Path $overlayRoot 'plugins') -Recurse -File -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Name -ne 'token' })
    if (Test-Path -LiteralPath (Join-Path $overlayRoot 'config.json')) {
        $own += Get-Item -LiteralPath (Join-Path $overlayRoot 'config.json')
    }
    # A console that is open would start a stopped plugin again; this note keeps its hands off while files are half
    # changed (docs/plugin-contract.md). Left behind by a failure, it stops counting after two minutes.
    $holds = @(Get-ChildItem -LiteralPath (Join-Path $overlayRoot 'plugins') -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'plugin.json') } | ForEach-Object {
            $id = $null
            try { $id = (Get-Content -LiteralPath (Join-Path $_.FullName 'plugin.json') -Raw -Encoding UTF8 | ConvertFrom-Json).id } catch { }
            if (!$id) { $id = $_.Name }  # one with a slip in it is copied as before; the console says what is wrong
            Join-Path $stateDir "plugins\.install\hold\$id" })
    foreach ($hold in $holds) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $hold) | Out-Null
        [IO.File]::WriteAllText($hold, 'install.ps1')
    }
    try {
    # A plugin service from the previous version has to leave before its files change.
    foreach ($server in @(Get-ChildItem -LiteralPath (Join-Path $stateDir 'plugins') -Filter server.py -Recurse -File -ErrorAction SilentlyContinue)) {
        if (Test-Path -LiteralPath (Join-Path (Join-Path $overlayRoot 'plugins') (Join-Path $server.Directory.Name 'server.py'))) {
            & $python -B $server.FullName stop 2>$null | Out-Null
        }
    }
    foreach ($item in $own) {
        $relative = $item.FullName.Substring($overlayRoot.Length + 1)
        $to = Join-Path $stateDir $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to) | Out-Null
        # Keep what was edited in place, in case it was not carried back to the overlay.
        if ($relative -eq 'config.json' -and (Test-Path -LiteralPath $to) -and (Get-ContentHash $to) -ne (Get-ContentHash $item.FullName)) {
            Copy-Item -LiteralPath $to -Destination "$to.bak" -Force
        }
        Copy-Item -LiteralPath $item.FullName -Destination $to -Force
    }
    } finally {
        foreach ($hold in $holds) { Remove-Item -LiteralPath $hold -Force -ErrorAction SilentlyContinue }
    }
    Write-Output "Copied $($own.Count) of your own files into $stateDir"
}

$shell = New-Object -ComObject WScript.Shell
function Set-PanelShortcut([string]$path) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = '-B "' + (Join-Path $installDir 'agent_panel.pyw') + '"'
    $shortcut.WorkingDirectory = $installDir
    $shortcut.IconLocation = ((Join-Path $installDir 'assets\panel.ico') + ',0')
    $shortcut.Description = "Open $appTitle"
    $shortcut.Save()
    $actual = $shell.CreateShortcut($path)
    if ($actual.TargetPath -ne $pythonw -or $actual.Arguments -ne $shortcut.Arguments -or
        $actual.WorkingDirectory -ne $installDir) {
        throw "Shortcut verification failed for $path"
    }
}

# Every install that came to its end left one in the Start menu.
$upgrade = (Test-Path -LiteralPath (Join-Path $startMenu $shortcutName))
$startsAtLogin = (Test-Path -LiteralPath $startupLink)

Set-PanelShortcut (Join-Path $startMenu $shortcutName)
if ($Autostart -or (!$NoAutostart -and ($startsAtLogin -or !$upgrade))) {
    Set-PanelShortcut $startupLink
    Write-Output "Login startup configured: $startupLink"
} elseif (!$startsAtLogin -and !$NoAutostart) {
    Write-Output '登录自启原来就是关着的，没有动。要打开：再运行一次，加上 -Autostart。'
} else {
    Write-Output 'Login startup left unchanged.'
}

# Notify Windows Shell so updated shortcut icons refresh without manual cache clearing.
try {
    if (-not ('AgentPanelShellNotify' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class AgentPanelShellNotify {
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    public static extern void SHChangeNotify(int wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2);
}
'@
    }
    [AgentPanelShellNotify]::SHChangeNotify(0x08000000, 0x0000, [IntPtr]::Zero, [IntPtr]::Zero)
} catch {
    Write-Warning "Icon cache refresh notification skipped: $_"
}

Write-Output "Installed: $installDir ($version)"
Write-Output "Check it any time: & `"$python`" `"$(Join-Path $installDir 'console_cli.py')`" doctor"
Write-Output "Local settings and quota cache: $stateDir"

if ($Launch) {
    Stop-RunningPanel
    # Launch via Explorer so the console runs outside any caller Job Object.
    explorer.exe (Join-Path $startMenu $shortcutName)
    $deadline = (Get-Date).AddSeconds(10)
    $launched = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 300
        $ours = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'pythonw.exe' -and $_.CommandLine -like $running } |
            ForEach-Object { $_.ProcessId })
        $proc = Get-Process -Name pythonw -ErrorAction SilentlyContinue | Where-Object {
            $ours -contains $_.Id -and $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -eq $appTitle
        } | Select-Object -First 1
        if ($proc) {
            $launched = $proc
            break
        }
    }
    if (!$launched) {
        throw 'Agent 中控台 did not show a visible window within 10 seconds after launch.'
    }
    Write-Output "Launched: PID $($launched.Id) ($($launched.MainWindowTitle))"
}
if ($browserMissing) { Write-Warning '还缺 Edge WebView2 Runtime（装法见最上面），装好它中控台的界面才出得来。' }
