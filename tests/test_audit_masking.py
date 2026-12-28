"""The audit log hides secrets but keeps business codes readable."""
import pathlib
import re

SRC = (pathlib.Path(__file__).resolve().parents[1] / "api" / "lib" / "audit.py").read_text()


def _ns():
    ns = {"re": re}
    exec(re.search(r"^SECRET_KEYS = .*$", SRC, re.M).group(0), ns)
    exec(re.search(r'^AUTH_PATH = .*$', SRC, re.M).group(0), ns)
    exec(SRC[SRC.index("def _clean"):SRC.index("def _model_for")], ns)
    exec(SRC[SRC.index("def _diff"):SRC.index("class AuditLogMiddleware")], ns)
    return ns


def test_masking():
    clean = _ns()["_clean"]
    out = clean({"password": "x", "smtpPassword": "y", "clientCode": "BORR", "code": "BORR", "msClientSecret": "z"})
    assert out == {"password": "***", "smtpPassword": "***", "clientCode": "BORR", "code": "BORR", "msClientSecret": "***"}
    assert clean({"code": "123456"}, auth=True) == {"code": "***"}


def test_before_after():
    diff = _ns()["_diff"]
    assert diff({"total": 10, "paid": False}, {"total": 12, "paid": False}) == {"total": ["10", "12"]}
    assert diff({"total": 10}, None) == {"total": ["10", None]}
