from datetime import date, timedelta
from html import escape

from PySide6.QtGui import QColor, QFont, QImage, QPainter, QTextDocument

from history_sources import HISTORY_SOURCES
from recap_schedule import period_deadline
from report import activity_bins, world_table


def image_sections(period, stamp, live, history):
    sections = {}
    if live is not None:
        visits, worlds, players, days, top_worlds, calendar = live
        totals = (("World visits", visits), ("Worlds visited", worlds), ("Players seen", players),
                  ("Active days", days))
        rows = "".join(f"<tr><td>{day}</td><td>{count:,}</td></tr>"
                       for day, count in activity_bins(period, date.fromisoformat(stamp), calendar) if count)
        events = (f"<table><tr><th>Date</th><th>Events</th></tr>{rows}</table>" if rows else "")
        sections["activity"] = ("VRChat activity", totals, events)
        sections["worlds"] = ("Worlds from VRChat logs", (), world_table(top_worlds))
    for key, summary in (history or {}).items():
        table = world_table(summary["worlds"]) if summary["worlds"] else ""
        sections[key] = (f"{HISTORY_SOURCES[key].name} history", summary["counts"].items(), table)
    return sections


def rewind_markup(period, stamp, sections, archived_html=""):
    start = date.fromisoformat(stamp)
    end = period_deadline(period, start) - timedelta(days=1)
    headline = f"<p>VRC REWIND · {period.upper()}</p><h1>{start:%b %d, %Y} – {end:%b %d, %Y}</h1>"
    body = []
    for title, counts, table in sections:
        metrics = " &nbsp; · &nbsp; ".join(f"<b>{count:,}</b> {escape(name.lower())}" for name, count in counts)
        body.append(f"<h2>{escape(title)}</h2><p>{metrics}</p>{table}")
    content = "".join(body) or archived_html or "<p>No activity was recorded for this period.</p>"
    return f"<body>{headline}{content}</body>"


def save_rewind_image(path, period, stamp, sections, theme, archived_html=""):
    doc = QTextDocument()
    doc.setDocumentMargin(36)
    doc.setDefaultFont(QFont("Segoe UI", 13))
    doc.setDefaultStyleSheet(f"""
        body {{ color: {theme.text}; }}
        p {{ color: {theme.muted}; }}
        h1 {{ font-size: 34pt; color: {theme.text}; }}
        h2 {{ font-size: 22pt; color: {theme.emphasis}; }}
        td, th {{ padding: 6px 14px; background-color: {theme.panel}; }}
        th {{ background-color: {theme.control}; }}
    """)
    doc.setHtml(rewind_markup(period, stamp, sections, archived_html))
    doc.setTextWidth(1000)
    image = QImage(2000, 2 * (int(doc.size().height()) + 1), QImage.Format.Format_RGB32)
    if image.isNull():
        raise OSError("Could not allocate the rewind image.")
    image.fill(QColor(theme.surface))
    painter = QPainter(image)
    try:
        painter.scale(2, 2)
        doc.drawContents(painter)
    finally:
        painter.end()
    if not image.save(str(path), "PNG"):
        raise OSError(f"Could not save {path.name}.")
