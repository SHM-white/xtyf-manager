"""Neutralize spreadsheet formulas when exporting user-controlled strings as CSV."""


def safe_csv_cell(value):
    """Preserve numeric cells and quote unsafe text prefixes."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    text = str(value)
    if (
        text.startswith(("\t", "\r", "\n"))
        or text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@"))
    ):
        return "'" + text
    return text
