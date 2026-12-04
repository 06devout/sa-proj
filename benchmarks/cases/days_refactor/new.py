def _days_before_year(year: int):
    prior = year - 1
    leap = prior // 4 - prior // 100 + prior // 400
    return 365 * prior + leap
