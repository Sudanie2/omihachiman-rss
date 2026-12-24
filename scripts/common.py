#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
共通処理モジュール

全ての収集スクリプトが使う処理をここに集約する。
文字コード・XML補正・重複管理などの修正は、このファイル1箇所で済む。
"""

import difflib
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse
import urllib.robotparser

import requests
from bs4 import BeautifulSoup

# ---- 定数 ----
# 相手サイトに名乗る名前。運営者の個人名や所属は入れず、
# このサイトのアドレスと問い合わせフォームを連絡先として示す。
# 先頭の "OmihachimanRSSBot" は robots.txt の判定に使われるので変えない。
USER_AGENT = (
    "OmihachimanRSSBot/1.0 "
    "(+https://sudanie2.github.io/omihachiman-rss/; "
    "contact: https://sudanie2.github.io/omihachiman-rss/contact.html)"
)
REQUEST_TIMEOUT_SEC = 15
REQUEST_INTERVAL_SEC = 1.0
JST = timezone(timedelta(hours=9))

KNOWN_LINKS_FILE = Path("known_links.json")
FEED_ITEMS_FILE = Path("rss_items.json")
FEED_FILE = Path("rss.xml")
# rss.xmlに書き出す最大件数(表示用の上限)。
# 収集データ(rss_items.json)側は件数で切らず、日付(FEED_MIN_DATE)で管理する。
# 件数で切ると、記事数の多い市サイトが枠を占有し、他サイトが押し出されてしまう。
FEED_MAX_ITEMS = 400

# 掲載対象外とするURL。
# 観光サイトのグルメ・土産・宿泊は個別店舗の紹介であり、
# 更新日の記載もなく新着かどうか判別できないため掲載しない。
EXCLUDED_LINK_PATTERNS = [
    re.compile(r"^https?://(www\.)?omi8\.com/(restaurant|souvenir|stay|access|favorite)/"),
]


def is_excluded_link(url: str) -> bool:
    return any(p.search(url or "") for p in EXCLUDED_LINK_PATTERNS)


# 公開ページ・RSSに載せる記事の下限日付(これより古い記事は掲載しない)。
# 本サイトは2026年9月から本格運用を開始したため、それ以前の記事は載せない。
# 期間を変えたい場合はこの日付だけ書き換える。
FEED_MIN_DATE = datetime(2026, 9, 1, tzinfo=JST)


# ---- 要約(description)を公開してよい出典 ----
# 各サイトの本文や説明文をそのまま要約として載せることは、著作権法上の
# 「引用」の要件(自分の文章が主で引用部分が従であること等)を満たさない
# おそれが高い。多くのサイトは「引用等を除き無断の複製・転用を禁止」と
# 定めている(例: 近江八幡市「リンク・著作権について」)。
# そのため要約は原則として公開しない。
#
# 例外として、以下の出典は要約欄に「当サイトが事実情報から作成した文」
# だけを入れているので公開してよい(元の文章の複製ではない)。
#   食べログ          : 「◯年◯月◯日オープン／地域 / ジャンル」
#   NO-MA ARCHIVE     : 「会期: ◯◯」
#   市議会中継         : 会期名(例: 令和8年第3回(9月)定例会)
# 将来、サイト運営者から転載の許可を得た場合は、ここに出典名を追加する。
DESCRIPTION_ALLOWED_SOURCES = {
    "食べログ(新規オープン)",
    "NO-MA ARCHIVE(展覧会情報)",
    "近江八幡市議会 インターネット中継",
}


def description_allowed(source: str) -> bool:
    return any(source == s or source.startswith(s) for s in DESCRIPTION_ALLOWED_SOURCES)


# ---- 日付を持たないサイトの過去記事 ----
# 元ページに公開日・更新日の記載が無いため、当システムが「検知した日」を
# 掲載日として使っているサイト。
# これらのサイトを初めて巡回した際には、過去の記事がまとめて見つかり、
# すべて「その巡回日」の日付で登録されてしまう(実際の公開日は不明)。
# そのため、各サイトの初回巡回で見つかった記事は「過去記事」とみなして
# 掲載せず、それ以降に新しく見つかった記事だけを掲載する。
# (以降の記事は1日3回の巡回で検知するため、検知日≒公開日とみなせる)
DATELESS_HOSTS = {
    "www.omi8.com",
    "library.city.omihachiman.shiga.jp",
    "www.zd.ztv.ne.jp",
    "azuchi-shiga.com",
}


def _jst_date(iso_text: str):
    try:
        return datetime.fromisoformat(iso_text).astimezone(JST).date()
    except (TypeError, ValueError):
        return None


def dateless_baselines(known: dict) -> dict:
    """日付を持たない各サイトについて、初回巡回日(最も早い検知日)を求める"""
    baselines = {}
    for url, rec in known.items():
        host = urlparse(url).netloc
        if host not in DATELESS_HOSTS or not isinstance(rec, dict):
            continue
        d = _jst_date(rec.get("first_seen"))
        if d and (host not in baselines or d < baselines[host]):
            baselines[host] = d
    return baselines


def is_dateless_backlog(url: str, known: dict, baselines: dict) -> bool:
    """日付を持たないサイトの、初回巡回で見つかった過去記事かどうか"""
    host = urlparse(url or "").netloc
    if host not in DATELESS_HOSTS or host not in baselines:
        return False
    rec = known.get(url) or {}
    d = _jst_date(rec.get("first_seen"))
    return d is not None and d <= baselines[host]

# URLのドメインから出典名を引くための対応表
SOURCE_BY_HOST = {
    "www.city.omihachiman.lg.jp": "近江八幡市公式サイト",
    "omihachiman.keizai.biz": "近江八幡経済新聞",
    "higashiomi-omihachiman.goguynet.jp": "号外NET",
    "www.omi8.com": "近江八幡市観光サイト",
    "www.kenkou1.com": "近江八幡市立総合医療センター",
    "www.pref.shiga.lg.jp": "近江八幡警察署(滋賀県警)",
    "library.city.omihachiman.shiga.jp": "近江八幡市立図書館",
    "bungei.or.jp": "安土文芸の郷",
    "8cci.com": "近江八幡商工会議所",
    "taneya.jp": "ラコリーナ近江八幡",
    "tabelog.com": "食べログ(新規オープン)",
    "www.ohmitetudo.co.jp": "八幡山ロープウェー",
    "himure.jp": "日牟禮八幡宮",
    "www.workpia-omi-hachiman.jp": "近江八幡地域勤労者福祉サービスセンター",
    "omihachiman-classicfes.jp": "近江八幡音楽祭",
    "www.youtube.com": "近江八幡市公式YouTubeチャンネル",
    "omihachiman.media-streaming.jp": "近江八幡市議会 インターネット中継",
    "no-ma.jp": "ボーダレス・アートミュージアムNO-MA",
    "no-maarchive.com": "NO-MA ARCHIVE(展覧会情報)",
    "ohshakyo.or.jp": "近江八幡市社会福祉協議会",
    "www.zd.ztv.ne.jp": "安土学区まちづくり協議会",
    "azuchi-shiga.com": "安土学区まちづくり協議会",
    "azuchi-museum.blogspot.com": "安土城考古博物館長のつぶやき",
    "www.shiga-bunkazai.jp": "シガブンシンブン(滋賀県文化財保護協会)",
    "www.azuchi-museum.or.jp": "安土城考古博物館",
    "www.omihachiman-shiryoukan-kawara.jp": "近江八幡市立資料館・かわらミュージアム",
    "www.omi8man-kenkofureai.jp": "近江八幡市立健康ふれあい公園",
    "www.8cci.com": "近江八幡商工会議所",
    "www.bungei.or.jp": "安土文芸の郷",
}


# ---- ファイル入出力 ----
def load_json(path: Path, default):
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path: Path, data, compact: bool = False):
    """
    JSONを保存する。
    compact=True の場合は改行・空白を省いて保存する。
    件数が増え続けるファイル(known_links.json)はGit履歴の肥大を抑えるため
    compactで保存する。
    """
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(data, f, ensure_ascii=False, indent=2)


# ---- 時刻 ----
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_rfc822() -> str:
    return datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S %z")


def parse_pubdate_or_none(text):
    """
    日時文字列をdatetimeに変換する。解釈できない場合は None を返す。
    RSS 2.0のRFC822形式("Thu, 11 Sep 2025 00:00:00 +0900")と、
    RSS 1.0/AtomのISO8601形式("2025-09-11T00:00:00+09:00")の両方に対応。
    """
    if not text or not str(text).strip():
        return None
    text = str(text).strip()

    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass

    try:
        iso = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass

    return None


def parse_pubdate(text):
    """
    日時文字列をdatetimeに変換する。失敗時は現在時刻を返す
    (収集時に「日付不明なら今」として扱う用途向け。並べ替えには
    parse_pubdate_or_none を使うこと)。
    """
    return parse_pubdate_or_none(text) or datetime.now(timezone.utc)


# ---- HTTP ----
# 一部の自治体サイト等は、ブラウザが必ず送るヘッダー(Accept等)が無いアクセスを
# 機械的に遮断することがあるため、標準的なヘッダーを補って送信する。
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.7,en;q=0.3",
}


# 一時的な不調(通信エラー・時間切れ・サーバー側の一時エラー)では取りこぼさないよう、
# 数回やり直す。404など「ページが無い」系のエラーはやり直さない。
FETCH_MAX_ATTEMPTS = 3
FETCH_BACKOFF_SEC = 2.0
RETRY_STATUS = {429, 500, 502, 503, 504}


def fetch_bytes(url: str, session=None):
    getter = session.get if session else requests.get
    last_exc = None
    for attempt in range(1, FETCH_MAX_ATTEMPTS + 1):
        try:
            resp = getter(url, headers=DEFAULT_HEADERS, timeout=REQUEST_TIMEOUT_SEC)
            if resp.status_code in RETRY_STATUS and attempt < FETCH_MAX_ATTEMPTS:
                last_exc = requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
            else:
                resp.raise_for_status()
                return resp
        except (requests.ConnectionError, requests.Timeout) as e:
            last_exc = e
            if attempt >= FETCH_MAX_ATTEMPTS:
                raise
        time.sleep(FETCH_BACKOFF_SEC * attempt)
    raise last_exc  # 到達しないはずだが念のため


# Pythonが直接扱えない文字コード名の読み替え表
ENCODING_ALIASES = {
    "cp51932": "euc_jp",
    "x-sjis": "cp932",
    "shift-jis": "shift_jis",
    "x-euc-jp": "euc_jp",
    "windows-31j": "cp932",
}


def _normalize_encoding(enc):
    if not enc:
        return None
    return ENCODING_ALIASES.get(enc.strip().lower(), enc)


def decode_response(resp) -> str:
    """
    文字コードを正しく判定してテキスト化する。

    注意: requestsは、応答ヘッダーに文字コードの指定が無いHTMLを
    一律「ISO-8859-1(欧文用)」とみなすため、resp.encodingをそのまま
    信用すると日本語が文字化けする。そこで以下の順に候補を試す。
      1. 応答ヘッダーで文字コードが明示されている場合のみ、その指定
      2. HTML/XML内の <meta charset> 等の宣言
      3. 中身から推定した文字コード
      4. utf-8
    """
    candidates = []

    content_type = resp.headers.get("Content-Type", "").lower()
    if "charset=" in content_type:
        candidates.append(resp.encoding)

    # HTML/XMLの冒頭にある文字コード宣言を読む
    head = resp.content[:4096]
    m = re.search(rb"""charset=["']?([\w\-]+)""", head, re.IGNORECASE)
    if m:
        candidates.append(m.group(1).decode("ascii", errors="ignore"))

    candidates.append(resp.apparent_encoding)
    candidates.append("utf-8")

    for enc in candidates:
        enc = _normalize_encoding(enc)
        if not enc:
            continue
        try:
            return resp.content.decode(enc, errors="replace")
        except (LookupError, TypeError):
            continue

    return resp.content.decode("utf-8", errors="replace")


