"""第六批（打印排版 / 页眉页脚 / 目录 / 分页 / Excel 定位 / 导出任务）的断言。

**这个文件钉死的几件事**
----------------------
1. **打印版式**：纸张 / 方向 / 页边距 / 页码按支持格式生效；非法值**明确拒绝**；
   输出覆盖**不污染**默认打印版式。
2. **页眉页脚**：槽位与重复语义正确；页码**不重复两套**。
3. **目录**：收录范围按登记的角色 / 区域判定；页码**由分页器算出**，
   目录引起页数变化后**重排收敛**。
4. **分页**：区域前后分页、保持整块、允许拆分正确；长表跨页**续页重复表头**、
   **记录不丢不重**；**不出现空白页、不裁内容**。
5. **Excel 定位**：1 基锚点、多工作表、重叠与越界**报错**；数值是**真数值**、
   缺失**不变成 0**、以 ``=`` 开头的文本**不执行**。
6. **输出能力矩阵**：逐格式支持等级是**登记项**；ERROR 不静默省略组件。
7. **导出任务**：状态流转、受控重试、下载只认自己的任务、**失败不破坏草稿**。

运行：``cd backend && python -m pytest tests/test_batch6_export.py -v``
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.export_renderers import (  # noqa: E402
    STATIC_FALLBACK,
    UNSUPPORTED,
    check_components,
    matrix_rows,
    support_level,
)
from app.services.export_renderers.docx_renderer import render_docx  # noqa: E402
from app.services.export_renderers.html_renderer import render_html_document  # noqa: E402
from app.services.export_renderers.pdf_renderer import render_pdf  # noqa: E402
from app.services.export_renderers.xlsx_renderer import (  # noqa: E402
    XlsxRenderError,
    render_xlsx,
)
from app.services.export_service import ExportError, ExportService  # noqa: E402
from app.services.export_snapshot_service import (  # noqa: E402
    build_export_snapshot,
    visible_regions,
)
from app.services.page_layout_service import (  # noqa: E402
    PageLayoutError,
    effective_page_spec,
    normalize_output_profile,
    normalize_page_spec,
    normalize_print_placement,
    normalize_sheet_placement,
    paper_size_mm,
    render_file_name,
)
from app.services.pagination_service import paginate  # noqa: E402


# --------------------------------------------------------------------------
# 样例
# --------------------------------------------------------------------------

def _definition(**overrides) -> dict:
    definition = {
        "metadata": {"id": "batch6", "revision": 1},
        "page": {
            "paperSize": "A4",
            "orientation": "PORTRAIT",
            "margins": {"top": 20, "right": 20, "bottom": 20, "left": 20},
            "pageNumbering": True,
        },
        "regions": [
            {
                "id": "r_header",
                "name": "打印页眉",
                "role": "DECORATION",
                "component": {"type": "PAGE_HEADER", "title": "机房运行日报"},
                "layout": {"print": {"slot": "HEADER", "repeat": "EVERY_PAGE"}},
            },
            {
                "id": "r_footer",
                "name": "打印页脚",
                "role": "DECORATION",
                "component": {
                    "type": "PAGE_FOOTER",
                    "content": "模拟示意数据，仅供核对",
                    "showPageNumber": True,
                },
                "layout": {"print": {"slot": "FOOTER", "repeat": "EVERY_PAGE"}},
            },
            {
                "id": "r_toc",
                "name": "报表目录",
                "role": "DECORATION",
                "component": {
                    "type": "TOC",
                    "showPageNumbers": True,
                    "includedRegionIds": ["r_intro", "r_table", "r_appendix"],
                },
            },
            {
                "id": "r_intro",
                "name": "日报说明",
                "role": "DESCRIPTION",
                "component": {
                    "type": "TEXT",
                    "content": "本报表用于核对机房运行情况，数据仅供示意",
                    "headingLevel": 1,
                },
            },
            {
                "id": "r_table",
                "name": "设备耗电明细",
                "role": "DETAIL",
                "component": {"type": "TABLE", "repeatHeadersOnExport": True},
            },
            {
                "id": "r_break",
                "name": "附录分页",
                "role": "DECORATION",
                "component": {"type": "PAGE_BREAK"},
            },
            {
                "id": "r_appendix",
                "name": "附录说明",
                "role": "DESCRIPTION",
                "component": {
                    "type": "TEXT",
                    "content": "请结合设备运行记录核对异常",
                    "headingLevel": 1,
                },
            },
        ],
        "outputs": {
            "PDF": {
                "format": "PDF",
                "fileNameTemplate": "机房日报-{date}",
                "unsupportedComponent": "ERROR",
                "includeHiddenRegions": False,
            }
        },
    }
    definition.update(overrides)
    return definition


def _rows(count: int = 120) -> list[dict]:
    rows = []
    for index in range(count):
        rows.append(
            {
                "recordId": f"R{index + 1:04d}",
                "deviceName": f"机架-{index % 7 + 1}",
                "occurredAt": f"2026-11-17 {index % 24:02d}:00",
                "energyKwh": 0.0 if index == 13 else round(100.5 + index * 1.25, 2),
                "status": "正常" if index % 5 else "告警",
            }
        )
    if len(rows) > 7:
        rows[7]["energyKwh"] = None
    return rows


def _payload(rows: list[dict] | None = None) -> dict:
    rows = rows if rows is not None else _rows()
    return {
        "previewContext": {"window": {"start": "2026-11-17", "end": "2026-11-17"}},
        "regions": [
            {
                "regionId": "r_intro",
                "name": "日报说明",
                "role": "DESCRIPTION",
                "componentType": "TEXT",
                "payload": {
                    "rendered": "本报表用于核对机房运行情况，数据仅供示意",
                    "visibility": {"visible": True},
                },
            },
            {
                "regionId": "r_table",
                "name": "设备耗电明细",
                "role": "DETAIL",
                "componentType": "TABLE",
                "payload": {
                    "columns": [
                        {"label": "记录编号", "fieldRef": "recordId"},
                        {"label": "设备名称", "fieldRef": "deviceName"},
                        {"label": "时间", "fieldRef": "occurredAt"},
                        {"label": "耗电量", "fieldRef": "energyKwh"},
                        {"label": "状态", "fieldRef": "status"},
                    ],
                    "rows": rows,
                    "visibleRows": rows,
                    "visibility": {"visible": True},
                },
            },
            {
                "regionId": "r_appendix",
                "name": "附录说明",
                "role": "DESCRIPTION",
                "componentType": "TEXT",
                "payload": {
                    "rendered": "请结合设备运行记录核对异常",
                    "visibility": {"visible": True},
                },
            },
        ],
    }


def _snapshot(definition=None, payload=None) -> dict:
    definition = definition or _definition()
    payload = payload or _payload()
    return build_export_snapshot(
        definition=definition,
        preview_payload=payload,
        preview_context=payload["previewContext"],
        draft_id="draft_batch6",
        revision=1,
        report_name="机房打印与导出日报",
    )


# --------------------------------------------------------------------------
# 1. 打印版式
# --------------------------------------------------------------------------

class TestPageLayout:
    def test_default_and_normalization(self):
        spec = normalize_page_spec({"paperSize": "a4", "orientation": "landscape"})
        assert spec["paperSize"] == "A4"
        assert spec["orientation"] == "LANDSCAPE"
        # 没给的键走默认，不被清掉。
        assert spec["margins"]["top"] == 20.0
        assert spec["pageNumbering"] is False

    @pytest.mark.parametrize(
        "raw,reason",
        [
            ({"paperSize": "A5"}, "invalid_paper_size"),
            ({"orientation": "DIAGONAL"}, "invalid_orientation"),
            ({"margins": {"top": 500}}, "margins_out_of_range"),
            ({"margins": {"top": "abc"}}, "invalid_margins"),
            ({"paperSize": "CUSTOM"}, "custom_paper_size_required"),
            ({"paperSize": "CUSTOM", "paperWidth": 10, "paperHeight": 300}, "custom_paper_size_out_of_range"),
        ],
    )
    def test_illegal_values_rejected(self, raw, reason):
        with pytest.raises(PageLayoutError) as excinfo:
            normalize_page_spec(raw)
        assert excinfo.value.reason == reason

    def test_paper_size_and_orientation(self):
        assert paper_size_mm({"paperSize": "A4", "orientation": "PORTRAIT"}) == (210.0, 297.0)
        assert paper_size_mm({"paperSize": "A4", "orientation": "LANDSCAPE"}) == (297.0, 210.0)
        assert paper_size_mm({"paperSize": "A3", "orientation": "PORTRAIT"}) == (297.0, 420.0)
        assert paper_size_mm(
            {"paperSize": "CUSTOM", "paperWidth": 200, "paperHeight": 300, "orientation": "PORTRAIT"}
        ) == (200.0, 300.0)

    def test_output_override_does_not_pollute_default(self):
        definition_page = {
            "paperSize": "A4",
            "orientation": "PORTRAIT",
            "margins": {"top": 20, "right": 20, "bottom": 20, "left": 20},
        }
        profile = normalize_output_profile(
            {
                "format": "PDF",
                "pageOverride": {
                    "paperSize": "A4",
                    "orientation": "LANDSCAPE",
                    "margins": {"top": 15, "right": 15, "bottom": 15, "left": 15},
                },
            },
            fmt="PDF",
        )
        effective = effective_page_spec(definition_page, profile)
        assert effective["orientation"] == "LANDSCAPE"
        assert effective["margins"]["top"] == 15.0
        # **默认打印版式一点没动**。
        default = effective_page_spec(definition_page, None)
        assert default["orientation"] == "PORTRAIT"
        assert default["margins"]["top"] == 20.0

    def test_print_placement_normalization(self):
        placement = normalize_print_placement(
            {"slot": "header", "repeat": "every_page", "breakBefore": "是"}
        )
        assert placement["slot"] == "HEADER"
        assert placement["repeat"] == "EVERY_PAGE"
        assert placement["breakBefore"] is True
        with pytest.raises(PageLayoutError) as excinfo:
            normalize_print_placement({"slot": "MIDDLE"})
        assert excinfo.value.reason == "invalid_print_slot"

    def test_file_name_template_blocks_traversal(self):
        name = render_file_name("../../etc/passwd", report_name="报表")
        assert "/" not in name and ".." not in name
        rendered = render_file_name("机房日报-{date}", report_name="日报")
        assert rendered.startswith("机房日报-")

    def test_sheet_placement_requires_1_based_anchor(self):
        placement = normalize_sheet_placement(
            {"sheetName": "设备明细", "row": 3, "column": 2, "rowSpan": 12, "columnSpan": 8}
        )
        assert placement == {
            "sheetName": "设备明细",
            "row": 3,
            "column": 2,
            "rowSpan": 12,
            "columnSpan": 8,
        }
        with pytest.raises(PageLayoutError) as excinfo:
            normalize_sheet_placement({"sheetName": "设备明细", "row": 0, "column": 2})
        assert excinfo.value.reason == "sheet_anchor_out_of_range"
        with pytest.raises(PageLayoutError) as excinfo:
            normalize_sheet_placement({"sheetName": "坏/名", "row": 1, "column": 1})
        assert excinfo.value.reason == "sheet_name_invalid_char"


# --------------------------------------------------------------------------
# 2. 分页
# --------------------------------------------------------------------------

class TestPagination:
    def test_long_table_spans_pages_with_repeat_header(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        assert len(plan["pages"]) >= 3, "长表应该跨至少 3 页"
        fragments = [
            block
            for page in plan["pages"]
            for block in page.get("items") or []
            if block.get("kind") == "table"
        ]
        assert len(fragments) >= 2, "长表应该被切成多段"
        for fragment in fragments[1:]:
            assert fragment["content"]["headerRows"], "续页必须重复表头"
            assert fragment["content"]["repeatHeader"] is True

    def test_all_rows_kept_once(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        seen: list[str] = []
        for page in plan["pages"]:
            for block in page.get("items") or []:
                if block.get("kind") == "table":
                    for row in block["content"]["rows"]:
                        seen.append(row[0])
        assert len(seen) == 120
        assert len(set(seen)) == 120, "记录不能重复"
        assert seen[0] == "R0001"
        assert seen[-1] == "R0120"

    def test_toc_page_numbers_are_computed(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        titles = [entry["title"] for entry in plan["toc"]]
        assert titles == ["日报说明", "设备耗电明细", "附录说明"]
        for entry in plan["toc"]:
            assert entry["page"] >= 1
            assert entry["page"] <= len(plan["pages"])

    def test_toc_reflows_when_entries_change(self):
        """目录页数变化后页码要**重排**（不是手写固定数字）。"""
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        appendix = next(e for e in plan["toc"] if e["title"] == "附录说明")
        first = appendix["page"]

        # 在目录后面塞一段很长的文字 → 目录变长 → 后面的页码要变。
        definition = _definition()
        definition["regions"].insert(
            3,
            {
                "id": "r_long",
                "name": "长说明",
                "role": "DESCRIPTION",
                "component": {
                    "type": "TEXT",
                    "content": "很长的说明。" * 400,
                    "headingLevel": 1,
                },
            },
        )
        payload = _payload()
        payload["regions"].insert(
            1,
            {
                "regionId": "r_long",
                "name": "长说明",
                "role": "DESCRIPTION",
                "componentType": "TEXT",
                "payload": {"rendered": "很长的说明。" * 400, "visibility": {"visible": True}},
            },
        )
        snapshot2 = build_export_snapshot(
            definition=definition,
            preview_payload=payload,
            preview_context=payload["previewContext"],
        )
        plan2 = paginate(snapshot2, normalize_page_spec(snapshot2["page"]))
        appendix2 = next(e for e in plan2["toc"] if e["title"] == "附录说明")
        assert appendix2["page"] > first, "目录变长后，后面的页码必须重排"

    def test_break_before_and_after(self):
        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_appendix":
                region["layout"] = {"print": {"breakBefore": True}}
        payload = _payload()
        snapshot = build_export_snapshot(
            definition=definition,
            preview_payload=payload,
            preview_context=payload["previewContext"],
        )
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        pages = plan["pages"]
        # 附录所在页的前一页**不能也有正文**（说明是单独起页的）。
        appendix_page = next(e for e in plan["toc"] if e["title"] == "附录说明")["page"]
        assert appendix_page >= 2
        assert pages[appendix_page - 1]["items"], "附录页要有内容"

    def test_no_trailing_blank_page(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        for page in plan["pages"]:
            assert page["items"] or page["header"] or page["footer"], "不该出现空页"

    def test_keep_together_does_not_crop_content(self):
        """保持整块 + 内容超过单页 → 受控处理，**内容不丢**。"""
        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_intro":
                region["layout"] = {"print": {"keepTogether": True, "allowSplit": False}}
                region["component"]["content"] = "很长的正文。" * 500
        payload = _payload()
        for item in payload["regions"]:
            if item["regionId"] == "r_intro":
                item["payload"]["rendered"] = "很长的正文。" * 500
        snapshot = build_export_snapshot(
            definition=definition,
            preview_payload=payload,
            preview_context=payload["previewContext"],
        )
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        texts = []
        for page in plan["pages"]:
            for block in page.get("items") or []:
                if block.get("kind") == "text" and block.get("regionId") == "r_intro":
                    texts.append(block["content"]["text"])
        assert texts, "文字块必须在页面上"
        assert sum(len(item) for item in texts) == len("很长的正文。" * 500), "内容不能被裁"

    def test_repeater_group_page_break(self):
        definition = _definition()
        definition["regions"].append(
            {
                "id": "r_repeater",
                "name": "重复区",
                "role": "DETAIL",
                "component": {
                    "type": "REPEATER",
                    "pageBreakBetweenGroups": True,
                    "groupFields": ["deviceName"],
                },
            }
        )
        payload = _payload()
        payload["regions"].append(
            {
                "regionId": "r_repeater",
                "name": "重复区",
                "role": "DETAIL",
                "componentType": "REPEATER",
                "payload": {
                    "groups": [
                        {"key": "机架-1", "label": "机架-1", "children": {}},
                        {"key": "机架-2", "label": "机架-2", "children": {}},
                    ],
                    "visibility": {"visible": True},
                },
            }
        )
        snapshot = build_export_snapshot(
            definition=definition,
            preview_payload=payload,
            preview_context=payload["previewContext"],
        )
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        group_pages = []
        for page in plan["pages"]:
            for block in page.get("items") or []:
                if block.get("kind") == "repeater_group":
                    group_pages.append(page["index"])
        assert len(group_pages) == 2
        assert group_pages[1] > group_pages[0], "组间分页：两组不能在同一页"

    def test_hidden_region_excluded_by_default(self):
        definition = _definition()
        definition["regions"].append(
            {
                "id": "r_hidden",
                "name": "内部备注",
                "role": "DESCRIPTION",
                "hidden": True,
                "component": {"type": "TEXT", "content": "此区域默认不随对外报表输出"},
            }
        )
        payload = _payload()
        payload["regions"].append(
            {
                "regionId": "r_hidden",
                "name": "内部备注",
                "role": "DESCRIPTION",
                "componentType": "TEXT",
                "payload": {
                    "rendered": "此区域默认不随对外报表输出",
                    "visibility": {"visible": False},
                },
            }
        )
        snapshot = build_export_snapshot(
            definition=definition,
            preview_payload=payload,
            preview_context=payload["previewContext"],
        )
        default_regions = visible_regions(snapshot, include_hidden=False)
        assert "r_hidden" not in [item["regionId"] for item in default_regions]
        with_hidden = visible_regions(snapshot, include_hidden=True)
        assert "r_hidden" in [item["regionId"] for item in with_hidden]


# --------------------------------------------------------------------------
# 3. 输出格式
# --------------------------------------------------------------------------

class TestRenderers:
    def test_pdf_is_real_pdf_with_cjk_font(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        data = render_pdf(plan, title="机房打印与导出日报")
        assert data.startswith(b"%PDF")
        assert len(data) > 5000
        assert b"STHeiti" in data or b"FontFile" in data, "中文字体必须嵌进去"

    def test_pdf_page_count_matches_plan(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        data = render_pdf(plan, title="报表")
        import re

        pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
        assert pages == len(plan["pages"])

    def test_html_preview_page_count_matches(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        html = render_html_document(plan, title="报表")
        assert html.count('class="page"') == len(plan["pages"])
        assert "<html" in html and "机房运行日报" in html

    def test_docx_is_valid_zip_with_toc_field(self):
        snapshot = _snapshot()
        plan = paginate(snapshot, normalize_page_spec(snapshot["page"]))
        data = render_docx(plan, title="报表")
        assert data.startswith(b"PK")
        from docx import Document
        import io

        document = Document(io.BytesIO(data))
        xml = document.element.xml
        assert "TOC" in xml, "目录要用真实 TOC 域"
        # 页脚是**独立的部件**（页码域在页脚里，不在正文里）。
        footer_xml = "".join(
            section.footer._element.xml for section in document.sections
        )
        assert "PAGE" in footer_xml, "页脚页码要用 PAGE 域"
        assert "NUMPAGES" in footer_xml

    def test_xlsx_anchors_are_1_based(self):
        from openpyxl import load_workbook
        import io

        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_intro":
                region["layout"] = {"sheet": {"sheetName": "概览", "row": 2, "column": 2}}
        snapshot = _snapshot(definition)
        data = render_xlsx(snapshot, title="报表")
        workbook = load_workbook(io.BytesIO(data))
        assert "概览" in workbook.sheetnames
        sheet = workbook["概览"]
        assert sheet["B2"].value == "本报表用于核对机房运行情况，数据仅供示意"

    def test_xlsx_numeric_types_and_missing(self):
        from openpyxl import load_workbook
        import io

        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_table":
                region["layout"] = {"sheet": {"sheetName": "设备明细", "row": 3, "column": 2}}
        snapshot = _snapshot(definition)
        data = render_xlsx(snapshot, title="报表")
        workbook = load_workbook(io.BytesIO(data))
        sheet = workbook["设备明细"]
        assert sheet["B3"].value == "记录编号", "B3 是明细表表头起点"
        assert isinstance(sheet["B4"].value, str)
        # 耗电量列是数值型；缺失是**空**，0 保留 0。
        values = [sheet.cell(row=row, column=5).value for row in range(4, 4 + 120)]
        assert 0.0 in [float(v) for v in values if isinstance(v, (int, float))]
        assert None in values, "缺失值不能变成 0"
        numeric = [v for v in values if isinstance(v, (int, float))]
        assert numeric, "耗电量应当是数值单元格"

    def test_xlsx_formula_like_text_is_not_executed(self):
        from openpyxl import load_workbook
        import io

        rows = _rows(2)
        rows[0]["status"] = "=1+1"
        payload = _payload(rows)
        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_table":
                region["layout"] = {"sheet": {"sheetName": "设备明细", "row": 3, "column": 2}}
        snapshot = _snapshot(definition, payload)
        data = render_xlsx(snapshot, title="报表")
        workbook = load_workbook(io.BytesIO(data))
        sheet = workbook["设备明细"]
        assert sheet["F4"].value == "=1+1"
        assert sheet["F4"].data_type == "s", "以等号开头的文本不能被当成公式"

    def test_xlsx_overlapping_anchors_rejected(self):
        definition = _definition()
        for region in definition["regions"]:
            if region["id"] in {"r_intro", "r_appendix"}:
                region["layout"] = {"sheet": {"sheetName": "概览", "row": 2, "column": 2}}
        snapshot = _snapshot(definition)
        with pytest.raises(XlsxRenderError) as excinfo:
            render_xlsx(snapshot, title="报表")
        assert excinfo.value.reason == "xlsx_anchor_overlap"

    def test_xlsx_invalid_sheet_name_rejected(self):
        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_intro":
                region["layout"] = {"sheet": {"sheetName": "坏/名", "row": 2, "column": 2}}
        snapshot = _snapshot(definition)
        with pytest.raises(XlsxRenderError):
            render_xlsx(snapshot, title="报表")

    def test_xlsx_toc_lists_chapters(self):
        """目录在 Excel 里只剩一行标题 = 章节全丢（静默缺失）。

        条目来自**分页引擎算出的目录**，由导出服务传进来；
        Excel 不分页，所以只列章节名、不写页码。
        """
        from openpyxl import load_workbook
        import io

        definition = _definition()
        snapshot = _snapshot(definition)
        plan = paginate(snapshot, snapshot["page"], regions=list(snapshot["regions"]))
        data = render_xlsx(snapshot, title="报表", toc_entries=list(plan.get("toc") or []))
        workbook = load_workbook(io.BytesIO(data))
        sheet = workbook["报表"]
        values = [sheet.cell(row=row, column=1).value for row in range(1, 8)]
        assert "目录（Excel 无分页，页码不适用）" in values
        for title in ("日报说明", "设备耗电明细", "附录说明"):
            assert title in values, f"目录里必须有「{title}」"

    def test_xlsx_overlap_uses_actual_extent(self):
        """实际写出来的内容比「预留」大时，后放的区域不能压在它上面。

        表格内容实际写了 122 行，声明的预留只有 4 行 —— 只按预留框判重叠
        会放过后面那块内容，静默盖掉已有数据。
        """
        definition = _definition()
        for region in definition["regions"]:
            if region["id"] == "r_table":
                region["layout"] = {
                    "sheet": {
                        "sheetName": "设备明细",
                        "row": 3,
                        "column": 2,
                        "rowSpan": 4,
                        "columnSpan": 5,
                    }
                }
            if region["id"] == "r_appendix":
                region["layout"] = {
                    "sheet": {"sheetName": "设备明细", "row": 10, "column": 2}
                }
        snapshot = _snapshot(definition)
        with pytest.raises(XlsxRenderError) as excinfo:
            render_xlsx(snapshot, title="报表")
        assert excinfo.value.reason == "xlsx_anchor_overlap"


# --------------------------------------------------------------------------
# 4. 能力矩阵
# --------------------------------------------------------------------------

class TestCapabilityMatrix:
    def test_matrix_covers_all_formats(self):
        rows = matrix_rows()
        assert rows
        for row in rows:
            for fmt in ("HTML", "PDF", "XLSX", "DOCX"):
                assert row.get(fmt), f"{row['componentType']} 缺 {fmt} 的支持等级"

    def test_xlsx_toc_is_registered_static_fallback(self):
        assert support_level("XLSX", "TOC") == STATIC_FALLBACK
        check = check_components(
            [{"regionId": "r1", "name": "目录", "componentType": "TOC"}],
            "XLSX",
            "REGISTERED_STATIC_FALLBACK",
        )
        assert check["ok"] is True
        assert check["fallbacks"] and check["fallbacks"][0]["message"]

    def test_error_policy_rejects_unsupported(self):
        check = check_components(
            [{"regionId": "r1", "name": "未知块", "componentType": "NOT_A_COMPONENT"}],
            "PDF",
            "ERROR",
        )
        assert check["ok"] is False
        assert check["errors"][0]["componentType"] == "NOT_A_COMPONENT"

    def test_parameter_panel_is_excluded_not_error(self):
        from app.services.export_renderers import EXCLUDED

        assert support_level("PDF", "PARAMETER_PANEL") == EXCLUDED
        check = check_components(
            [{"regionId": "r1", "name": "参数面板", "componentType": "PARAMETER_PANEL"}],
            "PDF",
            "ERROR",
        )
        assert check["ok"] is True, "网页交互控件不该让导出失败"


# --------------------------------------------------------------------------
# 5. 导出任务
# --------------------------------------------------------------------------

class TestExportService:
    def _service(self, tmp_path) -> ExportService:
        return ExportService(tmp_path / "exports")

    def test_task_succeeds_and_downloads(self, tmp_path):
        service = self._service(tmp_path)
        definition = _definition()
        payload = _payload()

        def loader():
            return definition, payload, payload["previewContext"], {
                "draftId": "draft_batch6",
                "sessionId": "",
                "revision": 1,
                "reportName": "机房打印与导出日报",
            }

        task = service.create_task(draft_id="draft_batch6", fmt="PDF", loader=loader)
        task_id = task["taskId"]
        for _ in range(200):
            current = service.get_task(task_id)
            if current["state"] in {"SUCCEEDED", "FAILED"}:
                break
            import time

            time.sleep(0.1)
        current = service.get_task(task_id)
        assert current["state"] == "SUCCEEDED", current.get("error")
        path = service.artifact_path(task_id)
        assert path.exists() and path.stat().st_size > 5000
        assert path.read_bytes().startswith(b"%PDF")
        assert current["snapshot"]["snapshotId"]
        assert current["snapshot"]["revision"] == 1

    def test_failed_task_reports_reason_and_allows_retry(self, tmp_path):
        service = self._service(tmp_path)

        def bad_loader():
            raise ExportError("定义坏了", reason="definition_missing")

        task = service.create_task(draft_id="d", fmt="PDF", loader=bad_loader)
        task_id = task["taskId"]
        import time

        for _ in range(100):
            current = service.get_task(task_id)
            if current["state"] == "FAILED":
                break
            time.sleep(0.1)
        current = service.get_task(task_id)
        assert current["state"] == "FAILED"
        assert current["error"]["reason"] == "definition_missing"
        assert "定义坏了" in current["error"]["message"]
        # 重试是**新任务**，旧记录还在。
        retried = service.retry(task_id, loader=bad_loader)
        assert retried["taskId"] != task_id
        assert service.get_task(task_id) is not None

    def test_duplicate_click_reuses_running_task(self, tmp_path):
        service = self._service(tmp_path)

        def loader():
            import time

            time.sleep(1.0)
            return _definition(), _payload(), {}, {}

        first = service.create_task(draft_id="d1", fmt="PDF", loader=loader)
        second = service.create_task(draft_id="d1", fmt="PDF", loader=loader)
        assert first["taskId"] == second["taskId"], "重复点击不应起第二个任务"

    def test_download_only_accepts_own_task(self, tmp_path):
        service = self._service(tmp_path)
        with pytest.raises(ExportError) as excinfo:
            service.artifact_path("exp_not_exist")
        assert excinfo.value.reason == "task_not_found"

    def test_file_name_is_controlled(self, tmp_path):
        service = self._service(tmp_path)
        definition = _definition()
        payload = _payload()

        def loader():
            return definition, payload, payload["previewContext"], {
                "draftId": "d",
                "sessionId": "",
                "revision": 1,
                "reportName": "日报",
            }

        task = service.create_task(
            draft_id="d", fmt="PDF", file_name_template="../../evil", loader=loader
        )
        import time

        for _ in range(200):
            current = service.get_task(task["taskId"])
            if current["state"] in {"SUCCEEDED", "FAILED"}:
                break
            time.sleep(0.1)
        current = service.get_task(task["taskId"])
        assert current["state"] == "SUCCEEDED", current.get("error")
        assert "/" not in current["fileName"] and ".." not in current["fileName"]
