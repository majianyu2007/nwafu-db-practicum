"""Oracle SQL packaging, SQL manifest parsing, deliverable collection, and sample seeding."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from .build_common import (
    ORACLE_PKG_SCRIPT,
    SQL_MANIFEST_NAME,
    _check_write_conflicts,
    _cleanup_orphans_for_stage,
    _freeze_produced_hashes,
    _load_prev_manifest_strict,
    _load_prev_stage_manifest_strict,
    _prune_empty_subdirs,
    diff_emitted,
    load_json_strict_file,
    run_cmd,
    snapshot_files,
    stage_result,
    trim_output,
)
from .io_utils import write_text_utf8
from .manifest import STAGE_MANIFEST_FILENAME, ManifestLoadResult, sha256_file
from .status import Status
from .workspace import WorkspaceSecurityError, ensure_within_workspace, normalize_rel_path


def collect_sql_src_hashes(ws_dir: Path, paths: dict[str, str]) -> dict[str, str]:
    sql_src = (ws_dir / paths["sql_src_dir"]).resolve()
    if not sql_src.is_dir():
        return {}
    return {
        p.resolve().relative_to(sql_src).as_posix(): sha256_file(p)
        for p in sorted(sql_src.rglob("*.sql"))
        if p.is_file()
    }


def detect_sql_encoding_for_file(path: Path, encoding_mode: str) -> str:
    parts_upper = {part.upper() for part in path.parts}
    if "GBK" in parts_upper:
        return "gbk"
    if "UTF8" in parts_upper:
        return "utf-8-bom" if encoding_mode == "utf8-bom" else "utf-8"
    if encoding_mode == "gbk":
        return "gbk"
    if encoding_mode == "utf8-bom":
        return "utf-8-bom"
    return "utf-8"


def _read_sql_manifest_paths(sql_dist_dir: Path) -> set[str] | None:
    """Return exact relative paths listed in ``sql_manifest.json``'s ``dist_files``, or None if missing/invalid."""
    sm_path = sql_dist_dir / SQL_MANIFEST_NAME
    if not sm_path.is_file():
        return None
    mres = load_json_strict_file(sm_path)
    if mres.status != "READY" or not isinstance(mres.data, dict):
        return None
    dist_files = mres.data.get("dist_files")
    out: set[str] = set()
    if isinstance(dist_files, dict):
        for key in dist_files:
            out.add(normalize_rel_path(key))
    elif isinstance(dist_files, list):
        for item in dist_files:
            if isinstance(item, dict) and item.get("path"):
                out.add(normalize_rel_path(item["path"]))
    else:
        return None
    return out


