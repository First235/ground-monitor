"""墨田区・杉並区 共通（「公共施設予約システム」/user/Home 型）。実画面で確認済み(2026-11)。
流れ: Home → 施設種類ボタン → 施設選択(チェック) → 次へ進む
→ 施設別空き状況(1ヶ月表示・日単位の○△×) → 対象日の空きセルを選択 → 次へ進む
→ 時間帯別空き状況（コマ単位）。
当月と翌月の2パスを、それぞれ新しいセッションで実行する。

画面構造メモ:
  施設別空き状況: 行の先頭 td.startdate が施設名。各セルは
    <label class="btn btn-toggle … vacant|some|full|receptionClosed">
      <input type="hidden" name="…UseDate" value="2026-12-05T00:00:00">
    vacant=空き(○) / some=一部空き(△)
  時間帯別空き状況: .events-date(日付) → .events-group(施設) → .display-cells > div(コマ)
    コマは <div class="btn-group-toggle … vacant|full"> と hidden の TimeFrom/TimeTo(例 1000/1200)

※杉並区は施設別空き状況の画面に Cloudflare Turnstile（ボット確認）が入っており、
  自動アクセスだとチェックボックス認証を求められて先に進めない。
  このツールはボット確認を回避しないので、その場合は BotCheck として報告だけする。
"""
import datetime as dt
import re

from ..util import BotCheck, SkipSite, dump_debug, looks_closed, new_context, start_hour_ok, today_jst


def fetch(browser, cfg, filters, dates) -> set[tuple[str, str, str]]:
    date_set = {d.isoformat() for d in dates}
    results: set[tuple[str, str, str]] = set()

    t = today_jst()
    next_month = dt.date(t.year + (1 if t.month == 12 else 0),
                         1 if t.month == 12 else t.month + 1, 1)
    for start in (t, next_month):
        if not any(d >= start.isoformat() for d in date_set):
            continue
        _run_pass(browser, cfg, filters, date_set, start, results)
    return results


