# -*- coding: utf-8 -*-
"""回归测试：自定义外观统一、开关居中、7z 与编码自动检测、批量重命名增强及数据库可视化增删改表。"""

from __future__ import annotations

import asyncio
import sqlite3
import zipfile
from pathlib import Path

import flet as ft
import openpyxl
import pytest

from components.active_tools_panel import close_active_tools_panel, toggle_active_tools_panel
from components.app_theme import build_app_theme
from components.surface import SurfaceContainer
from components.workspace_ui import (
    OutputDirBar,
    WorkspaceSwitch,
    tool_header,
    workspace_dialog,
    workspace_dropdown,
    workspace_output_dir_bar,
    workspace_switch,
)
from services.config_service import ConfigService
from services.database_manager_service import DatabaseManagerService, coerce_input_value
from services.file_tools_service import FileToolsService
from services.others_pro_service import OthersProService
from utils.file_utils import _ensure_file_picker_file_subscriptable
from views.dev_tools.sqlite_viewer_view import DatabaseManagerView
from views.others.archive_tool_view import ArchiveToolView
from views.others.reminder_view import ReminderView


class _DummyPage:
    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self.theme_mode = ft.ThemeMode.DARK
        self.width = 1200
        self.height = 820
        self.overlay: list = []
        self.dialogs: list = []
        self._tasks: list[asyncio.Task] = []

    def update(self) -> None:
        pass

    def show_dialog(self, dlg) -> None:
        self.dialogs.append(dlg)

    def pop_dialog(self) -> None:
        if self.dialogs:
            self.dialogs.pop()

    def run_task(self, coro_fn, *args, **kwargs):
        if self._loop is not None:
            t = self._loop.create_task(coro_fn(*args, **kwargs))
            self._tasks.append(t)
            return t
        return None

    async def drain(self) -> None:
        while self._tasks:
            batch = list(self._tasks)
            self._tasks.clear()
            await asyncio.gather(*batch)


def _make_cfg(tmp_path: Path) -> ConfigService:
    cfg = ConfigService()
    data_d = tmp_path / "data"
    out_d = tmp_path / "out"
    data_d.mkdir(parents=True, exist_ok=True)
    out_d.mkdir(parents=True, exist_ok=True)
    cfg.get_data_dir = lambda: data_d
    cfg.get_output_dir = lambda: out_d
    return cfg


def test_workspace_switch_off_and_on_concentric_centering() -> None:
    sw_off = workspace_switch(value=False)
    assert isinstance(sw_off, WorkspaceSwitch) or hasattr(sw_off, "_track")
    raw_off = sw_off if isinstance(sw_off, WorkspaceSwitch) else sw_off
    assert raw_off._track.width == 34
    assert raw_off._track.height == 20
    # 关闭态与开启态轨道均保持 1px 边框，内部净高 18px，14px 圆球 top=2 上下各留 2px 严格垂直居中
    assert raw_off._track.border is not None and raw_off._track.border.top.width == 1
    assert raw_off._thumb.width == 14 and raw_off._thumb.height == 14
    assert raw_off._thumb.top == 2 and raw_off._thumb.left == 2

    raw_off.value = True
    assert raw_off._track.border is not None and raw_off._track.border.top.width == 1
    assert raw_off._thumb.top == 2 and raw_off._thumb.left == 16


