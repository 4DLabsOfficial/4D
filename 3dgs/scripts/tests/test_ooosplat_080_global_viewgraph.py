import importlib.util
from pathlib import Path
import sqlite3
import sys

import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('global_viewgraph080',DIRECTORY/'global_viewgraph_benchmark.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_snapshot_preserves_all_logical_rows_and_never_overwrites_source(tmp_path):
    source=tmp_path/'original.db'
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE images (id INTEGER PRIMARY KEY, name TEXT, data BLOB)')
        db.execute('INSERT INTO images VALUES (1,?,?)',('a',b'keypoints'))
        db.execute('INSERT INTO images VALUES (2,?,?)',('b',b'other keypoints'))
        db.commit()
    before=module.digest(source)
    target=tmp_path/'snapshot.db'
    receipt=module.snapshot_database(source,target)
    assert receipt['images']['rows']==2
    with sqlite3.connect(target) as db:
        assert module.table_fingerprints(db)==receipt
        db.execute('UPDATE images SET data=? WHERE id=1',(b'changed',))
        db.commit()
        assert module.table_fingerprints(db)!=receipt
    assert module.digest(source)==before
    with pytest.raises(FileExistsError):
        module.snapshot_database(source,target)


def test_global_geometry_uses_all_official_stages_and_only_local_leased_gpu_zero():
    argv=module.global_arguments('new.db','rgb','new-models')
    assert argv[0]=='global_mapper'
    for flag in ('--GlobalMapper.gp_gpu_index','--GlobalMapper.ba_gpu_index'):
        assert argv[argv.index(flag)+1]=='0'
    assert argv[argv.index('--GlobalMapper.num_threads')+1]=='8'
    assert argv[argv.index('--GlobalMapper.random_seed')+1]=='42'
    assert not any('skip_' in key or 'input_path' in key or 'max_rotation_error' in key for key in argv)
    assert not any('keep_max_num_tracks' in key or 'image_list' in key for key in argv)
