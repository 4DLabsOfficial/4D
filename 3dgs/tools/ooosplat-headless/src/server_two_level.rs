//! Only the two-level adapter owns BA retries for its delegated initial mapper.
//! Small datasets and upstream continuation/reshoot keep upstream's own policy.
use std::{ffi::OsString, path::Path};

fn delegates(profile: &str, mode: &str, count: u64, budget: u64, continuing: bool) -> bool {
    profile == "stage5-two-level-500-v1" && !continuing
        && (mode == "two-level" || (mode == "auto" && count > budget))
}

pub fn owns_ba(database: &Path, args: &[OsString]) -> bool {
    let profile = std::env::var("OOOSPLAT_LARGE_DATASET_PROFILE").unwrap_or_default();
    let mode = std::env::var("OOOSPLAT_MAPPING_MODE").unwrap_or_else(|_| "auto".into());
    let budget = std::env::var("OOOSPLAT_MAIN_MAP_IMAGES").ok()
        .and_then(|value| value.parse::<u64>().ok()).unwrap_or(500);
    let continuing = args.iter().any(|value| value == "--input_path");
    if profile != "stage5-two-level-500-v1" || continuing || mode == "incremental" {
        return false;
    }
    let count = rusqlite::Connection::open_with_flags(database, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
        .and_then(|db| db.query_row("SELECT COUNT(*) FROM images", [], |row| row.get::<_, u64>(0)))
        .unwrap_or(0);
    count >= 20 && delegates(&profile, &mode, count, budget, continuing)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_delegated_large_initial_mapper_defers_ba() {
        assert!(!delegates("stage5-two-level-500-v1", "auto", 500, 500, false));
        assert!(delegates("stage5-two-level-500-v1", "auto", 501, 500, false));
        assert!(!delegates("stage5-two-level-500-v1", "incremental", 1000, 500, false));
        assert!(!delegates("stage5-two-level-500-v1", "auto", 1000, 500, true));
        assert!(!delegates("", "auto", 1000, 500, false));
    }
}
