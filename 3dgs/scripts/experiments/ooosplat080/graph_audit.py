"""Read-only geometric view-graph diagnosis; never filters images or matches.

Mirrors COLMAP 4.2.1 DatabaseCache's basic eligible-pair test. Connectivity is
NOT proof of correct poses/parallax. Temporal edges can come from either
quadratic sequential overlap or retrieval; do not label all of them loops.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

PAIR_BASE = 2_147_483_647


def analyze(images, geometries, *, ordered_names=None, minimum_matches=15):
    if minimum_matches < 1 or len(set(images.values())) != len(images):
        raise ValueError("Invalid graph inventory")
    parent = {image_id: image_id for image_id in images}
    degree = Counter()
    configs = Counter()
    accepted = []

    def find(image_id):
        while parent[image_id] != image_id:
            parent[image_id] = parent[parent[image_id]]
            image_id = parent[image_id]
        return image_id

    for pair_id, inliers, config in geometries:
        first, second = divmod(pair_id, PAIR_BASE)
        if first not in images or second not in images or first == second or inliers < 0:
            raise ValueError("Geometry pair references an invalid image")
        configs[str(config)] += 1
        # COLMAP DatabaseCache: UNDEFINED/DEGENERATE never contribute;
        # ignore_watermarks is the mapper default. This is diagnosis only.
        if inliers < minimum_matches or config in {0, 1, 7}:
            continue
        parent[find(second)] = find(first)
        degree[first] += 1
        degree[second] += 1
        accepted.append((first, second, inliers, config))
    components = {}
    for image_id in images:
        components.setdefault(find(image_id), []).append(images[image_id])
    components = sorted(components.values(), key=lambda group: (-len(group), sorted(group)))
    result = {"images": len(images), "eligible_verified_pairs": len(accepted),
        "sum_pair_inliers": sum(row[2] for row in accepted), "geometry_configuration_histogram": dict(configs),
        "eligible_planar_or_panoramic_pairs": sum(config in {4, 5, 6} for _, _, _, config in accepted),
        "analysis_minimum_inliers": minimum_matches, "ignore_watermarks": True,
        "component_sizes": [len(group) for group in components],
        "isolated_images": [images[image_id] for image_id in images if degree[image_id] == 0],
        "components": components, "camera_or_match_filtering_applied": False,
        "caution": "A connected 2D match graph does not establish correct 3D geometry; partial matches are not final missing coverage."}
    if ordered_names is None:
        result["temporal_order_known"] = False
        return result
    if len(ordered_names) != len(images) or set(ordered_names) != set(images.values()):
        raise ValueError("Chronology must cover the exact full input inventory")
    order = {name: i for i, name in enumerate(ordered_names)}
    differences = [0] * (len(images) + 1)
    bins = Counter()
    for first, second, _, _ in accepted:
        i, j = sorted((order[images[first]], order[images[second]]))
        distance = j - i
        key = "1-10" if distance <= 10 else "11-32" if distance <= 32 else "33-128" if distance <= 128 else "129+"
        bins[key] += 1
        differences[i + 1] += 1
        differences[j + 1] -= 1
    crossing, cuts = 0, []
    for position in range(1, len(ordered_names)):
        crossing += differences[position]
        cuts.append({"after_selected_index": position - 1, "before_selected_index": position,
            "left_name": ordered_names[position - 1], "right_name": ordered_names[position],
            "verified_edges_crossing": crossing})
    result.update(temporal_order_known=True, separation_units="selected-frame index, not seconds",
        verified_pair_separation_bins=dict(bins), temporal_cuts=cuts,
        zero_temporal_cut_count=sum(row["verified_edges_crossing"] == 0 for row in cuts),
        minimum_temporal_cut=min((row["verified_edges_crossing"] for row in cuts), default=0))
    return result


def read(project):
    project = project.resolve(strict=True)
    database = project / "work/colmap/database.db"
    if not database.is_file():
        raise ValueError("Missing real database; do not create an empty SQLite file")
    # as_uri is essential: 'path?mode=ro' without file: creates a DIFFERENT DB.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        images = dict(db.execute("SELECT image_id,name FROM images ORDER BY name"))
        geometries = list(db.execute("SELECT pair_id,rows,config FROM two_view_geometries"))
        keypoints = db.execute("SELECT count(*),sum(rows) FROM keypoints").fetchone()
        cameras = db.execute("SELECT count(DISTINCT camera_id) FROM images").fetchone()[0]
    state = json.loads((project / "state.json").read_text())
    sources = (state.get("inputs") or {}).get("sources", [])
    # Only our explicitly verified ordered-video batch establishes chronology.
    ordered = sources[0]["names"] if len(sources) == 1 and sources[0]["id"] == "video-frames" else None
    report = analyze(images, geometries, ordered_names=ordered)
    report.update(database_path=str(database), keypoint_images=keypoints[0], keypoints=keypoints[1],
                  distinct_intrinsics_cameras=cameras, native_stage=state.get("stage"),
                  matching_completion_not_inferred_from_db_size=True)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = read(args.project)
    with args.output.open("x") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({key: report[key] for key in ("images", "eligible_verified_pairs", "component_sizes", "minimum_temporal_cut") if key in report}))


if __name__ == "__main__":
    main()
