# 贡献指南

在 Windows 上使用带 Tkinter 的 Python 3.13 以上版本和支持内置测试运行器的 Node.js。进入仓库根目录运行离线测试。

```powershell
python -B -m unittest discover -s tests
node --test tests/*.test.mjs
```

每次提交聚焦一项改动，用简短标题说明目的。提交前检查差异，排除个人设置、凭据、日志和构建产物。插件名称和页面登记放在来源清单里，外壳通过通用接口加载。

公开前运行 `python scripts/scan_public.py`，要求退出码为 0 且命中为 0。个人词表放在主仓库旁的 `<仓库目录名>-local/scan-words.txt`。提交 PR 时写明改动原因、验证命令和结果。