def test_active_tools_popover_and_controls_obey_custom_opacity(tmp_path: Path) -> None:
    page = _DummyPage()
    cfg = _make_cfg(tmp_path)
    cfg.set_config_value("panel_background_opacity", 0.22)
    cfg.set_config_value("card_background_opacity", 0.30)
    page._surface_config = cfg

    toggle_active_tools_panel(page)
    try:
        assert len(page.overlay) == 1
        overlay_stack = page.overlay[0]
        panel_card = overlay_stack.controls[1].content
        assert isinstance(panel_card, SurfaceContainer)
        assert panel_card._surface_role == "panel"
        assert "0.22" in str(panel_card.bgcolor)
        assert panel_card.blur is not None
    finally:
        close_active_tools_panel(page)

    # tool_header 返回按钮包裹在 SurfaceContainer(input) 中
    hdr = tool_header("PDF 工具", "合并与拆分", on_back=lambda _: None)
    assert isinstance(hdr.controls[0], SurfaceContainer)
    assert hdr.controls[0]._surface_role == "input"

    # workspace_dropdown 弹出菜单跟随透明度并消除低透明度黑底阴影
    dd = workspace_dropdown(label="模式", value="a", options=[ft.dropdown.Option("a", "选项A")])
    dd.apply_background_opacity(0.25)
    assert dd.menu_style is not None
    assert dd.menu_style.elevation == 0
    assert dd.menu_style.shadow_color == ft.Colors.TRANSPARENT

    # build_app_theme 注入按钮、下拉菜单与弹窗主题
    theme = build_app_theme(
        ft.Colors.BLUE,
        None,
        dark=True,
        opacities={"panel": 0.25, "card": 0.30, "input": 0.20},
    )
    assert theme.button_theme is not None
    assert theme.outlined_button_theme is not None
    assert theme.dropdown_theme is not None and theme.dropdown_theme.menu_style is not None
    assert theme.popup_menu_theme is not None
    assert theme.dialog_theme is not None


def test_file_picker_file_subscriptable_shim_and_output_dir_bar(tmp_path: Path) -> None:
    _ensure_file_picker_file_subscriptable()
    fpf = ft.FilePickerFile(id=1, name="report.pdf", path="/tmp/report.pdf", size=128)
    assert fpf["path"] == "/tmp/report.pdf"
    assert fpf["name"] == "report.pdf"
    assert fpf.get("size") == 128
    assert fpf.get("nonexistent", "fallback") == "fallback"

    page = _DummyPage()
    cfg = _make_cfg(tmp_path)
    bar = workspace_output_dir_bar(page, cfg, subdir="enc_out")
    assert isinstance(bar, OutputDirBar)
    default_resolved = bar.resolve_dir()
    assert default_resolved.name == "enc_out" and default_resolved.is_dir()

    src_dir = tmp_path / "user_docs"
    src_dir.mkdir()
    src_file = src_dir / "secret.pdf"
    src_file.write_bytes(b"hello")
    assert bar.same_dir_switch is not None
    bar.same_dir_switch.value = True
    assert bar.resolve_dir(src_file) == src_dir.resolve()

    dlg = workspace_dialog(page, title="桌面弹窗测试", content=ft.Text("表单主体"))
    assert isinstance(dlg, ft.AlertDialog)
    assert dlg.modal is True


def test_reminder_left_panel_is_scrollable(tmp_path: Path) -> None:
    page = _DummyPage()
    cfg = _make_cfg(tmp_path)
    view = ReminderView(page, cfg)
    try:
        # 递归查找左侧新建表单的可滚动 Column，确保底部开关不会被裁切遮挡
        found_scrollable_form = False

        def _walk(ctrl) -> None:
            nonlocal found_scrollable_form
            if isinstance(ctrl, ft.Column) and ctrl.scroll == ft.ScrollMode.AUTO and ctrl.expand:
                if any(ctrl_child is view.title_input for ctrl_child in ctrl.controls):
                    found_scrollable_form = True
            for attr in ("content", "controls"):
                val = getattr(ctrl, attr, None)
                if isinstance(val, list):
                    for item in val:
                        _walk(item)
                elif val is not None:
                    _walk(val)

        _walk(view)
        assert found_scrollable_form is True
    finally:
        view.cleanup()


