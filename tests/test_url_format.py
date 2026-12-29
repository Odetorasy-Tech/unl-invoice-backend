"""The Excel downloads use ?format=xlsx; DRF must leave that parameter alone (it 404'd before)."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_drf_does_not_claim_the_format_parameter():
    tree = ast.parse((ROOT / "config" / "settings.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "REST_FRAMEWORK" for t in node.targets):
            conf = {k.value: v for k, v in zip(node.value.keys, node.value.values)}
            assert "URL_FORMAT_OVERRIDE" in conf
            assert isinstance(conf["URL_FORMAT_OVERRIDE"], ast.Constant) and conf["URL_FORMAT_OVERRIDE"].value is None
            return
    raise AssertionError("REST_FRAMEWORK settings not found")


def test_django_not_found_is_a_404_not_a_server_error():
    src = (ROOT / "api" / "lib" / "errors.py").read_text()
    assert "from django.http import Http404" in src
    assert "(exceptions.NotFound, Http404)" in src
