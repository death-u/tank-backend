import re
from datetime import timedelta
from io import BytesIO
from xml.sax.saxutils import escape

from django.db.models import Avg, Max, Min
from django.db.models.functions import TruncDay, TruncHour
from django.http import HttpResponse
from django.utils import timezone
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.shared import Inches, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
from rest_framework.decorators import api_view

from .api import (
    KINDS,
    LAGOS,
    STATUSES,
    bad,
    get_window,
    is_staff_role,
    pick_resolution,
    to_int,
)
from .models import AlertEvent, FuelRequest, Reading, Tank

MAX_ROWS = {"xlsx": 200000, "pdf": 5000, "docx": 5000}
TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
TITLES = {
    "readings": "Fuel Readings Report",
    "alerts": "Tank Alerts Report",
    "requests": "Fuel Requests Report",
}
KIND_LABELS = {
    "drop": "Sudden drop",
    "refill": "Refill",
    "offline": "Sensor offline",
    "online": "Back online",
}
TEXT_COLS = ("Tank", "Message", "Reason", "Note")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

COL_WIDTHS_XLSX = {
    "ID": 8,
    "Tank": 16,
    "Time (Lagos)": 19,
    "Litres": 11,
    "% full": 10,
    "Avg": 11,
    "Min": 11,
    "Max": 11,
    "Type": 16,
    "Message": 42,
    "Requested By": 18,
    "Reason": 36,
    "Status": 13,
    "Decided By": 18,
    "Note": 32,
}
COL_WEIGHTS_PDF = {
    "ID": 0.6,
    "Tank": 1.3,
    "Time (Lagos)": 1.5,
    "Litres": 0.9,
    "% full": 0.8,
    "Avg": 0.9,
    "Min": 0.9,
    "Max": 0.9,
    "Type": 1.2,
    "Message": 3.0,
    "Requested By": 1.2,
    "Reason": 2.4,
    "Status": 1.0,
    "Decided By": 1.2,
    "Note": 2.0,
}


def lagos(dt):
    return timezone.localtime(dt, LAGOS).strftime("%Y-%m-%d %H:%M")


def clean_text(v):
    """Strip characters that Office/XML files cannot contain."""
    if not isinstance(v, str):
        return v
    return CONTROL_RE.sub("", v)


def clean_xlsx(v):
    """Strip bad control characters and block spreadsheet formula injection."""
    v = clean_text(v)
    if isinstance(v, str) and (
        v[:1] in ("=", "+", "-", "@", "\t", "\r")
        or v.lstrip()[:1] in ("=", "+", "-", "@")
    ):
        return "'" + v
    return v


def too_many(n):
    return ValueError(
        f"Too many rows ({n}). Choose a coarser resolution or a shorter date range."
    )