def fetch_text(url: str, session=None) -> str:
    resp = fetch_bytes(url, session)
    return decode_response(resp)


# ---- XML補正 ----
def sanitize_xml_text(text: str) -> str:
    """RSS配信元の不正なXML(制御文字・未エスケープの&等)を補正する"""
    text = re.sub(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD]", "", text)
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)
    return text


# ---- robots.txt ----
# 同じ実行内で同じサイトのrobots.txtを何度も取りに行かないための記憶
_ROBOT_CACHE = {}


def get_robot_parser(base_url: str):
    """
    robots.txtを取得する。Pythonの標準機能はUser-Agentを名乗らず
    アクセスしてサイト側に弾かれることがあるため、requestsで明示的に取得する。
    取得できない(404等)場合は「制限なし」として扱う。
    """
    if base_url in _ROBOT_CACHE:
        return _ROBOT_CACHE[base_url]
    rp = urllib.robotparser.RobotFileParser()
    try:
        resp = requests.get(
            f"{base_url}/robots.txt",
            headers=DEFAULT_HEADERS,
            timeout=REQUEST_TIMEOUT_SEC,
        )
        if resp.status_code == 200:
            rp.parse(decode_response(resp).splitlines())
        else:
            rp.parse([])
    except Exception:
        rp.parse([])
    _ROBOT_CACHE[base_url] = rp
    return rp