def test_archive_7z_roundtrip_and_auto_gbk_zip_detection(tmp_path: Path) -> None:
    # 1. 7z 打包、预览列表与解压往返
    src_a = tmp_path / "说明文档.txt"
    src_b = tmp_path / "sub" / "数据.json"
    src_b.parent.mkdir()
    src_a.write_text("MTools 7z 中文内容测试", encoding="utf-8")
    src_b.write_text('{"ok": true}', encoding="utf-8")

    out_7z = tmp_path / "bundle.7z"
    pack_res = OthersProService.pack_archive([src_a, src_b.parent], out_7z, fmt="7z")
    assert out_7z.is_file() and pack_res["packed_count"] >= 2

    listing_7z = OthersProService.list_archive(out_7z)
    assert listing_7z["kind"] == "7z"
    names_7z = [item["name"] for item in listing_7z["entries"]]
    assert any("说明文档.txt" in n for n in names_7z)

    ext_7z_dir = tmp_path / "extracted_7z"
    OthersProService.extract_archive(out_7z, ext_7z_dir)
    extracted_txts = list(ext_7z_dir.rglob("说明文档.txt"))
    assert extracted_txts and extracted_txts[0].read_text(encoding="utf-8") == "MTools 7z 中文内容测试"

    # 2. 构造传统 Windows GBK 文件名 ZIP（不置 UTF-8 flag bit 0x800），验证零配置自动编码识别
    gbk_zip = tmp_path / "legacy_gbk.zip"
    cn_name = "财务汇总_2026年终版.csv"
    with zipfile.ZipFile(gbk_zip, "w") as zf:
        zinfo = zipfile.ZipInfo(filename=cn_name.encode("gbk").decode("cp437"))
        zinfo.flag_bits &= ~0x800
        zf.writestr(zinfo, "col1,col2\n1,2\n".encode("utf-8"))

    listing_zip = OthersProService.list_archive(gbk_zip)
    assert listing_zip["entries"][0]["name"] == cn_name

    ext_zip_dir = tmp_path / "extracted_gbk"
    OthersProService.extract_archive(gbk_zip, ext_zip_dir)
    assert (ext_zip_dir / cn_name).is_file()

    # 确认不存在任何密码爆破接口
    assert not hasattr(OthersProService, "crack_archive_password")
    assert not hasattr(OthersProService, "bruteforce_password")
    page = _DummyPage()
    av = ArchiveToolView(page, _make_cfg(tmp_path))
    assert not hasattr(av, "enc_dropdown")


def test_batch_rename_folder_mode_extension_modes_and_excel_export(tmp_path: Path) -> None:
    # 1. 文件模式：后缀名策略 + 按所属文件夹独立编号
    dir_a = tmp_path / "album_a"
    dir_b = tmp_path / "album_b"
    dir_a.mkdir()
    dir_b.mkdir()
    f1 = dir_a / "IMG_01.JPG"
    f2 = dir_a / "IMG_02.JPG"
    f3 = dir_b / "RAW_99.PNG"
    for p in (f1, f2, f3):
        p.write_bytes(b"img")

    plan_files = FileToolsService.preview_batch_rename(
        [f1, f2, f3],
        find_text=r".+",
        replace_text="photo",
        use_regex=True,
        numbering=True,
        start_index=1,
        step=1,
        pad_width=2,
        ext_mode="lower_ext",
        per_folder_numbering=True,
    )
    by_src = {item["src"]: item for item in plan_files}
    assert by_src[f1]["dst"].name == "photo_01.jpg"
    assert by_src[f2]["dst"].name == "photo_02.jpg"
    assert by_src[f3]["dst"].name == "photo_01.png"

    # 统一改后缀名
    plan_custom_ext = FileToolsService.preview_batch_rename(
        [f1],
        ext_mode="custom",
        custom_ext="webp",
    )
    assert plan_custom_ext[0]["dst"].name == "IMG_01.webp"

    # 2. 文件夹模式：含点号的文件夹名不会被误拆后缀，且支持父子嵌套目录安全重命名与撤销
    parent_folder = tmp_path / "proj.v1.2_old"
    child_folder = parent_folder / "module.v1.0_old"
    child_folder.mkdir(parents=True)
    marker = child_folder / "keep.txt"
    marker.write_text("nested", encoding="utf-8")

    plan_folders = FileToolsService.preview_batch_rename(
        [parent_folder, child_folder],
        find_text="_old",
        replace_text="_release",
        use_regex=False,
        treat_as_folders=True,
    )
    folder_map = {item["src"]: item for item in plan_folders}
    assert folder_map[parent_folder]["dst"].name == "proj.v1.2_release"
    assert folder_map[child_folder]["dst"].name == "module.v1.0_release"

    exec_res = FileToolsService.execute_batch_rename(plan_folders)
    assert exec_res["count"] == 2
    renamed_marker = tmp_path / "proj.v1.2_release" / "module.v1.0_release" / "keep.txt"
    assert renamed_marker.read_text(encoding="utf-8") == "nested"

    # 导出 Excel 对应关系表
    xlsx_out = tmp_path / "rename_mapping.xlsx"
    FileToolsService.export_rename_mapping_to_excel(exec_res["records"], xlsx_out)
    assert xlsx_out.is_file()
    wb = openpyxl.load_workbook(xlsx_out)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][0] == "序号"
    assert "原名称" in rows[0] and "重命名后名称" in rows[0]
    assert len(rows) == 3  # 表头 + 2 个文件夹
    # 验证子文件夹导出行的新完整路径已反映父文件夹改名后的真实路径
    child_rows = [r for r in rows[1:] if r[4] == "module.v1.0_old"]
    assert child_rows and "proj.v1.2_release" in str(child_rows[0][9])

    # 撤销重命名还原嵌套文件夹
    undo_res = FileToolsService.undo_batch_rename(exec_res["renamed"])
    assert undo_res["restored"] == 2
    assert marker.read_text(encoding="utf-8") == "nested"