def collect(
    kind,
    tanks_qs,
    start,
    end,
    res,
    limit,
    agg_mode="last",
    alert_kind=None,
    req_status=None,
):
    if kind == "readings":
        if res == "raw":
            headers = ["Tank", "Time (Lagos)", "Litres", "% full"]
        else:
            headers = ["Tank", "Time (Lagos)", "Litres", "% full", "Avg", "Min", "Max"]

        rows, total = [], 0
        for t in tanks_qs:
            qs = Reading.objects.filter(
                tank=t, recorded_at__gte=start, recorded_at__lt=end
            )
            if res == "raw":
                total += qs.count()
                if total > limit:
                    raise too_many(total)
                for when, l in qs.order_by("recorded_at", "id").values_list(
                    "recorded_at", "litres"
                ):
                    pct = (
                        round(l / t.capacity_litres * 100, 1)
                        if t.capacity_litres
                        else 0.0
                    )
                    rows.append([t.name, lagos(when), round(l), pct])
            else:
                trunc = TruncHour if res == "hourly" else TruncDay
                agg_rows = list(
                    qs.annotate(b=trunc("recorded_at", tzinfo=LAGOS))
                    .values("b")
                    .annotate(
                        avg_l=Avg("litres"),
                        mn=Min("litres"),
                        mx=Max("litres"),
                        last_ts=Max("recorded_at"),
                    )
                    .order_by("b")
                )
                if len(rows) + len(agg_rows) > limit:
                    raise too_many(len(rows) + len(agg_rows))

                last_by_ts = {}
                if agg_rows:
                    last_ts_list = [x["last_ts"] for x in agg_rows]
                    for ts, val in (
                        Reading.objects.filter(tank=t, recorded_at__in=last_ts_list)
                        .order_by("recorded_at", "id")
                        .values_list("recorded_at", "litres")
                    ):
                        last_by_ts[ts] = val

                for x in agg_rows:
                    avg_val = round(x["avg_l"])
                    last_val = round(last_by_ts.get(x["last_ts"], x["avg_l"]))
                    shown = last_val if agg_mode == "last" else avg_val
                    label = lagos(x["b"]) if res == "hourly" else lagos(x["b"])[:10]
                    pct = (
                        round(shown / t.capacity_litres * 100, 1)
                        if t.capacity_litres
                        else 0.0
                    )
                    rows.append(
                        [
                            t.name,
                            label,
                            shown,
                            pct,
                            avg_val,
                            round(x["mn"]),
                            round(x["mx"]),
                        ]
                    )
        return headers, rows

    if kind == "alerts":
        headers = ["Tank", "Time (Lagos)", "Type", "Litres", "Message"]
        qs = (
            AlertEvent.objects.filter(
                tank__in=tanks_qs, created_at__gte=start, created_at__lt=end
            )
            .select_related("tank")
            .order_by("created_at", "id")
        )
        if alert_kind:
            qs = qs.filter(kind=alert_kind)
        total = qs.count()
        if total > limit:
            raise too_many(total)
        rows = [
            [
                a.tank.name,
                lagos(a.created_at),
                KIND_LABELS.get(a.kind, a.kind),
                "" if a.litres is None else round(a.litres),
                a.message,
            ]
            for a in qs
        ]
        return headers, rows

    if kind == "requests":
        headers = [
            "ID",
            "Tank",
            "Requested By",
            "Litres",
            "Reason",
            "Status",
            "Decided By",
            "Note",
            "Time (Lagos)",
        ]
        qs = (
            FuelRequest.objects.filter(
                tank__in=tanks_qs, created_at__gte=start, created_at__lt=end
            )
            .select_related("tank", "requested_by", "decided_by")
            .order_by("created_at", "id")
        )
        if req_status:
            qs = qs.filter(status=req_status)
        total = qs.count()
        if total > limit:
            raise too_many(total)
        rows = [
            [
                r.id,
                r.tank.name,
                r.requested_by.username,
                round(r.litres),
                r.reason,
                r.status.capitalize(),
                r.decided_by.username if r.decided_by else "",
                r.note,
                lagos(r.created_at),
            ]
            for r in qs
        ]
        return headers, rows

    raise ValueError("type must be readings, alerts or requests")


def build_xlsx(title, meta_lines, headers, rows):
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title=title[:31])
    ws.freeze_panes = f"A{len(meta_lines) + 3}"

    for idx, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = COL_WIDTHS_XLSX.get(h, 16)

    title_cell = WriteOnlyCell(ws, value=clean_xlsx(title))
    title_cell.font = Font(bold=True, size=14, color="1B365D")
    ws.append([title_cell])

    for line in meta_lines:
        sub_cell = WriteOnlyCell(ws, value=clean_xlsx(line))
        sub_cell.font = Font(italic=True, size=10, color="555555")
        ws.append([sub_cell])

    header_fill = PatternFill(
        start_color="1B365D", end_color="1B365D", fill_type="solid"
    )
    header_font = Font(bold=True, color="FFFFFF")
    header_cells = []
    for h in headers:
        c = WriteOnlyCell(ws, value=h)
        c.font = header_font
        c.fill = header_fill
        header_cells.append(c)
    ws.append(header_cells)

    pct_col = headers.index("% full") if "% full" in headers else None
    for row in rows:
        out_cells = []
        for i, v in enumerate(row):
            val = clean_xlsx(v)
            if pct_col is not None and i == pct_col and isinstance(val, (int, float)):
                c = WriteOnlyCell(ws, value=val)
                c.number_format = "0.0"
                out_cells.append(c)
            else:
                out_cells.append(val)
        ws.append(out_cells)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_pdf(title, meta_lines, headers, rows):
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=24,
        rightMargin=24,
        topMargin=28,
        bottomMargin=24,
        title=title,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontSize=16,
        textColor=colors.HexColor("#1B365D"),
        spaceAfter=4,
    )
    sub_style = ParagraphStyle(
        "ReportSub",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#555555"),
        spaceAfter=12,
    )
    cell_style = ParagraphStyle(
        "CellText",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
    )

    subtitle = "<br/>".join(escape(clean_text(line)) for line in meta_lines)
    elements = [
        Paragraph(escape(clean_text(title)), title_style),
        Paragraph(subtitle, sub_style),
    ]

    if not rows:
        elements.append(
            Paragraph("No records found for the selected filters.", styles["Normal"])
        )
    else:
        usable_width = landscape(A4)[0] - 48
        raw_widths = [COL_WEIGHTS_PDF.get(h, 1.0) for h in headers]
        total_weight = sum(raw_widths)
        col_widths = [usable_width * (w / total_weight) for w in raw_widths]

        data = [headers]
        for row in rows:
            formatted = []
            for h, val in zip(headers, row):
                if h == "% full" and isinstance(val, (int, float)):
                    txt = f"{val:.1f}"
                else:
                    txt = "" if val is None else str(clean_text(val))
                if h in TEXT_COLS:
                    formatted.append(Paragraph(escape(txt), cell_style))
                else:
                    formatted.append(txt)
            data.append(formatted)

        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1B365D")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, 0), 8.5),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
                    ("TOPPADDING", (0, 0), (-1, 0), 6),
                    ("FONTSIZE", (0, 1), (-1, -1), 8),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 1), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 1), (-1, -1), 4),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1),
                        (-1, -1),
                        [colors.white, colors.HexColor("#F4F6F9")],
                    ),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                ]
            )
        )
        elements.append(table)

    doc.build(elements)
    return buf.getvalue()


