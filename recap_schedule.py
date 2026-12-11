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


def scheduled_periods(today, recorded):
    current = period_starts(today)
    recent = {
        ("Weekly", (date.fromisoformat(current["Weekly"]) - timedelta(days=7)).isoformat()),
        ("Monthly", (date.fromisoformat(current["Monthly"]) - timedelta(days=1)).replace(day=1).isoformat()),
        ("Yearly", date(today.year - (today < date(today.year, 12, 2)), 1, 1).isoformat()),
    }
    return recent | {key for key in recorded if period_deadline(key[0], date.fromisoformat(key[1])) <= today}
