//! Bind video-frame grouping to a verified server-generated Best-N inventory.
//! This never relabels an image directory as an MP4 or reuses the old camera K.
use std::{collections::HashSet, fs, io::Read, path::{Path, PathBuf}, sync::OnceLock};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use crate::error::{Result, SplatError};

struct VideoBatch { input: PathBuf, names: HashSet<String> }
static VIDEO_BATCH: OnceLock<VideoBatch> = OnceLock::new();

#[derive(Deserialize)]
struct Manifest {
    version: u32,
    method: String,
    maximum_frames: usize,
    selected_count: usize,
    source_sha256: String,
    images: Vec<Frame>,
}

#[derive(Deserialize)]
struct Frame {
    filename: String,
    source_frame_index: u64,
    width: u32,
    height: u32,
    bytes: u64,
    sha256: String,
}

fn invalid(message: &str) -> SplatError { SplatError::Process(message.into()) }
fn hash_file(path: &Path) -> Result<String> {
    let mut source = fs::File::open(path)?;
    let mut digest = Sha256::new();
    let mut block = [0; 128 * 1024];
    loop {
        let bytes = source.read(&mut block)?;
        if bytes == 0 { break; }
        digest.update(&block[..bytes]);
    }
    Ok(format!("{:x}", digest.finalize()))
}
fn hex_digest(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn validate_batch(input: &Path, manifest: &Path) -> Result<VideoBatch> {
    if !input.is_dir() || fs::symlink_metadata(manifest)?.file_type().is_symlink()
        || fs::metadata(manifest)?.len() > 2 * 1024 * 1024 {
        return Err(invalid("Invalid selected-video inventory"));
    }
    let inventory: Manifest = serde_json::from_slice(&fs::read(manifest)?)?;
    if inventory.version != 1 || inventory.method != "sharp-frames-best-n"
        || !(2..=600).contains(&inventory.maximum_frames)
        || inventory.selected_count != inventory.images.len()
        || !(2..=inventory.maximum_frames).contains(&inventory.selected_count)
        || !hex_digest(&inventory.source_sha256) {
        return Err(invalid("Unverified selected-video provenance"));
    }
    let input = input.canonicalize()?;
    let mut names = HashSet::new();
    let mut previous = None;
    let mut dimensions = None;
    for frame in inventory.images {
        if Path::new(&frame.filename).components().count() != 1
            || !frame.filename.starts_with("frame_")
            || !frame.filename.ends_with(".jpg")
            || !names.insert(frame.filename.clone())
            || previous.is_some_and(|p| frame.source_frame_index <= p)
            || frame.width == 0 || frame.height == 0 || !hex_digest(&frame.sha256) {
            return Err(invalid("Invalid ordered video frame record"));
        }
        previous = Some(frame.source_frame_index);
        if dimensions.is_some_and(|size| size != (frame.width, frame.height)) {
            return Err(invalid("A shared video camera requires identical frame dimensions"));
        }
        dimensions = Some((frame.width, frame.height));
        let image = input.join(&frame.filename);
        if fs::symlink_metadata(&image)?.file_type().is_symlink()
            || !image.is_file() || fs::metadata(&image)?.len() != frame.bytes
            || hash_file(&image)? != frame.sha256
            || image::image_dimensions(&image).map_err(|e| invalid(&e.to_string()))? != (frame.width, frame.height) {
            return Err(invalid("Selected video frame changed after selection"));
        }
    }
    for entry in fs::read_dir(&input)? {
        let entry = entry?;
        // The real image-ZIP API writes this private inventory marker. It is
        // not a photograph and upstream list_images ignores it as well.
        if entry.file_name() == ".dataset.json" && entry.file_type()?.is_file() { continue; }
        if !entry.file_type()?.is_file() || !names.contains(&entry.file_name().to_string_lossy().into_owned()) {
            return Err(invalid("Selected-video directory contains undeclared files"));
        }
    }
    Ok(VideoBatch { input, names })
}

pub fn validate(input: &Path, manifest: &Path) -> Result<PathBuf> {
    Ok(validate_batch(input, manifest)?.input)
}

pub fn configure(input: &Path, manifest: &Path) -> Result<()> {
    VIDEO_BATCH.set(validate_batch(input, manifest)?)
        .map_err(|_| invalid("Selected-video grouping was already configured"))
}

pub fn is_video_batch(path: &Path) -> bool {
    let Some(batch) = VIDEO_BATCH.get() else { return false; };
    if path.canonicalize().is_ok_and(|p| p == batch.input) { return true; }
    // ProjectManager copies/renames imported images into project/source/images.
    // Bind that snapshot via its upstream origin ledger, rather than assuming
    // metadata.source_path still equals the original upload directory.
    let Some(parent) = path.parent() else { return false; };
    let origins = parent.join("image-origins.json");
    let Ok(metadata) = fs::metadata(&origins) else { return false; };
    if metadata.len() > 2 * 1024 * 1024 { return false; }
    let Ok(bytes) = fs::read(origins) else { return false; };
    let Ok(entries) = serde_json::from_slice::<serde_json::Value>(&bytes) else { return false; };
    let Some(entries) = entries.as_object() else { return false; };
    if entries.len() != batch.names.len() { return false; }
    let mut seen = HashSet::new();
    entries.values().all(|entry| {
        let Some(source) = entry.get("path").and_then(|p| p.as_str()) else { return false; };
        let Ok(source) = Path::new(source).canonicalize() else { return false; };
        let Some(name) = source.file_name().and_then(|p| p.to_str()) else { return false; };
        source.parent() == Some(batch.input.as_path()) && batch.names.contains(name) && seen.insert(name.to_owned())
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn fixture(root: &Path) -> (PathBuf, PathBuf, serde_json::Value) {
        let frames = root.join("images");fs::create_dir(&frames).unwrap();
        let mut images = Vec::new();
        for index in [1, 9] {
            let filename = format!("frame_{index:010}.jpg");
            let path = frames.join(&filename);
            image::RgbImage::new(8, 6).save(&path).unwrap();
            images.push(json!({"filename":filename,"source_frame_index":index,
                "width":8,"height":6,"bytes":fs::metadata(&path).unwrap().len(),"sha256":hash_file(&path).unwrap()}));
        }
        let value=json!({"version":1,"method":"sharp-frames-best-n","maximum_frames":600,
            "selected_count":2,"source_sha256":"a".repeat(64),"images":images});
        let manifest=root.join("manifest.json");fs::write(&manifest,serde_json::to_vec(&value).unwrap()).unwrap();
        (frames,manifest,value)
    }
    #[test]
    fn selected_video_inventory_verified_without_altering_image_input_type() {
        let root=tempfile::tempdir().unwrap();let (frames,manifest,_)=fixture(root.path());
        fs::write(frames.join(".dataset.json"),b"{}").unwrap();
        assert_eq!(validate(&frames,&manifest).unwrap(),frames.canonicalize().unwrap());
        assert!(!is_video_batch(&frames)); // validation alone never toggles an image dataset
    }
    #[test]
    fn mutated_unordered_mixed_size_and_undeclared_frames_rejected() {
        for case in 0..5 {
            let root=tempfile::tempdir().unwrap();let (frames,manifest,mut value)=fixture(root.path());
            match case {
                0 => value["images"][1]["source_frame_index"]=json!(1),
                1 => value["images"][1]["width"]=json!(9),
                2 => value["images"][0]["filename"]=json!("../frame_escape.jpg"),
                3 => fs::write(frames.join("unknown.jpg"),b"unexpected").unwrap(),
                _ => fs::write(frames.join("frame_0000000001.jpg"),b"changed").unwrap(),
            }
            fs::write(&manifest,serde_json::to_vec(&value).unwrap()).unwrap();
            assert!(validate(&frames,&manifest).is_err(),"case {case}");
        }
    }
    #[test]
    fn imported_snapshot_keeps_the_verified_video_origin() {
        let root=tempfile::tempdir().unwrap();let (frames,manifest,_)=fixture(root.path());
        configure(&frames,&manifest).unwrap();
        let stored=root.path().join("project/source/images");fs::create_dir_all(&stored).unwrap();
        let origins=serde_json::json!({"image_0.jpg":{"path":frames.join("frame_0000000001.jpg")},
            "image_1.jpg":{"path":frames.join("frame_0000000009.jpg")}});
        fs::write(stored.parent().unwrap().join("image-origins.json"),serde_json::to_vec(&origins).unwrap()).unwrap();
        assert!(is_video_batch(&stored));
        assert!(!is_video_batch(root.path()));
    }
}