# ---- ページタイトルの抽出 ----
# タイトル末尾に付くサイト名を除去するパターン
TITLE_STRIP_PATTERNS = [
    r"\s*[|｜\-–—/／]\s*【公式】近江八幡市観光情報サイト\s*$",
    r"\s*[|｜\-–—/／]\s*近江八幡市観光情報サイト\s*$",
    r"\s*[|｜\-–—/／]\s*近江八幡市立図書館\s*$",
    r"\s*[|｜\-–—/／]\s*滋賀県警\s*$",
    r"\s*[|｜\-–—/／]\s*近江八幡市立総合医療センター\s*$",
    r"\s*[|｜\-–—/／]\s*近江八幡市\s*$",
    r"\s*[|｜\-–—/／]\s*新着情報\s*$",
    # 「記事名｜カテゴリ｜サイト名」形式のカテゴリ部分
    r"\s*[|｜]\s*(イベント|スポット・体験|スポット体験|グルメ|特集|モデルコース|土産|お土産|宿泊|アクセス|お気に入り|観光情報)\s*$",
]

# これ自体が出てきた場合は「記事名ではなくサイト名」とみなし、次の候補を探す
REJECT_TITLES = {
    "近江八幡市公式観光サイト",
    "【公式】近江八幡市観光情報サイト",
    "近江八幡市観光情報サイト",
    "近江八幡市立図書館",
    "図書館だより",
    "近江八幡市",
    "滋賀県警",
    "近江八幡市立総合医療センター",
    "新着情報",
    "",
}


