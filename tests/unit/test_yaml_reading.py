"""R2 reads its YAML files with PyYAML's C reader, which gives the same documents as the
Python reader in a fraction of the time (each run reads the 124 KB scenarios file)."""

from types import SimpleNamespace

import pytest
import yaml

from stress import ingest
from stress.contracts.errors import Block, BlockingError
from tests.support import CURRENT_INPUT_SET, INPUTS_DIR

CURRENT_SET = INPUTS_DIR / CURRENT_INPUT_SET


@pytest.mark.req("DAT-02")
def test_the_inputs_are_read_with_the_c_reader():
    # On purpose: the Python fallback is several times slower, so an environment without the C
    # reader fails here rather than quietly losing the speed-up.
    assert yaml.__with_libyaml__, "PyYAML is installed without its C reader"
    assert ingest.YAML_LOADER is yaml.CSafeLoader


@pytest.mark.req("DAT-02")
@pytest.mark.parametrize("name", ["scenarios.yaml", "parameter_set.yaml"])
def test_the_c_reader_gives_the_same_document_as_the_python_reader(name):
    raw = (CURRENT_SET / name).read_text(encoding="utf-8")
    assert ingest.load_yaml(raw) == yaml.load(raw, Loader=yaml.SafeLoader)


@pytest.mark.req("DAT-02")
@pytest.mark.parametrize("text", ["values: [1, 2", "a: b: c", "key: value\n\tbad: tab"])
def test_a_malformed_yaml_file_still_blocks_as_unreadable(tmp_path, text):
    (tmp_path / "scenarios.yaml").write_text(text, encoding="utf-8")
    ctx = SimpleNamespace(input_dir=tmp_path)
    with pytest.raises(BlockingError) as caught:
        ingest._read_yaml(ctx, SimpleNamespace(filename="scenarios.yaml"))
    assert caught.value.code == Block.UNREADABLE_FILE
