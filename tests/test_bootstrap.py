import isolation
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


SCRIPT = (isolation.ROOT / "scripts/bootstrap.ps1").read_text(encoding="utf-8-sig")
MOCK = r"""
function Get-ReleaseFile([string]$Url, [string]$Destination) {
    if ($Url -cnotmatch '^https://github\.com/Jiuhau/(agent-console|herdwarden|emuwarden)/releases/(latest|download/v2\.5\.0/[^/]+)$') {
        throw "Bad fixture URL $Url"
    }
    $project = $Matches[1]
    if (!$Destination) { return $Url.Replace('/latest', '/tag/v2.5.0') }
    $name = Split-Path $Url -Leaf
    if ($name -eq 'SHA256SUMS.txt') { $name = "$project-$name" }
    if (!(Test-Path -LiteralPath (Join-Path $env:FIXTURE $name))) { throw "Missing $name" }
    [IO.File]::Copy((Join-Path $env:FIXTURE $name), $Destination)
}
"""
INSTALL = r"""
param($InstallDir, $DataDir, [switch]$NoAutostart, [switch]$Launch)
if (!$InstallDir) { $InstallDir = Join-Path $env:FIXTURE 'app' }
if (!$InstallDir.StartsWith($env:FIXTURE)) { throw 'Outside fixture' }
[IO.Directory]::CreateDirectory($InstallDir) | Out-Null
[IO.File]::WriteAllText("$env:FIXTURE\result", "$InstallDir|$DataDir|$NoAutostart|$Launch")
Copy-Item "$env:FIXTURE\cli.py" "$InstallDir\console_cli.py"
@{python=$env:TEST_PYTHON} | ConvertTo-Json | Set-Content "$InstallDir\installed-files.json"
$menu = Join-Path $env:AGENT_CONSOLE_FIXED_ROOT 'Start Menu'
[IO.Directory]::CreateDirectory($menu) | Out-Null
$link = (New-Object -ComObject WScript.Shell).CreateShortcut("$menu\Agent 中控台.lnk")
$link.TargetPath = $env:TEST_PYTHON
$link.WorkingDirectory = $InstallDir
$link.Save()
"""


class Bootstrap(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=os.environ["AGENT_CONSOLE_FIXED_ROOT"])
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.result = self.root / "result"
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        self.script = self.root / "bootstrap.ps1"
        self.script.write_text(SCRIPT[:SCRIPT.index("function Get-ReleaseFile")] + MOCK +
                               SCRIPT[SCRIPT.index("function Save-VerifiedPackage"):], encoding="utf-8-sig")
        (self.root / "cli.py").write_text("""
import os, pathlib, sys
assert sys.argv[1:3] == ['plugin', 'install']
assert 'AGENT_CONSOLE_DATA_DIR' not in os.environ
package = pathlib.Path(sys.argv[3])
assert package.exists()
with open(pathlib.Path(os.environ['FIXTURE']) / 'result', 'a') as out:
    out.write('|' + package.name)
""", encoding="utf-8")
        for project in ("agent-console", "herdwarden", "emuwarden"):
            path = self.root / f"{project}-2.5.0.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("install.ps1", INSTALL.encode("utf-8-sig"))
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            (self.root / f"{project}-SHA256SUMS.txt").write_text(f"{digest}  {path.name}\n")

    def shell(self, args, error=None):
        for exe in ("powershell", "pwsh"):
            with self.subTest(exe=exe):
                self.result.unlink(missing_ok=True)
                env = dict(os.environ, FIXTURE=str(self.root), TEST_PYTHON=sys.executable, SCRIPT=str(isolation.ROOT / "scripts/bootstrap.ps1"),
                           TEMP=str(self.downloads), TMP=str(self.downloads),
                           AGENT_CONSOLE_DATA_DIR=str(self.root / "other"))
                done = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                       "-Command", "$ErrorActionPreference='Stop'\n" + args],
                                      cwd=self.root, env=env, capture_output=True, timeout=60)
                output = (done.stdout + done.stderr).decode("utf-8", "replace")
                self.assertEqual(done.returncode == 0, error is None, output)
                if error:
                    self.assertIn(error, output)
                    self.assertFalse(self.result.exists())
                self.assertEqual(list(self.downloads.glob("agent-console-*")), [])
                yield output

    def test_preview(self):
        before = set(self.root.rglob("*"))
        for output in self.shell(r"& .\bootstrap.ps1 -DryRun -Version v2.5.0 -WithPlugins herdwarden,emuwarden"):
            self.assertIn("agent-console-2.5.0.zip", output)
            self.assertEqual(output.count("SHA256SUMS.txt"), 3)
            self.assertEqual(before, set(self.root.rglob("*")))

    def test_readme_command(self):
        commands = {line for path in isolation.ROOT.glob("README*.md")
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if "scripts/bootstrap.ps1" in line}
        self.assertEqual(len(commands), 1)
        mock = r"""
function Invoke-WebRequest {
    [pscustomobject]@{RawContentStream = [IO.MemoryStream]::new([IO.File]::ReadAllBytes($env:SCRIPT))}
}
"""
        for output in self.shell(mock + commands.pop() + " -DryRun -Version 2.5.0"):
            self.assertIn("agent-console-2.5.0.zip", output)
            self.assertFalse(self.result.exists())

    def test_default(self):
        for _ in self.shell(r"& .\bootstrap.ps1"):
            self.assertTrue(self.result.read_text().endswith("|False|True"))

    def test_plugins(self):
        args = r"& .\bootstrap.ps1 -Version 2.5.0 -WithPlugins @('herdwarden','emuwarden') -NoAutostart -NoLaunch"
        for _ in self.shell(args + " -InstallDir $env:FIXTURE\\custom -DataDir $env:FIXTURE\\data"):
            self.assertEqual(self.result.read_text(), f"{self.root}\\custom|{self.root}\\data|True|False"
                             "|herdwarden-2.5.0.zip|emuwarden-2.5.0.zip")

    def test_tamper(self):
        with (self.root / "emuwarden-2.5.0.zip").open("ab") as out:
            out.write(b"tampered")
        list(self.shell(r"& .\bootstrap.ps1 -WithPlugins emuwarden", "SHA-256 mismatch"))

    def test_missing(self):
        (self.root / "agent-console-SHA256SUMS.txt").unlink()
        list(self.shell(r"& .\bootstrap.ps1", "SHA256SUMS.txt"))

    def test_http(self):
        self.script.write_text(SCRIPT[:SCRIPT.index("function Save-VerifiedPackage")] +
                               "\nGet-ReleaseFile 'http://github.com/Jiuhau/agent-console/releases/latest'",
                               encoding="utf-8-sig")
        list(self.shell(r"& .\bootstrap.ps1", "Invalid release URL"))
