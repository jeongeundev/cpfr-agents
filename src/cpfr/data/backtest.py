import pandas as pd

HOLDOUT_WEEKS = 13


def split(pos: pd.DataFrame, holdout_weeks: int = HOLDOUT_WEEKS) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Hide the last weeks so forecasts can be scored against what actually sold."""
    cutoff = sorted(pos.week_end_date.unique())[-holdout_weeks]
    return pos[pos.week_end_date < cutoff], pos[pos.week_end_date >= cutoff]
