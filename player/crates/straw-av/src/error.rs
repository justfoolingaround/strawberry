//! What can go wrong opening or running a codec, with the words to say why.

use rsmpeg::error::RsmpegError;

/// A failure in the media layer.
#[derive(Debug, thiserror::Error)]
pub enum AvError {
    /// FFmpeg refused something; `what` says which step.
    #[error("{what}: {source}")]
    Ffmpeg {
        /// The step that failed.
        what: &'static str,
        /// FFmpeg's own error.
        #[source]
        source: RsmpegError,
    },
    /// This FFmpeg build has no such codec or filter.
    #[error("{0} is not in this FFmpeg build")]
    Unavailable(String),
    /// The output was wrong: lost, untimed or out of order.
    #[error("{0}")]
    Invalid(String),
}

/// A media-layer result.
pub type Result<T> = std::result::Result<T, AvError>;

/// Attach the failing step's name to an FFmpeg error.
pub(crate) trait Context<T> {
    fn at(self, what: &'static str) -> Result<T>;
}

impl<T> Context<T> for std::result::Result<T, RsmpegError> {
    fn at(self, what: &'static str) -> Result<T> {
        self.map_err(|source| AvError::Ffmpeg { what, source })
    }
}
