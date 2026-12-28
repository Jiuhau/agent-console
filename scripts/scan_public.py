"""公开前扫一遍要发布的文件有没有个人内容。只读。

    python scripts/scan_public.py [--words 个人词表.txt]
    python scripts/scan_public.py --export 空目录      把要发布的文件另存一份，不带历史

要发布的文件 = 仓库里的文件（含还没提交、又没被忽略的）减去 scripts/public-exclude.txt。
通用规则（邮箱、用户目录、盘符路径、内网地址、密钥）写在这里，另外现场读本机的用户名和 git 身份；
账号名、项目名之类写进仓库外的词表，一行一个词，re: 开头按正则，# 开头是注释。词表按这个顺序找：
--words → 环境变量 AGENT_CONSOLE_SCAN_WORDS → 仓库旁边的 <仓库目录名>-local/scan-words.txt。
确认可以公开的写进 scripts/scan-allow.txt：文件通配 | 正则 | 理由。
没有命中退出码为 0，有命中为 1。没找到词表时不算过，退出码 3：确认只扫通用规则就加 --no-words。只看文件，不看 git 历史——历史里有作者邮箱，公开请用不带历史的新仓库。
"""
import argparse
from fnmatch import fnmatch
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
RULES = {
    "邮箱": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    "用户目录": r"(?i)(?:[A-Z]:|/[a-z])[\\/]+Users[\\/]+[^\\/\s\"'<>|%$*]+",
    "盘符路径": r"(?<![A-Za-z])[D-Z]:(?:\\+|/)[^\s\"'`<>|，。；、）)]+",
    "内网地址": r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}"
              r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})\b",
    "密钥": r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}"
          r"|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]+)",
}


def git(*args):
    hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, **hidden).stdout.decode("utf-8")


def lines(file):
    return [line.strip() for line in file.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def public_files():
    """Names relative to the repository, the excluded ones left out."""
    excluded = lines(REPO / "scripts/public-exclude.txt")
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    return sorted({name for name in listed if name and (REPO / name).is_file()
                   and not any(name.startswith(e) if e.endswith("/") else name == e for e in excluded)})


def words_file(given):
    given = given or os.environ.get("AGENT_CONSOLE_SCAN_WORDS")
    if given:
        if not Path(given).is_file():
            raise SystemExit(f"词表不存在：{given}")
        return Path(given)
    # 工作树里跑也要找到主仓库旁边那一份
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    main = Path(common).parent if common else REPO
    file = main.with_name(main.name + "-local") / "scan-words.txt"
    return file if file.is_file() else None


def public_github_owner():
    remote = git("remote", "get-url", "origin").strip()
    match = re.search(r"github\.com[:/]([^/\s]+)/[^/\s]+?$", remote, re.I)
    return match.group(1).lower() if match else ""


def identity():
    """本机身份。同时查全局与局部 git 身份，但排除 origin 公开 GitHub 仓库自身所属用户名。"""
    owner = public_github_owner()
    values = [
        os.environ.get("USERNAME", ""),
        git("config", "--global", "user.name").strip(),
        git("config", "--global", "user.email").strip(),
        git("config", "user.name").strip(),
        git("config", "user.email").strip(),
    ]
    return [v for v in dict.fromkeys(values)
            if len(v) >= (2 if not v.isascii() else 4)
            and v.lower() not in ("user", "admin", "root", "administrator", owner)]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="公开前扫个人内容")
    parser.add_argument("--words", help="个人词表，一行一个词")
    parser.add_argument("--no-words", action="store_true", help="没有个人词表也算过，知道没扫个人词")
    parser.add_argument("--export", help="命中 0 时把要发布的文件复制到这个空目录")
    options = parser.parse_args()

    rules = {name: re.compile(pattern) for name, pattern in RULES.items()}
    own = identity()
    if own:
        rules["本机身份"] = re.compile("|".join(map(re.escape, own)), re.I)
    source = words_file(options.words)
    words = lines(source) if source else []
    if words:
        rules["个人词表"] = re.compile("|".join(w[3:] if w.startswith("re:") else re.escape(w) for w in words), re.I)

    allow = []
    for row in lines(REPO / "scripts/scan-allow.txt"):
        glob, rest = row.split(" | ", 1)
        pattern, _ = rest.rsplit(" | ", 1)
        allow.append((glob, re.compile(pattern)))

    hits, allowed, names = [], 0, public_files()
    if not names:
        print("没跑成：git 没列出文件")
        return 2
    for name in names:
        data = (REPO / name).read_bytes()
        # 图标之类的二进制里随机字节会撞上邮箱和盘符的样子，只查身份和词表
        binary = b"\0" in data
        wanted = {k: v for k, v in rules.items() if not binary or k in ("本机身份", "个人词表")}
        for number, line in enumerate([name, *data.decode("utf-8", "ignore").splitlines()]):
            for rule, pattern in wanted.items():
                for match in pattern.finditer(line):
                    found = match.group()
                    if any(fnmatch(name, glob) and ok.search(found) for glob, ok in allow):
                        allowed += 1
                    else:
                        hits.append(f"{name}:{number or '文件名'}  [{rule}] {found[:80]}")

    for hit in hits:
        print(hit)
    print(f"扫了 {len(names)} 个要发布的文件，白名单放行 {allowed}。"
          + (f"命中 {len(hits)}。个人词表 {len(words)} 个词（{source}）。" if words else
             f"没扫个人词：没有个人词表，账号名、项目名这类没查。只看通用规则和本机身份，{f'命中 {len(hits)}' if hits else '没有命中'}。"))
    if hits:
        return 1
    if not words and not options.no_words:
        return 3
    if options.export:
        target = Path(options.export)
        if target.exists() and any(target.iterdir()):
            print(f"{target} 不是空目录，没有导出")
            return 2
        for name in names:
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, target / name)
        print(f"已导出到 {target}")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
