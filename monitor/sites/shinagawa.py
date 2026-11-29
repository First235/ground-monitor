"""品川区 しせつよやく (cm9.eprs.jp)。実画面で確認済み(2026-11)。
天王洲公園・八潮北公園の野球場。
ホーム画面の検索フォームは折りたたみ式なので、フィールドIDを直接JSで操作する。
  #daystart(開始日) #days(期間=1か月)
  曜日: #saturday #sunday #holiday / 時間帯: #allday
  #bname(館) #purpose(利用目的) #btn-go(検索)
結果ページ:
  #facility-select … 表示する施設（野球場Ａ/Ｂ/Ｃ）。※同じ選択肢を持つ #iname は
                     折りたたまれた条件変更フォーム側の非表示項目なので触らない
  #week-info       … 時間帯×日付の表。セルは <td id="YYYYMMDD_NN"><img alt="空き">
                     土日祝で絞り込んでいるので、1画面に対象日が7日分並ぶ
  #next-week       … 次の7日分へ（施設を切り替えても表示位置は保たれる）
"""
import re
import time

from ..util import SkipSite, dump_debug, looks_closed, new_context, start_hour_ok, today_jst

HOME = "https://www.cm9.eprs.jp/shinagawa/web/"
BOOKING_URL = HOME

MAX_WEEK_PAGES = 12  # 7日分 × 12画面まで（暴走防止）


def fetch(browser, cfg, filters, dates) -> set[tuple[str, str, str]]:
    date_set = {d.isoformat() for d in dates}
    end_iso = max(date_set)
    results: set[tuple[str, str, str]] = set()
    room_re = re.compile(cfg.get("room_filter", "野球"))

    for venue in cfg.get("venues", []):
        ctx = new_context(browser)
        page = ctx.new_page()
        try:
            print(f"[shinagawa] {venue} を検索")
            page.goto(HOME, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2500)

            ok = page.evaluate(
                """([venue, purpose, dayISO]) => {
                  const log = [];
                  const q = (s) => document.querySelector(s);
                  // いつ: 開始日=今日, 期間=1か月
                  const ds = q('#daystart'); if (ds) { ds.value = dayISO; log.push('daystart'); }
                  const days = q('#days');
                  if (days) {
                    const opt = [...days.options].find(o => /1か月|1ヶ月/.test(o.textContent));
                    if (opt) { days.value = opt.value; days.dispatchEvent(new Event('change',{bubbles:true})); log.push('days=1month'); }
                  }
                  // 曜日: 土日祝 / 時間帯: 終日
                  for (const id of ['saturday','sunday','holiday','allday']) {
                    const c = q('#'+id);
                    if (c && !c.checked) { c.click(); log.push(id); }
                  }
                  // 館
                  const b = q('#bname');
                  if (!b) return {ok:false, log:[...log,'#bname not found']};
                  const bo = [...b.options].find(o => o.textContent.trim() === venue);
                  if (!bo) return {ok:false, log:[...log,'venue not found']};
                  b.value = bo.value;
                  b.dispatchEvent(new Event('change',{bubbles:true}));
                  log.push('bname');
                  // 利用目的
                  const p = q('#purpose');
                  if (p) {
                    const po = [...p.options].find(o => o.textContent.trim() === purpose);
                    if (po) { p.value = po.value; p.dispatchEvent(new Event('change',{bubbles:true})); log.push('purpose'); }
                  }
                  return {ok:true, log};
                }""",
                [venue, cfg.get("purpose", "野球"), today_jst().isoformat()],
            )
            print(f"[shinagawa] フォーム設定: {ok}")
            if not ok.get("ok"):
                raise RuntimeError(f"検索フォーム設定失敗: {ok.get('log')}")

            page.locator("#btn-go").click()
            page.wait_for_load_state("domcontentloaded")
            page.locator("#week-info").wait_for(state="attached", timeout=30000)
            page.wait_for_timeout(1500)

            _read_venue_results(page, venue, room_re, date_set, end_iso, filters, results)
        except Exception:
            if looks_closed(page):
                raise SkipSite("品川区システムが停止時間帯") from None
            dump_debug(page, f"shinagawa_error_{venue}")
            raise
        finally:
            ctx.close()
        time.sleep(2)
    return results


