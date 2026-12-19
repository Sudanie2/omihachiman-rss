#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
収集の失敗を確認し、「同じスクリプトが続けて失敗しているとき」だけ通知する。

考え方:
  - 収集は約2時間おきに実行されるため、1回だけの失敗(相手サイトの一時的な不調など)は、
    次回の実行でほぼ自然に直る。そこで、1回の失敗では通知しない。
  - 同じスクリプトが NOTIFY_STREAK 回(既定3回 = 約6時間)続けて失敗したら、
    「収集できていない」状態とみなして、実行を「失敗」にしてメールで通知する。
  - warnings.log に書かれるもの(食べログのように、アクセスを断られていて直せないもの)は、
    要約に載せるだけで、通知はしない。

連続回数は failure_streaks.json に保存する(ワークフローが毎回コミットする)。
失敗しなかったスクリプトは、連続回数が0に戻る。

出力:
  - 実行結果の要約(GITHUB_STEP_SUMMARY)に、警告と失敗の一覧を書く。
  - GITHUB_OUTPUT に notify=true/false を書く。ワークフローの最後の手順がこれを見て、
    true のときだけ実行を「失敗」にする。
"""

import json
import os
from pathlib import Path

FAILURES_FILE = Path(os.environ.get("COLLECT_FAILURES_FILE", "failures.log"))
WARNINGS_FILE = Path(os.environ.get("COLLECT_WARNINGS_FILE", "warnings.log"))
STREAK_FILE = Path(os.environ.get("FAILURE_STREAK_FILE", "failure_streaks.json"))
NOTIFY_STREAK = int(os.environ.get("FAILURE_NOTIFY_STREAK", "3"))


def read_log(path: Path) -> dict:
    """ログの各行「スクリプト名: 内容」を、{スクリプト名: 内容} にして返す。"""
    result = {}
    if not path.exists():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        name, _, message = line.partition(": ")
        result[name.strip()] = message.strip() or "(内容なし)"
    return result


def load_streaks() -> dict:
    try:
        data = json.loads(STREAK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): int(v) for k, v in data.items() if isinstance(v, int) and v > 0}


def save_streaks(streaks: dict):
    text = json.dumps(streaks, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        old = STREAK_FILE.read_text(encoding="utf-8")
    except OSError:
        old = None
    if old != text:
        STREAK_FILE.write_text(text, encoding="utf-8")


def append_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        print("\n".join(lines))
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def set_output(key: str, value: str):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")
    else:
        print(f"[output] {key}={value}")


def main():
    failures = read_log(FAILURES_FILE)
    warnings = read_log(WARNINGS_FILE)
    old_streaks = load_streaks()

    # 今回失敗したものだけ連続回数を+1。今回失敗しなかったものは、記録から消える(=0に戻る)。
    streaks = {name: old_streaks.get(name, 0) + 1 for name in failures}
    save_streaks(streaks)

    summary = []
    if warnings:
        summary += [
            "### 警告(アクセスを断られているなど、こちらで直せないもの。通知はしません)",
            "```",
            *[f"{n}: {m}" for n, m in warnings.items()],
            "```",
        ]

    notify = False
    if failures:
        summary += [
            f"### 収集に失敗したスクリプト(同じものが{NOTIFY_STREAK}回続けて失敗したら通知します)",
            "```",
        ]
        for name, message in failures.items():
            count = streaks[name]
            mark = "【通知】" if count >= NOTIFY_STREAK else ""
            summary.append(f"{mark}{name} ({count}回連続): {message}")
            if count >= NOTIFY_STREAK:
                notify = True
                print(f"::error title={name} が{count}回続けて失敗しています::{message}")
            else:
                print(f"::warning title={name} が失敗しました({count}回目)::{message}")
        summary.append("```")
        summary.append("ほかの収集と公開は実行済みです。")
    else:
        summary.append("収集の失敗はありませんでした。")

    append_summary(summary)
    set_output("notify", "true" if notify else "false")


if __name__ == "__main__":
    main()