def build_sql(
    ws_dir: Path,
    paths: dict[str, str],
    oracle_cfg: dict[str, str],
    *,
    encoding: str,
    strict: bool,
    force: bool,
    stage_manifest: ManifestLoadResult | None = None,
) -> dict[str, Any]:
    if not ORACLE_PKG_SCRIPT.is_file():
        return stage_result("sql", Status.SKIPPED, f"Tool missing: {ORACLE_PKG_SCRIPT.name}")

    ws_root = ws_dir.resolve()
    sm_res = stage_manifest if stage_manifest is not None else _load_prev_stage_manifest_strict(ws_root)
    if sm_res.status is Status.CORRUPT:
        return stage_result(
            "sql",
            Status.CORRUPT,
            f"Corrupt {STAGE_MANIFEST_FILENAME}: {sm_res.reason}",
            output=sm_res.reason,
        )
    sql_src = ws_root / paths["sql_src_dir"]
    sql_dist = ws_root / paths["sql_dist_dir"]
    oracle_origin = str(oracle_cfg.get("origin") or "generated").strip().lower()
    sql_files = sorted(p for p in sql_src.rglob("*.sql") if p.is_file()) if sql_src.is_dir() else []
    if not sql_files:
        if oracle_origin == "imported":
            return stage_result(
                "sql",
                Status.SKIPPED,
                f"No .sql files in {paths['sql_src_dir']}/ (oracle.origin=imported; preserving {paths['sql_dist_dir']}/)",
                details={"origin": "imported"},
            )
        cleaned, conflicts, untracked = _cleanup_orphans_for_stage(
            ws_root,
            paths,
            stage_name="sql",
            allowed_roots=[paths["sql_dist_dir"]],
            stage_manifest=sm_res,
        )
        _prune_empty_subdirs(sql_dist, stop_at=sql_dist)
        details_skip: dict[str, Any] = {}
        if cleaned:
            details_skip["cleaned"] = cleaned
        if conflicts:
            details_skip["preserved_conflicts"] = conflicts
        if untracked:
            details_skip["preserved_untracked"] = untracked
        msg = f"No .sql files in {paths['sql_src_dir']}/"
        if cleaned:
            msg += f"; cleaned {len(cleaned)} obsolete generated SQL dist file(s)"
        if conflicts:
            msg += f"; preserved {len(conflicts)} user-modified file(s)"
        return stage_result(
            "sql",
            Status.SKIPPED,
            msg,
            details=details_skip or None,
            output="\n".join(conflicts + untracked),
        )

    # P0-01: pre-check ALL planned SQL dist outputs (and any inactive variant dirs
    # that package_sql.py would delete) before invoking package_sql.py.
    prev_res = _load_prev_manifest_strict(ws_root)
    sql_dist_rel = normalize_rel_path(paths["sql_dist_dir"]).rstrip("/")
    active_variants = ("UTF8", "GBK") if encoding == "both" else (("GBK",) if encoding == "gbk" else ("UTF8",))
    sql_bundle_names = (
        "01_schema.sql",
        "02_data.sql",
        "03_objects.sql",
        "04_verify.sql",
        "run_all.sql",
        "run_all.bat",
        "run_windows_sqlplus.bat",
        "exp_backup.bat",
        "imp_restore.bat",
    )
    planned_sql_targets: list[str] = [f"{sql_dist_rel}/{SQL_MANIFEST_NAME}"]
    for var in active_variants:
        for fname in sql_bundle_names:
            planned_sql_targets.append(f"{sql_dist_rel}/{var}/{fname}")
    if sql_dist.is_dir():
        keep_upper = {v.upper() for v in active_variants}
        for entry in sorted(sql_dist.iterdir()):
            if entry.is_dir() and entry.name.upper() in {"UTF8", "GBK"} and entry.name.upper() not in keep_upper:
                for sub_fp in sorted(entry.rglob("*")):
                    if sub_fp.is_file() or sub_fp.is_symlink():
                        planned_sql_targets.append(
                            normalize_rel_path(sub_fp.relative_to(ws_root).as_posix())
                        )
    sql_conflicts = _check_write_conflicts(ws_root, planned_sql_targets, prev_res, stage_manifest=sm_res)
    if sql_conflicts:
        return stage_result(
            "sql",
            Status.CONFLICT,
            f"Refused to overwrite {len(sql_conflicts)} protected SQL dist file(s)",
            details={"conflicts": sql_conflicts},
            output="\n".join(sql_conflicts),
        )

    before = snapshot_files(sql_dist, recursive=True)
    cmd = [
        sys.executable,
        str(ORACLE_PKG_SCRIPT),
        "--from-dir",
        str(sql_src),
        "--out-dir",
        str(sql_dist),
        "--service",
        oracle_cfg["service"],
        "--dmp-file",
        oracle_cfg["dmp_file"],
        "--encoding",
        encoding,
    ]
    if strict:
        cmd.append("--strict")
    if force:
        cmd.append("--force")

    proc = run_cmd(cmd)
    if proc.returncode != 0:
        return stage_result(
            "sql",
            Status.FAIL,
            f"package_sql.py exited {proc.returncode} (encoding={encoding})",
            output=trim_output(proc.stderr or proc.stdout),
        )
    after = snapshot_files(sql_dist, recursive=True)
    raw_emitted = diff_emitted(ws_root, before, after)
    # P1-04: restrict emitted SQL files strictly to sql_manifest.json dist_files (+ sql_manifest.json itself)
    manifest_rel_paths = _read_sql_manifest_paths(sql_dist)
    sql_dist_prefix = Path(paths["sql_dist_dir"]).as_posix().rstrip("/") + "/"
    if manifest_rel_paths is not None:
        allowed_emitted = {f"{sql_dist_prefix}{p}" for p in manifest_rel_paths}
        allowed_emitted.add(f"{sql_dist_prefix}{SQL_MANIFEST_NAME}")
        emitted = sorted(p for p in raw_emitted if p in allowed_emitted)
        for p in sorted(allowed_emitted):
            if (ws_root / p).is_file() and p not in emitted:
                emitted.append(p)
        emitted = sorted(dict.fromkeys(emitted))
    else:
        emitted = raw_emitted

    src_rels = [p.resolve().relative_to(ws_root).as_posix() for p in sql_files]
    provenance = {
        rel_p: {"producer": "package_sql.py", "inputs": list(src_rels), "origin": "generated"}
        for rel_p in emitted
    }
    produced_hashes = _freeze_produced_hashes(ws_root, emitted)
    return stage_result(
        "sql",
        Status.PASS,
        f"Packaged {len(sql_files)} src SQL file(s) -> {len(emitted)} fresh dist file(s) (encoding={encoding})",
        details={"encoding": encoding, "emitted": emitted, "produced_hashes": produced_hashes, "provenance": provenance},
    )


