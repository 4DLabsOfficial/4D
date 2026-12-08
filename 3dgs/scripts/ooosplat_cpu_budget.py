"""Native automatic CPU sizing, with explicit legacy ceilings for old releases.

Only thread options are changed. Preserve explicit smaller pools (notably the
serialized vocabulary index), help probes and jobs without the new setting.
"""
from __future__ import annotations

VARIABLE = "SPLAT_RUNTIME_SFM_THREADS"
FLAGS = {
    "feature_extractor": ("--FeatureExtraction.num_threads",),
    "exhaustive_matcher": ("--FeatureMatching.num_threads",),
    "matches_importer": ("--FeatureMatching.num_threads",),
    "sequential_matcher": ("--FeatureMatching.num_threads", "--SequentialMatching.num_threads"),
    "vocab_tree_matcher": ("--FeatureMatching.num_threads", "--VocabTreeMatching.num_threads"),
    "vocab_tree_retriever": ("--num_threads",),
    "mapper": ("--Mapper.num_threads",),
    "point_triangulator": ("--Mapper.num_threads",),
    "image_registrator": ("--Mapper.num_threads",),
}


def limit(environment):
    value = environment.get(VARIABLE)
    if value is None:
        return None
    if value == "auto":
        return "auto"
    count = int(value)
    if not 1 <= count <= 32:
        raise ValueError("SfM CPU threads must be between 1 and 32")
    return count


def bounded(value, maximum):
    count = int(value)
    return str(maximum if count <= 0 else min(count, maximum))


def arguments(args, environment):
    if not args or any(a in {"-h", "--help", "--version"} for a in args):
        return args.copy()
    flags = FLAGS.get(args[0])
    if flags is None or (maximum := limit(environment)) is None:
        return args.copy()
    values = {flag: "-1" if maximum == "auto" else str(maximum) for flag in flags}
    result = []
    index = 0
    while index < len(args):
        flag, equals, value = args[index].partition("=")
        if flag in values:
            if not equals:
                if index + 1 >= len(args) or args[index + 1].startswith("--"):
                    raise ValueError("Missing CPU thread count: " + flag)
                value = args[index + 1]
            # Explicit new release policy: remove inherited 12/16/32/1 pools,
            # including --flag=value forms, and use native automatic sizing.
            int(value)  # Still reject malformed old arguments, not silently ignore.
            values[flag] = "-1" if maximum == "auto" else bounded(value, maximum)
            index += 1 if equals else 2
        else:
            result.append(args[index])
            index += 1
    for flag in sorted(values):
        result += [flag, values[flag]]
    return result


def native_command(command, environment):
    return [command[0], *arguments(command[1:], environment)] if command else []


def native_environment(environment):
    selected = environment.copy()
    maximum = limit(selected)
    if maximum == "auto":
        for key in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT"):
            selected.pop(key, None)
        # FAISS/COLMAP supplies outer parallelism. Do not create an additional
        # all-core BLAS team in EVERY outer thread; this is not an SfM cap.
        selected.update(OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
    elif maximum is not None:
        for key in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
            selected[key] = bounded(selected.get(key, str(maximum)), maximum)
    return selected
