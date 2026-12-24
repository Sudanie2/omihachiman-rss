#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
近江八幡警察署の活動(滋賀県警サイト) 取得スクリプト

1枚のページに日付付きの短い記事が追記されていく形式のため、
「○月○日(◯曜日)」の出現位置を区切りとして記事を切り出す。
年は「上から下へ月の数字が大きくなったら前年」という前提で推定する。

日付が書かれていない記事が先頭に追加されることがある(例: 2026年11月5日更新の
ポスターのお知らせ)。日付を区切りにしているだけだと、こうした記事を黙って
見落としてしまう。そのため、「新着一覧」の見出しから最初の日付までの間に
まとまった文章があれば、それも1件の記事として登録する。
掲載日はページの「更新日」を使う(読み取れなければ、見つけた日)。
"""

import hashlib
import re
import sys
from datetime import datetime

from bs4 import BeautifulSoup

from common import (
    run_main,
    fetch_bytes,
    decode_response,
    get_robot_parser,
    load_json,
    merge_new_items,
    now_iso,
    JST,
    KNOWN_LINKS_FILE,
    USER_AGENT,
)

PAGE_URL = "https://www.pref.shiga.lg.jp/police/sikumi/profile/303371/318537.html"
BASE_URL = "https://www.pref.shiga.lg.jp"
SOURCE_NAME = "近江八幡警察署(滋賀県警)"

# 本文の開始・終了を示す目印の候補(上から順に試す)
SECTION_START_MARKERS = ["新着一覧", "近江八幡警察署の活動"]
SECTION_END_MARKERS = ["お問い合わせ", "ページの先頭へ戻る", "県内の警察施設"]
# 「6月19日（金曜日）」のような記事冒頭の日付にマッチする。
# 「2026年7月8日」(ページ更新日)のような年付き日付は除外する。
DATE_PATTERN = re.compile(r"(?<!年)(\d{1,2})月(\d{1,2})日(?:\s*[（(][^）)]{1,4}曜日[）)])?")


# ページ上部の「更新日：2026年11月5日」
PAGE_UPDATED_PATTERN = re.compile(r"更新日[:：]?(20\d{2})年(\d{1,2})月(\d{1,2})日")
# 日付のない先頭の記事とみなす最小の文字数(空白を除く)。
# 短い飾り文字や注意書きを記事と取り違えないようにする。
UNDATED_MIN_CHARS = 20
# 先頭の記事を見分けるために使う文字数(本文の冒頭)。
# 後ろの方が書き足されても、同じ記事として扱えるようにする。
UNDATED_KEY_CHARS = 30


def page_updated_date(compact_text: str):
    """ページの「更新日」を返す。読み取れなければ None。"""
    m = PAGE_UPDATED_PATTERN.search(compact_text)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=JST)
    except ValueError:
        return None


def undated_lead(content_blob: str, first_date_start: int) -> str:
    """
    最初の日付より前にある文章(日付のない先頭の記事)を返す。無ければ空文字。

    文の途中に日付がある記事(例:「9月21日に、…をしたよ」)は、日付の位置が
    記事の先頭なので、その手前には何も残らない。
    """
    lead = content_blob[:first_date_start]
    lead = lead.replace("&nbsp;", "").replace("\u00a0", "")
    lead = clean_text(lead)
    lead = re.sub(r"\s+", "", lead)
    return lead if len(lead) >= UNDATED_MIN_CHARS else ""


def clean_text(text: str) -> str:
    text = text.replace("byけいたくん", "").replace("by けいたくん", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_content_blob(full_text: str) -> str:
    """
    本文にあたる範囲を切り出す。

    見出しがHTMLタグで分割されていると(例: <span>新着</span>一覧)、
    テキスト化した際に「新着 一覧」のように空白が入り目印と一致しなくなる。
    そのため、空白・改行を全て除去した状態で目印を探す。
    目印が見つからない場合は「最初の日付表記以降」をフォールバックとして使う。
    """
    compact = re.sub(r"\s+", "", full_text)

    start_idx = -1
    for marker in SECTION_START_MARKERS:
        idx = compact.find(marker)
        if idx != -1:
            start_idx = idx + len(marker)
            break

    if start_idx == -1:
        m = DATE_PATTERN.search(compact)
        if not m:
            return ""
        start_idx = m.start()
        print(f"[{SOURCE_NAME}] 開始の目印が見つからないため、最初の日付表記から本文とみなします。")

    end_idx = len(compact)
    for marker in SECTION_END_MARKERS:
        idx = compact.find(marker, start_idx)
        if idx != -1:
            end_idx = idx
            break

    return compact[start_idx:end_idx].strip()


def main():
    rp = get_robot_parser(BASE_URL)
    if not rp.can_fetch(USER_AGENT, PAGE_URL):
        print(f"[{SOURCE_NAME}] robots.txtでブロックされているため中止します。")
        return

    resp = fetch_bytes(PAGE_URL)
    html = decode_response(resp)

    soup = BeautifulSoup(html, "html.parser")
    full_text = soup.get_text("\n")

    compact_full = re.sub(r"\s+", "", full_text)
    content_blob = extract_content_blob(full_text)
    if not content_blob:
        # 原因調査のため、実際に何を受け取ったかを出力する
        compact = re.sub(r"\s+", "", full_text)
        print(f"[{SOURCE_NAME}] 本文が見つかりません。")
        print(f"  HTTPステータス: {resp.status_code} / HTML長: {len(html)}文字 / テキスト長: {len(compact)}文字")
        print(f"  受信テキスト冒頭: {compact[:200]}")
        return

    matches = list(DATE_PATTERN.finditer(content_blob))
    if not matches:
        print(f"[{SOURCE_NAME}] 日付パターンが見つかりません。")
        return

    known = load_json(KNOWN_LINKS_FILE, {})
    ts = now_iso()

    current_year = datetime.now(JST).year
    prev_month = None
    year = current_year

    new_items = []
    known_updates = {}

    # 日付のない先頭の記事(あれば)を登録する
    lead = undated_lead(content_blob, matches[0].start())
    if lead:
        digest = hashlib.sha1(lead[:UNDATED_KEY_CHARS].encode("utf-8")).hexdigest()[:10]
        key = f"{PAGE_URL}#undated-{digest}"
        if key not in known:
            pub_dt = page_updated_date(compact_full) or datetime.now(JST)
            title = f"近江八幡警察署の活動（{pub_dt.month}月{pub_dt.day}日更新）"
            known_updates[key] = {"title": title, "first_seen": ts}
            new_items.append(
                {
                    "title": title,
                    "link": PAGE_URL,
                    "guid": key,
                    "source": SOURCE_NAME,
                    "description": "",
                    "pubDate": pub_dt.strftime("%a, %d %b %Y %H:%M:%S %z"),
                }
            )
            print(f"[{SOURCE_NAME}] 日付のない先頭の記事を登録しました({title})。")

    for i, m in enumerate(matches):
        month = int(m.group(1))
        day = int(m.group(2))

        if prev_month is not None and month > prev_month:
            year -= 1
        prev_month = month

        key = f"{PAGE_URL}#{year:04d}-{month:02d}-{day:02d}"
        if key in known or key in known_updates:
            continue

        try:
            pub_dt = datetime(year, month, day, tzinfo=JST)
        except ValueError:
            continue

        title = f"近江八幡警察署の活動（{month}月{day}日）"
        known_updates[key] = {"title": title, "first_seen": ts}
        new_items.append(
            {
                "title": title,
                "link": PAGE_URL,
                "guid": key,
                "source": SOURCE_NAME,
                # 本文は県警サイトの著作物のため、説明欄には載せない(タイトルとリンクのみ)
                "description": "",
                "pubDate": pub_dt.strftime("%a, %d %b %Y %H:%M:%S %z"),
            }
        )

    merge_new_items(new_items, known_updates)
    print(f"[{SOURCE_NAME}] 記事区切り {len(matches)}件 / 新着 {len(new_items)}件")


if __name__ == "__main__":
    run_main(main, "fetch_shiga_police_omihachiman.py")
