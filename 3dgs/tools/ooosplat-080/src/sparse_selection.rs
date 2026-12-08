//! Select a valid COLMAP component without rejecting its healthy siblings.
//! Validation itself is supplied unchanged by the official reconstruction
//! validator. No file, pose, point, match, or geometric threshold is modified.
use std::path::{Path, PathBuf};

pub fn select<T, E>(
    candidates: impl IntoIterator<Item = PathBuf>,
    mut validate: impl FnMut(&Path) -> Result<T, E>,
    count: impl Fn(&T) -> u64,
) -> (Option<(PathBuf, T)>, Vec<(PathBuf, E)>) {
    let mut best: Option<(PathBuf, T)> = None;
    let mut rejected = Vec::new();
    for path in candidates {
        match validate(&path) {
            Ok(report) => {
                if best.as_ref().is_none_or(|(_, current)| count(&report) > count(current)) {
                    best = Some((path, report));
                }
            }
            Err(error) => rejected.push((path, error)),
        }
    }
    (best, rejected)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn paths() -> Vec<PathBuf> { vec!["0".into(), "1".into(), "2".into()] }

    #[test]
    fn empty_first_component_does_not_hide_the_1066_view_model() {
        let (best, rejected) = select(paths(), |p| match p.to_str().unwrap() {
            "0" => Err("zero points"), "1" => Ok(1066u64), _ => Ok(13),
        }, |n| *n);
        assert_eq!(best, Some((PathBuf::from("1"), 1066)));
        assert_eq!(rejected, vec![(PathBuf::from("0"), "zero points")]);
    }

    #[test]
    fn invalid_last_does_not_erase_a_valid_component() {
        let (best, rejected) = select(paths(), |p| if p == Path::new("2") { Err("truncated") } else { Ok(42u64) }, |n| *n);
        assert_eq!(best.unwrap().0, Path::new("0"));
        assert_eq!(rejected.len(), 1);
    }

    #[test]
    fn all_invalid_still_returns_no_usable_model() {
        let (best, rejected) = select::<u64, _>(paths(), |_| Err("invalid"), |n| *n);
        assert!(best.is_none());
        assert_eq!(rejected.len(), 3);
    }

    #[test]
    fn largest_valid_component_wins_not_the_first() {
        let values = [3u64, 1066, 48];
        let (best, _) = select::<_, ()>(paths(), |p| Ok(values[p.to_str().unwrap().parse::<usize>().unwrap()]), |n| *n);
        assert_eq!(best.unwrap().0, Path::new("1"));
    }

    #[test]
    fn ties_keep_the_original_deterministic_order() {
        let (best, _) = select::<_, ()>(paths(), |_| Ok(90u64), |n| *n);
        assert_eq!(best.unwrap().0, Path::new("0"));
    }

    #[test]
    fn every_candidate_is_validated_even_after_an_error() {
        let mut visited = Vec::new();
        let (best, _) = select::<u64, _>(paths(), |p| { visited.push(p.to_owned()); Err("bad") }, |n| *n);
        assert!(best.is_none());
        assert_eq!(visited, paths());
    }
}