def _clean_title(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    # サイト名の除去は繰り返し適用する(「記事名｜カテゴリ｜サイト名」への対応)
    for _ in range(3):
        before = text
        for pattern in TITLE_STRIP_PATTERNS:
            text = re.sub(pattern, "", text).strip()
        if text == before:
            break
    return text


def extract_page_title(soup) -> str:
    """
    ページから記事タイトルを取り出す。

    サイトによって記事名の置き場所が異なる(h1がサイトロゴになっている等)ため、
    og:title → title → h1 → h2 の順に候補を試し、
    サイト名そのものだった場合は次の候補へ進む。
    """
    candidates = []

    for prop in ("og:title", "twitter:title"):
        el = soup.find("meta", attrs={"property": prop}) or soup.find(
            "meta", attrs={"name": prop}
        )
        if el and el.get("content"):
            candidates.append(el["content"])

    if soup.title and soup.title.string:
        candidates.append(soup.title.string)

    for sel in ("h1", "h2"):
        el = soup.select_one(sel)
        if el:
            candidates.append(el.get_text(strip=True))

    for raw in candidates:
        cleaned = _clean_title(raw)
        if cleaned and cleaned not in REJECT_TITLES:
            return cleaned

    return "(タイトル不明)"
# 概要取得の対象にしない拡張子(PDF等を開いて概要抽出を試みるのは無駄なため)
NON_HTML_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".zip", ".doc", ".docx", ".xls", ".xlsx")


def fetch_summary_safe(url: str, session=None) -> str:
    """
    一覧ページ方式のソース用に、個別記事ページを開いて概要だけを安全に取得する。
    PDF等はそもそも開かない。取得や解析に失敗した場合も空文字を返し、
    収集処理全体を止めない。
    """
    if url.lower().split("?")[0].endswith(NON_HTML_EXTENSIONS):
        return ""
    try:
        resp = fetch_bytes(url, session)
        html = decode_response(resp)
        soup = BeautifulSoup(html, "html.parser")
        return extract_page_summary(soup)
    except Exception:
        return ""


# ---- ページの要約 ----
SUMMARY_MAX_LENGTH = 150
SUMMARY_MIN_LENGTH = 100

