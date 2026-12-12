from datetime import date, timedelta


def period_starts(day):
    return {
        "Weekly": (day - timedelta(days=(day.weekday() + 1) % 7)).isoformat(),
        "Monthly": day.replace(day=1).isoformat(),
        "Yearly": day.replace(month=1, day=1).isoformat(),
    }


def period_deadline(period, start):
    if period == "Weekly":
        return start + timedelta(days=7)
    if period == "Monthly":
        return (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return date(start.year, 12, 2)


def recap_periods(day):
    periods = period_starts(day)
    if day >= date(day.year, 12, 2):
        del periods["Yearly"]
    return periods.items()


def previous_period(period, start):
    if period == "Weekly":
        return start - timedelta(days=7)
    if period == "Monthly":
        return (start - timedelta(days=1)).replace(day=1)
    return start.replace(year=start.year - 1)


def comparison_period(period, stamp, history, today):
    start = date.fromisoformat(stamp)
    if start.year <= 1:
        return None
    previous = previous_period(period, start)
    current_data = history.get((period, stamp), {}).get("combined", {}).get("days")
    previous_data = history.get((period, previous.isoformat()), {}).get("combined", {}).get("days")
    if not current_data or not previous_data:
        return None
    partial = start <= today < period_deadline(period, start)
    elapsed = (today - start).days + 1 if partial else None

    def metrics(data, beginning):
        values = [counts for day, counts in data.items()
                  if elapsed is None or (date.fromisoformat(day) - beginning).days < elapsed]
        if not values:
            return {}
        return {
            "Active days": len(values),
            "World visits": sum(row.get("World visits", 0) for row in values),
            "Player events": sum(row.get("Player events", 0) for row in values),
            "Video plays": sum(row.get("Video events", 0) for row in values),
        }

    current, earlier = metrics(current_data, start), metrics(previous_data, previous)
    if not current or not earlier:
        return None
    return previous, elapsed, [(name, value, earlier[name]) for name, value in current.items()
                               if value or earlier[name]]


def scheduled_periods(today, recorded):
    current = period_starts(today)
    recent = {
        ("Weekly", (date.fromisoformat(current["Weekly"]) - timedelta(days=7)).isoformat()),
        ("Monthly", (date.fromisoformat(current["Monthly"]) - timedelta(days=1)).replace(day=1).isoformat()),
        ("Yearly", date(today.year - (today < date(today.year, 12, 2)), 1, 1).isoformat()),
    }
    return recent | {key for key in recorded if period_deadline(key[0], date.fromisoformat(key[1])) <= today}
