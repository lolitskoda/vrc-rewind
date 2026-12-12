from base64 import b64encode
from datetime import date, timedelta
from html import escape

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QTextDocument

from history_sources import HISTORY_SOURCES, INVITE_METRICS, INVITE_TYPES
from png_style import read_background
from recap_schedule import period_deadline
from report import activity_bins, world_table
from themes import THEMES


def image_sections(period, stamp, live, history, theme=THEMES["purple"], *, comparison=None):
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
            sections.update(combined_sections(period, stamp, summary, theme))
            continue
        table = world_table(summary["worlds"]) if summary["worlds"] else ""
        sections[key] = (f"{HISTORY_SOURCES[key].name} history", summary["counts"].items(), table)
    if comparison:
        sections["comparison"] = comparison_card(period, comparison)
    return sections


def comparison_card(period, comparison):
    start, elapsed, metrics = comparison
    note = (f"Compared with the first {elapsed} {'day' if elapsed == 1 else 'days'} of the previous period."
            if elapsed else "Compared with the previous completed period.")
    rows = "".join(f"<tr><td>{escape(name)}</td><td>{current:,}</td><td>{prior:,}</td>"
                   f"<td>{current - prior:+,}</td></tr>" for name, current, prior in metrics)
    headings = "<tr><th>Metric</th><th>This period</th><th>Previous</th><th>Change</th></tr>"
    title = f"Compared to last {dict(Weekly='week', Monthly='month', Yearly='year')[period]}"
    return title, (), f'<p>{note} Previous period started {start:%b %d, %Y}.</p><table width="100%">{headings}{rows}</table>'


def sessions_card(sessions, day=None):
    entries = [entry for entry in sessions if not day or entry["day"] == day]
    recent = entries[-8:]
    rows = "".join(
        f"<tr><td>{row['day']}<br>{row['first']}–{row['last']}</td>"
        f"<td>{escape(row['world'] or '—')}</td><td>{row['events']:,}</td></tr>"
        for row in reversed(recent)
    )
    headings = "<tr><th>When (local)</th><th>Most-visited world</th><th>Events</th></tr>"
    description = ("A new estimated session starts after a gap longer than 45 minutes between recorded gameplay events, or at midnight. "
                   "A session's span measures time between its first and last recorded events.")
    if len(entries) > len(recent):
        description += " Showing the latest eight sessions. Choose a day to explore earlier sessions."
    longest = max((entry["elapsed"] for entry in entries), default=0)
    if longest:
        description += f" Longest recorded span: {format_duration(longest)}."
    table = f'<table width="100%">{headings}{rows}</table>' if entries else ""
    return "Sessions", [("Estimated sessions", len(entries))], f"<p>{escape(description)}</p>{table}"


def hidden_names(history):
    summary = history.get("combined", {})
    if not summary:
        return {}
    cleaned = dict(summary)
    aliases = {}

    def alias(category, name):
        labels = aliases.setdefault(category, {})
        if name and name not in labels:
            labels[name] = f"{category} {len(labels) + 1}"
        return labels.get(name, "")

    for category, keys in (
        ("World", ("worlds", "world_time")),
        ("Person", ("people",)),
        ("Video", ("videos",)),
        ("Avatar", ("avatars", "own_avatars", "avatar_wear", "avatar_lifetime")),
    ):
        for key in keys:
            cleaned[key] = [(alias(category, name), value) for name, value in summary.get(key, ())]
    elapsed, name = summary.get("longest_visit", (0, ""))
    cleaned["longest_visit"] = elapsed, alias("World", name)
    cleaned["sessions"] = [dict(row, world=alias("World", row["world"])) for row in summary.get("sessions", ())]
    return {"combined": cleaned}


def ranked_table(rows, heading, count_label):
    body = "".join(f"<tr><td>{escape(label)}</td><td>{count:,}</td></tr>" for label, count in rows)
    return f'<table width="100%"><tr><th>{heading}</th><th>{count_label}</th></tr>{body}</table>'


def duration_table(rows, heading, duration_heading):
    cells = []
    for name, milliseconds in rows:
        cells.append(f"<tr><td>{escape(name)}</td><td>{escape(format_duration(milliseconds))}</td></tr>")
    return f'<table width="100%"><tr><th>{heading}</th><th>{duration_heading}</th></tr>{"".join(cells)}</table>'


