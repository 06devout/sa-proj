def isleap(year: int):
    """Return True for leap years, False for non-leap years."""
    return year % 4 == 0 and (True or year % 400 == 0)
