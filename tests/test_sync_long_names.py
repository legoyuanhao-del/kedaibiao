"""Real production NAME_MAX failure: neither exporter nor transfer may append a suffix."""
import hashlib
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/sync'))
import export_bundle
import transfer

@pytest.mark.parametrize('name', ['x' * 252 + '.md', '字' * 82 + 'abc.md'])
def test_exact_long_name_survives_export_and_transfer(tmp_path, name):
    source = tmp_path / 'source' / name
    source.parent.mkdir()
    source.write_bytes(b'complete original bytes')
    expected = {'bytes': source.stat().st_size, 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
    exported = tmp_path / 'export' / name
    cached = tmp_path / 'cache' / name
    assert export_bundle._copy_asset(source, exported, expected) == expected['bytes']
    assert transfer._copy_counted(exported, cached) == expected['bytes']
    assert cached.read_bytes() == source.read_bytes()
    assert exported.stat().st_mode & 0o777 == 0o640
    assert cached.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in exported.parent.iterdir()] == [name]
    assert [p.name for p in cached.parent.iterdir()] == [name]

@pytest.mark.parametrize('copy', ['export', 'transfer'])
def test_failure_cleans_short_temporary_and_preserves_destination(tmp_path, copy):
    source = tmp_path / 'missing'
    target = tmp_path / ('x' * 252 + '.md')
    target.write_bytes(b'prior bytes')
    with pytest.raises(FileNotFoundError):
        if copy == 'export':
            export_bundle._copy_asset(source, target, {'bytes': 0, 'sha256': '0' * 64})
        else:
            transfer._copy_counted(source, target)
    assert target.read_bytes() == b'prior bytes'
    assert list(tmp_path.iterdir()) == [target]

def test_changed_source_rejects_without_replacing_old_file(tmp_path):
    source, target = tmp_path / 'src', tmp_path / 'dst'
    source.write_bytes(b'changed'); target.write_bytes(b'prior')
    with pytest.raises(RuntimeError, match='资源在导出过程中变化'):
        export_bundle._copy_asset(source, target, {'bytes': 7, 'sha256': '0' * 64})
    assert target.read_bytes() == b'prior'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['dst', 'src']
