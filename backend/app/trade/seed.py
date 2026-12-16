"""种子数据（契约 10 节 scripts/seed_data.py 的实现底座）。

可重复执行：存在即更新，不产生重复行。
内容：
    1. 46 家保司 + 自主定价系数区间
    2. 36 个车型基准纯风险保费
    3. 20 条老用户历史保单（含答辩演示专用车牌）
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..shared import coverage_codes, timeutil
from ..shared.db import create_all, new_session
from .models import TRADE_TABLES, BasePremium, HistoryPolicy, Insurer
from .pricing import rates


def seed_insurers(db: Session) -> int:
    for idx, (iid, name, short, aliases, lo, hi) in enumerate(rates.INSURER_SEED):
        row = db.get(Insurer, iid)
        if row is None:
            row = Insurer(id=iid)
            db.add(row)
        row.name = name
        row.short_name = short
        row.aliases = aliases
        row.coeff_min = lo
        row.coeff_max = hi
        row.enabled = 1
        row.sort_no = idx
    db.flush()
    return len(rates.INSURER_SEED)


def seed_base_premiums(db: Session) -> int:
    for model, price, base, disp in rates.MODEL_SEED:
        row = db.get(BasePremium, model)
        if row is None:
            row = BasePremium(model=model)
            db.add(row)
        row.base_cents = base * 100
        row.purchase_price = price
        row.displacement = disp
    db.flush()
    return len(rates.MODEL_SEED)


def _d(offset_days: int):
    return timeutil.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=offset_days)


#: (车牌, 车主, 保司, 方案, 出险次数, NCD百分数, 违法, 到期日偏移, 车型, 车价, 注册年, 座位, 使用性质, 备注)
HISTORY_SEED = [
    ("冀A88888", "张伟", "picc", [("jqx", None), ("szx", 2000000), ("csx", 120000), ("zwx", 10000), ("ybw_szx", 100000)], 0, 70, 0, -1, "大众朗逸", 120000, 2021, 5, "家庭自用", "答辩用：正常续保，连续2年未出险"),
    ("冀A66666", "李静", "pingan", [("jqx", None), ("szx", 1000000), ("csx", 150000)], 2, 125, 1, 11, "本田CR-V", 200000, 2019, 5, "家庭自用", "答辩用：出过 2 次险，保费上浮"),
    ("冀A00001", "王强", "cpic", [("jqx", None), ("szx", 2000000), ("csx", 90000)], 1, 100, 0, -16, "日产轩逸", 105000, 2018, 5, "家庭自用", "答辩用：脱保 16 天，核保需验车"),
    ("冀A12345", "赵敏", "ccic", [("jqx", None), ("szx", 2000000), ("csx", 110000), ("zwx", 10000)], 0, 85, 0, 25, "丰田卡罗拉", 118000, 2022, 5, "家庭自用", "常规续保"),
    ("冀A23456", "陈刚", "zhongan", [("jqx", None), ("szx", 3000000)], 0, 70, 0, 40, "比亚迪秦PLUS", 100000, 2023, 5, "家庭自用", "新能源单三者"),
    ("冀A34567", "刘洋", "chinalife", [("jqx", None), ("szx", 1000000), ("csx", 80000)], 1, 100, 0, 5, "吉利帝豪", 80000, 2017, 5, "家庭自用", ""),
    ("冀A45678", "孙丽", "sunshine", [("jqx", None), ("szx", 2000000), ("csx", 130000), ("zwx", 50000)], 0, 60, 0, 60, "大众速腾", 148000, 2020, 5, "家庭自用", "连续3年未出险，最低 0.6"),
    ("冀A56789", "周杰", "axa", [("jqx", None), ("szx", 2000000), ("csx", 160000)], 0, 70, 0, 15, "特斯拉Model 3", 250000, 2022, 5, "家庭自用", "新能源"),
    ("冀A67890", "吴娜", "tpcx", [("jqx", None), ("szx", 1000000), ("csx", 70000)], 3, 150, 2, -5, "别克英朗", 95000, 2016, 5, "家庭自用", "多次出险 + 违法，高风险"),
    ("冀A78901", "郑凯", "ht", [("jqx", None), ("szx", 2000000), ("csx", 140000)], 0, 85, 0, 33, "丰田RAV4", 190000, 2021, 5, "家庭自用", ""),
    ("冀A89012", "马超", "ha", [("jqx", None), ("szx", 500000)], 0, 85, 0, 8, "五菱宏光", 50000, 2015, 7, "企业非营业", "面包车，保额偏低需提示"),
    ("冀A90123", "胡芳", "ya", [("jqx", None), ("szx", 2000000), ("csx", 100000)], 1, 100, 0, 20, "哈弗H6", 120000, 2019, 5, "家庭自用", ""),
    ("冀B11111", "林涛", "cic", [("jqx", None), ("szx", 2000000), ("csx", 180000), ("zwx", 10000)], 0, 70, 0, 45, "大众帕萨特", 190000, 2020, 5, "家庭自用", ""),
    ("冀B22222", "何雪", "ccic", [("jqx", None), ("szx", 1000000)], 2, 125, 0, 12, "长安逸动", 85000, 2018, 5, "家庭自用", "单交强+三者"),
    ("冀B33333", "高翔", "zhongan", [("jqx", None), ("szx", 3000000), ("csx", 200000)], 0, 60, 0, 50, "理想L7", 320000, 2023, 5, "家庭自用", "新能源高价值车"),
    ("冀B44444", "罗静", "pingan", [("jqx", None), ("szx", 2000000), ("csx", 95000), ("zwx", 10000)], 1, 100, 1, 3, "本田思域", 145000, 2019, 5, "家庭自用", ""),
    ("冀B55555", "梁宇", "picc", [("jqx", None), ("szx", 2000000), ("csx", 150000)], 0, 85, 0, 70, "丰田凯美瑞", 195000, 2021, 5, "家庭自用", ""),
    ("冀B66666", "宋佳", "tpcx", [("jqx", None), ("szx", 1000000), ("csx", 60000)], 4, 175, 3, -40, "长安CS75", 118000, 2014, 5, "家庭自用", "高龄车 + 多次出险，可能拒保车损"),
    ("冀B77777", "唐磊", "cpic", [("jqx", None), ("szx", 3000000), ("csx", 210000)], 0, 70, 0, 18, "奥迪A4L", 320000, 2022, 5, "家庭自用", ""),
    ("冀B88888", "许静", "ccic", [("jqx", None), ("szx", 2000000), ("csx", 120000)], 0, 85, 0, 7, "奔驰C级", 330000, 2020, 5, "家庭自用", ""),
]


def seed_history(db: Session) -> int:
    for (plate, holder, insurer, items, claims, ncd, violation, exp_off, model, price, reg_year, seats, use, remark) in HISTORY_SEED:
        row = db.scalars(select(HistoryPolicy).where(HistoryPolicy.plate == plate)).first()
        if row is None:
            row = HistoryPolicy(plate=plate)
            db.add(row)
        row.holder_name = holder
        row.insured_name = holder
        row.insurer_id = insurer
        row.policy_no = f"{insurer.upper()[:4]}{reg_year}0{claims or 1}{int(price / 1000) % 100:02d}"
        row.year_items_json = json.dumps(
            [
                {
                    "code": code,
                    "coverage": coverage_codes.name_of(code),
                    "amount": amount,
                }
                for code, amount in items
            ],
            ensure_ascii=False,
        )
        row.claims = claims
        row.ncd = ncd
        row.violation = violation
        row.expired_date = _d(exp_off)
        row.model = model
        row.purchase_price = price
        row.register_date = timeutil.parse_dt(f"{reg_year}-06-15")
        row.seat_count = seats
        row.use_nature = use
        row.remark = remark
        row.vin = f"LSV{int(hashlib.md5(plate.encode()).hexdigest()[:10], 16) % 10**12:012d}"
    db.flush()
    return len(HISTORY_SEED)


def seed_all(db: Optional[Session] = None, *, create: bool = True) -> dict:
    own = db is None
    session = db or new_session()
    try:
        if create:
            create_all(*TRADE_TABLES)
            from ..shared import audit

            audit.ensure_table()
        result = {
            "insurers": seed_insurers(session),
            "base_premiums": seed_base_premiums(session),
            "history": seed_history(session),
        }
        if own:
            session.commit()
        else:
            session.flush()
        return result
    finally:
        if own:
            session.close()
