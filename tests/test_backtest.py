from cpfr.data import backtest


def test_split_holds_out_last_weeks(transactions):
    history, holdout = backtest.split(transactions, holdout_weeks=4)
    weeks = sorted(transactions.week_end_date.unique())
    assert sorted(holdout.week_end_date.unique()) == weeks[-4:]
    assert history.week_end_date.max() < holdout.week_end_date.min()
    assert len(history) + len(holdout) == len(transactions)
