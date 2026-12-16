from api.lib.templating import render, unknown_placeholders


def test_render_and_unknown():
    text = "Invoice {{invoiceNumber}} for {{ clientName }} {{oops}}"
    assert render(text, {"invoiceNumber": "A1", "clientName": None}) == "Invoice A1 for  {{oops}}"
    assert unknown_placeholders(text, "INVOICE") == ["oops"]
