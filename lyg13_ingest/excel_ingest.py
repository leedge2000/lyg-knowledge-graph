"""
粮油类监测采集表 Excel 解析器
将统一模板的 57 行采集表解析为结构化 dict。
定位策略：用"监测指标"列文字匹配，不硬编码行号。
"""
import xlrd
import re
from datetime import datetime, timedelta


def _cell(sh, r, c):
    """安全取单元格文本"""
    if r >= sh.nrows or c >= sh.ncols:
        return ""
    v = sh.cell_value(r, c)
    if isinstance(v, float):
        # Excel 日期序列号
        if 40000 < v < 60000 and r in _DATE_ROWS:
            return _excel_date(v)
        # 整数显示
        if v == int(v):
            return str(int(v))
        return str(v)
    return str(v).strip()


_DATE_ROWS = set()  # 播种/收获日期行，动态填充


def _excel_date(serial):
    """Excel 序列号转日期字符串"""
    try:
        d = datetime(1899, 12, 30) + timedelta(days=float(serial))
        return d.strftime("%Y-%m-%d")
    except Exception:
        return str(serial)


def _extract_number(text):
    """从带单位文字中提取数字，如 '0.7kg/亩' -> 0.7, '700元/亩' -> 700"""
    if not text:
        return None
    m = re.search(r"[-+]?\d*\.?\d+", str(text).replace(",", ""))
    return float(m.group()) if m else None


def _find_row(sh, keyword):
    """在监测指标列（col 1）找含 keyword 的行号"""
    for r in range(sh.nrows):
        v = _cell(sh, r, 1)
        if keyword in v:
            return r
    return None


def _parse_checkboxes(sh, start_r, end_r, data_col=4, mark_col=5):
    """解析勾选字段：在 start_r..end_r 区间找数据列或备注列含√的项"""
    checked = []
    for r in range(start_r, min(end_r + 1, sh.nrows)):
        label = _cell(sh, r, 3) or _cell(sh, r, 1) or _cell(sh, r, 0)
        data = _cell(sh, r, data_col)
        mark = _cell(sh, r, mark_col)
        if "√" in data or "√" in mark or "√" in _cell(sh, r, 2):
            if label:
                checked.append(label)
    return checked


