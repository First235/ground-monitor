"""大田区 うぐいすネット (yoyaku.city.ota.tokyo.jp) CGI型。実画面確認済み。
流れ: トップ(Welcome.cgi)
 → 申込の種類「施設の空き照会／予約申込」
 → 検索条件「カテゴリで検索」→ カテゴリ「大田スタジアム」→ 選択した条件で次へ
 → 施設選択(Login.cgi): 施設を全て選択する → 選択した施設で検索
 → 空き状況グリッド(ShisetsuMultiSelect.cgi): table.box_calendar
   行=時間帯(07:00 - 09:00 等) / 列=日付(7月9日+曜日) / セル=img alt
   alt「空き」を含めば空きコマ。「次の7日分」で週送り。
"""
import datetime as dt
import re

from ..util import SkipSite, dump_debug, looks_closed, new_context, start_hour_ok, today_jst

HOME = "https://www.yoyaku.city.ota.tokyo.jp/eshisetsu/menu/Welcome.cgi"
BOOKING_URL = "https://www.yoyaku.city.ota.tokyo.jp/"


def fetch(browser, cfg, filters, dates) -> set[tuple[str, str, str]]:
    date_set = {d.isoformat() for d in dates}
    end_iso = max(date_set)
    results: set[tuple[str, str, str]] = set()
    ctx = new_context(browser)
    page = ctx.new_page()
    try:
        page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        _raise_if_closed(page)

        # 1. 申込の種類: 施設の空き照会／予約申込（ラジオをJSで確実に選択）
        _js_check_radio_by_label(page, "施設の空き照会／予約申込")
        print("[ota] 申込の種類 選択OK")

        # 2. 検索条件: カテゴリで検索
        _js_check_radio_by_label(page, "カテゴリで検索")
        print("[ota] カテゴリで検索 選択OK")

        # 3. カテゴリ: 大田スタジアム（config変更可）
        _js_check_radio_by_label(page, cfg.get("category", "大田スタジアム"))
        print("[ota] カテゴリ 選択OK")

        # 4. 選択した条件で次へ
        _click_any(page, "選択した条件で次へ")
        page.wait_for_url("**/Login.cgi**", timeout=30000)
        page.wait_for_timeout(3000)
        # ※夜間(午前2〜5時)はトップページは普通に表示され、ここで初めて「システム休止」になる
        _raise_if_closed(page)
        print(f"[ota] 施設選択ページ: {page.url}")

        # 5. 施設を全て選択する → 選択した施設で検索
        _click_any(page, "施設を全て選択")
        page.wait_for_timeout(1500)
        _click_any(page, "選択した施設で検索")
        page.wait_for_url("**/yoyaku/**", timeout=30000)
        page.wait_for_load_state("domcontentloaded")
        _raise_if_closed(page)
        page.locator("table.box_calendar").first.wait_for(state="attached", timeout=30000)
        page.wait_for_timeout(1000)
        print(f"[ota] 空き状況グリッド: {page.url}")

        # 6. 週送りしながらグリッドを読む（7日表示 × 最大10週 ≒ 対象期間をカバー）
        for week in range(10):
            max_date = _parse_grid(page, cfg, filters, date_set, results)
            if max_date is None:
                raise RuntimeError("空き状況の表が読み取れない")
            print(f"[ota] week{week + 1}: 最終列 {max_date}, 累計空き {len(results)}件")
            if max_date >= end_iso:
                break
            if not _next_week(page):
                print("[ota] 次の7日分ボタンが押せないため終了")
                break
        return results
    except SkipSite:
        raise
    except Exception:
        if _is_closed(page) or looks_closed(page):
            raise SkipSite("うぐいすネットがシステム休止中") from None
        dump_debug(page, "ota_error")
        raise
    finally:
        ctx.close()


def _is_closed(page) -> bool:
    """「システム休止」画面か（タイトルに（システム休止）、見出しに システム休止 が出る）"""
    try:
        return page.evaluate(
            """() => /休止/.test(document.title || '') ||
                 [...document.querySelectorAll('h1,h2')].some(h => /システム休止/.test(h.textContent))"""
        )
    except Exception:  # noqa: BLE001
        return False


def _raise_if_closed(page):
    if _is_closed(page):
        raise SkipSite("うぐいすネットがシステム休止中（夜間の受付時間外）")


def _click_any(page, text):
    """button でも a でも input でも、テキスト一致でクリック"""
    btn = page.get_by_role("button", name=re.compile(text))
    if btn.count() > 0:
        btn.first.click()
        return
    link = page.get_by_role("link", name=re.compile(text))
    if link.count() > 0:
        link.first.click()
        return
    page.get_by_text(re.compile(text)).first.click()