def build_docx(title, meta_lines, headers, rows):
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = Inches(0.5)
    section.right_margin = Inches(0.5)
    section.top_margin = Inches(0.5)
    section.bottom_margin = Inches(0.5)

    heading = doc.add_heading(clean_text(title), level=1)
    for run in heading.runs:
        run.font.color.rgb = RGBColor(0x1B, 0x36, 0x5D)

    sub = doc.add_paragraph(clean_text("\n".join(meta_lines)))
    for run in sub.runs:
        run.font.size = Pt(9)
        run.font.italic = True
        run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)

    if not rows:
        doc.add_paragraph("No records found for the selected filters.")
    else:
        table = doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        hdr_cells = table.rows[0].cells
        for i, h in enumerate(headers):
            hdr_cells[i].text = ""
            run = hdr_cells[i].paragraphs[0].add_run(h)
            run.bold = True
            run.font.size = Pt(8.5)

        for row in rows:
            cells = table.add_row().cells
            for i, (h, val) in enumerate(zip(headers, row)):
                if h == "% full" and isinstance(val, (int, float)):
                    txt = f"{val:.1f}"
                else:
                    txt = "" if val is None else str(clean_text(val))
                cells[i].text = ""
                run = cells[i].paragraphs[0].add_run(txt)
                run.font.size = Pt(8)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@api_view(["GET"])
def export_data(request):
    if not is_staff_role(request.user):
        return bad("forbidden", 403)

    g = request.GET
    kind = g.get("type", "").strip().lower()
    if kind not in TITLES:
        return bad("type must be readings, alerts or requests")

    fmt = g.get("format", "xlsx").strip().lower()
    if fmt not in TYPES:
        return bad("format must be xlsx, pdf or docx")

    try:
        start, end = get_window(request)
        res = pick_resolution(request, start, end) if kind == "readings" else None
        agg_mode = (g.get("agg", "last") or "last").strip().lower()
        if kind == "readings" and agg_mode not in ("last", "avg"):
            raise ValueError("agg must be last or avg")

        tank_param = g.get("tank", "").strip()
        if tank_param and tank_param.lower() != "all":
            tank_id = to_int(g, "tank", 0, 1, 10**9)
            tanks_qs = Tank.objects.filter(id=tank_id)
            if not tanks_qs.exists():
                return bad("tank not found", 404)
        else:
            tanks_qs = Tank.objects.filter(is_active=True).order_by("name")

        alert_kind = g.get("kind", "").strip().lower() or None
        if kind == "alerts" and alert_kind and alert_kind not in KINDS:
            raise ValueError("kind must be one of " + ", ".join(KINDS))

        req_status = g.get("status", "").strip().lower() or None
        if kind == "requests" and req_status and req_status not in STATUSES:
            raise ValueError("status must be one of " + ", ".join(STATUSES))

        headers, rows = collect(
            kind,
            tanks_qs,
            start,
            end,
            res,
            MAX_ROWS[fmt],
            agg_mode=agg_mode,
            alert_kind=alert_kind,
            req_status=req_status,
        )
    except ValueError as e:
        return bad(str(e))

    now = timezone.now()
    display_end = end - timedelta(seconds=1)
    title = TITLES[kind]
    meta_lines = [f"Period: {lagos(start)} to {lagos(display_end)} (Lagos)"]
    details = []
    if res:
        details.append(f"Resolution: {res}")
        if res != "raw":
            mode_label = "closing" if agg_mode == "last" else "average"
            details.append(f"Litres: {mode_label}")
    details.append(f"Generated: {lagos(now)}")
    details.append(f"Rows: {len(rows)}")
    meta_lines.append("  |  ".join(details))

    if fmt == "xlsx":
        content = build_xlsx(title, meta_lines, headers, rows)
    elif fmt == "pdf":
        content = build_pdf(title, meta_lines, headers, rows)
    else:
        content = build_docx(title, meta_lines, headers, rows)

    stamp = timezone.localtime(now, LAGOS).strftime("%Y%m%d-%H%M")
    filename = f"tank-{kind}-{stamp}.{fmt}"
    resp = HttpResponse(content, content_type=TYPES[fmt])
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Access-Control-Expose-Headers"] = "Content-Disposition"
    return resp