"""Video candidates without first geometrically matching all images with SIFT.

Keep the actual main map within the selected view budget. Reuse its verified image pairs, preserve
chronological neighbor edges, and query COLMAP's vocabulary index for distant
loops. Retrieved pairs are proposals only; SP/LightGlue and calibrated
geometric verification determine their actual correspondences.
"""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import time
from ooosplat_cpu_budget import native_command
from ooosplat_routing import THRESHOLD

PROFILE = "main-temporal-retrieval-v1"


def parse_retrieval(lines, names):
    allowed = set(names)
    query = None
    observed = set()
    pairs = set()
    for line in lines:
        if "Querying for image " in line:
            rest = line.split("Querying for image ", 1)[1]
            query = rest.rsplit(" [", 1)[0]
            if query not in allowed:
                raise ValueError("Retriever returned an unknown query image")
            observed.add(query)
        elif "image_name=" in line:
            name = line.split("image_name=", 1)[1].rsplit(", score=", 1)[0]
            if query is None or name not in allowed:
                raise ValueError("Retriever returned an unbound candidate image")
            if name != query:
                pairs.add(tuple(sorted((query, name))))
    return pairs, observed


def temporal_pairs(names, selected):
    if len(set(names)) != len(names) or not set(selected) <= set(names):
        raise ValueError("Temporal candidates require the full unique input order")
    pairs = set()
    for i, name in enumerate(names):
        for delta in (1, 2, 4, 8):
            if i + delta < len(names):
                pairs.add((name, names[i + delta]))
    # Direct links to the nearest main views prevent an unregistered temporal
    # gap from isolating a query. All images remain in their original order.
    pairs.update(anchor_pairs(names, selected))
    return pairs


def anchor_pairs(names, selected):
    """Only non-main -> nearest two main views on either side.

    These native SIFT edges support the separate recapture cache. They do not
    repeat all-video SIFT sequential matching, and never enter SP training rows.
    """
    if len(set(names)) != len(names) or not selected or not set(selected) <= set(names):
        raise ValueError('Anchor links require unique full input order and actual main views')
    pairs = set()
    main = [i for i, name in enumerate(names) if name in selected]
    import bisect
    for i, name in enumerate(names):
        if name in selected:
            continue
        pos = bisect.bisect_left(main, i)
        for anchor in main[max(0, pos-2):pos+2]:
            pairs.add(tuple(sorted((name, names[anchor]))))
    return pairs


