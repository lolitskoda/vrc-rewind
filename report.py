import csv
from datetime import date, timedelta
from html import escape
from history_sources import HISTORY_SOURCES
from recap_schedule import period_deadline


def save_daily_csv(path, days):
    metrics = sorted({metric for counts in days.values() for metric in counts})
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["Date", "Total events", *metrics])
        for day, counts in sorted(days.items()):
            writer.writerow([day, sum(counts.values()), *(counts.get(metric, 0) for metric in metrics)])


def activity_bins(period, start, calendar):
    step = 7 if period == "Yearly" else 1
    length = (period_deadline(period, start) - start).days
    return [
        ((start + timedelta(days=index)).isoformat(),
         sum(calendar.get((start + timedelta(days=offset)).isoformat(), 0)
             for offset in range(index, min(index + step, length))))
        for index in range(0, length, step)
    ]


def world_table(worlds):
    if not worlds:
        return "<p>No named worlds or visits were recorded in this source.</p>"
    rows = "".join(
        f"<tr><td>{rank}</td><td>{escape(str(world))}</td><td>{visits:,}</td></tr>"
        for rank, (world, visits) in enumerate(worlds, 1)
    )
    return f"<table><thead><tr><th>Rank</th><th>World</th><th>Visits</th></tr></thead><tbody>{rows}</tbody></table>"


def cards(pairs):
    return '<div class="metrics">' + "".join(
        f'<div><strong>{value:,}</strong><span>{escape(label)}</span></div>'
        for label, value in pairs
    ) + "</div>"