def _run_pass(browser, cfg, filters, date_set, start_date, results):
    ctx = new_context(browser)
    page = ctx.new_page()
    name = cfg.get("name", "")
    try:
        page.goto(cfg["base_url"] + "/user/Home",
                  wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        print(f"[{name}] Home 表示OK ({start_date}〜)")

        # 施設種類から探す → カテゴリボタン
        # ※完全一致で探す（部分一致だとお知らせ欄の「【スポーツ施設】…」を押してしまう）
        for attempt in range(3):
            try:
                page.get_by_role("button", name=cfg["category_button"], exact=True).first.click(timeout=15000)
                page.wait_for_url("**/AvailabilityCheckApplySelectFacility", timeout=20000)
                break
            except Exception:  # noqa: BLE001
                print(f"[{name}] カテゴリボタン再クリック ({attempt + 1})")
                page.wait_for_timeout(1500)
        else:
            raise RuntimeError(f"施設選択画面に進めない（ボタン「{cfg['category_button']}」）")
        page.wait_for_timeout(2000)
        print(f"[{name}] 施設選択 表示OK")

        # 施設にチェック（クリック後に checked を検証）
        for fac in cfg["facility_checkboxes"]:
            checked = page.evaluate(
                """(fac) => {
                  const norm = (s) => s.replace(/\\s+/g, '');
                  const all = [...document.querySelectorAll('label')];
                  const labels = all.filter(l => norm(l.textContent) === norm(fac));
                  const list = labels.length ? labels : all.filter(l => l.textContent.includes(fac));
                  for (const l of list) {
                    const input = l.querySelector('input[type=checkbox]') ||
                      (l.htmlFor ? document.getElementById(l.htmlFor) : null) ||
                      l.closest('td,div')?.querySelector('input[type=checkbox]');
                    if (input) { if (!input.checked) input.click(); return input.checked; }
                    l.click();
                    return true;
                  }
                  return false;
                }""",
                fac,
            )
            print(f"[{name}] {fac} チェック: {checked}")
            if not checked:
                raise RuntimeError(f"施設が見つからない: {fac}")
            page.wait_for_timeout(400)

        page.get_by_role("button", name="次へ進む").first.click()
        page.wait_for_url("**/AvailabilityCheckApplySelectDays", timeout=30000)
        _wait_day_grid(page, name)
        print(f"[{name}] 施設別空き状況 表示OK")

        # 表示期間: 開始日と「1ヶ月」を設定して表示
        page.evaluate(
            """(dayISO) => {
              const d = document.querySelector('input[type=date]');
              if (d) {
                d.value = dayISO;
                d.dispatchEvent(new Event('input', {bubbles: true}));
                d.dispatchEvent(new Event('change', {bubbles: true}));
              }
              // 「1ヶ月」ラジオ
              const radios = [...document.querySelectorAll('input[type=radio]')];
              for (const r of radios) {
                const l = r.closest('label') ||
                  (r.id ? document.querySelector(`label[for="${r.id}"]`) : null);
                if (l && /^\\s*(1|１)(ヶ|か|カ)月\\s*$/.test(l.textContent)) { if (!r.checked) r.click(); return; }
              }
            }""",
            start_date.isoformat(),
        )
        page.wait_for_timeout(500)
        before = _grid_dates(page)
        page.get_by_role("button", name="表示", exact=True).first.click()
        for _ in range(40):  # 表の差し替えを待つ（最大約20秒）
            page.wait_for_timeout(500)
            _raise_if_bot_check(page, name)
            now = _grid_dates(page)
            if now and now != before:
                break
        page.wait_for_timeout(1000)
        shown = _grid_dates(page)
        print(f"[{name}] 1ヶ月表示: {shown[0] if shown else '?'}〜{shown[1] if shown else '?'}")

        # 日単位グリッド: 対象施設の行 × 対象日（土日祝）の空き(○/△)セルだけを選択
        picked = page.evaluate(
            """([rowFilter, dates]) => {
              const re = new RegExp(rowFilter);
              const want = new Set(dates);
              const out = {rows: [], picked: []};
              for (const r of document.querySelectorAll('tbody tr')) {
                const nameCell = r.querySelector('td.startdate');
                if (!nameCell) continue;
                const first = nameCell.childNodes[0];
                const fac = (first && first.textContent.trim()) || nameCell.textContent.trim();
                if (!re.test(nameCell.textContent)) continue;
                out.rows.push(fac);
                for (const l of r.querySelectorAll('label.btn-toggle')) {
                  const dateInput = l.querySelector('input[name$=".UseDate"]');
                  if (!dateInput) continue;
                  const d = dateInput.value.slice(0, 10);
                  if (!want.has(d)) continue;
                  const st = l.classList.contains('vacant') ? '○' : l.classList.contains('some') ? '△' : '';
                  if (!st) continue;
                  l.click();
                  out.picked.push([fac, d, st]);
                }
              }
              return out;
            }""",
            [cfg.get("row_filter", "."), sorted(date_set)],
        )
        if not picked["rows"]:
            dump_debug(page, f"userhome_{name}_no_rows")
            raise RuntimeError(f"row_filter「{cfg.get('row_filter')}」に合う施設の行が無い")
        print(f"[{name}] 対象行 {picked['rows']} / 対象日の○△ {len(picked['picked'])}件")
        if not picked["picked"]:
            return  # 対象日に空きなし

        try:
            page.wait_for_timeout(500)
            page.get_by_role("button", name="次へ進む").first.click()
            page.wait_for_url("**/AvailabilityCheckApplySelectTime", timeout=30000)
            page.wait_for_timeout(3000)
            n = _parse_time_page(page, name, filters, date_set, results)
            print(f"[{name}] 時間帯別: 条件に合う空き {n}件")
        except BotCheck:
            raise
        except Exception as e:  # noqa: BLE001
            # 時間帯別が取れないときは日単位で通知（取りこぼすよりは知らせる）
            _raise_if_bot_check(page, name)
            print(f"[{name}] 時間帯別の取得に失敗、日単位で記録: {str(e)[:100]}")
            dump_debug(page, f"userhome_{name}_timeslot_error")
            for fac, d, st in picked["picked"]:
                results.add((fac, d, f"終日({st})※時間帯は要確認"))
    except (SkipSite, BotCheck):
        raise
    except Exception:
        if looks_closed(page):
            raise SkipSite(f"{name}システムが停止時間帯") from None
        dump_debug(page, f"userhome_{name}_error")
        raise
    finally:
        ctx.close()


def _bot_check_shown(page) -> bool:
    """Cloudflare Turnstile がチェックボックス認証を要求している状態か。
    （サイト側のスクリプトがその時 body に turnstile-indicator を付ける）"""
    return page.evaluate(
        """() => {
          const t = document.querySelector('.turnstile');
          return !!t && !t.classList.contains('is-hidden') &&
                 document.body.classList.contains('turnstile-indicator');
        }"""
    )


def _raise_if_bot_check(page, name):
    if _bot_check_shown(page):
        dump_debug(page, f"userhome_{name}_botcheck")
        raise BotCheck("ボット確認(Cloudflare Turnstile)が表示され、自動取得できない")


def _wait_day_grid(page, name):
    """施設別空き状況の表が出るまで待つ。ボット確認が出たら BotCheck"""
    for i in range(60):  # 最大約30秒
        if page.locator("td.startdate").count() > 0:
            page.wait_for_timeout(1000)
            return
        if i >= 6:  # 判定が落ち着くまで少し待ってから確認
            _raise_if_bot_check(page, name)
        page.wait_for_timeout(500)
    raise RuntimeError("施設別空き状況の表が表示されない")


def _grid_dates(page):
    """いま表に出ている期間 [最初の日, 最後の日]"""
    return page.evaluate(
        """() => {
          const v = [...document.querySelectorAll('input[name$=".UseDate"]')].map(i => i.value.slice(0, 10));
          return v.length ? [v.reduce((a, b) => a < b ? a : b), v.reduce((a, b) => a > b ? a : b)] : null;
        }"""
    )


def _parse_time_page(page, name, filters, date_set, results) -> int:
    """時間帯別空き状況: 日付 → 施設 → コマ の順に並ぶ。空きコマ(vacant)だけ拾う"""
    data = page.evaluate(
        """() => {
          const out = [];
          let date = null;
          for (const el of document.querySelectorAll('.events-date, .events-group')) {
            if (el.classList.contains('events-date')) {
              const m = el.textContent.replace(/\\s+/g, '').match(/(\\d{4})年(\\d{1,2})月(\\d{1,2})日/);
              date = m ? `${m[1]}-${m[2].padStart(2, '0')}-${m[3].padStart(2, '0')}` : null;
              continue;
            }
            const nameEl = el.querySelector('.room-name span');
            const fac = nameEl ? nameEl.textContent.trim() : '';
            for (const cell of el.querySelectorAll('.display-cells > div')) {
              const tg = cell.querySelector('.btn-group-toggle');
              if (!tg) continue;
              const from = cell.querySelector('input[name$=".TimeFrom"]');
              const to = cell.querySelector('input[name$=".TimeTo"]');
              out.push({date, fac, vacant: tg.classList.contains('vacant'),
                        from: from ? parseInt(from.value, 10) : null,
                        to: to ? parseInt(to.value, 10) : null});
            }
          }
          return out;
        }"""
    )
    if not data:
        dump_debug(page, f"userhome_{name}_no_slots")
        raise RuntimeError("時間帯別空き状況のコマが読み取れない")
    hits = 0
    for item in data:
        if not item["vacant"] or item["date"] is None or item["from"] is None:
            continue
        d = item["date"]
        if d not in date_set:
            continue
        slot = _hhmm(item["from"]) + "～" + (_hhmm(item["to"]) if item["to"] is not None else "")
        if not start_hour_ok(slot, filters["start_hour_min"], filters["start_hour_max"]):
            continue
        fac = re.sub(r"≪.*?≫", "", item["fac"] or name).strip() or name
        results.add((fac, d, slot))
        hits += 1
    return hits


def _hhmm(v: int) -> str:
    """1000 -> '10:00'"""
    return f"{v // 100}:{v % 100:02d}"
