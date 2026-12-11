from datetime import date, timedelta
from html import escape

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QTextDocument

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
        if key == "combined":
            rows = "".join(f"<tr><td>{day}</td><td>{count:,}</td></tr>"
                           for day, count in activity_bins(period, date.fromisoformat(stamp), summary["calendar"]) if count)
            events = f"<table><tr><th>Date</th><th>Events</th></tr>{rows}</table>" if rows else ""
            sections["activity"] = ("Activity", summary["counts"].items(), events)
            if summary["worlds"]:
                sections["worlds"] = ("Top worlds", (), world_table(summary["worlds"]))
            continue
        table = world_table(summary["worlds"]) if summary["worlds"] else ""
        sections[key] = (f"{HISTORY_SOURCES[key].name} history", summary["counts"].items(), table)
    return sections


def card_document(counts, table, background, accent, width):
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    doc.setDefaultFont(QFont("Segoe UI", 11))
    doc.setDefaultStyleSheet(f"""
        body {{ color: #f7f4ff; }}
        p {{ color: #ded8eb; }}
        td, th {{ padding: 5px 9px; }}
        th {{ background-color: {QColor(background).lighter(125).name()}; }}
    """)
    metrics = "".join(f'<td><b style="font-size:23pt;color:{accent}">{count:,}</b>'
                      f'<br>{escape(name)}</td>' for name, count in counts)
    doc.setHtml(f'<body><table width="100%"><tr>{metrics}</tr></table>{table}</body>' if metrics
                else f"<body>{table}</body>")
    doc.setTextWidth(width)
    return doc


def render_rewind_image(period, stamp, sections, archived_html="", *, scale=2):
    start = date.fromisoformat(stamp)
    end = period_deadline(period, start) - timedelta(days=1)
    sections = list(sections) or [("Saved rewind", (), archived_html or "<p>No recorded activity.</p>")]
    width, margin, gap, padding = 1040, 28, 16, 24
    usable = width - 2 * margin
    top = 374
    cards = []
    colors = (("#29243e", "#c2b1ff"), ("#222f3d", "#a8d9ff"), ("#372739", "#f9adc8"))
    for offset in range(0, len(sections), 2):
        row = sections[offset:offset + 2]
        card_width = (usable - gap) // 2 if len(row) == 2 else usable
        row_cards = []
        for column, (title, counts, table) in enumerate(row):
            colors_for_title = {"VRChat activity": ("#202d29", "#c4e884"),
                                "Activity": ("#202d29", "#c4e884"),
                                "Worlds from VRChat logs": ("#392732", "#ffa994"),
                                "Top worlds": ("#392732", "#ffa994")}
            background, accent = colors_for_title.get(title, colors[(offset + column) % len(colors)])
            doc = card_document(counts, table, background, accent, card_width - 2 * padding)
            x = margin + column * (card_width + gap)
            row_cards.append((x, title, background, doc))
        height = max(int(doc.size().height()) for _, _, _, doc in row_cards) + 84
        cards.extend((QRectF(x, top, card_width, height), title, background, doc)
                     for x, title, background, doc in row_cards)
        top += height + gap
    image = QImage(scale * width, scale * (top + margin - gap), QImage.Format.Format_RGB32)
    if image.isNull():
        raise OSError("Could not allocate the rewind image.")
    image.fill(QColor("#11121a"))
    painter = QPainter(image)
    try:
        painter.scale(scale, scale)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#f7f4ff"))
        painter.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        painter.drawText(margin, 30, "VRC REWIND")
        hero = QRectF(margin, 52, usable, 304)
        clip = QPainterPath()
        clip.addRoundedRect(hero, 14, 14)
        gradient = QLinearGradient(hero.topLeft(), hero.bottomRight())
        gradient.setColorAt(0, QColor("#3b1e71"))
        gradient.setColorAt(0.6, QColor("#28214e"))
        gradient.setColorAt(1, QColor("#1a1d34"))
        painter.fillPath(clip, gradient)
        painter.save()
        painter.setClipPath(clip)
        painter.translate(hero.right() - 120, hero.center().y())
        painter.rotate(-21)
        painter.setPen(QPen(QColor(169, 158, 255, 68), 1.4))
        for radius in range(22, 390, 18):
            painter.drawEllipse(QRectF(-radius, -radius * 0.65, radius * 2, radius * 1.3))
        painter.restore()
        painter.setPen(QColor("#f7f4ff"))
        painter.setFont(QFont("Segoe UI", 50, QFont.Weight.Black))
        painter.drawText(QRectF(margin + 34, 108, 480, 160),
                         Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                         f"Your {dict(Weekly='week', Monthly='month', Yearly='year')[period]}\nin VRChat")
        painter.setPen(QColor("#e4d9ff"))
        painter.setFont(QFont("Segoe UI", 13))
        painter.drawText(margin + 36, 310, f"{start:%b %d, %Y} – {end:%b %d, %Y}")
        for rect, title, background, doc in cards:
            painter.setPen(QPen(QColor("#444052"), 1))
            painter.setBrush(QColor(background))
            painter.drawRoundedRect(rect, 12, 12)
            painter.setPen(QColor("#f7f4ff"))
            painter.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
            painter.drawText(int(rect.x()) + padding, int(rect.y()) + 41, title)
            painter.save()
            painter.translate(rect.x() + padding, rect.y() + 57)
            doc.drawContents(painter)
            painter.restore()
    finally:
        painter.end()
    return image


def save_rewind_image(path, period, stamp, sections, archived_html=""):
    image = render_rewind_image(period, stamp, sections, archived_html)
    if not image.save(str(path), "PNG"):
        raise OSError(f"Could not save {path.name}.")
