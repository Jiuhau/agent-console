"""打安装包：一个 zip，解压后运行里面的 install.ps1 就能装，不要 git，也不用别的工具。

    python scripts/build_package.py [--out 目录] [--words 词表] [--no-words] [--replace]

- 版本号只在 panel_data.py 的 VERSION 改。同一个版本号打过、内容又变了的，要先改版本号（只是自己试就加 --replace）。
- 装哪些文件看 scripts/app-files.txt，install.ps1 用的也是它。
- 先过公开扫描（scripts/scan_public.py），有命中就不打。没有个人词表时要加 --no-words，表示知道没扫个人词。
- 只打已经提交的内容；包里的 release.json 写着版本、提交号和每个文件的 SHA-256。
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

from scan_public import git, lines, public_files  # noqa: E402

LIST = "scripts/app-files.txt"
# In the package but not installed: how to install it, and all there is to read.
BESIDES = ("install.ps1", LIST)
TO_READ = re.compile(r"(README(\.\w+)?|install|CONTRIBUTING|CHANGELOG|SECURITY)\.md|docs/.+")
NAME = "agent-console"


def version():
    return re.search(r'^VERSION = "([^"]+)"', (REPO / "panel_data.py").read_text(encoding="utf-8"), re.M)[1]


def as_committed(name):
    """Not from the folder: there the ends of lines depend on how git is set up, and the same commit is to give the same package."""
    return subprocess.run(["git", "-C", str(REPO), "cat-file", "blob", f"HEAD:{name}"], capture_output=True, check=True).stdout


def contents(read=as_committed):
    public = public_files()
    names = [*lines(REPO / LIST), *BESIDES, *filter(TO_READ.fullmatch, public)]
    unknown = sorted(set(names) - set(public))
    if unknown:
        raise SystemExit(f"没打包：{LIST} 里的这些文件不在仓库里，或不公开：{'、'.join(unknown)}")
    return {name: read(name) for name in names}


def committed():
    """(commit, its time). The package names it, so nothing else may be in there."""
    if changed := git("status", "--porcelain").strip():
        raise SystemExit(f"没打包：有没提交的改动，提交了再打。\n{changed}")
    return git("log", "-1", "--format=%H %ct").split()


def pack(out, files, commit, at, replace=False):
    release = {"name": NAME, "version": version(), "commit": commit,
               "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    target = out / f"{NAME}-{release['version']}.zip"
    if target.exists() and not replace:
        with zipfile.ZipFile(target) as old:
            if json.loads(old.read("release.json"))["files"] != release["files"]:
                raise SystemExit(f"没打包：{target} 已经是 {release['version']}，内容却不一样。先改 panel_data.py 的 VERSION")
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.gmtime(int(at))[:6]  # the same commit gives the same package
    temp = target.with_suffix(".tmp")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as package:
        for name, data in [*sorted(files.items()), ("release.json", (json.dumps(release, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))]:
            info = zipfile.ZipInfo(name, stamp)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            package.writestr(info, data)
    temp.replace(target)
    return target, release


def main():
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="打安装包")
    parser.add_argument("--out", type=Path, default=REPO / "dist", help="放到哪，默认 dist")
    parser.add_argument("--words", help="个人词表，交给公开扫描")
    parser.add_argument("--no-words", action="store_true", help="没有个人词表也打")
    parser.add_argument("--replace", action="store_true", help="同一个版本号内容变了也盖掉，只在自己试的时候用")
    options = parser.parse_args()
    scan = [sys.executable, "-B", str(REPO / "scripts/scan_public.py")]
    scan += ["--words", options.words] if options.words else []
    scan += ["--no-words"] if options.no_words else []
    if subprocess.run(scan).returncode:
        print("没打包：公开扫描没过。")
        return 1
    at = committed()
    target, release = pack(options.out, contents(), *at, options.replace)
    print(f"打好了：{target}\n版本 {release['version']}，提交 {release['commit'][:7]}，{len(release['files'])} 个文件，{target.stat().st_size / 1024:.0f} KB")
    print(f"SHA-256 {hashlib.sha256(target.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
