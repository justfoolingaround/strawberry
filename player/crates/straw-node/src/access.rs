//! Which sources a client may have read: addresses the engine fetches, and files of the
//! node's media folders if the client may use those.

use std::path::{Path, PathBuf};

use straw_protocol::{SessionUpdate, TrackRequest};

use crate::clients::ClientSpec;
use crate::error::ApiError;

/// What a client may have read, and where.
pub(crate) struct Access<'a> {
    pub client: &'a ClientSpec,
    /// The media folders, resolved.
    pub roots: &'a [PathBuf],
    /// Address schemes the engine fetches.
    pub schemes: &'a [&'a str],
}

/// The folders a node may read files of, with links and `..` resolved.
///
/// # Errors
/// If one is not there.
pub(crate) fn resolve_roots(roots: &[PathBuf]) -> std::io::Result<Vec<PathBuf>> {
    roots.iter().map(|root| root.canonicalize()).collect()
}

impl Access<'_> {
    /// What the engine is to open for `url`: an address as it is, a file by its real path, so
    /// neither a link nor `..` leads out of the media folders.
    pub(crate) async fn source(&self, url: &str) -> Result<String, ApiError> {
        if url.trim().is_empty() {
            return Err(ApiError::bad_request("the url is empty"));
        }
        let path = match url.split_once("://") {
            Some((scheme, path)) if scheme.eq_ignore_ascii_case("file") => path,
            Some((scheme, _)) if self.schemes.iter().any(|known| scheme.eq_ignore_ascii_case(known)) => {
                return Ok(url.to_owned());
            }
            Some(_) => return Err(ApiError::bad_request("addresses of this kind cannot be played")),
            None => url,
        };
        if !self.client.local_files {
            return Err(ApiError::forbidden("this client may not play the node's own files"));
        }
        // One answer for a file that is not there and for one outside: the difference would
        // tell what else the machine has.
        let gone = || ApiError::unprocessable("there is no such file in the node's media folders");
        let real = tokio::fs::canonicalize(Path::new(path)).await.map_err(|_| gone())?;
        if !self.roots.iter().any(|root| real.starts_with(root)) {
            return Err(gone());
        }
        real.into_os_string().into_string().map_err(|_| gone())
    }

    async fn track(&self, track: &mut TrackRequest) -> Result<(), ApiError> {
        track.url = self.source(&track.url).await?;
        if let Some(audio) = &track.audio_url {
            track.audio_url = Some(self.source(audio).await?);
        }
        Ok(())
    }

    /// Resolves every source of `update`, or refuses it.
    pub(crate) async fn update(&self, update: &mut SessionUpdate) -> Result<(), ApiError> {
        for track in [&mut update.track, &mut update.stall].into_iter().flatten().flatten() {
            self.track(track).await?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use straw_protocol::ErrorCode;

    use super::*;

    #[tokio::test]
    async fn files_only_of_the_media_folders_and_only_for_those_who_may() {
        let dir = tempfile::tempdir().unwrap();
        let (inside, outside) = (dir.path().join("media"), dir.path().join("private.mp4"));
        std::fs::create_dir(&inside).unwrap();
        std::fs::write(&outside, "x").unwrap();
        std::fs::write(inside.join("film.mp4"), "x").unwrap();
        std::os::unix::fs::symlink(&outside, inside.join("link.mp4")).unwrap();
        // A folder whose name only starts alike is another folder.
        std::fs::create_dir(dir.path().join("media-private")).unwrap();
        std::fs::write(dir.path().join("media-private/a.mp4"), "x").unwrap();
        let roots = resolve_roots(std::slice::from_ref(&inside)).unwrap();
        let (trusted, other) = (ClientSpec::new("a", "a").trusted(), ClientSpec::new("b", "b"));
        let access = Access { client: &trusted, roots: &roots, schemes: &["https"] };
        let film = inside.join("film.mp4").to_string_lossy().into_owned();
        let real = roots[0].join("film.mp4").to_string_lossy().into_owned();
        assert_eq!(access.source(&film).await, Ok(real.clone()));
        assert_eq!(access.source(&format!("file://{film}")).await, Ok(real));
        assert_eq!(access.source("HTTPS://a.example/x?y=1").await, Ok("HTTPS://a.example/x?y=1".into()));
        let code = |result: Result<String, ApiError>| result.map_err(|e| e.code);
        for refused in ["link.mp4", "../private.mp4", "../media-private/a.mp4", "none.mp4"] {
            let path = format!("{}/{refused}", inside.display());
            assert_eq!(code(access.source(&path).await), Err(ErrorCode::Unprocessable), "{refused}");
        }
        for odd in ["concat:/etc/passwd", "pipe:0", "subfile,,start,0,end,9,,:/etc/passwd"] {
            assert_eq!(code(access.source(odd).await), Err(ErrorCode::Unprocessable), "{odd}");
        }
        assert_eq!(code(access.source("gopher://a.example").await), Err(ErrorCode::BadRequest));
        assert_eq!(code(access.source(" ").await), Err(ErrorCode::BadRequest));
        let access = Access { client: &other, ..access };
        assert_eq!(code(access.source(&film).await), Err(ErrorCode::Forbidden));
        assert!(access.source("https://a.example").await.is_ok());
    }
}
