# -*- coding: utf-8 -*-
"""
国考职位表结构侦察（只读）。

用途：确认官方职位表 .xls 的真实结构 —— sheet 布局、横幅行、表头位置、
行数与关键列取值，用于校准公考助手选岗模块的 importer 设计。
"""
import xlrd

SRC = r"D:\Cdata\Desktop\中央机关及其直属机构2027年度考试录用公务员招考简章(1).xls"

VIS = {0: "visible", 1: "hidden", 2: "very_hidden"}


def cell(sh, r, c):
    try:
        v = sh.cell_value(r, c)
    except IndexError:
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v).strip()


def main():
    bk = xlrd.open_workbook(SRC)
    names = bk.sheet_names()
    print("sheet 总数:", len(names))
    for name in names:
        sh = bk.sheet_by_name(name)
        vis = VIS.get(getattr(sh, "visibility", 0), "?")
        print("=" * 78)
        print("[%s]  rows=%d  cols=%d  %s" % (name, sh.nrows, sh.ncols, vis))
        if sh.nrows == 0 or sh.ncols == 0:
            print("  (空表)")
            continue
        for r in range(min(3, sh.nrows)):
            vals = [cell(sh, r, c) for c in range(sh.ncols)]
            print("  r%d: %s" % (r, vals))
    print()


if __name__ == "__main__":
    main()
