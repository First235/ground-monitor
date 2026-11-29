"""中央区 (www.11489.jp/Chuo) ASP.NET WebForms 型。実画面で確認済み(2026-11)。
流れ: トップ → 公共施設予約メニュー → 空き照会・予約の申込 → 区立運動場等
→ 日時選択(1ヶ月・土日祝) → 施設別空き状況(○△×) → セル選択 → 時間帯別空き状況。

・ブラウザのUAによっては frameset 表示になるので、その場合は中のフレームを操作する。
・施設別空き状況のセルは <a id="..._bYYYYMMDD">、施設名は <span id="..._lblShitsujou">。
・時間帯別は施設×日付ごとに table[id$=_dgTable]。見出し行の先頭が日付、以降が時間帯。
時間帯別の取得に失敗した場合は日単位（○/△）で通知する。
"""
import re

from ..util import SkipSite, dump_debug, looks_closed, new_context, start_hour_ok

HOME = "https://www.11489.jp/Chuo/web/"
BOOKING_URL = HOME

MAX_PERIODS = 2  # 1ヶ月表示 × 2期間（今日から約2ヶ月先まで）


def fetch(browser, cfg, filters, dates) -> set[tuple[str, str, str]]:
    date_set = {d.isoformat() for d in dates}
    results: set[tuple[str, str, str]] = set()
    ctx = new_context(browser)
    page = ctx.new_page()
    try:
        page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        print(f"[chuo] 開始: {_get_frame(page).url}")

        _click(page, "公共施設予約メニュー")
        _click(page, re.compile("空き照会・予約の申込"))

        # 施設検索: 「区立運動場等」を選んで次へ
        _click(page, cfg.get("category", "区立運動場等"), exact=True, wait=1500)
        _click(page, re.compile("次へ"))
        _expect(page, "NichijiSentaku", "日時選択")

        # 日時選択: 1ヶ月・土日祝（各クリックで画面が再読込される）
        for name in ["1ヶ月", "土", "日", "祝"]:
            _click(page, name, exact=True)
        _click(page, re.compile("次へ"))
        _expect(page, "ShisetsubetsuAkiJoukyou", "施設別空き状況")

        # 施設別空き状況（今の期間）→ 次の期間
        for period in range(MAX_PERIODS):
            fr = _get_frame(page)
            hits = _parse_day_grid(fr, cfg["facilities"], date_set)
            print(f"[chuo] 期間{period + 1}: 対象日の○△ {len(hits)}件")
            if hits:
                slots = _drill_time_slots(page, hits, filters, date_set)
                if slots is None:
                    for fac, d, status, _ in hits:
                        results.add((fac, d, f"終日({status})※時間帯は要確認"))
                else:
                    results.update(slots)
            if period + 1 < MAX_PERIODS:
                try:
                    _click(page, re.compile("次の期間"))
                except Exception as e:  # noqa: BLE001
                    print(f"[chuo] 次の期間へ進めないため終了: {str(e)[:80]}")
                    break
        return results
    except Exception:
        fr = _get_frame(page)
        if looks_closed(fr):
            raise SkipSite("中央区システムが停止時間帯") from None
        dump_debug(fr, "chuo_error")
        raise
    finally:
        ctx.close()


def _get_frame(page):
    """frameset 表示のときは中身（アプリ本体）のフレーム、そうでなければページ本体"""
    for f in page.frames:
        if f is not page.main_frame and ("Wg_" in f.url or "StartPage" in f.url or f.name == "center"):
            return f
    return page.main_frame


def _click(page, name, exact=False, wait=2500):
    fr = _get_frame(page)
    fr.get_by_role("button", name=name, exact=exact).first.click()
    page.wait_for_timeout(wait)


def _expect(page, url_part, label):
    """想定の画面に進めたか確認（進めていなければ原因が分かる形で止める）"""
    fr = _get_frame(page)
    for _ in range(10):
        if url_part in fr.url:
            print(f"[chuo] {label}: OK")
            return
        page.wait_for_timeout(1000)
        fr = _get_frame(page)
    raise RuntimeError(f"「{label}」画面に進めない（現在: {fr.url.rsplit('/', 1)[-1]}）")