# 要約に使わない定型文
SUMMARY_NOISE = [
    "現在の位置", "ページID", "更新日", "この記事に関するお問い合わせ先",
    "メールフォームによるお問い合わせ", "検索したいキーワード",
]


def _trim_summary(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    if len(text) <= SUMMARY_MAX_LENGTH:
        return text
    # 句点で区切れる場合はそこで終える(文の途中で切らない)
    cut = text[:SUMMARY_MAX_LENGTH]
    for mark in ("。", "！", "？"):
        pos = cut.rfind(mark)
        if pos >= SUMMARY_MIN_LENGTH:
            return cut[: pos + 1]
    return cut.rstrip() + "…"


def _suppress_if_duplicates_title(summary: str, title: str) -> str:
    """
    概要がタイトルの言い換えに過ぎない(実質的に同じ内容)場合、
    価値がないので空にする。

    単純な部分一致(タイトルの文字列が概要に含まれるか)は使わない。
    観光スポット等では「『安土城天主 信長の館』は、織田信長が築いた…」のように
    タイトルを引用しつつ豊富な独自情報を続ける正当な概要が多く、
    部分一致判定だとこれらまで誤って抑制してしまうため。
    """
    if not summary:
        return summary
    norm_summary = re.sub(r"[\s。、！？]", "", summary)
    norm_title = re.sub(r"[\s。、！？]", "", title or "")
    if not norm_title:
        return summary
    ratio = difflib.SequenceMatcher(None, norm_summary, norm_title).ratio()
    if ratio >= 0.85:
        return ""
    return summary


def extract_page_summary(soup) -> str:
    """
    記事ページから100〜150字程度の要約を作る。
    多くのページは og:description に本文冒頭が入っているため、それを優先する。
    """
    for attrs in ({"property": "og:description"}, {"name": "description"}):
        el = soup.find("meta", attrs=attrs)
        if el and (el.get("content") or "").strip():
            summary = _trim_summary(el["content"])
            if len(summary) >= 20:
                return summary

    # メタ情報が無い場合は本文の段落から作る
    container = (
        soup.find(id="main")
        or soup.find("article")
        or soup.find(id="container")
        or soup.body
    )
    if not container:
        return ""

    parts = []
    for para in container.find_all("p"):
        text = re.sub(r"\s+", " ", para.get_text(" ", strip=True))
        if len(text) < 15:
            continue
        if any(noise in text for noise in SUMMARY_NOISE):
            continue
        parts.append(text)
        if sum(len(x) for x in parts) >= SUMMARY_MIN_LENGTH:
            break

    return _trim_summary(" ".join(parts))


# ---- ページ内の日付 ----
# 「更新日：2022年07月01日」「公開日 2026/9/1」などにマッチする
PAGE_DATE_PATTERNS = [
    re.compile(r"(?:更新日|公開日|掲載日|登録日)[：:\s]*(\d{4})[年/\-.](\d{1,2})[月/\-.](\d{1,2})"),
    re.compile(r"(\d{4})[年/\-.](\d{1,2})[月/\-.](\d{1,2})日?\s*(?:更新|公開|掲載)"),
]


def extract_page_date(soup):
    """
    ページ本文から記事の更新日・公開日を読み取る。

    多くの自治体サイトは本文に「更新日：2022年07月01日」と明記しているため、
    それを記事の日付として使う。見つからない場合は None を返し、
    呼び出し側で取得日を代わりに使う。
    """
    # 1. HTMLの日付メタ情報(time要素・meta要素)
    for el in soup.find_all("time"):
        value = (el.get("datetime") or "").strip()
        if value:
            try:
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=JST)
            except ValueError:
                pass

    for attrs in (
        {"property": "article:modified_time"},
        {"property": "article:published_time"},
        {"property": "og:updated_time"},
        {"name": "last-modified"},
    ):
        el = soup.find("meta", attrs=attrs)
        if el and el.get("content"):
            try:
                dt = datetime.fromisoformat(el["content"].strip().replace("Z", "+00:00"))
                return dt if dt.tzinfo else dt.replace(tzinfo=JST)
            except ValueError:
                pass

    # 2. 本文中の「更新日：〜」表記
    text = re.sub(r"\s+", "", soup.get_text(" "))
    for pattern in PAGE_DATE_PATTERNS:
        m = pattern.search(text)
        if m:
            try:
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=JST)
            except ValueError:
                continue

    return None


