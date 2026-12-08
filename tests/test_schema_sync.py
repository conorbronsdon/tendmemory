"""docs/*.json is the single source of truth for the schemas. The package
ships copies, and this test fails if they ever differ."""
import importlib.util

import pytest
from importlib import resources

from conftest import REPO


@pytest.mark.parametrize("name", ["record-schema.json", "sidecar-schema.json"])
def test_packaged_schema_matches_docs(name):
    packaged = resources.files("tendmemory").joinpath("schemas", name).read_bytes()
    assert packaged == (REPO / "docs" / name).read_bytes(), (
        "src/tendmemory/schemas/%s differs from docs/%s; copy docs/ over it" % (name, name))


def test_checker_uses_the_package_digest():
    """conformance/check.py has no digest of its own: it imports this one."""
    spec = importlib.util.spec_from_file_location("conformance_check", REPO / "conformance" / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from tendmemory import spans

    assert module.span_digest is spans.span_digest
    assert "hashlib" not in (REPO / "conformance" / "check.py").read_text(encoding="utf-8")
