#!/usr/bin/env python3
"""
Inoreader → Claude API → Obsidian 記事要約自動化スクリプト

処理フロー:
1. Inoreaderの「後で読む」(Starred)記事を取得
2. 記事本文をスクレイピング（Zenn等の特殊サイト対応）
3. Claude API (Haiku)で要約生成
4. 指定フォーマットでMDファイル生成
5. Obsidianフォルダに保存
6. 処理済みマークを付与
"""

import os
import re
import json
import time
import hashlib
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from anthropic import Anthropic

# ロギング設定
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('article_processor.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)


class Config:
    """設定管理クラス"""
    
    def __init__(self, config_path: str = "config.json"):
        self.config_path = config_path
        self._load_config()
    
    def _load_config(self):
        """設定ファイルを読み込み"""
        if not os.path.exists(self.config_path):
            raise FileNotFoundError(
                f"設定ファイルが見つかりません: {self.config_path}\n"
                "config.example.json をコピーして config.json を作成してください。"
            )
        
        with open(self.config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        # 必須設定
        self.inoreader_token = config.get('inoreader_token')
        self.claude_api_key = config.get('claude_api_key')
        self.obsidian_base_path = config.get('obsidian_base_path', r'C:\Main_brain\Main_brain\00_Inbox')
        
        # リフレッシュトークン関連（オプションだが推奨）
        self.inoreader_refresh_token = config.get('inoreader_refresh_token')
        self.inoreader_client_id = config.get('inoreader_client_id')
        self.inoreader_client_secret = config.get('inoreader_client_secret')
        
        # オプション設定
        self.claude_model = config.get('claude_model', 'claude-haiku-4-5-20251001')
        self.max_articles_per_run = config.get('max_articles_per_run', 50)
        self.processed_file = config.get('processed_file', 'processed_articles.json')
        self.unstar_after_process = config.get('unstar_after_process', True)
        
        # 検証
        if not self.inoreader_token:
            raise ValueError("inoreader_token が設定されていません")
        if not self.claude_api_key:
            raise ValueError("claude_api_key が設定されていません")
        
        # リフレッシュトークン警告
        if not self.inoreader_refresh_token:
            logger.warning("inoreader_refresh_token が未設定です。トークン期限切れ時に手動更新が必要になります。")


class ProcessedArticlesTracker:
    """処理済み記事の追跡"""
    
    def __init__(self, filepath: str):
        self.filepath = filepath
        self.processed = self._load()
    
    def _load(self) -> dict:
        if os.path.exists(self.filepath):
            with open(self.filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        return {}
    
    def save(self):
        with open(self.filepath, 'w', encoding='utf-8') as f:
            json.dump(self.processed, f, ensure_ascii=False, indent=2)
    
    def is_processed(self, url: str) -> bool:
        url_hash = hashlib.md5(url.encode()).hexdigest()
        return url_hash in self.processed
    
    def has_error(self, url: str) -> bool:
        """処理済みだがエラーがあったかどうか"""
        url_hash = hashlib.md5(url.encode()).hexdigest()
        if url_hash in self.processed:
            return self.processed[url_hash].get('error') is not None
        return False
    
    def mark_processed(self, url: str, title: str, filepath: str, error: str = None):
        url_hash = hashlib.md5(url.encode()).hexdigest()
        self.processed[url_hash] = {
            'url': url,
            'title': title,
            'filepath': filepath,
            'processed_at': datetime.now().isoformat(),
            'error': error  # エラー情報（なければNone）
        }
        self.save()
    
    def get_failed_count(self) -> int:
        """エラーのあった記事数を返す"""
        return sum(1 for item in self.processed.values() if item.get('error'))


class InoreaderClient:
    """Inoreader API クライアント（リフレッシュトークン対応）"""
    
    BASE_URL = "https://www.inoreader.com/reader/api/0"
    TOKEN_URL = "https://www.inoreader.com/oauth2/token"
    
    def __init__(self, config: 'Config'):
        self.config = config
        self.token = config.inoreader_token
        self.headers = {
            'Authorization': f'Bearer {self.token}'
        }
    
    def _refresh_token(self) -> bool:
        """アクセストークンをリフレッシュ"""
        if not self.config.inoreader_refresh_token:
            logger.error("リフレッシュトークンが設定されていません")
            return False
        
        if not self.config.inoreader_client_id or not self.config.inoreader_client_secret:
            logger.error("client_id または client_secret が設定されていません")
            return False
        
        try:
            response = requests.post(self.TOKEN_URL, data={
                'refresh_token': self.config.inoreader_refresh_token,
                'client_id': self.config.inoreader_client_id,
                'client_secret': self.config.inoreader_client_secret,
                'grant_type': 'refresh_token'
            })
            response.raise_for_status()
            
            token_data = response.json()
            new_access_token = token_data.get('access_token')
            new_refresh_token = token_data.get('refresh_token')
            
            if new_access_token:
                # トークンを更新
                self.token = new_access_token
                self.headers['Authorization'] = f'Bearer {new_access_token}'
                
                # config.jsonに保存
                self._save_tokens(new_access_token, new_refresh_token)
                
                logger.info("トークンをリフレッシュしました")
                return True
            
            return False
            
        except requests.RequestException as e:
            logger.error(f"トークンリフレッシュエラー: {e}")
            return False
    
    def _save_tokens(self, access_token: str, refresh_token: str = None):
        """新しいトークンをconfig.jsonに保存"""
        try:
            config_path = self.config.config_path
            with open(config_path, 'r', encoding='utf-8') as f:
                config_data = json.load(f)
            
            config_data['inoreader_token'] = access_token
            if refresh_token:
                config_data['inoreader_refresh_token'] = refresh_token
            
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(config_data, f, ensure_ascii=False, indent=2)
            
            logger.info("トークンをconfig.jsonに保存しました")
        except Exception as e:
            logger.warning(f"トークン保存エラー（動作は継続）: {e}")
    
    def _request_with_retry(self, method: str, url: str, **kwargs) -> requests.Response:
        """リトライ付きリクエスト（401エラー時にトークンリフレッシュ）"""
        response = requests.request(method, url, headers=self.headers, **kwargs)
        
        if response.status_code == 401:
            logger.info("トークン期限切れ、リフレッシュを試行...")
            if self._refresh_token():
                # リフレッシュ成功、再リクエスト
                response = requests.request(method, url, headers=self.headers, **kwargs)
        
        return response
    
    def get_starred_articles(self, limit: int = 50) -> list:
        """後で読む(Starred)記事を取得"""
        url = f"{self.BASE_URL}/stream/contents/user/-/state/com.google/starred"
        params = {
            'n': limit,
            'output': 'json'
        }
        
        try:
            response = self._request_with_retry('GET', url, params=params)
            response.raise_for_status()
            data = response.json()
            
            articles = []
            for item in data.get('items', []):
                article = {
                    'id': item.get('id'),
                    'title': item.get('title', 'タイトルなし'),
                    'url': self._extract_url(item),
                    'content': item.get('summary', {}).get('content', ''),
                    'published': item.get('published', 0),
                    'origin': item.get('origin', {}).get('title', '')
                }
                if article['url']:
                    articles.append(article)
            
            logger.info(f"Inoreaderから {len(articles)} 件の記事を取得しました")
            return articles
            
        except requests.RequestException as e:
            logger.error(f"Inoreader API エラー: {e}")
            return []
    
    def _extract_url(self, item: dict) -> Optional[str]:
        """記事のURLを抽出"""
        # canonicalを優先
        for link in item.get('canonical', []):
            if 'href' in link:
                return link['href']
        
        # alternateから取得
        for link in item.get('alternate', []):
            if 'href' in link:
                return link['href']
        
        return None
    
    def unstar_article(self, article_id: str) -> bool:
        """記事のスターを解除"""
        url = f"{self.BASE_URL}/edit-tag"
        data = {
            'r': 'user/-/state/com.google/starred',
            'i': article_id
        }
        
        try:
            response = self._request_with_retry('POST', url, data=data)
            response.raise_for_status()
            return True
        except requests.RequestException as e:
            logger.error(f"スター解除エラー: {e}")
            return False


class ArticleScraper:
    """記事本文スクレイピング"""
    
    # Zennなど特殊対応が必要なサイト
    SPECIAL_SITES = {
        'zenn.dev': '_scrape_zenn',
        'note.com': '_scrape_note',
        'qiita.com': '_scrape_qiita',
    }
    
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        })
    
    def get_article_content(self, url: str, rss_content: str = '') -> str:
        """記事本文を取得（URL優先、RSSと比較して長い方を採用）"""
        
        # RSSコンテンツを整形（比較用）
        rss_text = ''
        if rss_content:
            soup = BeautifulSoup(rss_content, 'html.parser')
            rss_text = soup.get_text(separator='\n', strip=True)
        
        domain = urlparse(url).netloc.replace('www.', '')
        
        # 特殊サイトの処理
        scraped_content = ''
        for site_domain, method_name in self.SPECIAL_SITES.items():
            if site_domain in domain:
                method = getattr(self, method_name)
                scraped_content = method(url) or ''
                break
        
        # 通常のスクレイピング
        if not scraped_content:
            scraped_content = self._scrape_generic(url) or ''
        
        # スクレイピング結果とRSSコンテンツを比較して長い方を採用
        scraped_len = len(scraped_content)
        rss_len = len(rss_text)
        
        logger.debug(f"スクレイピング: {scraped_len}文字, RSS: {rss_len}文字")
        
        # 最低限の長さ（200文字）を満たすかチェック
        MIN_CONTENT_LENGTH = 200
        
        if scraped_len >= MIN_CONTENT_LENGTH and scraped_len >= rss_len:
            # スクレイピング成功、かつRSSより長い
            logger.info(f"スクレイピング採用: {scraped_len}文字")
            return scraped_content
        elif rss_len >= MIN_CONTENT_LENGTH and rss_len > scraped_len:
            # RSSの方が長い
            logger.info(f"RSSコンテンツ採用: {rss_len}文字")
            return rss_text
        elif scraped_len > 0:
            # どちらも短いが、スクレイピング結果がある
            logger.warning(f"コンテンツが短い（スクレイピング採用）: {scraped_len}文字")
            return scraped_content
        elif rss_len > 0:
            # スクレイピング失敗、RSSで代替
            logger.warning(f"スクレイピング失敗、RSS採用: {rss_len}文字")
            return rss_text
        else:
            logger.error(f"本文取得失敗: {url}")
            return "記事本文を取得できませんでした。"
    
    def _scrape_generic(self, url: str) -> str:
        """汎用スクレイピング"""
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            response.encoding = response.apparent_encoding
            
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # 不要な要素を除去
            for tag in soup(['script', 'style', 'nav', 'header', 'footer', 
                           'aside', 'form', 'iframe', 'noscript']):
                tag.decompose()
            
            # 記事本文を探す（優先度順）
            selectors = [
                'article',
                '[role="main"]',
                '.post-content',
                '.article-content',
                '.entry-content',
                '.content',
                'main',
                '.post-body',
                '#content',
            ]
            
            for selector in selectors:
                element = soup.select_one(selector)
                if element:
                    text = element.get_text(separator='\n', strip=True)
                    if len(text) > 200:
                        return text
            
            # フォールバック: bodyから取得
            body = soup.find('body')
            if body:
                return body.get_text(separator='\n', strip=True)[:10000]
            
            return ""
            
        except Exception as e:
            logger.warning(f"スクレイピングエラー ({url}): {e}")
            return ""
    
    def _scrape_zenn(self, url: str) -> str:
        """Zenn専用スクレイピング"""
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Zennの記事本文セレクタ
            article = soup.select_one('.znc, article.View_content__b_Yyj, [class*="ArticleContent"]')
            
            if article:
                # コードブロックを整形
                for code in article.find_all('pre'):
                    code.insert_before('\n```\n')
                    code.insert_after('\n```\n')
                
                return article.get_text(separator='\n', strip=True)
            
            return self._scrape_generic(url)
            
        except Exception as e:
            logger.warning(f"Zennスクレイピングエラー: {e}")
            return self._scrape_generic(url)
    
    def _scrape_note(self, url: str) -> str:
        """note専用スクレイピング"""
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # noteの記事本文
            article = soup.select_one('.note-common-styles__textnote-body')
            
            if article:
                return article.get_text(separator='\n', strip=True)
            
            return self._scrape_generic(url)
            
        except Exception as e:
            logger.warning(f"noteスクレイピングエラー: {e}")
            return self._scrape_generic(url)
    
    def _scrape_qiita(self, url: str) -> str:
        """Qiita専用スクレイピング"""
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Qiitaの記事本文
            article = soup.select_one('.it-MdContent')
            
            if article:
                return article.get_text(separator='\n', strip=True)
            
            return self._scrape_generic(url)
            
        except Exception as e:
            logger.warning(f"Qiitaスクレイピングエラー: {e}")
            return self._scrape_generic(url)


class ArticleSummarizer:
    """Claude APIによる記事要約"""
    
    SYSTEM_PROMPT = """あなたは技術記事の要約専門家です。与えられた記事を分析し、指定されたJSON形式で要約を生成してください。

## 言語ルール
- 英語記事の場合：日本語に翻訳して要約する
- その他の言語：日本語に翻訳して要約する
- 出力は常に日本語で統一する
- 記事タイトルも日本語に翻訳する

## ユーザーのコンテキスト
ユーザーは以下の業務を担当しています：
- ASJ本業: IR、経営企画、情報セキュリティ委員長（ISMS/PCIDSS/プライバシーマーク）
- AI Security事業: AIガバナンス構築支援、AIMS認証支援コンサル
- 社労士業務: 社労士講師、実務、試験対策

これらの文脈で「活用可能性」を評価してください。

## タグ付与ルール

### 技術領域タグ (tech/) - 記事の主題に応じて1-3個選定

**AI関連**
- tech/AI/Claude - Claude関連
- tech/AI/ChatGPT - ChatGPT/OpenAI関連
- tech/AI/LLM - LLM一般
- tech/AI/画像生成 - 画像生成AI
- tech/AI/エージェント - AIエージェント
- tech/AI/MCP - Model Context Protocol

**AIガバナンス・セキュリティ**
- tech/AIガバナンス - AIガバナンス全般
- tech/AIガバナンス/AIMS - AI Management System（ISO42001等）
- tech/AIガバナンス/リスク管理 - AIリスクアセスメント
- tech/AIガバナンス/倫理 - AI倫理・責任あるAI

**情報セキュリティ**
- tech/情報セキュリティ - 情報セキュリティ全般
- tech/情報セキュリティ/認証規格 - 各種認証・規格の技術面
- tech/情報セキュリティ/脅威対策 - サイバー攻撃・脅威対応

**ツール・開発**
- tech/Obsidian - Obsidian関連
- tech/開発/Python - Python開発
- tech/開発/自動化 - 自動化・効率化ツール

**その他**
- tech/HR-Tech - 人事労務テック
- tech/会計/IFRS - IFRS会計基準
- 上記にない場合は適切な階層タグを新規作成

### 活用文脈タグ (use/) - どう使えるかに応じて1-2個選定
- use/業務効率化 - 日常業務の効率化
- use/自動化 - プロセス自動化
- use/ナレッジ管理 - 知識管理・整理
- use/意思決定 - 経営判断・投資判断の参考
- use/コンテンツ作成 - 資料・文書作成
- use/学習教材 - 研修・講義ネタ
- use/トレンド把握 - 業界動向の把握
- use/顧客提案 - クライアントへの提案材料

### 業務領域タグ (work/) - 関連する業務に応じて1-3個選定

**ASJ本業**
- work/IR - 投資家向け広報
- work/経営企画 - 経営戦略・M&A
- work/IFRS - 国際会計基準対応

**情報セキュリティ（ASJ委員長業務）**
- work/情報セキュリティ - 情報セキュリティ全般・複合的な内容
- work/情報セキュリティ/ISMS - ISO27001関連
- work/情報セキュリティ/PCIDSS - カード情報セキュリティ
- work/情報セキュリティ/プライバシーマーク - 個人情報保護

**AI Security事業（新規コンサル事業）**
- work/AI-Security事業 - 事業全般・営業・企画
- work/AI-Security事業/AIMS認証支援 - ISO42001等の認証取得支援
- work/AI-Security事業/AIガバナンス構築 - 顧客のAIガバナンス体制構築
- work/AI-Security事業/研修 - AI活用・リスク管理研修

**社労士業務**
- work/社労士 - 社労士業務全般
- work/社労士/講師 - 社労士講師業務
- work/社労士/実務 - 社労士実務
- work/社労士/試験対策 - 社労士試験関連

## tech/ と work/ の使い分け
- tech/: 技術・概念として（例：tech/AIガバナンス/AIMS）
- work/: 業務・仕事として（例：work/AI-Security事業/AIMS認証支援）
→ 同じ概念でも両方該当する場合は両方付与してOK

## Priority判定基準
- high: 今すぐ実務に使える、または重要な意思決定に影響する
- medium: 近い将来使える可能性がある、知識として価値が高い
- low: 参考程度、いつか役立つかもしれない

## content_type判定基準
- 記事: 一般的なブログ記事、解説記事
- 論文: 学術論文、研究レポート
- ニュース: ニュース記事、プレスリリース
- ツール紹介: ツール、サービス、製品の紹介
- リリースノート: ソフトウェアの更新情報

## 重要な注意事項
- 必ず有効なJSON形式で出力してください
- JSONの前後に余計なテキストを入れないでください
- マークダウンのコードブロック（```）で囲まないでください
- タグは合計で5-8個程度を目安に
- 詳細サマリーは「この要約だけ読めば記事の価値が得られる」レベルを目指す
- 活用可能性は該当しないものも「-」で省略せず明記"""

    OUTPUT_FORMAT = '''以下のJSON形式のみを出力してください:
{
    "title_ja": "日本語タイトル（英語記事の場合は翻訳）",
    "original_language": "en/ja/zh/ko/etc（元記事の言語）",
    "content_type": "記事/論文/ニュース/ツール紹介/リリースノート",
    "priority": "high/medium/low（実務への即効性で判断）",
    "domain": "AI/セキュリティ/HR-Tech/法務/経営/その他（主要ドメイン1つ）",
    "tags": {
        "tech": ["tech/AI/Claude", "tech/AI/MCP"],
        "use": ["use/業務効率化", "use/自動化"],
        "work": ["work/AI-Security事業", "work/情報セキュリティ"]
    },
    "summary_3lines": [
        "最も重要なポイント",
        "次に重要なポイント", 
        "実務的な示唆"
    ],
    "detailed_summary": "300-500字程度の詳細要約。単なる要点列挙ではなく、文脈や背景も含めて「この記事を読まなくても内容が理解できる」レベルで記述",
    "key_points": [
        {"title": "ポイント1のタイトル", "description": "説明"},
        {"title": "ポイント2のタイトル", "description": "説明"},
        {"title": "ポイント3のタイトル", "description": "説明"}
    ],
    "data_numbers": "記事内の重要な数値、統計、ベンチマーク結果など（なければ「特になし」）",
    "applicability": {
        "asj_main": "IR/経営企画/情報セキュリティ等での活用可能性（なければ「-」）",
        "ai_security": "コンサル提案/AIMS認証支援/営業資料等での活用可能性（なければ「-」）",
        "sharoushi": "講義ネタ/実務効率化/試験対策等での活用可能性（なければ「-」）",
        "personal": "資格取得/スキルアップ/知識拡充等での活用可能性（なければ「-」）"
    },
    "related_keywords": ["関連概念1", "関連概念2", "関連概念3（既存ノートとのリンクを意識）"]
}'''

    def __init__(self, api_key: str, model: str = "claude-haiku-4-5-20251001"):
        self.client = Anthropic(api_key=api_key)
        self.model = model
    
    def summarize(self, title: str, url: str, content: str, max_retries: int = 3) -> dict:
        """記事を要約（リトライ付き）"""
        
        # コンテンツが長すぎる場合は切り詰め（トークン節約）
        if len(content) > 15000:
            content = content[:15000] + "\n\n[...記事の続きは省略...]"
        
        # コンテンツが短すぎる場合
        if len(content) < 50:
            logger.warning(f"コンテンツが短すぎます: {len(content)}文字")
            return self._create_fallback_summary(title, url, content, "コンテンツが短すぎます")

        user_message = f"""以下の記事を要約してください。JSONのみを出力してください。

## 記事情報
タイトル: {title}
URL: {url}

## 記事本文
{content}

## 出力形式
{self.OUTPUT_FORMAT}

重要: 上記のJSON形式のみを出力してください。"""

        last_error = None
        for attempt in range(max_retries):
            try:
                response = self.client.messages.create(
                    model=self.model,
                    max_tokens=2500,
                    system=self.SYSTEM_PROMPT,
                    messages=[
                        {"role": "user", "content": user_message}
                    ]
                )
                
                # レスポンスからJSONを抽出
                response_text = response.content[0].text.strip()
                
                # デバッグログ
                logger.debug(f"API Response (attempt {attempt + 1}): {response_text[:500]}...")
                
                # JSON部分を抽出
                result = self._parse_json_response(response_text)
                if result:
                    return result
                
                last_error = "JSONパース失敗"
                logger.warning(f"JSONパース失敗 (attempt {attempt + 1}/{max_retries}): {response_text[:200]}")
                
            except Exception as e:
                last_error = str(e)
                logger.warning(f"API呼び出しエラー (attempt {attempt + 1}/{max_retries}): {e}")
                time.sleep(2)  # リトライ前に少し待機
        
        # 全てのリトライが失敗
        logger.error(f"要約生成に失敗しました（{max_retries}回リトライ済み）: {last_error}")
        return self._create_fallback_summary(title, url, content, last_error)
    
    def _parse_json_response(self, response_text: str) -> Optional[dict]:
        """レスポンスからJSONを抽出してパース"""
        
        # 1. そのままパースを試みる
        try:
            return json.loads(response_text)
        except json.JSONDecodeError:
            pass
        
        # 2. ```json ... ``` を除去してパース
        cleaned = re.sub(r'^```(?:json)?\s*', '', response_text)
        cleaned = re.sub(r'\s*```$', '', cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        
        # 3. 最初の { から最後の } までを抽出
        json_match = re.search(r'\{[\s\S]*\}', response_text)
        if json_match:
            try:
                return json.loads(json_match.group())
            except json.JSONDecodeError:
                pass
        
        return None
    
    def _create_fallback_summary(self, title: str, url: str, content: str, error_reason: str) -> dict:
        """エラー時のフォールバック要約（コンテンツを活用）"""
        
        # タイトルから言語を推定
        is_english = bool(re.search(r'^[A-Za-z0-9\s\-:]+$', title[:50]))
        original_language = "en" if is_english else "ja"
        
        # コンテンツから先頭部分を整形して使用
        if content and len(content) > 100:
            # 改行で分割して、空行を除去し、先頭の意味のある行を取得
            lines = [l.strip() for l in content.split('\n') if l.strip()]
            
            # 詳細サマリー用：先頭500文字程度を整形
            summary_text = ' '.join(lines)[:500]
            if len(content) > 500:
                summary_text += "..."
            
            # キーポイント抽出（見出しっぽい行を探す）
            key_points = []
            for line in lines[:30]:
                # 数字付きリストや見出しっぽいものを抽出
                if re.match(r'^(\d+[\.\)]\s*|#+\s*|【.+】|■|●)', line):
                    clean_line = re.sub(r'^(\d+[\.\)]\s*|#+\s*|【|】|■|●)', '', line).strip()
                    if 5 < len(clean_line) < 100:
                        key_points.append({"title": clean_line[:30], "description": clean_line})
                        if len(key_points) >= 3:
                            break
        else:
            summary_text = "記事本文を取得できませんでした。"
            key_points = []
        
        return {
            "title_ja": title,
            "original_language": original_language,
            "content_type": "記事",
            "priority": "medium",
            "domain": "その他",
            "tags": {"tech": ["tech/要確認"], "use": ["use/トレンド把握"], "work": []},
            "summary_3lines": [
                f"【要確認】自動要約に失敗しました（理由: {error_reason[:50]}）",
                f"タイトル: {title[:50]}",
                "手動で内容を確認してください"
            ],
            "detailed_summary": summary_text,
            "key_points": key_points if key_points else [{"title": "要確認", "description": "自動抽出に失敗したため、原文を確認してください"}],
            "data_numbers": "特になし",
            "applicability": {
                "asj_main": "要確認",
                "ai_security": "要確認",
                "sharoushi": "要確認",
                "personal": "要確認"
            },
            "related_keywords": [],
            "_error": error_reason  # エラー理由を記録
        }


class MarkdownGenerator:
    """Obsidian用Markdownファイル生成"""
    
    def __init__(self, base_path: str):
        self.base_path = Path(base_path)
    
    def generate_and_save(self, url: str, summary: dict) -> str:
        """Markdownを生成して保存"""
        today = datetime.now()
        
        # 月別フォルダを作成
        month_folder = self.base_path / today.strftime('%Y-%m')
        month_folder.mkdir(parents=True, exist_ok=True)
        
        # ファイル名を生成（不正な文字を除去）
        safe_title = self._sanitize_filename(summary.get('title_ja', 'untitled'))
        filename = f"{today.strftime('%Y-%m-%d')}_{safe_title}.md"
        filepath = month_folder / filename
        
        # 重複回避
        counter = 1
        while filepath.exists():
            filename = f"{today.strftime('%Y-%m-%d')}_{safe_title}_{counter}.md"
            filepath = month_folder / filename
            counter += 1
        
        # Markdown生成
        md_content = self._generate_markdown(url, summary, today)
        
        # 保存
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(md_content)
        
        logger.info(f"保存完了: {filepath}")
        return str(filepath)
    
    def _sanitize_filename(self, title: str) -> str:
        """ファイル名として安全な文字列に変換"""
        # 不正な文字を除去
        invalid_chars = r'<>:"/\|?*'
        for char in invalid_chars:
            title = title.replace(char, '')
        
        # 長すぎる場合は切り詰め
        if len(title) > 50:
            title = title[:50]
        
        return title.strip()
    
    def _generate_markdown(self, url: str, summary: dict, date: datetime) -> str:
        """Markdownコンテンツを生成"""
        
        # タグを整形
        all_tags = []
        for category in ['tech', 'use', 'work']:
            all_tags.extend(summary.get('tags', {}).get(category, []))
        tags_yaml = '\n'.join([f'  - {tag}' for tag in all_tags]) if all_tags else '  - untagged'
        
        # 3行要約
        summary_3lines = summary.get('summary_3lines', [])
        summary_3lines_md = '\n'.join([f'- {line}' for line in summary_3lines])
        
        # キーポイント
        key_points = summary.get('key_points', [])
        key_points_md = '\n'.join([
            f"- **{kp.get('title', '')}**: {kp.get('description', '')}" 
            for kp in key_points
        ]) if key_points else '- 特になし'
        
        # 関連キーワード
        keywords = summary.get('related_keywords', [])
        keywords_md = ' '.join([f'`[[{kw}]]`' for kw in keywords]) if keywords else ''
        
        # 活用可能性
        applicability = summary.get('applicability', {})
        
        md = f'''---
created: {date.strftime('%Y-%m-%d')}
source: {url}
original_language: {summary.get('original_language', 'unknown')}
status: inbox
last_verified: {date.strftime('%Y-%m-%d')}
freshness: current
content_type: {summary.get('content_type', '記事')}
priority: {summary.get('priority', 'medium')}
domain: {summary.get('domain', 'その他')}
tags:
{tags_yaml}
related: []
---

# {summary.get('title_ja', 'タイトルなし')}

## 3行要約
{summary_3lines_md}

## 詳細サマリー
{summary.get('detailed_summary', '')}

## キーポイント
{key_points_md}

## 数字・データ
{summary.get('data_numbers', '特になし')}

## 活用可能性
- **ASJ本業**: {applicability.get('asj_main', '-')}
- **AI Security事業**: {applicability.get('ai_security', '-')}
- **社労士業務**: {applicability.get('sharoushi', '-')}
- **個人学習**: {applicability.get('personal', '-')}

## 関連キーワード
{keywords_md}

## 原文リンク
{url}

## メモ欄

'''
        return md


class ArticleProcessor:
    """メイン処理クラス"""
    
    def __init__(self, config: Config):
        self.config = config
        self.inoreader = InoreaderClient(config)  # configオブジェクト全体を渡す
        self.scraper = ArticleScraper()
        self.summarizer = ArticleSummarizer(config.claude_api_key, config.claude_model)
        self.md_generator = MarkdownGenerator(config.obsidian_base_path)
        self.tracker = ProcessedArticlesTracker(config.processed_file)
    
    def process_all(self, retry_failed: bool = False):
        """全ての後で読む記事を処理
        
        Args:
            retry_failed: Trueの場合、以前失敗した記事も再処理する
        """
        logger.info("=== 記事処理開始 ===")
        
        # 後で読む記事を取得
        articles = self.inoreader.get_starred_articles(self.config.max_articles_per_run)
        
        if not articles:
            logger.info("処理する記事がありません")
            return
        
        processed_count = 0
        skipped_count = 0
        error_count = 0
        
        for article in articles:
            url = article['url']
            title = article['title']
            
            # 処理済みチェック
            if self.tracker.is_processed(url):
                # 失敗記事の再処理モード
                if retry_failed and self.tracker.has_error(url):
                    logger.info(f"再処理（前回失敗）: {title}")
                else:
                    logger.info(f"スキップ（処理済み）: {title}")
                    skipped_count += 1
                    continue
            
            try:
                logger.info(f"処理中: {title}")
                
                # 1. 記事本文を取得
                content = self.scraper.get_article_content(url, article.get('content', ''))
                
                # 2. Claude APIで要約
                summary = self.summarizer.summarize(title, url, content)
                
                # 3. Markdownを生成・保存
                filepath = self.md_generator.generate_and_save(url, summary)
                
                # 4. 処理済みとしてマーク（エラー情報も記録）
                error_info = summary.get('_error')
                self.tracker.mark_processed(url, title, filepath, error_info)
                
                # 5. スターを解除（オプション、エラーがない場合のみ）
                if self.config.unstar_after_process and not error_info:
                    self.inoreader.unstar_article(article['id'])
                
                processed_count += 1
                
                # API レート制限対策
                time.sleep(1)
                
            except Exception as e:
                logger.error(f"エラー ({title}): {e}")
                error_count += 1
                continue
        
        logger.info(f"=== 処理完了 ===")
        logger.info(f"処理: {processed_count}件, スキップ: {skipped_count}件, エラー: {error_count}件")


def main():
    """メイン関数"""
    import argparse
    
    parser = argparse.ArgumentParser(description='Inoreader記事を要約してObsidianに保存')
    parser.add_argument('--retry-failed', action='store_true', 
                        help='前回失敗した記事を再処理する')
    parser.add_argument('--show-failed', action='store_true',
                        help='失敗した記事の一覧を表示')
    args = parser.parse_args()
    
    try:
        config = Config()
        processor = ArticleProcessor(config)
        
        if args.show_failed:
            # 失敗記事の一覧表示
            failed_count = processor.tracker.get_failed_count()
            print(f"\n失敗した記事: {failed_count}件")
            for url_hash, item in processor.tracker.processed.items():
                if item.get('error'):
                    print(f"  - {item['title'][:50]}")
                    print(f"    URL: {item['url']}")
                    print(f"    エラー: {item['error']}")
            return
        
        processor.process_all(retry_failed=args.retry_failed)
        
    except FileNotFoundError as e:
        logger.error(e)
        print("\n設定ファイルを作成してください。")
        print("1. config.example.json を config.json にコピー")
        print("2. APIキーを設定")
    except Exception as e:
        logger.error(f"予期せぬエラー: {e}")
        raise


if __name__ == "__main__":
    main()
