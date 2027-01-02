"""What recall says about a source that did not match, finding memories by the
file they cite, and words inside text written without spaces."""
import json

import pytest

from conftest import basic_input, selected_input, write_files
from tendmemory import mcp
from tendmemory.cli import main
from tendmemory.recall import recall, render_result, score, words
from test_apply import APPROVED, mstore  # noqa: F401


def ids(result):
    return [e["id"] for e in result.entries]


# ------------------------------------------------------------ naming the source


def test_a_changed_source_is_named_without_its_text(mstore, src):
    mstore.capture(selected_input())
    assert "unmatched_sources" not in recall(mstore, "acme").entries[0]
    write_files(src, {"ops/approvals.md": APPROVED})
    result = recall(mstore, "acme")
    [source] = result.entries[0]["unmatched_sources"]
    assert source["ref"] == "ops/approvals.md" and source["outcome"] == "source changed"
    text = render_result(result)
    assert 'Changed source: ops/approvals.md, table row Vendor = "Acme Hosting"' in text
    assert "Approved" not in text


def test_a_missing_source_is_named(mstore, src):
    mstore.capture(selected_input())
    (src / "ops/approvals.md").unlink()
    text = render_result(recall(mstore, "acme"))
    assert "unverifiable" in text and "Could not check: ops/approvals.md" in text and "file not found" in text


# ------------------------------------------------------------ recall by path


def test_path_finds_only_records_that_cite_the_file(mstore, src, capsys):
    rid = mstore.capture(selected_input()).id
    other = mstore.capture(basic_input(subject="ops/other", claim="Acme is unrelated.")).id
    assert ids(recall(mstore, path="ops/approvals.md")) == [rid]
    assert ids(recall(mstore, path="./ops/approvals.md")) == [rid]
    assert ids(recall(mstore, path=str(src / "ops" / "approvals.md"))) == [rid]
    assert ids(recall(mstore, "acme", path="ops/approvals.md")) == [rid]
    assert set(ids(recall(mstore, "acme"))) == {rid, other}
    for path in ("ops", "approvals.md", "ops/approvals"):
        assert ids(recall(mstore, path=path)) == []
    assert ids(recall(mstore, "zebra", path="ops/approvals.md")) == []
    capsys.readouterr()
    assert main(["--store", str(mstore.root), "recall", "--json", "--path", "ops/approvals.md"]) == 0
    assert [e["id"] for e in json.loads(capsys.readouterr().out)["results"]] == [rid]


@pytest.mark.parametrize("path", ["", "  ", "a\x00b"])
def test_an_unusable_path_is_refused(mstore, path):
    with pytest.raises(ValueError, match="path needs a file"):
        recall(mstore, path=path)


def test_an_absolute_path_outside_the_root_is_refused(mstore, tmp_path):
    with pytest.raises(ValueError, match="outside"):
        recall(mstore, path=str(tmp_path / "elsewhere.md"))


def test_path_works_with_the_index_and_over_mcp(sstore):
    rid = sstore.capture(selected_input()).id
    sstore.capture(basic_input(subject="ops/other", claim="Acme is unrelated."))
    text = mcp._call(sstore, "recall", {"query": "", "path": "ops/approvals.md"})["content"][0]["text"]
    assert rid in text and "unrelated" not in text
    assert mcp._VALIDATORS["recall"].is_valid({"query": "", "path": "a.md"})
    assert not mcp._VALIDATORS["recall"].is_valid({"query": ""})
    sstore.config["modules"]["hybrid-index"] = True
    assert ids(recall(sstore, path="ops/approvals.md")) == [rid]


# ------------------------------------------------------------ unspaced scripts


def test_unspaced_scripts_are_matched_by_pairs():
    assert words("支付客户端 API限制") == ["支付", "付客", "客户", "户端", "api", "限制"]
    claim = {"claim": "支付客户端最多重试三次。"}
    assert score(claim, "重试") and score(claim, "试") and score(claim, "支付客户端最多重试三次")
    assert not score(claim, "退款")
    assert score({"claim": "결제는 세 번 재시도한다"}, "결제")
    assert score({"claim": "東京都"}, "東京") and score({"claim": "東京都"}, "京都")
    assert not score({"claim": "東京都"}, "大阪")
    assert score({"claim": "ﾘﾄﾗｲ回数"}, "ﾘﾄﾗｲ")   # halfwidth katakana
