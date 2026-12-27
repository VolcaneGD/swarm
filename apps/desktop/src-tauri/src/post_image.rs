use std::{fs, io::Read, path::PathBuf};
const LIMIT: u64 = 12 * 1024 * 1024;

pub fn fixed_directory(path: &std::path::Path) -> bool {
    #[cfg(windows)]
    {
        safe_local_path(path).is_some() && path.is_dir()
    }
    #[cfg(not(windows))]
    {
        let _ = path;
        false
    }
}

#[cfg(windows)]
fn safe_local_path(path: &std::path::Path) -> Option<()> {
    if !path.is_absolute() {
        return None;
    }
    #[cfg(windows)]
    {
        use std::path::{Component, Prefix};
        let Some(Component::Prefix(prefix)) = path.components().next() else {
            return None;
        };
        let Prefix::Disk(drive) = prefix.kind() else {
            return None;
        };
        let root = [drive as u16, 58, 92, 0];
        // Only fixed local volumes. Reject network drives, devices and alternate streams.
        if unsafe { windows_sys::Win32::Storage::FileSystem::GetDriveTypeW(root.as_ptr()) } != 3 {
            return None;
        }
        for part in path.components().skip(2) {
            let Component::Normal(name) = part else {
                return None;
            };
            let name = name.to_str()?;
            let stem = name.split('.').next()?.trim_end().to_ascii_uppercase();
            if name.contains(':')
                || name.ends_with(['.', ' '])
                || matches!(
                    stem.as_str(),
                    "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
                )
                || ((stem.starts_with("COM") || stem.starts_with("LPT"))
                    && stem.chars().count() == 4)
            {
                return None;
            }
        }
    }
    for parent in path.ancestors().collect::<Vec<_>>().into_iter().rev() {
        let meta = fs::symlink_metadata(parent).ok()?;
        if meta.is_symlink() {
            return None;
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            if meta.file_attributes() & 0x400 != 0 {
                return None;
            }
        }
    }
    Some(())
}

#[cfg(windows)]
fn load(input: &str) -> Option<Vec<u8>> {
    if input.len() > 4096
        || input.chars().any(char::is_control)
        || !input.as_bytes().first()?.is_ascii_alphabetic()
        || input.as_bytes().get(1) != Some(&b':')
        || !matches!(input.as_bytes().get(2), Some(b'/' | b'\\'))
    {
        return None;
    }
    let path = PathBuf::from(input);
    safe_local_path(&path)?;
    let file = fs::File::open(&path).ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() || meta.len() > LIMIT {
        return None;
    }
    let mut data = Vec::new();
    file.take(LIMIT + 1).read_to_end(&mut data).ok()?;
    let valid = match path.extension()?.to_str()?.to_ascii_lowercase().as_str() {
        "jpg" | "jpeg" | "jfif" => data.starts_with(b"\xff\xd8\xff"),
        "png" | "apng" => data.starts_with(b"\x89PNG\r\n\x1a\n"),
        "gif" => data.starts_with(b"GIF87a") || data.starts_with(b"GIF89a"),
        "bmp" => data.starts_with(b"BM"),
        "ico" => data.starts_with(b"\x00\x00\x01\x00"),
        "avif" => {
            data.get(4..8) == Some(b"ftyp")
                && matches!(data.get(8..12), Some(b"avif") | Some(b"avis"))
        }
        "webp" => data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP"),
        _ => false,
    };
    (valid && data.len() as u64 <= LIMIT).then_some(data)
}

#[tauri::command]
pub async fn post_image(
    window: tauri::WebviewWindow,
    path: String,
) -> Result<tauri::ipc::Response, ()> {
    #[cfg(windows)]
    let path = if let Some(name) = path.strip_prefix("workspace/imagine_media/") {
        use tauri::Manager;
        if window.label() != "main"
            || !name.starts_with("media-generation-")
            || name.contains(['/', '\\', ':'])
            || name.len() > 255
        {
            return Err(());
        }
        window
            .path()
            .picture_dir()
            .map_err(|_| ())?
            .join("Swarm")
            .join("Muse")
            .join("imagine_media")
            .join(name)
            .to_str()
            .ok_or(())?
            .to_owned()
    } else {
        path
    };
    #[cfg(windows)]
    return tauri::async_runtime::spawn_blocking(move || load(&path))
        .await
        .map_err(|_| ())?
        .map(tauri::ipc::Response::new)
        .ok_or(());
    #[cfg(not(windows))]
    Err(())
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    #[test]
    fn post_image_local_only() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("test picture.jpg");
        fs::write(&p, b"wrong").unwrap();
        assert!(load(p.to_str().unwrap()).is_none());
        fs::write(&p, b"\xff\xd8\xff").unwrap();
        assert!(load(p.to_str().unwrap()).is_some());
        for bad in [
            r"\\host\share\x.png",
            r"\\?\C:\x.png",
            r"C:\a:b.png",
            r"C:\nul.jpg",
            "a.png",
        ] {
            assert!(load(bad).is_none());
        }
        if let Ok(example) = std::env::var("SWARM_IMAGE_FIXTURE") {
            assert!(load(&example).is_some());
        }
    }
}