def parse_collect_sheet(filepath):
    """解析一份采集表，返回结构化 dict"""
    wb = xlrd.open_workbook(filepath)
    sh = wb.sheet_by_index(0)

    result = {
        "file": filepath,
        "county": "",
        "town": "",
        "village": "",
        "grower_name": "",
        "credit_code": "",
        "legal_person": "",
        "phone": "",
        "grower_types": [],
        "crops": [],
        "transfer_area": None,
        "transfer_fee": None,
        "sow_area": None,
        "sow_date": "",
        "planting_methods": [],
        "seed_kg": None,
        "seed_price": None,
        "seedling_class1": None,
        "seedling_class2": None,
        "seedling_class3": None,
        "density": "",
        "soil_moisture": [],
        "cost_per_mu": None,
        "disaster_area": None,
        "disaster_done_area": None,
        "disaster_total_loss_area": None,
        "pest_area": None,
        "harvest_date": "",
        "total_yield": None,
        "reserve_sell": None,
        "reserve_price": None,
        "other_sell": None,
        "other_price": None,
    }

    # 基本信息：用关键词定位，数据在 col 4
    r = _find_row(sh, "区县")
    if r is not None:
        result["county"] = _cell(sh, r, 4)
    r = _find_row(sh, "乡镇")
    if r is not None:
        result["town"] = _cell(sh, r, 4)
    r = _find_row(sh, "村")
    if r is not None:
        result["village"] = _cell(sh, r, 4)
    r = _find_row(sh, "主体名称")
    if r is not None:
        result["grower_name"] = _cell(sh, r, 4)
    r = _find_row(sh, "统一信用代码")
    if r is not None:
        result["credit_code"] = _cell(sh, r, 4)
    r = _find_row(sh, "法定代表人")
    if r is not None:
        result["legal_person"] = _cell(sh, r, 4)
    r = _find_row(sh, "联系电话")
    if r is not None:
        result["phone"] = _cell(sh, r, 4)

    # 主体类型勾选（"种植主体类型" 到 "种植作物" 之间）
    r_type = _find_row(sh, "种植主体类型")
    r_crop = _find_row(sh, "种植作物")
    if r_type and r_crop:
        result["grower_types"] = _parse_checkboxes(sh, r_type, r_crop - 1)
        result["crops"] = _parse_checkboxes(sh, r_crop, r_crop + 8)

    # 土地流转
    r = _find_row(sh, "土地流转面积")
    if r is not None:
        result["transfer_area"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "平均土地流转费用")
    if r is not None:
        result["transfer_fee"] = _extract_number(_cell(sh, r, 4))

    # 播种面积
    r = _find_row(sh, "本季播种面积")
    if r is not None:
        result["sow_area"] = _extract_number(_cell(sh, r, 4))

    # 播种时间（日期序列号）
    global _DATE_ROWS
    r = _find_row(sh, "播种时间")
    if r is not None:
        _DATE_ROWS.add(r)
        result["sow_date"] = _cell(sh, r, 4)

    # 种植方式勾选
    r_method = _find_row(sh, "主要种植方式")
    if r_method:
        result["planting_methods"] = _parse_checkboxes(sh, r_method, r_method + 3)

    # 用种
    r = _find_row(sh, "用种量")
    if r is not None:
        result["seed_kg"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "种子单价")
    if r is not None:
        result["seed_price"] = _extract_number(_cell(sh, r, 4))

    # 苗期
    r = _find_row(sh, "一类苗占比")
    if r is not None:
        result["seedling_class1"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "二类苗占比")
    if r is not None:
        result["seedling_class2"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "三类苗占比")
    if r is not None:
        result["seedling_class3"] = _extract_number(_cell(sh, r, 4))

    # 密度
    r = _find_row(sh, "亩均种植株数")
    if r is not None:
        result["density"] = _cell(sh, r, 4)

    # 墒情勾选
    r_moist = _find_row(sh, "土壤墒情")
    if r_moist:
        result["soil_moisture"] = _parse_checkboxes(sh, r_moist, r_moist + 2)

    # 成本
    r = _find_row(sh, "亩均生产成本")
    if r is not None:
        result["cost_per_mu"] = _extract_number(_cell(sh, r, 4))

    # 灾害
    r = _find_row(sh, "气象灾害受灾面积")
    if r is not None:
        result["disaster_area"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "气象灾害成灾面积")
    if r is not None:
        result["disaster_done_area"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "气象灾害绝收面积")
    if r is not None:
        result["disaster_total_loss_area"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "病虫草害发生面积")
    if r is not None:
        result["pest_area"] = _extract_number(_cell(sh, r, 4))

    # 收获时间
    r = _find_row(sh, "收获时间")
    if r is not None:
        _DATE_ROWS.add(r)
        result["harvest_date"] = _cell(sh, r, 4)

    # 产量
    r = _find_row(sh, "本季总产量")
    if r is not None:
        result["total_yield"] = _extract_number(_cell(sh, r, 4))

    # 销售
    r = _find_row(sh, "交储备粮量")
    if r is not None:
        result["reserve_sell"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "储备粮收购价格")
    if r is not None:
        result["reserve_price"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "其他销售量")
    if r is not None:
        result["other_sell"] = _extract_number(_cell(sh, r, 4))
    r = _find_row(sh, "其他销售单价")
    if r is not None:
        result["other_price"] = _extract_number(_cell(sh, r, 4))

    return result


