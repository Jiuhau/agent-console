# Agent Console

Agent Console は公式 CLI を直接起動し、サブスクリプション通信のリバースプロキシを使わない Windows 向けの軽量なマルチ AI CLI デスクトップシェルで、プラグインで複数アカウントの実際の利用枠、ボードでのタスク割り当て、サービス間の引き継ぎ、コンテキスト上限時の新規ウィンドウへの自動移行、エミュレーターの排他制御を一元管理できます。

![MIT License](https://img.shields.io/badge/License-MIT-green)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4)
![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-3776AB)
[![GitHub Release](https://img.shields.io/github/v/release/Jiuhau/agent-console)](https://github.com/Jiuhau/agent-console/releases/latest)

[简体中文](README.md) · [English](README.en.md) · **日本語**

![利用枠](docs/images/quota.png)

*すべての画面はデモデータを使用し、実際のアカウントは含みません。利用枠のページは任意のプラグイン Herdwarden が提供します。*

## シェルとプラグイン

[Agent Console](https://github.com/Jiuhau/agent-console) は中国語の画面、ナビゲーション、上部バー、ライト・ダークテーマ、通知領域のアイコン、要対応項目の一覧、初期設定、プラグイン管理を提供します。機能ページとデータは独立して公開されるプラグインが提供します。未導入時は案内ページに前提条件と導入手順を表示します。

| プラグイン | ページと機能 |
| --- | --- |
| [Herdwarden](https://github.com/Jiuhau/herdwarden) | 利用枠、ワークベンチ、タスク割り当て。残りの利用枠、ウィンドウ、バックグラウンドタスクを確認し、アカウントとモデルを指定して割り当てます。 |
| [EmuWarden](https://github.com/Jiuhau/emuwarden) | エミュレーター。ローカルの Android エミュレーターの稼働状態と利用者を確認し、起動・停止を制御します。 |

![初回起動](docs/images/first-run.png)

*シェルのみを導入した場合の初期設定画面。*

## 主な機能

| 機能 | 動作 |
| --- | --- |
| 要対応項目 | プラグインからの報告を集約し、ベルと通知領域のアイコンに件数を表示します。 |
| バックグラウンド実行 | ウィンドウを閉じても常駐します。終了するには通知領域のアイコンを右クリックして「退出」を選択します。 |
| サービス監視 | 監視対象に指定されたプラグインの API を再起動します。失敗が続くと原因とログの場所を通知します。 |
| ロールバック | プラグインの導入や更新に失敗した場合は元の状態に戻します。 |
| 診断 | 依存関係、プログラムファイル、ショートカット、プラグインを読み取り専用で検査します。 |

## 動作要件

- Windows 10 / 11
- Microsoft Edge WebView2 Runtime 118+
- Python 3.13+（Tkinter を含む。追加の Python パッケージは不要）

ランタイム未導入の新規環境での検証は未実施です。

## インストール

### 1 行でインストール

PowerShell 5.1 または 7 で実行します。main ブランチの未署名スクリプトを直接実行するため、事前に内容を確認してください。既定では最新の安定版シェルを導入して起動します。選択したすべての ZIP が各リリースの SHA256SUMS.txt と一致した場合のみ導入を開始します。

```powershell
& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString((Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/Jiuhau/agent-console/main/scripts/bootstrap.ps1' -ErrorAction Stop).RawContentStream.ToArray()).TrimStart([char]0xFEFF)))
```

コマンドの末尾に引数を追加します。`-DryRun` でオフライン確認、`-Version 2.5.0` でシェルの版を指定し、`-WithPlugins @('herdwarden','emuwarden')` で両プラグインの最新安定版を導入できます。導入後は各プラグインの「下一步」に従って設定します。このスクリプトでは `-InstallDir`、`-DataDir`、`-NoAutostart`、`-NoLaunch` も指定できます。

### 手動ダウンロードと検証

[最新リリース](https://github.com/Jiuhau/agent-console/releases/latest)から `agent-console-<バージョン>.zip` を取得します。プラグインは [Herdwarden](https://github.com/Jiuhau/herdwarden/releases) の `herdwarden-<バージョン>.zip` と [EmuWarden](https://github.com/Jiuhau/emuwarden/releases) の `emuwarden-<バージョン>.zip` です。

PowerShell で実際のファイル名に置き換え、各パッケージの Hash を該当バージョンの公開 SHA-256 値と照合します。完全に一致した場合のみシェルを展開するか、プラグインを取り込みます。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath ".\agent-console-2.5.0.zip"
```

展開先またはソースディレクトリで実行します。管理者権限は不要です。

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Launch
```

既定の導入先は `%LOCALAPPDATA%\Programs\AgentConsole`、設定、キャッシュ、プラグインの保存先は `%LOCALAPPDATA%\AgentConsole` です。保存先に他のプログラムが参照する `location.json` を作成し、現在のユーザーのスタートメニューとスタートアップにショートカットを追加します。

- `-InstallDir` と `-DataDir` で保存先を指定します。導入後に起動しない場合は `-Launch` を省略します。
- `-NoAutostart` でログイン時の自動起動を省略します。無効化には `install.ps1 -DisableAutostart` を単独で実行し、再有効化には `-Autostart` を付けて再インストールします。
- 更新時は新しいソースから `install.ps1` を再実行します。既存の保存先と自動起動設定を引き継ぎます。

**AI に依頼する場合のプロンプト**

> このプロジェクトをインストールしてください。まずソースディレクトリの install.md を最後まで読み、その手順に従ってください。

### 初回起動とプラグイン管理

1. 初期設定画面には必須・任意の手順が表示されます。スキップや画面の終了が可能です。全手順を完了またはスキップすると自動で閉じ、以後は表示されません。プラグインの本体を導入したことがある端末では表示されません。
2. 左上の「Agent 中控台」から管理画面を開きます。「从文件安装」で ZIP を取り込むか、「高级选项」→「添加来源」で HTTPS URL と SHA-256 を入力します。操作内容を確認してインストールを承認します。
3. 「下一步」に従って設定を完了します。プラグインディレクトリに直接配置したプラグインは実行できますが、更新は手動です。
4. プラグインカードの「卸载」を選択します。再導入用のデータは既定で保持されます。「删除本次及此前保留的数据（无法恢复）」を選択すると削除されます。

![プラグイン管理](docs/images/plugins.png)

### 診断

```powershell
python "$env:LOCALAPPDATA\Programs\AgentConsole\console_cli.py" doctor
```

終了コード 0 は全項目の合格を示します。失敗項目には対処方法が表示されます。既定の Python が古い場合は、導入完了時に表示されたコマンドを使用します。

### アンインストール

削除対象を確認してから `-Apply` を付けて実行します。

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1"
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\AgentConsole\uninstall.ps1" -Apply
```

- 既定ではシェル経由で導入したプラグインを停止し、各アンインストールコマンドを実行します。`-SkipPlugins` で省略できます。プラグインが作成した自動起動項目とスケジュールタスクは一覧に表示され、個別の処理が必要です。
- 設定とプラグインデータは既定で保持されます。`-RemoveData` でデータを削除できます。導入前から別のファイルがあった設定ディレクトリは保持されます。

## 動作の仕組み

1. シェルは `127.0.0.1` のランダムなポートでローカル Web サービスを起動し、WebView2 で画面を表示します。
2. ページを開くか更新すると、プラグインディレクトリを走査して `plugin.json` に従いページを登録します。
3. プラグインがローカル API を提供し、シェルは対応するトークンを付けてリクエストを転送します。

既定の設定で利用できます。チェック間隔と連続失敗時の通知回数は[設定](docs/config.md)を参照してください。

## セキュリティ上の制約

- Agent Console は独立した非公式ツールです。Herdr、AI サービス提供者、エミュレーターメーカーとの提携や承認はありません。
- プラグインは現在のユーザー権限で動作し、サンドボックスによる隔離はありません。ページのスクリプトはシェルと同じ権限を持ちます。信頼できるプラグインのみを導入してください。導入スクリプトは未署名です。
- Herdwarden の利用状況は予告なく停止する可能性のある非公開 API に依存する場合があります。複数アカウントの交代利用は規約違反となり、利用制限やアカウント停止につながる可能性があります。事前に規約を確認し、自己責任で利用してください。

## データとプライバシー

以下はシェルに関する説明です。プラグインと Microsoft WebView2 はそれぞれ独自にデータを処理します。

- テレメトリと自動更新チェックはありません。ユーザーが確認した HTTPS URL からのダウンロードと、操作に応じた既定ブラウザーでのダウンロードページ表示のみを行います。
- ローカル設定とプラグインディレクトリを読み取ります。`%USERPROFILE%\.agents\agents-registry.json` が存在する場合、プラグインの一覧表示用にアカウント名などの項目だけを取得します。AI のログイン情報は読み取りません。
- 関連プログラムの導入確認と診断では、保存先情報のファイル、自動起動項目、スケジュールタスクを参照します。

## トラブルシューティング

- **Python が古い、または Tkinter がない場合**。Tcl/Tk を含む Python 3.13 以降を導入し、端末を開き直して再試行します。
- **画面が表示されない場合**。診断を実行します。WebView2 がない場合は `winget install Microsoft.EdgeWebView2Runtime` を実行します。
- **画面の自動再読み込みや連続エラー**。MSI Afterburner と同時に導入されることが多い RivaTuner Statistics Server（RTSS）のオーバーレイが `msedgewebview2.exe` に注入され、クラッシュする場合があります。2 分間に最大 3 回自動復旧し、その後は再試行ボタンを表示します。RTSS で対象プロセスの個別設定を作成し、`Application detection level` を `None` に設定します。他の WebView2 アプリでもオーバーレイが無効になります。ログは設定ディレクトリの `webview.log` にあります。
- **更新後も旧版が稼働している場合**。通知領域のアイコンを右クリックして「退出」を選択し、再起動します。

## ドキュメントとライセンス

- [導入ガイド](install.md) · [プラグイン仕様](docs/plugin-contract.md) · [設定](docs/config.md)
- [開発・テスト・パッケージ作成](docs/development.md) · [貢献ガイド](CONTRIBUTING.md) · [変更履歴](CHANGELOG.md) · [セキュリティ](SECURITY.md)

本プロジェクトは [MIT ライセンス](LICENSE) を採用しています。`assets/` 内のロゴは各権利者に帰属します。WebView2 ローダーは付属のライセンスに従って配布されます。