# ---- URL ----
# httpsで正しく応答することを、当システム自身の通信で確認済みのドメイン。
# RSSや一覧ページの中に http:// のまま書かれたリンクが紛れていても、
# ここに載っているドメインなら安全に https:// へ統一する。
# (httpsで確認できていないドメインは対象に含めない。誤って追加すると
#  かえってページを開けなくする可能性があるため)
HTTPS_CONFIRMED_HOSTS = {
    "www.city.omihachiman.lg.jp",
    "omihachiman.keizai.biz",
    "higashiomi-omihachiman.goguynet.jp",
    "www.kenkou1.com",
    "www.omi8.com",
    "library.city.omihachiman.shiga.jp",
    "www.pref.shiga.lg.jp",
    "8cci.com",
    "www.omi8man-kenkofureai.jp",
    "www.zd.ztv.ne.jp",
    "www.omihachiman-shiryoukan-kawara.jp",
    "azuchi-museum.blogspot.com",
    "ohshakyo.or.jp",
    "www.shiga-bunkazai.jp",
    "www.workpia-omi-hachiman.jp",
    "tabelog.com",
    "www.ohmitetudo.co.jp",
    "himure.jp",
}


def upgrade_to_https(url: str) -> str:
    """http:// のリンクを、https対応が確認できているドメインに限り https:// へ統一する"""
    parsed = urlparse(url)
    if parsed.scheme == "http" and parsed.netloc in HTTPS_CONFIRMED_HOSTS:
        parsed = parsed._replace(scheme="https")
        return urlunparse(parsed)
    return url
def normalize_url(url: str) -> str:
    url = url.split("#")[0]
    return upgrade_to_https(url)


def source_from_url(url: str) -> str:
    host = urlparse(url).netloc
    return SOURCE_BY_HOST.get(host, host or "不明")


# ---- 記事の登録 ----
def merge_new_items(new_items, known_updates):
    """
    新着記事(new_items)を rss_items.json の先頭に追加し、
    known_links.json に既知キー(known_updates)を追記する。

    new_items: [{"title","link","source","pubDate","description"}, ...]
    known_updates: {キー文字列: {"title":..., "first_seen":...}, ...}
    """
    if not new_items and not known_updates:
        return

    known = load_json(KNOWN_LINKS_FILE, {})
    known.update(known_updates)
    save_json(KNOWN_LINKS_FILE, known, compact=True)

    if new_items:
        items = load_json(FEED_ITEMS_FILE, [])
        # ここでは件数で切らない。古い記事の整理は build_feed.py が日付で行う。
        save_json(FEED_ITEMS_FILE, new_items + items)


def is_known(key: str) -> bool:
    known = load_json(KNOWN_LINKS_FILE, {})
    return key in known


# ---- 実行の入口(失敗の記録) ----
# 収集スクリプトは1つが失敗しても他を止めない(終了コードは0のまま)。
# ただし失敗を黙って握りつぶさないよう、GitHub Actionsの注釈に出し、
# failures.log に記録する。ワークフロー最後のステップがこれを読んで
# 実行結果の要約に表示し、失敗があれば実行を「失敗」にして通知する。
FAILURES_FILE = Path(os.environ.get("COLLECT_FAILURES_FILE", "failures.log"))
# 失敗しても実行全体は失敗扱いにしない(警告として要約に載せるだけの)スクリプト用
WARNINGS_FILE = Path(os.environ.get("COLLECT_WARNINGS_FILE", "warnings.log"))


def run_main(main, name: str, critical: bool = True):
    """
    main を実行し、例外が出ても外へは出さない(他の収集を止めないため)。
    critical=True  : 失敗を failures.log に記録 → 実行全体を「失敗」にして通知する
    critical=False : 失敗を warnings.log に記録 → 要約に警告として載せるだけ
                     (相手サイトが自動アクセスを拒否している等、こちらで直せない場合用)
    """
    try:
        main()
    except Exception as e:  # noqa: BLE001 - 最上位で全例外を記録する
        traceback.print_exc()
        level = "error" if critical else "warning"
        print(f"::{level} title={name} が失敗しました::{type(e).__name__}: {e}")
        try:
            with open(FAILURES_FILE if critical else WARNINGS_FILE, "a", encoding="utf-8") as f:
                f.write(f"{name}: {type(e).__name__}: {e}\n")
        except OSError:
            pass