def _upsert_grower(conn, d):
    """upsert 主体到 dim_big_grower，返回 grower_id。按 credit_code 优先、grower_name 兜底"""
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM dim_big_grower WHERE (id_card != '' AND id_card = ?) OR grower_name = ?",
        (d["credit_code"], d["grower_name"]),
    )
    row = cur.fetchone()
    if row:
        gid = row[0]
        cur.execute(
            """UPDATE dim_big_grower SET county=?, town=?, village=?, grower_name=?,
               legal_person=?, phone=?, grower_type=?, transfer_area=?, transfer_fee=?
               WHERE id=?""",
            (d["county"], d["town"], d["village"], d["grower_name"],
             d["legal_person"], d["phone"],
             ",".join(d["grower_types"]) if d["grower_types"] else None,
             d["transfer_area"], d["transfer_fee"], gid),
        )
    else:
        cur.execute(
            """INSERT INTO dim_big_grower
               (file_id, seq_no, county, grower_type, grower_name, location, id_card, phone, total_area,
                town, village, legal_person, transfer_area, transfer_fee)
               VALUES (NULL, NULL, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (d["county"],
             ",".join(d["grower_types"]) if d["grower_types"] else None,
             d["grower_name"], d["credit_code"], d["phone"], d["transfer_area"],
             d["town"], d["village"], d["legal_person"], d["transfer_area"], d["transfer_fee"]),
        )
        gid = cur.lastrowid
    return gid


def import_to_sqlite(conn, parsed_list):
    """把解析后的采集表列表 upsert 进 SQLite。返回 (主体数, 作物行数)"""
    cur = conn.cursor()
    n_grower = 0
    n_crop = 0
    for d in parsed_list:
        if not d["grower_name"]:
            continue
        gid = _upsert_grower(conn, d)
        n_grower += 1
        # 每个勾选作物一行
        for crop in d["crops"]:
            cur.execute(
                """SELECT id FROM fact_big_grower_crop
                   WHERE grower_id=? AND crop=? AND source='excel_collect'""",
                (gid, crop),
            )
            exists = cur.fetchone()
            if exists:
                cur.execute(
                    """UPDATE fact_big_grower_crop SET area=?, sow_date=?, planting_method=?,
                       seed_kg=?, seed_price=?, density=?, soil_moisture=?, cost_per_mu=?,
                       disaster_area=?, disaster_done_area=?, disaster_total_loss_area=?, pest_area=?,
                       harvest_date=?, total_yield=?, reserve_sell=?, reserve_price=?, other_sell=?, other_price=?
                       WHERE id=?""",
                    (d["sow_area"], d["sow_date"],
                     ",".join(d["planting_methods"]) if d["planting_methods"] else None,
                     d["seed_kg"], d["seed_price"], d["density"],
                     ",".join(d["soil_moisture"]) if d["soil_moisture"] else None,
                     d["cost_per_mu"], d["disaster_area"], d["disaster_done_area"],
                     d["disaster_total_loss_area"], d["pest_area"], d["harvest_date"],
                     d["total_yield"], d["reserve_sell"], d["reserve_price"],
                     d["other_sell"], d["other_price"], exists[0]),
                )
            else:
                cur.execute(
                    """INSERT INTO fact_big_grower_crop
                       (file_id, grower_id, county, grower_name, crop, area, sow_date, planting_method,
                        seed_kg, seed_price, density, soil_moisture, cost_per_mu, disaster_area,
                        disaster_done_area, disaster_total_loss_area, pest_area, harvest_date,
                        total_yield, reserve_sell, reserve_price, other_sell, other_price, source)
                       VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'excel_collect')""",
                    (gid, d["county"], d["grower_name"], crop, d["sow_area"], d["sow_date"],
                     ",".join(d["planting_methods"]) if d["planting_methods"] else None,
                     d["seed_kg"], d["seed_price"], d["density"],
                     ",".join(d["soil_moisture"]) if d["soil_moisture"] else None,
                     d["cost_per_mu"], d["disaster_area"], d["disaster_done_area"],
                     d["disaster_total_loss_area"], d["pest_area"], d["harvest_date"],
                     d["total_yield"], d["reserve_sell"], d["reserve_price"],
                     d["other_sell"], d["other_price"]),
                )
            n_crop += 1
    conn.commit()
    return n_grower, n_crop


if __name__ == "__main__":
    import glob, os, json, sqlite3
    base = r"C:\semantica rice\粮油处提供的13项数据\1.粮油规模种植主体（111个）\农情24个"
    files = glob.glob(os.path.join(base, "*.xls"))
    print(f"解析 {len(files)} 份采集表")
    parsed = [parse_collect_sheet(f) for f in files]
    # 只打印前3份核对
    for d in parsed[:3]:
        print("=" * 60)
        print(os.path.basename(d["file"]))
        for k, v in d.items():
            if k != "file" and v not in (None, "", []):
                print(f"  {k}: {v}")