def render_report(period, stamp, live, history):
    start = date.fromisoformat(stamp)
    end = period_deadline(period, start) - timedelta(days=1)
    title = f"Your {dict(Weekly='week', Monthly='month', Yearly='year')[period]} in VRChat"
    dates = f"{start:%b %d, %Y} – {end:%b %d, %Y}"
    history_sections = []
    history_links = []
    for key, data in (history or {}).items():
        name = "Combined activity" if key == "combined" else escape(HISTORY_SOURCES[key].name)
        anchor = f"history-{key}"
        worlds = world_table(data["worlds"]) if "World visits" in data["counts"] else ""
        history_sections.append(f'<section class="companion" id="{anchor}"><h2>{name} history</h2>'
                                f'{cards(data["counts"].items())}{worlds}</section>')
        history_links.append(f'<a href="#{anchor}">{name}</a>')
    live_section = ""
    if live is not None:
        visits, world_count, players, active_days, worlds, day_counts = live
        headline = cards(zip(("World visits", "Worlds visited", "Players seen", "Active days"),
                             (visits, world_count, players, active_days)))
        bins = activity_bins(period, start, day_counts)
        peak = max((count for _, count in bins), default=0) or 1
        bars = "".join(
            f'<span style="--level:{count / peak:.4f}" title="{day}: {count:,} events"></span>'
            for day, count in bins
        )
        interval = "week" if period == "Yearly" else "day"
        live_section = f"""
        <section id="activity"><h2>Activity</h2><p>Recorded events by {interval}</p>
        <div class="chart" role="img" aria-label="Recorded events by {interval}">{bars}</div>
        <details><summary>View activity counts</summary><table><thead><tr><th>Date</th><th>Events</th></tr></thead>
        <tbody>{''.join(f'<tr><td>{day}</td><td>{count:,}</td></tr>' for day, count in bins)}</tbody></table></details></section>
        <section id="worlds"><h2>Worlds</h2><p>Top worlds by visits in VRChat logs</p>
        {world_table(worlds)}</section>"""
    elif history_sections:
        headline = "<p>See the companion history below.</p>"
    else:
        headline = "<p>No activity was recorded for this period.</p>"
    nav = []
    if live_section:
        nav += ['<a href="#activity">Activity</a>', '<a href="#worlds">Worlds</a>']
    nav += history_links
    nav.append('<a href="#coverage">Data coverage</a>')
    coverage = (
        "Counts come from local VRChat activity and imported companion events. Matching observations are counted once, and source-only events fill gaps."
        if "combined" in (history or {})
        else "Counts reflect activity available on this PC, including any records synced from other PCs. VRChat logs and companion databases may overlap. Their totals appear separately."
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · {dates}</title><style>{CSS}</style></head>
<body><div class="frame"><div class="masthead"><b>VRC REWIND</b><span>{period} recap</span></div>
<nav aria-label="Report sections">{''.join(nav)}</nav>
<main><header><p>{dates}</p><h1>{title}</h1>{headline}</header>
{live_section}{''.join(history_sections)}
<section id="coverage"><h2>Data coverage</h2>
<p>{coverage}</p>
<p>This file works offline and contains no remote assets.</p></section></main></div></body></html>"""


def save_report(folder, period, stamp, live, history):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{period.lower()}-{stamp}.html"
    if not live and not history and path.is_file():
        return path
    content = render_report(period, stamp, live, history)
    if not path.exists() or path.read_text(encoding="utf-8") != content:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    return path


CSS = """
:root{color-scheme:dark;--ink:#f7f4ff;--dim:#c9c3da;--line:#ffffff2b}
*{box-sizing:border-box}
body{margin:0;background:#11121a;color:var(--ink);font:16px/1.55 system-ui,sans-serif}
.frame{max-width:1180px;margin:auto;padding:0 clamp(16px,4vw,40px) 45px}
.masthead{display:flex;justify-content:space-between;align-items:center;min-height:58px;border-bottom:1px solid var(--line)}
.masthead b{letter-spacing:.1em}.masthead span,nav,p,.metrics span{color:var(--dim)}
nav{display:flex;gap:20px;flex-wrap:wrap;padding:14px 0}
a,summary{color:inherit;text-underline-offset:4px}
main{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:16px}
header,section{position:relative;overflow:hidden;border:1px solid var(--line);border-radius:14px;padding:clamp(18px,4vw,34px)}
header{grid-column:1/-1;background:linear-gradient(112deg,#482577,#282451 63%,#192239);isolation:isolate}
header::before{content:"";position:absolute;inset:-85% -20% -85% 43%;z-index:-1;
background:repeating-radial-gradient(ellipse,#0000 0 19px,#bcb2ff33 20px 21px,#0000 22px 33px);
transform:rotate(-18deg);mask-image:linear-gradient(90deg,transparent,#000)}
h1,h2,p{margin:0 0 12px}
h1{font-size:clamp(45px,8vw,96px);line-height:.94;letter-spacing:-.068em;max-width:10ch;margin:20px 0 27px}
h2{font-size:clamp(23px,3vw,34px);line-height:1.1;letter-spacing:-.04em}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(120px,100%),1fr));gap:16px;border-top:1px solid var(--line);padding-top:14px}
.metrics strong{display:block;font-size:clamp(25px,4vw,43px);line-height:1.15;letter-spacing:-.06em}
.metrics span{display:block;font-size:.86rem;margin-top:4px}
#activity{grid-column:span 7;background:#22312c;--accent:#bfe489}
#worlds{grid-column:span 5;background:#392932}
.companion,#coverage{grid-column:1/-1;background:#28243c}
#coverage{background:#212432}
.chart{display:flex;gap:3px;align-items:end;height:115px;margin:18px 0}
.chart span{flex:1;min-width:0;height:calc(3px + var(--level) * 100px);border-radius:3px 3px 0 0;background:var(--accent)}
table{border-collapse:collapse;width:100%;font-size:.89rem;margin:12px 0 0}
th,td{padding:7px 9px;text-align:left;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
th{background:#ffffff12}
details{border-top:1px solid var(--line);padding-top:10px}
summary{cursor:pointer;font-weight:650}
@media(max-width:750px){#activity,#worlds{grid-column:1/-1}}
"""