def _read_venue_results(page, venue, room_re, date_set, end_iso, filters, results):
    """週表示を7日分ずつ送りながら、各画面で対象施設を切り替えて読む"""
    opts = page.evaluate(
        "() => [...document.querySelectorAll('#facility-select option')]"
        ".map(o => [o.value, o.textContent.trim()])"
    )
    rooms = [(v, t) for v, t in opts if room_re.search(t)]
    if opts and not rooms:
        raise RuntimeError(f"room_filter に合う施設が無い: {[t for _, t in opts]}")
    if not rooms:
        rooms = [(None, "")]  # 施設が1つだけでドロップダウンが無い場合
    print(f"[shinagawa] {venue}: 対象施設 {[t for _, t in rooms]}")

    for n in range(MAX_WEEK_PAGES):
        last_date, any_open = None, False
        for value, room in rooms:
            if value is not None:
                current = page.evaluate("() => document.querySelector('#facility-select').value")
                if current != value:
                    before = _signature(page)
                    page.select_option("#facility-select", value=value)
                    if not _wait_table_change(page, before, expect=room):
                        raise RuntimeError(f"施設「{room}」に切り替わらない")
            label = f"{venue} {room}".strip()
            page_last, page_open = _parse_week_table(page, label, date_set, filters, results)
            last_date = max(filter(None, [last_date, page_last]), default=None)
            any_open = any_open or page_open
        print(f"[shinagawa] {venue}: 画面{n + 1} 最終日 {last_date}, 累計空き {len(results)}件")
        if last_date is None or last_date >= end_iso:
            break
        if not any_open:
            print("[shinagawa] この先は受付期間外のため終了")
            break
        before = _signature(page)
        page.locator("#next-week").click()
        if not _wait_table_change(page, before):
            print("[shinagawa] 次の7日分が表示されないため終了")
            break


def _signature(page) -> str:
    """表が切り替わったかの判定用（見出し＋先頭セルの日付）"""
    return page.evaluate(
        """() => {
          const t = document.querySelector('#week-info');
          if (!t) return '';
          const td = t.querySelector('tbody td[id]');
          return (t.caption ? t.caption.textContent.trim() : '') + '|' + (td ? td.id : '');
        }"""
    )


def _wait_table_change(page, before, expect=None) -> bool:
    """Ajaxでの表の差し替えを待つ。expect を渡した場合は見出しにその文字が出るまで"""
    for _ in range(40):  # 最大約12秒
        page.wait_for_timeout(300)
        sig = _signature(page)
        if expect is not None:
            if sig and expect in sig.split("|")[0]:
                break
        elif sig and sig != before:
            break
    else:
        return False
    page.wait_for_timeout(300)
    return True


def _parse_week_table(page, label, date_set, filters, results):
    """#week-info を読む。戻り値: (表中の最終日ISO, 受付期間内のセルがあったか)"""
    data = page.evaluate(
        """() => {
          const t = document.querySelector('#week-info');
          if (!t) return null;
          return [...t.querySelectorAll('tbody tr')].map(r => ({
            slot: r.querySelector('th') ? r.querySelector('th').textContent.trim() : '',
            cells: [...r.querySelectorAll('td[id]')].map(td => {
              const img = td.querySelector('img');
              return {id: td.id, alt: img ? img.alt : '', src: img ? (img.getAttribute('src') || '') : ''};
            }),
          }));
        }"""
    )
    if not data:
        dump_debug(page, "shinagawa_no_weekinfo")
        raise RuntimeError("空き状況の表(#week-info)が見つからない")

    last_date, any_open, hits = None, False, 0
    for row in data:
        slot = row["slot"]  # 例 "11:00～"
        in_hours = start_hour_ok(slot, filters["start_hour_min"], filters["start_hour_max"])
        for cell in row["cells"]:
            m = re.match(r"(\d{4})(\d{2})(\d{2})_", cell["id"])
            if not m:
                continue
            d = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            last_date = max(last_date, d) if last_date else d
            if "受付期間外" not in cell["alt"]:
                any_open = True
            available = "calendar_available" in cell["src"] or cell["alt"].strip() == "空き"
            if available and in_hours and d in date_set:
                results.add((label, d, slot))
                hits += 1
    print(f"[shinagawa] {label}: 〜{last_date} 空き{hits}件")
    return last_date, any_open
