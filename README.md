# Inoreader to Obsidian 📰→🧠

RSSリーダー（Inoreader）の「後で読む」記事を、Claude APIで自動要約してObsidianに保存するスクリプトです。

## こんな人向け

- 「後で読む」が「永遠に読まない」になっている
- 毎日大量の記事を効率よくインプットしたい
- 読んだ記事をナレッジとして蓄積・検索したい
- 英語記事も日本語で読みたい

## 機能

- ✅ Inoreader「後で読む」から記事を自動取得
- ✅ 記事本文をスクレイピング（Zenn, note, Qiita対応）
- ✅ **RSSとスクレイピング結果を比較し、長い方を自動採用**
- ✅ Claude API (Haiku) で日本語要約を生成
- ✅ Obsidian互換のMarkdownで保存
- ✅ タグ・優先度を自動付与
- ✅ 英語記事の自動翻訳
- ✅ 処理済み記事の重複防止
- ✅ トークン自動リフレッシュ

## 必要なもの

- Python 3.9以上
- Inoreader Pro ($79.99/年) - APIアクセスに必要
- Claude API Key ([Anthropic Console](https://console.anthropic.com/))
- Obsidian (無料)

## コスト目安

| 項目 | 月額 |
|------|------|
| Claude API (30記事/日) | 約 ¥1,000 |
| Inoreader Pro | 約 ¥1,000 |

## セットアップ

### 1. クローン

```bash
git clone https://github.com/YOUR_USERNAME/inoreader-to-obsidian.git
cd inoreader-to-obsidian
```

### 2. 仮想環境作成

```bash
python -m venv venv

# Windows
.\venv\Scripts\Activate.ps1

# Mac/Linux
source venv/bin/activate
```

### 3. パッケージインストール

```bash
pip install -r requirements.txt
```

### 4. 設定ファイル作成

```bash
cp config.example.json config.json
```

`config.json` を編集：

```json
{
    "inoreader_token": "YOUR_ACCESS_TOKEN",
    "inoreader_refresh_token": "YOUR_REFRESH_TOKEN",
    "inoreader_client_id": "YOUR_CLIENT_ID",
    "inoreader_client_secret": "YOUR_CLIENT_SECRET",
    "claude_api_key": "sk-ant-xxxxx",
    "obsidian_base_path": "C:\\your\\obsidian\\vault\\Inbox",
    "claude_model": "claude-haiku-4-5-20251001",
    "max_articles_per_run": 50,
    "unstar_after_process": true
}
```

### 5. Inoreaderトークン取得

<details>
<summary>詳細手順（クリックで展開）</summary>

1. [Inoreader Developer Console](https://www.inoreader.com/developers/app/console) でアプリ作成
2. 設定：
   - リダイレクトURI: `http://localhost`
   - OAuthスコープ: 読み書き
3. ブラウザでアクセス：

```
https://www.inoreader.com/oauth2/auth?client_id=YOUR_CLIENT_ID&redirect_uri=http://localhost&response_type=code&scope=read%20write&state=auth123
```

4. 認証後、URLの `code=xxxxx` をコピー

5. トークン取得（PowerShell）：

```powershell
$body = @{
    code = "認証コード"
    redirect_uri = "http://localhost"
    client_id = "YOUR_CLIENT_ID"
    client_secret = "YOUR_CLIENT_SECRET"
    grant_type = "authorization_code"
}
Invoke-RestMethod -Uri "https://www.inoreader.com/oauth2/token" -Method Post -Body $body
```

6. `access_token` と `refresh_token` を config.json に設定

</details>

## 使い方

### 基本実行

```bash
python main.py
```

### オプション

```bash
# 失敗した記事の一覧表示
python main.py --show-failed

# 失敗した記事を再処理
python main.py --retry-failed
```

### 定期実行（Windows）

1. タスクスケジューラを開く
2. 基本タスクの作成
3. トリガー: 毎日（好きな時間）
4. 操作: `run.bat` を指定

## 出力例

```markdown
---
created: 2024-12-29
source: https://example.com/article
priority: high
domain: AI
tags:
  - tech/AI/Claude
  - use/業務効率化
---

# 記事タイトル

## 3行要約
- 最重要ポイント
- 次に重要なポイント
- 実務的な示唆

## 詳細サマリー
300-500字の詳細な要約...

## 原文リンク
https://example.com/article
```

## カスタマイズ

### タグ体系の変更

`main.py` の `SYSTEM_PROMPT` を編集してください。

### 対応サイトの追加

`ArticleScraper` クラスに専用メソッドを追加：

```python
SPECIAL_SITES = {
    'zenn.dev': '_scrape_zenn',
    'your-site.com': '_scrape_your_site',  # 追加
}

def _scrape_your_site(self, url: str) -> str:
    # カスタムスクレイピング
    pass
```

## 制限事項

- Inoreader API: 1日100件まで
- 一部サイトはスクレイピングできない場合あり（RSSコンテンツで代替）

## コンテンツ取得の仕組み

RSSフィードには「要約のみ」のものも多いため、以下のロジックで最適なコンテンツを取得します：

1. URLから記事本文をスクレイピング
2. RSSコンテンツとスクレイピング結果を比較
3. **長い方を自動採用**（最低200文字の閾値あり）

```
RSSが要約のみ → スクレイピングで全文取得
スクレイピング失敗 → RSSで代替
両方取得成功 → 長い方を採用
```

## ライセンス

MIT License

## 作者

[@niicat](https://zenn.dev/niicat)