def _collect_sql_deliverable_items(
    sql_dist_dir: Path,
    encoding_mode: str | None,
    *,
    allowed_emitted: set[str] | None = None,
    ws_root: Path | None = None,
) -> list[tuple[Path, str]]:
    """Collect SQL deliverable items STRICTLY from ``sql_manifest.json`` (P1-04 / T37)."""
    items: list[tuple[Path, str]] = []
    if not sql_dist_dir.is_dir():
        return items

    sql_manifest_path = sql_dist_dir / SQL_MANIFEST_NAME
    if not sql_manifest_path.is_file():
        return items

    mres = load_json_strict_file(sql_manifest_path)
    if mres.status != "READY" or not isinstance(mres.data, dict):
        return items

    active_mode = encoding_mode
    if active_mode is None:
        mode_val = mres.data.get("encoding_mode")
        if isinstance(mode_val, str) and mode_val:
            active_mode = mode_val

    want_utf8 = active_mode in (None, "utf8", "utf8-bom", "both")
    want_gbk = active_mode in (None, "gbk", "both")

    dist_files = mres.data.get("dist_files")
    raw_rel_keys: list[str] = []
    if isinstance(dist_files, dict):
        raw_rel_keys = sorted(normalize_rel_path(k) for k in dist_files)
    elif isinstance(dist_files, list):
        raw_rel_keys = sorted(
            normalize_rel_path(item["path"])
            for item in dist_files
            if isinstance(item, dict) and item.get("path")
        )
    else:
        return items

    dist_root_resolved = sql_dist_dir.resolve()
    ws_resolved = ws_root.resolve() if ws_root is not None else None

    for rel_key in raw_rel_keys:
        if rel_key.lower() == SQL_MANIFEST_NAME.lower():
            continue
        top = rel_key.split("/", 1)[0].upper() if "/" in rel_key else "UTF8"
        if top == "UTF8" and not want_utf8:
            continue
        if top == "GBK" and not want_gbk:
            continue
        try:
            src_fp = ensure_within_workspace(rel_key, dist_root_resolved, allow_root=False)
        except WorkspaceSecurityError:
            continue
        if not src_fp.is_file():
            continue
        if allowed_emitted is not None and ws_resolved is not None:
            ws_rel = src_fp.relative_to(ws_resolved).as_posix()
            if ws_rel not in allowed_emitted:
                continue
        dst_rel = rel_key if "/" in rel_key else f"UTF8/{rel_key}"
        items.append((src_fp, dst_rel))
    return items