def _js_check_radio_by_label(page, label_text):
    """ボタン風ラジオ（label内テキスト一致）をJSでクリックして checked を確認"""
    ok = page.evaluate(
        """(txt) => {
          const labels = [...document.querySelectorAll('label')]
            .filter(l => l.textContent.replace(/\\s+/g, '').includes(txt.replace(/\\s+/g, '')));
          for (const l of labels) {
            const input = l.querySelector('input[type=radio]') ||
              (l.htmlFor ? document.getElementById(l.htmlFor) : null);
            if (input) { input.click(); return input.checked; }
            l.click();
            return true;
          }
          // labelが無い場合: テキストを持つ要素をクリック
          const els = [...document.querySelectorAll('button, span, div')]
            .filter(e => e.children.length === 0 && e.textContent.trim() === txt);
          if (els.length) { els[0].click(); return true; }
          return false;
        }""",
        label_text,
    )
    if not ok:
        dump_debug(page, f"ota_radio_{label_text[:8]}")
        raise RuntimeError(f"選択肢が見つからない: {label_text}")
    page.wait_for_timeout(800)


def _parse_grid(page, cfg, filters, date_set, results):
    """table.box_calendar を解析。戻り値は表中の最終日付(ISO)"""
    data = page.evaluate(
        """() => {
          const t = document.querySelector('table.box_calendar');
          if (!t) return null;
          return [...t.rows].map(r => [...r.cells].map(c => {
            const img = c.querySelector('img');
            return {text: c.textContent.trim().replace(/\\s+/g, ' '),
                    alt: img ? img.alt : null,
                    src: img ? (img.getAttribute('src') || '') : ''};
          }));
        }"""
    )
    if not data:
        dump_debug(page, "ota_no_grid")
        return None

    today = today_jst()
    header = data[0]
    col_dates = {}
    for i, cell in enumerate(header):
        dm = re.search(r"(\d{1,2})月(\d{1,2})日", cell["text"])
        if dm:
            mon, day = int(dm.group(1)), int(dm.group(2))
            year = today.year + (1 if mon < today.month else 0)
            col_dates[i] = dt.date(year, mon, day).isoformat()
    if not col_dates:
        dump_debug(page, "ota_no_dates")
        return None

    fac = cfg.get("category", "大田スタジアム")
    for row in data[1:]:
        if not row:
            continue
        slot = row[0]["text"]  # 例 "07:00 - 09:00"
        if not re.search(r"\d{1,2}:\d{2}", slot):
            continue
        if not start_hour_ok(slot, filters["start_hour_min"], filters["start_hour_max"]):
            continue
        for i, cell in enumerate(row):
            if i not in col_dates:
                continue
            alt = cell["alt"] or ""
            # 空きセルは icn_scche_ok.png（alt「空いています」）。
            # それ以外: noset=予約済み / out=対象外 / rest=休館日 / hoshu=保守点検 など
            if "icn_scche_ok" in cell.get("src", "") or "空い" in alt:
                d = col_dates[i]
                if d in date_set:
                    results.add((fac, d, slot))
    return max(col_dates.values())


def _header_text(page) -> str:
    """表の見出し行（日付の並び）。表の切り替わり判定に使う"""
    try:
        return page.evaluate(
            """() => {
              const t = document.querySelector('table.box_calendar');
              return t && t.rows.length ? t.rows[0].textContent.replace(/\\s+/g, '') : '';
            }"""
        )
    except Exception:  # noqa: BLE001  画面遷移の途中
        return ""


def _next_week(page) -> bool:
    """「次の7日分」(<a class="link next">) を押し、表が次の週に切り替わるまで待つ。
    ※押した直後は読み込み途中の空ページになるので、固定秒数ではなく見出しの変化で待つ"""
    before = _header_text(page)
    try:
        clicked = page.evaluate(
            """() => {
              const a = document.querySelector('a.link.next');
              if (!a) return false;
              a.click();
              return true;
            }"""
        )
    except Exception as e:  # noqa: BLE001
        print(f"[ota] 週送り失敗: {e}")
        return False
    if not clicked:
        return False
    for _ in range(60):  # 最大約30秒
        page.wait_for_timeout(500)
        now = _header_text(page)
        if now and now != before:
            page.wait_for_timeout(500)
            return True
    print("[ota] 次の7日分に切り替わらない")
    return False