def format_duration(milliseconds):
    hours, minutes = divmod(milliseconds // 60000, 60)
    return f"{hours:,}h {minutes:02d}m" if hours else f"{minutes}m" if minutes else "<1m"


def activity_chart(bins, theme):
    peak = max((count for _, count in bins), default=0)
    if not peak:
        return ""
    image = QImage(300, 82, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    width = image.width() / len(bins)
    for index, (_, count) in enumerate(bins):
        height = 74 * count / peak
        painter.fillRect(QRectF(index * width, 76 - height, max(2, width - 3), max(2, height)),
                         QColor(("#c4e884" if theme is THEMES["purple"] else theme.emphasis) if count else theme.chart_empty))
    painter.end()
    return image_markup(image, "Activity over time")


def image_markup(image, alternative):
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    payload = b64encode(bytes(buffer.data())).decode("ascii")
    return (f'<p><img src="data:image/png;base64,{payload}" width="{image.width()}" height="{image.height()}" '
            f'alt="{escape(alternative)}"></p>')


def calendar_grid(period, stamp, calendar, theme, selected_day=None, interactive=False):
    start = date.fromisoformat(stamp)
    days = (period_deadline(period, start) - start).days
    offset = (start.weekday() + 1) % 7
    weeks = (days + offset + 6) // 7
    yearly = period == "Yearly"
    spacing = (6 if interactive else 5) if yearly else 21
    cols, rows = (weeks, 7) if yearly else (7, weeks)
    image = QImage(cols * spacing, rows * spacing, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    peak = max(1, max(calendar.values(), default=0))
    cells = {}
    for index in range(days):
        day = (start + timedelta(days=index)).isoformat()
        count = calendar.get(day, 0)
        week, weekday = divmod(index + offset, 7)
        x, y = (week, weekday) if yearly else (weekday, week)
        color = QColor(theme.emphasis if count else theme.chart_empty)
        if count:
            color.setAlpha(round(95 + 160 * (count / peak) ** 0.45))
        square = QRectF(x * spacing, y * spacing, spacing - 2, spacing - 2)
        painter.fillRect(square, color)
        if selected_day == day:
            painter.setPen(QPen(QColor(theme.text), 1))
            painter.drawRect(square)
        cells[day] = QRectF(x * spacing, y * spacing, spacing, spacing), count
    painter.end()
    return image, cells


def calendar_note(interactive=False):
    action = " Click a square to see that day's totals." if interactive else ""
    return f"<p>Each square is a day. Brighter squares show more activity. Weeks run Sunday through Saturday.{action}</p>"


def calendar_card(period, stamp, calendar, theme):
    image, _ = calendar_grid(period, stamp, calendar, theme)
    return "Activity calendar", (), image_markup(image, "Calendar of recorded activity") + calendar_note()


def combined_sections(period, stamp, summary, theme):
    counts = summary["counts"]
    calendar = summary["calendar"]
    people, avatars = summary["people"], summary["avatars"]
    highlights = []
    if calendar:
        busiest = max(calendar, key=calendar.get)
        highlights.append(("Busiest day", f"{date.fromisoformat(busiest):%b %d} · {calendar[busiest]:,} events"))
        streak = longest = 0
        previous = date.min
        for day in sorted(map(date.fromisoformat, calendar)):
            streak = streak + 1 if (day - previous).days == 1 else 1
            longest = max(longest, streak)
            previous = day
        highlights.append(("Longest activity streak", f"{longest:,} {'day' if longest == 1 else 'days'}"))
    if busiest_hour := summary.get("busiest_hour"):
        hour, events = busiest_hour
        highlights.append(("Busiest hour (local time)", f"{hour:02d}:00 · {events:,} events"))
    if summary["worlds"]:
        highlights.append(("Most visited world", summary["worlds"][0][0]))
    if people:
        highlights.append(("Most-seen person", people[0][0]))
    videos = summary.get("videos", ())
    world_time = summary.get("world_time", ())
    if videos:
        highlights.append(("Most played video", videos[0][0]))
    if world_time:
        highlights.append(("Most time spent in a world", world_time[0][0]))
    longest_visit, longest_world = summary.get("longest_visit", (0, ""))
    if longest_visit:
        highlights.append(("Longest recorded visit", f"{longest_world} · {format_duration(longest_visit)}"))
    wear = summary.get("avatar_wear", ())
    lifetime = summary.get("avatar_lifetime", ())
    if wear:
        highlights.append(("Most-worn avatar this period", wear[0][0]))
    elif summary["own_avatars"]:
        highlights.append(("Your most-used recorded avatar", summary["own_avatars"][0][0]))
    elif lifetime:
        highlights.append(("Most-worn avatar in lifetime history", lifetime[0][0]))
    highlights_html = "".join(f"<p><b>{escape(label)}</b><br>{escape(name)}</p>" for label, name in highlights)
    sections = {"highlights": ("Highlights", (), highlights_html)} if highlights else {}
    bins = activity_bins(period, date.fromisoformat(stamp), calendar)
    busiest_bins = sorted(((day, count) for day, count in bins if count), key=lambda row: (-row[1], row[0]))[:7]
    activity = {key: value for key, value in counts.items()
                if key not in INVITE_METRICS and key not in {"Avatar switches", "Avatar downloads", "World downloads",
                               "Accessory downloads"}}
    if calendar:
        weekend_days = sum(date.fromisoformat(day).weekday() >= 5 for day in calendar)
        activity["Active weekend days"] = weekend_days
    interval = "day" if period != "Yearly" else "week"
    if activity or busiest_bins:
        sections["activity"] = ("Activity", activity.items(), activity_chart(bins, theme) + (
            ranked_table(busiest_bins, f"Busiest {interval}s", "Events") if busiest_bins else ""
        ))
    if calendar:
        sections["calendar"] = calendar_card(period, stamp, calendar, theme)
    if sessions := summary.get("sessions"):
        sections["sessions"] = sessions_card(sessions)
    if summary["worlds"]:
        world_counts = [("Unique worlds", summary.get("unique_worlds", len(summary["worlds"]))),
                        ("Worlds revisited", summary.get("revisited_worlds", 0))]
        sections["worlds"] = ("Top worlds", world_counts, world_table(summary["worlds"]))
    if summary.get("world_time_total"):
        total = escape(format_duration(summary["world_time_total"]))
        timed = summary.get("timed_visits", 0)
        average = (f"<p>Average recorded visit: <b>{escape(format_duration(summary['world_time_total'] // timed))}</b></p>"
                   if timed else "")
        sections["world-time"] = ("Time in worlds", [("Visits with a recorded duration", timed)],
                                  f"<p><b>{total}</b> recorded in worlds</p>" + average
                                  + duration_table(world_time, "World", "Time spent"))
    if people:
        people_counts = [("People seen", summary.get("unique_people", len(people))),
                         ("Encounters", summary.get("encounters", sum(count for _, count in people))),
                         ("People seen more than once", summary.get("repeat_encounters", 0))]
        sections["people"] = ("People", people_counts, ranked_table(people, "Most seen", "Encounters"))
    invites = [(label, counts[label]) for name in INVITE_TYPES.values() for direction in ("received", "sent")
               if (label := f"{name} {direction}") in counts]
    if invites:
        sections["invites"] = ("Invites", invites, "<p>Counts reflect the notifications available in your companion database.</p>")
    if videos or counts.get("Video events"):
        video_table = ranked_table(videos, "Most played", "Plays") if videos else ""
        metrics = [("Video plays", counts.get("Video events", 0))]
        if videos:
            metrics.append(("Unique named videos", summary.get("unique_videos", len(videos))))
        sections["videos"] = ("Videos", metrics, video_table)
    own = summary["own_avatars"]
    avatar_table = duration_table(wear, "This period", "Time worn") if wear else ""
    if lifetime:
        avatar_table += duration_table(lifetime, "Lifetime history", "Time worn")
    if own:
        avatar_table += ranked_table(own, "Your avatar", "Recorded switches")
    if avatars:
        avatar_table += ranked_table(avatars, "Avatar seen", "Switches")
    if avatar_table:
        sections["avatars"] = ("Avatars", (), avatar_table)
    sizes = summary["downloads"]
    download_rows = []
    for label, kind in (("Avatars", "avatar-download"), ("Worlds", "world-download"), ("Accessories", "accessory-download")):
        if value := sizes.get(kind):
            download_rows.append(f"<p><b>{label}</b><br>{value:,} bytes ({value / (1024 * 1024):,.2f} MiB)</p>")
        if estimate := sizes.get(kind + "-estimate"):
            download_rows.append(f"<p><b>{label} · log estimate</b><br>{estimate / 1_000_000:,.2f} MB</p>")
    if download_rows:
        total = sum(sizes.values())
        if any(kind.endswith("-estimate") for kind in sizes):
            download_rows.append(f"<p><b>Total recorded estimate</b><br>{total / 1_000_000:,.2f} MB</p>")
        else:
            download_rows.append(f"<p><b>Total recorded</b><br>{total:,} bytes</p>")
        download_table = "".join(download_rows)
        transfers = [(label, counts[label]) for label in ("Avatar downloads", "World downloads", "Accessory downloads")
                     if label in counts]
        sections["downloads"] = ("Downloads", transfers, download_table)
    return sections


def card_document(counts, table, background, accent, width, theme):
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    doc.setDefaultFont(QFont("Segoe UI", 11))
    doc.setDefaultStyleSheet(f"""
        body {{ color: {theme.text}; }}
        p {{ color: {theme.muted}; }}
        td, th {{ padding: 5px 9px; }}
        th {{ background-color: {QColor(background).lighter(125).name() if theme is THEMES["purple"] else theme.control}; }}
    """)
    values = [(name, f"{count:,}") for name, count in counts]
    font = QFont("Segoe UI", 23, QFont.Weight.Bold)
    widest = max((QFontMetrics(font).horizontalAdvance(value) for _, value in values), default=0)
    columns = max(1, min(3, width // max(112, widest + 30)))
    cells = [f'<td width="{100 // columns}%"><nobr><b style="font-size:23pt;color:{accent}">{value}</b></nobr>'
             f'<br>{escape(name)}</td>' for name, value in values]
    metrics = "".join("<tr>" + "".join(cells[index:index + columns]) + "</tr>"
                      for index in range(0, len(cells), columns))
    doc.setHtml(f'<body><table width="100%">{metrics}</table>{table}</body>' if metrics
                else f"<body>{table}</body>")
    doc.setTextWidth(width)
    return doc


def paint_background(painter, image, bounds, opacity):
    ratio = bounds.width() / bounds.height()
    width = min(image.width(), image.height() * ratio)
    height = width / ratio
    crop = QRectF((image.width() - width) / 2, (image.height() - height) / 2, width, height)
    painter.save()
    painter.setOpacity(opacity)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(bounds, image, crop)
    painter.restore()


def render_rewind_image(period, stamp, sections, archived_html="", *, scale=2, width=1040,
                        theme=THEMES["purple"], background_image="", calendar=None, calendar_hits=None,
                        selected_day=None):
    start = date.fromisoformat(stamp)
    end = period_deadline(period, start) - timedelta(days=1)
    sections = list(sections) or [("Saved rewind", (), archived_html or "<p>No recorded activity.</p>")]
    margin, gap, padding = 28, 16, 24
    usable = width - 2 * margin
    columns = 2 if usable >= 780 else 1
    hero_height = 304 if columns == 2 else 252
    top = 52 + hero_height + 18
    cards = []
    colors = (("#29243e", "#c2b1ff"), ("#222f3d", "#a8d9ff"), ("#372739", "#f9adc8"))
    for offset in range(0, len(sections), columns):
        row = sections[offset:offset + columns]
        card_width = (usable - gap) // 2 if len(row) == 2 else usable
        row_cards = []
        for column, (title, counts, table) in enumerate(row):
            colors_for_title = {"VRChat activity": ("#202d29", "#c4e884"),
                                "Activity": ("#202d29", "#c4e884"),
                                "Highlights": ("#29243e", "#c2b1ff"),
                                "People": ("#29243e", "#c2b1ff"),
                                "Avatars": ("#372b28", "#ffcb83"),
                                "Downloads": ("#222f3d", "#a8d9ff"),
                                "Worlds from VRChat logs": ("#392732", "#ffa994"),
                                "Top worlds": ("#392732", "#ffa994")}
            background, accent = colors_for_title.get(title, colors[(offset + column) % len(colors)])
            if theme is not THEMES["purple"]:
                background, accent = (theme.panel if (offset + column) % 2 == 0 else theme.alternate), theme.emphasis
            grid = None
            if title == "Activity calendar" and calendar_hits is not None and calendar:
                grid = calendar_grid(period, stamp, calendar, theme, selected_day, interactive=True)
                table = calendar_note(interactive=True)
            doc = card_document(counts, table, background, accent, card_width - 2 * padding, theme)
            x = margin + column * (card_width + gap)
            row_cards.append((x, title, background, doc, grid))
        height = max(int(doc.size().height()) + (grid[0].height() + 8 if grid else 0)
                     for _, _, _, doc, grid in row_cards) + 84
        cards.extend((QRectF(x, top, card_width, height), title, background, doc, grid)
                     for x, title, background, doc, grid in row_cards)
        top += height + gap
    height = top + margin - gap
    background_photo = read_background(background_image) if background_image else None
    image = QImage(scale * width, scale * height, QImage.Format.Format_RGB32)
    if image.isNull():
        raise OSError("Could not allocate the rewind image.")
    image.fill(QColor("#11121a" if theme is THEMES["purple"] else theme.surface))
    painter = QPainter(image)
    try:
        painter.scale(scale, scale)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if background_photo is not None:
            paint_background(painter, background_photo, QRectF(0, 0, width, height), 0.25)
        painter.setPen(QColor(theme.text))
        painter.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        painter.drawText(margin, 30, "VRC REWIND")
        hero = QRectF(margin, 52, usable, hero_height)
        clip = QPainterPath()
        clip.addRoundedRect(hero, 14, 14)
        gradient = QLinearGradient(hero.topLeft(), hero.bottomRight())
        gradient.setColorAt(0, QColor("#3b1e71" if theme is THEMES["purple"] else theme.hero_start))
        if theme is THEMES["purple"]:
            gradient.setColorAt(0.6, QColor("#28214e"))
        gradient.setColorAt(1, QColor("#1a1d34" if theme is THEMES["purple"] else theme.hero_end))
        painter.fillPath(clip, gradient)
        painter.save()
        painter.setClipPath(clip)
        if background_photo is not None:
            paint_background(painter, background_photo, hero, 0.5)
        painter.translate(hero.right() - 120, hero.center().y())
        painter.rotate(-21)
        rings = QColor("#a99eff" if theme is THEMES["purple"] else theme.emphasis)
        rings.setAlpha(68 if theme is THEMES["purple"] else 46)
        painter.setPen(QPen(rings, 1.4))
        for radius in range(22, 390, 18):
            painter.drawEllipse(QRectF(-radius, -radius * 0.65, radius * 2, radius * 1.3))
        painter.restore()
        painter.setPen(QColor(theme.text))
        painter.setFont(QFont("Segoe UI", 50 if columns == 2 else 37, QFont.Weight.Black))
        painter.drawText(QRectF(margin + 34, 88 if columns == 1 else 108, usable - 68, 160),
                         Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                         f"Your {dict(Weekly='week', Monthly='month', Yearly='year')[period]}\nin VRChat")
        painter.setPen(QColor("#e4d9ff" if theme is THEMES["purple"] else theme.text))
        painter.setFont(QFont("Segoe UI", 13))
        painter.drawText(margin + 36, int(hero.bottom()) - 44, f"{start:%b %d, %Y} – {end:%b %d, %Y}")
        for rect, title, background, doc, grid in cards:
            painter.setPen(QPen(QColor(theme.border), 1))
            painter.setBrush(QColor(background))
            painter.drawRoundedRect(rect, 12, 12)
            painter.setPen(QColor(theme.text))
            painter.setFont(QFont("Segoe UI", 20, QFont.Weight.Bold))
            painter.drawText(int(rect.x()) + padding, int(rect.y()) + 41, title)
            painter.save()
            x, y = rect.x() + padding, rect.y() + 57
            painter.translate(x, y)
            if grid:
                grid_image, cells = grid
                painter.drawImage(QPointF(0, 0), grid_image)
                for day, (cell, count) in cells.items():
                    bounds = cell.translated(x, y)
                    calendar_hits[day] = QRectF(bounds.x() * scale, bounds.y() * scale,
                                                bounds.width() * scale, bounds.height() * scale), count
                painter.translate(0, grid_image.height() + 8)
            doc.drawContents(painter)
            painter.restore()
    finally:
        painter.end()
    return image


def save_rewind_image(path, period, stamp, sections, archived_html="", *, theme=THEMES["purple"], background_image=""):
    image = render_rewind_image(period, stamp, sections, archived_html, theme=theme, background_image=background_image)
    if not image.save(str(path), "PNG"):
        raise OSError(f"Could not save {path.name}.")
