/* 上のバーに、今日・明日の天気を小さく表示する。
   データは気象庁の予報(滋賀県南部)。読み込めないときは
   「週間天気」のリンクだけを残す。 */
(function () {
  const DATA_URL = 'https://www.jma.go.jp/bosai/forecast/data/forecast/250000.json';
  const AREA_CODE = '250010'; // 滋賀県南部(近江八幡市を含む)

  const ICONS = {
    sun: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#c9741a" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4.5"/><path d="M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8M19.1 4.9l-1.8 1.8M6.7 17.3l-1.8 1.8"/></svg>',
    cloud: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#6b7a86" stroke-width="2" stroke-linejoin="round"><path d="M7 18h10a4 4 0 0 0 .6-7.96A6 6 0 0 0 6.2 9.6 4.2 4.2 0 0 0 7 18z"/></svg>',
    rain: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#1f6fb2" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 18 0zM12 12v6.5a2.2 2.2 0 0 1-4.4 0M12 2v1"/></svg>',
    snow: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#4a8fb8" stroke-width="2" stroke-linecap="round"><path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9"/></svg>'
  };
  const WORDS = [['晴', 'sun'], ['くもり', 'cloud'], ['雨', 'rain'], ['雪', 'snow']];

  // 日本時間の日付を「2026-12-23」の形にする
  function jstDate(ms) {
    return new Date(ms + 9 * 60 * 60 * 1000).toISOString().slice(0, 10);
  }

  // 「くもり　夜　雨」のような文章から、出てくる順に最大2つの天気を拾う
  function kindsOf(text) {
    return WORDS
      .map(([word, kind]) => ({ kind, at: text.indexOf(word) }))
      .filter((x) => x.at >= 0)
      .sort((a, b) => a.at - b.at)
      .slice(0, 2)
      .map((x) => x.kind);
  }

  function pickArea(series) {
    return series.areas.find((a) => a.area.code === AREA_CODE);
  }

  function forecastFor(data, day) {
    const [weatherSeries, popSeries] = data[0].timeSeries;
    const i = weatherSeries.timeDefines.findIndex((t) => t.slice(0, 10) === day);
    if (i < 0) return null;
    const text = pickArea(weatherSeries).weathers[i].replace(/\u3000/g, ' ');
    const pops = pickArea(popSeries).pops
      .filter((_, n) => popSeries.timeDefines[n].slice(0, 10) === day)
      .map(Number);
    return { text, kinds: kindsOf(text), pop: pops.length ? Math.max(...pops) : null };
  }

  function dayHtml(label, f) {
    const icons = f.kinds.map((k) => ICONS[k]).join('<i>/</i>');
    const pop = f.pop === null ? '' : `<small>${f.pop}%</small>`;
    const title = `${label}：${f.text}` + (f.pop === null ? '' : `（降水確率 最大${f.pop}%）`);
    return `<span class="wx-day" role="img" aria-label="${title}" title="${title}">${label} ${icons}${pop}</span>`;
  }

  fetch(DATA_URL)
    .then((res) => {
      if (!res.ok) throw new Error('weather ' + res.status);
      return res.json();
    })
    .then((data) => {
      const now = Date.now();
      const days = [
        ['今日', forecastFor(data, jstDate(now))],
        ['明日', forecastFor(data, jstDate(now + 24 * 60 * 60 * 1000))]
      ];
      const html = days.filter(([, f]) => f && f.kinds.length).map(([l, f]) => dayHtml(l, f)).join('');
      if (!html) return;
      document.querySelectorAll('.wx').forEach((box) => {
        box.querySelector('.wx-days').innerHTML = html;
        box.querySelector('.wx-source').hidden = false;
      });
    })
    .catch((err) => console.warn(err));
})();