def test_database_manager_crud_visual_ddl_and_live_view(tmp_path: Path) -> None:
    db_file = tmp_path / "interactive.db"
    conn_cfg = {"engine": "sqlite", "file_path": str(db_file)}

    # 1. 可视化建表
    create_res = DatabaseManagerService.create_table(
        conn_cfg,
        "products",
        [
            {"name": "id", "type": "INTEGER", "pk": True, "auto_increment": True, "nullable": False},
            {"name": "title", "type": "TEXT", "pk": False, "nullable": False},
            {"name": "price", "type": "REAL", "pk": False, "nullable": True, "default": "9.9"},
        ],
    )
    assert create_res["ok"] is True

    # 多引擎建表 SQL 生成校验
    my_sql = DatabaseManagerService.build_create_table_sql(
        "mysql",
        "orders",
        [{"name": "id", "type": "BIGINT", "pk": True, "auto_increment": True, "comment": "主键ID"}],
    )
    assert "AUTO_INCREMENT" in my_sql and "COMMENT '主键ID'" in my_sql
    pg_sql = DatabaseManagerService.build_create_table_sql(
        "postgres",
        "orders",
        [{"name": "id", "type": "BIGINT", "pk": True, "auto_increment": True}],
    )
    assert "BIGSERIAL" in pg_sql

    # 2. 插入数据行（含自动自增主键与默认值列省略）
    DatabaseManagerService.insert_row(conn_cfg, "products", values={"title": "机械键盘", "price": 299.5})
    DatabaseManagerService.insert_row(conn_cfg, "products", values={"title": "鼠标垫"})

    browsed = DatabaseManagerService.browse_table(conn_cfg, "products", order_by="id")
    assert browsed["total_count"] == 2
    row0 = dict(zip(browsed["columns"], browsed["rows"][0]))
    assert row0 == {"id": 1, "title": "机械键盘", "price": 299.5}
    row1 = dict(zip(browsed["columns"], browsed["rows"][1]))
    assert row1 == {"id": 2, "title": "鼠标垫", "price": 9.9}

    # 3. 双击修改单个单元格（含修改数值与置为 NULL）
    DatabaseManagerService.update_cell(
        conn_cfg,
        "products",
        column="price",
        new_value=coerce_input_value("359.0", "REAL"),
        original_row=row0,
        pk_columns=["id"],
    )
    DatabaseManagerService.update_cell(
        conn_cfg,
        "products",
        column="price",
        new_value=coerce_input_value("", "REAL", is_null=True),
        original_row=row1,
        pk_columns=["id"],
    )
    after_edit = DatabaseManagerService.browse_table(conn_cfg, "products", order_by="id")
    assert after_edit["rows"][0][2] == 359.0
    assert after_edit["rows"][1][2] is None

    # 4. 只读保护开关拦截所有写与 DDL 操作
    with pytest.raises(PermissionError):
        DatabaseManagerService.update_cell(
            conn_cfg, "products", column="title", new_value="X", original_row=row0, pk_columns=["id"], read_only=True
        )
    with pytest.raises(PermissionError):
        DatabaseManagerService.add_column(conn_cfg, "products", col_name="stock", col_type="INTEGER", read_only=True)

    # 5. 新增字段（含在已有数据的 SQLite 表上新增 NOT NULL 字段）
    DatabaseManagerService.add_column(
        conn_cfg,
        "products",
        col_name="stock",
        col_type="INTEGER",
        nullable=False,
        default="10",
    )
    # 修改字段名与字段类型（触发 SQLite 原子重建表并完整保留已有数据）
    DatabaseManagerService.alter_column(
        conn_cfg,
        "products",
        old_name="stock",
        new_name="inventory_qty",
        col_type="NUMERIC",
        nullable=False,
        default="20",
    )
    schema_after = DatabaseManagerService.inspect_table(conn_cfg, "products")
    col_map = {c["name"]: c for c in schema_after["columns"]}
    assert "inventory_qty" in col_map and "stock" not in col_map
    assert col_map["inventory_qty"]["type"] == "NUMERIC"

    # 删除字段
    DatabaseManagerService.drop_column(conn_cfg, "products", col_name="inventory_qty")
    schema_dropped = DatabaseManagerService.inspect_table(conn_cfg, "products")
    assert all(c["name"] != "inventory_qty" for c in schema_dropped["columns"])

    # 删除单行记录
    DatabaseManagerService.delete_row(conn_cfg, "products", original_row=row1, pk_columns=["id"])
    assert DatabaseManagerService.browse_table(conn_cfg, "products")["total_count"] == 1

    # 6. 无主键且存在完全重复行的数据表：修改/删除仅命中单行，不误伤重复行
    with sqlite3.connect(db_file) as raw_c:
        raw_c.execute("CREATE TABLE logs_nopk (tag TEXT, msg TEXT)")
        raw_c.execute("INSERT INTO logs_nopk VALUES ('dup', 'same'), ('dup', 'same')")
    DatabaseManagerService.update_cell(
        conn_cfg,
        "logs_nopk",
        column="msg",
        new_value="changed_once",
        original_row={"tag": "dup", "msg": "same"},
        pk_columns=[],
    )
    nopk_rows = DatabaseManagerService.browse_table(conn_cfg, "logs_nopk")["rows"]
    assert sorted(r[1] for r in nopk_rows) == ["changed_once", "same"]

    # 重命名表与删表
    DatabaseManagerService.rename_table(conn_cfg, "logs_nopk", "logs_archived")
    t_names = [t["name"] for t in DatabaseManagerService.list_tables(conn_cfg)]
    assert "logs_archived" in t_names and "logs_nopk" not in t_names
    DatabaseManagerService.drop_table(conn_cfg, "logs_archived")
    assert "logs_archived" not in [t["name"] for t in DatabaseManagerService.list_tables(conn_cfg)]

    # 7. DatabaseManagerView 视图联调：表头渲染真实类型、双击单元格弹窗与建表/改字段弹窗
    async def _run_ui() -> None:
        loop = asyncio.get_running_loop()
        page = _DummyPage(loop)
        view = DatabaseManagerView(page, _make_cfg(tmp_path))
        assert view.readonly_sw.value is False
        view.add_files([db_file])
        await page.drain()

        assert view._selected_table == "products"
        assert view._pk_columns == ["id"]
        assert view._column_meta_map["title"]["type"] == "TEXT"

        grid_wrap = view.data_grid_host.controls[0]
        assert isinstance(grid_wrap, ft.Row)
        dt = grid_wrap.controls[0]
        assert isinstance(dt, ft.DataTable)
        # 3 个数据列 + 1 个操作列，且数据单元格均挂载了 on_double_tap
        assert len(dt.columns) == 4
        assert dt.rows[0].cells[1].on_double_tap is not None

        view._open_edit_cell_dialog("title", "机械键盘", {"id": 1, "title": "机械键盘", "price": 359.0})
        assert len(page.dialogs) == 1
        page.pop_dialog()

        view._open_create_table_dialog()
        assert len(page.dialogs) == 1
        page.pop_dialog()

        view._open_column_dialog(mode="add")
        assert len(page.dialogs) == 1
        page.pop_dialog()
        view.cleanup()

    asyncio.run(_run_ui())
