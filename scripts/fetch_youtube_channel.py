#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
近江八幡市公式YouTubeチャンネルの新着動画取得

YouTube自身のRSS機能(/feeds/videos.xml)はrobots.txtで明示的に禁止されて
いるため使わない。代わりに公式に用意されているYouTube Data API v3を使う。

動画の一覧は、チャンネルの「アップロード動画」の再生リスト(playlistItems)から取る。
以前は検索機能(search)を使っていたが、検索は一部の動画(ショート動画など)が
結果に出てこないことがあり、エラーにならないまま取りこぼしていた
(2026年12月の点検で、直近15本のうち4本の抜けを確認)。
再生リストは公開された動画がすべて新しい順に並ぶため、抜けが起きにくい。
1回の利用枠の消費も、検索の100に対して1で済む。

APIキーは環境変数 YOUTUBE_API_KEY から読む(GitHub Secretsに登録)。
キーが設定されていない場合は、エラーにせず静かにスキップする
(他のソースの収集を止めないため)。
"""

import os
import sys
from datetime import datetime

import requests

from common import (
    run_main,
    load_json,
    merge_new_items,
    normalize_url,
    now_iso,
    JST,
    KNOWN_LINKS_FILE,
)

CHANNEL_ID = "UCgmIt67Nqoxbv-yRa3BmyBg"  # 近江八幡市公式YouTubeチャンネル
SOURCE_NAME = "近江八幡市公式YouTubeチャンネル"
# 「アップロード動画」の再生リストのIDは、チャンネルIDの先頭 "UC" を "UU" に替えたもの
UPLOADS_PLAYLIST_ID = "UU" + CHANNEL_ID[2:]
API_URL = "https://www.googleapis.com/youtube/v3/playlistItems"
MAX_RESULTS = 30  # 1回の実行で確認する最新本数(過去の取りこぼしも拾えるよう多めにする)
# 非公開・削除された動画は、題名がこの文字になって返ってくる。載せない。
UNAVAILABLE_TITLES = {"Private video", "Deleted video"}


def main():
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        print(f"[{SOURCE_NAME}] YOUTUBE_API_KEY が設定されていないため、収集をスキップします。")
        return

    params = {
        "key": api_key,
        "playlistId": UPLOADS_PLAYLIST_ID,
        "part": "snippet,contentDetails",
        "maxResults": MAX_RESULTS,
    }
    resp = requests.get(API_URL, params=params, timeout=15)

    if resp.status_code != 200:
        # クォータ超過やキー設定ミス等。詳細を出しつつ、他の収集は止めない。
        print(f"[{SOURCE_NAME}] APIエラー(status={resp.status_code}): {resp.text[:200]}")
        return

    data = resp.json()
    known = load_json(KNOWN_LINKS_FILE, {})
    ts = now_iso()

    new_items = []
    known_updates = {}

    for entry in data.get("items", []):
        details = entry.get("contentDetails") or {}
        snippet = entry.get("snippet") or {}
        video_id = details.get("videoId") or (snippet.get("resourceId") or {}).get("videoId")
        title = (snippet.get("title") or "").strip()
        # videoPublishedAt = 動画が公開された日時(例: 2026-09-01T01:00:00Z)。
        # snippet.publishedAt は「再生リストに入った日時」で、通常は同じだが念のため後回しにする。
        published = details.get("videoPublishedAt") or snippet.get("publishedAt")
        if not video_id or not title or title in UNAVAILABLE_TITLES:
            continue

        url = normalize_url(f"https://www.youtube.com/watch?v={video_id}")
        if url in known:
            continue

        try:
            pub_dt = datetime.fromisoformat(published.replace("Z", "+00:00")).astimezone(JST)
        except (TypeError, ValueError):
            pub_dt = datetime.now(JST)

        known_updates[url] = {"title": title, "first_seen": ts}
        new_items.append(
            {
                "title": title,
                "link": url,
                "source": SOURCE_NAME,
                "pubDate": pub_dt.strftime("%a, %d %b %Y %H:%M:%S %z"),
            }
        )

    merge_new_items(new_items, known_updates)
    print(f"[{SOURCE_NAME}] 新着 {len(new_items)}件")


if __name__ == "__main__":
    run_main(main, "fetch_youtube_channel.py")
