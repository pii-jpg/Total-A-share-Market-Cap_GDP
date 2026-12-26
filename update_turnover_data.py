# -*- coding: utf-8 -*-
"""每日成交额数据：上证综指（sh000001）+ 深证综指（sz399106）日线成交额之和。

产出 turnover_daily.json：{"generated", "source", "unit": "亿元", "data": {date: 亿元}}

为什么走 MAC 通道
  标准通道当前只回空壳（多台节点的指数 K 线解析失败，见 093000 报错），
  而 pytdxdata 的 MAC 通道（adjust=QFQ 走那条）能正常返回指数日线，且 bar 带
  amount（元）。

口径
  turnover = sh000001.amount + sz399106.amount（元），除以 1e8 得亿元。
  这两只指数各自涵盖沪 / 深全部股票。与 880001 自带的 amount 相比约小 0.6%
  （880001 还含北交所等），为让 2005 年起全期口径一致，全部用和值。
"""

import asyncio
import json
from datetime import datetime
from pathlib import Path

from pytdxdata import TdxData
from pytdxdata.config import get_mac_hosts
from pytdxdata.models import Adjust, KlinePeriod

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "turnover_daily.json"
SYMBOLS = ("sh000001", "sz399106")
PAGE = 800
MAX_PAGES = 20


async def fetch_all(td, symbol):
    bars, start = [], 0
    for _ in range(MAX_PAGES):
        page = await td.get_bars(symbol, KlinePeriod.DAY, start=start, count=PAGE, adjust=Adjust.QFQ)
        if not page:
            break
        bars.extend(page)
        start += len(page)
        if len(page) < PAGE:
            break
    if not bars:
        raise RuntimeError(f"{symbol} 没取到日线")
    return bars


async def fetch():
    last_err = None
    for host in get_mac_hosts()[:6]:
        try:
            td = TdxData(mac_servers=[host], standard_servers=[], timeout=10)
            async with td:
                sh = await fetch_all(td, SYMBOLS[0])
                sz = await fetch_all(td, SYMBOLS[1])
            print(f"[主机] {host} · sh000001 {len(sh)} 根 · sz399106 {len(sz)} 根")
            return sh, sz
        except Exception as exc:  # noqa: BLE001 —— 换下一台
            last_err = exc
            print(f"[换主机] {host}: {type(exc).__name__}: {exc}")
    raise SystemExit(f"MAC 通道全失败：{last_err}")


async def main():
    sh, sz = await fetch()

    sh_amt = {b.trading_date: b.amount for b in sh}
    sz_amt = {b.trading_date: b.amount for b in sz}

    missing = [d for d in sh_amt if d not in sz_amt] + [d for d in sz_amt if d not in sh_amt]
    data = {}
    for day in sorted(set(sh_amt) & set(sz_amt)):
        a, b = sh_amt[day], sz_amt[day]
        if a and a > 0 and b and b > 0:
            data[day] = round((a + b) / 1e8, 2)

    payload = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "source": "通达信 MAC 通道 日线 amount：sh000001 + sz399106（元）→ 亿元",
        "unit": "亿元",
        "data": data,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    days = sorted(data)
    print(f"days={len(days)} range={days[0]}..{days[-1]} missing_pair={len(missing)}")
    print(f"latest={days[-1]} turnover={data[days[-1]]}亿元")
    print(f"file={OUT}")


if __name__ == "__main__":
    asyncio.run(main())
