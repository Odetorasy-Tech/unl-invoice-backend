from api.lib.amount_words import spell_currency


def test_matches_frontend_wording():
    assert spell_currency(64774.99, "Dollars", "Cents") == (
        "Amount in Words: Sixty Four Thousand, Seven Hundred and Seventy Four Dollars, Ninety Nine Cents Only."
    )
    assert spell_currency(1000000, "Naira", "Kobo") == "Amount in Words: One Million Naira Only."
    assert spell_currency(0.05, "Dollars", "Cents", prefix=False) == "Zero Dollars, Five Cents Only."
    assert spell_currency(115.5, "Naira", "Kobo", prefix=False) == "One Hundred and Fifteen Naira, Fifty Kobo Only."
