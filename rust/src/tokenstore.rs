//! The token of method B, kept in the user's data folder (the folder the Python SDK uses):
//! readable only by the user.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::crypto::{is_token, new_token};

/// The extension's data folder: the same place as platformdirs `user_data_dir(id, "Plotune")`.
pub fn default_data_dir(extension_id: &str) -> PathBuf {
    let home = || std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map(PathBuf::from).unwrap_or_default();
    if cfg!(windows) {
        let base = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_else(|| home().join("AppData").join("Local"));
        return base.join("Plotune").join(extension_id);
    }
    if cfg!(target_os = "macos") {
        return home().join("Library").join("Application Support").join(extension_id);
    }
    let base = std::env::var("XDG_DATA_HOME").ok().filter(|v| !v.trim().is_empty()).map(PathBuf::from);
    base.unwrap_or_else(|| home().join(".local").join("share")).join(extension_id)
}

#[cfg(unix)]
fn set_mode(path: &Path, mode: u32) {
    use std::os::unix::fs::PermissionsExt;
    let _ = fs::set_permissions(path, fs::Permissions::from_mode(mode));
}

#[cfg(not(unix))]
fn set_mode(_path: &Path, _mode: u32) {}

/// Create *directory* readable only by the user.
pub fn private_dir(directory: &Path) -> std::io::Result<()> {
    fs::create_dir_all(directory)?;
    set_mode(directory, 0o700);
    Ok(())
}

/// Write *data* to *path*, readable only by the user.
pub fn private_write(path: &Path, data: &[u8]) -> std::io::Result<()> {
    let temporary = path.with_extension(format!("tmp-{}", std::process::id()));
    {
        let mut options = fs::OpenOptions::new();
        options.write(true).create(true).truncate(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
        options.open(&temporary)?.write_all(data)?;
    }
    fs::rename(&temporary, path)?;
    set_mode(path, 0o600);
    Ok(())
}

/// The stored token, making one at the first start or when *renew* is set.
pub fn load_or_create_token(directory: &Path, renew: bool) -> std::io::Result<String> {
    let path = directory.join("token");
    if !renew {
        if let Ok(text) = fs::read_to_string(&path) {
            let existing = text.trim();
            if is_token(existing) {
                set_mode(&path, 0o600);
                return Ok(existing.to_string());
            }
        }
    }
    let token = new_token();
    private_dir(directory)?;
    private_write(&path, format!("{token}\n").as_bytes())?;
    Ok(token)
}