def seed_sample_sql(sql_src_dir: Path, service: str, dmp_file: str) -> list[str]:
    """Generate strict-passing sample Oracle 19c SQL aligned with 玩具进销存管理系统."""
    _ = (service, dmp_file)
    schema_sql = """-- 01_schema.sql: 玩具进销存管理系统示例建表脚本（与 specs/relations.json、specs/dd.json 一致）
-- 编码说明: UTF-8 (NLS_LANG=SIMPLIFIED CHINESE_CHINA.AL32UTF8)
SET DEFINE OFF;

CREATE TABLE Supplier (
    SupNo    VARCHAR2(12)  NOT NULL,
    SupName  VARCHAR2(80)  NOT NULL,
    SupPhone VARCHAR2(20)  NOT NULL,
    CONSTRAINT pk_supplier PRIMARY KEY (SupNo),
    CONSTRAINT uq_supplier_phone UNIQUE (SupPhone)
);

CREATE TABLE Toy (
    ToyNo     VARCHAR2(12)  NOT NULL,
    ToyName   VARCHAR2(80)  NOT NULL,
    StockQty  NUMBER(10,0)  DEFAULT 0 NOT NULL,
    SalePrice NUMBER(10,2)  NOT NULL,
    CONSTRAINT pk_toy PRIMARY KEY (ToyNo),
    CONSTRAINT ck_toy_stock CHECK (StockQty >= 0),
    CONSTRAINT ck_toy_price CHECK (SalePrice > 0)
);

CREATE TABLE Customer (
    CustNo   VARCHAR2(12)  NOT NULL,
    CustName VARCHAR2(60)  NOT NULL,
    Phone    VARCHAR2(20)  NOT NULL,
    CONSTRAINT pk_customer PRIMARY KEY (CustNo),
    CONSTRAINT uq_customer_phone UNIQUE (Phone)
);

CREATE TABLE Purchase (
    PurNo   VARCHAR2(16) NOT NULL,
    PurDate DATE         NOT NULL,
    SupNo   VARCHAR2(12) NOT NULL,
    CONSTRAINT pk_purchase PRIMARY KEY (PurNo),
    CONSTRAINT fk_purchase_supplier FOREIGN KEY (SupNo) REFERENCES Supplier (SupNo)
);

CREATE TABLE PurchaseItem (
    PurNo     VARCHAR2(16) NOT NULL,
    ToyNo     VARCHAR2(12) NOT NULL,
    Qty       NUMBER(10,0) NOT NULL,
    UnitPrice NUMBER(10,2) NOT NULL,
    CONSTRAINT pk_purchaseitem PRIMARY KEY (PurNo, ToyNo),
    CONSTRAINT fk_pi_purchase FOREIGN KEY (PurNo) REFERENCES Purchase (PurNo),
    CONSTRAINT fk_pi_toy FOREIGN KEY (ToyNo) REFERENCES Toy (ToyNo),
    CONSTRAINT ck_pi_qty CHECK (Qty > 0),
    CONSTRAINT ck_pi_price CHECK (UnitPrice > 0)
);

CREATE TABLE Damage (
    DmgNo   VARCHAR2(16)  NOT NULL,
    ToyNo   VARCHAR2(12)  NOT NULL,
    DmgQty  NUMBER(10,0)  NOT NULL,
    Reason  VARCHAR2(120) NOT NULL,
    DmgDate DATE          NOT NULL,
    CONSTRAINT pk_damage PRIMARY KEY (DmgNo),
    CONSTRAINT fk_damage_toy FOREIGN KEY (ToyNo) REFERENCES Toy (ToyNo),
    CONSTRAINT ck_damage_qty CHECK (DmgQty > 0)
);

CREATE TABLE Sale (
    SaleNo   VARCHAR2(16) NOT NULL,
    SaleDate DATE         NOT NULL,
    CustNo   VARCHAR2(12) NOT NULL,
    CONSTRAINT pk_sale PRIMARY KEY (SaleNo),
    CONSTRAINT fk_sale_customer FOREIGN KEY (CustNo) REFERENCES Customer (CustNo)
);

CREATE TABLE SaleItem (
    SaleNo    VARCHAR2(16) NOT NULL,
    ToyNo     VARCHAR2(12) NOT NULL,
    Qty       NUMBER(10,0) NOT NULL,
    UnitPrice NUMBER(10,2) NOT NULL,
    CONSTRAINT pk_saleitem PRIMARY KEY (SaleNo, ToyNo),
    CONSTRAINT fk_si_sale FOREIGN KEY (SaleNo) REFERENCES Sale (SaleNo),
    CONSTRAINT fk_si_toy FOREIGN KEY (ToyNo) REFERENCES Toy (ToyNo),
    CONSTRAINT ck_si_qty CHECK (Qty > 0),
    CONSTRAINT ck_si_price CHECK (UnitPrice > 0)
);

COMMENT ON TABLE Supplier IS '供应商信息表';
COMMENT ON TABLE Toy IS '玩具商品与库存表';
COMMENT ON TABLE Customer IS '客户信息表';
COMMENT ON TABLE Purchase IS '采购入库单表';
COMMENT ON TABLE PurchaseItem IS '采购明细表';
COMMENT ON TABLE Damage IS '报损记录表';
COMMENT ON TABLE Sale IS '销售单表';
COMMENT ON TABLE SaleItem IS '销售明细表';
"""
    sup_names = [
        "星辰积木厂", "乐童木玩", "云帆模型", "童趣毛绒", "智慧拼图",
        "彩虹益智", "青禾科教", "海贝动漫", "森语桌游", "跃动滑板",
    ]
    toy_names = [
        "城堡积木套装", "原木轨道火车", "遥控越野车", "长耳兔毛绒", "世界地图拼图",
        "磁力几何片", "太阳能机器人", "桌面航海棋", "声光工程车", "儿童平衡滑板",
    ]
    cust_names = [
        "林小禾", "陈启明", "周雨桐", "赵景行", "吴思远",
        "郑安然", "王书瑶", "孙明泽", "徐知夏", "胡景辰",
    ]
    dmg_reasons = [
        "外箱受潮", "运输挤压破损", "展品零件缺失", "陈列掉漆", "包装封口开裂",
        "电池仓接触不良", "轮轴卡滞", "布面轻微勾丝", "卡片折角", "漆面划痕",
    ]

    data_lines = ["-- 02_data.sql: 玩具进销存管理系统示例数据（每表 10 条）", "SET DEFINE OFF;", ""]
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Supplier (SupNo, SupName, SupPhone) VALUES ('SUP{i:03d}', '{sup_names[i-1]}', '1380000{i:04d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Toy (ToyNo, ToyName, StockQty, SalePrice) VALUES ('TOY{i:03d}', '{toy_names[i-1]}', {40 + i * 5}, {29 + i * 10}.00);"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Customer (CustNo, CustName, Phone) VALUES ('CUS{i:03d}', '{cust_names[i-1]}', '1390000{i:04d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Purchase (PurNo, PurDate, SupNo) VALUES ('PUR2026{i:03d}', TO_DATE('2026-09-{i:02d}', 'YYYY-MM-DD'), 'SUP{i:03d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO PurchaseItem (PurNo, ToyNo, Qty, UnitPrice) VALUES ('PUR2026{i:03d}', 'TOY{i:03d}', {10 + i}, {18 + i * 6}.00);"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Damage (DmgNo, ToyNo, DmgQty, Reason, DmgDate) VALUES ('DMG2026{i:03d}', 'TOY{i:03d}', {(i % 3) + 1}, '{dmg_reasons[i-1]}', TO_DATE('2026-10-{i:02d}', 'YYYY-MM-DD'));"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO Sale (SaleNo, SaleDate, CustNo) VALUES ('SAL2026{i:03d}', TO_DATE('2026-11-{i:02d}', 'YYYY-MM-DD'), 'CUS{i:03d}');"
        )
    data_lines.append("")
    for i in range(1, 11):
        data_lines.append(
            f"INSERT INTO SaleItem (SaleNo, ToyNo, Qty, UnitPrice) VALUES ('SAL2026{i:03d}', 'TOY{i:03d}', {(i % 4) + 1}, {29 + i * 10}.00);"
        )
    data_lines.extend(["", "COMMIT;", ""])

    objects_sql = """-- 03_objects.sql: 索引、视图、存储过程与触发器示例
SET DEFINE OFF;

CREATE INDEX idx_purchase_supno ON Purchase (SupNo);
CREATE INDEX idx_sale_custno ON Sale (CustNo);
CREATE INDEX idx_damage_toyno ON Damage (ToyNo);

CREATE OR REPLACE VIEW v_toy_sales_summary AS
SELECT t.ToyNo,
       t.ToyName,
       NVL(SUM(si.Qty), 0) AS TotalSoldQty,
       NVL(SUM(si.Qty * si.UnitPrice), 0) AS TotalSalesAmt
FROM Toy t
LEFT JOIN SaleItem si ON si.ToyNo = t.ToyNo
GROUP BY t.ToyNo, t.ToyName;

CREATE OR REPLACE VIEW v_instock_toys AS
SELECT ToyNo, ToyName, StockQty, SalePrice
FROM Toy
WHERE StockQty > 0
WITH CHECK OPTION;

CREATE OR REPLACE PROCEDURE sp_restock_toy (
    p_toy_no IN Toy.ToyNo%TYPE,
    p_qty    IN NUMBER
) IS
BEGIN
    IF p_qty <= 0 THEN
        RAISE_APPLICATION_ERROR(-20001, '补货数量必须大于 0');
    END IF;
    UPDATE Toy
    SET StockQty = StockQty + p_qty
    WHERE ToyNo = p_toy_no;
    IF SQL%ROWCOUNT = 0 THEN
        RAISE_APPLICATION_ERROR(-20002, '未找到指定玩具编号');
    END IF;
    COMMIT;
END sp_restock_toy;
/

CREATE OR REPLACE TRIGGER trg_si_after_insert
AFTER INSERT ON SaleItem
FOR EACH ROW
BEGIN
    UPDATE Toy
    SET StockQty = StockQty - :NEW.Qty
    WHERE ToyNo = :NEW.ToyNo;
END trg_si_after_insert;
/
"""

    verify_sql = """-- 04_verify.sql: 核验脚本
SET DEFINE OFF;
SET SERVEROUTPUT ON;

SELECT 'SUPPLIER' AS tbl, COUNT(*) AS cnt FROM Supplier
UNION ALL SELECT 'TOY', COUNT(*) FROM Toy
UNION ALL SELECT 'CUSTOMER', COUNT(*) FROM Customer
UNION ALL SELECT 'PURCHASE', COUNT(*) FROM Purchase
UNION ALL SELECT 'PURCHASEITEM', COUNT(*) FROM PurchaseItem
UNION ALL SELECT 'DAMAGE', COUNT(*) FROM Damage
UNION ALL SELECT 'SALE', COUNT(*) FROM Sale
UNION ALL SELECT 'SALEITEM', COUNT(*) FROM SaleItem;

SELECT ToyNo, ToyName, TotalSoldQty, TotalSalesAmt
FROM v_toy_sales_summary
ORDER BY TotalSalesAmt DESC;

BEGIN
    DBMS_OUTPUT.PUT_LINE('Toy sample verification completed.');
END;
/
"""

    files = {
        "01_schema.sql": schema_sql,
        "02_data.sql": "\n".join(data_lines),
        "03_objects.sql": objects_sql,
        "04_verify.sql": verify_sql,
    }
    copied: list[str] = []
    for name, content in files.items():
        dst = sql_src_dir / name
        write_text_utf8(dst, content)
        copied.append(str(dst.relative_to(sql_src_dir.parent.parent).as_posix()))
    return copied