def cache_links(database, names, selected, binary, environment):
    """Use original native SIFT rows, only AFTER the SP map is complete.

    The SP database/model remains separate. No SP point2D indices are pasted
    into native SIFT rows; known-pose triangulation subsequently builds those.
    """
    from ooosplat_060_ba import native_environment
    from runtime_resources import environment_slot
    root=Path(database).parent/'splatcapture-recapture-anchor-links'
    root.mkdir(exist_ok=False)
    pairs=sorted(anchor_pairs(names, selected))
    path=root/'pairs.txt'
    path.write_text(''.join(f'{a} {b}\n' for a,b in pairs))
    command=[str(binary),'matches_importer','--database_path',str(database),
             '--match_list_path',str(path),'--match_type','pairs',
             '--FeatureMatching.use_gpu','1','--FeatureMatching.gpu_index','0',
             '--FeatureMatching.num_threads','16','--TwoViewGeometry.random_seed','42']
    command=native_command(command, environment)
    with environment_slot(environment,'sfm'):
        started=time.monotonic()
        with (root/'matching.log').open('x') as log:
            subprocess.run(command,env=native_environment(environment),stdout=log,
                           stderr=subprocess.STDOUT,check=True)
        seconds=time.monotonic()-started
    receipt={'profile':'native-sift-recapture-anchors-v1','candidate_pairs':len(pairs),
             'seconds':seconds,'command':command,'full_sift_sequential_matching':False,
             'sp_training_map_changed':False,'source_images_removed':False}
    (root/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    return receipt


def main_selection(receipt, names):
    selected = receipt.get('selected_files')
    if (receipt.get('status') != 'complete' or not isinstance(selected, list)
            or not 2 <= len(selected) <= THRESHOLD
            or any(not isinstance(name, str) or not name for name in selected)):
        raise ValueError(f'Require a completed main map within the {THRESHOLD}-view budget')
    unique = set(selected)
    if len(unique) != len(selected) or not unique <= set(names):
        raise ValueError('Main-map views must be unique and belong to the prepared input')
    return unique


def main_pairs(database, selected):
    """Materialize matches and release the database before native retrieval."""
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
        ids = dict(db.execute('SELECT image_id,name FROM images'))
        preserved = set()
        for pair_id, in db.execute('SELECT pair_id FROM two_view_geometries WHERE rows>0'):
            a, b = ids[pair_id//2147483647], ids[pair_id%2147483647]
            if a not in selected or b not in selected:
                raise ValueError("Old full-video SIFT matches leaked into the experiment")
            preserved.add(tuple(sorted((a,b))))
    return preserved


def candidates(database, names, main_receipt, binary, environment):
    from ooosplat_060_ba import native_environment
    from ooosplat_matching import matching_configuration, verify_vocabulary_tree
    database = Path(database)
    root = database.parent / "splatcapture-sp-candidates"
    main = json.loads(Path(main_receipt).read_text())
    selected = main_selection(main, names)
    root.mkdir(exist_ok=False)
    preserved = main_pairs(database, selected)
    config = matching_configuration(environment)
    tree = verify_vocabulary_tree(config)
    all_names = root/'all.txt'; queries = root/'queries.txt'
    all_names.write_text('\n'.join(names)+'\n')
    # Same loop-query interval/top-K as COLMAP's established video path,
    # but without a second SIFT matcher/geometric verifier.
    query_names = names[::10]
    queries.write_text('\n'.join(query_names)+'\n')
    command = [str(binary),'vocab_tree_retriever','--database_path',str(database),
               '--vocab_tree_path',tree['path'],'--database_image_list_path',str(all_names),
               '--query_image_list_path',str(queries),'--num_images','50',
               # Keep the already-validated serialized FAISS index construction;
               # this pinned binary has an unsafe automatic indexing pool.
               '--num_neighbors','1','--num_checks','64','--num_threads','1',
               '--num_images_after_verification','0']
    command=native_command(command, environment)
    from ooosplat_retrieval_runtime import select as select_retrieval
    command, retrieval_environment, retrieval_runtime = select_retrieval(command, native_environment(environment))
    started = time.monotonic()
    with (root/'retrieval.log').open('x') as log:
        process = subprocess.Popen(command, env=retrieval_environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        lines = []
        for line in process.stdout:
            log.write(line)
            # Keep only bounded per-query identity records, not all diagnostic output.
            if 'Querying for image ' in line or 'image_name=' in line:
                lines.append(line.strip())
        if process.wait():
            raise RuntimeError('Vocabulary retrieval failed; inspect the private retrieval log')
    loops, observed = parse_retrieval(lines, names)
    if observed != set(query_names) or not loops:
        raise ValueError('Incomplete loop retrieval; never silently fall back to local-only matching')
    local = temporal_pairs(names, selected)
    result = sorted(preserved | local | loops)
    receipt = {'profile':PROFILE,'full_sift_sequential_matching':False,
               'prepared_images':len(names),'main_images':len(selected),
               'main_verified_pairs':len(preserved),'temporal_and_anchor_pairs':len(local),
               'loop_proposals':len(loops),'unique_candidate_pairs':len(result),
               'retrieval_seconds':time.monotonic()-started,'loop_query_interval':10,
               'loop_candidates':50,'native_command':command,
               'retrieval_runtime':retrieval_runtime,
               'source_images_removed':False,'source_backfill':False}
    (root/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    return result, receipt