def _parse_day_grid(fr, facilities, date_set):
    """施設別空き状況から (施設, 日付ISO, ○|△, セルid) を抽出"""
    grid = fr.evaluate(
        r"""() => ({
          // 表にある施設名（受付期間外の月はセルがリンクにならないので、施設名で表の有無を判定）
          names: [...document.querySelectorAll('span[id$="_lblShitsujou"]')].map(s => s.textContent.trim()),
          cells: [...document.querySelectorAll('a[id]')]
            .filter(a => /_b\d{8}$/.test(a.id))
            .map(a => {
              const tr = a.closest('tr');
              const name = tr ? tr.querySelector('span[id$="_lblShitsujou"]') : null;
              return {id: a.id, text: a.textContent.trim(), fac: name ? name.textContent.trim() : ''};
            }),
        })"""
    )
    names, cells = grid["names"], grid["cells"]
    if not names:
        dump_debug(fr, "chuo_no_grid")
        raise RuntimeError("施設別空き状況の表が見つからない")
    missing = [f for f in facilities if f not in names]
    if missing:
        raise RuntimeError(f"config の施設名が表に無い: {missing}（表にある施設: {names}）")

    hits = []
    for c in cells:
        if c["fac"] not in facilities:
            continue
        ymd = c["id"][-8:]
        d = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
        status = c["text"].replace("選択", "")
        if status in ("○", "△") and d in date_set:
            hits.append((c["fac"], d, status, c["id"]))
    return hits


def _drill_time_slots(page, hits, filters, date_set):
    """○/△セルを選択して時間帯別空き状況へ進み、時間帯を取得して元の画面へ戻る。
    失敗したら None（呼び出し側で日単位にフォールバック）"""
    try:
        for _, _, _, cell_id in hits:
            fr = _get_frame(page)
            fr.locator(f"#{cell_id}").click()
            page.wait_for_timeout(1500)
        print(f"[chuo] セル選択 {len(hits)}件")
        _click(page, re.compile("次へ"))
        _expect(page, "JikantaibetsuAkiJoukyou", "時間帯別空き状況")
        fr = _get_frame(page)
        slots = _parse_time_page(fr, filters, date_set)
        print(f"[chuo] 時間帯別: 条件に合う空き {len(slots)}件")
        _click(page, re.compile("戻る"))
        return slots
    except Exception as e:  # noqa: BLE001
        print(f"[chuo] 時間帯別の取得に失敗: {e}")
        dump_debug(_get_frame(page), "chuo_timeslot_error")
        return None


def _parse_time_page(fr, filters, date_set):
    tables = fr.evaluate(
        r"""() => [...document.querySelectorAll('table[id$="_dgTable"]')].map(t => {
          const name = document.getElementById(t.id.replace(/_dgTable$/, '_lblShitsujou'));
          return {
            fac: name ? name.textContent.trim() : '',
            rows: [...t.rows].map(r => [...r.cells].map(c => c.textContent.trim().replace(/\s+/g, ''))),
          };
        })"""
    )
    results = set()
    for t in tables:
        rows = t["rows"]
        if len(rows) < 2:
            continue
        header = [_z2h(c) for c in rows[0]]
        dm = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", header[0])
        if not dm:
            continue
        d = f"{int(dm.group(1)):04d}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}"
        if d not in date_set:
            continue
        for row in rows[1:]:
            men = row[0] if row else ""
            fac = f"{t['fac']} {men}".strip() or "中央区施設"
            for i, cell in enumerate(row):
                if i >= len(header) or not re.search(r"\d{1,2}:\d{2}", header[i]):
                    continue
                status = cell.replace("選択", "")
                if status not in ("○", "△"):
                    continue
                label = header[i]  # 例 "10:30～12:30"
                if not start_hour_ok(label, filters["start_hour_min"], filters["start_hour_max"]):
                    continue
                results.add((fac, d, label if status == "○" else f"{label}(△用途により可)"))
    return results


def _z2h(s: str) -> str:
    return s.translate(str.maketrans("０１２３４５６７８９：", "0123456789:"))
