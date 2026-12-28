# 本机桌面面板的供应商图标

图标仅用于识别对应产品，不作为本面板的标志。各标识归各自公司所有，不在本项目的 MIT 许可范围内。原始配色与形状保留，统一放入 144 × 144 的透明画布，运行时完全离线。

| 文件 | 来源 |
| --- | --- |
| `codex.png` | OpenAI Academy 官方 [Codex 101 演示](https://d2xo500swnpgl1.cloudfront.net/uploads/oaiacademy/Codex-101-Introduction-Demo-32ffbb3c-85da-4da9-973d-5b39ea7d39fd-1773866180169.pdf#page=5) 的独立 Codex App 云形图像对象，不用通用 OpenAI 标志 |
| `claude.png` | [Claude Code 官方文档](https://code.claude.com/docs/en/overview) 的 192 像素橙色星芒站点图标 |
| `agy.png` | [Google Antigravity Press Assets](https://antigravity.google/press/) 的 Icon - Full Color，不用 Google G |
| `kimi.png` | [MoonshotAI 官方 Kimi Code 仓库 Original Logo](https://github.com/MoonshotAI/kimi-code/blob/main/KIMI%20CODE%20LOGO/Original%20Logo.png) |
| `pi.png` | Pi 官方图标 |

## WebView2

`webview2/` 包含 Microsoft.Web.WebView2 1.0.3650.58 官方 NuGet 包
`build/native/<arch>/WebView2Loader.dll` 及随包许可证和声明。加载器按 Python
进程架构选择，使用本机已有的 Edge WebView2 Runtime。
